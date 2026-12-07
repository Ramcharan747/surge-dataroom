-- Every reader serves a person their own line (Package G of the content editing and branches plan,
-- "Leak paths", sections 9 and 18, 16 Nov 2026).
--
-- Until now the five readers (open_document, session_copy, session_source, session_text_source,
-- compare_sources) served main by construction. From here a visit is opened on the rendition the person
-- is served (my_rendition, 041), resolved ONCE at open into view_session.rendition_id and
-- branch_state_id, and every later read of that visit serves that rendition and nothing else:
--   * main: null in every column, as before;
--   * a branch: the rendition (read by the API through Package F's reader, see session_line), its own
--     copies (made by F's rendition_copy job), text and layout; never main's;
--   * null from my_rendition (held, or the branch has nothing live): "being prepared", never main.
-- A rendition that is not built (or was evicted) is "being prepared" too: a build is queued and nothing
-- else is served in its place.
--
-- Speed. my_rendition costs about 1.4 ms (038's measurement), almost all of it can_view_file. It is
-- never put on a page path. Three things keep every path that exists today exactly as fast as before:
--   1. file.lined: true while the file has any branch audience entry, kept by a trigger. A file that is
--      not lined serves main to everyone who may see it (no entry, no branch), so every reader skips
--      the branch logic for it with one boolean already in the row it reads.
--   2. open_document calls my_rendition only for a lined file, once per open.
--   3. The per-page checks of a lined file (has the person's line moved since the visit was opened?)
--      use branch_for and the live state only (line_still): the visibility test is already in the row.
-- my_line(f) is my_rendition remembered for the rest of the transaction, for statements that ask it per
-- row (the doc_chunk policy, search, the listing): asked once per file per request, not per page row.
--
-- Safe on the live database:
--   * file gains one column, NOT NULL with a constant default: a catalogue change since PostgreSQL 11,
--     no rewrite. It is then set for files with branch audience entries (none on live: 040 is new and
--     nothing makes entries yet), so the update touches no rows there.
--   * Functions are replaced with the same signatures, except file_thumb_copy, which gains a column and
--     is dropped and made again in this transaction (only the API calls it, by name, with select *).
--   * lock_timeout 3s, as the others: it fails rather than queue the API behind a long transaction.
-- See docs/DECISIONS.md, "Leak paths: every reader serves the person's own line".
set search_path = vdr, public;
set local lock_timeout = '3s';

-- ---------------------------------------------------------------- 1. which files have lines at all
alter table file add column lined boolean not null default false;

create function file_lined_sync() returns trigger language plpgsql security definer set search_path = vdr, pg_temp as $$
declare ids uuid[];
begin
  ids := case tg_op when 'INSERT' then array[new.file_id] when 'DELETE' then array[old.file_id]
                    else array[old.file_id, new.file_id] end;
  update file f set lined = x.lined
    from (select i as id, exists (select 1 from branch_audience ba where ba.file_id = i and ba.removed_at is null) as lined
          from unnest(ids) i) x
   where f.id = x.id and f.lined is distinct from x.lined;
  return null;
end $$;
create trigger branch_audience_lined after insert or update or delete on branch_audience
  for each row execute function file_lined_sync();

-- Only that trigger sets it: neither the API's role nor the worker can switch a file's lines off.
create function file_lined_guard() returns trigger language plpgsql set search_path = vdr, pg_temp as $$
begin
  if new.lined is distinct from old.lined and current_user in ('vdr_app', 'vdr_worker') then
    raise exception 'not allowed' using errcode = '42501';
  end if;
  return new;
end $$;
create trigger file_lined_guard before update of lined on file for each row execute function file_lined_guard();

update file f set lined = true where exists (select 1 from branch_audience ba where ba.file_id = f.id and ba.removed_at is null);

-- ---------------------------------------------------------------- 2. my_rendition, remembered
-- my_rendition(f) and the version that rendition is of (main: the file's current version; a branch: its
-- rendition's base version), worked out once per file per transaction and kept in the transaction-local
-- setting vdr.lines, headed by the caller's account so nobody else's answer is ever reused. Same answer
-- as my_rendition: null for anyone who may not see the file, or who is held. Declared stable: within a
-- statement it always gives the same answer; the setting it writes is a cache, not data.
create function my_line(f uuid, out rendition_id uuid, out version int)
  language plpgsql stable security definer set search_path = vdr, pg_temp as $$
declare who text := me()::text; memo text; at int; part text; r uuid;
begin
  if who is null or f is null then return; end if;
  memo := coalesce(current_setting('vdr.lines', true), '');
  if left(memo, 36) is distinct from who then memo := who; end if;
  at := strpos(memo, '|' || f::text || '=');
  if at > 0 then
    part := split_part(substr(memo, at + 38), '|', 1);
    rendition_id := nullif(split_part(part, ':', 1), '-')::uuid;
    version := nullif(split_part(part, ':', 2), '-')::int;
    return;
  end if;
  r := my_rendition(f);
  rendition_id := r;
  if r = main_rendition() then
    select fl.version into version from file fl where fl.id = f;
  elsif r is not null then
    select rn.base_version into version from rendition rn where rn.id = r;
  end if;
  perform set_config('vdr.lines', memo || '|' || f::text || '=' || coalesce(r::text, '-') || ':' || coalesce(version::text, '-'), true);
end $$;

-- Is the caller still served what a visit was opened on? st null: main; else that branch state, still
-- live, on the branch that decides for them. Internal (the readers below call it after their own access
-- check): it assumes the caller may see the file. Cheap: no can_view_file.
create function line_still(f uuid, st uuid) returns boolean language plpgsql stable security definer set search_path = vdr, pg_temp as $$
declare fl file; e record;
begin
  select * into fl from file where id = f;
  if not found then return false; end if;
  if not fl.lined or can_room(fl.room_id) or is_staff() then return st is null; end if;
  select * into e from branch_for(f, me());
  if e.held then return false; end if;
  if e.branch_id is null then return st is null; end if;
  if st is null then return false; end if;
  return exists (select 1 from branch_state s where s.id = st and s.branch_id = e.branch_id and s.status = 'live'
                                               and s.rendition_id is not distinct from branch_served(e.branch_id));
end $$;

-- A build of rendition r, queued once at priority 10 (as 038's rendition_blob does). Internal.
create function rendition_requeue(f uuid, r uuid) returns void language plpgsql security definer set search_path = vdr, pg_temp as $$
begin
  perform pg_advisory_xact_lock(hashtext('rendition' || r::text));
  if not exists (select 1 from job where kind = 'build_rendition' and status in ('queued', 'running') and payload->>'rendition' = r::text) then
    insert into job (kind, file_id, payload, priority) values ('build_rendition', f, jsonb_build_object('rendition', r), 10);
  else
    update job set priority = 10 where kind = 'build_rendition' and status = 'queued' and payload->>'rendition' = r::text and priority > 10;
  end if;
end $$;

-- A person's copy of rendition r (a branch), for open_document, which has already checked their access.
-- Package F's rendition_copy_for (044) decides it once F is deployed: their own, the rendition's ready
-- spare, their main copy at that version carried onto r, or a new one; it queues F's rendition_copy job,
-- never mark_copy (which marks the original: main's pages). Until then the same order without the carry:
-- a ready spare of r, else a new copy queued as rendition_copy, which nothing runs until F is deployed, so
-- the visit stays "being prepared". Internal (G's adapter onto F; called by name at run time).
create function line_copy_for(f uuid, r uuid, v int, who uuid) returns uuid
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare c uuid;
begin
  if to_regprocedure('vdr.rendition_copy_for(uuid, uuid, integer)') is not null then
    execute 'select vdr.rendition_copy_for($1, $2, 10)' into c using r, who;
    return c;
  end if;
  select id into c from marked_copy m where m.file_id = f and m.version = v and m.rendition_id = r and m.account_id = who;
  if found then return c; end if;
  select id into c from marked_copy m where m.file_id = f and m.version = v and m.rendition_id = r and m.account_id is null and m.status = 'ready'
    order by m.created_at for update skip locked limit 1;
  if found then
    update marked_copy set account_id = who, assigned_at = now() where id = c;
    return c;
  end if;
  insert into marked_copy (file_id, version, code, rendition_id, account_id, assigned_at) values (f, v, new_code(), r, who, now()) returning id into c;
  insert into job (kind, file_id, payload, priority) values ('rendition_copy', f, jsonb_build_object('copy', c), 10);
  return c;
end $$;

-- ---------------------------------------------------------------- 3. copies are per rendition
-- Main's spares, own copies and carries are main's only: a branch copy is never carried into main or
-- handed out as a main spare, and no main copy is ever carried into a branch (its pages are main's).
create or replace function ensure_spare(f uuid) returns uuid
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare v int; c uuid;
begin
  select version into v from file where id = f and status = 'published';
  if not found then return null; end if;
  -- Same body as 044's ensure_spare (retired spares skipped too), so the result does not depend on which runs last.
  select id into c from marked_copy where file_id = f and version = v and account_id is null and rendition_id is null
    and status not in ('failed', 'retired') limit 1;
  if c is null then
    insert into marked_copy (file_id, version, code) values (f, v, new_code()) returning id into c;
    insert into job (kind, file_id, payload) values ('mark_copy', f, jsonb_build_object('copy', c));
  end if;
  return c;
end $$;

create or replace function own_copy_to_carry(f uuid, who uuid, v int) returns marked_copy
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select m.* from marked_copy m
  where m.file_id = f and m.account_id = who and m.version < v and m.status = 'ready' and m.rendition_id is null
    and not exists (select 1 from file_version fv where fv.file_id = f and fv.version > m.version and fv.version <= v
                                                    and fv.source not in ('redaction', 'edit'))
  order by m.version desc limit 1;
$$;

-- Same as 037, with main's copies only in the spare carry, the cancel and the retire: a branch's
-- copies and spares stay on the main version the branch is pinned to.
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
  if p_source in ('redaction', 'edit') and me() is not null then
    own := own_copy_to_carry(f, me(), v);
    if own.id is not null then
      perform carry_own_copy(own, v, 10);
    end if;
  end if;
  if fl.status = 'published' then
    select id into carry from marked_copy where file_id = f and version = fl.version and account_id is null and rendition_id is null and status = 'ready'
      order by created_at for update skip locked limit 1;
    if carry is not null then
      update marked_copy set version = v, status = 'queued', pages_done = 0, ready_at = null where id = carry;
      insert into job (kind, file_id, payload, priority)
        values ('mark_copy', f, jsonb_build_object('copy', carry, 'from', fl.version), case when own.id is null then 10 else 20 end);
    end if;
  end if;
  update job set status = 'cancelled' where file_id = f and status = 'queued'
    and (payload->>'copy')::uuid in (select id from marked_copy where file_id = f and version < v and account_id is null and rendition_id is null);
  update marked_copy set status = 'retired' where file_id = f and version < v and account_id is null and rendition_id is null
                                              and status in ('queued', 'ready', 'failed');
  if fl.status = 'published' then
    perform ensure_spare(f);
    insert into portal_outbox (room_id, event)
      values (fl.room_id, jsonb_build_object('type', 'file.updated', 'file', fl.name, 'version', v, 'at', now()));
  end if;
  perform log('file.version_added', fl.room_id, jsonb_build_object('file', f, 'name', fl.name, 'version', v, 'source', p_source, 'note', p_note,
                                                                   'outside', guest, 'own_copy_carried', own.id is not null));
  return v;
end $$;

-- ---------------------------------------------------------------- 4. opening: the line, once
-- Same as 037 for main (every copy lookup now says main). For a lined file the person's line is worked
-- out here, once, and kept on the visit (rendition_id, branch_state_id). A branch visit gets a copy of
-- that rendition at its base version: their own, else a ready spare of it, else one marked now. Null
-- (held, nothing live) or a rendition not built: no visit; copy_status 'preparing' and a null session,
-- and for an unbuilt rendition a build queued. Never main in their place.
create or replace function open_document(f uuid, client_ip inet default null, agent text default null)
  returns table (session_id uuid, copy_id uuid, code char(8), copy_status text, pages_done int, reused boolean)
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare fl file; c marked_copy; src marked_copy; s uuid; again boolean := true; r uuid; rn rendition; st uuid; e record; cid uuid;
        line jsonb := '{}';
begin
  select * into fl from file where id = f;
  if not found or me() is null or not (can_room(fl.room_id) or (fl.status = 'published' and can_view_file(f))) then
    raise exception 'not allowed' using errcode = '42501';
  end if;
  r := case when fl.lined then my_rendition(f) else main_rendition() end;
  if r is null then
    perform log('file.open_held', fl.room_id, jsonb_build_object('file', f));
    return query select null::uuid, null::uuid, null::char(8), 'preparing'::text, 0, false;
    return;
  end if;
  perform pg_advisory_xact_lock(hashtext(f::text || me()::text));
  if r = main_rendition() then
    select * into c from marked_copy m where m.file_id = f and m.version = fl.version and m.account_id = me() and m.rendition_id is null;
    if not found then
      again := false;
      select * into c from marked_copy m where m.file_id = f and m.version = fl.version and m.account_id is null and m.rendition_id is null
                                           and m.status = 'ready'
        order by m.created_at for update skip locked limit 1;
      if not found then
        src := own_copy_to_carry(f, me(), fl.version);
        if src.id is not null then
          c := carry_own_copy(src, fl.version, 10);
        else
          select * into c from marked_copy m where m.file_id = f and m.version = fl.version and m.account_id is null and m.rendition_id is null
                                               and m.status <> 'failed'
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
  else
    select * into rn from rendition where id = r and file_id = f;
    if not found or rn.blob_key is null then
      perform rendition_requeue(f, r);
      return query select null::uuid, null::uuid, null::char(8), 'preparing'::text, 0, false;
      return;
    end if;
    select * into e from branch_for(f, me());
    select bs.id into st from branch_state bs where bs.branch_id = e.branch_id and bs.status = 'live' and bs.rendition_id = r;
    line := jsonb_build_object('rendition', r, 'branch', e.branch_id, 'state', st);
    select * into c from marked_copy m where m.file_id = f and m.version = rn.base_version and m.rendition_id = r and m.account_id = me();
    if not found then
      again := false;
      cid := line_copy_for(f, r, rn.base_version, me());    -- once: it may insert a copy and queue its job
      select * into c from marked_copy where id = cid;
    elsif c.status = 'failed' then                        -- e.g. its rendition was evicted while it was marked: mark it again
      update marked_copy set status = 'queued', pages_done = 0 where id = c.id returning * into c;
      insert into job (kind, file_id, payload, priority) values ('rendition_copy', f, jsonb_build_object('copy', c.id), 10);
    end if;
  end if;
  if c.status <> 'ready' then perform hurry_copy(c.id); end if;
  insert into view_session (code, account_id, file_id, copy_id, ip, user_agent, rendition_id, branch_state_id)
    values (c.code, me(), f, c.id, client_ip, agent, nullif(r, main_rendition()), st) returning id into s;
  if fl.status = 'published' then perform ensure_spare(f); end if;
  perform log('file.opened', fl.room_id, jsonb_build_object('file', f, 'session', s, 'copy', c.id, 'reused', again,
                                                            'carried', c.carried_from is not null and not again) || line);
  return query select s, c.id, c.code, c.status, c.pages_done, again;
end $$;

-- ---------------------------------------------------------------- 5. the readers of a visit
-- Same columns as 011. pages: the rendition's for a branch visit. file_version: the version the person
-- should be reading now. For a main visit, main's current version (as before) while they are still on
-- main; for a branch visit, the visit's own version while its state is still their live one. Null when
-- their line has moved (a new state, moved to another line, held): the viewer is told "updated" and
-- reopens, and the open decides again. updated_at: when their state went live, for a branch visit.
create or replace function session_copy(s uuid)
  returns table (copy_id uuid, code char(8), copy_status text, pages_done int, pages int, file_id uuid, email citext,
                 started_at timestamptz, copy_version int, file_version int, updated_at timestamptz)
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select m.id, m.code, m.status, m.pages_done,
         case when vs.rendition_id is null then coalesce(fv.pages, f.pages) else rn.pages end,
         f.id, a.email, vs.started_at, m.version,
         case when vs.rendition_id is null then (case when not f.lined then f.version when vdr.line_still(f.id, null) then f.version end)
              when vdr.line_still(f.id, vs.branch_state_id) then m.version end,
         case when vs.rendition_id is null then f.updated_at else bs.published_at end
  from vdr.view_session vs join vdr.marked_copy m on m.id = vs.copy_id join vdr.file f on f.id = vs.file_id join vdr.account a on a.id = vs.account_id
  left join vdr.file_version fv on fv.file_id = f.id and fv.version = m.version
  left join vdr.rendition rn on rn.id = vs.rendition_id
  left join vdr.branch_state bs on bs.id = vs.branch_state_id
  where vs.id = s and vs.account_id = vdr.me()
    and (vdr.can_room(f.room_id) or (f.status = 'published' and vdr.can_view_file(f.id)))
$$;

-- The clean PDF a visit's pages are drawn from. Main: the copy's version (as 017). A branch: a row of
-- nulls; the API reads the rendition through session_line and Package F's reader, which alone knows its
-- stored form (a page set or patch, never a PDF to hand out). Nothing once the person's line has moved.
-- Main's bytes never stand in.
create or replace function session_source(s uuid)
  returns table (storage_key text, wrapped_key bytea, aad text)
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare vs view_session; f file; v int; rn rendition;
begin
  select * into vs from view_session x where x.id = s and x.account_id = me();
  if not found then return; end if;
  select * into f from file where id = vs.file_id;
  if not (can_room(f.room_id) or (f.status = 'published' and can_view_file(f.id))) then return; end if;
  select m.version into v from marked_copy m where m.id = vs.copy_id;
  if vs.rendition_id is null then
    if f.lined and not line_still(f.id, null) then return; end if;
    return query select fv.storage_key, fv.wrapped_key, fv.aad from file_version fv where fv.file_id = f.id and fv.version = v;
    return;
  end if;
  -- a branch visit: still theirs, but its PDF is read through session_line and Package F's reader (the
  -- stored form is F's page set or patch, never a PDF to hand out): one row of nulls says "not here"
  if not line_still(f.id, vs.branch_state_id) then return; end if;
  return query select null::text, null::bytea, null::text;
end $$;

-- The PDF to look for words in on a visit: the text source of what is being read (its OCR copy when it
-- has one), else that PDF itself. Per rendition, as session_source.
create or replace function session_text_source(s uuid)
  returns table (storage_key text, wrapped_key bytea, aad text, ocr_pages int[])
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare vs view_session; f file; v int; t file_text; rn rendition;
begin
  select * into vs from view_session x where x.id = s and x.account_id = me();
  if not found then return; end if;
  select * into f from file where id = vs.file_id;
  if not (can_room(f.room_id) or (f.status = 'published' and can_view_file(f.id))) then return; end if;
  select m.version into v from marked_copy m where m.id = vs.copy_id;
  select * into t from file_text x where x.file_id = f.id and x.version = v and x.rendition_id is not distinct from vs.rendition_id;
  if vs.rendition_id is null then
    if f.lined and not line_still(f.id, null) then return; end if;
    return query select case when t.ocr_storage_key is null then fv.storage_key else t.ocr_storage_key end,
                        case when t.ocr_storage_key is null then fv.wrapped_key else t.ocr_wrapped_key end,
                        case when t.ocr_storage_key is null then fv.aad else t.ocr_aad end,
                        case when t.ocr_storage_key is null then '{}'::int[] else t.ocr_pages end
                 from file_version fv where fv.file_id = f.id and fv.version = v;
    return;
  end if;
  if not line_still(f.id, vs.branch_state_id) then return; end if;
  if t.ocr_storage_key is not null then
    return query select t.ocr_storage_key, t.ocr_wrapped_key, t.ocr_aad, t.ocr_pages;
    return;
  end if;
  return query select null::text, null::bytea, null::text, '{}'::int[];   -- the rendition itself, through session_line
end $$;

-- A branch visit's rendition, while it is still the caller's line: what the API hands Package F's reader
-- (renditions.read, which checks the caller again through rendition_parts) and the content key its own
-- caches are keyed on. Nothing for a main visit or once the line has moved.
create function session_line(s uuid)
  returns table (file_id uuid, rendition_id uuid, version int, content_key bytea)
  language plpgsql stable security definer set search_path = vdr, pg_temp as $$
declare vs view_session; f file;
begin
  select * into vs from view_session x where x.id = s and x.account_id = me();
  if not found or vs.rendition_id is null then return; end if;
  select * into f from file where id = vs.file_id;
  if not (f.status = 'published' and can_view_file(f.id)) or not line_still(f.id, vs.branch_state_id) then return; end if;
  return query select f.id, r.id, r.base_version, r.content_key from rendition r where r.id = vs.rendition_id and r.file_id = f.id;
end $$;

-- A spreadsheet's layout for a visit: the one of its own rendition only (a branch with no layout of its
-- own is shown as pages, from its rendition).
create or replace function session_sheet(s uuid)
  returns table (file_id uuid, version int, storage_key text, wrapped_key bytea, aad text, sheets int)
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select sl.file_id, sl.version, sl.storage_key, sl.wrapped_key, sl.aad, sl.sheets
  from vdr.view_session vs join vdr.marked_copy m on m.id = vs.copy_id join vdr.file f on f.id = vs.file_id
  join vdr.sheet_layout sl on sl.file_id = f.id and sl.version = m.version and sl.rendition_id is not distinct from vs.rendition_id
  where vs.id = s and vs.account_id = vdr.me()
    and (vdr.can_room(f.room_id) or (f.status = 'published' and vdr.can_view_file(f.id)))
$$;

-- The grid card: a ready copy of what the caller is served now (main, or their branch's rendition), and
-- which rendition it is, so the card is kept per rendition. Nothing while they are held or their line
-- is being prepared (the card shows the file type's icon).
drop function file_thumb_copy(uuid);
create function file_thumb_copy(fi uuid) returns table (copy_id uuid, version int, rendition_id uuid)
  language plpgsql stable security definer set search_path = vdr, pg_temp as $$
declare f file; r uuid;
begin
  select * into f from file x where x.id = fi and x.status not in ('removed', 'blocked', 'checking');
  if not found or not (can_room(f.room_id) or (f.status = 'published' and can_view_file(f.id))) then return; end if;
  r := case when f.lined then (my_line(fi)).rendition_id else main_rendition() end;
  if r is null then return; end if;
  if r = main_rendition() then
    return query select m.id, m.version, null::uuid from marked_copy m
      where m.file_id = fi and m.version = f.version and m.status = 'ready' and m.rendition_id is null
      order by m.ready_at nulls last limit 1;
  else
    return query select m.id, m.version, r from marked_copy m
      where m.file_id = fi and m.rendition_id = r and m.status = 'ready'
      order by m.ready_at nulls last limit 1;
  end if;
end $$;

-- ---------------------------------------------------------------- 6. compare: main's versions, for people on main
-- Outside people compare main's versions only while main is their line, and only versions they held a
-- main copy of. Someone on a branch compares nothing of main's (comparing a branch's own states is not
-- built yet). Staff as before. Same rule everywhere through can_compare_version.
create or replace function can_compare_version(f uuid, v int) returns boolean language sql stable security definer set search_path = vdr, pg_temp as $$
  select exists (
    select 1 from vdr.file fl join vdr.file_version fv on fv.file_id = fl.id and fv.version = v join vdr.room r on r.id = fl.room_id
    where fl.id = f and fl.status not in ('removed', 'blocked', 'checking') and vdr.me() is not null
      and not exists (select 1 from vdr.file_gate g where g.file_id = f and g.version = v and g.scan <> 'clean')
      and (vdr.can_room(fl.room_id)
           or (r.outside_compare and fl.status = 'published' and vdr.can_view_file(fl.id)
               and (not fl.lined or (vdr.my_line(f)).rendition_id = vdr.main_rendition())
               and (v = fl.version
                    or exists (select 1 from vdr.marked_copy m where m.file_id = f and m.version = v and m.account_id = vdr.me()
                                                                 and m.rendition_id is null)))))
$$;

create or replace function open_compare(f uuid, p_old int, p_new int, p_recipe int, client_ip inet default null, agent text default null)
  returns table (compare_id uuid, side text, session_id uuid, copy_id uuid, code char(8), copy_status text, pages_done int, pages int)
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare fl file; c marked_copy; cid uuid; s uuid; v int; sd text;
begin
  if p_old is null or p_new is null or p_old >= p_new then
    raise exception 'Pick an earlier and a later version' using errcode = '22023';
  end if;
  select * into fl from file where id = f;
  if not found or not can_compare_version(f, p_old) or not can_compare_version(f, p_new) then
    raise exception 'not allowed' using errcode = '42501';
  end if;
  perform pg_advisory_xact_lock(hashtext(f::text || me()::text));
  insert into compare_visit (file_id, account_id, old_version, new_version, recipe) values (f, me(), p_old, p_new, p_recipe) returning id into cid;
  foreach v in array array[p_old, p_new] loop
    sd := case when v = p_old then 'old' else 'new' end;
    select * into c from marked_copy m where m.file_id = f and m.version = v and m.account_id = me() and m.rendition_id is null;
    if not found then
      if v = fl.version then
        select * into c from marked_copy m where m.file_id = f and m.version = v and m.account_id is null and m.rendition_id is null
                                             and m.status not in ('failed', 'retired')
          order by (m.status = 'ready') desc, m.created_at for update skip locked limit 1;
      end if;
      if c.id is null then
        insert into marked_copy (file_id, version, code) values (f, v, new_code()) returning * into c;
        insert into job (kind, file_id, payload) values ('mark_copy', f, jsonb_build_object('copy', c.id));
      end if;
      update marked_copy set account_id = me(), assigned_at = now() where id = c.id;
    end if;
    insert into view_session (code, account_id, file_id, copy_id, ip, user_agent, compare_id)
      values (c.code, me(), f, c.id, client_ip, agent, cid) returning id into s;
    return query select cid, sd, s, c.id, c.code, c.status, c.pages_done, (select fv.pages from file_version fv where fv.file_id = f and fv.version = v);
    c := null;
  end loop;
  if fl.status = 'published' then perform ensure_spare(f); end if;
  perform log('file.compared', fl.room_id, jsonb_build_object('file', f, 'name', fl.name, 'from', p_old, 'to', p_new, 'compare', cid));
end $$;

create or replace function compare_copy(s uuid)
  returns table (copy_id uuid, code char(8), copy_status text, pages_done int, pages int, file_id uuid, email citext, started_at timestamptz,
                 version int, side text, compare_id uuid, old_version int, new_version int, recipe int,
                 storage_key text, wrapped_key bytea, aad text)
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select m.id, m.code, m.status, m.pages_done, fv.pages, f.id, a.email, vs.started_at, m.version,
         case when m.version = cv.old_version then 'old' else 'new' end, cv.id, cv.old_version, cv.new_version, cv.recipe,
         fv.storage_key, fv.wrapped_key, fv.aad
  from vdr.view_session vs join vdr.compare_visit cv on cv.id = vs.compare_id join vdr.marked_copy m on m.id = vs.copy_id
  join vdr.file f on f.id = vs.file_id join vdr.account a on a.id = vs.account_id
  join vdr.file_version fv on fv.file_id = f.id and fv.version = m.version
  where vs.id = s and vs.account_id = vdr.me() and m.rendition_id is null and vs.rendition_id is null
    and vdr.can_compare_version(f.id, cv.old_version) and vdr.can_compare_version(f.id, cv.new_version)
$$;

-- ---------------------------------------------------------------- 7. outside editing: main's line only
-- An outside editor edits the master, which is main's. Someone whose line is not main cannot (plan
-- section 9, until the Office-native engine ships).
create or replace function my_file_can_edit(f uuid) returns boolean language sql stable security definer set search_path = vdr, pg_temp as $$
  select case when vdr.is_staff() then vdr.can_in_room('files.edit', vdr.file_room(f))
              else coalesce((select status = 'published' and (not lined or (vdr.my_line(f)).rendition_id = vdr.main_rendition())
                             from vdr.file where id = f), false)
                   and vdr.file_edit_core(f, vdr.me(), vdr.groups_of(vdr.me())) end
$$;

revoke all on function file_lined_sync(), file_lined_guard(), line_still(uuid, uuid), rendition_requeue(uuid, uuid), line_copy_for(uuid, uuid, int, uuid) from public;
revoke all on function my_line(uuid), file_thumb_copy(uuid), session_source(uuid), session_text_source(uuid), session_line(uuid) from public;
grant execute on function my_line(uuid), file_thumb_copy(uuid), session_source(uuid), session_text_source(uuid), session_line(uuid) to vdr_app;
grant execute on function my_line(uuid) to vdr_worker;     -- named by the doc_chunk policy, which applies to the worker's reads too
