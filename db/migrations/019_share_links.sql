set search_path = vdr, public;

-- Share links (13 Nov 2026, Ram: "share links for a file level ... for a single external person who
-- came through that link, same like Notion").
--
-- A link opens one file or one folder. Staff who may share that item make it: for "one person" (the
-- first person to finish sign-in through it claims it, and it then works for their email only) or for
-- "anyone with an email at {domain}". Coming through a link is an ordinary sign-in by emailed code,
-- then the room's terms; what the person gets is a person entry on that file (file_perm) or folder
-- (folder_person_perm) carrying the link's id, its level and its end date. So everything that already
-- decides access (file_level_core, folder_level_core, session_copy, the 15-second checks) applies
-- unchanged, and turning the link off or ending it removes or ends those entries at once.
--
-- The token is never stored: only its SHA-256. The API derives it from the link's id with a server key
-- (HMAC), so staff can copy a link again later while the database alone gives nobody a working link.

-- ---------------------------------------------------------------- tables
-- One group per room holds people who came through a link and were not in the room before. It starts
-- with no folder access, so a link never brings anything but its own file or folder.
alter table room_group add column for_links boolean not null default false;
create unique index room_group_for_links on room_group (room_id) where for_links;

create table share_link (
  id uuid primary key,                            -- chosen by the API: the token is derived from it
  room_id uuid not null references room on delete cascade,
  file_id uuid references file on delete cascade,
  folder_id uuid references folder on delete cascade,
  token_hash bytea not null unique,
  audience text not null check (audience in ('one', 'domain')),
  domain citext check (domain is null or domain ~ '^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*\.[a-z]{2,}$'),
  level text not null default 'view' check (level in ('view', 'edit')),
  ends_at timestamptz,
  source text not null default 'file_share' check (source in ('file_share', 'folder_share')),   -- which Share dialog made it
  created_by uuid not null references account,
  created_at timestamptz not null default now(),
  claimed_by uuid references account,             -- "one person": who it is locked to
  claimed_at timestamptz,
  off_at timestamptz,                             -- off: what it gave is taken away; turning it back on restores that
  off_by uuid references account,
  edited_by uuid references account,              -- the last change to its level, end date or domain, or turning it back on
  edited_at timestamptz,
  check (num_nonnulls(file_id, folder_id) = 1),
  check ((audience = 'domain') = (domain is not null)),
  check (audience = 'one' or claimed_by is null),
  check ((claimed_by is null) = (claimed_at is null)),
  check ((off_at is null) = (off_by is null)),
  check ((edited_by is null) = (edited_at is null))
);
create index share_link_file on share_link (file_id) where file_id is not null;
create index share_link_folder on share_link (folder_id) where folder_id is not null;

-- Who came through each link and when.
create table share_link_use (
  link_id uuid not null references share_link on delete cascade,
  account_id uuid not null references account on delete cascade,
  first_at timestamptz not null default now(),
  last_at timestamptz not null default now(),
  uses int not null default 1,
  granted boolean not null default false,         -- the link added an entry for them (false: they already had as much)
  removed_at timestamptz,                         -- staff removed that entry, or changed it, by hand: the link never gives it back
  primary key (link_id, account_id)
);

-- Link requests per network address, for the rate limit.
create table link_attempt (ip inet, at timestamptz not null default now());
create index link_attempt_ip on link_attempt (ip, at);

-- Entries a link made carry its id. Staff changing such an entry by hand clear it (dataroom/api.py),
-- which makes it an ordinary entry that outlives the link.
alter table file_perm add column link_id uuid references share_link on delete set null;
alter table folder_person_perm add column link_id uuid references share_link on delete set null;
create index file_perm_link on file_perm (link_id) where link_id is not null;
create index folder_person_perm_link on folder_person_perm (link_id) where link_id is not null;

-- ---------------------------------------------------------------- rules on the link itself
create function link_perm(l share_link) returns text language sql immutable as
  $$ select case when l.file_id is null then 'people.access' else 'files.share' end $$;

-- Making a link needs the same permission as sharing that item by hand; so does every later edit to
-- it (level, end date, domain, turning it back on), checked against the person editing. Either way a
-- link never gives more than the person who set it could share.
create function share_link_check() returns trigger language plpgsql security definer set search_path = vdr, pg_temp as $$
begin
  if tg_op = 'INSERT' then
    if new.file_id is not null and not exists (select 1 from file f where f.id = new.file_id and f.room_id = new.room_id and f.status <> 'removed') then
      raise exception 'That file is not in this room' using errcode = '22023';
    end if;
    if new.folder_id is not null and not exists (select 1 from folder f where f.id = new.folder_id and f.room_id = new.room_id and f.removed_at is null) then
      raise exception 'That folder is not in this room' using errcode = '22023';
    end if;
    if not (acct_can_room(new.created_by, new.room_id) and acct_can(new.created_by, link_perm(new))) then
      raise exception 'Your role cannot change who a file is shared with' using errcode = '42501';
    end if;
  elsif new.edited_at is distinct from old.edited_at then
    if not (acct_can_room(new.edited_by, new.room_id) and acct_can(new.edited_by, link_perm(new))) then
      raise exception 'Your role cannot change who a file is shared with' using errcode = '42501';
    end if;
  end if;
  if new.domain is not null and (tg_op = 'INSERT' or new.domain is distinct from old.domain)
     and exists (select 1 from account a join org o on o.id = a.org_id where a.is_staff and o.domain = new.domain) then
    raise exception 'A link for the Surge domain is not needed: add the person to the room under Surge team' using errcode = '22023';
  end if;
  return new;
end $$;
create trigger share_link_check before insert or update on share_link for each row execute function share_link_check();

-- Statements the API's role runs itself may change the level, the end date and (for a domain link) the
-- domain, and turn a link off or back on, always in their own name: edited_by/at and off_by are set
-- here, never taken from the statement. Not security definer, so current_user tells the API's
-- statements apart from link_redeem() locking a link to its claimer (the same pattern as 011's column
-- checks). Runs before share_link_check (triggers fire in name order), which checks the editor's rights.
create function share_link_change_check() returns trigger language plpgsql set search_path = vdr, pg_temp as $$
begin
  if current_user <> 'vdr_app' then return new; end if;
  if (new.id, new.room_id, new.file_id, new.folder_id, new.token_hash, new.audience, new.source, new.created_by, new.created_at,
      new.claimed_by, new.claimed_at)
     is distinct from (old.id, old.room_id, old.file_id, old.folder_id, old.token_hash, old.audience, old.source, old.created_by, old.created_at,
      old.claimed_by, old.claimed_at) then
    raise exception 'not allowed' using errcode = '42501';
  end if;
  if new.off_at is not null and old.off_at is null then              -- turning off: now, by me
    new.off_at := now(); new.off_by := me();
  elsif new.off_at is not null then
    new.off_at := old.off_at; new.off_by := old.off_by;
  else
    new.off_by := null;
  end if;
  new.edited_by := old.edited_by; new.edited_at := old.edited_at;
  if (new.level, new.domain, new.ends_at) is distinct from (old.level, old.domain, old.ends_at) or (old.off_at is not null and new.off_at is null) then
    new.edited_by := me(); new.edited_at := clock_timestamp();
  end if;
  return new;
end $$;
create trigger share_link_change_check before update on share_link for each row execute function share_link_change_check();

-- The creator, as every audit entry about a link names them.
create function link_audit(l share_link, extra jsonb) returns jsonb language sql stable security definer set search_path = vdr, pg_temp as $$
  select jsonb_build_object('link', l.id, 'file', l.file_id, 'folder', l.folder_id,
                            'name', coalesce((select name from file where id = l.file_id), (select name from folder where id = l.folder_id)),
                            'audience', l.audience, 'domain', l.domain, 'level', l.level, 'source', l.source,
                            'creator_id', l.created_by, 'creator', c.name, 'creator_email', c.email, 'created_at', l.created_at) || extra
  from account c where c.id = l.created_by
$$;

-- Logged by the database, so no way of making, changing, turning off or on a link escapes the audit log.
-- Turning off removes the entries the link made; turning back on puts back those staff did not remove
-- by hand meanwhile. A new level or end date moves theirs with it (entries staff changed by hand are
-- no longer the link's, so they stay as set); a new domain takes away what it gave people at the old one.
-- Pages stop or start at once.
create function share_link_after() returns trigger language plpgsql security definer set search_path = vdr, pg_temp as $$
declare n int := 0; k int := 0; ch jsonb := '{}'; who uuid := me();
begin
  if tg_op = 'INSERT' then
    perform log('link.created', new.room_id, link_audit(new, jsonb_build_object('ends_at', new.ends_at)));
    return null;
  end if;
  perform set_config('vdr.link_sys', new.id::text, true);         -- the link's own changes are not "by hand"
  if new.off_at is not null and old.off_at is null then
    delete from file_perm where link_id = new.id;
    get diagnostics n = row_count;
    delete from folder_person_perm where link_id = new.id;
    get diagnostics k = row_count;
    perform log('link.off', new.room_id, link_audit(new, jsonb_build_object('off_by_id', new.off_by,
      'off_by', (select name from account where id = new.off_by), 'people', n + k)));
  end if;
  if new.level is distinct from old.level then
    update file_perm set can_edit = new.level = 'edit' where link_id = new.id;
    get diagnostics n = row_count;
    update folder_person_perm set can_edit = new.level = 'edit' where link_id = new.id;
    get diagnostics k = row_count;
    ch := ch || jsonb_build_object('level', jsonb_build_object('from', old.level, 'to', new.level, 'people', n + k));
  end if;
  if new.ends_at is distinct from old.ends_at then
    update file_perm set ends_at = new.ends_at where link_id = new.id;
    update folder_person_perm set ends_at = new.ends_at where link_id = new.id;
    ch := ch || jsonb_build_object('ends_at', jsonb_build_object('from', old.ends_at, 'to', new.ends_at));
  end if;
  if new.domain is distinct from old.domain then
    delete from file_perm p using account a where p.link_id = new.id and a.id = p.account_id and lower(split_part(a.email, '@', 2)) <> new.domain;
    get diagnostics n = row_count;
    delete from folder_person_perm p using account a where p.link_id = new.id and a.id = p.account_id and lower(split_part(a.email, '@', 2)) <> new.domain;
    get diagnostics k = row_count;
    ch := ch || jsonb_build_object('domain', jsonb_build_object('from', old.domain, 'to', new.domain, 'people', n + k));
  end if;
  if ch <> '{}' then
    perform log('link.changed', new.room_id, link_audit(new, jsonb_build_object('changes', ch, 'changed_by_id', who,
      'changed_by', (select name from account where id = who), 'ends_at', new.ends_at, 'was', old.ends_at)));
  end if;
  if new.off_at is null and old.off_at is not null then
    if new.file_id is not null then
      insert into file_perm (file_id, account_id, level, can_edit, hidden, ends_at, created_by, link_id)
        select new.file_id, u.account_id, 'view', new.level = 'edit', false, new.ends_at, new.created_by, new.id
          from share_link_use u join account a on a.id = u.account_id
         where u.link_id = new.id and u.granted and u.removed_at is null
           and (new.domain is null or lower(split_part(a.email, '@', 2)) = new.domain)
        on conflict (file_id, account_id) where account_id is not null do nothing;   -- an entry staff set meanwhile wins
    else
      insert into folder_person_perm (folder_id, account_id, level, can_edit, set_by, ends_at, link_id)
        select new.folder_id, u.account_id, 'view', new.level = 'edit', new.created_by, new.ends_at, new.id
          from share_link_use u join account a on a.id = u.account_id
         where u.link_id = new.id and u.granted and u.removed_at is null
           and (new.domain is null or lower(split_part(a.email, '@', 2)) = new.domain)
        on conflict (folder_id, account_id) do nothing;
    end if;
    get diagnostics n = row_count;
    perform log('link.on', new.room_id, link_audit(new, jsonb_build_object('on_by_id', who,
      'on_by', (select name from account where id = who), 'people', n, 'was_off_by', (select name from account where id = old.off_by))));
  end if;
  perform set_config('vdr.link_sys', '', true);
  return null;
end $$;
create trigger share_link_after after insert or update on share_link for each row execute function share_link_after();

-- Staff removing what a link gave someone, or changing it by hand (the API clears link_id), is
-- remembered, so neither coming through the link again nor turning it back on gives it back.
create function link_entry_by_hand() returns trigger language plpgsql security definer set search_path = vdr, pg_temp as $$
begin
  if old.link_id is not null and old.account_id is not null
     and (tg_op = 'DELETE' or new.link_id is null)
     and coalesce(current_setting('vdr.link_sys', true), '') <> old.link_id::text then
    update share_link_use set removed_at = now() where link_id = old.link_id and account_id = old.account_id and removed_at is null;
  end if;
  return null;
end $$;
create trigger link_entry_by_hand after update or delete on file_perm for each row execute function link_entry_by_hand();
create trigger link_entry_by_hand after update or delete on folder_person_perm for each row execute function link_entry_by_hand();

alter table share_link enable row level security;
alter table share_link_use enable row level security;
alter table link_attempt enable row level security;
create policy staff_read on share_link for select using (can_room(room_id));
create policy staff_make on share_link for insert
  with check (created_by = me() and off_at is null and claimed_by is null
              and can_in_room(case when file_id is null then 'people.access' else 'files.share' end, room_id));
create policy staff_change on share_link for update using (can_in_room(case when file_id is null then 'people.access' else 'files.share' end, room_id))
  with check (can_in_room(case when file_id is null then 'people.access' else 'files.share' end, room_id));
create policy staff_read on share_link_use for select using (exists (select 1 from share_link l where l.id = link_id));
grant select, insert, update on share_link to vdr_app;          -- never deleted: a link that is off stays as history
grant select on share_link_use to vdr_app;

-- ---------------------------------------------------------------- is a link usable, and by whom
-- A link works while it is on, before its end date, while its creator may still share the item in
-- that room, and while the item is there (a file published, not past its own end date) and the room open.
create function link_live(l share_link) returns boolean language sql stable security definer set search_path = vdr, pg_temp as $$
  select l.off_at is null and (l.ends_at is null or l.ends_at > now())
     and acct_can_room(l.created_by, l.room_id) and acct_can(l.created_by, link_perm(l))
     and exists (select 1 from room r where r.id = l.room_id and (r.closed_at is null or r.closed_at > now()))
     and (l.file_id is null or exists (select 1 from file f left join file_setting s on s.file_id = f.id
                                       where f.id = l.file_id and f.status = 'published' and (s.access_ends_at is null or s.access_ends_at > now())))
     and (l.folder_id is null or exists (select 1 from folder f where f.id = l.folder_id and f.removed_at is null))
$$;

-- Why this address may not use the link, or null when it may. Only for the audit log; the person is
-- always shown the same neutral message.
create function link_refusal(l share_link, p_email citext) returns text language plpgsql stable security definer set search_path = vdr, pg_temp as $$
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
  -- staff took away what this link gave them: the link does not give it back
  if exists (select 1 from share_link_use u where u.link_id = l.id and u.account_id = a.id and u.granted and u.removed_at is not null)
     and not exists (select 1 from file_perm p where p.link_id = l.id and p.account_id = a.id)
     and not exists (select 1 from folder_person_perm p where p.link_id = l.id and p.account_id = a.id) then return 'removed'; end if;
  if l.file_id is not null and exists (select 1 from file_perm p where p.file_id = l.file_id and p.account_id = a.id and p.hidden) then return 'hidden'; end if;
  if l.folder_id is not null and exists (select 1 from folder_person_perm p where p.folder_id = l.folder_id and p.account_id = a.id
                                         and p.level is null and p.link_id is null) then return 'no access'; end if;
  return null;
end $$;

-- Give one person what the link gives (refusal already checked, link row locked). Never more: someone
-- not yet in the room joins the room's link group, which has no folder access; someone who already
-- has at least the link's level on the item gets no entry, so a link never lowers what they had;
-- an entry staff set by hand on the item is left as it is.
create function link_redeem(l share_link, acc uuid) returns void language plpgsql security definer set search_path = vdr, pg_temp as $$
declare g uuid; gname text; grps uuid[]; have access_level; have_edit boolean; enough boolean; manual boolean; given boolean := false;
        first boolean; days int; a account;
begin
  select * into a from account where id = acc;
  if not exists (select 1 from membership m join room_group rg on rg.id = m.group_id
                 where rg.room_id = l.room_id and m.account_id = acc and m.status in ('invited', 'active')) then
    select id into g from room_group where room_id = l.room_id and for_links;
    if g is null then
      select coalesce(r.default_access_days, s.default_access_days) into days from room r, app_settings s where r.id = l.room_id;
      gname := 'Shared by link';
      if exists (select 1 from room_group where room_id = l.room_id and name = gname) then gname := 'Shared by link (people)'; end if;
      insert into room_group (room_id, name, access_ends_at, requires_terms, for_links)
        values (l.room_id, gname, now() + make_interval(days => days), true, true) returning id into g;
    end if;
    insert into membership (group_id, account_id, invited_by) values (g, acc, l.created_by)
      on conflict (group_id, account_id) do update set status = 'invited', terms_accepted_at = null where membership.status = 'removed';
  end if;
  select coalesce(array_agg(m.group_id), '{}') into grps from membership m join room_group rg on rg.id = m.group_id
   where rg.room_id = l.room_id and m.account_id = acc and m.status in ('invited', 'active');

  if l.file_id is not null then
    -- what they have without any entry this link made
    have := file_level_core(l.file_id, acc, grps);
    have_edit := file_edit_core(l.file_id, acc, grps);
    if exists (select 1 from file_perm p where p.file_id = l.file_id and p.account_id = acc and p.link_id = l.id) then
      given := true;
    else
      enough := have >= 'view' and (l.level = 'view' or have_edit);
      manual := exists (select 1 from file_perm p where p.file_id = l.file_id and p.account_id = acc and p.link_id is null);
      if not coalesce(enough, false) and not manual then
        insert into file_perm (file_id, account_id, level, can_edit, hidden, ends_at, created_by, link_id)
          values (l.file_id, acc, 'view', l.level = 'edit', false, l.ends_at, l.created_by, l.id)
          on conflict (file_id, account_id) where account_id is not null
          do update set level = 'view', can_edit = excluded.can_edit, hidden = false, ends_at = excluded.ends_at, link_id = excluded.link_id;
        given := true;
      end if;
    end if;
  else
    have := folder_level_core(l.folder_id, acc, grps);
    have_edit := folder_edit_core(l.folder_id, acc, grps);
    if exists (select 1 from folder_person_perm p where p.folder_id = l.folder_id and p.account_id = acc and p.link_id = l.id) then
      given := true;
    else
      enough := have >= 'view' and (l.level = 'view' or have_edit);
      manual := exists (select 1 from folder_person_perm p where p.folder_id = l.folder_id and p.account_id = acc and p.link_id is null);
      if not coalesce(enough, false) and not manual then
        insert into folder_person_perm (folder_id, account_id, level, can_edit, set_by, ends_at, link_id)
          values (l.folder_id, acc, 'view', l.level = 'edit', l.created_by, l.ends_at, l.id)
          on conflict (folder_id, account_id) do update set level = 'view', can_edit = excluded.can_edit, set_by = excluded.set_by,
                                                            set_at = now(), ends_at = excluded.ends_at, link_id = excluded.link_id;
        given := true;
      end if;
    end if;
  end if;

  first := not exists (select 1 from share_link_use where link_id = l.id and account_id = acc);
  insert into share_link_use (link_id, account_id, granted) values (l.id, acc, given)
    on conflict (link_id, account_id) do update set last_at = now(), uses = share_link_use.uses + 1,
                                                    granted = share_link_use.granted or excluded.granted;
  if l.audience = 'one' and l.claimed_by is null then
    update share_link set claimed_by = acc, claimed_at = now() where id = l.id;
  end if;
  insert into audit (actor_id, room_id, action, detail)
    values (acc, l.room_id, case when first then 'link.claimed' else 'link.used' end,
            link_audit(l, jsonb_build_object('email', a.email, 'person', a.name, 'granted', given,
                                             'locked', l.audience = 'one')));
end $$;

create function link_refused(l share_link, acc uuid, p_email citext, why text) returns void language sql security definer set search_path = vdr, pg_temp as $$
  insert into vdr.audit (actor_id, room_id, action, detail)
  values (acc, l.room_id, 'link.refused', vdr.link_audit(l, jsonb_build_object('email', p_email, 'reason', why)))
$$;

-- ---------------------------------------------------------------- the doors the API uses
-- At most 30 link requests per network address in 15 minutes.
create function link_attempt_ok(p_ip inet) returns boolean language plpgsql security definer set search_path = vdr, pg_temp as $$
begin
  delete from link_attempt where at < now() - interval '1 hour';
  if (select count(*) from link_attempt where ip is not distinct from p_ip and at > now() - interval '15 minutes') >= 30 then
    return false;
  end if;
  insert into link_attempt (ip) values (p_ip);
  return true;
end $$;

-- Is there a usable link with this token? Yes or no only: nothing about the item, room or audience.
create function link_peek(p_token bytea) returns boolean language sql stable security definer set search_path = vdr, pg_temp as
  $$ select coalesce((select vdr.link_live(l) from vdr.share_link l where l.token_hash = p_token), false) $$;

-- Step one of coming through a link: the address may use it, so a sign-in code is stored (same limit
-- as auth_start: five per address per quarter hour). The account need not exist yet.
-- Answers 'ok', 'refused' or 'limited'.
create function link_start(p_token bytea, p_email citext, p_code_hash bytea) returns text
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare l share_link; why text;
begin
  select * into l from share_link where token_hash = p_token;
  if not found then return 'refused'; end if;
  why := link_refusal(l, p_email);
  if why is not null then
    perform link_refused(l, (select id from account where email = p_email), p_email, why);
    return 'refused';
  end if;
  delete from login_code where expires_at < now() - interval '1 hour';
  if (select count(*) from login_code where email = p_email and created_at > now() - interval '15 minutes') >= 5 then return 'limited'; end if;
  insert into login_code (email, code_hash, expires_at)
    values (p_email, p_code_hash, now() + make_interval(mins => (select code_minutes from app_settings)));
  return 'ok';
end $$;

-- Step two: the code. On success, makes the account for a first-time outside person, starts the
-- session and gives what the link gives, all in one go. Answers status 'ok', 'code' (wrong or
-- expired) or 'refused'.
create function link_verify(p_token bytea, p_email citext, p_code_hash bytea, p_session bytea, p_name text, p_org text,
                            p_ip inet default null, p_agent text default null)
  returns table (status text, account_id uuid, room_id uuid, file_id uuid, folder_id uuid)
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare l share_link; lc login_code; why text; acc uuid; o uuid;
begin
  select * into l from share_link s where s.token_hash = p_token for update;      -- two people at once: one claims, one is refused
  if not found then return query select 'refused', null::uuid, null::uuid, null::uuid, null::uuid; return; end if;
  select * into lc from login_code c where c.email = p_email and c.expires_at > now() order by c.created_at desc limit 1 for update;
  if not found or lc.attempts >= 5 then return query select 'code', null::uuid, null::uuid, null::uuid, null::uuid; return; end if;
  if lc.code_hash <> p_code_hash then
    update login_code c set attempts = attempts + 1 where c.email = p_email and c.created_at = lc.created_at;
    return query select 'code', null::uuid, null::uuid, null::uuid, null::uuid; return;
  end if;
  delete from login_code c where c.email = p_email;
  why := link_refusal(l, p_email);
  if why is not null then
    perform link_refused(l, (select a.id from account a where a.email = p_email), p_email, why);
    return query select 'refused', null::uuid, null::uuid, null::uuid, null::uuid; return;
  end if;
  select a.id into acc from account a where a.email = p_email;
  if acc is null then                                -- a first-time outside person: their firm and account
    insert into org (name, domain) values (p_org, split_part(p_email, '@', 2)) on conflict (domain) do nothing;
    select x.id into o from org x where x.domain = split_part(p_email, '@', 2);
    insert into account (email, name, org_id) values (p_email, p_name, o) returning id into acc;
  end if;
  insert into session (token_hash, account_id, expires_at, ip, user_agent)
    values (p_session, acc, now() + make_interval(hours => (select session_hours from app_settings)), p_ip, p_agent);
  insert into audit (actor_id, action, detail) values (acc, 'signin', jsonb_build_object('ip', p_ip, 'link', l.id));
  perform link_redeem(l, acc);
  return query select 'ok', acc, l.room_id, l.file_id, l.folder_id;
end $$;

-- Someone already signed in opens a link. Answers status 'ok', 'staff' or 'refused'.
create function link_claim(p_token bytea) returns table (status text, room_id uuid, file_id uuid, folder_id uuid)
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare l share_link; why text; em account.email%type;
begin
  if vdr.me() is null then return query select 'refused', null::uuid, null::uuid, null::uuid; return; end if;
  if vdr.is_staff() then return query select 'staff', null::uuid, null::uuid, null::uuid; return; end if;
  select * into l from share_link s where s.token_hash = p_token for update;
  if not found then return query select 'refused', null::uuid, null::uuid, null::uuid; return; end if;
  select email into em from account where id = vdr.me() and account.status = 'active';
  why := case when em is null then 'account disabled' else link_refusal(l, em) end;
  if why is not null then
    perform link_refused(l, vdr.me(), em, why);
    return query select 'refused', null::uuid, null::uuid, null::uuid; return;
  end if;
  perform link_redeem(l, vdr.me());
  return query select 'ok', l.room_id, l.file_id, l.folder_id;
end $$;

-- Is this link usable now (for the Share dialog). Staff of that room only.
create function link_works(p_link uuid) returns boolean language sql stable security definer set search_path = vdr, pg_temp as
  $$ select coalesce((select vdr.link_live(l) from vdr.share_link l where l.id = p_link and vdr.can_room(l.room_id)), false) $$;

-- ---------------------------------------------------------------- grants
revoke execute on function link_perm(share_link), share_link_check(), share_link_change_check(), link_entry_by_hand(), link_audit(share_link, jsonb), share_link_after(), link_live(share_link),
       link_refusal(share_link, citext), link_redeem(share_link, uuid), link_refused(share_link, uuid, citext, text) from public;
revoke execute on function link_attempt_ok(inet), link_peek(bytea), link_start(bytea, citext, bytea),
       link_verify(bytea, citext, bytea, bytea, text, text, inet, text), link_claim(bytea), link_works(uuid) from public;
grant execute on function link_attempt_ok(inet), link_peek(bytea), link_start(bytea, citext, bytea),
      link_verify(bytea, citext, bytea, bytea, text, text, inet, text), link_claim(bytea), link_works(uuid) to vdr_app;
