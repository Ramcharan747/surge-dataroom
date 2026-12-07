-- What the branch screens (Package J) need of the server, and Ram's decisions of 16 Nov (Package I,
-- docs/BRANCH_API.md version 3).
--
--   1. No approval for edits ("No, history is enough"). An edit on a branch follows the normal publish rule
--      only: branch_draft never makes a needs_approval state, publishing never asks for a second person,
--      and the approve / send back functions are gone. Open needs_approval states become drafts. When
--      Package F's builder is installed (migration 044: branch_publish_core, branch_rebase_draft), those
--      two are replaced here too without the approval check; without it, 041's branch_publish is. Follow
--      main still needs a second person (unchanged).
--   2. See through is the role permission files.see_through ("See through redactions", after
--      files.redact), team only, given to Admin and to every role that can redact. It replaces 048's
--      branches.see_through (never deployed). A look is an audit line, not a history entry.
--   3. Main's versions: a version can be restored. Restoring makes a new version (source 'restore',
--      restored_from) with the same stored file, its gate record, original and sheet layout; nothing is
--      deleted or rewritten. Needs files.upload, as a new version does.
--
-- Safe on the live database: functions replaced or added; one nullable column on file_version
-- (catalogue only); the file_version source check gains 'restore' (validated against existing rows, a
-- scan of a small table); grantable_perms() and staff_role (a handful of rows) as 040 and 048 did; open
-- needs_approval states (none can exist today: no route makes an edit) become drafts. lock_timeout as the others.
set search_path = vdr, public;
set local lock_timeout = '3s';

-- ---------------------------------------------------------------- 1. no approval for edits
create or replace function branch_draft(b uuid, base int default null) returns uuid
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare br branch := branch_for_change(b); par branch_state; v int; own uuid[]; st uuid; seq_ int; bad text;
begin
  if br.parent_id is not null then
    select * into par from branch_state where branch_id = br.parent_id and status = 'live';
    if not found then raise exception 'The branch above has nothing live yet' using errcode = '55000'; end if;
    if base is not null and base <> par.base_version then
      raise exception 'A child is on its parent''s version, v%', par.base_version using errcode = '22023';
    end if;
    v := par.base_version;
  else
    v := coalesce(base, (select base_version from branch_state where branch_id = b and status = 'live'),
                  (select version from file where id = br.file_id));
  end if;
  if not exists (select 1 from file_version where file_id = br.file_id and version = v) then
    raise exception 'There is no version %', v using errcode = '22023';
  end if;
  select array_agg(l.id order by l.ord, l.created_at) into own from branch_layer bl join file_layer l on l.id = bl.layer_id
   where bl.branch_id = b and bl.enabled and l.enabled;
  select string_agg(distinct 'v' || l.base_version, ', ') into bad from file_layer l
   where l.id = any(own) and l.kind <> 'redaction_set' and l.base_version <> v;
  if bad is not null then
    raise exception 'An edit on this branch was made on %; redo it on v%', bad, v using errcode = '55000';
  end if;
  update branch_state set status = 'discarded' where branch_id = b and status in ('draft', 'needs_approval', 'needs_update');
  select coalesce(max(seq), 0) + 1 into seq_ from branch_state where branch_id = b;
  own := coalesce(par.layers, '{}') || coalesce(own, '{}');
  insert into branch_state (branch_id, file_id, seq, base_version, layers, parent_state_id, status, created_by)
    values (b, br.file_id, seq_, v, own, par.id, 'draft', me()) returning id into st;
  perform branch_log('branch.draft', br, jsonb_build_object('state', st, 'base_version', v, 'layers', own));
  return st;
end $$;

-- An edit still comes in through branch_edit_request (it carries a reason); only the approval is gone.
create or replace function branch_layer_add(b uuid, layer uuid) returns void language plpgsql security definer set search_path = vdr, pg_temp as $$
declare br branch := branch_for_change(b); l file_layer;
begin
  select * into l from file_layer where id = layer;
  if not found or l.file_id <> br.file_id or l.branch_id is distinct from b then
    raise exception 'That layer is not this branch''s' using errcode = '22023';
  end if;
  if l.kind <> 'redaction_set' then
    raise exception 'An edit needs a reason; add it with branch_edit_request' using errcode = '22023';
  end if;
  insert into branch_layer (branch_id, layer_id, added_by) values (b, layer, me());
  perform branch_log('branch.layer_added', br, jsonb_build_object('layer', layer));
end $$;

drop function if exists branch_edit_approve(uuid);
drop function if exists branch_edit_send_back(uuid, text);

