-- One-time document analysis (Package Y of the content editing and branches plan, section 16; 16 Nov 2026).
--
-- An original never changes, so each version's PDF is analysed once (job kind `analyse`, dataroom/analysis.py)
-- and the result is kept and reused by every reader:
--   analysis          one per document bytes (sha256 of the PDF) and analyser version
--   analysis_record   one per page drawing (copies.page_prints) and analyser version: an encrypted record in the
--                     store. Two versions that share a page share its record.
--   analysis_page     which record each page of an analysis is
--   analysis_font     the font matcher's inputs, one per font program and analyser version
--   analysis_version  which analysis each version uses (more than one while a new analyser is backfilled)
--   analysis_pin      something that must keep an old analysis (a frozen rendition, a saved PDF edit, a
--                     resolved mark); later packages write it. prune() never deletes a pinned analysis.
-- Readers get records through analysis_of(f, v) (staff of the room, or the worker); outside people get nothing
-- here (they must be served through their rendition; Package G). analysis_request(f, v, want, prio) queues
-- one job per version, none when the analysis exists.
-- A version is queued when its scan passes (as 025 queues reading it for search), and again when the
-- product's OCR adds pages to its text source (file_text.ocr_pages), so waiting pages get their OCR text.
-- See docs/DECISIONS.md, "One-time document analysis".
--
-- Safe on the live database: new tables (empty), new functions, and two new AFTER triggers on file_gate and
-- file_text that only insert a job row. No existing table is altered or scanned. Existing versions are not
-- queued here: `python -m dataroom.analysis backfill` queues them at backfill priority when Ram chooses.
set search_path = vdr, public;
set local lock_timeout = '3s';

create table analysis (
  id bigserial primary key,
  doc_sha256 bytea not null check (length(doc_sha256) = 32),   -- of the version's PDF, as stored (decrypted)
  analyser int not null check (analyser > 0),
  status text not null default 'running' check (status in ('running', 'ready', 'failed')),
  pages int,
  pages_made int,                     -- pages whose record this analysis made; the rest were shared
  bytes bigint,                       -- stored size of the records it made
  seconds real,
  error text,
  created_at timestamptz not null default now(),
  done_at timestamptz,
  unique (doc_sha256, analyser)
);

create table analysis_record (
  page_hash bytea not null,           -- copies.page_prints: everything the page is drawn from
  analyser int not null check (analyser > 0),
  storage_key text not null unique,   -- the encrypted record; a rewrite (OCR arrived) gets a new key
  wrapped_key bytea not null,
  aad text not null,
  bytes int not null,
  ocr text not null check (ocr in ('none', 'waiting', 'done')),
  scan text,                          -- textindex.needs_ocr's reason, when the page needs OCR
  table_flag boolean not null default false,
  missing text[] not null default '{}',   -- parts not made yet (table_structure, for a table model)
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  primary key (page_hash, analyser)
);

create table analysis_page (
  analysis_id bigint not null references analysis on delete cascade,
  page int not null check (page > 0),
  page_hash bytea not null,
  analyser int not null,
  primary key (analysis_id, page),
  foreign key (page_hash, analyser) references analysis_record
);
create index analysis_page_record on analysis_page (page_hash, analyser);

create table analysis_font (
  font_key bytea not null,            -- analysis.font_key: the embedded program's bytes
  analyser int not null check (analyser > 0),
  name text not null,
  storage_key text not null unique,
  wrapped_key bytea not null,
  aad text not null,
  bytes int not null,
  created_at timestamptz not null default now(),
  primary key (font_key, analyser)
);

create table analysis_version (
  file_id uuid not null,
  version int not null,
  analysis_id bigint not null references analysis on delete cascade,
  created_at timestamptz not null default now(),
  primary key (file_id, version, analysis_id),
  foreign key (file_id, version) references file_version on delete cascade
);
create index analysis_version_analysis on analysis_version (analysis_id);

create table analysis_pin (
  analysis_id bigint not null references analysis on delete restrict,
  holder text not null,               -- what needs it, e.g. 'rendition:<uuid>'
  created_at timestamptz not null default now(),
  primary key (analysis_id, holder)
);

alter table analysis enable row level security;
alter table analysis_record enable row level security;
alter table analysis_page enable row level security;
alter table analysis_font enable row level security;
alter table analysis_version enable row level security;
alter table analysis_pin enable row level security;
create policy worker_all on analysis for all to vdr_worker using (true) with check (true);
create policy worker_all on analysis_record for all to vdr_worker using (true) with check (true);
create policy worker_all on analysis_page for all to vdr_worker using (true) with check (true);
create policy worker_all on analysis_font for all to vdr_worker using (true) with check (true);
create policy worker_all on analysis_version for all to vdr_worker using (true) with check (true);
create policy worker_all on analysis_pin for all to vdr_worker using (true) with check (true);
grant select, insert, update, delete on analysis, analysis_record, analysis_page, analysis_font, analysis_version, analysis_pin to vdr_worker;
grant usage on sequence analysis_id_seq to vdr_worker;
-- vdr_app reads nothing directly: a record holds a page's full text, and records are shared between files,
-- so access goes through analysis_of(), which checks the file.

