-- Package L (capacity), 23 Nov 2026. What a person or a visit is built is a cache; only originals, the text
-- index and small records last (Ram). Four changes:
--
--   1. Marked copies become a capped cache. A person's copy that nobody has used for a while may be
--      evicted: its pages are deleted, the row (code, person, version) stays with status 'evicted', and the
--      next time it is needed it is built again from nothing with the same code (copy_rebuild, priority 10;
--      the reader waits as for a first opening). A file's spare goes last, after every idle person's copy,
--      and only when it too has waited unused longer than `idle`: the next person to open the file is then
--      given that spare's row and code and it is built again (open_copy takes a spare in any state but
--      failed; ensure_spare counts it, so no second spare is made). A spare retired before anyone was given
--      it has its pages deleted at once (evicted_at records when; the row stays).
--   2. A redaction on main is an add-on to the version it was made from. The new version keeps its row,
--      number, boxes (redaction_box) and history, but its PDF is a cache entry: derived_from names the
--      version it was made from and plain_sha256 the exact bytes, so it can be dropped and made again,
--      byte for byte, from the version before and its boxes (dataroom/derive.py). Only versions whose
--      rebuild was proved identical are ever dropped, the current version never.
--   3. An index for "when was this copy last used".
--   4. The access rules' helper functions run with the default planner settings, not with search's
--      (search took 11 s for one outside person with 2,000 accounts; see section 4).
--
-- Safe on the live database: new nullable columns without defaults (catalogue only), one check constraint
-- swapped for a wider one (validated against rows that all pass), one index on view_session (about 700 rows
-- on live), new functions, planner settings on existing functions (catalogue only). lock_timeout 3s, so it
-- fails rather than queue the API behind a long transaction.
set search_path = vdr, public;
set lock_timeout = '3s';

-- ---------------------------------------------------------------- 1. marked copies as a cache
alter table marked_copy drop constraint marked_copy_status_check;
alter table marked_copy add constraint marked_copy_status_check
  check (status in ('queued', 'building', 'ready', 'failed', 'retired', 'evicted'));
alter table marked_copy add column bytes bigint;              -- what its pages take in the store, set when it is ready
alter table marked_copy add column evicted_at timestamptz;    -- its pages were deleted (evicted, or a retired spare)
alter table marked_copy add column rebuilt int;               -- times it was built again after an eviction
alter table marked_copy add column fresh boolean;             -- marked from nothing (true) or carried from an earlier version (false); null before 059
create index if not exists view_session_copy_started on view_session (copy_id, started_at);

-- When a copy was last used: its newest visit, else when it was given or made.
create function copy_used_at(m marked_copy) returns timestamptz language sql stable security definer set search_path = vdr, pg_temp as $$
  select greatest(coalesce((select max(v.started_at) from vdr.view_session v where v.copy_id = m.id), m.assigned_at, m.ready_at, m.created_at),
                  m.assigned_at, m.ready_at)
$$;

-- What may be evicted, least recently used first: a ready copy of main (never a branch's copy, which
-- renditions.py owns) not used within `idle`, nothing queued that reads it, and not the copy someone's next
-- version is being carried from. People's copies go before spares (a spare makes the next first opening
-- instant), and copies marked from nothing before carried ones.
create function copy_evictable(idle interval, lim int default 500)
  returns table (id uuid, bytes bigint, used_at timestamptz)
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select m.id, m.bytes, copy_used_at(m) from vdr.marked_copy m
  where m.status = 'ready' and m.rendition_id is null and m.evicted_at is null
    and copy_used_at(m) < now() - idle
    and not exists (select 1 from vdr.marked_copy n where n.carried_from = m.id and n.status in ('queued', 'building'))
    and not exists (select 1 from vdr.job j where j.status in ('queued', 'running') and j.payload->>'source' = m.id::text)
  -- a copy marked from nothing first: built again it is the same pixels (measured: TrustMark gives identical
  -- pages across processes at the same VDR_MARK_THREADS), so every past visit still traces by its dot code too
  order by (m.account_id is null), (m.fresh is not true), copy_used_at(m), m.id limit lim
$$;

-- Evict one copy (the caller then deletes its pages). Checked again under the row lock; false if it no
-- longer qualifies.
create function copy_evict(c uuid, idle interval) returns boolean
  language plpgsql security definer set search_path = vdr, pg_temp as $$
