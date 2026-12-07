-- 020: the upload gate and background uploads (13 Nov 2026).
--
-- An upload is stored as encrypted parts and the request returns at once. Background jobs then
-- take it through its stages: scanning (ClamAV over its socket), checking (type, structure,
-- active content and hidden details, in the sandboxed document service), preparing pages
-- (conversion, in the same sandbox), any registered after-pages stages (ocr, index) and ready.
-- Only at "ready" does the upload become the file's first version or its next version, so
-- nobody outside Surge sees a file, or a new version of one, before it is ready.
--
-- A file that fails is held: never converted, never shown, listed for staff as "Held: reason".
-- A file the virus scanner could not read (scanner down) is checked and shown to staff as usual,
-- but nobody outside Surge can open it until a scan passes, while the scan_hold setting is on.
set search_path = vdr, public;

-- ---------------------------------------------------------------- the job queue
-- One queue, many pools: each kind has its own workers (dataroom/jobs.py). A job someone is waiting
-- on (priority 10) goes before a spare copy (100) and before a backfill or a rescan (200).
alter table job add column if not exists priority smallint not null default 100;
create index if not exists job_queued on job (kind, priority, id) where status = 'queued';

-- Workers sleep on LISTEN vdr_jobs and wake as soon as a job of their kind is queued.
create function job_notify() returns trigger language plpgsql as $$
begin
  if new.status = 'queued' then perform pg_notify('vdr_jobs', new.kind); end if;
  return new;
end $$;
create trigger job_notify after insert or update of status on job for each row execute function job_notify();

-- ---------------------------------------------------------------- settings
-- On (the default): a file the virus scanner has not read stays out of reach of people outside
-- Surge. Off: it does not wait for the scanner (for a server without ClamAV). Admins only, logged.
alter table app_settings add column scan_hold boolean not null default true;

-- ---------------------------------------------------------------- uploads
create table upload (
  id uuid primary key default gen_random_uuid(),
  file_id uuid not null references file on delete cascade,
  room_id uuid not null references room on delete cascade,
  account_id uuid not null references account,
  kind text not null check (kind in ('file', 'version')),
  name text not null check (length(name) between 1 and 200),
  bytes bigint not null check (bytes between 1 and 214748364800),
  part_size int not null check (part_size between 65536 and 67108864),
  parts int not null check (parts between 1 and 100000),
  note text check (length(note) <= 300),
  then_publish boolean not null default false,          -- staff: publish when ready
  then_notify boolean not null default false,           -- staff: email people outside Surge when ready
  notify_note text check (length(notify_note) <= 2000),
  stage text not null default 'uploading'
    check (stage in ('uploading', 'scanning', 'checking', 'preparing', 'ocr', 'indexing', 'ready', 'held', 'failed', 'cancelled')),
  reason text,                                          -- held or failed: one plain line
  result jsonb not null default '{}',                   -- what the stages found and stored, for the next stage
  version int,                                          -- the version it became
  created_at timestamptz not null default now(),
  stage_at timestamptz not null default now(),
  finished_at timestamptz
);
create index upload_file on upload (file_id, created_at desc);
create index upload_open on upload (stage) where stage not in ('ready', 'held', 'cancelled');

create table upload_part (
  upload_id uuid not null references upload on delete cascade,
  n int not null check (n >= 0),
  bytes int not null check (bytes > 0),
  wrapped_key bytea not null,
  received_at timestamptz not null default now(),
  primary key (upload_id, n)
);

alter table upload enable row level security;
alter table upload_part enable row level security;
-- The uploader sees their own uploads; staff see the uploads of rooms they work in.
create policy own_or_room on upload for select using (account_id = me() or can_room(room_id));
create policy begin_upload on upload for insert with check (
  account_id = me() and stage = 'uploading' and room_id = file_room(file_id)
  and ((kind = 'file' and exists (select 1 from file f where f.id = file_id and f.uploaded_by = me() and f.status = 'checking'))
       or (kind = 'version' and can_in_room('files.upload', room_id)
           and exists (select 1 from file f where f.id = file_id and f.status not in ('checking', 'blocked', 'removed'))))
  and (not then_publish or can_in_room('files.publish', room_id))
  and (not then_notify or can_in_room('files.share', room_id)));
create policy own_parts on upload_part for all
  using (exists (select 1 from upload u where u.id = upload_id and u.account_id = me() and u.stage = 'uploading'))
  with check (exists (select 1 from upload u where u.id = upload_id and u.account_id = me() and u.stage = 'uploading'));
