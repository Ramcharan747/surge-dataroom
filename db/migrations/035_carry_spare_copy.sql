-- Faster copies after a redaction or an edit (15 Nov 2026, Ram: "we know which parts we are changing").
-- A new version used to retire every spare copy and mark a fresh one from nothing: 24 to 28 tiles a page
-- at about 0.18 s each, so 5 to 7 s a page while the person who just saved waited. Now one ready spare
-- of the previous version is carried forward and only the tiles whose pixels changed are marked again.
-- Same as 012's add_version otherwise.
set search_path = vdr, public;

create or replace function add_version(f uuid, p_pages int, p_bytes bigint, p_sha bytea, p_storage_key text, p_wrapped bytea,
                                       p_aad text, p_report jsonb, p_source text, p_note text)
  returns int language plpgsql security definer set search_path = vdr, pg_temp as $$
declare fl file; v int; carry uuid; guest boolean := not is_staff() and p_source = 'edit' and my_file_can_edit(f);
begin
  select * into fl from file where id = f for update;
  if not found or not (can_room(fl.room_id) or guest) then raise exception 'not allowed' using errcode = '42501'; end if;
  if not guest and not can(case p_source when 'redaction' then 'files.redact' when 'edit' then 'files.edit' else 'files.upload' end) then
    raise exception '%', case p_source when 'redaction' then 'Your role cannot redact files' when 'edit' then 'Your role cannot edit files'
                              else 'Your role cannot upload files' end using errcode = '42501';
  end if;
  if fl.status in ('checking', 'blocked', 'removed') or fl.storage_key is null then
    raise exception 'this file cannot take a new version' using errcode = '22023';
  end if;
  v := fl.version + 1;
  insert into file_version (file_id, version, storage_key, wrapped_key, aad, pages, bytes, sha256, check_report, source, note, created_by)
    values (f, v, p_storage_key, p_wrapped, p_aad, p_pages, p_bytes, p_sha, p_report, p_source, p_note, me());
  update file set version = v, pages = p_pages, bytes = p_bytes, sha256 = p_sha, storage_key = p_storage_key,
                  wrapped_key = p_wrapped, check_report = p_report, updated_at = now() where id = f;
  -- one ready spare of the version before is carried forward instead of retired: nobody was ever given
  -- it, so its code is still unused, and only the tiles this version changed are marked again
  -- (worker.mark_copy with "from", copies.carry_copy). It goes first: someone is usually waiting.
  if fl.status = 'published' then
    select id into carry from marked_copy where file_id = f and version = fl.version and account_id is null and status = 'ready'
      order by created_at for update skip locked limit 1;
    if carry is not null then
      update marked_copy set version = v, status = 'queued', pages_done = 0, ready_at = null where id = carry;
      insert into job (kind, file_id, payload, priority) values ('mark_copy', f, jsonb_build_object('copy', carry, 'from', fl.version), 10);
    end if;
  end if;
  update job set status = 'cancelled' where file_id = f and status = 'queued'
    and (payload->>'copy')::uuid in (select id from marked_copy where file_id = f and version < v and account_id is null);
  update marked_copy set status = 'retired' where file_id = f and version < v and account_id is null and status in ('queued', 'ready', 'failed');
  if fl.status = 'published' then
    perform ensure_spare(f);
    insert into portal_outbox (room_id, event)
      values (fl.room_id, jsonb_build_object('type', 'file.updated', 'file', fl.name, 'version', v, 'at', now()));
  end if;
  perform log('file.version_added', fl.room_id, jsonb_build_object('file', f, 'name', fl.name, 'version', v, 'source', p_source, 'note', p_note,
                                                                   'outside', guest));
  return v;
end $$;
