-- Narrow doors for the API.
-- The API role cannot touch sign-in codes, sessions, the job queue or the portal outbox
-- directly. Everything it needs there goes through one of these functions, each of which
-- checks who is asking.
set search_path = vdr, public;

-- ---------------------------------------------------------------- sign-in by emailed code
-- The API hashes the code and the session token before they reach the database, so neither
-- is ever stored in a form that can be used.
create function auth_start(p_email citext, p_hash bytea) returns boolean
  language plpgsql security definer set search_path = vdr, pg_temp as $$
begin
  delete from login_code where expires_at < now() - interval '1 hour';
  if not exists (select 1 from account where email = p_email and status = 'active') then return false; end if;
  if (select count(*) from login_code where email = p_email and created_at > now() - interval '15 minutes') >= 5 then
    return false;                                   -- at most five codes per address per quarter hour
  end if;
  insert into login_code (email, code_hash, expires_at) values (p_email, p_hash, now() + interval '10 minutes');
  return true;
end $$;

create function auth_verify(p_email citext, p_hash bytea, p_token_hash bytea, p_ip inet default null, p_agent text default null)
  returns uuid language plpgsql security definer set search_path = vdr, pg_temp as $$
declare lc login_code; acc uuid;
begin
  select * into lc from login_code where email = p_email and expires_at > now() order by created_at desc limit 1 for update;
  if not found or lc.attempts >= 5 then return null; end if;      -- only the newest code counts, five tries
  if lc.code_hash <> p_hash then
    update login_code set attempts = attempts + 1 where email = p_email and created_at = lc.created_at;
    return null;
  end if;
  select id into acc from account where email = p_email and status = 'active';
  if acc is null then return null; end if;
  delete from login_code where email = p_email;
  insert into session (token_hash, account_id, expires_at, ip, user_agent)
    values (p_token_hash, acc, now() + interval '12 hours', p_ip, p_agent);
  insert into audit (actor_id, action, detail) values (acc, 'signin', jsonb_build_object('ip', p_ip));
  return acc;
end $$;

-- Returns the account for a live session and notes that it was just used. A session that
-- has been idle too long, has ended, or belongs to a disabled account returns nothing.
create function session_account(p_token_hash bytea, p_idle interval default '15 minutes') returns uuid
  language sql security definer set search_path = vdr, pg_temp as $$
  update session s set last_seen_at = now()
   where s.token_hash = p_token_hash and s.revoked_at is null and s.expires_at > now()
     and s.last_seen_at > now() - p_idle
     and exists (select 1 from account a where a.id = s.account_id and a.status = 'active')
  returning s.account_id
$$;

create function session_end(p_token_hash bytea) returns void
  language sql security definer set search_path = vdr, pg_temp as
  $$ update session set revoked_at = now() where token_hash = p_token_hash and revoked_at is null $$;

-- Rooms a person has been invited to but cannot enter yet (terms not accepted).
create function my_invitations()
  returns table (group_id uuid, group_name text, room_name text, requires_terms boolean, access_ends_at timestamptz)
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select g.id, g.name, r.name, g.requires_terms, coalesce(m.access_ends_at, g.access_ends_at)
  from membership m join room_group g on g.id = m.group_id join room r on r.id = g.room_id
  where m.account_id = vdr.me() and m.status in ('invited', 'active') and r.closed_at is null
    and coalesce(m.access_ends_at, g.access_ends_at) > now()
    and (m.status = 'invited' or (g.requires_terms and m.terms_accepted_at is null))
$$;

-- ---------------------------------------------------------------- uploads and publishing
-- Records the result of the checks on a file the caller just uploaded. The caller cannot
-- choose "published": a staff upload lands unpublished, an outside upload waits for review.
create function file_checked(f uuid, passed boolean, p_pages int, p_bytes bigint, p_sha bytea,
                             p_storage_key text, p_wrapped bytea, p_reason text, p_report jsonb)
  returns file_status language plpgsql security definer set search_path = vdr, pg_temp as $$
