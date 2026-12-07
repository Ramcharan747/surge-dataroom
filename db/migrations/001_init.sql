-- Surge data room: schema, row-level security and append-only audit log.
-- Run as vdr_owner inside the dataroom database. The API connects as vdr_app,
-- which owns nothing and cannot bypass row-level security, so every rule below
-- holds even if the API code has a bug.

create schema vdr;
create extension if not exists citext schema vdr;   -- inside vdr so our fixed search_path always finds it
set search_path = vdr, public;

create type access_level as enum ('upload', 'view', 'download_marked', 'download_original');
create type file_status  as enum ('checking', 'blocked', 'review', 'unpublished', 'published', 'removed');
create type member_status as enum ('invited', 'active', 'paused', 'removed');
create type visibility   as enum ('internal', 'org', 'group', 'all');

create table org (
  id uuid primary key default gen_random_uuid(),
  name text not null,
  domain citext unique
);
create table account (
  id uuid primary key default gen_random_uuid(),
  email citext not null unique,
  name text not null,
  org_id uuid not null references org,
  is_staff boolean not null default false,
  status text not null default 'active' check (status in ('active', 'disabled')),
  created_at timestamptz not null default now()
);
create table room (
  id uuid primary key default gen_random_uuid(),
  name text not null,
  kind text not null check (kind in ('deal', 'investor')),
  stage text,
  portal_deal_id text,            -- we only ever send events to the portal, never read from it
  created_by uuid references account,
  created_at timestamptz not null default now(),
  closed_at timestamptz
);
create table room_group (
  id uuid primary key default gen_random_uuid(),
  room_id uuid not null references room on delete cascade,
  name text not null,
  access_ends_at timestamptz not null,
  requires_terms boolean not null default true,
  unique (room_id, name)
);
create table membership (
  id uuid primary key default gen_random_uuid(),
  group_id uuid not null references room_group on delete cascade,
  account_id uuid not null references account,
  status member_status not null default 'invited',
  access_ends_at timestamptz,     -- overrides the group's date for one person
  terms_accepted_at timestamptz,
  invited_by uuid references account,
  invited_at timestamptz not null default now(),
  unique (group_id, account_id)
);
create table folder (
  id uuid primary key default gen_random_uuid(),
  room_id uuid not null references room on delete cascade,
  name text not null,
  position int not null default 0,
  is_inbox boolean not null default false
);
create table folder_perm (
  folder_id uuid not null references folder on delete cascade,
  group_id uuid not null references room_group on delete cascade,
  level access_level not null,
  primary key (folder_id, group_id)
);
create table file (
  id uuid primary key default gen_random_uuid(),
  room_id uuid not null references room on delete cascade,
  folder_id uuid not null references folder,
  name text not null,
  kind text not null,
  status file_status not null default 'checking',
  version int not null default 1,
  pages int,
  bytes bigint not null default 0,
  sha256 bytea,
  storage_key text,               -- where the encrypted original lives
  wrapped_key bytea,              -- this file's data key, encrypted by the master key
  block_reason text,
  check_report jsonb,
  uploaded_by uuid not null references account,
  created_at timestamptz not null default now(),
  published_at timestamptz
);
create index on file (folder_id);
create table view_session (
  id uuid primary key default gen_random_uuid(),
  code char(8) not null unique,   -- the code hidden in every page this session is served
  account_id uuid not null references account,
  file_id uuid not null references file,
  started_at timestamptz not null default now(),
  ip inet,
  user_agent text
);
create table page_view (
  session_id uuid not null references view_session on delete cascade,
  page_no int not null,
  seconds int not null default 0,
  first_at timestamptz not null default now(),
  primary key (session_id, page_no)
);
create table thread (
  id uuid primary key default gen_random_uuid(),
  room_id uuid not null references room on delete cascade,
  file_id uuid references file,
  page_no int,
  visibility visibility not null default 'internal',
  vis_org_id uuid references org,
  vis_group_id uuid references room_group,
  created_by uuid not null references account,
  created_at timestamptz not null default now(),
  resolved_at timestamptz,
  check ((visibility = 'org') = (vis_org_id is not null)),
  check ((visibility = 'group') = (vis_group_id is not null))
);
create table comment (
  id uuid primary key default gen_random_uuid(),
  thread_id uuid not null references thread on delete cascade,
  author_id uuid not null references account,
  body text not null check (length(body) between 1 and 10000),
  created_at timestamptz not null default now()
);
create table audit (
  id bigserial primary key,
  at timestamptz not null default clock_timestamp(),
  actor_id uuid,
  room_id uuid,
  action text not null,
  detail jsonb not null default '{}',
  prev_hash bytea,
  hash bytea not null
);
create table portal_outbox (      -- one-way link: rows wait here until pushed to the portal
  id bigserial primary key,
  room_id uuid not null references room,
  event jsonb not null,
  created_at timestamptz not null default now(),
  sent_at timestamptz
);
create table job (
  id bigserial primary key,
  kind text not null,
  file_id uuid references file on delete cascade,
  status text not null default 'queued' check (status in ('queued', 'running', 'done', 'failed')),
  attempts int not null default 0,
  locked_at timestamptz,
  error text,
  created_at timestamptz not null default now()
);
create table login_code (
  email citext not null,
  code_hash bytea not null,
  expires_at timestamptz not null,
  attempts int not null default 0,
  created_at timestamptz not null default now()
);
create table session (
  token_hash bytea primary key,   -- the token itself is never stored
  account_id uuid not null references account,
  created_at timestamptz not null default now(),
  last_seen_at timestamptz not null default now(),
  expires_at timestamptz not null,
  revoked_at timestamptz,
  ip inet,
  user_agent text
);

