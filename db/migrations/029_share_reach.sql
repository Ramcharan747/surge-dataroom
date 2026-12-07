set search_path = vdr, public;

-- 029: how far a folder grant reaches (13 Nov 2026, Ram: "as in Notion, a page shared carries down to
-- its sub-pages unless you limit it").
--
-- Every entry on a folder, for a firm (folder_perm) or for one person (folder_person_perm), now says
-- whether it carries down to the folders inside:
--   subfolders = true   the folder and every folder inside it, and anything added later (as before);
--   subfolders = false  only the files directly in that folder. Folders inside it keep their own
--                       access, as if this entry were not there.
-- Files added to the folder later are covered either way. Existing entries keep today's behaviour
-- (true). The one rule for folders (folder_level_core, folder_edit_core) reads an entry for a folder
-- only when it is that folder's own entry or it carries down; every door (row-level security, the
-- viewer, the Office editor, search, share links) goes through those two, so they all agree.
--
-- Share links to a folder carry the reach too: the entries a link gives have the link's reach, and
-- changing it moves them, like the level and the end date.

alter table folder_perm add column subfolders boolean not null default true;
alter table folder_person_perm add column subfolders boolean not null default true;
alter table share_link add column subfolders boolean not null default true;
alter table share_link add constraint link_reach_is_folder check (subfolders or folder_id is not null);

-- ---------------------------------------------------------------- the walk up the tree
-- What a person (acc, may be null) with these groups gets on a folder. With inside = true: what a
-- folder placed directly inside fo would get from fo and the folders above it, so only entries that
-- carry down count. Internal: not callable by the API role.
create function folder_walk_level(fo uuid, acc uuid, grps uuid[], inside boolean) returns access_level
  language plpgsql stable security definer set search_path = vdr, pg_temp as $$
declare rm uuid; lvl access_level;
begin
  select room_id into rm from folder where id = fo and removed_at is null;
  if not found then return null; end if;
  if not exists (select 1 from room_group g where g.id = any(grps) and g.room_id = rm) then return null; end if;
  if acc is not null then
    select p.level into lvl from folder_chain(fo) c join folder_person_perm p on p.folder_id = c.id and p.account_id = acc
     where (p.ends_at is null or p.ends_at > now()) and (p.subfolders or (c.depth = 0 and not inside))
     order by c.depth limit 1;
    if found then return lvl; end if;
  end if;
  select max(n.level) into lvl from (
    select distinct on (p.group_id) p.level from folder_chain(fo) c join folder_perm p on p.folder_id = c.id
     where p.group_id = any(grps) and (p.ends_at is null or p.ends_at > now()) and (p.subfolders or (c.depth = 0 and not inside))
     order by p.group_id, c.depth) n;
  return lvl;
end $$;

create function folder_walk_edit(fo uuid, acc uuid, grps uuid[], inside boolean) returns boolean
  language plpgsql stable security definer set search_path = vdr, pg_temp as $$
declare e boolean;
begin
  if folder_walk_level(fo, acc, grps, inside) is distinct from 'view' then return false; end if;
  if acc is not null then
    select p.can_edit into e from folder_chain(fo) c join folder_person_perm p on p.folder_id = c.id and p.account_id = acc
     where (p.ends_at is null or p.ends_at > now()) and (p.subfolders or (c.depth = 0 and not inside))
     order by c.depth limit 1;
    if found then return e; end if;
  end if;
  return coalesce((select bool_or(n.can_edit) from (
    select distinct on (p.group_id) p.level, p.can_edit from folder_chain(fo) c join folder_perm p on p.folder_id = c.id
     where p.group_id = any(grps) and (p.ends_at is null or p.ends_at > now()) and (p.subfolders or (c.depth = 0 and not inside))
     order by p.group_id, c.depth) n where n.level = 'view'), false);
end $$;

-- The single rule for folders, as in 014 and 016, now with the reach.
create or replace function folder_level_core(fo uuid, acc uuid, grps uuid[]) returns access_level
  language sql stable security definer set search_path = vdr, pg_temp as
  $$ select vdr.folder_walk_level(fo, acc, grps, false) $$;
create or replace function folder_edit_core(fo uuid, acc uuid, grps uuid[]) returns boolean
  language sql stable security definer set search_path = vdr, pg_temp as
  $$ select vdr.folder_walk_edit(fo, acc, grps, false) $$;

