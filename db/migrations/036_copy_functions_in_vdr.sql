-- 034 and 035 were first applied without a search path, so on the live database their functions went
-- into public, where nothing calls them, and vdr kept the old ones (found 15 Nov 2026 by measuring: no
-- spare was carried). Both files now set it; this puts the functions where they belong on databases
-- that already ran them, and removes the strays.
set search_path = vdr, public;

drop function if exists public.open_document(uuid, inet, text);
drop function if exists public.hurry_copy(uuid);
drop function if exists public.add_version(uuid, int, bigint, bytea, text, bytea, text, jsonb, text, text);

create or replace function hurry_copy(c uuid) returns void
  language sql security definer set search_path = vdr, pg_temp as $$
  update job set priority = 10 where kind = 'mark_copy' and status = 'queued' and payload->>'copy' = c::text and priority > 10;
$$;
revoke all on function hurry_copy(uuid) from public;

create or replace function open_document(f uuid, client_ip inet default null, agent text default null)
  returns table (session_id uuid, copy_id uuid, code char(8), copy_status text, pages_done int, reused boolean)
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare fl file; c marked_copy; s uuid; again boolean := true;
begin
  select * into fl from file where id = f;
  if not found or me() is null or not (can_room(fl.room_id) or (fl.status = 'published' and can_view_file(f))) then
    raise exception 'not allowed' using errcode = '42501';
  end if;
  perform pg_advisory_xact_lock(hashtext(f::text || me()::text));
  select * into c from marked_copy m where m.file_id = f and m.version = fl.version and m.account_id = me();
  if not found then
    again := false;
    select * into c from marked_copy m where m.file_id = f and m.version = fl.version and m.account_id is null and m.status <> 'failed'
      order by (m.status = 'ready') desc, m.created_at for update skip locked limit 1;
    if not found then
      insert into marked_copy (file_id, version, code) values (f, fl.version, new_code()) returning * into c;
      insert into job (kind, file_id, payload, priority) values ('mark_copy', f, jsonb_build_object('copy', c.id), 10);
    end if;
    update marked_copy set account_id = me(), assigned_at = now() where id = c.id;
  end if;
  if c.status <> 'ready' then perform hurry_copy(c.id); end if;
  insert into view_session (code, account_id, file_id, copy_id, ip, user_agent)
    values (c.code, me(), f, c.id, client_ip, agent) returning id into s;
  if fl.status = 'published' then perform ensure_spare(f); end if;
  perform log('file.opened', fl.room_id, jsonb_build_object('file', f, 'session', s, 'copy', c.id, 'reused', again));
  return query select s, c.id, c.code, c.status, c.pages_done, again;
end $$;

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
