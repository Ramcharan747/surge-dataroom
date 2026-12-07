-- Comparing two versions of a file (redline), 13 Nov 2026.
--
-- A comparison is a visit like any other, so everything the viewer guarantees holds for it:
-- each side is served from the person's own marked copy of that version, carries their visible
-- line and dot code, is logged page by page (page_fetch, page_sent) and can be traced.
--
-- Who may compare:
--   staff who can work in the room: any two versions;
--   outside people: only when the room allows it (room.outside_compare, off by default), only while
--   they can open the file itself, and only versions they could open: the current one, and earlier
--   ones they were given a marked copy of (they opened them while they were current).
-- Every comparison is in the audit log (file.compared). Migrations 008 and 011 rules are kept: the
-- access test for the file is can_view_file(), and staff are scoped by can_room().
set search_path = vdr, public;

alter table room add column outside_compare boolean not null default false;

-- Only someone who may change the room's settings may change this one. A trigger of its own, so the
-- room_change_check of 011 (which other branches may redefine) is left as it is.
create function room_compare_check() returns trigger language plpgsql set search_path = vdr, pg_temp as $$
begin
  if current_user = 'vdr_app' and new.outside_compare is distinct from old.outside_compare
     and not can_in_room('rooms.settings', old.id) then
    raise exception 'Your role cannot change room settings' using errcode = '42501';
  end if;
  return new;
end $$;
create trigger room_compare_check before update on room for each row execute function room_compare_check();

create table compare_visit (
  id uuid primary key default gen_random_uuid(),
  file_id uuid not null references file on delete cascade,
  account_id uuid not null references account,
  old_version int not null,
  new_version int not null,
  recipe int not null,                -- how the differences were found and drawn (dataroom/redline.py RECIPE)
  started_at timestamptz not null default now(),
  check (old_version >= 1 and old_version < new_version)
);
create index on compare_visit (file_id);
alter table view_session add column compare_id uuid references compare_visit on delete cascade;   -- null: an ordinary visit
create index on view_session (compare_id) where compare_id is not null;

alter table compare_visit enable row level security;
create policy own_read on compare_visit for select using (account_id = me());
create policy staff_read on compare_visit for select using (
  exists (select 1 from file f where f.id = file_id
          and (can_in_room('oversight.trace', f.room_id) or can_in_room('oversight.activity', f.room_id))));
grant select on compare_visit to vdr_app;

-- May the caller compare this version of this file? The one rule, used by every function below.
create function can_compare_version(f uuid, v int) returns boolean language sql stable security definer set search_path = vdr, pg_temp as $$
  select exists (
    select 1 from vdr.file fl join vdr.file_version fv on fv.file_id = fl.id and fv.version = v join vdr.room r on r.id = fl.room_id
    where fl.id = f and fl.status not in ('removed', 'blocked', 'checking') and vdr.me() is not null
      and (vdr.can_room(fl.room_id)
           or (r.outside_compare and fl.status = 'published' and vdr.can_view_file(fl.id)
               and (v = fl.version
                    or exists (select 1 from vdr.marked_copy m where m.file_id = f and m.version = v and m.account_id = vdr.me())))))
$$;

-- The versions the caller may compare, newest first.
create function comparable_versions(f uuid)
  returns table (version int, pages int, created_at timestamptz, source text, note text, by_name text, is_current boolean)
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select fv.version, fv.pages, fv.created_at,
         case when vdr.is_staff() then fv.source end, case when vdr.is_staff() then fv.note end,
         case when vdr.is_staff() then a.name end, fv.version = fl.version
  from vdr.file fl join vdr.file_version fv on fv.file_id = fl.id left join vdr.account a on a.id = fv.created_by
  where fl.id = f and vdr.can_compare_version(f, fv.version)
  order by fv.version desc
$$;

-- Both versions' clean PDFs, for finding the differences. Same rule.
create function compare_sources(f uuid, p_old int, p_new int)
  returns table (version int, storage_key text, wrapped_key bytea, aad text, pages int)
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select fv.version, fv.storage_key, fv.wrapped_key, fv.aad, fv.pages
  from vdr.file_version fv
  where fv.file_id = f and fv.version in (p_old, p_new) and p_old < p_new
    and vdr.can_compare_version(f, p_old) and vdr.can_compare_version(f, p_new)
  order by fv.version
$$;

