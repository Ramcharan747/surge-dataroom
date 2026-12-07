-- Staff roles, permissions and room access (Ram, 12 Nov 2026).
--
-- Until now a staff account was an Admin (team and app settings, and everything else) or a Member
-- (everything in every room except closing one). This adds what HubSpot, Google Workspace and GitHub
-- call roles:
--
--   * A role is a named set of permissions. Each staff person holds exactly one. Four are built in
--     and locked (Admin, Deal lead, Member, Read only); Admins can add their own, change them and
--     delete one that nobody holds.
--   * A permission is one kind of action (publish files, invite outside people, ...). Managing the
--     team and roles, and changing app settings, belong to the Admin role alone and are never
--     granted by another role.
--   * Room access: a staff person works in all rooms, or only in the rooms they were added to.
--     Admins always have all rooms. Whoever creates a room is added to it.
--
-- Everything is enforced here, not only in the API:
--   * can(p), can_room(r) and can_in_room(p, r) answer for the person asking (vdr.account_id).
--   * Every policy that gave staff everything (staff_all and friends) is replaced. A person scoped
--     to some rooms cannot read or change another room's rows; a person without a permission
--     cannot take that action, even with a hand-made request as the API's role.
--   * Some actions are one column of a table the API also updates for other reasons (closing a
--     room is room.closed_at; removing a file is file.status). Triggers check those columns for
--     statements the API's role runs directly. The narrow security-definer functions check the
--     permission themselves.
--   * Every change to a role, a person's role or a person's rooms is in the audit log with the old
--     and new value.
--
-- Day one: Admins keep the Admin role, Members get the Member role with all rooms. Member holds
-- every permission a role can be given, which is exactly what a Member could do before, so
-- nothing anyone can do changes. Closing and reopening rooms stays with Admins only (Ram, 12 Nov).
set search_path = vdr, public;

-- ---------------------------------------------------------------- the permission catalogue
-- Grouped as the Roles screen shows them. Closing rooms, team and app permissions are not in this
-- list: only the Admin role has them, and no role can be given them (Ram, 12 Nov: only Admins close rooms).
create function grantable_perms() returns text[] language sql immutable as $$
  select array['rooms.create', 'rooms.settings',
               'files.upload', 'files.create', 'files.publish', 'files.delete', 'files.redact', 'files.edit', 'files.share',
               'people.invite', 'people.access',
               'questions.answer',
               'oversight.activity', 'oversight.trace']
$$;
create function perms_ok(p text[]) returns boolean language sql immutable as $$
  select p is not null and p <@ vdr.grantable_perms()
     and cardinality(p) = (select count(distinct x) from unnest(p) x)
$$;

-- ---------------------------------------------------------------- roles
-- Built-in roles have readable ids ('admin', 'deal_lead', 'member', 'read_only') so the server's
-- scripts and older code can name them; custom roles get a random id. Renaming a role changes its
-- name only.
create table staff_role (
  id text primary key default gen_random_uuid()::text check (id ~ '^[a-z0-9_-]{1,40}$'),
  name text not null check (length(name) between 1 and 60 and name = btrim(name)),
  perms text[] not null default '{}' check (perms_ok(perms)),
  builtin boolean not null default false,
  position int not null default 100,
  created_by uuid references account,
  created_at timestamptz not null default now(),
  updated_by uuid references account,
  updated_at timestamptz
);
create unique index staff_role_name on staff_role (lower(name));
insert into staff_role (id, name, perms, builtin, position) values
  ('admin', 'Admin', grantable_perms(), true, 1),
  ('deal_lead', 'Deal lead', grantable_perms(), true, 2),
  ('member', 'Member', grantable_perms(), true, 3),
  ('read_only', 'Read only', array['oversight.activity'], true, 4);

-- account.role now names a row of staff_role. Admins stay 'admin', Members stay 'member'.
alter table account drop constraint if exists account_role_check;
alter table account add constraint account_role_fk foreign key (role) references staff_role (id) on update restrict on delete restrict;
alter table account add column all_rooms boolean not null default true;     -- false: only rooms in room_staff

-- ---------------------------------------------------------------- room access per person
create table room_staff (
  room_id uuid not null references room on delete cascade,
  account_id uuid not null references account,
  added_by uuid references account,
  added_at timestamptz not null default now(),
  primary key (room_id, account_id)
);
create index room_staff_account on room_staff (account_id);

create function room_staff_is_staff() returns trigger language plpgsql security definer set search_path = vdr, pg_temp as $$
begin
  if not exists (select 1 from account where id = new.account_id and is_staff) then
    raise exception 'Only someone on the Surge team can be added to a room this way' using errcode = '22023';
  end if;
  return new;
end $$;
create trigger room_staff_is_staff before insert or update on room_staff for each row execute function room_staff_is_staff();

-- Whoever made a room is in it, so switching them to "only their rooms" later keeps it.
insert into room_staff (room_id, account_id, added_by, added_at)
  select r.id, r.created_by, r.created_by, r.created_at from room r join account a on a.id = r.created_by where a.is_staff
  on conflict do nothing;
create function room_creator_joins() returns trigger language plpgsql security definer set search_path = vdr, pg_temp as $$
begin
  if new.created_by is not null and exists (select 1 from account where id = new.created_by and is_staff) then
    insert into room_staff (room_id, account_id, added_by) values (new.id, new.created_by, new.created_by) on conflict do nothing;
  end if;
  return new;
end $$;
create trigger room_creator_joins after insert on room for each row execute function room_creator_joins();

alter table room_staff enable row level security;
alter table staff_role enable row level security;

-- ---------------------------------------------------------------- who may do what
-- The acct_ forms answer for any account (used where a token or an assignee is checked); the short
-- forms answer for the person asking. An inactive or outside account can do nothing.
create function acct_can(acc uuid, p text) returns boolean language sql stable security definer set search_path = vdr, pg_temp as $$
  select exists (select 1 from vdr.account a join vdr.staff_role r on r.id = a.role
                 where a.id = acc and a.is_staff and a.status = 'active' and (r.id = 'admin' or p = any(r.perms)))
$$;
create function acct_can_room(acc uuid, rm uuid) returns boolean language sql stable security definer set search_path = vdr, pg_temp as $$
  select exists (select 1 from vdr.account a
                 where a.id = acc and a.is_staff and a.status = 'active'
                   and (a.role = 'admin' or a.all_rooms
                        or exists (select 1 from vdr.room_staff s where s.room_id = rm and s.account_id = acc)))
$$;
create function can(p text) returns boolean language sql stable as $$ select vdr.acct_can(vdr.me(), p) $$;
create function can_room(r uuid) returns boolean language sql stable as $$ select vdr.acct_can_room(vdr.me(), r) $$;
create function can_in_room(p text, r uuid) returns boolean language sql stable as $$ select vdr.can(p) and vdr.can_room(r) $$;