update branch_state set status = 'draft' where status = 'needs_approval';

-- Publishing: Package F's shared core when it is installed (044 runs before this file), else 041's.
do $do$
begin
  if to_regprocedure('vdr.branch_publish_core(vdr.branch_state, vdr.branch, boolean)') is not null then
    execute $f$
create or replace function branch_publish_core(s branch_state, br branch, auto boolean) returns void
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare r rendition; par branch_state; held text; anc text;
begin
  with recursive up as (select id, parent_id, expires_at, removed_at, name from branch where id = br.parent_id
                        union all select p.id, p.parent_id, p.expires_at, p.removed_at, p.name from branch p join up on p.id = up.parent_id)
  select string_agg(name, ', ') into anc from up where removed_at is not null or expires_at <= now();
  if anc is not null then raise exception 'The branch above (%) has ended or was removed', anc using errcode = '55000'; end if;
  if s.status = 'needs_update' then raise exception 'Some marks have to be placed again first' using errcode = '55000'; end if;
  if s.status not in ('draft', 'needs_approval') then raise exception 'Only a draft can be published' using errcode = '55000'; end if;
  select * into r from rendition where id = s.rendition_id;
  if not found or r.status <> 'ready' then raise exception 'This draft is still being prepared' using errcode = '55000'; end if;
  if r.file_id <> s.file_id or r.base_version <> s.base_version or layer_contents(r.layers) is distinct from layer_contents(s.layers)
     or cardinality(r.layers) <> cardinality(s.layers) then
    raise exception 'This draft''s rendition was built from something else' using errcode = '55000';
  end if;
  if not coalesce((r.verify_report->>'clean')::boolean, false) then
    raise exception 'The check of this draft found something; it cannot go live' using errcode = '55000';
  end if;
  if coalesce((s.carry_report->>'lost')::int, 0) > 0 or coalesce((s.carry_report->>'ambiguous')::int, 0) > 0 then
    raise exception 'Some marks have to be placed again first' using errcode = '55000';
  end if;
  if exists (select 1 from unnest(s.layers) x left join file_layer l on l.id = x where l.id is null or not l.enabled) then
    raise exception 'A layer in this draft was switched off since; make a new draft' using errcode = '55000';
  end if;
  if br.parent_id is not null then
    select * into par from branch_state where branch_id = br.parent_id and status = 'live';
    if not found or s.parent_state_id is distinct from par.id then
      raise exception 'The branch above changed; update this one first' using errcode = '55000';
    end if;
  end if;
  if exists (select 1 from file_layer l where l.id = any(s.layers) and l.kind <> 'redaction_set') then
    if auto then raise exception 'A branch with an edit never goes live on its own' using errcode = '55000'; end if;
    if not (select branch_edits from room where id = file_room(br.file_id)) then
      raise exception 'Edited branches are switched off in this room' using errcode = '55000';
    end if;
  end if;
  select string_agg(h.name, ', ' order by h.name) into held from branch_held_all(br.file_id) h where br.id = any(h.lines);
  if held is not null then
    raise exception '% would be on two lines of this file. Set them apart first.', held using errcode = '55000';
  end if;
  update branch_state set status = 'superseded', superseded_at = now() where branch_id = br.id and status = 'live';
  update branch_state set status = 'live', published_by = case when auto then null else me() end, published_at = now() where id = s.id;
  perform branch_log(case when auto then 'branch.published_following' else 'branch.published' end, br,
                     jsonb_build_object('state', s.id, 'seq', s.seq, 'base_version', s.base_version,
                                        'rendition', s.rendition_id, 'layers', s.layers, 'carry', s.carry_report));
end $$
$f$;
  else
    execute $f$
