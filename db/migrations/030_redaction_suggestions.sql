-- Redaction suggestions (13 Nov 2026, branch `redactsuggest`).
--
-- Suggestions themselves are never stored: the API works them out on request from the page text
-- already kept in doc_chunk (025), for staff who can redact in that room only, and hands them to the
-- viewer. Nothing here is read by anything an outside person can reach, and nothing here changes a
-- page, a version, a marked copy or a search result: only Apply redaction (redact.py, add_version)
-- does that, as before. Three small tables back the review:
--
--   redact_term       the staff's own words for a room ("Your terms": a target's real name, a
--                     customer, a codename). Kept as typed, because they must be searched for.
--   redact_rejection  suggestions someone rejected, so the next Suggest on that file hides them
--                     ("Show rejected" brings them back). Only a keyed hash of kind, page and the
--                     matched text is kept, never the text (the key is the server's, not in the database).
--   redaction_box     what each applied box was for (its category) and a keyed hash of the text it
--                     covered, for Surge's own audit. Written once, when Apply makes the version.
--
-- All three: row-level security; staff with Redact (files.redact) in that room only, except
-- that anyone who can work in the room may read redaction_box (it is history, like the activity log).
-- The API role may not change or delete a redaction_box row, and may not edit the others in place.
set search_path = vdr, public;

create table redact_term (
  id uuid primary key default gen_random_uuid(),
  room_id uuid not null references room on delete cascade,
  term text not null check (length(btrim(term)) between 2 and 200 and term = btrim(term)),
  added_by uuid not null default vdr.me() references account,
  added_at timestamptz not null default now()
);
create unique index redact_term_once on redact_term (room_id, lower(term));

create table redact_rejection (
  file_id uuid not null references file on delete cascade,
  key bytea not null check (length(key) = 32),            -- HMAC-SHA256 of kind, page and the normalised text
  kind text not null check (kind ~ '^[a-z]{2,12}$'),
  page int not null check (page >= 1),
  rejected_by uuid not null default vdr.me() references account,
  rejected_at timestamptz not null default now(),
  primary key (file_id, key)
);

create table redaction_box (
  id bigserial primary key,
  file_id uuid not null references file on delete cascade,
  version int not null,                                   -- the version this redaction made
  page int not null check (page >= 1),
  x real not null, y real not null, w real not null, h real not null,
  reason text not null check (reason ~ '^[a-z]{2,12}$'),   -- a suggestion kind (email, ssn, ...), or manual, find
  text_hash bytea check (text_hash is null or length(text_hash) = 32),
  applied_by uuid not null default vdr.me() references account,
  applied_at timestamptz not null default now()
);
create index redaction_box_file on redaction_box (file_id, version);

-- Enabled, not forced, like every table but doc_chunk: no function owned by the schema owner reads these,
-- and the owner (migrations, and the tests that check what was stored) must be able to.
alter table redact_term enable row level security;
alter table redact_rejection enable row level security;
alter table redaction_box enable row level security;

create policy redact_staff on redact_term for all
  using (is_staff() and can_in_room('files.redact', room_id))
  with check (is_staff() and can_in_room('files.redact', room_id) and added_by = vdr.me());
create policy redact_staff on redact_rejection for all
  using (is_staff() and can_in_room('files.redact', file_room(file_id)))
  with check (is_staff() and can_in_room('files.redact', file_room(file_id)) and rejected_by = vdr.me());
create policy staff_read on redaction_box for select
  using (is_staff() and can_room(file_room(file_id)));
-- A box is recorded only for the version just made, by someone who can redact in that room.
create policy redact_staff on redaction_box for insert
  with check (is_staff() and can_in_room('files.redact', file_room(file_id)) and applied_by = vdr.me()
              and exists (select 1 from file_version fv where fv.file_id = redaction_box.file_id and fv.version = redaction_box.version
                          and fv.source = 'redaction' and fv.created_by = vdr.me()));

grant select, insert, delete on redact_term, redact_rejection to vdr_app;
grant select, insert on redaction_box to vdr_app;
grant usage on sequence redaction_box_id_seq to vdr_app;

-- ---------------------------------------------------------------- each person's switch (Ram, 14 Nov 2026)
-- Suggestions are on for every Surge person unless they turn them off in Settings > Your account.
-- When on, opening Redact runs Suggest at once; when off, the Redact panel shows no suggestions at all.
alter table account add column suggest_redactions boolean not null default true;
create function set_my_suggest_redactions(turn_on boolean) returns void language sql security definer set search_path = vdr, pg_temp as
  $$ update vdr.account set suggest_redactions = coalesce(turn_on, true) where id = vdr.me() and vdr.is_staff() $$;
revoke execute on function set_my_suggest_redactions(boolean) from public;
grant execute on function set_my_suggest_redactions(boolean) to vdr_app;