-- Everything the person asking may do, for the app to show and hide controls. Admins also get the
-- three permissions no other role can have.
create function my_perms() returns text[] language sql stable security definer set search_path = vdr, pg_temp as $$
  select coalesce((select case when r.id = 'admin' then r.perms || array['rooms.close', 'team.manage', 'app.settings'] else r.perms end
                   from vdr.account a join vdr.staff_role r on r.id = a.role
                   where a.id = vdr.me() and a.is_staff and a.status = 'active'), '{}')
$$;
-- Rooms the person asking can work in, optionally only where they also hold p. For policies on
-- large tables: an uncorrelated set is worked out once per query instead of once per row.
create function staff_rooms(p text default null) returns setof uuid language sql stable security definer set search_path = vdr, pg_temp as $$
  select r.id from vdr.room r where (p is null or vdr.can(p)) and vdr.can_room(r.id)
$$;

-- Which room a row belongs to, for policies on tables that hang off a room.
create function group_room(g uuid) returns uuid language sql stable security definer set search_path = vdr, pg_temp as
  $$ select room_id from vdr.room_group where id = g $$;
create function folder_room(f uuid) returns uuid language sql stable security definer set search_path = vdr, pg_temp as
  $$ select room_id from vdr.folder where id = f $$;
create function file_room(f uuid) returns uuid language sql stable security definer set search_path = vdr, pg_temp as
  $$ select room_id from vdr.file where id = f $$;
create function thread_room(t uuid) returns uuid language sql stable security definer set search_path = vdr, pg_temp as
  $$ select room_id from vdr.thread where id = t $$;
create function visit_room(s uuid) returns uuid language sql stable security definer set search_path = vdr, pg_temp as
  $$ select f.room_id from vdr.view_session v join vdr.file f on f.id = v.file_id where v.id = s $$;

-- A scoped person sees outside people and firms only from their own rooms.
create function staff_sees_account(acc uuid) returns boolean language sql stable security definer set search_path = vdr, pg_temp as $$
  select vdr.is_staff() and (
    exists (select 1 from vdr.account a where a.id = vdr.me() and (a.role = 'admin' or a.all_rooms))
    or exists (select 1 from vdr.membership m join vdr.room_group g on g.id = m.group_id
               where m.account_id = acc and vdr.can_room(g.room_id)))
$$;
create function staff_sees_org(o uuid) returns boolean language sql stable security definer set search_path = vdr, pg_temp as $$
  select vdr.is_staff() and (
    o = vdr.my_org()
    or exists (select 1 from vdr.account a where a.id = vdr.me() and (a.role = 'admin' or a.all_rooms))
    or exists (select 1 from vdr.account a where a.org_id = o and not a.is_staff and vdr.staff_sees_account(a.id)))
$$;

-- ---------------------------------------------------------------- policies: replace "staff see and change everything"
-- org: firms. Staff add one when they invite someone from a new firm.
drop policy staff_all on org;
create policy staff_read on org for select using (staff_sees_org(id));
create policy staff_add on org for insert with check (can('people.invite'));
create policy admin_edit on org for update using (is_admin()) with check (is_admin());
create policy admin_drop on org for delete using (is_admin());

-- account: staff rows stay reachable only through the staff_* functions (007). Outside people are
-- seen from your own rooms, added by people who invite, changed by people who manage access.
drop policy staff_read on account;
drop policy staff_add_outside on account;
drop policy staff_edit_outside on account;
drop policy staff_drop_outside on account;
create policy staff_read on account for select using (is_staff() and (is_staff or staff_sees_account(id)));
create policy staff_add_outside on account for insert with check (can('people.invite') and not is_staff);
create policy staff_edit_outside on account for update using (can('people.access') and not is_staff and staff_sees_account(id))
  with check (can('people.access') and not is_staff);
create policy staff_drop_outside on account for delete using (can('people.access') and not is_staff and staff_sees_account(id));

-- room
drop policy staff_all on room;
create policy staff_read on room for select using (can_room(id));
create policy staff_create on room for insert with check (can('rooms.create') and created_by = me());
create policy staff_change on room for update using (can_room(id) and (can('rooms.settings') or can('rooms.close'))) with check (can_room(id));

-- groups: created and renamed by people who invite; their end date is access.
drop policy staff_all on room_group;
create policy staff_read on room_group for select using (can_room(room_id));
create policy staff_add on room_group for insert with check (can_in_room('people.invite', room_id));
create policy staff_change on room_group for update using (can_room(room_id) and (can('people.invite') or can('people.access'))) with check (can_room(room_id));
create policy staff_drop on room_group for delete using (can_in_room('people.invite', room_id) and can('people.access'));

-- membership: invited by people who invite; paused, extended or removed by people who manage access.
drop policy staff_all on membership;
create policy staff_read on membership for select using (can_room(group_room(group_id)));
create policy staff_add on membership for insert with check (can_in_room('people.invite', group_room(group_id)));
create policy staff_change on membership for update using (can_in_room('people.access', group_room(group_id)))
  with check (can_in_room('people.access', group_room(group_id)));
create policy staff_drop on membership for delete using (can_in_room('people.access', group_room(group_id)));

-- folders: organising files goes with uploading them.
drop policy staff_all on folder;
create policy staff_read on folder for select using (can_room(room_id));
create policy staff_write on folder for all using (can_in_room('files.upload', room_id)) with check (can_in_room('files.upload', room_id));
-- (staff_read and staff_write are both permissive: reading needs only the room.)

drop policy staff_all on folder_perm;
create policy staff_read on folder_perm for select using (can_room(folder_room(folder_id)));
create policy staff_write on folder_perm for all using (can_in_room('people.access', folder_room(folder_id)))
  with check (can_in_room('people.access', folder_room(folder_id)));

-- files: a staff upload starts as 'checking' like anyone's; publishing goes through publish_file().
drop policy staff_all on file;
create policy staff_read on file for select using (can_room(room_id));
create policy staff_upload on file for insert with check (can_in_room('files.upload', room_id) and uploaded_by = me() and status = 'checking');
create policy staff_change on file for update using (can_room(room_id) and (can('files.upload') or can('files.delete') or can('files.publish')))
  with check (can_room(room_id));

drop policy staff_all on file_version;
create policy staff_read on file_version for select using (can_room(file_room(file_id)));
drop policy staff_read on marked_copy;
create policy staff_read on marked_copy for select using (can_room(file_room(file_id)));
drop policy staff_all on file_original;
create policy staff_read on file_original for select using (can_room(file_room(file_id)));

drop policy staff_all on file_setting;
create policy staff_read on file_setting for select using (can_room(file_room(file_id)));
create policy staff_write on file_setting for all using (can_in_room('files.share', file_room(file_id)))
  with check (can_in_room('files.share', file_room(file_id)));
drop policy staff_all on file_perm;
create policy staff_read on file_perm for select using (can_room(file_room(file_id)));
create policy staff_write on file_perm for all using (can_in_room('files.share', file_room(file_id)))
  with check (can_in_room('files.share', file_room(file_id)));
