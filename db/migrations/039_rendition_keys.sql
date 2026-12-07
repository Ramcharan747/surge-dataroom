-- Keys that let a branch's rows sit beside main's (Package E of the content editing and branches plan,
-- section 18's corrections, 16 Nov 2026).
--
-- 038 gave six tables a nullable rendition_id (null is main). Their unique keys still said "one per file
-- and version", so no branch row could ever be written next to main's. This changes the keys only.
-- Nothing writes a branch row yet (Package F does), and every main row keeps its meaning.
--
--   marked_copy  (file, version, account) becomes (file, version, rendition, account) with main as one
--                value, so one person can hold a main copy and a branch copy of the same version (staff
--                "view as" does exactly that, under their own code). Spares (account null) stay many.
--                (code, version) becomes (code, version, rendition), nulls not distinct. 037's
--                carried_copy_check now lets a carried row move to another rendition at the same version.
--   file_text    primary key (file, version) becomes unique nulls not distinct (file, version, rendition).
--   doc_chunk    primary key (file, version, page) becomes unique nulls not distinct (file, version, page, rendition).
--   sheet_layout primary key (file, version) becomes unique nulls not distinct (file, version, rendition);
--                sheet_number gains rendition_id and points at file_version instead of the old key.
-- A nullable column cannot be part of a primary key, hence unique constraints in their place.
--
-- Safe on the live database:
--   * No table is rewritten and no column changes type. New unique indexes are built over existing
--     rows, which already satisfy them (every rendition_id is null and the old keys were unique on the
--     remaining columns), so the build cannot fail on data. A build reads the table once while holding
--     a SHARE lock (reads go on, writes to that one table wait for the build). The live room holds only
--     demo documents, so these are small tables; measured on the test database in the test file.
--   * The foreign key added to sheet_number is NOT VALID (no scan; every existing row has its version).
--   * lock_timeout 3s: if a long transaction holds one of these tables, the migration fails and is run
--     again, instead of queueing the API behind it.
--   * Statements that named the old keys in ON CONFLICT: 025's queue_text is replaced below in the same
--     transaction; worker.py's are rewritten in the same commit to name no key (insert ... on conflict do
--     nothing, then update), which works before and after this migration, so the deploy order does not
--     matter. Nothing else names these keys (grep for "on conflict" over backend/ and db/).
set search_path = vdr, public;
set local lock_timeout = '3s';

-- ---------------------------------------------------------------- marked_copy
-- One copy per person per rendition per version. Main is one value (coalesce to main_rendition()), while
-- account_id stays nulls-distinct so a version may still have several unassigned spares.
create unique index marked_copy_holder on marked_copy (file_id, version, coalesce(rendition_id, main_rendition()), account_id);
alter table marked_copy drop constraint marked_copy_file_id_version_account_id_key;
alter table marked_copy add constraint marked_copy_code_rendition unique nulls not distinct (code, version, rendition_id);
alter table marked_copy drop constraint marked_copy_code_version;

-- Same as 037, with one rule widened: a carried row may be for a later version (as before), or for the
-- same version in another rendition (a person's main copy carried to their branch, or back). It still
-- keeps the code, file and person of the row it came from, so a code leads to exactly one person.
create or replace function carried_copy_check() returns trigger language plpgsql set search_path = vdr, pg_temp as $$
declare s marked_copy;
begin
  if new.carried_from is null then
    if exists (select 1 from marked_copy m where m.code = new.code and m.id <> new.id and m.carried_from is not null) then
      raise exception 'code % is already in use', new.code using errcode = '23505';
    end if;
    return new;
  end if;
  select * into s from marked_copy where id = new.carried_from;
  if not found or s.code <> new.code or s.file_id <> new.file_id or s.account_id is null
     or new.account_id is distinct from s.account_id
     or s.version > new.version
     or (s.version = new.version and coalesce(s.rendition_id, main_rendition()) = coalesce(new.rendition_id, main_rendition())) then
    raise exception 'a carried copy keeps the code, file and person of the copy it was carried from' using errcode = '23514';
  end if;
  return new;
end $$;
drop trigger carried_copy_check on marked_copy;
create trigger carried_copy_check before insert or update of code, file_id, account_id, version, carried_from, rendition_id on marked_copy
  for each row execute function carried_copy_check();

-- ---------------------------------------------------------------- file_text and doc_chunk
alter table file_text drop constraint file_text_pkey;
alter table file_text add constraint file_text_key unique nulls not distinct (file_id, version, rendition_id);
alter table doc_chunk drop constraint doc_chunk_pkey;
alter table doc_chunk add constraint doc_chunk_key unique nulls not distinct (file_id, version, page, rendition_id);

-- Same as 025, naming no key in ON CONFLICT: main's row is inserted if missing, then updated.
create or replace function queue_text() returns trigger language plpgsql security definer set search_path = vdr, pg_temp as $$
begin
  if exists (select 1 from file f where f.id = new.file_id and f.version = new.version and f.status not in ('removed', 'blocked'))
     and not exists (select 1 from job j where j.kind in ('index', 'ocr') and j.file_id = new.file_id
                     and j.status in ('queued', 'running') and (j.payload->>'version')::int = new.version) then
    insert into file_text (file_id, version, status) values (new.file_id, new.version, 'queued') on conflict do nothing;
    update file_text set status = 'queued', updated_at = now()
     where file_id = new.file_id and version = new.version and rendition_id is null;
    insert into job (kind, file_id, payload) values ('index', new.file_id, jsonb_build_object('version', new.version));
  end if;
  return new;
end $$;

-- ---------------------------------------------------------------- sheet_layout
-- sheet_number pointed at sheet_layout's primary key, which has to go. It now points at the version
-- (the same lifetime: a layout only ever goes with its file, and so does every version), and gains the
-- rendition its numbers were read from (null is main), for tracing a leak from a branch's sheet.
alter table sheet_number drop constraint sheet_number_file_id_version_fkey;
alter table sheet_layout drop constraint sheet_layout_pkey;
alter table sheet_layout add constraint sheet_layout_key unique nulls not distinct (file_id, version, rendition_id);
alter table sheet_number add column rendition_id uuid;
alter table sheet_number add constraint sheet_number_rendition foreign key (rendition_id) references rendition not valid;
alter table sheet_number add constraint sheet_number_version foreign key (file_id, version) references file_version on delete cascade not valid;
