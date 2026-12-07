-- The rendition builder and its cache (Package F of the content editing and branches plan, sections 3,
-- 4, 8.3, 11 row F and 15; Phase 0 M2). dataroom/renditions.py builds; dataroom/rcache.py evicts.
--
-- A rendition is a cache entry: built from a version's original plus an ordered list of layers, the
-- same way every time, and thrown away when space is short. What is kept for good is its recipe and
-- record (038). This adds what the builder needs from the database:
--
--   1. rendition gains blob_bytes (what the cache holds) and used_at (least recently used goes first).
--   2. rendition_key(f, v, layers, engine): the content key, the same bytes renditions.content_key makes.
--      rendition_ensure(...): find or make the rendition of a recipe, and queue its build. Two recipes
--      with the same content (same original, same layer contents, same engine) get one row.
--   3. rendition_parts(f, r, v): what the Python reader needs to put a rendition together: its stored
--      pages and its original. Same permission rule as rendition_blob (038); queues a build when the
--      cache has no entry. rendition_blob is unchanged.
--   4. Marked copies of a rendition: rendition_spare (a ready spare of main moves to the rendition and
--      is carried, only changed tiles marked again) and rendition_carry_copy (a person's copy carried to
--      a rendition at the same version, same code, as 039 allows). ensure_spare counts main's spares only.
--   5. Branches: a draft gets its rendition built (job queued when the draft is made); a branch that
--      follows main gets a rebase job when main gets a new version, and a child when its parent goes
--      live; branch_rebase_draft (the worker's draft) and branch_publish_follow (live on its own when
--      every mark was placed and there is no edit). branch_publish now compares layer contents, not
--      layer ids, so two branches that share one rendition by content can both publish it.
-- See docs/DECISIONS.md, "Rendition builder and cache (Package F)".
--
-- Safe on the live database: two nullable columns without defaults on rendition (empty on live: nothing
-- builds one yet), functions, and three triggers on tables whose new rows nothing makes yet
-- (branch_state) or that fire only for files with branches that follow main (file; no branch exists on
-- live). ensure_spare keeps its signature and its answer for every existing row (every rendition_id is
-- null). lock_timeout 3s: it fails rather than queue the API behind a long transaction, and is run again.
set search_path = vdr, public;
set local lock_timeout = '3s';

-- ---------------------------------------------------------------- 1. the cache's own columns
alter table rendition add column blob_bytes bigint;            -- stored size of the cached blob; null when not cached
alter table rendition add column used_at timestamptz;          -- last read; eviction takes the least recently used first
create index rendition_cached on rendition (coalesce(used_at, blob_at)) where blob_key is not null;

-- ---------------------------------------------------------------- 2. the content key
-- sha256('vdr-rendition/1' 0x00 engine 0x00 original-id layer-hash...). The original is named by its
-- file, version and storage key: an original is never rewritten (038), so those name its bytes for good.
-- Layer hashes are 32 bytes each, so the concatenation is unambiguous. renditions.content_key is the
-- same function in Python (tested to agree).
create function rendition_original_id(f uuid, v int, storage_key text) returns bytea language sql immutable as $$
  select sha256(convert_to(f::text || '/' || v::text || '/' || storage_key, 'UTF8'))
$$;

create function rendition_key(f uuid, v int, layers uuid[], engine text) returns bytea
  language plpgsql stable security definer set search_path = vdr, pg_temp as $$
declare k bytea; sk text; h bytea; i int;
begin
  select storage_key into sk from file_version where file_id = f and version = v;
  if not found then raise exception 'There is no version %', v using errcode = '22023'; end if;
  k := convert_to('vdr-rendition/1', 'UTF8') || '\x00'::bytea || convert_to(engine, 'UTF8') || '\x00'::bytea
       || rendition_original_id(f, v, sk);
  for i in 1 .. coalesce(array_length(layers, 1), 0) loop
    select content_hash into h from file_layer where id = layers[i] and file_id = f;
    if not found then raise exception 'A layer is not this file''s' using errcode = '22023'; end if;
    if length(h) <> 32 then raise exception 'A layer''s content hash is not a sha256' using errcode = '22023'; end if;
    k := k || h;
  end loop;
  return sha256(k);
end $$;

