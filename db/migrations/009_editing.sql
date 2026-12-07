-- Editing files in the browser (Surge staff only).
--
-- 1. file_original: the file a version was made from, when that is not the PDF itself
--    (a Word, Excel, PowerPoint, Markdown or text file). Viewers still only ever get pages of
--    the PDF in file_version; the original is what an editor opens. One row per version that
--    has one. Anything that stores a non-PDF upload (the file-types work) writes it here too,
--    through set_original(), so the editor finds it.
-- 2. edit_token: short-lived access tokens for the Office editor (WOPI). Only hashes are
--    stored, like sessions. A token dies with the staff session that asked for it.
-- 3. edit_draft: the Office editor saves on its own every few minutes. Those saves go to one
--    private working copy per file, never to readers. "Save as new version" turns the
--    working copy into a version through add_version(), like any other new version.
-- 4. edit_lock: the WOPI lock the Office editor holds while a document is open.
-- 5. edit_discard: when a working copy was last thrown away, so an editor still open cannot
--    write it back.
set search_path = vdr, public;

create table file_original (
  file_id uuid not null,
  version int not null,
  kind text not null check (kind ~ '^[a-z0-9]{1,10}$'),    -- the original's extension: docx, xlsx, pptx, md, txt ...
  storage_key text not null,
  wrapped_key bytea not null,
  aad text not null,
  bytes bigint not null,
  sha256 bytea not null,
  created_at timestamptz not null default now(),
  primary key (file_id, version),
  foreign key (file_id, version) references file_version on delete cascade
);
alter table file_original enable row level security;
create policy staff_all on file_original for select using (is_staff());
create policy worker_read on file_original for select to vdr_worker using (true);
grant select on file_original to vdr_app, vdr_worker;

-- A version made in an editor is recorded as source 'edit'. Other migrations may have added
-- their own sources to this check; keep whatever is there and add 'edit'.
do $$
declare def text;
begin
  select pg_get_constraintdef(oid) into def from pg_constraint
   where conrelid = 'vdr.file_version'::regclass and conname = 'file_version_source_check';
  if def is not null and def not like '%''edit''%' then
    alter table file_version drop constraint file_version_source_check;
    execute 'alter table file_version add constraint file_version_source_check '
            || replace(def, 'ARRAY[', 'ARRAY[''edit''::text, ');
  end if;
end $$;

-- Record the original of a version. Staff, or the person who uploaded the file for its first
-- version (an outside person's .docx upload). Never replaced once written.
create function set_original(f uuid, v int, p_kind text, p_storage_key text, p_wrapped bytea, p_aad text,
                             p_bytes bigint, p_sha bytea)
  returns void language plpgsql security definer set search_path = vdr, pg_temp as $$
begin
  if not (is_staff() or (v = 1 and exists (select 1 from file where id = f and uploaded_by = me()))) then
    raise exception 'not allowed' using errcode = '42501';
  end if;
  insert into file_original (file_id, version, kind, storage_key, wrapped_key, aad, bytes, sha256)
    values (f, v, lower(p_kind), p_storage_key, p_wrapped, p_aad, p_bytes, p_sha);
end $$;

-- ------------------------------------------------------------------ Office editor tokens
create table edit_token (
  token_hash bytea primary key,
  account_id uuid not null references account,
  file_id uuid not null references file on delete cascade,
  session_hash bytea not null,          -- the staff session it came from; ending that session ends the token
  origin text not null,                 -- the page that embeds the editor, for its messages
  created_at timestamptz not null default now(),
  expires_at timestamptz not null
);
-- No rights for the API role: reached only through the two functions below.

create function edit_grant(f uuid, p_session_hash bytea, p_token_hash bytea, p_origin text, p_minutes int)
  returns timestamptz language plpgsql security definer set search_path = vdr, pg_temp as $$
declare ends timestamptz;
begin
  if not is_staff() then raise exception 'not allowed' using errcode = '42501'; end if;
  if not exists (select 1 from session s where s.token_hash = p_session_hash and s.account_id = me()
                 and s.revoked_at is null and s.expires_at > now()) then
    raise exception 'not allowed' using errcode = '42501';
  end if;
  delete from edit_token where expires_at < now();
  ends := now() + make_interval(mins => least(greatest(p_minutes, 5), 600));
  insert into edit_token (token_hash, account_id, file_id, session_hash, origin, expires_at)
    values (p_token_hash, me(), f, p_session_hash, p_origin, ends);
  perform log('file.edit_opened', (select room_id from file where id = f), jsonb_build_object('file', f));
  return ends;
end $$;

-- Who a token belongs to, if it is still good: not expired, its session not ended or expired,
-- the account still active staff, and the file still there.
create function edit_token_check(p_token_hash bytea, f uuid)
  returns table (account_id uuid, origin text, expires_at timestamptz, created_at timestamptz)
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select t.account_id, t.origin, t.expires_at, t.created_at
  from edit_token t
  join session s on s.token_hash = t.session_hash
  join account a on a.id = t.account_id
  join file fl on fl.id = t.file_id
  where t.token_hash = p_token_hash and t.file_id = f and t.expires_at > now()
    and s.revoked_at is null and s.expires_at > now()
    and a.is_staff and a.status = 'active' and fl.status not in ('removed', 'blocked', 'checking')
$$;

-- ------------------------------------------------------------------ working copy and lock
create table edit_draft (
  file_id uuid primary key references file on delete cascade,
  base_version int not null,            -- the version the draft was started from
  kind text not null,
  storage_key text not null,
  wrapped_key bytea not null,
  aad text not null,
  bytes bigint not null,
  updated_by uuid references account,
  updated_at timestamptz not null default now()
);
-- When someone discards the working copy, an editor that was already open must not write it back
-- when it closes: saves from tokens issued before this moment are dropped.
create table edit_discard (
  file_id uuid primary key references file on delete cascade,
  at timestamptz not null default now()
);
create table edit_lock (
  file_id uuid primary key references file on delete cascade,
  lock_id text not null check (length(lock_id) <= 1024),
  expires_at timestamptz not null
);
alter table edit_draft enable row level security;
alter table edit_lock enable row level security;
alter table edit_discard enable row level security;
create policy staff_all on edit_discard for all using (is_staff()) with check (is_staff());
create policy staff_all on edit_draft for all using (is_staff()) with check (is_staff());
create policy staff_all on edit_lock for all using (is_staff()) with check (is_staff());
grant select, insert, update, delete on edit_draft, edit_lock, edit_discard to vdr_app;

revoke execute on function set_original(uuid, int, text, text, bytea, text, bigint, bytea),
  edit_grant(uuid, bytea, bytea, text, int), edit_token_check(bytea, uuid) from public;
grant execute on function set_original(uuid, int, text, text, bytea, text, bigint, bytea),
  edit_grant(uuid, bytea, bytea, text, int), edit_token_check(bytea, uuid) to vdr_app;