drop policy staff_read on open_notice;
create policy staff_read on open_notice for select using (can_room(file_room(file_id)));

drop policy staff_all on edit_draft;
drop policy staff_all on edit_lock;
drop policy staff_all on edit_discard;
create policy staff_read on edit_draft for select using (can_room(file_room(file_id)));
create policy staff_write on edit_draft for all using (can_in_room('files.edit', file_room(file_id))) with check (can_in_room('files.edit', file_room(file_id)));
create policy staff_read on edit_lock for select using (can_room(file_room(file_id)));
create policy staff_write on edit_lock for all using (can_in_room('files.edit', file_room(file_id))) with check (can_in_room('files.edit', file_room(file_id)));
create policy staff_read on edit_discard for select using (can_room(file_room(file_id)));
create policy staff_write on edit_discard for all using (can_in_room('files.edit', file_room(file_id))) with check (can_in_room('files.edit', file_room(file_id)));

-- Who read what, and for how long, is oversight. Everyone still sees and writes their own visits
-- (policies own_session_read, own_session_new, own_pages). Tracing a leak reads which visit had
-- which copy, so it reads visits too.
drop policy staff_all on view_session;
create policy staff_read on view_session for select using (
  can_in_room('oversight.activity', file_room(file_id)) or can_in_room('oversight.trace', file_room(file_id)));
drop policy staff_all on page_view;
create policy staff_read on page_view for select using (can_in_room('oversight.activity', visit_room(session_id)));
drop policy staff_read on page_fetch;
create policy staff_read on page_fetch for select using (can_in_room('oversight.activity', visit_room(session_id)));

-- Questions and comments: everyone in the room reads them; answering, assigning, resolving and
-- writing internal notes needs questions.answer.
drop policy staff_all on thread;
create policy staff_read on thread for select using (can_room(room_id));
create policy staff_write on thread for insert with check (can_in_room('questions.answer', room_id) and created_by = me());
create policy staff_change on thread for update using (can_in_room('questions.answer', room_id)) with check (can_in_room('questions.answer', room_id));
drop policy staff_all on comment;
create policy staff_read on comment for select using (can_room(thread_room(thread_id)));
create policy staff_write on comment for insert with check (author_id = me() and can_in_room('questions.answer', thread_room(thread_id)));

-- The activity log: a room's lines need oversight in that room; lines about no room (the team,
-- settings, sign-ins) stay readable by all staff, as before.
create index if not exists audit_room on audit (room_id, id);
drop policy staff_read on audit;
create policy staff_read on audit for select using (
  (room_id is null and is_staff()) or room_id in (select staff_rooms('oversight.activity')));

-- Roles and room lists: readable by staff, changed only through the functions below.
create policy staff_read on staff_role for select using (is_staff());
create policy staff_read on room_staff for select using (can_room(room_id) or (account_id = me() and is_staff()));

-- ---------------------------------------------------------------- column checks for direct statements
-- Only statements the API's role runs itself are checked here (current_user = 'vdr_app'). Inside
-- a security-definer function current_user is the owner, and the function has checked already.
create function room_change_check() returns trigger language plpgsql set search_path = vdr, pg_temp as $$
begin
  if current_user <> 'vdr_app' then return new; end if;
  if tg_op = 'INSERT' then
    if new.closed_at is not null and not can('rooms.close') then
      raise exception 'Only an Admin can close or reopen a room' using errcode = '42501';
    end if;
    return new;
  end if;
  if new.id <> old.id or new.created_by is distinct from old.created_by or new.created_at <> old.created_at then
    raise exception 'not allowed' using errcode = '42501';
  end if;
  if new.closed_at is distinct from old.closed_at and not can_in_room('rooms.close', old.id) then
    raise exception 'Only an Admin can close or reopen a room' using errcode = '42501';
  end if;
  if (new.name, new.kind, new.stage, new.portal_deal_id, new.terms, new.qa_enabled, new.qa_firm_shared, new.default_access_days)
     is distinct from (old.name, old.kind, old.stage, old.portal_deal_id, old.terms, old.qa_enabled, old.qa_firm_shared, old.default_access_days)
     and not can_in_room('rooms.settings', old.id) then
    raise exception 'Your role cannot change room settings' using errcode = '42501';
  end if;
  return new;
end $$;
-- Replaces 010's check with the same rule in room_change_check: rooms.close, which only Admins hold.
drop trigger room_close_check on room;
drop function room_close_check();
create trigger room_change_check before insert or update on room for each row execute function room_change_check();

create function group_change_check() returns trigger language plpgsql set search_path = vdr, pg_temp as $$
begin
  if current_user <> 'vdr_app' or tg_op <> 'UPDATE' then return new; end if;
  if new.room_id <> old.room_id or new.id <> old.id then raise exception 'not allowed' using errcode = '42501'; end if;
  if new.access_ends_at is distinct from old.access_ends_at and not can_in_room('people.access', old.room_id) then
    raise exception 'Your role cannot change who can see what' using errcode = '42501';
  end if;
  if (new.name, new.requires_terms) is distinct from (old.name, old.requires_terms) and not can_in_room('people.invite', old.room_id) then
    raise exception 'Your role cannot manage groups' using errcode = '42501';
  end if;
  return new;
end $$;
create trigger group_change_check before update on room_group for each row execute function group_change_check();

-- Surge people are added to a room through its Surge team, never as an outside member: a staff
-- account in a group would otherwise reach the room as an outside person would.
create function membership_change_check() returns trigger language plpgsql set search_path = vdr, pg_temp as $$
begin
  if current_user <> 'vdr_app' then return new; end if;
  if tg_op = 'INSERT' then
    if is_staff_account(new.account_id) then
      raise exception 'That address is on the Surge team. Add them to the room under Surge team instead' using errcode = '22023';
    end if;
    return new;
  end if;
  if new.group_id <> old.group_id or new.account_id <> old.account_id or new.invited_at <> old.invited_at
     or new.invited_by is distinct from old.invited_by then
    raise exception 'not allowed' using errcode = '42501';
  end if;
  -- terms are accepted through accept_terms() and asked again through terms_ask_again()
  if new.terms_accepted_at is distinct from old.terms_accepted_at then raise exception 'not allowed' using errcode = '42501'; end if;
  return new;
end $$;
create trigger membership_change_check before insert or update on membership for each row execute function membership_change_check();

create function folder_change_check() returns trigger language plpgsql set search_path = vdr, pg_temp as $$
begin
  if current_user = 'vdr_app' and tg_op = 'UPDATE' and new.room_id <> old.room_id then
    raise exception 'not allowed' using errcode = '42501';
  end if;
  return new;
end $$;
create trigger folder_change_check before update on folder for each row execute function folder_change_check();