begin
  perform 1 from marked_copy where id = c for update;
  if not exists (select 1 from copy_evictable(idle, 1000000) e where e.id = c) then return false; end if;
  update marked_copy set status = 'evicted', pages_done = 0, evicted_at = now() where id = c;
  return true;
end $$;

-- Build an evicted copy again, same code, at the priority of someone waiting. Does nothing for any other
-- copy, so calling it again (each strip of a page asks) is harmless. Returns the copy's status.
create function copy_rebuild(c uuid) returns text
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare m marked_copy;
begin
  update marked_copy set status = 'queued', pages_done = 0, rebuilt = coalesce(rebuilt, 0) + 1
    where id = c and status = 'evicted' returning * into m;
  if found then
    insert into job (kind, file_id, payload, priority) values ('mark_copy', m.file_id, jsonb_build_object('copy', c, 'rebuild', true), 10);
    return 'queued';
  end if;
  return (select status from marked_copy where id = c);
end $$;

-- Spares retired before anyone was given one: their pages can go (the row stays, as tracing's record).
create function copy_retired_unshown(lim int default 200) returns setof uuid
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select m.id from vdr.marked_copy m
  where m.status = 'retired' and m.account_id is null and m.evicted_at is null
    and not exists (select 1 from vdr.view_session v where v.copy_id = m.id)
  order by m.created_at limit lim
$$;

create function copy_files_gone(c uuid) returns void
  language sql security definer set search_path = vdr, pg_temp as $$
  update vdr.marked_copy set evicted_at = now(), bytes = 0 where id = c and status in ('retired', 'evicted')
$$;

-- ---------------------------------------------------------------- 2. redactions on main as add-ons
alter table file_version add column derived_from int;          -- the version this one was made from (a redaction)
alter table file_version add column recipe text;               -- how: dataroom/derive.RECIPE and the libraries' versions
alter table file_version add column plain_sha256 bytea;        -- SHA-256 of the clean PDF, to prove a rebuild
alter table file_version add column evicted_at timestamptz;    -- its PDF was dropped from the store (made again on the next read)
alter table file_version add column used_at timestamptz;       -- last read of its PDF (at most once a minute)

-- What derive.py needs to make one version's PDF again from its key: the recipe, the version before (its
-- key, so it is fetched or made again in turn) and the boxes. For the API's and the worker's own use (they
-- already hold the key, from a function that checked access); nothing for a key that is not a derived version.
create function derived_recipe(p_key text)
  returns table (file_id uuid, version int, derived_from int, recipe text, plain_sha256 bytea, wrapped_key bytea, aad text,
                 parent_key text, parent_wrapped bytea, parent_aad text, boxes jsonb)
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select v.file_id, v.version, v.derived_from, v.recipe, v.plain_sha256, v.wrapped_key, v.aad,
         p.storage_key, p.wrapped_key, p.aad,
         coalesce((select jsonb_agg(jsonb_build_array(b.page, b.x, b.y, b.w, b.h) order by b.id) from vdr.redaction_box b
                   where b.file_id = v.file_id and b.version = v.version), '[]')
  from vdr.file_version v join vdr.file_version p on p.file_id = v.file_id and p.version = v.derived_from
  where v.storage_key = p_key and v.derived_from is not null and v.plain_sha256 is not null
$$;

-- Mark a redaction version as derived (only derive.py, after it proved the rebuild gives the same bytes).
create function derived_adopt(f uuid, v int, p_from int, p_recipe text, p_sha bytea) returns boolean
  language sql security definer set search_path = vdr, pg_temp as $$
  update vdr.file_version set derived_from = p_from, recipe = p_recipe, plain_sha256 = p_sha
  where file_id = f and version = v and source = 'redaction' and version > p_from and derived_from is null
  returning true
$$;

