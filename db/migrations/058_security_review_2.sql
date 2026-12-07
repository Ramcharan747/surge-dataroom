-- Security review, 23 Nov 2026, second round (Package V; SECURITY-REVIEW-2026-11-23.md in the briefs).
-- Functions, policies and grants only; no table or column changes, so it is safe to apply to the live
-- database at any time (each statement is a catalogue change; lock_timeout as the others).
--
--   1. can_read_version: a version from before a redaction of main is for staff who hold files.see_through
--      (M11). file_restore_version refuses one without it.
--   2. page_view: outside people only add reading records (L7). page_seen adds seconds to a page the visit
--      has (plain bug: seen() took any page number).
--   3. office_token_check: a NULL token hash is accepted only from the token's own account (L13); the
--      functions built on it refuse a NULL hash outright.
--   4. Staff lookups check the room (L14): file_group_can_edit, folder_group_level, folder_group_source,
--      folder_person_source, folder_group_level_in, folder_group_source_in.
--   5. audit_verify is for the owner only (L18); log() keeps its grant to the API and the worker (the API
--      writes fixed audit actions through it in about 50 places), but no longer to PUBLIC.
--   6. No function in vdr is executable by PUBLIC (L14): each one that was gets explicit grants to vdr_app
--      and vdr_worker instead, so nothing the API or worker does changes.
--   7. branch_view_as: staff View as on a branch queues the rendition's copy job, not main's (plain bug).
--   8. branch_audience_add: the person or firm must be in the file's room (plain bug).
set search_path = vdr, public;
set local lock_timeout = '3s';

-- ---------------------------------------------------------------- 1. versions from before a redaction
-- True when the caller may read version v of file f: staff in its room, and either no redaction of main came
-- after v, or the caller's role holds files.see_through. Outside people never read old versions this way.
create or replace function can_read_version(f uuid, v int) returns boolean
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select vdr.is_staff() and vdr.can_room(fl.room_id)
     and (vdr.can_in_room('files.see_through', fl.room_id)
          or not exists (select 1 from vdr.file_version x where x.file_id = f and x.version > v and x.source = 'redaction')
             and not exists (select 1 from vdr.redaction_box r where r.file_id = f and r.version > v))
  from vdr.file fl where fl.id = f
$$;

-- ---------------------------------------------------------------- 2. reading records: add only
drop policy if exists own_pages on page_view;
create policy own_pages_read on page_view for select
  using (exists (select 1 from view_session s where s.id = session_id and s.account_id = me()));
create policy own_pages_add on page_view for insert
  with check (exists (select 1 from view_session s where s.id = session_id and s.account_id = me()));
revoke update, delete on page_view from vdr_app;

-- The viewer says a page was on screen for `secs` more seconds. Only the visit's own person, only a page the
-- file (or the visit's branch rendition) has, 1 to 60 seconds at a time; seconds only ever grow.
create or replace function page_seen(s uuid, n int, secs int) returns void
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare vs view_session; lim int;
begin
  select * into vs from view_session where id = s and account_id = me();
  if not found then raise exception 'not allowed' using errcode = '42501'; end if;
  if secs is null or secs < 1 or secs > 60 then raise exception 'Seconds are 1 to 60' using errcode = '22023'; end if;
  lim := greatest(coalesce((select max(pages) from file_version where file_id = vs.file_id), 0),
                  coalesce((select pages from rendition where id = vs.rendition_id), 0));
  if n is null or n < 1 or n > lim then raise exception 'There is no such page' using errcode = '22023'; end if;
  insert into page_view (session_id, page_no, seconds) values (s, n, secs)
    on conflict (session_id, page_no) do update set seconds = page_view.seconds + excluded.seconds;
end $$;

-- ---------------------------------------------------------------- 3. Office tokens: no NULL hash
create or replace function office_token_check(p_id uuid, p_token_hash bytea default null)
  returns table (id uuid, account_id uuid, file_id uuid, mode text, origin text, label text, name text, email citext,
                 created_at timestamptz, expires_at timestamptz, session_hash bytea)
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select t.id, t.account_id, t.file_id, t.mode, t.origin, t.label, a.name, a.email, t.created_at, t.expires_at, t.session_hash
  from vdr.edit_token t
  join vdr.session s on s.token_hash = t.session_hash
  join vdr.account a on a.id = t.account_id
  join vdr.file fl on fl.id = t.file_id
  where t.id = p_id
    -- with the token: its hash must match. Without it: only the token's own person asks (their page checks
    -- whether the opening still holds Edit); a call with no identity and no hash gets nothing.
    and (case when p_token_hash is null then vdr.me() is not null and t.account_id = vdr.me() else t.token_hash = p_token_hash end)
    and t.mode = 'guest_edit' and t.expires_at > now()
    and s.revoked_at is null and s.expires_at > now()
    and not a.is_staff and a.status = 'active' and fl.status = 'published'
    and vdr.file_edit_core(t.file_id, t.account_id, vdr.groups_of(t.account_id))
    and (not fl.lined or exists (select 1 from vdr.branch_for(t.file_id, t.account_id) bf where bf.branch_id is null and not bf.held))