create policy worker_all on upload for all to vdr_worker using (true) with check (true);
create policy worker_all on upload_part for all to vdr_worker using (true) with check (true);
grant select, insert on upload to vdr_app;
grant select, insert, update on upload_part to vdr_app;
grant select, update on upload to vdr_worker;
grant select, delete on upload_part to vdr_worker;
grant insert on job to vdr_worker;
grant usage on sequence job_id_seq to vdr_worker;

-- All parts are in: queue the first stage. Only the uploader, only once.
create function upload_complete(u uuid) returns text language plpgsql security definer set search_path = vdr, pg_temp as $$
declare up upload; got int; total bigint;
begin
  select * into up from upload where id = u for update;
  if not found or up.account_id is distinct from me() then raise exception 'not allowed' using errcode = '42501'; end if;
  if up.stage <> 'uploading' then return up.stage; end if;
  select count(*), coalesce(sum(bytes), 0) into got, total from upload_part where upload_id = u and n < up.parts;
  if got <> up.parts or total <> up.bytes then
    raise exception 'Some parts are missing. Send them again.' using errcode = '22023';
  end if;
  update upload set stage = 'scanning', stage_at = now() where id = u;
  insert into job (kind, file_id, payload, priority) values ('scan', up.file_id, jsonb_build_object('upload', u), 10);
  perform log('file.upload_received', up.room_id, jsonb_build_object('file', up.file_id, 'name', up.name, 'bytes', up.bytes, 'upload', u, 'kind', up.kind));
  return 'scanning';
end $$;

-- A stage that failed (not a hold) can be run again by staff who can upload in that room.
create function upload_retry(u uuid) returns text language plpgsql security definer set search_path = vdr, pg_temp as $$
declare up upload;
begin
  select * into up from upload where id = u for update;
  if not found or not can_in_room('files.upload', up.room_id) then raise exception 'not allowed' using errcode = '42501'; end if;
  if up.stage <> 'failed' then raise exception 'Only a failed upload can be tried again' using errcode = '22023'; end if;
  update upload set stage = 'scanning', reason = null, result = '{}', stage_at = now(), finished_at = null where id = u;
  insert into job (kind, file_id, payload, priority) values ('scan', up.file_id, jsonb_build_object('upload', u), 10);
  perform log('file.upload_retried', up.room_id, jsonb_build_object('file', up.file_id, 'name', up.name, 'upload', u));
  return 'scanning';
end $$;

-- Staff change what happens when an upload is ready (publish it, tell people outside) while it is
-- still on its way. Too late once it is ready: then they publish and notify as for any file.
create function upload_when_ready(u uuid, p_publish boolean, p_notify boolean, p_note text) returns text
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare up upload;
begin
  select * into up from upload where id = u for update;
  if not found or up.account_id is distinct from me() or not is_staff() then raise exception 'not allowed' using errcode = '42501'; end if;
  if up.stage in ('ready', 'held', 'cancelled') then raise exception 'This upload has finished' using errcode = '22023'; end if;
  if p_publish and up.kind = 'file' and not can_in_room('files.publish', up.room_id) then raise exception 'not allowed' using errcode = '42501'; end if;
  if p_notify and not can_in_room('files.share', up.room_id) then raise exception 'not allowed' using errcode = '42501'; end if;
  update upload set then_publish = (p_publish and up.kind = 'file'), then_notify = p_notify,
                    notify_note = nullif(left(coalesce(p_note, ''), 2000), '') where id = u;
  return up.stage;
end $$;

-- The uploader stops an upload before all its parts are in. A new file goes with it.
create function upload_cancel(u uuid) returns void language plpgsql security definer set search_path = vdr, pg_temp as $$
declare up upload;
begin
  select * into up from upload where id = u for update;
  if not found or up.account_id is distinct from me() then raise exception 'not allowed' using errcode = '42501'; end if;
  if up.stage <> 'uploading' then raise exception 'This upload is already complete' using errcode = '22023'; end if;
  update upload set stage = 'cancelled', stage_at = now(), finished_at = now() where id = u;
  delete from upload_part where upload_id = u;
  if up.kind = 'file' then
    update file set status = 'removed' where id = up.file_id and status = 'checking';
  end if;
  perform log('file.upload_cancelled', up.room_id, jsonb_build_object('file', up.file_id, 'name', up.name, 'upload', u));
end $$;