-- Find or make the rendition of (file, version, layers in order) under an engine, and queue its build at
-- `prio` unless it is cached, being built, or failed. Internal: called by the worker and by functions
-- that have checked the caller (rendition_ensure for staff).
create function rendition_ensure_internal(f uuid, v int, layers uuid[], engine text, prio int default 20) returns uuid
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare k bytea; r rendition;
begin
  if exists (select 1 from unnest(layers) x left join file_layer l on l.id = x where l.id is null or l.file_id <> f or not l.enabled) then
    raise exception 'A layer is missing, switched off, or not this file''s' using errcode = '22023';
  end if;
  k := rendition_key(f, v, layers, engine);
  insert into rendition (file_id, base_version, content_key, layers, engine) values (f, v, k, coalesce(layers, '{}'), engine)
    on conflict (file_id, content_key) do nothing;
  select * into r from rendition where file_id = f and content_key = k;
  if r.blob_key is null and r.status <> 'failed' then
    perform pg_advisory_xact_lock(hashtext('rendition' || r.id::text));
    if not exists (select 1 from job where kind = 'build_rendition' and status in ('queued', 'running') and payload->>'rendition' = r.id::text) then
      insert into job (kind, file_id, payload, priority) values ('build_rendition', f, jsonb_build_object('rendition', r.id), prio);
    else
      update job set priority = prio where kind = 'build_rendition' and status = 'queued' and payload->>'rendition' = r.id::text and priority > prio;
    end if;
  end if;
  return r.id;
end $$;

-- Staff who work in the file's room: the rendition of a recipe (for main-line layers, view as, reports).
create function rendition_ensure(f uuid, v int, layers uuid[], engine text, prio int default 20) returns uuid
  language plpgsql security definer set search_path = vdr, pg_temp as $$
begin
  if me() is null or not can_room(file_room(f)) then raise exception 'not found' using errcode = '42704'; end if;
  return rendition_ensure_internal(f, v, layers, engine, greatest(prio, 10));
end $$;

-- What the cache may not evict (dataroom/rcache.py): frozen; main's (main-line layers only, on the
-- file's current version); a visit served it started within `visit`; a copy of it being built or a job
-- that will read it; a person's copy of it made within `unopened` that they have not opened. Security
-- definer: the worker cannot read view_session.
create function rendition_protected(r uuid, visit interval default '2 hours', unopened interval default '7 days') returns boolean
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select rn.frozen
      or (rn.base_version = (select f.version from vdr.file f where f.id = rn.file_id)
          and not exists (select 1 from unnest(rn.layers) x join vdr.file_layer l on l.id = x where l.branch_id is not null))
      or exists (select 1 from vdr.view_session v where v.rendition_id = rn.id and v.started_at > now() - visit)
      or exists (select 1 from vdr.marked_copy m where m.rendition_id = rn.id and m.status in ('queued', 'building'))
      or exists (select 1 from vdr.job j where j.status in ('queued', 'running') and j.file_id = rn.file_id
                 and (j.payload->>'rendition' = rn.id::text
                      or (j.kind = 'rendition_copy' and exists (select 1 from vdr.marked_copy m
                                                                where m.id::text = j.payload->>'copy' and m.rendition_id = rn.id))))
      or exists (select 1 from vdr.marked_copy m where m.rendition_id = rn.id and m.account_id is not null
                 and m.created_at > now() - unopened and not exists (select 1 from vdr.view_session v where v.copy_id = m.id))
  from vdr.rendition rn where rn.id = r
$$;

