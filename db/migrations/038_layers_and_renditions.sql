-- Seams for add-on layers and renditions (Package A of the content editing and branches plan, 16 Nov 2026).
--
-- Ram's rule: the original of a version is never changed. Every redaction, edit and branch is an add-on
-- layer on top of it, and what a person is served (a rendition) is built from the original plus layers.
-- This migration lays the ground and changes nothing anyone is served:
--   1. file_original refuses UPDATE, DELETE and TRUNCATE (a delete of the whole version still cascades).
--   2. file_layer: one row per add-on. Nothing writes it yet.
--   3. rendition: the recipe and record of a built rendition. Nothing writes it yet.
--   4. A nullable rendition_id on marked_copy, view_session, doc_chunk, file_text, sheet_layout and
--      compare_visit. Null means main, so every existing row stays what it was.
--   5. main_rendition(), my_rendition(f) (main for everyone who may see the file, null for anyone else)
--      and rendition_blob(f, r, v) (where the bytes of a rendition are, or a build is queued).
-- Nothing calls my_rendition or rendition_blob yet; the leak-path package moves the readers onto them.
-- See docs/DECISIONS.md, "Layers and renditions: the seams (migration 038)".
--
-- Safe on the live database: additive only. Each ALTER TABLE adds a nullable column with no default
-- (a catalogue change, no table rewrite or scan) or a NOT VALID foreign key (no scan of existing rows,
-- which are all null). New tables are empty. The locks are held for the few milliseconds the file takes,
-- and lock_timeout stops it from queueing other work behind a long transaction: it fails instead, and
-- is run again.
set search_path = vdr, public;
set local lock_timeout = '3s';

-- ---------------------------------------------------------------- 1. originals are immutable
-- Only a whole version going away (its file_version row deleted) may take its original with it: that
-- delete comes through the foreign key's cascade, one trigger level down. A later purge_original()
-- (admin, logged; plan section 5.3) will be the one function allowed to replace an original.
create function original_frozen() returns trigger language plpgsql set search_path = vdr, pg_temp as $$
begin
  if tg_op = 'DELETE' and pg_trigger_depth() > 1 then
    return old;
  end if;
  raise exception 'the original of a version is never changed' using errcode = '42501';
end $$;
create trigger file_original_frozen before update or delete on file_original for each row execute function original_frozen();
create trigger file_original_no_truncate before truncate on file_original for each statement execute function original_frozen();

-- ---------------------------------------------------------------- the main line
-- The rendition id that means "main": what every existing row (rendition_id null) is. Never a real
-- rendition's id (those are random v4 uuids, and rendition.id refuses this one).
create function main_rendition() returns uuid language sql immutable parallel safe as
  $$ select '00000000-0000-0000-0000-000000000000'::uuid $$;

-- ---------------------------------------------------------------- 2. layers
create table file_layer (
  id uuid primary key default gen_random_uuid(),
  file_id uuid not null,
  base_version int not null,                    -- the version whose original it sits on
  branch_id uuid,                               -- null: main. The branch table and its key come with the branch schema.
  kind text not null check (kind in ('office_delta', 'pdf_ops', 'text_delta', 'redaction_set')),
  ord int not null,                             -- applied in this order: content edits, then redactions, then stage layers
  payload jsonb not null default '{}',          -- rows, or the key of an encrypted delta blob
  content_hash bytea not null,                  -- part of every rendition key built with it
  enabled boolean not null default true,
  created_by uuid not null references account,
  created_at timestamptz not null default now(),
  disabled_by uuid references account,
  disabled_at timestamptz,
  foreign key (file_id, base_version) references file_version on delete cascade,
  unique nulls not distinct (file_id, base_version, branch_id, ord),
  check (enabled or disabled_at is not null)
);
create index on file_layer (file_id, base_version);

