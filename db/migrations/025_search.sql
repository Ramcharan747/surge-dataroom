-- Search inside documents, OCR for scanned pages, and the page words Trace a leak can match against
-- (13 Nov 2026, branch `search`; written as 021, renumbered 025 so it runs after 020 to 024 everywhere).
--
-- Only bytes that passed the upload gate (020) are ever read. A held file never gets a version, so
-- it is never read. A version is queued for reading when the virus scan passes it (file_gate.scan
-- becomes clean: at Ready, or on a later rescan), never when it is recorded "Not scanned yet".
-- Redefines nothing from 020, 023 or 024: file_level_core, can_compare_version and the share link
-- rules are untouched, and the read rule below goes through them.
--
-- Every version of a file is read once by the worker (dataroom/textindex.py): each page's own text,
-- or OCR for pages with none (OCRmyPDF on Tesseract, in the no-network document service). The
-- version itself is never changed. When any page was OCR'd, a copy of the version with a text layer
-- on those pages (the "text source") is stored next to it, encrypted like every file, and used only
-- for search, redaction "find text" and tracing; pages are still drawn from the original.
--
-- Who finds what: doc_chunk has row-level security, forced, and its one read policy asks the file
-- table, so a page is found exactly when its file would be listed for that person, at its current
-- version: the same rules as the Files page (folders, per-file entries, person entries and the
-- share links that make them, end dates, No access, publishing, room access for staff, and 020's
-- scan hold: a file waiting for its scan is found by nobody outside Surge). An index on the text cannot be used under those
-- rules (the full-text match operator is not leakproof), so the API reads pages file by file through
-- the primary key, starting from the files the person can see; nothing about a file they cannot see
-- is read, counted or timed (tests/test_search.py).
set search_path = vdr, public;

create extension if not exists pg_trgm schema vdr;      -- similarity for close matches (OCR misreads)

-- What was read from each version, and where its text source is.
create table file_text (
  file_id uuid not null references file on delete cascade,
  version int not null,
  status text not null default 'queued' check (status in ('waiting', 'queued', 'reading', 'ready', 'partial', 'failed', 'superseded')),
                                                      -- waiting: for the virus scan to pass this version
  pages int,
  ocr_pages int[] not null default '{}',              -- pages whose text came from OCR
  ocr_missing int[] not null default '{}',            -- pages that need OCR and have not had it (not installed, failed)
  ocr_storage_key text,                               -- the text source: this version with a text layer on ocr_pages
  ocr_wrapped_key bytea,
  ocr_aad text,
  ocr_engine text,
  error text,
  seconds real,
  updated_at timestamptz not null default now(),
  primary key (file_id, version)
);

-- One row per page of a version.
create table doc_chunk (
  file_id uuid not null references file on delete cascade,
  version int not null,
  page int not null,
  source text not null check (source in ('file', 'ocr', 'none')),   -- where its text came from; none: a blank page
  ocr_reason text,                                    -- why OCR was needed: no text, unreadable, picture
  body text not null default '',
  tsv tsvector generated always as (to_tsvector('english'::regconfig, body)) stored,
  words text[] not null default '{}',                 -- normalised words in reading order (textindex.norm_word)
  boxes real[] not null default '{}',                 -- x, y, w, h per word: fractions of the page as shown, from the top left
  aspect real not null default 1,                     -- shown height / shown width
  primary key (file_id, version, page)
);

alter table file_text enable row level security;
alter table doc_chunk enable row level security;
alter table doc_chunk force row level security;       -- not even a function owned by the schema owner reads page text past the rules

create policy visible on doc_chunk for select using (
  exists (select 1 from file f
          where f.id = doc_chunk.file_id and f.version = doc_chunk.version
            and f.status not in ('removed', 'blocked', 'checking')
            and (is_staff() or (f.status = 'published' and not file_scan_held(f.id)))));
create policy worker_all on doc_chunk for all to vdr_worker using (true) with check (true);
create policy staff_read on file_text for select using (can_room(file_room(file_id)));
create policy worker_all on file_text for all to vdr_worker using (true) with check (true);

grant select on doc_chunk, file_text to vdr_app;
grant select, insert, update, delete on doc_chunk, file_text to vdr_worker;
grant execute on function file_scan_held(uuid) to vdr_worker;   -- the read rule above names it, and applies to the worker's reads too
-- (020 already lets the worker queue jobs: the backfill and the ocr follow-up need nothing more.)

-- Every new version (upload, new version, redaction, edit) gets its row at once, waiting: 020 starts
-- every version as not scanned. When the scan passes it (gate_record at Ready, or gate_rescanned
-- later), the current version is queued for reading. A redacted version's redrawn pages have no
-- text, so they are OCR'd: what was blacked out is not there to read.
create function text_waiting() returns trigger language plpgsql security definer set search_path = vdr, pg_temp as $$
begin
  insert into file_text (file_id, version, status) values (new.file_id, new.version, 'waiting') on conflict do nothing;
  return new;
end $$;
create trigger file_version_text after insert on file_version for each row execute function text_waiting();

create function queue_text() returns trigger language plpgsql security definer set search_path = vdr, pg_temp as $$
begin
  if exists (select 1 from file f where f.id = new.file_id and f.version = new.version and f.status not in ('removed', 'blocked'))
     and not exists (select 1 from job j where j.kind in ('index', 'ocr') and j.file_id = new.file_id
                     and j.status in ('queued', 'running') and (j.payload->>'version')::int = new.version) then
    insert into file_text (file_id, version, status) values (new.file_id, new.version, 'queued')
      on conflict (file_id, version) do update set status = 'queued', updated_at = now();
    insert into job (kind, file_id, payload) values ('index', new.file_id, jsonb_build_object('version', new.version));
  end if;
  return new;
end $$;
create trigger file_gate_text after update of scan on file_gate for each row
  when (new.scan = 'clean' and old.scan is distinct from 'clean') execute function queue_text();
revoke execute on function text_waiting(), queue_text() from public;

-- The PDF to look for words in on a visit: the text source of the version being read, else that
-- version itself. Same access rule as session_source (017). For marking search terms in the viewer.
create function session_text_source(s uuid)
  returns table (storage_key text, wrapped_key bytea, aad text, ocr_pages int[])
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select case when t.ocr_storage_key is null then fv.storage_key else t.ocr_storage_key end,
         case when t.ocr_storage_key is null then fv.wrapped_key else t.ocr_wrapped_key end,
         case when t.ocr_storage_key is null then fv.aad else t.ocr_aad end,
         case when t.ocr_storage_key is null then '{}'::int[] else t.ocr_pages end
  from view_session vs join marked_copy m on m.id = vs.copy_id join file f on f.id = vs.file_id
  join file_version fv on fv.file_id = f.id and fv.version = m.version
  left join file_text t on t.file_id = f.id and t.version = m.version
  where vs.id = s and vs.account_id = vdr.me()
    and (vdr.can_room(f.room_id) or (f.status = 'published' and vdr.can_view_file(f.id)))
$$;
revoke execute on function session_text_source(uuid) from public;
grant execute on function session_text_source(uuid) to vdr_app;

-- Files already in rooms are read by the one-off backfill (scripts/search_backfill.sh, which runs
-- python -m dataroom.worker backfill): it queues the current version of every file not read yet,
-- skipping versions the scan has not passed (versions from before 020 have no gate row and are read).