-- ---------------------------------------------------------------- 3. what the reader needs
-- For a caller who is served r (my_rendition) or works in the room, as rendition_blob: the stored pages
-- (patch) and the original they are put together with, plus the content key and the status. Not cached:
-- ready = false and a build queued at priority 10 (unless it failed: status 'failed', nothing queued).
-- Never anything for main (rendition_blob serves main) and never anything for anyone else.
create function rendition_parts(f uuid, r uuid, v int default null)
  returns table (patch_key text, patch_wrapped bytea, patch_aad text, base_key text, base_wrapped bytea, base_aad text,
                 content_key bytea, page_map jsonb, pages int, status text, ready boolean)
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare fl file; rn rendition; fv file_version;
begin
  select * into fl from file where id = f;
  if not found or r is null or r = main_rendition() then return; end if;
  if not can_room(fl.room_id) and r is distinct from my_rendition(f) then return; end if;
  select * into rn from rendition where id = r and file_id = f and (v is null or base_version = v);
  if not found then return; end if;
  select * into fv from file_version where file_id = f and version = rn.base_version;
  if rn.blob_key is not null then
    update rendition set used_at = now() where id = r and (used_at is null or used_at < now() - interval '1 minute');
    return query select rn.blob_key, rn.blob_wrapped, rn.blob_aad, fv.storage_key, fv.wrapped_key, fv.aad,
                        rn.content_key, rn.page_map, rn.pages, rn.status, true;
    return;
  end if;
  if rn.status <> 'failed' then
    perform pg_advisory_xact_lock(hashtext('rendition' || r::text));
    if not exists (select 1 from job j where j.kind = 'build_rendition' and j.status in ('queued', 'running') and j.payload->>'rendition' = r::text) then
      insert into job (kind, file_id, payload, priority) values ('build_rendition', f, jsonb_build_object('rendition', r), 10);
    else
      update job j set priority = 10 where j.kind = 'build_rendition' and j.status = 'queued' and j.payload->>'rendition' = r::text and j.priority > 10;
    end if;
  end if;
  return query select null::text, null::bytea, null::text, null::text, null::bytea, null::text,
                      rn.content_key, rn.page_map, rn.pages, rn.status, false;
end $$;

-- ---------------------------------------------------------------- 4. marked copies of a rendition
-- Main's spares only: a spare moved to a rendition is that rendition's.
create or replace function ensure_spare(f uuid) returns uuid
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare v int; c uuid;
begin
  select version into v from file where id = f and status = 'published';
  if not found then return null; end if;
  select id into c from marked_copy where file_id = f and version = v and account_id is null and rendition_id is null
    and status not in ('failed', 'retired') limit 1;
  if c is null then
    insert into marked_copy (file_id, version, code) values (f, v, new_code()) returning id into c;
    insert into job (kind, file_id, payload) values ('mark_copy', f, jsonb_build_object('copy', c));
  end if;
  return c;
end $$;

-- One spare for rendition r (plan 15.3, 1 and 3): a ready spare of main at the rendition's version is
-- moved to it and carried in place (only the tiles its layers change are marked again; nobody was ever
-- given it, so its code is unused); main gets a new spare. With no ready main spare, a spare is marked
-- from nothing. Nothing when r already has a spare. Returns the spare's id.
create function rendition_spare(r uuid, prio int default 100) returns uuid
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare rn rendition; c uuid; moved boolean := false;
begin
  select * into rn from rendition where id = r;
  if not found then return null; end if;
  perform pg_advisory_xact_lock(hashtext('rendition_spare' || r::text));
  select id into c from marked_copy where file_id = rn.file_id and version = rn.base_version and rendition_id = r
    and account_id is null and status not in ('failed', 'retired') limit 1;
  if c is not null then return c; end if;
  select id into c from marked_copy where file_id = rn.file_id and version = rn.base_version and rendition_id is null
    and account_id is null and status = 'ready' order by created_at for update skip locked limit 1;
  if c is not null then
    update marked_copy set rendition_id = r, status = 'queued', pages_done = 0, ready_at = null where id = c;
    moved := true;
  else
    insert into marked_copy (file_id, version, code, rendition_id) values (rn.file_id, rn.base_version, new_code(), r) returning id into c;
  end if;
  insert into job (kind, file_id, payload, priority)
    values ('rendition_copy', rn.file_id, jsonb_build_object('copy', c) || case when moved then jsonb_build_object('from', 'main') else '{}' end, prio);
  perform ensure_spare(rn.file_id);
  return c;
end $$;