$$;

create or replace function office_source(p_id uuid, p_token_hash bytea)
  returns table (file_id uuid, room_id uuid, name text, version int, version_at timestamptz, kind text,
                 storage_key text, wrapped_key bytea, aad text, bytes bigint)
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select f.id, f.room_id, f.name, f.version, fv.created_at, fo.kind,
         coalesce(g.outside_key, fo.storage_key), coalesce(g.outside_wrapped, fo.wrapped_key),
         coalesce(g.outside_aad, fo.aad), coalesce(g.outside_bytes, fo.bytes)
  from vdr.office_token_check(p_id, p_token_hash) t
  join vdr.file f on f.id = t.file_id
  join vdr.file_version fv on fv.file_id = f.id and fv.version = f.version
  join vdr.file_original fo on fo.file_id = f.id and fo.version = f.version
  left join vdr.file_gate g on g.file_id = f.id and g.version = f.version
  where p_token_hash is not null
$$;

create or replace function guest_draft_get(p_id uuid, p_token_hash bytea) returns setof guest_draft
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select d.* from vdr.office_token_check(p_id, p_token_hash) t
  join vdr.guest_draft d on d.file_id = t.file_id and d.account_id = t.account_id
  join vdr.file f on f.id = t.file_id and f.version = d.base_version
  where p_token_hash is not null
$$;

create or replace function guest_draft_put(p_id uuid, p_token_hash bytea, p_base int, p_kind text, p_storage_key text, p_wrapped bytea,
                                           p_aad text, p_bytes bigint) returns timestamptz
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare t record; at timestamptz;
begin
  if p_token_hash is null then raise exception 'not allowed' using errcode = '42501'; end if;
  select * into t from office_token_check(p_id, p_token_hash);
  if not found or t.mode <> 'guest_edit' then raise exception 'not allowed' using errcode = '42501'; end if;
  insert into guest_draft (file_id, account_id, base_version, kind, storage_key, wrapped_key, aad, bytes)
    values (t.file_id, t.account_id, p_base, lower(p_kind), p_storage_key, p_wrapped, p_aad, p_bytes)
    on conflict (file_id, account_id) do update set base_version = excluded.base_version, kind = excluded.kind,
      storage_key = excluded.storage_key, wrapped_key = excluded.wrapped_key, aad = excluded.aad, bytes = excluded.bytes,
      updated_at = clock_timestamp()
    returning updated_at into at;
  return at;
end $$;

-- ---------------------------------------------------------------- 4. staff lookups check the room
create or replace function file_group_can_edit(f uuid, g uuid) returns boolean language sql stable security definer set search_path = vdr, pg_temp as $$
  select vdr.is_staff() and vdr.can_room(vdr.file_room(f)) and vdr.file_edit_core(f, null, array[g])