-- A folder can only be shared with a group of its own room (the same rule as file_perm in 008).
create function folder_perm_same_room() returns trigger language plpgsql security definer set search_path = vdr, pg_temp as $$
begin
  if not exists (select 1 from folder f join room_group g on g.room_id = f.room_id where f.id = new.folder_id and g.id = new.group_id) then
    raise exception 'that group is not in this folder''s room' using errcode = '22023';
  end if;
  return new;
end $$;
create trigger folder_perm_same_room before insert or update on folder_perm for each row execute function folder_perm_same_room();

-- Files: renaming and moving go with uploading; removing is files.delete; publishing is
-- files.publish. A move takes a published file back to unpublished, which an uploader may do.
-- Everything else about a file (its versions, keys, pages) changes only through the functions.
create function file_change_check() returns trigger language plpgsql set search_path = vdr, pg_temp as $$
declare moved boolean;
begin
  if current_user <> 'vdr_app' then return new; end if;
  if folder_room(new.folder_id) is distinct from new.room_id then
    raise exception 'that folder is not in this file''s room' using errcode = '22023';
  end if;
  if tg_op = 'INSERT' then return new; end if;
  if new.id <> old.id or new.room_id <> old.room_id or new.uploaded_by <> old.uploaded_by or new.created_at <> old.created_at
     or (new.kind, new.version, new.pages, new.bytes, new.sha256, new.storage_key, new.wrapped_key, new.block_reason,
         new.check_report, new.published_at, new.updated_at)
        is distinct from (old.kind, old.version, old.pages, old.bytes, old.sha256, old.storage_key, old.wrapped_key, old.block_reason,
                          old.check_report, old.published_at, old.updated_at) then
    raise exception 'not allowed' using errcode = '42501';
  end if;
  moved := new.folder_id <> old.folder_id;
  if (moved or new.name <> old.name) and not can_in_room('files.upload', old.room_id) then
    raise exception 'Your role cannot rename or move files' using errcode = '42501';
  end if;
  if new.status <> old.status then
    if new.status = 'removed' or old.status = 'removed' then
      if not can_in_room('files.delete', old.room_id) then raise exception 'Your role cannot delete files' using errcode = '42501'; end if;
    elsif not (moved and new.status = 'unpublished' and old.status in ('published', 'review')) then
      -- publishing sets published_at too, so it only ever happens through publish_file()
      raise exception 'Your role cannot publish or unpublish files' using errcode = '42501';
    end if;
  end if;
  return new;
end $$;
create trigger file_change_check before insert or update on file for each row execute function file_change_check();

-- A thread belongs to one room: its file and group must be from that room too.
create function thread_same_room() returns trigger language plpgsql set search_path = vdr, pg_temp as $$
begin
  if current_user <> 'vdr_app' then return new; end if;
  if (new.file_id is not null and file_room(new.file_id) is distinct from new.room_id)
     or (new.vis_group_id is not null and group_room(new.vis_group_id) is distinct from new.room_id)
     or (tg_op = 'UPDATE' and new.room_id <> old.room_id) then
    raise exception 'not allowed' using errcode = '42501';
  end if;
  return new;
end $$;
create trigger thread_same_room before insert or update on thread for each row execute function thread_same_room();

-- The owner of a thread must be someone who can answer in that room.
create or replace function thread_assignee_check() returns trigger language plpgsql security definer set search_path = vdr, pg_temp as $$
begin
  if new.assignee_id is not null and not (acct_can(new.assignee_id, 'questions.answer') and acct_can_room(new.assignee_id, new.room_id)) then
    raise exception 'That person cannot answer questions in this room' using errcode = '22023';
  end if;
  return new;
end $$;

-- ---------------------------------------------------------------- the doors, with permissions
-- Group membership is for people outside Surge. A Surge account that was ever invited into a
-- group gets nothing from it, so room scoping cannot be stepped round that way. Same as 007 and
-- 008 plus "not a.is_staff"; keep the two in step.
create or replace function my_groups() returns setof uuid language sql stable security definer set search_path = vdr, pg_temp as $$
  select m.group_id
  from membership m
  join room_group g on g.id = m.group_id
  join room r on r.id = g.room_id
  join account a on a.id = m.account_id
  where m.account_id = vdr.me()
    and a.status = 'active' and not a.is_staff
    and m.status = 'active'
    and coalesce(m.access_ends_at, g.access_ends_at) > now()
    and (not g.requires_terms or m.terms_accepted_at is not null)
    and (r.closed_at is null or r.closed_at > now())
$$;
create or replace function groups_of(acc uuid) returns uuid[] language sql stable security definer set search_path = vdr, pg_temp as $$
  select coalesce(array_agg(m.group_id), '{}')
  from membership m
  join room_group g on g.id = m.group_id
  join room r on r.id = g.room_id
  join account a on a.id = m.account_id
  where m.account_id = acc
    and a.status = 'active' and not a.is_staff
    and m.status = 'active'
    and coalesce(m.access_ends_at, g.access_ends_at) > now()
    and (not g.requires_terms or m.terms_accepted_at is not null)
    and (r.closed_at is null or r.closed_at > now())
$$;

-- Staff see a file only in their rooms (it was every file of every room).
create or replace function my_file_level(f uuid) returns access_level language sql stable security definer set search_path = vdr, pg_temp as $$
  select case when vdr.is_staff() then case when vdr.can_room(vdr.file_room(f)) then 'download_original'::vdr.access_level end
              when (select status from vdr.file where id = f) = 'published' then vdr.file_level_core(f, vdr.me(), vdr.groups_of(vdr.me()))
         end
$$;
create or replace function file_group_level(f uuid, g uuid) returns access_level language sql stable security definer set search_path = vdr, pg_temp as $$
  select case when vdr.can_room(vdr.file_room(f)) then vdr.file_level_core(f, null, array[g]) end
$$;
create or replace function file_people(f uuid) returns table (account_id uuid, name text, email citext, org text, groups text[],
                                                              member_status text, level access_level, would_have access_level,
                                                              by_name boolean, hidden boolean)
  language sql stable security definer set search_path = vdr, pg_temp as $$
  with fl as (select id, room_id from vdr.file where id = f and vdr.can_room(room_id)),
  people as (
    select m.account_id, array_agg(g.id) as all_groups, array_agg(g.name order by g.name) as group_names,
           case when bool_or(m.status = 'active' and m.terms_accepted_at is not null) then 'active'
                when bool_or(m.status = 'paused') then 'paused' else 'invited' end as member_status
    from vdr.membership m join vdr.room_group g on g.id = m.group_id join fl on g.room_id = fl.room_id
    where m.status <> 'removed'
    group by m.account_id)
  select a.id, a.name, a.email, o.name, p.group_names, p.member_status,
         vdr.file_level_core(f, a.id, vdr.groups_of(a.id)),
         vdr.file_level_core(f, a.id, p.all_groups),
         exists (select 1 from vdr.file_perm fp where fp.file_id = f and fp.account_id = a.id and not fp.hidden),
         exists (select 1 from vdr.file_perm fp where fp.file_id = f and fp.account_id = a.id and fp.hidden)
  from people p join vdr.account a on a.id = p.account_id join vdr.org o on o.id = a.org_id
  order by o.name, a.name