-- A layer is never deleted (only with its whole version) and never rewritten: it is switched off and on.
create function layer_frozen() returns trigger language plpgsql set search_path = vdr, pg_temp as $$
begin
  if tg_op = 'DELETE' then
    if pg_trigger_depth() > 1 then return old; end if;
    raise exception 'a layer is never deleted; switch it off' using errcode = '42501';
  end if;
  if (new.id, new.file_id, new.base_version, new.branch_id, new.kind, new.ord, new.payload, new.content_hash, new.created_by, new.created_at)
     is distinct from (old.id, old.file_id, old.base_version, old.branch_id, old.kind, old.ord, old.payload, old.content_hash, old.created_by, old.created_at) then
    raise exception 'a layer is never rewritten; add another' using errcode = '42501';
  end if;
  return new;
end $$;
create trigger file_layer_frozen before update or delete on file_layer for each row execute function layer_frozen();

-- ---------------------------------------------------------------- 3. renditions: recipe and record
-- The blob is a cache: blob_* are null when it has not been built or has been evicted. What is kept for
-- good is the recipe (key, layers, engine) and the record (pages, page map, pixel hashes, verify report).
create table rendition (
  id uuid primary key default gen_random_uuid() check (id <> main_rendition()),
  file_id uuid not null,
  base_version int not null,
  content_key bytea not null,                   -- hash of the original's hash, the ordered layer hashes and the engine version
  layers uuid[] not null default '{}',          -- file_layer ids, in the order applied
  engine text not null,                         -- our code, the LibreOffice build, the font library hash
  status text not null default 'queued' check (status in ('queued', 'building', 'ready', 'failed')),
  pages int,
  page_map jsonb,                               -- per page: taken from main by reference, or built here
  page_hashes bytea[],                          -- pixel hash per page at the standard width
  verify_report jsonb,
  frozen boolean not null default false,        -- kept, never evicted (served under an engine being retired)
  blob_key text,                                -- the cached bytes, encrypted; null when not built or evicted
  blob_wrapped bytea,
  blob_aad text,
  blob_at timestamptz,
  created_at timestamptz not null default now(),
  ready_at timestamptz,
  foreign key (file_id, base_version) references file_version on delete cascade,
  unique (file_id, content_key),                -- two branches whose layers come to the same content share one
  check ((blob_key is null) = (blob_wrapped is null) and (blob_key is null) = (blob_aad is null))
);

-- The recipe never changes once written; the record and the cache do.
create function rendition_recipe_frozen() returns trigger language plpgsql set search_path = vdr, pg_temp as $$
begin
  if tg_op = 'DELETE' then
    if pg_trigger_depth() > 1 then return old; end if;
    raise exception 'a rendition''s record is kept; evict its blob instead' using errcode = '42501';
  end if;
  if (new.id, new.file_id, new.base_version, new.content_key, new.layers, new.engine, new.created_at)
     is distinct from (old.id, old.file_id, old.base_version, old.content_key, old.layers, old.engine, old.created_at) then
    raise exception 'a rendition''s recipe never changes; build another' using errcode = '42501';
  end if;
  return new;
end $$;
create trigger rendition_recipe_frozen before update or delete on rendition for each row execute function rendition_recipe_frozen();

-- ---------------------------------------------------------------- row-level security
-- Staff who work in the room read both; the worker reads layers and builds renditions; nobody outside
-- Surge reads either directly (they are served through the functions below).
alter table file_layer enable row level security;
alter table rendition enable row level security;
create policy staff_read on file_layer for select using (can_room(file_room(file_id)));
create policy worker_read on file_layer for select to vdr_worker using (true);
create policy staff_read on rendition for select using (can_room(file_room(file_id)));
create policy worker_all on rendition for all to vdr_worker using (true) with check (true);
grant select on file_layer, rendition to vdr_app;
grant select on file_layer to vdr_worker;
grant select, insert, update on rendition to vdr_worker;