$$;
create or replace function folder_group_level(fo uuid, g uuid) returns text language sql stable security definer set search_path = vdr, pg_temp as $$
  select case when not vdr.is_staff() or not coalesce(vdr.can_room(vdr.folder_room(fo)), false) then null
              when vdr.folder_edit_core(fo, null, array[g]) then 'edit'
              else vdr.folder_level_core(fo, null, array[g])::text end
$$;
create or replace function folder_group_source(fo uuid, g uuid) returns uuid language sql stable security definer set search_path = vdr, pg_temp as $$
  select case when vdr.is_staff() and coalesce(vdr.can_room(vdr.folder_room(fo)), false) then (
    select c.id from vdr.folder_chain(fo) c join vdr.folder_perm p on p.folder_id = c.id
     where p.group_id = g and (p.ends_at is null or p.ends_at > now()) and (c.depth = 0 or p.subfolders) order by c.depth limit 1) end
$$;
create or replace function folder_person_source(fo uuid, acc uuid) returns uuid language sql stable security definer set search_path = vdr, pg_temp as $$
  select case when vdr.is_staff() and coalesce(vdr.can_room(vdr.folder_room(fo)), false) then (
    select c.id from vdr.folder_chain(fo) c join vdr.folder_person_perm p on p.folder_id = c.id
     where p.account_id = acc and (p.ends_at is null or p.ends_at > now()) and (c.depth = 0 or p.subfolders) order by c.depth limit 1) end
$$;
create or replace function folder_group_level_in(fo uuid, g uuid) returns text language sql stable security definer set search_path = vdr, pg_temp as $$
  select case when not vdr.is_staff() or not coalesce(vdr.can_room(vdr.folder_room(fo)), false) then null
              when vdr.folder_walk_edit(fo, null, array[g], true) then 'edit'
              else vdr.folder_walk_level(fo, null, array[g], true)::text end
$$;
create or replace function folder_group_source_in(fo uuid, g uuid) returns uuid language sql stable security definer set search_path = vdr, pg_temp as $$
  select case when vdr.is_staff() and coalesce(vdr.can_room(vdr.folder_room(fo)), false) then (
    select c.id from vdr.folder_chain(fo) c join vdr.folder_perm p on p.folder_id = c.id
     where p.group_id = g and (p.ends_at is null or p.ends_at > now()) and p.subfolders order by c.depth limit 1) end
$$;