-- ---------------------------------------------------------------- what the gate found, per version
create table file_gate (
  file_id uuid not null,
  version int not null,
  scan text not null default 'not_scanned' check (scan in ('clean', 'not_scanned')),
  scan_engine text,
  scan_ms int,
  scanned_at timestamptz,
  scrubbed jsonb not null default '[]',      -- "Removed from this file"
  flags jsonb not null default '[]',         -- still in the file, worth a look
  outside_key text,                          -- the Office file with hidden details removed, for outside editors
  outside_wrapped bytea,
  outside_aad text,
  outside_bytes bigint,
  recorded_at timestamptz,
  primary key (file_id, version),
  foreign key (file_id, version) references file_version on delete cascade
);
alter table file_gate enable row level security;
create policy staff_read on file_gate for select using (can_room(file_room(file_id)));
create policy worker_read on file_gate for select to vdr_worker using (true);
grant select on file_gate to vdr_app, vdr_worker;

-- Every version made from now on starts as not scanned, whatever made it. The gate then records
-- what it found; a path that forgets stays held (fail closed) until a rescan passes.
create function file_gate_default() returns trigger language plpgsql security definer set search_path = vdr, pg_temp as $$
begin
  insert into file_gate (file_id, version) values (new.file_id, new.version) on conflict do nothing;
  return new;
end $$;
create trigger file_gate_default after insert on file_version for each row execute function file_gate_default();

-- Record the gate's findings for a version, once. Same people as set_original.
create function gate_record(f uuid, v int, p_scan text, p_engine text, p_ms int, p_scrubbed jsonb, p_flags jsonb,
                            p_out_key text, p_out_wrapped bytea, p_out_aad text, p_out_bytes bigint)
  returns void language plpgsql security definer set search_path = vdr, pg_temp as $$
declare r uuid := file_room(f);
begin
  if not (can_in_room('files.upload', r) or can_in_room('files.edit', r) or can_in_room('files.redact', r)
          or (can_in_room('files.create', r) and v = 1 and exists (select 1 from file where id = f and uploaded_by = me()))
          or (not is_staff() and exists (select 1 from file where id = f and uploaded_by = me()))
          or (not is_staff() and exists (select 1 from file_version where file_id = f and version = v and created_by = me()))) then
    raise exception 'not allowed' using errcode = '42501';
  end if;
  update file_gate set scan = p_scan, scan_engine = p_engine, scan_ms = p_ms,
                       scanned_at = case when p_scan = 'clean' then now() end,
                       scrubbed = coalesce(p_scrubbed, '[]'), flags = coalesce(p_flags, '[]'),
                       outside_key = p_out_key, outside_wrapped = p_out_wrapped, outside_aad = p_out_aad, outside_bytes = p_out_bytes,
                       recorded_at = now()
   where file_id = f and version = v and recorded_at is null;
  if not found then raise exception 'already recorded' using errcode = '22023'; end if;
  perform log('file.gate', r, jsonb_build_object('file', f, 'version', v, 'scan', p_scan, 'engine', p_engine, 'ms', p_ms,
                                                 'scrubbed', p_scrubbed, 'flags', p_flags));
end $$;

-- The rescan of a version the scanner could not read before. Worker only.
create function gate_rescanned(f uuid, v int, p_status text, p_engine text, p_signature text, p_ms int)
  returns void language plpgsql security definer set search_path = vdr, pg_temp as $$
declare fl file;
begin
  select * into fl from file where id = f for update;
  if not found then return; end if;
  if p_status = 'clean' then
    update file_gate set scan = 'clean', scan_engine = p_engine, scan_ms = p_ms, scanned_at = now()
     where file_id = f and version = v and scan = 'not_scanned';
    if found then perform log('file.scan_passed', fl.room_id, jsonb_build_object('file', f, 'version', v, 'engine', p_engine, 'ms', p_ms)); end if;
  elsif p_status = 'infected' then
    -- found after the fact: the whole file is held at once, for everyone
    update file set status = 'blocked', block_reason = 'Virus found (' || p_signature || ')' where id = f and status <> 'removed';
    perform log('file.blocked', fl.room_id, jsonb_build_object('file', f, 'version', v, 'reason', 'Virus found (' || p_signature || ')',
                                                               'engine', p_engine, 'rescan', true));
  end if;
end $$;

-- Versions waiting for a scan (current versions of files not removed), oldest first.
create function gate_unscanned(lim int default 20) returns table (file_id uuid, version int)
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select g.file_id, g.version from vdr.file_gate g join vdr.file f on f.id = g.file_id and f.version = g.version
  where g.scan = 'not_scanned' and f.status not in ('removed', 'blocked', 'checking')
    and not exists (select 1 from vdr.job j where j.kind = 'scan' and j.file_id = g.file_id and j.status in ('queued', 'running'))
  order by g.version, f.updated_at limit lim