-- ---------------------------------------------------------------- who is asking
-- The API sets vdr.account_id for each transaction (SET LOCAL). With nothing set,
-- me() is null and every policy below denies.
create function me() returns uuid language sql stable as
  $$ select nullif(current_setting('vdr.account_id', true), '')::uuid $$;

-- Helper functions run as the owner so policies can look things up without
-- recursing into themselves. Each returns only a yes/no or the caller's own ids.
create function is_staff() returns boolean language sql stable security definer set search_path = vdr, pg_temp as
  $$ select exists (select 1 from account where id = vdr.me() and is_staff and status = 'active') $$;
create function my_org() returns uuid language sql stable security definer set search_path = vdr, pg_temp as
  $$ select org_id from account where id = vdr.me() and status = 'active' $$;
create function my_groups() returns setof uuid language sql stable security definer set search_path = vdr, pg_temp as $$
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
    and r.closed_at is null
$$;
create function can_view(f uuid) returns boolean language sql stable security definer set search_path = vdr, pg_temp as
  $$ select exists (select 1 from folder_perm p where p.folder_id = f and p.level >= 'view' and p.group_id in (select vdr.my_groups())) $$;
create function can_upload(f uuid) returns boolean language sql stable security definer set search_path = vdr, pg_temp as
  $$ select exists (select 1 from folder_perm p where p.folder_id = f and p.level = 'upload' and p.group_id in (select vdr.my_groups())) $$;
create function my_level(f uuid) returns access_level language sql stable security definer set search_path = vdr, pg_temp as
  $$ select max(p.level) from folder_perm p where p.folder_id = f and p.level >= 'view' and p.group_id in (select vdr.my_groups()) $$;
create function in_room(r uuid) returns boolean language sql stable security definer set search_path = vdr, pg_temp as
  $$ select exists (select 1 from room_group g where g.room_id = r and g.id in (select vdr.my_groups())) $$;

-- ---------------------------------------------------------------- row-level security
alter table org enable row level security;
alter table account enable row level security;
alter table room enable row level security;
alter table room_group enable row level security;
alter table membership enable row level security;
alter table folder enable row level security;
alter table folder_perm enable row level security;
alter table file enable row level security;
alter table view_session enable row level security;
alter table page_view enable row level security;
alter table thread enable row level security;
alter table comment enable row level security;
alter table audit enable row level security;
alter table portal_outbox enable row level security;
alter table job enable row level security;
alter table login_code enable row level security;
alter table session enable row level security;

-- Staff: everything. (Per-room staff scoping can be added here later without touching the API.)
create policy staff_all on org          for all using (is_staff()) with check (is_staff());
create policy staff_all on account      for all using (is_staff()) with check (is_staff());
create policy staff_all on room         for all using (is_staff()) with check (is_staff());
create policy staff_all on room_group   for all using (is_staff()) with check (is_staff());
create policy staff_all on membership   for all using (is_staff()) with check (is_staff());
create policy staff_all on folder       for all using (is_staff()) with check (is_staff());
create policy staff_all on folder_perm  for all using (is_staff()) with check (is_staff());
create policy staff_all on file         for all using (is_staff()) with check (is_staff());
create policy staff_all on view_session for all using (is_staff()) with check (is_staff());
create policy staff_all on page_view    for all using (is_staff()) with check (is_staff());
create policy staff_all on thread       for all using (is_staff()) with check (is_staff());
create policy staff_all on comment      for all using (is_staff()) with check (is_staff());
create policy staff_read on audit       for select using (is_staff());
create policy staff_all on job          for all using (is_staff()) with check (is_staff());