$$;

-- Same as 008, with "staff" narrowed to staff who can work in the file's room. Keeps can_view_file().
create or replace function open_document(f uuid, client_ip inet default null, agent text default null)
  returns table (session_id uuid, copy_id uuid, code char(8), copy_status text, pages_done int, reused boolean)
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare fl file; c marked_copy; s uuid; again boolean := true;
begin
  select * into fl from file where id = f;
  if not found or me() is null or not (can_room(fl.room_id) or (fl.status = 'published' and can_view_file(f))) then
    raise exception 'not allowed' using errcode = '42501';
  end if;
  perform pg_advisory_xact_lock(hashtext(f::text || me()::text));
  select * into c from marked_copy m where m.file_id = f and m.version = fl.version and m.account_id = me();
  if not found then
    again := false;
    select * into c from marked_copy m where m.file_id = f and m.version = fl.version and m.account_id is null and m.status <> 'failed'
      order by (m.status = 'ready') desc, m.created_at for update skip locked limit 1;
    if not found then
      insert into marked_copy (file_id, version, code) values (f, fl.version, new_code()) returning * into c;
      insert into job (kind, file_id, payload) values ('mark_copy', f, jsonb_build_object('copy', c.id));
    end if;
    update marked_copy set account_id = me(), assigned_at = now() where id = c.id;
  end if;
  insert into view_session (code, account_id, file_id, copy_id, ip, user_agent)
    values (c.code, me(), f, c.id, client_ip, agent) returning id into s;
  if fl.status = 'published' then perform ensure_spare(f); end if;
  perform log('file.opened', fl.room_id, jsonb_build_object('file', f, 'session', s, 'copy', c.id, 'reused', again));
  return query select s, c.id, c.code, c.status, c.pages_done, again;
end $$;

-- Same as 008: taking someone off a room stops their pages at once, like pausing an outside person.
create or replace function session_copy(s uuid)
  returns table (copy_id uuid, code char(8), copy_status text, pages_done int, pages int, file_id uuid, email citext,
                 started_at timestamptz, copy_version int, file_version int, updated_at timestamptz)
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select m.id, m.code, m.status, m.pages_done, coalesce(fv.pages, f.pages), f.id, a.email, vs.started_at, m.version, f.version, f.updated_at
  from view_session vs join marked_copy m on m.id = vs.copy_id join file f on f.id = vs.file_id join account a on a.id = vs.account_id
  left join file_version fv on fv.file_id = f.id and fv.version = m.version
  where vs.id = s and vs.account_id = vdr.me()
    and (vdr.can_room(f.room_id) or (f.status = 'published' and vdr.can_view_file(f.id)))
$$;

create or replace function publish_file(f uuid, make_public boolean) returns file_status
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare fl file; st file_status;
begin
  select * into fl from file where id = f for update;
  if not found or not can_room(fl.room_id) then raise exception 'not allowed' using errcode = '42501'; end if;
  if not can('files.publish') then raise exception 'Your role cannot publish or unpublish files' using errcode = '42501'; end if;
  if fl.status not in ('unpublished', 'review', 'published') or fl.storage_key is null then
    raise exception 'this file cannot be published' using errcode = '22023';
  end if;
  st := case when make_public then 'published' else 'unpublished' end;
  update file set status = st, published_at = case when make_public then now() end where id = f;
  if make_public then perform ensure_spare(f); end if;
  perform log(case when make_public then 'file.published' else 'file.unpublished' end, fl.room_id, jsonb_build_object('file', f, 'name', fl.name));
  insert into portal_outbox (room_id, event)
    values (fl.room_id, jsonb_build_object('type', case when make_public then 'file.published' else 'file.unpublished' end, 'file', fl.name, 'at', now()));
  return st;
end $$;

-- A new version needs the permission for where it came from: an upload, a redaction or an edit.
create or replace function add_version(f uuid, p_pages int, p_bytes bigint, p_sha bytea, p_storage_key text, p_wrapped bytea,
                                       p_aad text, p_report jsonb, p_source text, p_note text)
  returns int language plpgsql security definer set search_path = vdr, pg_temp as $$
declare fl file; v int;
begin
  select * into fl from file where id = f for update;
  if not found or not can_room(fl.room_id) then raise exception 'not allowed' using errcode = '42501'; end if;
  if not can(case p_source when 'redaction' then 'files.redact' when 'edit' then 'files.edit' else 'files.upload' end) then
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
  update job set status = 'cancelled' where file_id = f and status = 'queued'
    and (payload->>'copy')::uuid in (select id from marked_copy where file_id = f and version < v and account_id is null);
  update marked_copy set status = 'retired' where file_id = f and version < v and account_id is null and status in ('queued', 'ready', 'failed');
  if fl.status = 'published' then
    perform ensure_spare(f);
    insert into portal_outbox (room_id, event)
      values (fl.room_id, jsonb_build_object('type', 'file.updated', 'file', fl.name, 'version', v, 'at', now()));
  end if;
  perform log('file.version_added', fl.room_id, jsonb_build_object('file', f, 'name', fl.name, 'version', v, 'source', p_source, 'note', p_note));
  return v;
end $$;

create or replace function set_original(f uuid, v int, p_kind text, p_storage_key text, p_wrapped bytea, p_aad text,
                                        p_bytes bigint, p_sha bytea)
  returns void language plpgsql security definer set search_path = vdr, pg_temp as $$
declare r uuid := file_room(f);
begin
  if not (can_in_room('files.upload', r) or can_in_room('files.edit', r)
          or (can_in_room('files.create', r) and v = 1 and exists (select 1 from file where id = f and uploaded_by = me()))
          or (not is_staff() and v = 1 and exists (select 1 from file where id = f and uploaded_by = me()))) then
    raise exception 'not allowed' using errcode = '42501';
  end if;
  insert into file_original (file_id, version, kind, storage_key, wrapped_key, aad, bytes, sha256)
    values (f, v, lower(p_kind), p_storage_key, p_wrapped, p_aad, p_bytes, p_sha);
end $$;

create or replace function edit_grant(f uuid, p_session_hash bytea, p_token_hash bytea, p_origin text, p_minutes int)
  returns timestamptz language plpgsql security definer set search_path = vdr, pg_temp as $$
declare ends timestamptz;
begin
  if not can_in_room('files.edit', file_room(f)) then raise exception 'Your role cannot edit files' using errcode = '42501'; end if;
  if not exists (select 1 from session s where s.token_hash = p_session_hash and s.account_id = me()
                 and s.revoked_at is null and s.expires_at > now()) then
    raise exception 'not allowed' using errcode = '42501';
  end if;
  delete from edit_token where expires_at < now();
  ends := now() + make_interval(mins => least(greatest(p_minutes, 5), 600));
  insert into edit_token (token_hash, account_id, file_id, session_hash, origin, expires_at)
    values (p_token_hash, me(), f, p_session_hash, p_origin, ends);
  perform log('file.edit_opened', (select room_id from file where id = f), jsonb_build_object('file', f));
  return ends;