-- Same as 014, with the person's own folder entry counted only where it reaches the file's folder.
create or replace function file_edit_core(f uuid, acc uuid, grps uuid[]) returns boolean
  language plpgsql stable security definer set search_path = vdr, pg_temp as $$
declare fl record; st file_setting; p record;
begin
  if file_level_core(f, acc, grps) is distinct from 'view' then return false; end if;
  select id, folder_id into fl from file where id = f;
  select * into st from file_setting where file_id = f;
  if acc is not null then
    select x.can_edit into p from file_perm x where x.file_id = f and x.account_id = acc and not x.hidden and (x.ends_at is null or x.ends_at > now());
    if found then return p.can_edit; end if;
    -- set apart from the firm on the folder, and the file says nothing for the firm: the person's entry decides
    if not coalesce(st.restricted, false)
       and not exists (select 1 from file_perm e where e.file_id = f and e.group_id = any(grps) and not e.hidden and (e.ends_at is null or e.ends_at > now()))
       and exists (select 1 from folder_chain(fl.folder_id) c join folder_person_perm pp on pp.folder_id = c.id and pp.account_id = acc
                   where c.depth = 0 or pp.subfolders) then
      return folder_edit_core(fl.folder_id, acc, grps);
    end if;
  end if;
  return coalesce((
    select bool_or(case when e.file_id is not null then e.can_edit
                        else not coalesce(st.restricted, false) and folder_edit_core(fl.folder_id, null, array[g.id]) end)
    from unnest(grps) as g(id)
    left join file_perm e on e.file_id = f and e.group_id = g.id and not e.hidden and (e.ends_at is null or e.ends_at > now())), false);
end $$;

-- Where a firm's or a person's access on a folder comes from: the nearest folder (this one or above)
-- with an entry that reaches it. Staff only, as in 016.
create or replace function folder_group_source(fo uuid, g uuid) returns uuid language sql stable security definer set search_path = vdr, pg_temp as $$
  select case when vdr.is_staff() then (
    select c.id from vdr.folder_chain(fo) c join vdr.folder_perm p on p.folder_id = c.id
     where p.group_id = g and (p.ends_at is null or p.ends_at > now()) and (c.depth = 0 or p.subfolders) order by c.depth limit 1) end
$$;
create or replace function folder_person_source(fo uuid, acc uuid) returns uuid language sql stable security definer set search_path = vdr, pg_temp as $$
  select case when vdr.is_staff() then (
    select c.id from vdr.folder_chain(fo) c join vdr.folder_person_perm p on p.folder_id = c.id
     where p.account_id = acc and (p.ends_at is null or p.ends_at > now()) and (c.depth = 0 or p.subfolders) order by c.depth limit 1) end
$$;

-- What a folder directly inside fo gets for one firm from above ('upload', 'view', 'edit' or null), and
-- from where: "Same as {folder}" on a folder inside, and what "Restore" gives back. Staff only.
create function folder_group_level_in(fo uuid, g uuid) returns text language sql stable security definer set search_path = vdr, pg_temp as $$
  select case when not vdr.is_staff() then null
              when vdr.folder_walk_edit(fo, null, array[g], true) then 'edit'
              else vdr.folder_walk_level(fo, null, array[g], true)::text end
$$;
create function folder_group_source_in(fo uuid, g uuid) returns uuid language sql stable security definer set search_path = vdr, pg_temp as $$
  select case when vdr.is_staff() then (
    select c.id from vdr.folder_chain(fo) c join vdr.folder_perm p on p.folder_id = c.id
     where p.group_id = g and (p.ends_at is null or p.ends_at > now()) and p.subfolders order by c.depth limit 1) end
$$;

