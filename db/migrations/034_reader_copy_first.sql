-- A copy someone is waiting on goes first (priority 10), ahead of spare copies (100).
-- Before this, after a redaction or edit the new version had no spares, so the person who opened it
-- waited behind every spare queued for other files. Same as 011's open_document otherwise.
-- Numbered 034 so it never clashes with the qa-gaps branch (031-033).
set search_path = vdr, public;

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