create or replace function branch_publish(state uuid) returns void language plpgsql security definer set search_path = vdr, pg_temp as $$
declare s branch_state; br branch; r rendition; par branch_state; held text; anc text;
begin
  select * into s from branch_state where id = state;
  if not found or not can_room(file_room(s.file_id)) then raise exception 'not found' using errcode = '42704'; end if;
  br := branch_for_change(s.branch_id);
  select * into s from branch_state where id = state for update;
  with recursive up as (select id, parent_id, expires_at, removed_at, name from branch where id = br.parent_id
                        union all select p.id, p.parent_id, p.expires_at, p.removed_at, p.name from branch p join up on p.id = up.parent_id)
  select string_agg(name, ', ') into anc from up where removed_at is not null or expires_at <= now();
  if anc is not null then raise exception 'The branch above (%) has ended or was removed', anc using errcode = '55000'; end if;
  if s.status = 'needs_update' then raise exception 'Some marks have to be placed again first' using errcode = '55000'; end if;
  if s.status not in ('draft', 'needs_approval') then raise exception 'Only a draft can be published' using errcode = '55000'; end if;
  select * into r from rendition where id = s.rendition_id;
  if not found or r.status <> 'ready' then raise exception 'This draft is still being prepared' using errcode = '55000'; end if;
  if r.file_id <> s.file_id or r.base_version <> s.base_version or r.layers is distinct from s.layers then
    raise exception 'This draft''s rendition was built from something else' using errcode = '55000';
  end if;
  if not coalesce((r.verify_report->>'clean')::boolean, false) then
    raise exception 'The check of this draft found something; it cannot go live' using errcode = '55000';
  end if;
  if coalesce((s.carry_report->>'lost')::int, 0) > 0 or coalesce((s.carry_report->>'ambiguous')::int, 0) > 0 then
    raise exception 'Some marks have to be placed again first' using errcode = '55000';
  end if;
  if exists (select 1 from unnest(s.layers) x left join file_layer l on l.id = x where l.id is null or not l.enabled) then
    raise exception 'A layer in this draft was switched off since; make a new draft' using errcode = '55000';
  end if;
  if br.parent_id is not null then
    select * into par from branch_state where branch_id = br.parent_id and status = 'live';
    if not found or s.parent_state_id is distinct from par.id then
      raise exception 'The branch above changed; update this one first' using errcode = '55000';
    end if;
  end if;
  if exists (select 1 from file_layer l where l.id = any(s.layers) and l.kind <> 'redaction_set')
     and not (select branch_edits from room where id = file_room(br.file_id)) then
    raise exception 'Edited branches are switched off in this room' using errcode = '55000';
  end if;
  select string_agg(h.name, ', ' order by h.name) into held from branch_held(br.file_id) h where br.id = any(h.lines);
  if held is not null then
    raise exception '% would be on two lines of this file. Set them apart first.', held using errcode = '55000';
  end if;
  update branch_state set status = 'superseded', superseded_at = now() where branch_id = br.id and status = 'live';
  update branch_state set status = 'live', published_by = me(), published_at = now() where id = state;
  perform branch_log('branch.published', br, jsonb_build_object('state', state, 'seq', s.seq, 'base_version', s.base_version,
                                                               'rendition', s.rendition_id, 'layers', s.layers));
end $$
$f$;
  end if;
  if to_regprocedure('vdr.branch_rebase_draft(uuid, integer)') is not null then
    execute $f$
create or replace function branch_rebase_draft(b uuid, base int default null) returns uuid
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare br branch; par branch_state; live branch_state; v int; own uuid[]; st uuid; seq_ int; edits int;
begin
  select * into br from branch where id = b for update;
  if not found or not br.follow_main or br.removed_at is not null or br.frozen_at is not null or br.expires_at <= now() then
    return null;
  end if;
  select * into live from branch_state where branch_id = b and status = 'live';
  if br.parent_id is not null then
    select * into par from branch_state where branch_id = br.parent_id and status = 'live';
    if not found then return null; end if;
    if live.id is not null and live.parent_state_id = par.id then return null; end if;
    v := par.base_version;
  else
    v := coalesce(base, (select version from file where id = br.file_id));
    if live.id is not null and live.base_version >= v then return null; end if;
  end if;
  if exists (select 1 from branch_state where branch_id = b and status in ('draft', 'needs_approval', 'needs_update')
             and created_by is null and base_version = v and parent_state_id is not distinct from par.id) then
    return null;
  end if;
  select array_agg(l.id order by l.ord, l.created_at) into own from branch_layer bl join file_layer l on l.id = bl.layer_id
   where bl.branch_id = b and bl.enabled and l.enabled;
  own := coalesce(par.layers, '{}') || coalesce(own, '{}');
  select count(*) into edits from file_layer l where l.id = any(own) and l.kind <> 'redaction_set' and l.base_version <> v;
  update branch_state set status = 'discarded' where branch_id = b and status in ('draft', 'needs_approval', 'needs_update');
  select coalesce(max(seq), 0) + 1 into seq_ from branch_state where branch_id = b;
  insert into branch_state (branch_id, file_id, seq, base_version, layers, parent_state_id, status, carry_report, created_by)
    values (b, br.file_id, seq_, v, own, par.id,
            case when edits > 0 then 'needs_update' else 'draft' end,
            case when edits > 0 then jsonb_build_object('lost', 0, 'ambiguous', 0, 'edits_to_redo', edits) end, null)
    returning id into st;
  perform branch_log('branch.rebased', br, jsonb_build_object('state', st, 'base_version', v, 'layers', own, 'edits_to_redo', edits));
  return st;
