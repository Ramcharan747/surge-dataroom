-- Ram, 12 Nov 2026: outside readers see Word, Excel and PowerPoint in the same viewer as every other file
-- (their marked copy: the same visible mark, the same dot code and invisible layer, the same comments panel).
-- The Office service is only for outside people given Edit. 012 opened it read-only for readers as well;
-- from here the database refuses that, and a token stops the moment Edit is taken away.
set search_path = vdr, public;

create or replace function office_view_grant(p_visit uuid, p_session_hash bytea, p_token_hash bytea, p_origin text, p_minutes int)
  returns table (id uuid, file_id uuid, mode text, expires_at timestamptz, label text)
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare vs view_session; acc account; ends timestamptz; lbl text; tid uuid;
begin
  if is_staff() or me() is null then raise exception 'not allowed' using errcode = '42501'; end if;
  select * into vs from view_session v where v.id = p_visit and v.account_id = me();
  if not found or not can_view_file(vs.file_id) or not my_file_can_edit(vs.file_id) then
    raise exception 'not allowed' using errcode = '42501';
  end if;
  if not exists (select 1 from session s where s.token_hash = p_session_hash and s.account_id = me()
                 and s.revoked_at is null and s.expires_at > now()) then
    raise exception 'not allowed' using errcode = '42501';
  end if;
  select * into acc from account where account.id = me();
  lbl := acc.email || '  ·  ' || substr(vs.code, 1, 4) || '-' || substr(vs.code, 5) || '  ·  ' || to_char(vs.started_at at time zone 'UTC', 'DD Mon YYYY HH24:MI') || ' UTC';
  delete from edit_token where edit_token.expires_at < now();
  ends := now() + make_interval(mins => least(greatest(p_minutes, 5), 600));
  insert into edit_token (token_hash, account_id, file_id, session_hash, origin, expires_at, mode, visit_id, label)
    values (p_token_hash, me(), vs.file_id, p_session_hash, p_origin, ends, 'guest_edit', vs.id, lbl) returning edit_token.id into tid;
  perform log('file.office_edit_opened', file_room(vs.file_id), jsonb_build_object('file', vs.file_id, 'session', vs.id));
  return query select tid, vs.file_id, 'guest_edit'::text, ends, lbl;
end $$;

-- An outside editor's token, if it is still good: not expired, the sign-in live, the person active, the file
-- published and Edit still theirs. Taking Edit (or any access) away ends it; the page then reopens in the viewer.
create or replace function office_token_check(p_id uuid, p_token_hash bytea default null)
  returns table (id uuid, account_id uuid, file_id uuid, mode text, origin text, label text, name text, email citext,
                 created_at timestamptz, expires_at timestamptz, session_hash bytea)
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select t.id, t.account_id, t.file_id, t.mode, t.origin, t.label, a.name, a.email, t.created_at, t.expires_at, t.session_hash
  from vdr.edit_token t
  join vdr.session s on s.token_hash = t.session_hash
  join vdr.account a on a.id = t.account_id
  join vdr.file fl on fl.id = t.file_id
  where t.id = p_id and (p_token_hash is null or t.token_hash = p_token_hash) and t.mode = 'guest_edit' and t.expires_at > now()
    and s.revoked_at is null and s.expires_at > now()
    and not a.is_staff and a.status = 'active' and fl.status = 'published'
    and vdr.file_edit_core(t.file_id, t.account_id, vdr.groups_of(t.account_id))
$$;

-- Read-only openings made under 012 end now.
delete from edit_token where mode = 'view';
