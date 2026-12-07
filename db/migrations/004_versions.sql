-- File versions: replace a document in place (a new upload, or a redacted copy) and keep its
-- comments, access and history. Every version's file stays stored, encrypted, because marked
-- copies made from an older version must still be traceable if one of them leaks.
set search_path = vdr, public;

create table file_version (
  file_id uuid not null references file on delete cascade,
  version int not null,
  storage_key text not null,
  wrapped_key bytea not null,
  aad text not null,                       -- the associated data its encryption is bound to
  pages int not null,
  bytes bigint not null,
  sha256 bytea,
  check_report jsonb,
  source text not null default 'upload' check (source in ('upload', 'redaction')),
  note text,
  created_by uuid references account,
  created_at timestamptz not null default now(),
  primary key (file_id, version)
);
insert into file_version (file_id, version, storage_key, wrapped_key, aad, pages, bytes, sha256, check_report, created_by, created_at)
  select id, version, storage_key, wrapped_key, id::text, pages, bytes, sha256, check_report, uploaded_by, created_at
  from file where storage_key is not null;

alter table file add column updated_at timestamptz;     -- when a newer version replaced the first one; outside people see this
alter table marked_copy drop constraint marked_copy_status_check;
alter table marked_copy add constraint marked_copy_status_check check (status in ('queued', 'building', 'ready', 'failed', 'retired'));
alter table job drop constraint job_status_check;
alter table job add constraint job_status_check check (status in ('queued', 'running', 'done', 'failed', 'cancelled'));

alter table file_version enable row level security;
create policy staff_all on file_version for all using (is_staff()) with check (is_staff());
create policy worker_read on file_version for select to vdr_worker using (true);
grant select on file_version to vdr_app, vdr_worker;

-- The first version is recorded when an upload passes its checks.
create or replace function file_checked(f uuid, passed boolean, p_pages int, p_bytes bigint, p_sha bytea,
                                        p_storage_key text, p_wrapped bytea, p_reason text, p_report jsonb)
  returns file_status language plpgsql security definer set search_path = vdr, pg_temp as $$
declare st file_status; r uuid;
begin
  st := case when not passed then 'blocked' when is_staff() then 'unpublished' else 'review' end;
  update file set status = st, pages = p_pages, bytes = p_bytes, sha256 = p_sha, storage_key = p_storage_key,
         wrapped_key = p_wrapped, block_reason = p_reason, check_report = p_report
   where id = f and uploaded_by = me() and status = 'checking' returning room_id into r;
  if not found then raise exception 'not allowed' using errcode = '42501'; end if;
  if passed then
    insert into file_version (file_id, version, storage_key, wrapped_key, aad, pages, bytes, sha256, check_report, created_by)
      values (f, 1, p_storage_key, p_wrapped, f::text, p_pages, p_bytes, p_sha, p_report, me());
  end if;
  perform log(case when passed then 'file.uploaded' else 'file.blocked' end, r, jsonb_build_object('file', f, 'reason', p_reason));
  return st;
end $$;

-- Make a checked, stored file the new current version. Staff only.
-- Spare copies of older versions are retired and their queued jobs cancelled; copies already
-- given to people are kept, so a leak from an older version can still be traced.
create function add_version(f uuid, p_pages int, p_bytes bigint, p_sha bytea, p_storage_key text, p_wrapped bytea,
                            p_aad text, p_report jsonb, p_source text, p_note text)
  returns int language plpgsql security definer set search_path = vdr, pg_temp as $$
declare fl file; v int;
begin
  if not is_staff() then raise exception 'not allowed' using errcode = '42501'; end if;
  select * into fl from file where id = f for update;
  if not found or fl.status in ('checking', 'blocked', 'removed') or fl.storage_key is null then
    raise exception 'this file cannot take a new version' using errcode = '22023';
  end if;
  v := fl.version + 1;
  insert into file_version (file_id, version, storage_key, wrapped_key, aad, pages, bytes, sha256, check_report, source, note, created_by)
    values (f, v, p_storage_key, p_wrapped, p_aad, p_pages, p_bytes, p_sha, p_report, p_source, p_note, me());
  update file set version = v, pages = p_pages, bytes = p_bytes, sha256 = p_sha, storage_key = p_storage_key,
                  wrapped_key = p_wrapped, check_report = p_report, updated_at = now() where id = f;
  update job set status = 'cancelled' where file_id = f and status = 'queued'
    and (payload->>'copy')::uuid in (select id from marked_copy where file_id = f and version < v and account_id is null);
  update marked_copy set status = 'retired' where file_id = f and version < v and account_id is null and status in ('queued', 'ready', 'failed');
  if fl.status = 'published' then
    perform ensure_spare(f);
    insert into portal_outbox (room_id, event)
      values (fl.room_id, jsonb_build_object('type', 'file.updated', 'file', fl.name, 'version', v, 'at', now()));
  end if;
  perform log('file.version_added', fl.room_id, jsonb_build_object('file', f, 'name', fl.name, 'version', v, 'source', p_source, 'note', p_note));
  return v;
end $$;

-- A visit belongs to one version. When the file moves on, the visit reports it instead of
-- serving pages of a version that is no longer current.
drop function session_copy(uuid);
create function session_copy(s uuid)
  returns table (copy_id uuid, code char(8), copy_status text, pages_done int, pages int, file_id uuid, email citext,
                 started_at timestamptz, copy_version int, file_version int, updated_at timestamptz)
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select m.id, m.code, m.status, m.pages_done, coalesce(fv.pages, f.pages), f.id, a.email, vs.started_at, m.version, f.version, f.updated_at
  from view_session vs join marked_copy m on m.id = vs.copy_id join file f on f.id = vs.file_id join account a on a.id = vs.account_id
  left join file_version fv on fv.file_id = f.id and fv.version = m.version
  where vs.id = s and vs.account_id = vdr.me()
    and (vdr.is_staff() or (f.status = 'published' and vdr.can_view(f.folder_id)))
$$;

revoke execute on function add_version(uuid, int, bigint, bytea, text, bytea, text, jsonb, text, text), session_copy(uuid) from public;
grant execute on function add_version(uuid, int, bigint, bytea, text, bytea, text, jsonb, text, text), session_copy(uuid) to vdr_app;