-- A person's copy carried to rendition r at the same version (or a later one), same code and person, as
-- 039 allows: unchanged pages are the source's stored pages sealed again, changed ones marked from the
-- source's base. For view as (Package J) and for someone whose line changes. Internal: the caller has
-- checked access (open_document's rule). Returns the new copy, or the person's existing one.
create function rendition_carry_copy(src uuid, r uuid, prio int default 10) returns uuid
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare s marked_copy; rn rendition; c uuid;
begin
  select * into s from marked_copy where id = src;
  select * into rn from rendition where id = r;
  if s.id is null or rn.id is null or s.account_id is null or s.file_id <> rn.file_id or s.version > rn.base_version then
    raise exception 'that copy cannot be carried to that rendition' using errcode = '22023';
  end if;
  select id into c from marked_copy where file_id = rn.file_id and version = rn.base_version and rendition_id = r and account_id = s.account_id;
  if c is not null then return c; end if;
  insert into marked_copy (file_id, version, code, account_id, assigned_at, carried_from, rendition_id)
    values (rn.file_id, rn.base_version, s.code, s.account_id, now(), s.id, r) returning id into c;
  insert into job (kind, file_id, payload, priority)
    values ('rendition_copy', rn.file_id, jsonb_build_object('copy', c, 'source', s.id), prio);
  return c;
end $$;

-- The person's marked copy of rendition r (what open_document calls for a visit served r; Package G). In
-- order: their existing copy of r; r's ready spare, given to them (and rendition_spare queues the next);
-- their ready copy of main at the same version, carried (rendition_carry_copy, same code); else a new
-- copy marked from nothing. Internal: the caller has checked access. Returns the copy's id; it may still
-- be queued (the caller waits on it as for main's copies). Never queues mark_copy: a rendition's copies
-- are built by rendition_copy, which reads the rendition, not the original.
create function rendition_copy_for(r uuid, who uuid, prio int default 10) returns uuid
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare rn rendition; c uuid; src uuid;
begin
  select * into rn from rendition where id = r;
  if not found or who is null then return null; end if;
  perform pg_advisory_xact_lock(hashtext('rendition_copy' || r::text || who::text));
  select id into c from marked_copy where file_id = rn.file_id and version = rn.base_version and rendition_id = r
    and account_id = who and status not in ('failed', 'retired') limit 1;
  if c is not null then return c; end if;
  select id into c from marked_copy where file_id = rn.file_id and version = rn.base_version and rendition_id = r
    and account_id is null and status = 'ready' order by created_at for update skip locked limit 1;
  if c is not null then
    update marked_copy set account_id = who, assigned_at = now() where id = c;
    perform rendition_spare(r, 100);
    return c;
  end if;
  select id into src from marked_copy where file_id = rn.file_id and version = rn.base_version and rendition_id is null
    and account_id = who and status = 'ready' limit 1;
  if src is not null then
    return rendition_carry_copy(src, r, prio);
  end if;
  insert into marked_copy (file_id, version, code, account_id, assigned_at, rendition_id)
    values (rn.file_id, rn.base_version, new_code(), who, now(), r) returning id into c;
  insert into job (kind, file_id, payload, priority) values ('rendition_copy', rn.file_id, jsonb_build_object('copy', c), prio);
  perform rendition_spare(r, 100);
  return c;
end $$;

-- ---------------------------------------------------------------- 5. branches
-- Who is held on a file, for the worker (branch_held filters to staff who work in the room).
create function branch_held_all(f uuid) returns table (account_id uuid, name text, lines uuid[])
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select a.id, a.name, array_agg(distinct coalesce(ba.branch_id, vdr.main_rendition()))
  from vdr.branch_audience ba
  join vdr.membership m on m.group_id = ba.group_id
  join vdr.account a on a.id = m.account_id
  where ba.file_id = f and ba.removed_at is null and ba.group_id = any(vdr.groups_of(a.id))
    and not exists (select 1 from vdr.branch_audience x where x.file_id = f and x.removed_at is null
                    and (x.account_id = a.id or x.org_id = a.org_id))
  group by a.id, a.name
  having count(distinct coalesce(ba.branch_id, vdr.main_rendition())) > 1
$$;

-- Layer contents in order: what a rendition's content key is made of, apart from the original and engine.
create function layer_contents(layers uuid[]) returns bytea[] language sql stable security definer set search_path = vdr, pg_temp as $$
  select coalesce(array_agg(l.content_hash order by x.n), '{}') from unnest(layers) with ordinality x(id, n) join vdr.file_layer l on l.id = x.id
$$;

-- The checks and the switch of branch_publish (041), shared with publishing on its own. `br` is locked.
-- Unchanged from 041 except: a rendition is accepted when its layers have the same contents in the same
-- order as the state's (two branches whose layers come to the same content share one rendition, plan
-- section 3, and the second could never publish under 041's id comparison); and the held check reads
-- every person (branch_held shows staff only, and the worker is not staff).
create function branch_publish_core(s branch_state, br branch, auto boolean) returns void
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
    if exists (select 1 from file_layer l left join branch_edit x on x.layer_id = l.id
               where l.id = any(s.layers) and l.kind <> 'redaction_set'
                 and (x.approved_by is null or x.approved_by = x.requested_by)) then
      raise exception 'An edit on this branch needs a second person''s approval' using errcode = '55000';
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
end $$;

create or replace function branch_publish(state uuid) returns void language plpgsql security definer set search_path = vdr, pg_temp as $$
declare s branch_state; br branch;
begin
  select * into s from branch_state where id = state;
  if not found or not can_room(file_room(s.file_id)) then raise exception 'not found' using errcode = '42704'; end if;
  br := branch_for_change(s.branch_id);
  select * into s from branch_state where id = state for update;
  perform branch_publish_core(s, br, false);
end $$;

-- Live on its own (plan 8.3, follow main on): only a state the rebase job made, on a branch that follows
-- main and is not frozen, ended or removed, with every mark placed, no edit, and every check
-- branch_publish makes. Returns whether it went live; refused checks are false, never an error, so the
-- state simply waits for a person.
create function branch_publish_follow(state uuid) returns boolean language plpgsql security definer set search_path = vdr, pg_temp as $$
declare s branch_state; br branch;
begin
  select * into s from branch_state where id = state;
  if not found or s.created_by is not null then return false; end if;
  select * into br from branch where id = s.branch_id for update;
  if not br.follow_main or br.removed_at is not null or br.frozen_at is not null or br.expires_at <= now() then return false; end if;
  select * into s from branch_state where id = state for update;
  if s.carry_report is null then return false; end if;
  begin
    perform branch_publish_core(s, br, true);
  exception when sqlstate '55000' then
    return false;
  end;
  return true;
end $$;

-- The worker's draft for a branch that follows main (plan 8.3): on main's current version for a root,
-- on its parent's live state for a child. Null when there is nothing to do: the branch does not follow,
-- is frozen, ended or removed, is already on that base, or a rebase draft for it is open. The layers are
-- snapshotted as branch_draft does. An edit made on another version cannot be carried: the state is
-- made as needs_update with the reason in its carry report, readers stay where they are, and staff redo
-- the edit (three-way compare, Package N). Any open draft is discarded, as branch_draft does.
create function branch_rebase_draft(b uuid, base int default null) returns uuid
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare br branch; par branch_state; live branch_state; v int; own uuid[]; st uuid; seq_ int; edits int; waits boolean;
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
  waits := exists (select 1 from file_layer l left join branch_edit x on x.layer_id = l.id
                   where l.id = any(own) and l.kind <> 'redaction_set' and x.approved_by is null);
  update branch_state set status = 'discarded' where branch_id = b and status in ('draft', 'needs_approval', 'needs_update');
  select coalesce(max(seq), 0) + 1 into seq_ from branch_state where branch_id = b;
  insert into branch_state (branch_id, file_id, seq, base_version, layers, parent_state_id, status, carry_report, created_by)
    values (b, br.file_id, seq_, v, own, par.id,
            case when edits > 0 then 'needs_update' when waits then 'needs_approval' else 'draft' end,
            case when edits > 0 then jsonb_build_object('lost', 0, 'ambiguous', 0, 'edits_to_redo', edits) end, null)
    returning id into st;
  perform branch_log('branch.rebased', br, jsonb_build_object('state', st, 'base_version', v, 'layers', own, 'edits_to_redo', edits));
  return st;
end $$;

-- A draft made by a person gets its rendition built at once (pre-built when a branch is shared or its
-- layers change, plan 3 and 15.3); the rebase job builds its own drafts in the same job.
create function branch_state_build() returns trigger language plpgsql security definer set search_path = vdr, pg_temp as $$
begin
  if new.status in ('draft', 'needs_approval') and new.created_by is not null and new.rendition_id is null then
    insert into job (kind, file_id, payload, priority) values ('build_rendition', new.file_id, jsonb_build_object('state', new.id), 20);
  end if;
  return new;
end $$;
create trigger branch_state_build after insert on branch_state for each row execute function branch_state_build();

-- A new main version: every root branch of the file that follows main gets a rebase job, at spare
-- priority so it never starves an open (plan 15.3, 9).
create function branch_follow_main_version() returns trigger language plpgsql security definer set search_path = vdr, pg_temp as $$
begin
  insert into job (kind, file_id, payload, priority)
    select 'rebase_branch', new.id, jsonb_build_object('branch', b.id, 'version', new.version), 100
    from branch b
    where b.file_id = new.id and b.parent_id is null and b.follow_main and b.removed_at is null and b.frozen_at is null
      and (b.expires_at is null or b.expires_at > now())
      and not exists (select 1 from job j where j.kind = 'rebase_branch' and j.status = 'queued' and j.payload->>'branch' = b.id::text);
  return new;
end $$;
create trigger branch_follow_main_version after update of version on file for each row
  when (new.version > old.version) execute function branch_follow_main_version();

-- A state going live: children that follow main follow it (plan 8.3: "a child follows only if it is set to
-- follow and its parent has gone live on the new base").
create function branch_follow_parent() returns trigger language plpgsql security definer set search_path = vdr, pg_temp as $$
begin
  insert into job (kind, file_id, payload, priority)
    select 'rebase_branch', new.file_id, jsonb_build_object('branch', b.id), 100
    from branch b
    where b.parent_id = new.branch_id and b.follow_main and b.removed_at is null and b.frozen_at is null
      and (b.expires_at is null or b.expires_at > now())
      and not exists (select 1 from job j where j.kind = 'rebase_branch' and j.status = 'queued' and j.payload->>'branch' = b.id::text);
  return new;
end $$;
create trigger branch_follow_parent after update of status on branch_state for each row
  when (new.status = 'live' and old.status <> 'live') execute function branch_follow_parent();

-- Before an engine is retired (rcache.freeze_served): freeze every rendition under it that a visit was
-- served, and queue a rebuild under the same engine for those not cached. Security definer: the worker
-- cannot read view_session.
create function rendition_freeze_served(eng text, prio int default 200) returns setof uuid
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare x record;
begin
  for x in update rendition r set frozen = true
           where r.engine = eng and exists (select 1 from view_session v where v.rendition_id = r.id)
           returning r.id, r.file_id, r.blob_key is null as missing loop
    if x.missing and not exists (select 1 from job j where j.kind = 'build_rendition' and j.status in ('queued', 'running')
                                 and j.payload->>'rendition' = x.id::text) then
      insert into job (kind, file_id, payload, priority) values ('build_rendition', x.file_id, jsonb_build_object('rendition', x.id), prio);
    end if;
    return next x.id;
  end loop;
end $$;

-- ---------------------------------------------------------------- grants
revoke all on function rendition_original_id(uuid, int, text), rendition_key(uuid, int, uuid[], text), rendition_ensure_internal(uuid, int, uuid[], text, int),
  rendition_ensure(uuid, int, uuid[], text, int), rendition_parts(uuid, uuid, int), rendition_protected(uuid, interval, interval), rendition_spare(uuid, int), rendition_carry_copy(uuid, uuid, int),
  branch_held_all(uuid), layer_contents(uuid[]), branch_publish_core(branch_state, branch, boolean), branch_publish_follow(uuid),
  branch_rebase_draft(uuid, int), branch_state_build(), branch_follow_main_version(), branch_follow_parent(), rendition_freeze_served(text, int), rendition_copy_for(uuid, uuid, int) from public;
grant execute on function rendition_original_id(uuid, int, text), rendition_key(uuid, int, uuid[], text) to vdr_worker;
grant execute on function rendition_ensure(uuid, int, uuid[], text, int), rendition_parts(uuid, uuid, int) to vdr_app;
grant execute on function rendition_ensure_internal(uuid, int, uuid[], text, int), rendition_protected(uuid, interval, interval), rendition_spare(uuid, int), rendition_carry_copy(uuid, uuid, int),
  branch_publish_follow(uuid), branch_rebase_draft(uuid, int), rendition_freeze_served(text, int), rendition_copy_for(uuid, uuid, int) to vdr_worker;