-- ---------------------------------------------------------------- portfolio company uploads
-- Same as 014, except that a company given its upload folder for files only uploads into that folder:
-- the month folder made inside it would not carry the grant, so they could not upload there.
create or replace function upload_target(fo uuid) returns uuid language plpgsql security definer set search_path = vdr, pg_temp as $$
declare f record; month text := to_char(now(), 'YYYY-MM'); sub uuid;
begin
  select fl.id, fl.room_id, fl.is_inbox, fl.parent_id, r.kind into f from folder fl join room r on r.id = fl.room_id
   where fl.id = fo and fl.removed_at is null;
  if not found then raise exception 'not allowed' using errcode = '42501'; end if;
  if f.kind <> 'portfolio' or not f.is_inbox or f.parent_id is not null or is_staff() or not can_upload(fo) then return fo; end if;
  if folder_walk_level(fo, me(), groups_of(me()), true) is distinct from 'upload' then return fo; end if;
  select id into sub from folder where parent_id = fo and name = month and removed_at is null;
  if not found then
    insert into folder (room_id, parent_id, name, position, is_inbox)
      values (f.room_id, fo, month, (select coalesce(max(position), 0) + 1 from folder where parent_id = fo), true) returning id into sub;
    perform log('folder.created', f.room_id, jsonb_build_object('folder', sub, 'name', month, 'automatic', true));
  end if;
  return sub;
end $$;

-- ---------------------------------------------------------------- share links to a folder
-- The reach is part of what a link gives. Changing it is an edit like the level (same permission, same
-- edited_by / edited_at stamp, logged with from and to). Same as 019 otherwise.
create or replace function share_link_change_check() returns trigger language plpgsql set search_path = vdr, pg_temp as $$
begin
  if current_user <> 'vdr_app' then return new; end if;
  if (new.id, new.room_id, new.file_id, new.folder_id, new.token_hash, new.audience, new.source, new.created_by, new.created_at,
      new.claimed_by, new.claimed_at)
     is distinct from (old.id, old.room_id, old.file_id, old.folder_id, old.token_hash, old.audience, old.source, old.created_by, old.created_at,
      old.claimed_by, old.claimed_at) then
    raise exception 'not allowed' using errcode = '42501';
  end if;
  if new.off_at is not null and old.off_at is null then              -- turning off: now, by me
    new.off_at := now(); new.off_by := me();
  elsif new.off_at is not null then
    new.off_at := old.off_at; new.off_by := old.off_by;
  else
    new.off_by := null;
  end if;
  new.edited_by := old.edited_by; new.edited_at := old.edited_at;
  if (new.level, new.domain, new.ends_at, new.subfolders) is distinct from (old.level, old.domain, old.ends_at, old.subfolders)
     or (old.off_at is not null and new.off_at is null) then
    new.edited_by := me(); new.edited_at := clock_timestamp();
  end if;
  return new;
end $$;

create or replace function link_audit(l share_link, extra jsonb) returns jsonb language sql stable security definer set search_path = vdr, pg_temp as $$
  select jsonb_build_object('link', l.id, 'file', l.file_id, 'folder', l.folder_id,
                            'name', coalesce((select name from file where id = l.file_id), (select name from folder where id = l.folder_id)),
                            'audience', l.audience, 'domain', l.domain, 'level', l.level, 'source', l.source,
                            'creator_id', l.created_by, 'creator', c.name, 'creator_email', c.email, 'created_at', l.created_at)
         || case when l.folder_id is not null then jsonb_build_object('subfolders', l.subfolders) else '{}'::jsonb end || extra
  from account c where c.id = l.created_by
$$;