declare st file_status; r uuid;
begin
  st := case when not passed then 'blocked' when is_staff() then 'unpublished' else 'review' end;
  update file set status = st, pages = p_pages, bytes = p_bytes, sha256 = p_sha, storage_key = p_storage_key,
         wrapped_key = p_wrapped, block_reason = p_reason, check_report = p_report
   where id = f and uploaded_by = me() and status = 'checking' returning room_id into r;
  if not found then raise exception 'not allowed' using errcode = '42501'; end if;
  perform log(case when passed then 'file.uploaded' else 'file.blocked' end, r, jsonb_build_object('file', f, 'reason', p_reason));
  return st;
end $$;

create function publish_file(f uuid, make_public boolean) returns file_status
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare fl file; st file_status;
begin
  if not is_staff() then raise exception 'not allowed' using errcode = '42501'; end if;
  select * into fl from file where id = f for update;
  if not found or fl.status not in ('unpublished', 'review', 'published') or fl.storage_key is null then
    raise exception 'this file cannot be published' using errcode = '22023';
  end if;
  st := case when make_public then 'published' else 'unpublished' end;
  update file set status = st, published_at = case when make_public then now() end where id = f;
  if make_public then perform ensure_spare(f); end if;       -- the first spare copy starts building now
  perform log(case when make_public then 'file.published' else 'file.unpublished' end, fl.room_id, jsonb_build_object('file', f, 'name', fl.name));
  insert into portal_outbox (room_id, event)                  -- one-way note for the Surge portal
    values (fl.room_id, jsonb_build_object('type', case when make_public then 'file.published' else 'file.unpublished' end, 'file', fl.name, 'at', now()));
  return st;
end $$;

-- What the page endpoint needs to serve one page of one visit. Re-checks access every time,
-- so pausing a person or unpublishing a file stops pages at once, even mid-document.
create function session_copy(s uuid)
  returns table (copy_id uuid, code char(8), copy_status text, pages_done int, pages int, file_id uuid, email citext, started_at timestamptz)
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select m.id, m.code, m.status, m.pages_done, f.pages, f.id, a.email, vs.started_at
  from view_session vs join marked_copy m on m.id = vs.copy_id join file f on f.id = vs.file_id join account a on a.id = vs.account_id
  where vs.id = s and vs.account_id = vdr.me()
    and (vdr.is_staff() or (f.status = 'published' and vdr.can_view(f.folder_id)))
$$;

-- ---------------------------------------------------------------- comments
-- An outside person sees comment authors only by the name stored on the comment, never by
-- reading the account table. The name is stamped when the comment is written.
alter table comment add column author_name text, add column author_org text, add column author_staff boolean;
create function comment_stamp() returns trigger language plpgsql security definer set search_path = vdr, pg_temp as $$
begin
  select a.name, o.name, a.is_staff into new.author_name, new.author_org, new.author_staff
    from account a join org o on o.id = a.org_id where a.id = new.author_id;
  return new;
end $$;
create trigger comment_stamp before insert on comment for each row execute function comment_stamp();
update comment c set author_name = a.name, author_org = o.name, author_staff = a.is_staff
  from account a join org o on o.id = a.org_id where a.id = c.author_id;

-- Outside people may reply only in a thread shared with their own firm. A thread shared with
-- a whole group is read-only for them, so one firm never learns who is at another.
drop policy add_comment on comment;
create policy add_comment on comment for insert with check (
  author_id = me() and exists (select 1 from thread t where t.id = thread_id and t.visibility = 'org' and t.vis_org_id = my_org()));

revoke execute on function comment_stamp() from public;
grant execute on function auth_start(citext, bytea), auth_verify(citext, bytea, bytea, inet, text),
      session_account(bytea, interval), session_end(bytea), my_invitations(),
      file_checked(uuid, boolean, int, bigint, bytea, text, bytea, text, jsonb),
      publish_file(uuid, boolean), session_copy(uuid) to vdr_app;