-- Start a comparison: one visit per side, each on the caller's own marked copy of that version.
-- The current version's copy comes the way open_document gives it (their own, else the spare,
-- else one built while they wait). An earlier version they have no copy of (staff only, by the
-- rule above) gets one built now, page 1 first, as for a second reader.
create function open_compare(f uuid, p_old int, p_new int, p_recipe int, client_ip inet default null, agent text default null)
  returns table (compare_id uuid, side text, session_id uuid, copy_id uuid, code char(8), copy_status text, pages_done int, pages int)
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare fl file; c marked_copy; cid uuid; s uuid; v int; sd text;
begin
  if p_old is null or p_new is null or p_old >= p_new then
    raise exception 'Pick an earlier and a later version' using errcode = '22023';
  end if;
  select * into fl from file where id = f;
  if not found or not can_compare_version(f, p_old) or not can_compare_version(f, p_new) then
    raise exception 'not allowed' using errcode = '42501';
  end if;
  perform pg_advisory_xact_lock(hashtext(f::text || me()::text));       -- same lock as open_document: one copy per person
  insert into compare_visit (file_id, account_id, old_version, new_version, recipe) values (f, me(), p_old, p_new, p_recipe) returning id into cid;
  foreach v in array array[p_old, p_new] loop
    sd := case when v = p_old then 'old' else 'new' end;
    select * into c from marked_copy m where m.file_id = f and m.version = v and m.account_id = me();
    if not found then
      if v = fl.version then
        select * into c from marked_copy m where m.file_id = f and m.version = v and m.account_id is null and m.status not in ('failed', 'retired')
          order by (m.status = 'ready') desc, m.created_at for update skip locked limit 1;
      end if;
      if c.id is null then
        insert into marked_copy (file_id, version, code) values (f, v, new_code()) returning * into c;
        insert into job (kind, file_id, payload) values ('mark_copy', f, jsonb_build_object('copy', c.id));
      end if;
      update marked_copy set account_id = me(), assigned_at = now() where id = c.id;
    end if;
    insert into view_session (code, account_id, file_id, copy_id, ip, user_agent, compare_id)
      values (c.code, me(), f, c.id, client_ip, agent, cid) returning id into s;
    return query select cid, sd, s, c.id, c.code, c.status, c.pages_done, (select fv.pages from file_version fv where fv.file_id = f and fv.version = v);
    c := null;
  end loop;
  if fl.status = 'published' then perform ensure_spare(f); end if;
  perform log('file.compared', fl.room_id, jsonb_build_object('file', f, 'name', fl.name, 'from', p_old, 'to', p_new, 'compare', cid));
end $$;

-- One side of a comparison, for serving its pages: the person's copy and the version's clean PDF.
-- Nothing comes back once the person may no longer compare either version (the room switch turned
-- off, access to the file taken away, paused, signed out), so pages stop mid-document as in the viewer.
create function compare_copy(s uuid)
  returns table (copy_id uuid, code char(8), copy_status text, pages_done int, pages int, file_id uuid, email citext, started_at timestamptz,
                 version int, side text, compare_id uuid, old_version int, new_version int, recipe int,
                 storage_key text, wrapped_key bytea, aad text)
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select m.id, m.code, m.status, m.pages_done, fv.pages, f.id, a.email, vs.started_at, m.version,
         case when m.version = cv.old_version then 'old' else 'new' end, cv.id, cv.old_version, cv.new_version, cv.recipe,
         fv.storage_key, fv.wrapped_key, fv.aad
  from vdr.view_session vs join vdr.compare_visit cv on cv.id = vs.compare_id join vdr.marked_copy m on m.id = vs.copy_id
  join vdr.file f on f.id = vs.file_id join vdr.account a on a.id = vs.account_id
  join vdr.file_version fv on fv.file_id = f.id and fv.version = m.version
  where vs.id = s and vs.account_id = vdr.me()
    and vdr.can_compare_version(f.id, cv.old_version) and vdr.can_compare_version(f.id, cv.new_version)
$$;

revoke execute on function can_compare_version(uuid, int), comparable_versions(uuid), compare_sources(uuid, int, int),
  open_compare(uuid, int, int, int, inet, text), compare_copy(uuid) from public;
grant execute on function can_compare_version(uuid, int), comparable_versions(uuid), compare_sources(uuid, int, int),
  open_compare(uuid, int, int, int, inet, text), compare_copy(uuid) to vdr_app;