end $$
$f$;
  end if;
end $do$;

-- ---------------------------------------------------------------- 2. files.see_through
create or replace function grantable_perms() returns text[] language sql immutable as $$
  select array['rooms.create', 'rooms.settings',
               'files.upload', 'files.create', 'files.publish', 'files.delete', 'files.redact', 'files.see_through', 'files.edit', 'files.share',
               'branches.manage', 'branches.approve',
               'people.invite', 'people.access', 'share.edit',
               'questions.answer', 'requests.manage',
               'oversight.activity', 'oversight.trace']
$$;
update staff_role r set perms = array(select g.p from unnest(grantable_perms()) with ordinality g(p, n)
                                      where (g.p = any(r.perms) or (g.p = 'files.see_through' and (r.id = 'admin' or 'files.redact' = any(r.perms))))
                                      order by g.n)
 where 'branches.see_through' = any(r.perms) or r.id = 'admin' or 'files.redact' = any(r.perms);

-- A look through the redactions of a branch state: only staff who hold files.see_through; each look is an
-- audit line (never a history entry: the history is what was done to the branch). Refused (42501) without
-- the permission; the API serves the words only after this said yes, in the same transaction.
create or replace function branch_see_through(st uuid, p_page int, p_marks int) returns void
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare s branch_state; br branch;
begin
  select * into s from branch_state where id = st;
  if not found or not can_room(file_room(s.file_id)) then raise exception 'not found' using errcode = '42704'; end if;
  if not can_in_room('files.see_through', file_room(s.file_id)) then
    raise exception 'Your role cannot see through redactions' using errcode = '42501';
  end if;
  select * into br from branch where id = s.branch_id;
  perform branch_log('branch.see_through', br, jsonb_build_object('state', st, 'seq', s.seq, 'page', p_page, 'marks', p_marks));
end $$;

-- The same for main's applied redactions (redaction_box): the words under them, read from the version
-- each redaction was made from.
create function file_see_through(f uuid, p_marks int) returns void language plpgsql security definer set search_path = vdr, pg_temp as $$
declare fl file;
begin
  select * into fl from file where id = f;
  if not found or not is_staff() or not can_room(fl.room_id) then raise exception 'not found' using errcode = '42704'; end if;
  if not can_in_room('files.see_through', fl.room_id) then
    raise exception 'Your role cannot see through redactions' using errcode = '42501';
  end if;
  perform log('file.see_through', fl.room_id, jsonb_build_object('file', f, 'name', fl.name, 'version', fl.version, 'marks', p_marks));
end $$;

-- ---------------------------------------------------------------- 3. restore a version of main
alter table file_version add column restored_from int;
do $$
declare def text;
begin
  select pg_get_constraintdef(oid) into def from pg_constraint
   where conrelid = 'vdr.file_version'::regclass and conname = 'file_version_source_check';
  if def is not null and def not like '%''restore''%' then
    alter table file_version drop constraint file_version_source_check;
    execute 'alter table file_version add constraint file_version_source_check '
            || replace(def, 'ARRAY[', 'ARRAY[''restore''::text, ');
  end if;
end $$;

-- Version v of a file becomes the current version again, as a new version: the same stored (encrypted)
-- file, its pages and checks, its gate record (scan, what was removed), its Office original and its sheet
-- layout. Nothing is deleted or rewritten; every copy given out stays as it was. Returns the new version.
create function file_restore_version(f uuid, v int, p_note text default null) returns int
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare fl file; old file_version; n int;
begin
  select * into fl from file where id = f;
  if not found or not is_staff() or not can_room(fl.room_id) then raise exception 'not found' using errcode = '42704'; end if;
  if not can_in_room('files.upload', fl.room_id) then raise exception 'Your role cannot upload files' using errcode = '42501'; end if;
  select * into old from file_version where file_id = f and version = v;
  if not found then raise exception 'not found' using errcode = '42704'; end if;
  if v = fl.version then raise exception 'That is already the current version' using errcode = '55000'; end if;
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

revoke all on function file_see_through(uuid, int), file_restore_version(uuid, int, text) from public;
grant execute on function file_see_through(uuid, int), file_restore_version(uuid, int, text) to vdr_app;