$$;

-- Whether a file is out of reach of people outside Surge because its current version has not been
-- scanned. Versions from before 020 have no row and are not held.
create function file_scan_held(f uuid) returns boolean language sql stable security definer set search_path = vdr, pg_temp as $$
  select coalesce((select g.scan = 'not_scanned' from vdr.file fi join vdr.file_gate g on g.file_id = fi.id and g.version = fi.version
                   where fi.id = f), false)
     and (select scan_hold from vdr.app_settings)
$$;

-- Same as 014, with one rule first: a file held for its scan gives nobody outside Surge anything.
-- Every outside door goes through here (my_file_level, can_view_file, open_document, session_copy,
-- my_file_can_download, my_file_can_edit, the Office token checks). Keep this line in any redefinition.
create or replace function file_level_core(f uuid, acc uuid, grps uuid[]) returns access_level
  language plpgsql stable security definer set search_path = vdr, pg_temp as $$
declare fl record; st file_setting; p_hidden boolean; p_level access_level; g_hidden boolean; g_level access_level; inherited access_level;
begin
  if file_scan_held(f) then return null; end if;
  select id, room_id, folder_id into fl from file where id = f;
  if not found then return null; end if;
  select * into st from file_setting where file_id = f;
  if st.access_ends_at is not null and st.access_ends_at <= now() then return null; end if;
  if not exists (select 1 from room_group g where g.id = any(grps) and g.room_id = fl.room_id) then return null; end if;
  if acc is not null then
    select p.hidden, case when p.ends_at is null or p.ends_at > now() then p.level end into p_hidden, p_level
      from file_perm p where p.file_id = f and p.account_id = acc;
    if coalesce(p_hidden, false) then return null; end if;
  end if;
  select coalesce(bool_or(p.hidden), false) into g_hidden from file_perm p where p.file_id = f and p.group_id = any(grps);
  if not g_hidden then
    select max(p.level) into g_level from file_perm p
      where p.file_id = f and p.group_id = any(grps) and not p.hidden and (p.ends_at is null or p.ends_at > now());
    if not coalesce(st.restricted, false) then
      inherited := folder_level_core(fl.folder_id, acc, grps);
      if inherited < 'view' then inherited := null; end if;
    end if;
  end if;
  return greatest(p_level, g_level, inherited);
end $$;

-- Same as 012: an outside editor opens the copy with hidden details removed when the gate made one.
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
$$;

revoke execute on function upload_complete(uuid), upload_retry(uuid), upload_when_ready(uuid, boolean, boolean, text), upload_cancel(uuid), gate_record(uuid, int, text, text, int, jsonb, jsonb, text, bytea, text, bigint),
  gate_rescanned(uuid, int, text, text, text, int), gate_unscanned(int), file_scan_held(uuid), file_gate_default(), job_notify() from public;
grant execute on function upload_complete(uuid), upload_retry(uuid), upload_when_ready(uuid, boolean, boolean, text), upload_cancel(uuid), file_scan_held(uuid) to vdr_app;
grant execute on function gate_record(uuid, int, text, text, int, jsonb, jsonb, text, bytea, text, bigint) to vdr_app, vdr_worker;
grant execute on function gate_rescanned(uuid, int, text, text, text, int), gate_unscanned(int) to vdr_worker;
-- The worker finishes an upload as the person who sent it (vdr.account_id set to them), through the
-- same functions the API uses, so every permission check and log entry is the one an upload always had.
grant execute on function file_checked(uuid, boolean, int, bigint, bytea, text, bytea, text, jsonb),
  add_version(uuid, int, bigint, bytea, text, bytea, text, jsonb, text, text),
  set_original(uuid, int, text, text, bytea, text, bigint, bytea), publish_file(uuid, boolean),
  log(text, uuid, jsonb), file_people(uuid), alerts_due(uuid, text),
  set_sheet_layout(uuid, int, text, bytea, text, int, text[], int[], int[], int[], text[]) to vdr_worker;   -- 018: a spreadsheet's layout, at Ready
-- Room names and people's names for the emails sent when an upload is ready.
create policy worker_read on room for select to vdr_worker using (true);
create policy worker_read on account for select to vdr_worker using (true);
grant select on room, account to vdr_worker;