end $$;

-- An editor token stops working the moment its holder loses editing or the room.
create or replace function edit_token_check(p_token_hash bytea, f uuid)
  returns table (account_id uuid, origin text, expires_at timestamptz, created_at timestamptz)
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select t.account_id, t.origin, t.expires_at, t.created_at
  from edit_token t
  join session s on s.token_hash = t.session_hash
  join account a on a.id = t.account_id
  join file fl on fl.id = t.file_id
  where t.token_hash = p_token_hash and t.file_id = f and t.expires_at > now()
    and s.revoked_at is null and s.expires_at > now()
    and a.is_staff and a.status = 'active' and fl.status not in ('removed', 'blocked', 'checking')
    and vdr.acct_can(t.account_id, 'files.edit') and vdr.acct_can_room(t.account_id, fl.room_id)
$$;

-- Same as 007, for people with oversight in the room.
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
  where vdr.can_in_room('oversight.activity', r) and not a.is_staff and cardinality(w.reasons) > 0
  order by w.started_at desc
$$;

-- When a room last saw activity, for the rooms list. Only a time, so anyone in the room may know it.
create function room_last_activity(r uuid) returns timestamptz language sql stable security definer set search_path = vdr, pg_temp as
  $$ select case when vdr.can_room(r) then (select max(at) from vdr.audit where room_id = r) end $$;

-- A new room with the folder template from the settings, in one step. The creator is added to it
-- (trigger room_creator_joins), so a person limited to their own rooms keeps the rooms they make.
create function create_room(p_name text, p_kind text, p_portal text default null) returns uuid
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare s app_settings; rid uuid; names text[]; inbox text; k int := 0; n text;
begin
  if not can('rooms.create') then raise exception 'Your role cannot create rooms' using errcode = '42501'; end if;
  if p_kind is null or p_kind not in ('deal', 'investor') then raise exception 'kind must be deal or investor' using errcode = '22023'; end if;
  if length(btrim(coalesce(p_name, ''))) not between 1 and 120 then raise exception 'Enter a name' using errcode = '22023'; end if;
  select * into s from app_settings;
  if p_kind = 'deal' then names := s.deal_folders; inbox := s.deal_upload_folder;
  else names := s.investor_folders; inbox := s.investor_upload_folder; end if;
  insert into room (name, kind, stage, portal_deal_id, created_by) values (btrim(p_name), p_kind, 'Setting up', p_portal, me()) returning id into rid;
  foreach n in array names loop
    insert into folder (room_id, name, position, is_inbox) values (rid, n, k, coalesce(n = inbox, false));
    k := k + 1;
  end loop;
  perform log('room.created', rid, jsonb_build_object('name', btrim(p_name)));
  return rid;
end $$;

-- A new, empty document made in the browser. Creating files is its own permission, apart from
-- uploading and from editing; the row starts as 'checking' like an upload, and file_checked()
-- finishes it once the blank document has been through the checks.
create function create_document(p_room uuid, p_folder uuid, p_name text, p_kind text, p_bytes bigint) returns uuid
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare fid uuid;
begin
  if not can_room(p_room) then raise exception 'not allowed' using errcode = '42501'; end if;
  if not can('files.create') then raise exception 'Your role cannot create new files' using errcode = '42501'; end if;
  if not exists (select 1 from folder where id = p_folder and room_id = p_room) then raise exception 'not allowed' using errcode = '42501'; end if;
  insert into file (room_id, folder_id, name, kind, bytes, uploaded_by) values (p_room, p_folder, p_name, p_kind, p_bytes, me()) returning id into fid;
  return fid;
end $$;

-- Invite someone outside Surge to a group: finds or makes their firm and account, adds them, logs
-- it. A Surge address is refused. A scoped person may invite to their own rooms only, and an
-- account invisible to them (in another room) is still found here without showing it to them.
create function invite_member(g uuid, p_email citext, p_name text, p_org_name text) returns uuid
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare r uuid := group_room(g); acc account; o uuid; mid uuid; gname text;
begin
  if r is null or not can_room(r) then raise exception 'not allowed' using errcode = '42501'; end if;
  if not can('people.invite') then raise exception 'Your role cannot invite people' using errcode = '42501'; end if;
  select * into acc from account where email = p_email;
  if found and acc.is_staff then
    raise exception 'That address is on the Surge team. Add them to the room under Surge team instead' using errcode = '22023';
  end if;
  if not found then
    insert into org (name, domain) values (p_org_name, split_part(p_email, '@', 2)) on conflict (domain) do nothing;
    select id into o from org where domain = split_part(p_email, '@', 2);
    insert into account (email, name, org_id) values (p_email, p_name, o) returning * into acc;
  end if;
  insert into membership (group_id, account_id, invited_by) values (g, acc.id, me())
    on conflict (group_id, account_id) do update set status = case when membership.status = 'removed' then 'invited' else membership.status end
    returning id into mid;
  select name into gname from room_group where id = g;
  perform log('member.invited', r, jsonb_build_object('email', p_email, 'group', gname));
  return mid;
end $$;

create function terms_ask_again(r uuid) returns int language plpgsql security definer set search_path = vdr, pg_temp as $$
declare n int;
begin
  if not can_room(r) then raise exception 'not allowed' using errcode = '42501'; end if;
  if not can('rooms.settings') then raise exception 'Your role cannot change room settings' using errcode = '42501'; end if;
  update membership m set terms_accepted_at = null from room_group g
   where g.id = m.group_id and g.room_id = r and g.requires_terms and m.status = 'active' and m.terms_accepted_at is not null;
  get diagnostics n = row_count;
  perform log('terms.ask_again', r, jsonb_build_object('people', n));
  return n;
end $$;

-- ---------------------------------------------------------------- the Surge team, with roles and rooms
create function room_names(ids uuid[]) returns jsonb language sql stable security definer set search_path = vdr, pg_temp as
  $$ select coalesce(jsonb_agg(name order by lower(name)), '[]') from vdr.room where id = any(ids) $$;
create function rooms_of(acc uuid) returns uuid[] language sql stable security definer set search_path = vdr, pg_temp as
  $$ select coalesce(array_agg(room_id order by room_id), '{}') from vdr.room_staff where account_id = acc $$;