create or replace function share_link_after() returns trigger language plpgsql security definer set search_path = vdr, pg_temp as $$
declare n int := 0; k int := 0; ch jsonb := '{}'; who uuid := me();
begin
  if tg_op = 'INSERT' then
    perform log('link.created', new.room_id, link_audit(new, jsonb_build_object('ends_at', new.ends_at)));
    return null;
  end if;
  perform set_config('vdr.link_sys', new.id::text, true);         -- the link's own changes are not "by hand"
  if new.off_at is not null and old.off_at is null then
    delete from file_perm where link_id = new.id;
    get diagnostics n = row_count;
    delete from folder_person_perm where link_id = new.id;
    get diagnostics k = row_count;
    perform log('link.off', new.room_id, link_audit(new, jsonb_build_object('off_by_id', new.off_by,
      'off_by', (select name from account where id = new.off_by), 'people', n + k)));
  end if;
  if new.level is distinct from old.level then
    update file_perm set can_edit = new.level = 'edit' where link_id = new.id;
    get diagnostics n = row_count;
    update folder_person_perm set can_edit = new.level = 'edit' where link_id = new.id;
    get diagnostics k = row_count;
    ch := ch || jsonb_build_object('level', jsonb_build_object('from', old.level, 'to', new.level, 'people', n + k));
  end if;
  if new.subfolders is distinct from old.subfolders then
    update folder_person_perm set subfolders = new.subfolders where link_id = new.id;
    get diagnostics k = row_count;
    ch := ch || jsonb_build_object('subfolders', jsonb_build_object('from', old.subfolders, 'to', new.subfolders, 'people', k));
  end if;
  if new.ends_at is distinct from old.ends_at then
    update file_perm set ends_at = new.ends_at where link_id = new.id;
    update folder_person_perm set ends_at = new.ends_at where link_id = new.id;
    ch := ch || jsonb_build_object('ends_at', jsonb_build_object('from', old.ends_at, 'to', new.ends_at));
  end if;
  if new.domain is distinct from old.domain then
    delete from file_perm p using account a where p.link_id = new.id and a.id = p.account_id and lower(split_part(a.email, '@', 2)) <> new.domain;
    get diagnostics n = row_count;
    delete from folder_person_perm p using account a where p.link_id = new.id and a.id = p.account_id and lower(split_part(a.email, '@', 2)) <> new.domain;
    get diagnostics k = row_count;
    ch := ch || jsonb_build_object('domain', jsonb_build_object('from', old.domain, 'to', new.domain, 'people', n + k));
  end if;
  if ch <> '{}' then
    perform log('link.changed', new.room_id, link_audit(new, jsonb_build_object('changes', ch, 'changed_by_id', who,
      'changed_by', (select name from account where id = who), 'ends_at', new.ends_at, 'was', old.ends_at)));
  end if;
  if new.off_at is null and old.off_at is not null then
    if new.file_id is not null then
      insert into file_perm (file_id, account_id, level, can_edit, hidden, ends_at, created_by, link_id)
        select new.file_id, u.account_id, 'view', new.level = 'edit', false, new.ends_at, new.created_by, new.id
          from share_link_use u join account a on a.id = u.account_id
         where u.link_id = new.id and u.granted and u.removed_at is null
           and (new.domain is null or lower(split_part(a.email, '@', 2)) = new.domain)
        on conflict (file_id, account_id) where account_id is not null do nothing;   -- an entry staff set meanwhile wins
    else
      insert into folder_person_perm (folder_id, account_id, level, can_edit, set_by, ends_at, link_id, subfolders)
        select new.folder_id, u.account_id, 'view', new.level = 'edit', new.created_by, new.ends_at, new.id, new.subfolders
          from share_link_use u join account a on a.id = u.account_id
         where u.link_id = new.id and u.granted and u.removed_at is null
           and (new.domain is null or lower(split_part(a.email, '@', 2)) = new.domain)
        on conflict (folder_id, account_id) do nothing;
    end if;
    get diagnostics n = row_count;
    perform log('link.on', new.room_id, link_audit(new, jsonb_build_object('on_by_id', who,
      'on_by', (select name from account where id = who), 'people', n, 'was_off_by', (select name from account where id = old.off_by))));
  end if;
  perform set_config('vdr.link_sys', '', true);
  return null;
end $$;

-- Same as 019, with the folder entry carrying the link's reach. Someone who already has the link's
-- level on the folder gets no entry only if what they have also reaches as far: for a link to the
-- folder and everything inside, the folders inside must be open to them too.
create or replace function link_redeem(l share_link, acc uuid) returns void language plpgsql security definer set search_path = vdr, pg_temp as $$
declare g uuid; gname text; grps uuid[]; have access_level; have_edit boolean; enough boolean; manual boolean; given boolean := false;
        first boolean; days int; a account;