-- Outside people: only themselves, their own firm, and what their group was given.
create policy self_read on account    for select using (id = me());
create policy own_org   on org        for select using (id = my_org());
create policy own_memb  on membership for select using (account_id = me());
create policy my_group  on room_group for select using (id in (select my_groups()));
create policy my_room   on room       for select using (in_room(id));
create policy my_folder on folder     for select using (can_view(id) or can_upload(id));
create policy read_published on file  for select using (status = 'published' and can_view(folder_id));
create policy read_own_upload on file for select using (uploaded_by = me() and can_upload(folder_id));
create policy upload on file for insert with check (uploaded_by = me() and can_upload(folder_id) and status = 'checking');

create policy own_session_read on view_session for select using (account_id = me());
create policy own_session_new  on view_session for insert
  with check (account_id = me() and exists (select 1 from file f where f.id = file_id));
create policy own_pages on page_view for all
  using (exists (select 1 from view_session s where s.id = session_id and s.account_id = me()))
  with check (exists (select 1 from view_session s where s.id = session_id and s.account_id = me()));

-- Comments: an outside person sees a thread only if it was shared with their firm,
-- their group, or everyone, and only while they can still see the room and the file.
create policy shared_thread on thread for select using (
  in_room(room_id)
  and (file_id is null or exists (select 1 from file f where f.id = file_id))
  and (visibility = 'all'
       or (visibility = 'group' and vis_group_id in (select my_groups()))
       or (visibility = 'org' and vis_org_id = my_org())));
create policy ask on thread for insert with check (
  created_by = me() and visibility = 'org' and vis_org_id = my_org() and in_room(room_id)
  and (file_id is null or exists (select 1 from file f where f.id = file_id)));
create policy read_comment on comment for select using (exists (select 1 from thread t where t.id = thread_id));
create policy add_comment  on comment for insert
  with check (author_id = me() and exists (select 1 from thread t where t.id = thread_id));

-- ---------------------------------------------------------------- audit: append only, hash chained
create function audit_chain() returns trigger language plpgsql as $$
declare prev bytea;
begin
  perform pg_advisory_xact_lock(hashtext('vdr.audit'));
  select hash into prev from vdr.audit order by id desc limit 1;
  new.prev_hash := prev;
  new.hash := sha256(coalesce(prev, ''::bytea) || convert_to(new.at::text || '|' || coalesce(new.actor_id::text, '') || '|' ||
              coalesce(new.room_id::text, '') || '|' || new.action || '|' || new.detail::text, 'UTF8'));
  return new;
end $$;
create trigger audit_chain before insert on audit for each row execute function audit_chain();
create function audit_frozen() returns trigger language plpgsql as
  $$ begin raise exception 'the audit log cannot be changed'; end $$;
create trigger audit_no_change before update or delete on audit for each row execute function audit_frozen();
create trigger audit_no_truncate before truncate on audit for each statement execute function audit_frozen();

create function log(action text, room uuid default null, detail jsonb default '{}') returns bigint
  language sql security definer set search_path = vdr, pg_temp as
  $$ insert into audit (actor_id, room_id, action, detail) values (vdr.me(), room, action, detail) returning id $$;
create function audit_verify() returns bigint language plpgsql security definer set search_path = vdr, public, pg_temp as $$
declare r record; prev bytea; bad bigint := 0;
begin
  for r in select * from audit order by id loop
    if r.prev_hash is distinct from prev or r.hash <> sha256(coalesce(prev, ''::bytea) || convert_to(r.at::text || '|' ||
       coalesce(r.actor_id::text, '') || '|' || coalesce(r.room_id::text, '') || '|' || r.action || '|' || r.detail::text, 'UTF8'))
    then bad := bad + 1; end if;
    prev := r.hash;
  end loop;
  return bad;
end $$;

-- An outside person accepts the confidentiality terms through this one function,
-- so they never get UPDATE on membership.
create function accept_terms(g uuid) returns void language plpgsql security definer set search_path = vdr, pg_temp as $$
begin
  update membership set terms_accepted_at = now(), status = 'active'
   where group_id = g and account_id = vdr.me() and status in ('invited', 'active') and terms_accepted_at is null;
  if found then perform vdr.log('terms.accepted', (select room_id from room_group where id = g), jsonb_build_object('group', g)); end if;
end $$;

-- ---------------------------------------------------------------- grants
grant usage on schema vdr to vdr_app, vdr_worker;
grant select, insert, update, delete on org, account, room, room_group, membership, folder, folder_perm,
      file, view_session, page_view, thread, comment to vdr_app;
grant select on audit to vdr_app;                         -- rows still filtered to staff by policy
grant execute on all functions in schema vdr to vdr_app;
revoke execute on function audit_chain(), audit_frozen() from public;
-- vdr_app has no rights on job, portal_outbox, login_code or session: those are reached
-- only through narrow functions added with the API, or by the worker.
grant select, update on file, job to vdr_worker;
grant insert on job to vdr_worker;
create policy worker_files on file for all to vdr_worker using (true) with check (true);
create policy worker_jobs  on job  for all to vdr_worker using (true) with check (true);