drop function staff_list();
create function staff_list()
  returns table (id uuid, name text, email citext, role text, role_name text, all_rooms boolean, rooms int, room_ids uuid[],
                 status text, created_at timestamptz, last_signin_at timestamptz, live_sessions int)
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select a.id, a.name, a.email, a.role, r.name, a.role = 'admin' or a.all_rooms,
         (select count(*)::int from room_staff s where s.account_id = a.id),
         case when vdr.is_admin() then vdr.rooms_of(a.id) end,     -- which rooms, only to Admins; others see the count
         a.status, a.created_at,
         (select max(s.created_at) from session s where s.account_id = a.id),
         (select count(*)::int from session s where s.account_id = a.id and s.revoked_at is null and s.expires_at > now()
            and s.last_seen_at > now() - make_interval(mins => (select idle_minutes from app_settings)))
  from account a join staff_role r on r.id = a.role
  where a.is_staff and vdr.is_staff()
  order by a.status, lower(a.name)
$$;

-- Set which rooms someone works in: all of them, or exactly the given list.
create function set_rooms_core(a uuid, p_all boolean, p_rooms uuid[]) returns void
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare acc account; before_rooms uuid[]; after_rooms uuid[];
begin
  select * into acc from account where id = a and is_staff for update;
  if not found then raise exception 'not allowed' using errcode = '42501'; end if;
  if acc.role = 'admin' and not p_all then raise exception 'Admins always have every room' using errcode = '22023'; end if;
  if p_rooms is not null and exists (select 1 from unnest(p_rooms) x where not exists (select 1 from room where id = x)) then
    raise exception 'One of those rooms does not exist' using errcode = '22023';
  end if;
  before_rooms := rooms_of(a);
  if p_rooms is not null then
    delete from room_staff where account_id = a and room_id <> all(p_rooms);
    insert into room_staff (room_id, account_id, added_by) select distinct x, a, me() from unnest(p_rooms) x on conflict do nothing;
  end if;
  update account set all_rooms = p_all where id = a;
  after_rooms := rooms_of(a);
  if acc.all_rooms is distinct from p_all or before_rooms is distinct from after_rooms then
    perform log('staff.rooms_changed', null, jsonb_build_object('account', a, 'email', acc.email, 'name', acc.name,
      'from', jsonb_build_object('all_rooms', acc.all_rooms, 'rooms', room_names(before_rooms)),
      'to', jsonb_build_object('all_rooms', p_all, 'rooms', room_names(after_rooms))));
  end if;
end $$;

drop function staff_add(citext, text, text);
create function staff_add(p_email citext, p_name text, p_role text, p_all_rooms boolean default true, p_rooms uuid[] default '{}') returns uuid
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare acc account; new_id uuid; rname text;
begin
  if not is_admin() then raise exception 'Only an admin can change the Surge team' using errcode = '42501'; end if;
  select name into rname from staff_role where id = p_role;
  if rname is null then raise exception 'Pick a role' using errcode = '22023'; end if;
  if length(btrim(coalesce(p_name, ''))) not between 1 and 120 then raise exception 'Enter a name' using errcode = '22023'; end if;
  if p_role = 'admin' then p_all_rooms := true; end if;
  if not p_all_rooms and coalesce(cardinality(p_rooms), 0) = 0 then
    raise exception 'Pick at least one room, or give them all rooms' using errcode = '22023';
  end if;
  select * into acc from account where email = p_email;
  if found and acc.is_staff then raise exception 'That person is already on the Surge team' using errcode = '22023'; end if;
  if found then
    raise exception 'That address belongs to an outside person in a room. Use their Surge address instead' using errcode = '22023';
  end if;
  insert into account (email, name, org_id, is_staff, role, all_rooms) values (p_email, btrim(p_name), my_org(), true, p_role, p_all_rooms)
    returning id into new_id;
  if not p_all_rooms then
    if exists (select 1 from unnest(p_rooms) x where not exists (select 1 from room where id = x)) then
      raise exception 'One of those rooms does not exist' using errcode = '22023';
    end if;
    insert into room_staff (room_id, account_id, added_by) select distinct x, new_id, me() from unnest(p_rooms) x;
  end if;
  perform log('staff.added', null, jsonb_build_object('account', new_id, 'email', p_email, 'name', btrim(p_name), 'role', p_role,
    'role_name', rname, 'all_rooms', p_all_rooms, 'rooms', case when p_all_rooms then '[]'::jsonb else room_names(p_rooms) end));
  return new_id;
end $$;

-- Only Admins change anyone's role; nobody changes their own; at least one active Admin remains.
create or replace function staff_set_role(a uuid, p_role text) returns void
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare acc account; old_name text; new_name text;
begin
  if not is_admin() then raise exception 'Only an admin can change the Surge team' using errcode = '42501'; end if;
  select name into new_name from staff_role where id = p_role;
  if new_name is null then raise exception 'Pick a role' using errcode = '22023'; end if;
  select * into acc from account where id = a and is_staff for update;
  if not found then raise exception 'not allowed' using errcode = '42501'; end if;
  if a = me() then raise exception 'You cannot change your own role. Ask another admin' using errcode = '22023'; end if;
  if acc.role = p_role then return; end if;
  select name into old_name from staff_role where id = acc.role;
  update account set role = p_role where id = a;
  if not exists (select 1 from account where is_staff and role = 'admin' and status = 'active') then
    raise exception 'At least one active Admin must remain' using errcode = '22023';
  end if;
  perform log('staff.role_changed', null, jsonb_build_object('account', a, 'email', acc.email, 'name', acc.name,
    'from', acc.role, 'to', p_role, 'from_name', old_name, 'to_name', new_name));
end $$;

create or replace function staff_set_status(a uuid, p_status text) returns void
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
  if not exists (select 1 from account where is_staff and role = 'admin' and status = 'active') then
    raise exception 'At least one active Admin must remain' using errcode = '22023';
  end if;
  if p_status = 'disabled' then
    update session set revoked_at = now() where account_id = a and revoked_at is null;
    get diagnostics ended = row_count;
    delete from login_code where email = acc.email;
  end if;
  perform log(case when p_status = 'disabled' then 'staff.disabled' else 'staff.enabled' end, null,
              jsonb_build_object('account', a, 'email', acc.email, 'sessions_ended', coalesce(ended, 0)));
end $$;

create function staff_set_rooms(a uuid, p_all boolean, p_rooms uuid[] default null) returns void
  language plpgsql security definer set search_path = vdr, pg_temp as $$
begin
  if not is_admin() then raise exception 'Only an admin can change the Surge team' using errcode = '42501'; end if;
  if p_all is null then raise exception 'Choose all rooms or some rooms' using errcode = '22023'; end if;
  if not p_all and coalesce(cardinality(p_rooms), 0) = 0 then
    raise exception 'Pick at least one room, or give them all rooms' using errcode = '22023';
  end if;
  perform set_rooms_core(a, p_all, p_rooms);
end $$;