begin
  select * into a from account where id = acc;
  if not exists (select 1 from membership m join room_group rg on rg.id = m.group_id
                 where rg.room_id = l.room_id and m.account_id = acc and m.status in ('invited', 'active')) then
    select id into g from room_group where room_id = l.room_id and for_links;
    if g is null then
      select coalesce(r.default_access_days, s.default_access_days) into days from room r, app_settings s where r.id = l.room_id;
      gname := 'Shared by link';
      if exists (select 1 from room_group where room_id = l.room_id and name = gname) then gname := 'Shared by link (people)'; end if;
      insert into room_group (room_id, name, access_ends_at, requires_terms, for_links)
        values (l.room_id, gname, now() + make_interval(days => days), true, true) returning id into g;
    end if;
    insert into membership (group_id, account_id, invited_by) values (g, acc, l.created_by)
      on conflict (group_id, account_id) do update set status = 'invited', terms_accepted_at = null where membership.status = 'removed';
  end if;
  select coalesce(array_agg(m.group_id), '{}') into grps from membership m join room_group rg on rg.id = m.group_id
   where rg.room_id = l.room_id and m.account_id = acc and m.status in ('invited', 'active');

  if l.file_id is not null then
    -- what they have without any entry this link made
    have := file_level_core(l.file_id, acc, grps);
    have_edit := file_edit_core(l.file_id, acc, grps);
    if exists (select 1 from file_perm p where p.file_id = l.file_id and p.account_id = acc and p.link_id = l.id) then
      given := true;
    else
      enough := have >= 'view' and (l.level = 'view' or have_edit);
      manual := exists (select 1 from file_perm p where p.file_id = l.file_id and p.account_id = acc and p.link_id is null);
      if not coalesce(enough, false) and not manual then
        insert into file_perm (file_id, account_id, level, can_edit, hidden, ends_at, created_by, link_id)
          values (l.file_id, acc, 'view', l.level = 'edit', false, l.ends_at, l.created_by, l.id)
          on conflict (file_id, account_id) where account_id is not null
          do update set level = 'view', can_edit = excluded.can_edit, hidden = false, ends_at = excluded.ends_at, link_id = excluded.link_id;
        given := true;
      end if;
    end if;
  else
    have := folder_level_core(l.folder_id, acc, grps);
    have_edit := folder_edit_core(l.folder_id, acc, grps);
    if exists (select 1 from folder_person_perm p where p.folder_id = l.folder_id and p.account_id = acc and p.link_id = l.id) then
      given := true;
    else
      enough := have >= 'view' and (l.level = 'view' or have_edit);
      if l.subfolders and coalesce(enough, false) then
        enough := folder_walk_level(l.folder_id, acc, grps, true) >= 'view'
                  and (l.level = 'view' or folder_walk_edit(l.folder_id, acc, grps, true));
      end if;
      manual := exists (select 1 from folder_person_perm p where p.folder_id = l.folder_id and p.account_id = acc and p.link_id is null);
      if not coalesce(enough, false) and not manual then
        insert into folder_person_perm (folder_id, account_id, level, can_edit, set_by, ends_at, link_id, subfolders)
          values (l.folder_id, acc, 'view', l.level = 'edit', l.created_by, l.ends_at, l.id, l.subfolders)
          on conflict (folder_id, account_id) do update set level = 'view', can_edit = excluded.can_edit, set_by = excluded.set_by,
                                                            set_at = now(), ends_at = excluded.ends_at, link_id = excluded.link_id,
                                                            subfolders = excluded.subfolders;
        given := true;
      end if;
    end if;
  end if;

  first := not exists (select 1 from share_link_use where link_id = l.id and account_id = acc);
  insert into share_link_use (link_id, account_id, granted) values (l.id, acc, given)
    on conflict (link_id, account_id) do update set last_at = now(), uses = share_link_use.uses + 1,
                                                    granted = share_link_use.granted or excluded.granted;
  if l.audience = 'one' and l.claimed_by is null then
    update share_link set claimed_by = acc, claimed_at = now() where id = l.id;
  end if;
  insert into audit (actor_id, room_id, action, detail)
    values (acc, l.room_id, case when first then 'link.claimed' else 'link.used' end,
            link_audit(l, jsonb_build_object('email', a.email, 'person', a.name, 'granted', given,
                                             'locked', l.audience = 'one')));
end $$;

-- ---------------------------------------------------------------- grants
revoke execute on function folder_walk_level(uuid, uuid, uuid[], boolean), folder_walk_edit(uuid, uuid, uuid[], boolean) from public, vdr_app;
revoke execute on function folder_group_level_in(uuid, uuid), folder_group_source_in(uuid, uuid) from public;
grant execute on function folder_group_level_in(uuid, uuid), folder_group_source_in(uuid, uuid) to vdr_app;
