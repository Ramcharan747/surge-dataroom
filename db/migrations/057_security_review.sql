-- Security review, 23 Nov 2026 (SECURITY-REVIEW-2026-11-23.md in the briefs). Functions only, plus one
-- new helper; no table changes, so it is safe to apply to the live database at any time.
--
--   1. invite_member: a personal address (gmail.com, outlook.com ...) is a firm of its own. Before, every
--      gmail.com person invited to any room shared one firm, so one LP or bidder saw another's firm threads
--      and request lists.
--   2. office_token_check: an outside editor's Office token stops the moment their line is no longer main
--      (they or their firm were put on a branch). Before, it kept serving main's original for up to 10 hours.
--   3. alerts_due: only for a file the caller can see (defence in depth; the API calls it after its checks).
--   4. link_refusal: someone removed from the room does not get back in through a link to it.
set search_path = vdr, public;

-- ---------------------------------------------------------------- 1. personal addresses are not a firm
create or replace function personal_domain(d text) returns boolean language sql immutable set search_path = vdr, pg_temp as $$
  select lower(d) = any (array[
    'gmail.com', 'googlemail.com', 'outlook.com', 'hotmail.com', 'live.com', 'msn.com', 'yahoo.com', 'ymail.com', 'rocketmail.com',
    'icloud.com', 'me.com', 'mac.com', 'aol.com', 'proton.me', 'protonmail.com', 'protonmail.ch', 'pm.me', 'gmx.com', 'gmx.net',
    'gmx.de', 'web.de', 'mail.com', 'zoho.com', 'yandex.com', 'yandex.ru', 'qq.com', '163.com', '126.com', 'hey.com', 'fastmail.com',
    'tutanota.com', 'rediffmail.com', 'hotmail.co.uk', 'outlook.co.uk', 'live.co.uk', 'yahoo.co.uk', 'yahoo.co.in', 'yahoo.ca',
    'btinternet.com', 'comcast.net', 'verizon.net', 'att.net', 'sbcglobal.net', 'bellsouth.net', 'cox.net', 'mail.ru', 't-online.de',
    'orange.fr', 'free.fr', 'libero.it', 'naver.com'])
$$;

create or replace function invite_member(g uuid, p_email citext, p_name text, p_org_name text) returns uuid
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare r uuid := group_room(g); acc account; o uuid; mid uuid; gname text; dom text := split_part(p_email, '@', 2);
begin
  if r is null or not can_room(r) then raise exception 'not allowed' using errcode = '42501'; end if;
  if not can('people.invite') then raise exception 'Your role cannot invite people' using errcode = '42501'; end if;
  select * into acc from account where email = p_email;
  if found and acc.is_staff then
    raise exception 'That address is on the Surge team. Add them to the room under Surge team instead' using errcode = '22023';
  end if;
  if not found then
    if personal_domain(dom) then                     -- a firm of their own, with no domain (no icon is fetched for it)
      insert into org (name, domain) values (coalesce(nullif(p_org_name, ''), p_name), null) returning id into o;
    else
      insert into org (name, domain) values (p_org_name, dom) on conflict (domain) do nothing;
      select id into o from org where domain = dom;
    end if;
    insert into account (email, name, org_id) values (p_email, p_name, o) returning * into acc;
  end if;
  insert into membership (group_id, account_id, invited_by) values (g, acc.id, me())
    on conflict (group_id, account_id) do update set status = case when membership.status = 'removed' then 'invited' else membership.status end
    returning id into mid;
  select name into gname from room_group where id = g;
  perform log('member.invited', r, jsonb_build_object('email', p_email, 'group', gname));
  return mid;
end $$;

-- ---------------------------------------------------------------- 2. Office tokens follow the person's line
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
    -- the master is main's: only while this person's line is main (no branch entry names another line, not held)
    and (not fl.lined or exists (select 1 from vdr.branch_for(t.file_id, t.account_id) bf where bf.branch_id is null and not bf.held))
$$;