-- Add or take one teammate off one room, from the room's own People tab. Logged in that room.
create function room_staff_add(r uuid, a uuid) returns void language plpgsql security definer set search_path = vdr, pg_temp as $$
declare acc account;
begin
  if not is_admin() then raise exception 'Only an admin can change who on the Surge team works in a room' using errcode = '42501'; end if;
  if not exists (select 1 from room where id = r) then raise exception 'not allowed' using errcode = '42501'; end if;
  select * into acc from account where id = a and is_staff;
  if not found then raise exception 'Only someone on the Surge team can be added to a room this way' using errcode = '22023'; end if;
  insert into room_staff (room_id, account_id, added_by) values (r, a, me()) on conflict do nothing;
  if found then perform log('room.staff_added', r, jsonb_build_object('account', a, 'email', acc.email, 'name', acc.name)); end if;
end $$;
create function room_staff_remove(r uuid, a uuid) returns void language plpgsql security definer set search_path = vdr, pg_temp as $$
declare acc account;
begin
  if not is_admin() then raise exception 'Only an admin can change who on the Surge team works in a room' using errcode = '42501'; end if;
  select * into acc from account where id = a and is_staff;
  if not found then raise exception 'not allowed' using errcode = '42501'; end if;
  if not acc.all_rooms and acc.role <> 'admin' and (select count(*) from room_staff where account_id = a) = 1
     and exists (select 1 from room_staff where account_id = a and room_id = r) then
    raise exception 'This is their only room. Give them another room first, or disable their account' using errcode = '22023';
  end if;
  delete from room_staff where room_id = r and account_id = a;
  if found then perform log('room.staff_removed', r, jsonb_build_object('account', a, 'email', acc.email, 'name', acc.name)); end if;
end $$;

-- Staff who can work in one room: Admins, people with all rooms, and people added to it.
create function room_team(r uuid)
  returns table (id uuid, name text, email citext, role text, role_name text, all_rooms boolean, added_at timestamptz, status text)
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select a.id, a.name, a.email, a.role, sr.name, a.role = 'admin' or a.all_rooms, s.added_at, a.status
  from account a join staff_role sr on sr.id = a.role left join room_staff s on s.room_id = r and s.account_id = a.id
  where vdr.can_room(r) and a.is_staff and a.status = 'active' and (a.role = 'admin' or a.all_rooms or s.account_id is not null)
  order by (a.role = 'admin' or a.all_rooms), lower(a.name)
$$;

-- ---------------------------------------------------------------- roles, managed by Admins
create function role_create(p_name text, p_perms text[]) returns text language plpgsql security definer set search_path = vdr, pg_temp as $$
declare rid text; n text := btrim(coalesce(p_name, ''));
begin
  if not is_admin() then raise exception 'Only an admin can change roles' using errcode = '42501'; end if;
  if length(n) not between 1 and 60 then raise exception 'Give the role a name of up to 60 characters' using errcode = '22023'; end if;
  if exists (select 1 from staff_role where lower(name) = lower(n)) then raise exception 'There is already a role called %', n using errcode = '22023'; end if;
  if not perms_ok(p_perms) then raise exception 'Unknown permission' using errcode = '22023'; end if;
  insert into staff_role (name, perms, created_by) values (n, p_perms, me()) returning id into rid;
  perform log('role.created', null, jsonb_build_object('role', rid, 'name', n, 'perms', p_perms));
  return rid;
end $$;

create function role_update(p_id text, p_name text, p_perms text[]) returns void language plpgsql security definer set search_path = vdr, pg_temp as $$
declare r staff_role; n text := btrim(coalesce(p_name, ''));
begin
  if not is_admin() then raise exception 'Only an admin can change roles' using errcode = '42501'; end if;
  select * into r from staff_role where id = p_id for update;
  if not found then raise exception 'not allowed' using errcode = '42501'; end if;
  if r.builtin then raise exception 'Built-in roles cannot be changed. Duplicate it and change the copy' using errcode = '22023'; end if;
  if length(n) not between 1 and 60 then raise exception 'Give the role a name of up to 60 characters' using errcode = '22023'; end if;
  if exists (select 1 from staff_role where lower(name) = lower(n) and id <> p_id) then raise exception 'There is already a role called %', n using errcode = '22023'; end if;
  if not perms_ok(p_perms) then raise exception 'Unknown permission' using errcode = '22023'; end if;
  if (r.name, r.perms) is not distinct from (n, p_perms) then return; end if;
  update staff_role set name = n, perms = p_perms, updated_by = me(), updated_at = now() where id = p_id;
  perform log('role.changed', null, jsonb_build_object('role', p_id, 'name', n,
    'from', jsonb_build_object('name', r.name, 'perms', r.perms), 'to', jsonb_build_object('name', n, 'perms', p_perms),
    'people', (select count(*) from account where role = p_id and is_staff)));
end $$;

create function role_delete(p_id text) returns void language plpgsql security definer set search_path = vdr, pg_temp as $$
declare r staff_role; n int;
begin
  if not is_admin() then raise exception 'Only an admin can change roles' using errcode = '42501'; end if;
  select * into r from staff_role where id = p_id for update;
  if not found then raise exception 'not allowed' using errcode = '42501'; end if;
  if r.builtin then raise exception 'Built-in roles cannot be deleted' using errcode = '22023'; end if;
  select count(*) into n from account where role = p_id;
  if n > 0 then
    raise exception '% % this role. Give them another role first', n, case when n = 1 then 'person holds' else 'people hold' end using errcode = '22023';
  end if;
  delete from staff_role where id = p_id;
  perform log('role.deleted', null, jsonb_build_object('role', p_id, 'name', r.name, 'perms', r.perms));
end $$;

-- ---------------------------------------------------------------- grants
grant select on staff_role, room_staff to vdr_app;
revoke execute on function room_staff_is_staff(), room_creator_joins(), room_change_check(), group_change_check(),
       membership_change_check(), folder_change_check(), folder_perm_same_room(), file_change_check(), thread_same_room(),
       set_rooms_core(uuid, boolean, uuid[]) from public;
revoke execute on function create_room(text, text, text), create_document(uuid, uuid, text, text, bigint), invite_member(uuid, citext, text, text), terms_ask_again(uuid),
       staff_list(), staff_add(citext, text, text, boolean, uuid[]), staff_set_rooms(uuid, boolean, uuid[]),
       room_staff_add(uuid, uuid), room_staff_remove(uuid, uuid), room_team(uuid),
       role_create(text, text[]), role_update(text, text, text[]), role_delete(text), room_last_activity(uuid) from public;
grant execute on function create_room(text, text, text), create_document(uuid, uuid, text, text, bigint), invite_member(uuid, citext, text, text), terms_ask_again(uuid),
      staff_list(), staff_add(citext, text, text, boolean, uuid[]), staff_set_rooms(uuid, boolean, uuid[]),
      room_staff_add(uuid, uuid), room_staff_remove(uuid, uuid), room_team(uuid),
      role_create(text, text[]), role_update(text, text, text[]), role_delete(text), room_last_activity(uuid) to vdr_app;
-- The yes/no helpers (can, can_room, can_in_room, my_perms, staff_rooms, *_room, staff_sees_*) stay
-- callable by everyone: policies evaluate them as whoever is asking, the worker included, and each
-- answers only about the person asking or a row they already reached.
