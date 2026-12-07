-- The person who saves a redaction or an edit keeps their own mark on the new version (16 Nov 2026).
--
-- Measured on the live site: three redactions in a row on a 6-page file put the redacted page on screen
-- after 2.4 s, then 28 s, then 42 s. 035 carries one ready spare forward, but the spare that replaces it
-- is marked from nothing (about 45 s for 6 pages), so from the second save on there was no ready spare
-- and the person's copy of the new version was marked from nothing while they waited.
--
-- The person who saved already holds their own copy of the version before, almost always ready. Now
-- that copy is carried to the new version: a NEW marked_copy row for (person, new version) with the SAME
-- code, built from their old copy (worker.mark_copy with "source", copies.carry_copy from one copy to
-- another): unchanged pages are re-sealed under the new copy's key, only the tiles the save changed are
-- marked again. The old row is left exactly as it was, so a visit or a page view that names it still
-- means "these pages of that version".
--
-- The same happens when anyone opens a version made by redactions or edits since their last ready copy
-- and no ready spare is waiting (open_document): their own copy is carried instead of one being marked
-- from nothing. See docs/DECISIONS.md, "Carrying a person's own copy to the next version".
set search_path = vdr, public;

-- A code is one person's mark on one file, so it may now sit on one row per version of that file.
-- Instead of a plain unique code: every code has exactly one first row (carried_from is null), which is
-- where new_code() collisions are still caught, and a carried row must name a row of the same file,
-- the same person and the same code at an earlier version (checked below). So a code still leads to
-- exactly one person, and to one row per version.
alter table marked_copy add column carried_from uuid references marked_copy;
alter table marked_copy drop constraint marked_copy_code_key;
create unique index marked_copy_code_first on marked_copy (code) where carried_from is null;
alter table marked_copy add constraint marked_copy_code_version unique (code, version);

create or replace function carried_copy_check() returns trigger language plpgsql set search_path = vdr, pg_temp as $$
declare s marked_copy;
begin
  if new.carried_from is null then
    -- a first row may not reuse a code that is already somebody's (the partial index cannot see carried rows)
    if exists (select 1 from marked_copy m where m.code = new.code and m.id <> new.id and m.carried_from is not null) then
      raise exception 'code % is already in use', new.code using errcode = '23505';
    end if;
    return new;
  end if;
  select * into s from marked_copy where id = new.carried_from;
  if not found or s.code <> new.code or s.file_id <> new.file_id or s.account_id is null
     or new.account_id is distinct from s.account_id or s.version >= new.version then
    raise exception 'a carried copy keeps the code, file and person of the copy it was carried from' using errcode = '23514';
  end if;
  return new;
end $$;
create trigger carried_copy_check before insert or update of code, file_id, account_id, version, carried_from on marked_copy
  for each row execute function carried_copy_check();

-- The person's newest ready copy of this file that can be carried to version v: only across versions made
-- by redactions or edits (we know which pages changed; an uploaded version is a different document and
-- is marked from nothing as before). Null when there is none, including when theirs is still building:
-- then nothing waits on it and the old path is taken.
create or replace function own_copy_to_carry(f uuid, who uuid, v int) returns marked_copy
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select m.* from marked_copy m
  where m.file_id = f and m.account_id = who and m.version < v and m.status = 'ready'
    and not exists (select 1 from file_version fv where fv.file_id = f and fv.version > m.version and fv.version <= v
                                                    and fv.source not in ('redaction', 'edit'))
  order by m.version desc limit 1;
$$;
revoke all on function own_copy_to_carry(uuid, uuid, int) from public;

-- A new row for (who, v) carrying `src`, and its job. Caller has checked access.
create or replace function carry_own_copy(src marked_copy, v int, prio int) returns marked_copy
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare c marked_copy;
begin
  insert into marked_copy (file_id, version, code, account_id, assigned_at, carried_from)
    values (src.file_id, v, src.code, src.account_id, now(), src.id) returning * into c;
  insert into job (kind, file_id, payload, priority)
    values ('mark_copy', src.file_id, jsonb_build_object('copy', c.id, 'from', src.version, 'source', src.id), prio);
  return c;
end $$;
revoke all on function carry_own_copy(marked_copy, int, int) from public;