-- ---------------------------------------------------------------- 3. alerts only about a file the caller can see
create or replace function alerts_due(f uuid, p_kind text) returns table (to_email citext, to_name text, file_name text, room_name text,
                                                               person_name text, person_email citext, person_org text)
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare fl record; a record;
begin
  if p_kind not in ('open', 'download', 'upload') or me() is null or is_staff() then return; end if;
  -- an outside uploader's own file waits for review, so they cannot view it yet; they may still be its uploader
  if not (can_view_file(f) or (p_kind = 'upload' and exists (select 1 from file x where x.id = f and x.uploaded_by = me()))) then return; end if;
  select id, room_id, folder_id, name into fl from file where id = f;
  if not found then return; end if;
  for a in
    select distinct on (al.account_id) al.id, al.account_id
    from alert al
    where al.room_id = fl.room_id
      and (al.folder_id is null or al.folder_id in (select c.id from folder_chain(fl.folder_id) c))
      and case p_kind when 'open' then al.on_open when 'download' then al.on_download else al.on_upload end
      and acct_can_room(al.account_id, al.room_id)
    order by al.account_id, al.folder_id nulls last
  loop
    if exists (select 1 from alert_sent s where s.alert_id = a.id and s.kind = p_kind and s.actor_id = me()
               and s.sent_at > now() - interval '12 hours') then continue; end if;
    insert into alert_sent (alert_id, kind, actor_id, sent_at) values (a.id, p_kind, me(), now())
      on conflict (alert_id, kind, actor_id) do update set sent_at = excluded.sent_at;
    perform log('alert.sent', fl.room_id, jsonb_build_object('file', f, 'kind', p_kind, 'to', a.account_id));
    return query select n.email, n.name, fl.name, r.name, p.name, p.email, o.name
      from account n, room r, account p join org o on o.id = p.org_id
      where n.id = a.account_id and n.status = 'active' and r.id = fl.room_id and p.id = me();
  end loop;
end $$;

-- ---------------------------------------------------------------- 4. removed from the room: a link does not undo it
create or replace function link_refusal(l share_link, p_email citext) returns text language plpgsql stable security definer set search_path = vdr, pg_temp as $$
declare a account; dom text := lower(split_part(p_email, '@', 2));
begin
  if l.off_at is not null then return 'off'; end if;
  if l.ends_at is not null and l.ends_at <= now() then return 'ended'; end if;
  if not link_live(l) then return 'unavailable'; end if;
  if exists (select 1 from account s join org o on o.id = s.org_id where s.is_staff and o.domain = dom) then return 'surge address'; end if;
  if l.audience = 'domain' and dom <> l.domain then return 'other domain'; end if;
  select * into a from account where email = p_email;
  if found then
    if a.is_staff then return 'surge address'; end if;
    if a.status <> 'active' then return 'account disabled'; end if;
  end if;
  if l.audience = 'one' and l.claimed_by is not null and l.claimed_by is distinct from a.id then return 'claimed'; end if;
  if a.id is null then return null; end if;
  if exists (select 1 from membership m join room_group g on g.id = m.group_id
             where g.room_id = l.room_id and m.account_id = a.id and m.status = 'paused') then return 'paused'; end if;
  -- staff removed this person from the room (and they hold no other place in it): only staff bring them back
  if exists (select 1 from membership m join room_group g on g.id = m.group_id
             where g.room_id = l.room_id and m.account_id = a.id and m.status = 'removed')
     and not exists (select 1 from membership m join room_group g on g.id = m.group_id
                     where g.room_id = l.room_id and m.account_id = a.id and m.status in ('invited', 'active')) then return 'removed'; end if;
  -- staff took away what this link gave them: the link does not give it back
  if exists (select 1 from share_link_use u where u.link_id = l.id and u.account_id = a.id and u.granted and u.removed_at is not null)
     and not exists (select 1 from file_perm p where p.link_id = l.id and p.account_id = a.id)
     and not exists (select 1 from folder_person_perm p where p.link_id = l.id and p.account_id = a.id) then return 'removed'; end if;
  if l.file_id is not null and exists (select 1 from file_perm p where p.file_id = l.file_id and p.account_id = a.id and p.hidden) then return 'hidden'; end if;
  if l.folder_id is not null and exists (select 1 from folder_person_perm p where p.folder_id = l.folder_id and p.account_id = a.id
                                         and p.level is null and p.link_id is null) then return 'no access'; end if;
  return null;
end $$;

revoke all on function personal_domain(text) from public;
grant execute on function personal_domain(text) to vdr_app, vdr_worker;