-- Who may read or ask for a version's analysis: the worker, or staff who work in the file's room.
create function analysis_allowed(f uuid) returns boolean language sql stable security definer set search_path = vdr, pg_temp as $$
  select session_user = 'vdr_worker' or (is_staff() and can_room(file_room(f)))
$$;

-- The records of a version's analysis under the newest analyser that has a ready one (an older one stays
-- readable until a newer one exists). No rows: not analysed yet, or not allowed.
create function analysis_of(f uuid, v int)
  returns table (analysis_id bigint, analyser int, pages int, page int, page_hash bytea, storage_key text,
                 wrapped_key bytea, aad text, ocr text, table_flag boolean, missing text[])
  language sql stable security definer set search_path = vdr, pg_temp as $$
  with best as (
    select a.id, a.analyser, a.pages from analysis_version av join analysis a on a.id = av.analysis_id
    where av.file_id = f and av.version = v and a.status = 'ready' and analysis_allowed(f)
    order by a.analyser desc limit 1)
  select b.id, b.analyser, b.pages, p.page, p.page_hash, r.storage_key, r.wrapped_key, r.aad, r.ocr, r.table_flag, r.missing
  from best b join analysis_page p on p.analysis_id = b.id
  join analysis_record r on r.page_hash = p.page_hash and r.analyser = p.analyser
  order by p.page
$$;

-- One queued analyse job per version at a time (a running one may have read the version before OCR arrived,
-- so it does not count).
create function analysis_queue(f uuid, v int, prio int) returns void language plpgsql security definer set search_path = vdr, pg_temp as $$
begin
  if not exists (select 1 from job j where j.kind = 'analyse' and j.file_id = f and j.status = 'queued'
                 and (j.payload->>'version')::int = v) then
    insert into job (kind, file_id, payload, priority) values ('analyse', f, jsonb_build_object('version', v), prio);
  end if;
end $$;

-- Ask for a version's analysis (want: the caller's analyser version): 'ready' when it exists, nothing queued;
-- else 'queued'; 'not allowed' for anyone but the worker and staff of the room.
create function analysis_request(f uuid, v int, want int, prio int) returns text language plpgsql security definer set search_path = vdr, pg_temp as $$
begin
  if not analysis_allowed(f) then
    return 'not allowed';
  end if;
  if exists (select 1 from analysis_version av join analysis a on a.id = av.analysis_id
             where av.file_id = f and av.version = v and a.analyser >= want and a.status = 'ready') then
    return 'ready';
  end if;
  if not exists (select 1 from file_version where file_id = f and version = v) then
    return 'not allowed';
  end if;
  perform analysis_queue(f, v, greatest(prio, 10));
  return 'queued';
end $$;

-- When the scan passes a version (020's gate), as 025 queues reading it for search.
create function analysis_scan_passed() returns trigger language plpgsql security definer set search_path = vdr, pg_temp as $$
begin
  if exists (select 1 from file f where f.id = new.file_id and f.status not in ('removed', 'blocked')) then
    perform analysis_queue(new.file_id, new.version, 100);
  end if;
  return new;
end $$;
create trigger file_gate_analysis after update of scan on file_gate for each row
  when (new.scan = 'clean' and old.scan is distinct from 'clean') execute function analysis_scan_passed();

-- When the product's OCR adds pages to main's text source, so the analysis's waiting pages get their text.
create function analysis_ocr_arrived() returns trigger language plpgsql security definer set search_path = vdr, pg_temp as $$
begin
  perform analysis_queue(new.file_id, new.version, 100);
  return new;
end $$;
create trigger file_text_analysis after update of ocr_pages on file_text for each row
  when (new.rendition_id is null and cardinality(new.ocr_pages) > 0 and new.ocr_pages is distinct from old.ocr_pages)
  execute function analysis_ocr_arrived();

revoke execute on function analysis_allowed(uuid), analysis_of(uuid, int), analysis_queue(uuid, int, int),
  analysis_request(uuid, int, int, int), analysis_scan_passed(), analysis_ocr_arrived() from public;
grant execute on function analysis_allowed(uuid), analysis_of(uuid, int), analysis_request(uuid, int, int, int) to vdr_app, vdr_worker;
