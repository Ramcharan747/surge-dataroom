-- Due-diligence request lists (13 Nov 2026), modelled on DealRoom, Datasite, Papermark and ShareFile
-- (research: ~/Work/surge-dataroom-briefs/requests-research.md).
--
-- A bidder's team sends a list of document requests ("Last 3 years audited financials"). Surge staff
-- work through it and answer each request by linking files in the room. There is one list per bidder
-- firm in a room; one bidder's list is never visible to another bidder.
--
--   Section 3 "Financial" (optional Subsection "Audit")
--     3.12  Audited accounts FY2023 to FY2025      High, Mandatory, due 20 Nov, owner Mo, 2 files
--
-- Status: Open, In progress, Submitted (Surge has answered, waiting for the bidder), Completed (the
-- bidder accepted, or staff closed it), Not applicable (always with a reason). The bidder's people can
-- Accept a Submitted request (to Completed) or Reopen it with a comment (back to Open). Reopening is a
-- logged change, not a status of its own, so "open work" is one filter.
--
-- Numbers are section number dot item number (3.12), given in the order requests are added or
-- imported, and never reused: sections are never deleted, and each section counts its own items.
--
-- Requests sit beside the Q&A threads (thread, comment), not inside them. A thread's visibility, the
-- Q&A switches (qa_enabled, can_ask, sees_firm, each file's own switch) and the Questions inbox all
-- mean something else; folding requests into them would make every one of those rules carry an
-- exception. See DECISIONS, "Request lists".
--
-- Who sees what, enforced here:
--   * staff: every list in rooms they work in (can_room); changes need requests.manage there.
--   * outside people: only their own firm's list in a room they are in (in_room, my_org), never another
--     firm's, never Surge's internal notes, owners or "same as" links.
--   * a linked file is listed to an outside person only if the file rules already let them see it;
--     nothing in the access rules reads dd_request_file, so a link never grants access.
--   * outside people add requests to their own firm's list only when the room allows it
--     (room.outside_requests, off by default), and only as Open with no owner.
--   * outside people change a request only through dd_request_respond(): Accept or Reopen, Submitted only.
-- Every change is written to the audit log in the same transaction.
set search_path = vdr, public;

-- ---------------------------------------------------------------- the permission
-- "Manage requests" sits after questions.answer, as the Roles screen lists it. Deal lead and Member get
-- it on deploy (as does Admin's row, which allows everything anyway); Read only and custom roles do not.
create or replace function grantable_perms() returns text[] language sql immutable as $$
  select array['rooms.create', 'rooms.settings',
               'files.upload', 'files.create', 'files.publish', 'files.delete', 'files.redact', 'files.edit', 'files.share',
               'people.invite', 'people.access', 'share.edit',
               'questions.answer', 'requests.manage',
               'oversight.activity', 'oversight.trace']
$$;
update staff_role r set perms = array(select g.p from unnest(grantable_perms()) with ordinality g(p, n)
                                      where g.p = any(r.perms) or g.p = 'requests.manage' order by g.n)
 where r.id in ('admin', 'deal_lead', 'member') and not 'requests.manage' = any(r.perms);

-- ---------------------------------------------------------------- the room setting
alter table room add column outside_requests boolean not null default false;   -- outside people can add requests to their firm's list

-- Only someone who may change the room's settings may change this one. Its own trigger, so 011's
-- room_change_check (which other branches may redefine) is left as it is (as 022 did).
create function room_requests_check() returns trigger language plpgsql set search_path = vdr, pg_temp as $$
begin
  if current_user = 'vdr_app' and new.outside_requests is distinct from old.outside_requests
     and not can_in_room('rooms.settings', old.id) then
    raise exception 'Your role cannot change room settings' using errcode = '42501';
  end if;
  return new;
end $$;
create trigger room_requests_check before update on room for each row execute function room_requests_check();

create function room_outside_requests(r uuid) returns boolean language sql stable security definer set search_path = vdr, pg_temp as
  $$ select coalesce((select outside_requests from vdr.room where id = r), false) $$;

-- Whether a firm has (or had) people in a room: a list can only be kept for such a firm.
create function room_has_org(r uuid, o uuid) returns boolean language sql stable security definer set search_path = vdr, pg_temp as $$
  select exists (select 1 from vdr.membership m join vdr.room_group g on g.id = m.group_id join vdr.account a on a.id = m.account_id
                 where g.room_id = r and a.org_id = o and not a.is_staff and m.status <> 'removed')
$$;

-- ---------------------------------------------------------------- sections
-- The first level of a list. Never deleted (an empty one is simply not shown), so its number is never
-- reused. Made only through dd_section_for(), which finds one by name or adds it at the end.
create table dd_section (
  id uuid primary key default gen_random_uuid(),
  room_id uuid not null references room on delete cascade,
  org_id uuid not null references org,
  no int not null check (no >= 1),
  name text not null check (length(name) between 1 and 80 and name = btrim(name)),
  next_item int not null default 1,                         -- the next item number in this section
  created_at timestamptz not null default now(),
  unique (room_id, org_id, no)
);
create unique index dd_section_name on dd_section (room_id, org_id, lower(name));

-- ---------------------------------------------------------------- requests
create table dd_request (
  id uuid primary key default gen_random_uuid(),
  room_id uuid not null references room on delete cascade,
  org_id uuid not null references org,                     -- the bidder firm whose list this is
  section_id uuid not null references dd_section,
  item_no int not null,                                    -- with the section's number: 3.12
  subsection text check (subsection is null or length(subsection) between 1 and 80),
  ref text check (ref is null or length(ref) between 1 and 40),        -- the bidder's own number, kept as sent
  title text not null check (length(btrim(title)) between 1 and 500),
  detail text check (detail is null or length(detail) <= 10000),
  priority text not null default 'normal' check (priority in ('high', 'normal', 'low')),
  mandatory boolean not null default false,
  status text not null default 'open' check (status in ('open', 'in_progress', 'submitted', 'completed', 'na')),
  na_reason text check (na_reason is null or length(na_reason) <= 1000),
  owner_id uuid references account,                        -- the Surge person who owns the answer; never sent outside Surge
  due_on date,
  source text not null default 'staff' check (source in ('staff', 'import', 'outside')),
  created_by uuid not null references account,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  status_at timestamptz not null default now(),            -- when the status last changed
  submitted_at timestamptz,                                -- when Surge last answered it
  completed_at timestamptz,
  reopened int not null default 0,                         -- how many times it went back to Open after an answer
  unique (section_id, item_no),
  check (status <> 'na' or length(btrim(coalesce(na_reason, ''))) > 0)      -- Not applicable always says why
);
create index dd_request_room on dd_request (room_id, org_id);
create index dd_request_owner on dd_request (owner_id) where owner_id is not null;
create index dd_request_title_trgm on dd_request using gin (title gin_trgm_ops);    -- "similar earlier requests"

create function dd_request_room(q uuid) returns uuid language sql stable security definer set search_path = vdr, pg_temp as
  $$ select room_id from vdr.dd_request where id = q $$;

-- Find a section of a firm's list by name (any case), or add it at the end. For staff who manage
-- requests in the room, and for that firm's own people when the room lets them add requests.
create function dd_section_for(r uuid, o uuid, p_name text) returns uuid language plpgsql security definer set search_path = vdr, pg_temp as $$
declare nm text := btrim(regexp_replace(coalesce(p_name, ''), '\s+', ' ', 'g')); s uuid;
begin
  if nm = '' then nm := 'General'; end if;
  nm := left(nm, 80);
  if not (can_in_room('requests.manage', r)
          or (not is_staff() and o = my_org() and in_room(r) and room_outside_requests(r))) then
    raise exception 'Your role cannot manage requests' using errcode = '42501';
  end if;
  if not room_has_org(r, o) then
    raise exception 'That firm has nobody in this room' using errcode = '22023';
  end if;
  perform pg_advisory_xact_lock(hashtext('vdr.dd_section'), hashtext(r::text || o::text));
  select id into s from dd_section where room_id = r and org_id = o and lower(name) = lower(nm);
  if s is null then
    insert into dd_section (room_id, org_id, no, name)
      values (r, o, coalesce((select max(no) from dd_section where room_id = r and org_id = o), 0) + 1, nm) returning id into s;
  end if;
  return s;
end $$;

-- Numbering, timestamps and the rules for each kind of writer. Security definer so the item number
-- is taken from the section whoever is adding.
create function dd_request_write() returns trigger language plpgsql security definer set search_path = vdr, pg_temp as $$
declare sec record;
begin
  if tg_op = 'UPDATE' and (new.id <> old.id or new.room_id <> old.room_id or new.org_id <> old.org_id
       or new.created_by <> old.created_by or new.created_at <> old.created_at or new.source <> old.source) then
    raise exception 'not allowed' using errcode = '42501';
  end if;
  if tg_op = 'INSERT' or new.section_id <> old.section_id then
    select * into sec from dd_section where id = new.section_id for update;
    if not found or sec.room_id <> new.room_id or sec.org_id <> new.org_id then
      raise exception 'That section is not in this list' using errcode = '22023';
    end if;
    new.item_no := sec.next_item;                            -- a moved request gets the next number there; its old one is retired
    update dd_section set next_item = next_item + 1 where id = sec.id;
  elsif new.item_no <> old.item_no then
    raise exception 'not allowed' using errcode = '42501';
  end if;
  if tg_op = 'INSERT' then
    if not room_has_org(new.room_id, new.org_id) then
      raise exception 'That firm has nobody in this room' using errcode = '22023';
    end if;
    if session_user = 'vdr_app' and not is_staff() then        -- an outside person adds to their own firm's list: Open, no owner
      new.status := 'open'; new.owner_id := null; new.source := 'outside';
    end if;
    new.created_at := now(); new.updated_at := now(); new.status_at := now(); new.reopened := 0;
    new.submitted_at := case when new.status in ('submitted', 'completed') then now() end;
    new.completed_at := case when new.status = 'completed' then now() end;
  else
    new.updated_at := now();                               -- the timestamps and the reopen count are this trigger's alone
    new.submitted_at := old.submitted_at; new.completed_at := old.completed_at; new.status_at := old.status_at; new.reopened := old.reopened;
    if new.status <> old.status then
      new.status_at := now();
      if new.status = 'submitted' then new.submitted_at := now(); end if;
      if new.status = 'completed' then new.completed_at := now(); else new.completed_at := null; end if;
      if new.status = 'open' and old.status in ('submitted', 'completed', 'na') then new.reopened := old.reopened + 1; end if;
    end if;
  end if;
  if new.status <> 'na' then new.na_reason := null; end if;
  new.title := btrim(new.title);
  new.subsection := nullif(btrim(new.subsection), '');
  new.ref := nullif(btrim(new.ref), '');
  if new.owner_id is not null and new.owner_id is distinct from (case when tg_op = 'UPDATE' then old.owner_id end)
     and not (acct_can(new.owner_id, 'requests.manage') and acct_can_room(new.owner_id, new.room_id)) then
    raise exception 'That person cannot manage requests in this room' using errcode = '22023';
  end if;
  return new;
end $$;
create trigger dd_request_write before insert or update on dd_request for each row execute function dd_request_write();

-- ---------------------------------------------------------------- files that answer a request
create table dd_request_file (
  request_id uuid not null references dd_request on delete cascade,
  file_id uuid not null references file on delete cascade,
  linked_by uuid not null references account,
  linked_at timestamptz not null default now(),
  primary key (request_id, file_id)
);
create index dd_request_file_file on dd_request_file (file_id);

create function dd_request_file_check() returns trigger language plpgsql security definer set search_path = vdr, pg_temp as $$
begin
  if not exists (select 1 from file f join dd_request q on q.room_id = f.room_id
                 where f.id = new.file_id and q.id = new.request_id and f.status not in ('removed', 'blocked')) then
    raise exception 'That file is not in this request''s room' using errcode = '22023';
  end if;
  return new;
end $$;
create trigger dd_request_file_check before insert or update on dd_request_file for each row execute function dd_request_file_check();

-- ---------------------------------------------------------------- "same as" on other bidders' lists (staff only)
-- Requests that ask for the same thing on different bidders' lists share a twin key. Answering one
-- offers to answer the others with the same files. A separate table so no outside policy reaches it.
create table dd_request_twin (
  request_id uuid primary key references dd_request on delete cascade,
  twin uuid not null,
  linked_by uuid not null references account,
  linked_at timestamptz not null default now()
);
create index dd_request_twin_key on dd_request_twin (twin);

-- ---------------------------------------------------------------- the conversation on a request
create table dd_request_comment (
  id uuid primary key default gen_random_uuid(),
  request_id uuid not null references dd_request on delete cascade,
  author_id uuid not null references account,
  body text not null check (length(btrim(body)) between 1 and 10000),
  internal boolean not null default false,                 -- a Surge-only note; never reaches the firm
  created_at timestamptz not null default now(),
  author_name text,                                        -- kept with the comment, as comment.author_name (003): outside
  author_org text,                                         -- people cannot read Surge's account rows
  author_staff boolean
);
create index dd_request_comment_req on dd_request_comment (request_id, created_at);

create function dd_request_comment_check() returns trigger language plpgsql security definer set search_path = vdr, pg_temp as $$
begin
  new.created_at := now();
  if new.internal and not is_staff_account(new.author_id) then
    raise exception 'not allowed' using errcode = '42501';
  end if;
  select a.name, o.name, a.is_staff into new.author_name, new.author_org, new.author_staff
    from account a join org o on o.id = a.org_id where a.id = new.author_id;
  return new;
end $$;
create trigger dd_request_comment_check before insert on dd_request_comment for each row execute function dd_request_comment_check();

-- How far each person has read each request's conversation (as thread_read, 006).
create table dd_request_read (
  request_id uuid not null references dd_request on delete cascade,
  account_id uuid not null references account on delete cascade,
  read_at timestamptz not null default now(),
  primary key (account_id, request_id)
);

-- ---------------------------------------------------------------- row-level security
alter table dd_section enable row level security;
alter table dd_request enable row level security;
alter table dd_request_file enable row level security;
alter table dd_request_twin enable row level security;
alter table dd_request_comment enable row level security;
alter table dd_request_read enable row level security;

create policy staff_read on dd_section for select using (can_room(room_id));
create policy firm_read on dd_section for select using (org_id = my_org() and in_room(room_id));

create policy staff_read on dd_request for select using (can_room(room_id));
create policy staff_add on dd_request for insert with check (can_in_room('requests.manage', room_id) and created_by = me());
create policy staff_change on dd_request for update using (can_in_room('requests.manage', room_id))
  with check (can_in_room('requests.manage', room_id));
create policy staff_drop on dd_request for delete using (can_in_room('requests.manage', room_id));
create policy firm_read on dd_request for select using (org_id = my_org() and in_room(room_id));
create policy firm_add on dd_request for insert with check (
  created_by = me() and org_id = my_org() and in_room(room_id) and room_outside_requests(room_id) and not is_staff());

create policy staff_read on dd_request_file for select using (can_room(dd_request_room(request_id)));
create policy staff_write on dd_request_file for all using (can_in_room('requests.manage', dd_request_room(request_id)))
  with check (can_in_room('requests.manage', dd_request_room(request_id)) and linked_by = me());
-- Outside: the request must be one they can see, and the file one the file rules already show them
-- (both subqueries run under those tables' own policies).
create policy firm_read on dd_request_file for select using (
  not is_staff()
  and exists (select 1 from dd_request q where q.id = request_id)
  and exists (select 1 from file f where f.id = file_id));

create policy staff_read on dd_request_twin for select using (can_room(dd_request_room(request_id)));
create policy staff_write on dd_request_twin for all using (can_in_room('requests.manage', dd_request_room(request_id)))
  with check (can_in_room('requests.manage', dd_request_room(request_id)) and linked_by = me());

create policy staff_read on dd_request_comment for select using (can_room(dd_request_room(request_id)));
create policy staff_add on dd_request_comment for insert with check (
  author_id = me() and can_in_room('requests.manage', dd_request_room(request_id)));
create policy firm_read on dd_request_comment for select using (
  not internal and not is_staff() and exists (select 1 from dd_request q where q.id = request_id));
create policy firm_add on dd_request_comment for insert with check (
  author_id = me() and not internal and not is_staff() and exists (select 1 from dd_request q where q.id = request_id));

create policy own_marks on dd_request_read for all using (account_id = me())
  with check (account_id = me() and exists (select 1 from dd_request q where q.id = request_id));

grant select on dd_section to vdr_app;
grant select, insert, update, delete on dd_request, dd_request_file, dd_request_twin, dd_request_read to vdr_app;
grant select, insert on dd_request_comment to vdr_app;

-- ---------------------------------------------------------------- the bidder's answer to an answer
-- Accept (Submitted to Completed) or Reopen with a comment (Submitted to Open), by the requesting
-- firm's own people. The only way outside people change a request.
create function dd_request_respond(q uuid, accept boolean, note text) returns text
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare rq record; n text := btrim(coalesce(note, ''));
begin
  select r.*, s.no as sec_no, o.name as org_name into rq
    from dd_request r join dd_section s on s.id = r.section_id join org o on o.id = r.org_id where r.id = q for update of r;
  if not found or is_staff() or rq.org_id is distinct from my_org() or not in_room(rq.room_id) then
    raise exception 'not allowed' using errcode = '42501';
  end if;
  if rq.status <> 'submitted' then
    raise exception 'Only a submitted request can be accepted or reopened' using errcode = '22023';
  end if;
  if not accept and n = '' then
    raise exception 'Say what is still missing' using errcode = '22023';
  end if;
  update dd_request set status = case when accept then 'completed' else 'open' end where id = q;
  if n <> '' then
    insert into dd_request_comment (request_id, author_id, body) values (q, me(), left(n, 10000));
  end if;
  perform log(case when accept then 'request.accepted' else 'request.reopened' end, rq.room_id,
              jsonb_build_object('request', q, 'no', rq.sec_no || '.' || rq.item_no, 'title', left(rq.title, 200),
                                 'org', rq.org_id, 'org_name', rq.org_name, 'note', n <> ''));
  return case when accept then 'completed' else 'open' end;
end $$;

-- ---------------------------------------------------------------- who hears about a request
-- The requesting firm's people who can be in the room right now (active, terms accepted where asked,
-- access not ended, room open). Staff who manage requests in that room only.
create function dd_request_people(q uuid) returns table (account_id uuid, name text, email text)
  language plpgsql stable security definer set search_path = vdr, pg_temp as $$
declare rq record;
begin
  select room_id, org_id into rq from dd_request where id = q;
  if not found or not can_in_room('requests.manage', rq.room_id) then
    raise exception 'Your role cannot manage requests' using errcode = '42501';
  end if;
  return query
    select a.id, a.name, a.email::text from account a
    where a.org_id = rq.org_id and not a.is_staff and a.status = 'active'
      and exists (select 1 from room_group g where g.room_id = rq.room_id and g.id = any(groups_of(a.id)))
    order by a.name;
end $$;

-- The Surge owner of a request, for the reopened and assigned emails. Anyone who can see the request.
create function dd_request_owner(q uuid) returns table (name text, email text)
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select a.name, a.email::text from vdr.dd_request r join vdr.account a on a.id = r.owner_id
  where r.id = q and a.status = 'active' and a.is_staff
    and (vdr.can_room(r.room_id) or (r.org_id = vdr.my_org() and vdr.in_room(r.room_id)))
$$;

-- How many of a firm's people in the room can open a file now: a linked file the requesting firm
-- cannot open is flagged to staff ("1 file not shared with Northgate yet"). Staff in that room only.
create function dd_file_reach(f uuid, o uuid) returns int language sql stable security definer set search_path = vdr, pg_temp as $$
  select case when vdr.can_room(vdr.file_room(f)) then
    (select count(*)::int from vdr.account a
     where a.org_id = o and not a.is_staff and a.status = 'active'
       and exists (select 1 from vdr.room_group g where g.room_id = vdr.file_room(f) and g.id = any(vdr.groups_of(a.id)))
       and (select status from vdr.file where id = f) = 'published'
       and vdr.file_level_core(f, a.id, vdr.groups_of(a.id)) >= 'view')
  end
$$;

revoke execute on function dd_request_write(), dd_request_file_check(), dd_request_comment_check(), room_requests_check() from public;
grant execute on function dd_request_room(uuid), room_has_org(uuid, uuid), room_outside_requests(uuid), dd_section_for(uuid, uuid, text),
      dd_request_respond(uuid, boolean, text), dd_request_people(uuid), dd_request_owner(uuid), dd_file_reach(uuid, uuid) to vdr_app;
