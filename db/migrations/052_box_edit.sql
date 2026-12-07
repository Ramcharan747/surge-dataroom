-- The box editor's engine (package S; plan sections 3.1, 4, 14; docs/DECISIONS.md, "Box edit engine").
--
--   1. pdf_edit_version: which version a box edit made, from which base, with which layer. A box edit is a
--      file_layer of kind 'pdf_ops' on its base version (the operations, replayed on the base's PDF), and
--      the version list shows it as a version, as today (plan section 4: "A main edit in the browser becomes
--      an edit layer on the current original; the version list shows it as a version"). This row is what
--      ties the two: version v+1 IS base + layer. Contract for package F: a pdf_ops layer named here is the
--      recipe of that later version, not an add-on to its base version's main rendition.
--   2. pdf_block_map: a version's block map, made once by the job block_map and kept in the store
--      (encrypted). The row says it exists and for which engine (the engine and the font library's hash).
--   3. pdf_ops_save(...): the one writer of both the layer and the link, for someone who may edit files in
--      the room, right after add_version made the new version.
--   4. block_map_queue(...): queue the job for a version, once.
--
-- Safe on the live database: two new, empty tables, their policies and grants, two functions. No existing
-- table, row or function is changed. file_layer is only inserted into, through the function, as 038
-- intends ("never deleted, never rewritten"). lock_timeout as the others.
set search_path = vdr, public;
set local lock_timeout = '3s';

create table pdf_edit_version (
  file_id uuid not null,
  version int not null,                          -- the version the edit made
  base_version int not null,                     -- the version whose PDF the operations replay on
  layer_id uuid not null unique references file_layer,
  created_by uuid not null references account,
  created_at timestamptz not null default now(),
  primary key (file_id, version),
  foreign key (file_id, version) references file_version on delete cascade,
  foreign key (file_id, base_version) references file_version on delete cascade,
  check (base_version < version)
);

create table pdf_block_map (
  file_id uuid not null,
  version int not null,
  engine text not null check (engine ~ '^[A-Za-z0-9.+_-]{1,80}$'),
  storage_key text not null,                     -- sealed JSON in the store (wrapped key in front, as drawings)
  pages int not null check (pages >= 0),
  blocks int not null check (blocks >= 0),
  report jsonb not null default '{}',            -- timings, skipped text, fonts matched
  made_at timestamptz not null default now(),
  primary key (file_id, version, engine),
  foreign key (file_id, version) references file_version on delete cascade
);

alter table pdf_edit_version enable row level security;
alter table pdf_block_map enable row level security;
create policy staff_read on pdf_edit_version for select using (can_room(file_room(file_id)));
create policy worker_read on pdf_edit_version for select to vdr_worker using (true);
create policy staff_read on pdf_block_map for select using (can_room(file_room(file_id)));
create policy worker_all on pdf_block_map for all to vdr_worker using (true) with check (true);
grant select on pdf_edit_version, pdf_block_map to vdr_app;
grant select on pdf_edit_version to vdr_worker;
grant select, insert, update on pdf_block_map to vdr_worker;

-- A box edit saved: its operations become a pdf_ops layer on the base version, and the version add_version
-- just made is recorded as that layer's result. Called in the same transaction as add_version.
create function pdf_ops_save(f uuid, p_base int, p_version int, p_payload jsonb, p_hash bytea) returns uuid
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare fl file; id_ uuid; n int;
begin
  select * into fl from file where id = f;
  if not found or not can_room(fl.room_id) then
    raise exception 'not found' using errcode = '42704';
  end if;
  if not can_in_room('files.edit', fl.room_id) then
    raise exception 'Your role cannot edit files' using errcode = '42501';
  end if;
  -- the result must be the file's current version, just made by an edit, newer than its base
  if fl.version <> p_version or p_base >= p_version
     or not exists (select 1 from file_version where file_id = f and version = p_version and source = 'edit')
     or not exists (select 1 from file_version where file_id = f and version = p_base) then
    raise exception 'not the version this edit made' using errcode = '22023';
  end if;
  if jsonb_typeof(p_payload->'ops') is distinct from 'array' or octet_length(p_hash) <> 32 then
    raise exception 'operations missing' using errcode = '22023';
  end if;
  select coalesce(max(ord), 0) + 1 into n from file_layer where file_id = f and base_version = p_base and branch_id is null;
  insert into file_layer (file_id, base_version, branch_id, kind, ord, payload, content_hash, created_by)
    values (f, p_base, null, 'pdf_ops', n, p_payload, p_hash, me()) returning id into id_;
  insert into pdf_edit_version (file_id, version, base_version, layer_id, created_by) values (f, p_version, p_base, id_, me());
  return id_;
end $$;

-- Queue the block map of a version, once per engine, for staff who work in the room (the box editor opens).
create function block_map_queue(f uuid, v int, p_engine text, p_priority int default 50) returns boolean
  language plpgsql security definer set search_path = vdr, pg_temp as $$
begin
  if not can_room(file_room(f)) then
    raise exception 'not found' using errcode = '42704';
  end if;
  if exists (select 1 from pdf_block_map where file_id = f and version = v and engine = p_engine)
     or not exists (select 1 from file_version where file_id = f and version = v) then
    return false;
  end if;
  perform pg_advisory_xact_lock(hashtext('block_map' || f::text || v::text));
  if exists (select 1 from job where kind = 'block_map' and status in ('queued', 'running') and file_id = f
             and payload->>'version' = v::text and payload->>'engine' = p_engine) then
    return false;
  end if;
  insert into job (kind, file_id, payload, priority)
    values ('block_map', f, jsonb_build_object('version', v, 'engine', p_engine), greatest(10, least(p_priority, 200)));
  return true;
end $$;

revoke all on function pdf_ops_save(uuid, int, int, jsonb, bytea), block_map_queue(uuid, int, text, int) from public;
grant execute on function pdf_ops_save(uuid, int, int, jsonb, bytea), block_map_queue(uuid, int, text, int) to vdr_app;