-- ---------------------------------------------------------------- 4. rendition_id where things are per rendition
-- Null means main. NOT VALID: existing rows are all null, so there is nothing to check, and no scan.
alter table marked_copy add column rendition_id uuid;
alter table view_session add column rendition_id uuid;
alter table doc_chunk add column rendition_id uuid;
alter table file_text add column rendition_id uuid;
alter table sheet_layout add column rendition_id uuid;
alter table compare_visit add column rendition_id uuid;
alter table marked_copy add constraint marked_copy_rendition foreign key (rendition_id) references rendition not valid;
alter table view_session add constraint view_session_rendition foreign key (rendition_id) references rendition not valid;
alter table doc_chunk add constraint doc_chunk_rendition foreign key (rendition_id) references rendition not valid;
alter table file_text add constraint file_text_rendition foreign key (rendition_id) references rendition not valid;
alter table sheet_layout add constraint sheet_layout_rendition foreign key (rendition_id) references rendition not valid;
alter table compare_visit add constraint compare_visit_rendition foreign key (rendition_id) references rendition not valid;

-- ---------------------------------------------------------------- 5. who is served what
-- The rendition the caller is served for a file. Today: main for everyone who may see the file. Null
-- for anyone who may not (and, once branches exist, for someone whose branch is being prepared or held):
-- null never means main. Compare with coalesce(t.rendition_id, main_rendition()) = my_rendition(f),
-- which is never true for null.
create function my_rendition(f uuid) returns uuid language sql stable security definer set search_path = vdr, pg_temp as $$
  select case when vdr.can_room(fl.room_id) or (fl.status = 'published' and vdr.can_view_file(fl.id))
              then vdr.main_rendition() end
  from vdr.file fl where fl.id = f and vdr.me() is not null
$$;

-- Where the bytes of a rendition are, for someone allowed them: the caller is served it (my_rendition),
-- or works in the file's room. Main is the version's own PDF (the current version, or v; someone outside
-- Surge only a version they hold a copy of, as session_source allows). Any other rendition: its cached
-- blob, or, when it is not built or was evicted, nothing but ready = false and a build queued at
-- priority 10 for the caller to wait on. It never returns other bytes in place of the ones asked for.
create function rendition_blob(f uuid, r uuid, v int default null)
  returns table (storage_key text, wrapped_key bytea, aad text, ready boolean)
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare fl file; staff boolean; rn rendition;
begin
  select * into fl from file where id = f;
  if not found or r is null then return; end if;
  staff := can_room(fl.room_id);
  if not staff and r is distinct from my_rendition(f) then return; end if;
  if r = main_rendition() then
    return query select fv.storage_key, fv.wrapped_key, fv.aad, true from file_version fv
      where fv.file_id = f and fv.version = coalesce(v, fl.version)
        and (staff or fv.version = fl.version
             or exists (select 1 from marked_copy m where m.file_id = f and m.version = fv.version and m.account_id = me()));
    return;
  end if;
  select * into rn from rendition where id = r and file_id = f and (v is null or base_version = v);
  if not found then return; end if;
  if rn.blob_key is not null then
    return query select rn.blob_key, rn.blob_wrapped, rn.blob_aad, true;
    return;
  end if;
  perform pg_advisory_xact_lock(hashtext('rendition' || r::text));
  if not exists (select 1 from job where kind = 'build_rendition' and status in ('queued', 'running') and payload->>'rendition' = r::text) then
    insert into job (kind, file_id, payload, priority) values ('build_rendition', f, jsonb_build_object('rendition', r), 10);
  else
    update job set priority = 10 where kind = 'build_rendition' and status = 'queued' and payload->>'rendition' = r::text and priority > 10;
  end if;
  return query select null::text, null::bytea, null::text, false;
end $$;

revoke all on function original_frozen(), layer_frozen(), rendition_recipe_frozen() from public;
revoke all on function my_rendition(uuid), rendition_blob(uuid, uuid, int) from public;
grant execute on function main_rendition() to vdr_app, vdr_worker;
grant execute on function my_rendition(uuid), rendition_blob(uuid, uuid, int) to vdr_app;
