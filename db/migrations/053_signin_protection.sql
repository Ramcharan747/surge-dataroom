-- Sign-in protection and devices (Package Z, 23 Nov 2026, after Ram's change of the same day).
--
-- Sign-in stays an emailed code for everyone. What this adds:
--   * Wrong tries are counted two ways: per email address (wrong codes and code requests in a row) and per
--     device (wrong codes, and code requests for addresses that get no code, from one browser across any
--     addresses). The device is a signed, httponly cookie the API sets on first visit; only a keyed hash of
--     it reaches the database. A right code clears both counts.
--   * On the sixth try in a row by either count, the address is locked, the network address is banned and
--     the device is banned. A lock or ban stops new sign-ins only; nobody already signed in is cut off.
--     Lengths are in app_settings and Admins change them (email_lock_hours 0 means until an admin unlocks).
--     Every lock, ban, unlock and lift is in the audit log, and Admins can list and lift them.
--   * The network address of this machine (and loopback) is never banned: the API passes the addresses it
--     must never ban, and signin_failed refuses those whatever is passed.
--   * Each session gets an id (to sign out one device), the device it came from, and when its person last
--     typed a right emailed code (code_at), which risky actions check (a fresh code within 10 minutes).
--   * Devices seen per account, for the new-device email and the "more than 3 devices in a day" audit line.
--
-- Safe on the live database: new tables (empty), new nullable columns or columns with defaults on session
-- and app_settings, new functions, and replacements of my_sessions and end_my_other_sessions with the same
-- arguments. Existing sessions keep working (code_at is their creation time, so a risky action asks once).
set search_path = vdr, public;

-- ---------------------------------------------------------------- settings
alter table app_settings
  add column email_lock_hours int not null default 24 check (email_lock_hours between 0 and 720),   -- 0: until an admin unlocks it
  add column ip_ban_hours int not null default 24 check (ip_ban_hours between 1 and 720),
  add column device_ban_hours int not null default 24 check (device_ban_hours between 1 and 720);

-- ---------------------------------------------------------------- devices
create table device (
  id uuid primary key default gen_random_uuid(),
  key_hash bytea not null unique,            -- keyed hash of the cookie's id; the cookie itself is never stored
  user_agent text,
  first_seen timestamptz not null default now(),
  last_seen timestamptz not null default now(),
  last_ip inet,
  failures int not null default 0,           -- in a row, across any addresses; a right code clears it
  last_failure_at timestamptz
);

create table account_device (
  account_id uuid not null references account on delete cascade,
  device_id uuid not null references device on delete cascade,
  first_seen timestamptz not null default now(),
  last_seen timestamptz not null default now(),
  last_ip inet,
  primary key (account_id, device_id)
);

-- wrong codes and code requests in a row, per address (any address string, invited or not)
create table signin_count (
  email citext primary key,
  tries int not null default 0,
  last_at timestamptz not null default now()
);

create table signin_block (
  id bigserial primary key,
  kind text not null check (kind in ('email', 'ip', 'device')),
  email citext,
  ip inet,
  device_id uuid references device on delete cascade,
  reason text not null,
  created_at timestamptz not null default now(),
  ends_at timestamptz,                       -- null: until an admin unlocks it (email only)
  lifted_at timestamptz,
  lifted_by uuid references account,
  check ((kind = 'email') = (email is not null) and (kind = 'ip') = (ip is not null) and (kind = 'device') = (device_id is not null)),
  check (ends_at is not null or kind = 'email')
);
create index signin_block_live on signin_block (kind) where lifted_at is null;

alter table session
  add column id uuid not null default gen_random_uuid(),
  add column device_id uuid references device on delete set null,
  add column code_at timestamptz;
update session set code_at = created_at;
alter table session alter column code_at set default now();
create unique index session_id on session (id);

-- The API role reaches all of this only through the functions below.
alter table device enable row level security;
alter table account_device enable row level security;
alter table signin_count enable row level security;
alter table signin_block enable row level security;

-- ---------------------------------------------------------------- the rules
create function signin_live_block(p_email citext, p_ip inet, p_device uuid) returns boolean
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select exists (select 1 from signin_block b
                 where b.lifted_at is null and (b.ends_at is null or b.ends_at > now())
                   and ((b.kind = 'email' and b.email = p_email) or (b.kind = 'ip' and b.ip = p_ip) or (b.kind = 'device' and b.device_id = p_device)))
$$;

-- The device for a cookie's keyed hash, made the first time it is seen. Notes the browser and address.
create function signin_device(p_key bytea, p_agent text, p_ip inet) returns uuid
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare d uuid;
begin
  if p_key is null then return null; end if;
  insert into device (key_hash, user_agent, last_ip) values (p_key, left(p_agent, 300), p_ip)
    on conflict (key_hash) do update set last_seen = now(), last_ip = coalesce(excluded.last_ip, device.last_ip),
                                         user_agent = coalesce(excluded.user_agent, device.user_agent)
    returning id into d;
  return d;
end $$;

-- Is sign-in refused here? The same answer for every rule, so nobody learns which one.
create function signin_blocked(p_email citext, p_ip inet, p_key bytea) returns boolean
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select vdr.signin_live_block(p_email, p_ip, (select id from vdr.device where key_hash = p_key))
$$;

-- Lock, ban and ban, once. Emails go out from the API (it is told who to tell).
create function signin_lock(p_email citext, p_ip inet, p_device uuid, p_reason text, p_never_ban inet[])
  returns void language plpgsql security definer set search_path = vdr, pg_temp as $$
declare s app_settings;
begin
  select * into s from app_settings;
  if p_email is not null then delete from login_code where email = p_email; end if;     -- an outstanding code dies with the lock
  if p_email is not null and not exists (select 1 from signin_block where kind = 'email' and email = p_email and lifted_at is null and (ends_at is null or ends_at > now())) then
    insert into signin_block (kind, email, reason, ends_at)
      values ('email', p_email, p_reason, case when s.email_lock_hours = 0 then null else now() + make_interval(hours => s.email_lock_hours) end);
  end if;
  if p_ip is not null and not (p_ip <<= '127.0.0.0/8'::inet or p_ip = '::1'::inet or p_ip = any(coalesce(p_never_ban, '{}')))
     and not exists (select 1 from signin_block where kind = 'ip' and ip = p_ip and lifted_at is null and ends_at > now()) then
    insert into signin_block (kind, ip, reason, ends_at) values ('ip', p_ip, p_reason, now() + make_interval(hours => s.ip_ban_hours));
  end if;
  if p_device is not null and not exists (select 1 from signin_block where kind = 'device' and device_id = p_device and lifted_at is null and ends_at > now()) then
    insert into signin_block (kind, device_id, reason, ends_at) values ('device', p_device, p_reason, now() + make_interval(hours => s.device_ban_hours));
  end if;
  insert into audit (actor_id, action, detail)
    values ((select id from account where email = p_email), 'signin.locked',
            jsonb_build_object('email', p_email, 'ip', p_ip, 'device', p_device, 'reason', p_reason));
end $$;

-- A wrong try. p_kind: 'request' (a code was asked for an address), 'unknown' (asked for an address that gets
-- no code), 'wrong' (a wrong or expired code). Returns 'locked' when this try was the sixth in a row by
-- either count (and locks, bans and bans), else 'counted'. Counts older than a day start again.
create function signin_failed(p_email citext, p_ip inet, p_key bytea, p_agent text, p_kind text, p_never_ban inet[])
  returns text language plpgsql security definer set search_path = vdr, pg_temp as $$
declare d uuid; n_email int := 0; n_dev int := 0;
begin
  if p_kind not in ('request', 'unknown', 'wrong') then raise exception 'bad kind' using errcode = '22023'; end if;
  d := signin_device(p_key, p_agent, p_ip);
  if p_email is not null then
    insert into signin_count as sc (email, tries) values (p_email, 1)
      on conflict (email) do update set tries = case when sc.last_at < now() - interval '1 day' then 1 else sc.tries + 1 end, last_at = now()
      returning tries into n_email;
  end if;
  if d is not null and p_kind <> 'request' then
    update device set failures = case when last_failure_at < now() - interval '1 day' then 1 else failures + 1 end, last_failure_at = now()
      where id = d returning failures into n_dev;
  end if;
  if n_email > 5 or n_dev > 5 then
    perform signin_lock(p_email, p_ip, d, case when p_kind = 'wrong' then 'Six wrong codes in a row' else 'Six code requests in a row' end, p_never_ban);
    update signin_count set tries = 0 where email = p_email;
    update device set failures = 0 where id = d;
    return 'locked';
  end if;
  return 'counted';
end $$;

-- After a right code: the session gets its device and a fresh code time, both counts are cleared, the
-- device is noted for the account. Returns whether this browser is new for the account (and the account
-- had signed in before), and whether the account has now been active on more than 3 devices in a day
-- (the audit line, once a day, in each of the person's rooms and in Change history).
create function signin_done(p_token_hash bytea, p_key bytea, p_agent text, p_ip inet)
  returns table (account_id uuid, email citext, name text, new_device boolean, many_devices boolean)
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare acc account; d uuid; known boolean; before boolean; n int; many boolean := false;
begin
  select a.* into acc from session s join account a on a.id = s.account_id where s.token_hash = p_token_hash and s.revoked_at is null;
  if not found then return; end if;
  d := signin_device(p_key, p_agent, p_ip);
  update session set device_id = d, code_at = now() where token_hash = p_token_hash;
  delete from signin_count where signin_count.email = acc.email;
  if d is not null then
    update device set failures = 0 where id = d;
    before := exists (select 1 from account_device ad where ad.account_id = acc.id);
    known := exists (select 1 from account_device ad where ad.account_id = acc.id and ad.device_id = d);
    insert into account_device (account_id, device_id, last_ip) values (acc.id, d, p_ip)
      on conflict on constraint account_device_pkey do update set last_seen = now(), last_ip = excluded.last_ip;
    select count(*) into n from account_device ad where ad.account_id = acc.id and ad.last_seen > now() - interval '1 day';
    if n > 3 and not exists (select 1 from audit au where au.actor_id = acc.id and au.action = 'account.many_devices' and au.at > now() - interval '1 day') then
      many := true;
      insert into audit (actor_id, action, detail) values (acc.id, 'account.many_devices', jsonb_build_object('email', acc.email, 'devices', n));
      insert into audit (actor_id, room_id, action, detail)
        select distinct acc.id, g.room_id, 'account.many_devices', jsonb_build_object('email', acc.email, 'devices', n)
        from membership m join room_group g on g.id = m.group_id where m.account_id = acc.id and m.status <> 'removed';
    end if;
  else
    known := true; before := true;
  end if;
  return query select acc.id, acc.email, acc.name, (before and not known), many;
end $$;

-- ---------------------------------------------------------------- re-check for risky actions
-- Was a right emailed code typed in this session within the last p_minutes?
create function session_fresh(p_token_hash bytea, p_minutes int default 10) returns boolean
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select exists (select 1 from session s where s.token_hash = p_token_hash and s.account_id = vdr.me() and s.revoked_at is null
                   and s.code_at > now() - make_interval(mins => p_minutes))
$$;

-- The code itself is sent by auth_start(my_email(), ...), with the same limits as at sign-in.
create function my_email() returns citext language sql stable security definer set search_path = vdr, pg_temp as
  $$ select email from vdr.account where id = vdr.me() and status = 'active' $$;

-- The code for a re-check: checked like a sign-in code (the newest, five tries), and on success the
-- session's code time is now. Wrong tries count as at sign-in (the API calls signin_failed).
create function recheck_verify(p_hash bytea, p_token_hash bytea) returns boolean
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare lc login_code; e text := my_email();
begin
  if e is null then return false; end if;
  select * into lc from login_code where email = e and expires_at > now() order by created_at desc limit 1 for update;
  if not found or lc.attempts >= 5 then return false; end if;
  if lc.code_hash <> p_hash then
    update login_code set attempts = attempts + 1 where email = e and created_at = lc.created_at;
    return false;
  end if;
  delete from login_code where email = e;
  update session set code_at = now() where token_hash = p_token_hash and account_id = me() and revoked_at is null;
  perform log('account.rechecked', null, '{}');
  return true;
end $$;

-- ---------------------------------------------------------------- your devices
drop function my_sessions(bytea);
create function my_sessions(p_current bytea)
  returns table (id uuid, created_at timestamptz, last_seen_at timestamptz, ip inet, user_agent text, current boolean)
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select s.id, s.created_at, s.last_seen_at, s.ip, s.user_agent, s.token_hash = p_current
  from session s
  where s.account_id = vdr.me() and s.revoked_at is null and s.expires_at > now()
    and s.last_seen_at > now() - make_interval(mins => (select idle_minutes from app_settings))
  order by s.token_hash = p_current desc, s.last_seen_at desc
$$;

create function end_my_session(p_id uuid) returns boolean
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare ua text;
begin
  if me() is null then raise exception 'not allowed' using errcode = '42501'; end if;
  update session set revoked_at = now() where id = p_id and account_id = me() and revoked_at is null returning user_agent into ua;
  if not found then return false; end if;
  perform log('account.session_ended', null, jsonb_build_object('agent', left(ua, 120)));
  return true;
end $$;

-- Every session of the caller, this one too.
create function end_all_my_sessions() returns int
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare n int;
begin
  if me() is null then raise exception 'not allowed' using errcode = '42501'; end if;
  update session set revoked_at = now() where account_id = me() and revoked_at is null;
  get diagnostics n = row_count;
  perform log('account.signed_out_everywhere', null, jsonb_build_object('count', n));
  return n;
end $$;

-- ---------------------------------------------------------------- Admins: locks and bans
create function signin_blocks()
  returns table (id bigint, kind text, email citext, ip inet, device_agent text, device_ip inet, reason text, created_at timestamptz,
                 ends_at timestamptz, lifted_at timestamptz, lifted_by_name text, live boolean, account_name text)
  language plpgsql stable security definer set search_path = vdr, pg_temp as $$
begin
  if not is_staff() then raise exception 'not allowed' using errcode = '42501'; end if;
  return query
  select b.id, b.kind, b.email, b.ip, d.user_agent, d.last_ip, b.reason, b.created_at, b.ends_at, b.lifted_at, la.name,
         (b.lifted_at is null and (b.ends_at is null or b.ends_at > now())), ac.name
  from signin_block b left join device d on d.id = b.device_id left join account la on la.id = b.lifted_by
       left join account ac on ac.email = b.email
  where (b.lifted_at is null and (b.ends_at is null or b.ends_at > now())) or coalesce(b.lifted_at, b.ends_at) > now() - interval '30 days'
  order by (b.lifted_at is null and (b.ends_at is null or b.ends_at > now())) desc, b.created_at desc
  limit 300;
end $$;

-- Unlock an address or lift a ban. Returns the address to tell (an email lock of a real account), or null.
create function signin_lift(p_id bigint) returns table (kind text, email citext, ip inet, notify citext, name text)
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare b signin_block;
begin
  if not is_admin() then raise exception 'Only an admin can unlock sign-in' using errcode = '42501'; end if;
  update signin_block set lifted_at = now(), lifted_by = me() where signin_block.id = p_id and lifted_at is null returning * into b;
  if not found then raise exception 'That lock has already ended' using errcode = '22023'; end if;
  if b.kind = 'email' then delete from signin_count where signin_count.email = b.email; end if;
  if b.kind = 'device' then update device set failures = 0 where device.id = b.device_id; end if;
  perform log(case when b.kind = 'email' then 'signin.unlocked' else 'signin.lifted' end, null,
              jsonb_build_object('kind', b.kind, 'email', b.email, 'ip', b.ip, 'device', b.device_id));
  return query select b.kind, b.email, b.ip, (select a.email from account a where a.email = b.email and a.status = 'active'),
                      (select a.name from account a where a.email = b.email);
end $$;

-- Who to tell about a lock: the person (if invited) and every active Admin.
create function signin_lock_notify(p_email citext) returns table (email citext, name text, is_admin boolean, lock_hours int)
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select a.email, a.name, false, (select email_lock_hours from app_settings) from account a where a.email = p_email and a.status = 'active'
  union all
  select a.email, a.name, true, (select email_lock_hours from app_settings) from account a
  where a.is_staff and a.role = 'admin' and a.status = 'active' and a.email <> coalesce(p_email, '')
$$;

revoke all on function signin_live_block(citext, inet, uuid), signin_device(bytea, text, inet), signin_blocked(citext, inet, bytea),
  signin_lock(citext, inet, uuid, text, inet[]), signin_failed(citext, inet, bytea, text, text, inet[]),
  signin_done(bytea, bytea, text, inet), session_fresh(bytea, int), my_email(), recheck_verify(bytea, bytea),
  my_sessions(bytea), end_my_session(uuid), end_all_my_sessions(), signin_blocks(), signin_lift(bigint),
  signin_lock_notify(citext) from public;
grant execute on function signin_blocked(citext, inet, bytea), signin_failed(citext, inet, bytea, text, text, inet[]),
  signin_done(bytea, bytea, text, inet), session_fresh(bytea, int), my_email(), recheck_verify(bytea, bytea),
  my_sessions(bytea), end_my_session(uuid), end_all_my_sessions(), signin_blocks(), signin_lift(bigint),
  signin_lock_notify(citext) to vdr_app;