-- ---------------------------------------------------------------- 7, 8 and the restore (1): as before, with the fixes
create or replace function branch_view_as(f uuid, b uuid, st uuid default null, client_ip inet default null, agent text default null,
                               p_rendition uuid default null)
  returns table (session_id uuid, copy_id uuid, code char(8), copy_status text, pages_done int, reused boolean,
                 rendition_id uuid, state_id uuid)
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare fl file; br branch; s branch_state; rn rendition; c marked_copy; src marked_copy; sid uuid; again boolean := true; cid uuid;
begin
  select * into fl from file where id = f;
  if not found or me() is null or not is_staff() or not can_room(fl.room_id) then
    raise exception 'not found' using errcode = '42704';
  end if;
  select * into br from branch x where x.id = b and x.file_id = f;
  if not found then raise exception 'not found' using errcode = '42704'; end if;
  if p_rendition is not null then                     -- a version from the history (preview): a recipe of this branch's own layers
    select * into rn from rendition x where x.id = p_rendition and x.file_id = f;
    if not found then raise exception 'not found' using errcode = '42704'; end if;
    if exists (select 1 from unnest(rn.layers) u(l) left join file_layer lay on lay.id = u.l
               where lay.id is null or lay.branch_id is null
                  or lay.branch_id not in (with recursive up as (select x.id, x.parent_id from branch x where x.id = b
                                                                union all select p.id, p.parent_id from branch p join up on p.id = up.parent_id)
                                          select up.id from up)) then
      raise exception 'That is not a version of this branch' using errcode = '22023';
    end if;
  elsif st is null then
    select * into s from branch_state x where x.branch_id = b and x.status = 'live';
    if not found then raise exception 'This branch has nothing live yet' using errcode = '55000'; end if;
  else
    select * into s from branch_state x where x.id = st and x.branch_id = b;
    if not found then raise exception 'not found' using errcode = '42704'; end if;
  end if;
  if p_rendition is null and s.rendition_id is null then
    if s.status = 'needs_update' then raise exception 'Some marks have to be placed again first' using errcode = '55000'; end if;
    if s.status in ('superseded', 'discarded', 'live') then raise exception 'That state has no rendition' using errcode = '55000'; end if;
    return query select null::uuid, null::uuid, null::char(8), 'preparing'::text, 0, false, null::uuid, s.id;
    return;
  end if;
  if p_rendition is null then
    select * into rn from rendition x where x.id = s.rendition_id;
  end if;
  if rn.status = 'failed' and rn.blob_key is null then
    raise exception 'This rendition could not be built' using errcode = '55000';
  end if;
  if rn.blob_key is null or rn.status <> 'ready' then
    perform pg_advisory_xact_lock(hashtext('rendition' || rn.id::text));
    if not exists (select 1 from job j where j.kind = 'build_rendition' and j.status in ('queued', 'running') and j.payload->>'rendition' = rn.id::text) then
      insert into job (kind, file_id, payload, priority) values ('build_rendition', f, jsonb_build_object('rendition', rn.id), 10);
    else
      update job j set priority = 10 where j.kind = 'build_rendition' and j.status = 'queued' and j.payload->>'rendition' = rn.id::text and j.priority > 10;
    end if;
    return query select null::uuid, null::uuid, null::char(8), 'preparing'::text, 0, false, rn.id, case when p_rendition is null then s.id end;
    return;
  end if;
  perform pg_advisory_xact_lock(hashtext(f::text || me()::text));
  select * into c from marked_copy m where m.file_id = f and m.version = rn.base_version and m.rendition_id = rn.id and m.account_id = me();
  if not found then
    again := false;
    select * into src from marked_copy m where m.file_id = f and m.account_id = me() and m.status = 'ready' and m.version <= rn.base_version
      order by m.version desc, m.created_at desc limit 1;
    if src.id is not null and to_regprocedure('vdr.rendition_carry_copy(uuid, uuid, integer)') is not null then
      execute 'select vdr.rendition_carry_copy($1, $2, 10)' into cid using src.id, rn.id;     -- Package F, once merged
      select * into c from marked_copy where id = cid;
    else
      insert into marked_copy (file_id, version, code, rendition_id, account_id, assigned_at)
        values (f, rn.base_version, new_code(), rn.id, me(), now()) returning * into c;
      insert into job (kind, file_id, payload, priority) values ('rendition_copy', f, jsonb_build_object('copy', c.id), 10);
    end if;
  elsif c.status = 'failed' then
    update marked_copy set status = 'queued', pages_done = 0 where id = c.id returning * into c;
    insert into job (kind, file_id, payload, priority) values ('rendition_copy', f, jsonb_build_object('copy', c.id), 10);
  end if;
  if c.status <> 'ready' then perform hurry_copy(c.id); end if;
  insert into view_session (code, account_id, file_id, copy_id, ip, user_agent, rendition_id)
    values (c.code, me(), f, c.id, client_ip, agent, rn.id) returning id into sid;
  perform log('branch.viewed_as', fl.room_id, jsonb_build_object('file', f, 'branch', b, 'state', case when p_rendition is null then s.id end, 'seq', case when p_rendition is null then s.seq end,
                                                                'preview', p_rendition is not null,
                                                                'rendition', rn.id, 'session', sid, 'copy', c.id));
  return query select sid, c.id, c.code, c.status, c.pages_done, again, rn.id, case when p_rendition is null then s.id end;
end $$;