-- Versions whose PDF may be dropped, least recently used first: derived, held now, not the file's current
-- version, not read within `idle`, no copy of it queued or being built, no job reading it.
create function derived_evictable(idle interval, lim int default 200)
  returns table (file_id uuid, version int, storage_key text, bytes bigint, recipe text)
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select v.file_id, v.version, v.storage_key, v.bytes, v.recipe from vdr.file_version v join vdr.file f on f.id = v.file_id
  where v.derived_from is not null and v.plain_sha256 is not null and v.evicted_at is null and v.version < f.version
    and coalesce(v.used_at, v.created_at) < now() - idle
    and not exists (select 1 from vdr.view_session s join vdr.marked_copy m on m.id = s.copy_id
                    where m.file_id = v.file_id and m.version = v.version and s.started_at > now() - idle)
    and not exists (select 1 from vdr.marked_copy m where m.file_id = v.file_id and m.version = v.version and m.status in ('queued', 'building'))
    -- work about to read it (a copy carried from it, its text being read): left until done, so it is not made again at once.
    -- Anything else that reads it later (an analysis, a trace) is served by making it again (derive.Rebuilding).
    and not exists (select 1 from vdr.job j where j.file_id = v.file_id and j.status in ('queued', 'running')
                    and j.kind in ('mark_copy', 'index', 'ocr')
                    and ((j.payload->>'version')::int = v.version or (j.payload->>'from')::int = v.version))
  order by coalesce(v.used_at, v.created_at), v.file_id, v.version limit lim
$$;

create function derived_mark(f uuid, v int, evicted boolean) returns void
  language sql security definer set search_path = vdr, pg_temp as $$
  update vdr.file_version set evicted_at = case when evicted then now() end where file_id = f and version = v and derived_from is not null
$$;

-- A derived version's PDF was read, or made again and put back (derive.Rebuilding): it is held again.
create function derived_touch(p_key text) returns void
  language sql security definer set search_path = vdr, pg_temp as $$
  update vdr.file_version set used_at = now(), evicted_at = null where storage_key = p_key and derived_from is not null
    and (evicted_at is not null or used_at is null or used_at < now() - interval '1 minute')
$$;

-- ---------------------------------------------------------------- 3. the store, measured (scripts/measure_store.py)
-- Nothing here: the measurement reads the catalogue and the store only.

revoke execute on function copy_used_at(marked_copy), copy_evictable(interval, int), copy_evict(uuid, interval), copy_rebuild(uuid),
  copy_retired_unshown(int), copy_files_gone(uuid), derived_recipe(text), derived_adopt(uuid, int, int, text, bytea),
  derived_evictable(interval, int), derived_mark(uuid, int, boolean), derived_touch(text) from public;
grant execute on function copy_rebuild(uuid), derived_recipe(text), derived_touch(text), derived_adopt(uuid, int, int, text, bytea) to vdr_app;
grant execute on function copy_used_at(marked_copy), copy_evictable(interval, int), copy_evict(uuid, interval), copy_rebuild(uuid),
  copy_retired_unshown(int), copy_files_gone(uuid), derived_recipe(text), derived_adopt(uuid, int, int, text, bytea),
  derived_evictable(interval, int), derived_mark(uuid, int, boolean), derived_touch(text) to vdr_worker;

-- ---------------------------------------------------------------- 4. search's planner settings stay in search
-- search.py turns sequential and bitmap scans and hash and merge joins off for its statement, so the page table
-- is only ever read by key. Those settings also reached inside the access rules' helpers the statement calls
-- for every file and page, where they made each call take 10 to 20 times as long (can_view_file 12 ms became
-- 200 ms with 2,000 accounts): one outside person's search took 11 s idle, and under load (120 people) all
-- the API's connections waited on searches and everything else got PoolTimeout (Package L load test). Each
-- helper now runs with the default planner, as it does everywhere else; the search statement itself keeps
-- its settings (tests/test_search.py checks its plan).
do $$
declare f regprocedure;
begin
  for f in select p.oid::regprocedure from pg_proc p join pg_namespace n on n.oid = p.pronamespace
           where n.nspname = 'vdr' and p.prosecdef
             and p.proname in ('can_view_file', 'file_scan_held', 'in_room', 'my_line', 'acct_can_room', 'is_staff', 'can', 'can_upload', 'me')
  loop
    execute format('alter function %s set enable_seqscan = on', f);
    execute format('alter function %s set enable_bitmapscan = on', f);
    execute format('alter function %s set enable_hashjoin = on', f);
    execute format('alter function %s set enable_mergejoin = on', f);
  end loop;
end $$;