-- Same as 036, with one step added: no copy of this version yet and no ready spare, but a ready copy of
-- an earlier version that only redactions or edits separate from this one: that copy is carried.
create or replace function open_document(f uuid, client_ip inet default null, agent text default null)
  returns table (session_id uuid, copy_id uuid, code char(8), copy_status text, pages_done int, reused boolean)
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare fl file; c marked_copy; src marked_copy; s uuid; again boolean := true;
begin
  select * into fl from file where id = f;
  if not found or me() is null or not (can_room(fl.room_id) or (fl.status = 'published' and can_view_file(f))) then
    raise exception 'not allowed' using errcode = '42501';
  end if;
  perform pg_advisory_xact_lock(hashtext(f::text || me()::text));
  select * into c from marked_copy m where m.file_id = f and m.version = fl.version and m.account_id = me();
  if not found then
    again := false;
    -- a ready spare is instant; their own copy carried takes a second or two; a spare still being
    -- marked from nothing takes much longer, so it comes after
    select * into c from marked_copy m where m.file_id = f and m.version = fl.version and m.account_id is null and m.status = 'ready'
      order by m.created_at for update skip locked limit 1;
    if not found then
      src := own_copy_to_carry(f, me(), fl.version);
      if src.id is not null then
        c := carry_own_copy(src, fl.version, 10);
      else
        select * into c from marked_copy m where m.file_id = f and m.version = fl.version and m.account_id is null and m.status <> 'failed'
          order by m.created_at for update skip locked limit 1;
        if not found then
          insert into marked_copy (file_id, version, code) values (f, fl.version, new_code()) returning * into c;
          insert into job (kind, file_id, payload, priority) values ('mark_copy', f, jsonb_build_object('copy', c.id), 10);
        end if;
      end if;
    end if;
    if c.account_id is null then
      update marked_copy set account_id = me(), assigned_at = now() where id = c.id;
    end if;
  end if;
  if c.status <> 'ready' then perform hurry_copy(c.id); end if;
  insert into view_session (code, account_id, file_id, copy_id, ip, user_agent)
    values (c.code, me(), f, c.id, client_ip, agent) returning id into s;
  if fl.status = 'published' then perform ensure_spare(f); end if;
  perform log('file.opened', fl.room_id, jsonb_build_object('file', f, 'session', s, 'copy', c.id, 'reused', again,
                                                            'carried', c.carried_from is not null and not again));
  return query select s, c.id, c.code, c.status, c.pages_done, again;
end $$;

-- Same as 036, with the saver's own copy carried first. A redaction or an edit only: the person is
-- looking at the file and reopens it at once; an uploaded version changes every page and is marked
-- from nothing as before. The ready spare is still carried (035), after theirs.
create or replace function add_version(f uuid, p_pages int, p_bytes bigint, p_sha bytea, p_storage_key text, p_wrapped bytea,
                                       p_aad text, p_report jsonb, p_source text, p_note text)
  returns int language plpgsql security definer set search_path = vdr, pg_temp as $$
declare fl file; v int; carry uuid; own marked_copy; guest boolean := not is_staff() and p_source = 'edit' and my_file_can_edit(f);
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
  -- the saver's own copy goes first: they reopen the file the moment it is saved (037)
  if p_source in ('redaction', 'edit') and me() is not null then
    own := own_copy_to_carry(f, me(), v);
    if own.id is not null then
      perform carry_own_copy(own, v, 10);
    end if;
  end if;
  -- one ready spare of the version before is carried forward instead of retired: nobody was ever given
  -- it, so its code is still unused, and only the tiles this version changed are marked again
  -- (worker.mark_copy with "from", copies.carry_copy). Behind the saver's own copy when there is one.
  if fl.status = 'published' then
    select id into carry from marked_copy where file_id = f and version = fl.version and account_id is null and status = 'ready'
      order by created_at for update skip locked limit 1;
    if carry is not null then
      update marked_copy set version = v, status = 'queued', pages_done = 0, ready_at = null where id = carry;
      insert into job (kind, file_id, payload, priority)
        values ('mark_copy', f, jsonb_build_object('copy', carry, 'from', fl.version), case when own.id is null then 10 else 20 end);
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
                                                                   'outside', guest, 'own_copy_carried', own.id is not null));
  return v;
end $$;