create or replace function file_restore_version(f uuid, v int, p_note text default null) returns int
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare fl file; old file_version; n int;
begin
  select * into fl from file where id = f;
  if not found or not is_staff() or not can_room(fl.room_id) then raise exception 'not found' using errcode = '42704'; end if;
  if not can_in_room('files.upload', fl.room_id) then raise exception 'Your role cannot upload files' using errcode = '42501'; end if;
  select * into old from file_version where file_id = f and version = v;
  if not found then raise exception 'not found' using errcode = '42704'; end if;
  if v = fl.version then raise exception 'That is already the current version' using errcode = '55000'; end if;
  if not can_read_version(f, v) then
    raise exception 'Your role cannot see through redactions, and version % is from before one', v using errcode = '42501';
  end if;
  n := add_version(f, old.pages, old.bytes, old.sha256, old.storage_key, old.wrapped_key, old.aad, old.check_report, 'restore',
                   coalesce(nullif(btrim(p_note), ''), 'Restored v' || v));
  update file_version set restored_from = v where file_id = f and version = n;
  insert into file_original (file_id, version, kind, storage_key, wrapped_key, aad, bytes, sha256)
    select file_id, n, kind, storage_key, wrapped_key, aad, bytes, sha256 from file_original where file_id = f and version = v;
  insert into sheet_layout (file_id, version, storage_key, wrapped_key, aad, sheets, names)
    select file_id, n, storage_key, wrapped_key, aad, sheets, names from sheet_layout where file_id = f and version = v and rendition_id is null;
  -- file_gate_default (020) made the new version's gate row as not scanned: it gets the old version's
  -- record (the same bytes were checked), which also queues reading its text (025's file_gate_text).
  update file_gate g set scan = o.scan, scan_engine = o.scan_engine, scan_ms = o.scan_ms, scanned_at = o.scanned_at,
                         scrubbed = o.scrubbed, flags = o.flags, outside_key = o.outside_key, outside_wrapped = o.outside_wrapped,
                         outside_aad = o.outside_aad, outside_bytes = o.outside_bytes, recorded_at = o.recorded_at
    from file_gate o where o.file_id = f and o.version = v and g.file_id = f and g.version = n;
  perform log('file.version_restored', fl.room_id, jsonb_build_object('file', f, 'name', fl.name, 'from', v, 'version', n));
  return n;
end $$;

create or replace function branch_audience_add(f uuid, b uuid, who uuid default null, firm uuid default null, grp uuid default null) returns uuid
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare fl file; br branch; id_ uuid; clash text;
begin
  select * into fl from file where id = f;
  if not found or not can_room(fl.room_id) then raise exception 'not found' using errcode = '42704'; end if;
  perform branch_need('branches.manage', fl.room_id);
  if b is not null then
    select * into br from branch where id = b and file_id = f for update;
    if not found then raise exception 'not found' using errcode = '42704'; end if;
    if br.removed_at is not null then raise exception 'That branch was removed' using errcode = '55000'; end if;
  end if;
  if num_nonnulls(who, firm, grp) <> 1 then raise exception 'one person, firm or group' using errcode = '22023'; end if;
  if who is not null and exists (select 1 from account where id = who and is_staff) then
    raise exception 'People on the Surge team always see main' using errcode = '22023';
  end if;
  if firm is not null and exists (select 1 from account where org_id = firm and is_staff) then
    raise exception 'People on the Surge team always see main' using errcode = '22023';
  end if;
  if who is not null and not exists (select 1 from membership m join room_group g on g.id = m.group_id
                                     where m.account_id = who and g.room_id = fl.room_id and m.status <> 'removed') then
    raise exception 'That person is not in this room' using errcode = '22023';
  end if;
  if firm is not null and not exists (select 1 from membership m join room_group g on g.id = m.group_id join account a on a.id = m.account_id
                                      where a.org_id = firm and g.room_id = fl.room_id and m.status <> 'removed') then
    raise exception 'That firm is not in this room' using errcode = '22023';
  end if;
  if grp is not null and not exists (select 1 from room_group where id = grp and room_id = fl.room_id) then
    raise exception 'That group is not in this room' using errcode = '22023';
  end if;
  perform pg_advisory_xact_lock(hashtext('branch_audience' || f::text));
  select string_agg(coalesce(a.name, o.name, g.name), ', ') into clash from branch_audience x
    left join account a on a.id = x.account_id left join org o on o.id = x.org_id left join room_group g on g.id = x.group_id
   where x.file_id = f and x.removed_at is null
     and (x.account_id = who or x.org_id = firm or x.group_id = grp);
  if clash is not null then
    raise exception '% is already on a line of this file; move them instead', clash using errcode = '23505';
  end if;
  insert into branch_audience (file_id, branch_id, account_id, org_id, group_id, added_by)
    values (f, b, who, firm, grp, me()) returning id into id_;
  if grp is not null then
    select string_agg(h.name, ', ' order by h.name) into clash from branch_held(f) h
     where exists (select 1 from membership m where m.group_id = grp and m.account_id = h.account_id);
    if clash is not null then
      raise exception 'That would put % on two lines of this file. Set them apart first.', clash using errcode = '23505';
    end if;
  end if;
  perform log('branch.audience_added', fl.room_id, jsonb_build_object('file', f, 'branch', b, 'entry', id_,
              'account', who, 'org', firm, 'group', grp));
  return id_;
end $$;

-- ---------------------------------------------------------------- 5, 6. grants
-- Every function of the schema that PUBLIC could run keeps running for the API and the worker (they were
-- PUBLIC's members), and for nobody else. audit_verify is left to its owner.
do $$
declare r record;
begin
  for r in select p.oid::regprocedure as sig, p.proname
             from pg_proc p
            where p.pronamespace = 'vdr'::regnamespace and p.prokind in ('f', 'p')
              and (p.proacl is null or exists (select 1 from aclexplode(p.proacl) a where a.grantee = 0 and a.privilege_type = 'EXECUTE'))
  loop
    execute format('revoke execute on function %s from public', r.sig);
    if r.proname not in ('audit_verify') then
      execute format('grant execute on function %s to vdr_app, vdr_worker', r.sig);
    end if;
  end loop;
end $$;
revoke execute on function audit_verify() from vdr_app, vdr_worker;
revoke all on function can_read_version(uuid, int), page_seen(uuid, int, int) from public;
grant execute on function can_read_version(uuid, int) to vdr_app;
grant execute on function page_seen(uuid, int, int) to vdr_app;

-- ---------------------------------------------------------------- the grid card carries no person (L15)
-- The grid card was drawn from the first ready marked copy of the version and shown to everyone, so a leaked
-- card could name the wrong person. It is now drawn from the clean page at 240 px (body text is a grey blur):
-- what to draw it from, for the caller. Main's version for staff and people on main; the caller's own line's
-- rendition for someone on a branch (none while they are held or it is being prepared).
create or replace function file_card_source(fi uuid)
  returns table (version int, rendition_id uuid, storage_key text, wrapped_key bytea, aad text)
  language plpgsql stable security definer set search_path = vdr, pg_temp as $$
declare f file; r uuid; rn rendition;
begin
  select * into f from file x where x.id = fi and x.status not in ('removed', 'blocked', 'checking');
  if not found or not (can_room(f.room_id) or (f.status = 'published' and can_view_file(f.id))) then return; end if;
  r := case when f.lined and not is_staff() then (my_line(fi)).rendition_id else main_rendition() end;
  if r is null then return; end if;
  if r = main_rendition() then
    return query select fv.version, null::uuid, fv.storage_key, fv.wrapped_key, fv.aad
      from file_version fv where fv.file_id = fi and fv.version = f.version
       and not exists (select 1 from file_gate g where g.file_id = fi and g.version = f.version and g.scan <> 'clean');
  else
    select * into rn from rendition x where x.id = r;
    if found then return query select rn.base_version, rn.id, null::text, null::bytea, null::text; end if;
  end if;
end $$;
revoke all on function file_card_source(uuid) from public;
grant execute on function file_card_source(uuid) to vdr_app;
