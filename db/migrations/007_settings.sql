-- Settings, staff roles and per-room rules.
--
-- Staff now have a role. Admins manage the Surge team and the app-wide settings; Members run
-- rooms. The database enforces the split: the API role can no longer create, change or disable
-- a staff account directly, only through the functions below, and each of them checks that the
-- caller is an active Admin and writes to the audit log.
--
-- App-wide settings live in one row of app_settings. Bounds are CHECK constraints, so no API bug
-- can store an idle time of a day or a page rate of a million. Sign-in code expiry, session
-- length and the access-flag thresholds are read by the database functions themselves; the idle
-- time and the page rate are read by the API (cached for a few seconds) and passed in.
set search_path = vdr, public;

-- ---------------------------------------------------------------- staff roles
alter table account add column role text check (role in ('admin', 'member'));
update account set role = 'admin' where is_staff;                  -- everyone who was staff before keeps full rights
alter table account add constraint staff_has_role check (is_staff = (role is not null));

-- A staff row written without a role (the server's bootstrap script, older tests) gets the
-- smaller one. An outside person never carries a role.
create function account_role_fill() returns trigger language plpgsql as $$
begin
  new.role := case when new.is_staff then coalesce(new.role, 'member') end;
  return new;
end $$;
create trigger account_role_fill before insert or update on account for each row execute function account_role_fill();

create function is_admin() returns boolean language sql stable security definer set search_path = vdr, pg_temp as
  $$ select exists (select 1 from account where id = vdr.me() and is_staff and role = 'admin' and status = 'active') $$;
create function is_staff_account(a uuid) returns boolean language sql stable security definer set search_path = vdr, pg_temp as
  $$ select coalesce((select is_staff from account where id = a), false) $$;

-- Staff may read every account, and add or change outside people (that is how invitations
-- work). A staff row, or a row that would become one, is out of reach of the API role.
drop policy staff_all on account;
create policy staff_read on account for select using (is_staff());
create policy staff_add_outside on account for insert with check (is_staff() and not is_staff);
create policy staff_edit_outside on account for update using (is_staff() and not is_staff) with check (is_staff() and not is_staff);
create policy staff_drop_outside on account for delete using (is_staff() and not is_staff);

-- ---------------------------------------------------------------- app-wide settings
create function folders_ok(a text[]) returns boolean language sql immutable as $$
  select cardinality(a) between 1 and 40
     and coalesce((select bool_and(length(btrim(n)) between 1 and 120 and n = btrim(n)) from unnest(a) n), false)
     and (select count(distinct lower(n)) from unnest(a) n) = cardinality(a)
$$;

create table app_settings (
  id boolean primary key default true check (id),                 -- exactly one row
  idle_minutes int not null default 15 check (idle_minutes between 5 and 120),
  session_hours int not null default 12 check (session_hours between 1 and 24),
  code_minutes int not null default 10 check (code_minutes between 5 and 30),
  page_rate int not null default 40 check (page_rate between 10 and 200),
  flag_throttled int not null default 3 check (flag_throttled between 1 and 50),
  flag_unseen_pages int not null default 15 check (flag_unseen_pages between 3 and 500),
  flag_outside_viewer boolean not null default true,
  flag_shared_login boolean not null default true,                -- one visit from several addresses or browsers
  default_access_days int not null default 30 check (default_access_days between 1 and 730),
  deal_folders text[] not null default array['01 Financials', '02 Legal', '03 Commercial', '04 HR', '05 Operations', 'Seller uploads']
    check (folders_ok(deal_folders)),
  deal_upload_folder text default 'Seller uploads' check (deal_upload_folder is null or deal_upload_folder = any(deal_folders)),
  investor_folders text[] not null default array['Quarterly reports'] check (folders_ok(investor_folders)),
  investor_upload_folder text check (investor_upload_folder is null or investor_upload_folder = any(investor_folders)),
  default_terms text not null default
    E'Everything in this data room is confidential. Use it only to evaluate this transaction.\n'
    'Do not copy, forward, photograph or share any document or part of one with anyone outside your firm''s deal team.\n'
    'Every page you open is marked with your email address and a code that identifies your copy, visibly and invisibly.\n'
    'Surge keeps a record of which documents and pages you open, and when.\n'
    'Do not contact the company, its employees, customers or suppliers. All questions go through this data room or your Surge contact.\n'
    'Your access ends on the date shown, or earlier if Surge withdraws it.'
    check (length(btrim(default_terms)) between 20 and 20000),
  updated_at timestamptz,
  updated_by uuid references account
);
insert into app_settings default values;

alter table app_settings enable row level security;
create policy staff_read on app_settings for select using (is_staff());
create policy admin_edit on app_settings for update using (is_admin()) with check (is_admin());
grant select, update on app_settings to vdr_app;

-- Every change is stamped and written to the audit log with the old and new value.
create function app_settings_changed() returns trigger language plpgsql security definer set search_path = vdr, pg_temp as $$
declare changed jsonb;
begin
  new.id := true;
  new.updated_at := now();
  new.updated_by := vdr.me();
  select jsonb_object_agg(n.key, jsonb_build_object('from', o.value, 'to', n.value)) into changed
    from jsonb_each(to_jsonb(new) - 'updated_at' - 'updated_by') n join jsonb_each(to_jsonb(old)) o using (key)
   where n.value is distinct from o.value;
  if changed is not null then perform vdr.log('settings.changed', null, changed); end if;
  return new;
end $$;
create trigger app_settings_changed before update on app_settings for each row execute function app_settings_changed();

-- What the API needs before it knows who is asking (to check a session's idle time).
create function app_config() returns table (idle_minutes int, session_hours int, code_minutes int, page_rate int)
  language sql stable security definer set search_path = vdr, pg_temp as
  $$ select idle_minutes, session_hours, code_minutes, page_rate from app_settings $$;

-- Sign-in codes and sessions now last as long as the settings say.
create or replace function auth_start(p_email citext, p_hash bytea) returns boolean
  language plpgsql security definer set search_path = vdr, pg_temp as $$
begin
  delete from login_code where expires_at < now() - interval '1 hour';
  if not exists (select 1 from account where email = p_email and status = 'active') then return false; end if;
  if (select count(*) from login_code where email = p_email and created_at > now() - interval '15 minutes') >= 5 then
    return false;                                   -- at most five codes per address per quarter hour
  end if;
  insert into login_code (email, code_hash, expires_at)
    values (p_email, p_hash, now() + make_interval(mins => (select code_minutes from app_settings)));
  return true;
end $$;

create or replace function auth_verify(p_email citext, p_hash bytea, p_token_hash bytea, p_ip inet default null, p_agent text default null)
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
    values (p_token_hash, acc, now() + make_interval(hours => (select session_hours from app_settings)), p_ip, p_agent);
  insert into audit (actor_id, action, detail) values (acc, 'signin', jsonb_build_object('ip', p_ip));
  return acc;
end $$;

-- A session found idle or ended is closed for good, so raising the idle time later never
-- brings an abandoned session back.
create or replace function session_account(p_token_hash bytea, p_idle interval default '15 minutes') returns uuid
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare acc uuid;
begin
  update session s set last_seen_at = now()
   where s.token_hash = p_token_hash and s.revoked_at is null and s.expires_at > now()
     and s.last_seen_at > now() - p_idle
     and exists (select 1 from account a where a.id = s.account_id and a.status = 'active')
  returning s.account_id into acc;
  if acc is null then
    update session set revoked_at = now() where token_hash = p_token_hash and revoked_at is null;
  end if;
  return acc;
end $$;

-- Flags use the thresholds in the settings. Same rules as before, now adjustable.
create or replace function access_flags(r uuid, since interval default '30 days')
  returns table (session_id uuid, account_id uuid, name text, email citext, org text, file_id uuid, file text,
                 started_at timestamptz, pages_fetched int, seconds int, addresses int, browsers int,
                 not_from_viewer int, throttled int, reasons text[])
  language sql stable security definer set search_path = vdr, pg_temp as $$
  with s as (select * from app_settings),
  v as (
    select vs.id, vs.account_id, vs.file_id, vs.started_at,
           count(distinct pf.page_no) filter (where not pf.throttled)::int as pages_fetched,
           coalesce((select sum(pv.seconds) from page_view pv where pv.session_id = vs.id), 0)::int as seconds,
           count(distinct pf.ip)::int as addresses,
           count(distinct pf.agent)::int as browsers,
           count(*) filter (where not pf.from_viewer)::int as not_from_viewer,
           count(*) filter (where pf.throttled)::int as throttled
    from view_session vs join file f on f.id = vs.file_id join page_fetch pf on pf.session_id = vs.id
    where f.room_id = r and vs.started_at > now() - since
    group by vs.id
  ),
  w as (
    select v.*, array_remove(array[
             case when v.throttled >= s.flag_throttled then 'fetched pages faster than anyone reads' end,
             case when v.pages_fetched >= s.flag_unseen_pages and v.seconds = 0 and v.started_at < now() - interval '2 minutes'
                  then 'fetched many pages but none was on screen' end,
             case when s.flag_outside_viewer and v.not_from_viewer > 0 then 'pages fetched from outside the viewer' end,
             case when s.flag_shared_login and v.addresses > 1 then 'one visit used from several addresses' end,
             case when s.flag_shared_login and v.browsers > 1 then 'one visit used from several browsers' end
           ], null) as reasons
    from v, s
  )
  select w.id, a.id, a.name, a.email, o.name, f.id, f.name, w.started_at, w.pages_fetched, w.seconds,
         w.addresses, w.browsers, w.not_from_viewer, w.throttled, w.reasons
  from w join account a on a.id = w.account_id left join org o on o.id = a.org_id join file f on f.id = w.file_id
  where vdr.is_staff() and not a.is_staff and cardinality(w.reasons) > 0
  order by w.started_at desc
$$;

-- ---------------------------------------------------------------- the Surge team
create function staff_list()
  returns table (id uuid, name text, email citext, role text, status text, created_at timestamptz,
                 last_signin_at timestamptz, live_sessions int)
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select a.id, a.name, a.email, a.role, a.status, a.created_at,
         (select max(s.created_at) from session s where s.account_id = a.id),
         (select count(*)::int from session s where s.account_id = a.id and s.revoked_at is null and s.expires_at > now()
            and s.last_seen_at > now() - make_interval(mins => (select idle_minutes from app_settings)))
  from account a
  where a.is_staff and vdr.is_staff()
  order by a.status, lower(a.name)
$$;

create function staff_add(p_email citext, p_name text, p_role text) returns uuid
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare acc account; new_id uuid;
begin
  if not is_admin() then raise exception 'Only an admin can change the Surge team' using errcode = '42501'; end if;
  if p_role is null or p_role not in ('admin', 'member') then raise exception 'Role must be Admin or Member' using errcode = '22023'; end if;
  if length(btrim(coalesce(p_name, ''))) not between 1 and 120 then raise exception 'Enter a name' using errcode = '22023'; end if;
  select * into acc from account where email = p_email;
  if found and acc.is_staff then raise exception 'That person is already on the Surge team' using errcode = '22023'; end if;
  if found then
    raise exception 'That address belongs to an outside person in a room. Use their Surge address instead' using errcode = '22023';
  end if;
  insert into account (email, name, org_id, is_staff, role) values (p_email, btrim(p_name), my_org(), true, p_role) returning id into new_id;
  perform log('staff.added', null, jsonb_build_object('account', new_id, 'email', p_email, 'name', btrim(p_name), 'role', p_role));
  return new_id;
end $$;

create function staff_set_role(a uuid, p_role text) returns void
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare acc account;
begin
  if not is_admin() then raise exception 'Only an admin can change the Surge team' using errcode = '42501'; end if;
  if p_role is null or p_role not in ('admin', 'member') then raise exception 'Role must be Admin or Member' using errcode = '22023'; end if;
  select * into acc from account where id = a and is_staff for update;
  if not found then raise exception 'not allowed' using errcode = '42501'; end if;
  if a = me() then raise exception 'You cannot change your own role. Ask another admin' using errcode = '22023'; end if;
  if acc.role = p_role then return; end if;
  update account set role = p_role where id = a;
  perform log('staff.role_changed', null, jsonb_build_object('account', a, 'email', acc.email, 'from', acc.role, 'to', p_role));
end $$;

-- Disabling ends every session of that person at once; re-enabling does not bring them back.
create function staff_set_status(a uuid, p_status text) returns void
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare acc account; ended int;
begin
  if not is_admin() then raise exception 'Only an admin can change the Surge team' using errcode = '42501'; end if;
  if p_status is null or p_status not in ('active', 'disabled') then raise exception 'Status must be active or disabled' using errcode = '22023'; end if;
  select * into acc from account where id = a and is_staff for update;
  if not found then raise exception 'not allowed' using errcode = '42501'; end if;
  if a = me() then raise exception 'You cannot disable your own account. Ask another admin' using errcode = '22023'; end if;
  if acc.status = p_status then return; end if;
  update account set status = p_status where id = a;
  if p_status = 'disabled' then
    update session set revoked_at = now() where account_id = a and revoked_at is null;
    get diagnostics ended = row_count;
    delete from login_code where email = acc.email;
  end if;
  perform log(case when p_status = 'disabled' then 'staff.disabled' else 'staff.enabled' end, null,
              jsonb_build_object('account', a, 'email', acc.email, 'sessions_ended', coalesce(ended, 0)));
end $$;

-- ---------------------------------------------------------------- your own account
create function set_my_name(p_name text) returns void
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare old text;
begin
  if me() is null then raise exception 'not allowed' using errcode = '42501'; end if;
  if length(btrim(coalesce(p_name, ''))) not between 1 and 120 then raise exception 'Enter a name' using errcode = '22023'; end if;
  select name into old from account where id = me() and status = 'active';
  if old is distinct from btrim(p_name) then
    update account set name = btrim(p_name) where id = me();
    perform log('account.renamed', null, jsonb_build_object('from', old, 'to', btrim(p_name)));
  end if;
end $$;

create function my_sessions(p_current bytea)
  returns table (created_at timestamptz, last_seen_at timestamptz, ip inet, user_agent text, current boolean)
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select s.created_at, s.last_seen_at, s.ip, s.user_agent, s.token_hash = p_current
  from session s
  where s.account_id = vdr.me() and s.revoked_at is null and s.expires_at > now()
    and s.last_seen_at > now() - make_interval(mins => (select idle_minutes from app_settings))
  order by s.token_hash = p_current desc, s.last_seen_at desc
$$;

create function end_my_other_sessions(p_current bytea) returns int
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare n int;
begin
  if me() is null then raise exception 'not allowed' using errcode = '42501'; end if;
  update session set revoked_at = now() where account_id = me() and revoked_at is null and token_hash <> p_current;
  get diagnostics n = row_count;
  perform log('account.sessions_ended', null, jsonb_build_object('count', n));
  return n;
end $$;

-- ---------------------------------------------------------------- per-room rules
alter table room
  add column terms text check (terms is null or length(btrim(terms)) between 20 and 20000),   -- null: the app default
  add column qa_enabled boolean not null default true,          -- outside people may ask questions and reply
  add column qa_firm_shared boolean not null default true,      -- colleagues at one firm see each other's questions
  add column default_access_days int check (default_access_days between 1 and 730);   -- null: the app default
-- closed_at may now also be a date in the future: the room closes by itself then.

create function qa_open(r uuid) returns boolean language sql stable security definer set search_path = vdr, pg_temp as
  $$ select coalesce((select qa_enabled from room where id = r), false) $$;
create function qa_firm_shared(r uuid) returns boolean language sql stable security definer set search_path = vdr, pg_temp as
  $$ select coalesce((select qa_firm_shared from room where id = r), false) $$;

-- A room is closed from closed_at on. Closing cuts every outside person at once.
create or replace function my_groups() returns setof uuid language sql stable security definer set search_path = vdr, pg_temp as $$
  select m.group_id
  from membership m
  join room_group g on g.id = m.group_id
  join room r on r.id = g.room_id
  join account a on a.id = m.account_id
  where m.account_id = vdr.me()
    and a.status = 'active'
    and m.status = 'active'
    and coalesce(m.access_ends_at, g.access_ends_at) > now()
    and (not g.requires_terms or m.terms_accepted_at is not null)
    and (r.closed_at is null or r.closed_at > now())
$$;

-- Invitations now carry the terms the person is asked to accept: the room's own, else the default.
drop function my_invitations();
create function my_invitations()
  returns table (group_id uuid, group_name text, room_name text, requires_terms boolean, access_ends_at timestamptz, terms text)
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select g.id, g.name, r.name, g.requires_terms, coalesce(m.access_ends_at, g.access_ends_at),
         coalesce(r.terms, (select default_terms from app_settings))
  from membership m join room_group g on g.id = m.group_id join room r on r.id = g.room_id
  where m.account_id = vdr.me() and m.status in ('invited', 'active')
    and (r.closed_at is null or r.closed_at > now())
    and coalesce(m.access_ends_at, g.access_ends_at) > now()
    and (m.status = 'invited' or (g.requires_terms and m.terms_accepted_at is null))
$$;

-- Accepting records a fingerprint of the exact text accepted.
create or replace function accept_terms(g uuid) returns void language plpgsql security definer set search_path = vdr, pg_temp as $$
declare r uuid; t text;
begin
  select gr.room_id, coalesce(rm.terms, (select default_terms from app_settings)) into r, t
    from room_group gr join room rm on rm.id = gr.room_id where gr.id = g;
  update membership set terms_accepted_at = now(), status = 'active'
   where group_id = g and account_id = vdr.me() and status in ('invited', 'active') and terms_accepted_at is null;
  if found then perform vdr.log('terms.accepted', r, jsonb_build_object('group', g, 'terms_md5', md5(coalesce(t, '')))); end if;
end $$;

-- Q&A rules, in the database. With questions off, outside people can read what is there but
-- cannot ask or reply. With firm sharing off, a question an outside person asks is seen only
-- by them and Surge; a thread Surge itself starts with a firm still reaches the whole firm.
drop policy shared_thread on thread;
create policy shared_thread on thread for select using (
  in_room(room_id)
  and (file_id is null or exists (select 1 from file f where f.id = file_id))
  and (visibility = 'all'
       or (visibility = 'group' and vis_group_id in (select my_groups()))
       or (visibility = 'org' and vis_org_id = my_org()
           and (created_by = me() or qa_firm_shared(room_id) or is_staff_account(created_by)))));
drop policy ask on thread;
create policy ask on thread for insert with check (
  created_by = me() and visibility = 'org' and vis_org_id = my_org() and in_room(room_id) and qa_open(room_id)
  and (file_id is null or exists (select 1 from file f where f.id = file_id)));
drop policy add_comment on comment;
create policy add_comment on comment for insert with check (
  author_id = me() and exists (select 1 from thread t where t.id = thread_id and t.visibility = 'org'
                                                    and t.vis_org_id = my_org() and qa_open(t.room_id)));

-- ---------------------------------------------------------------- grants
revoke execute on function account_role_fill(), app_settings_changed() from public;
revoke execute on function is_admin(), is_staff_account(uuid), folders_ok(text[]), app_config(), staff_list(),
       staff_add(citext, text, text), staff_set_role(uuid, text), staff_set_status(uuid, text), set_my_name(text),
       my_sessions(bytea), end_my_other_sessions(bytea), qa_open(uuid), qa_firm_shared(uuid), my_invitations() from public;
grant execute on function is_admin(), is_staff_account(uuid), app_config(), staff_list(),
      staff_add(citext, text, text), staff_set_role(uuid, text), staff_set_status(uuid, text), set_my_name(text),
      my_sessions(bytea), end_my_other_sessions(bytea), qa_open(uuid), qa_firm_shared(uuid), my_invitations() to vdr_app;
grant execute on function folders_ok(text[]) to vdr_app;   -- used by a CHECK on a table the API updates
