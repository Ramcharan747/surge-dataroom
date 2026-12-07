set search_path = vdr, public;

-- Files v2 (12-13 Nov 2026): Notion-style sharing. Access can end on a date per folder entry,
-- and people outside Surge can ask for a whole folder or for Edit on a file.

-- ---------------------------------------------------------------- end dates on folder entries
-- An entry past its end date counts as if it were not there: the folder above decides again.
alter table folder_perm add column ends_at timestamptz;
alter table folder_person_perm add column ends_at timestamptz;

create or replace function folder_level_core(fo uuid, acc uuid, grps uuid[]) returns access_level
  language plpgsql stable security definer set search_path = vdr, pg_temp as $$
declare rm uuid; lvl access_level;
begin
  select room_id into rm from folder where id = fo and removed_at is null;
  if not found then return null; end if;
  if not exists (select 1 from room_group g where g.id = any(grps) and g.room_id = rm) then return null; end if;
  if acc is not null then
    select p.level into lvl from folder_chain(fo) c join folder_person_perm p on p.folder_id = c.id and p.account_id = acc
     where p.ends_at is null or p.ends_at > now()
     order by c.depth limit 1;
    if found then return lvl; end if;
  end if;
  select max(n.level) into lvl from (
    select distinct on (p.group_id) p.level from folder_chain(fo) c join folder_perm p on p.folder_id = c.id
     where p.group_id = any(grps) and (p.ends_at is null or p.ends_at > now()) order by p.group_id, c.depth) n;
  return lvl;
end $$;

create or replace function folder_edit_core(fo uuid, acc uuid, grps uuid[]) returns boolean
  language plpgsql stable security definer set search_path = vdr, pg_temp as $$
declare e boolean;
begin
  if folder_level_core(fo, acc, grps) is distinct from 'view' then return false; end if;
  if acc is not null then
    select p.can_edit into e from folder_chain(fo) c join folder_person_perm p on p.folder_id = c.id and p.account_id = acc
     where p.ends_at is null or p.ends_at > now()
     order by c.depth limit 1;
    if found then return e; end if;
  end if;
  return coalesce((select bool_or(n.can_edit) from (
    select distinct on (p.group_id) p.level, p.can_edit from folder_chain(fo) c join folder_perm p on p.folder_id = c.id
     where p.group_id = any(grps) and (p.ends_at is null or p.ends_at > now()) order by p.group_id, c.depth) n where n.level = 'view'), false);
end $$;

-- Where a firm's access on a folder comes from: the nearest folder (this one or above) with an
-- entry for it. Staff only, like folder_group_level.
create function folder_group_source(fo uuid, g uuid) returns uuid language sql stable security definer set search_path = vdr, pg_temp as $$
  select case when vdr.is_staff() then (
    select c.id from vdr.folder_chain(fo) c join vdr.folder_perm p on p.folder_id = c.id
     where p.group_id = g and (p.ends_at is null or p.ends_at > now()) order by c.depth limit 1) end
$$;
create function folder_person_source(fo uuid, acc uuid) returns uuid language sql stable security definer set search_path = vdr, pg_temp as $$
  select case when vdr.is_staff() then (
    select c.id from vdr.folder_chain(fo) c join vdr.folder_person_perm p on p.folder_id = c.id
     where p.account_id = acc and (p.ends_at is null or p.ends_at > now()) order by c.depth limit 1) end
$$;

-- ---------------------------------------------------------------- access requests
create table access_request (
  id uuid primary key default gen_random_uuid(),
  room_id uuid not null references room on delete cascade,
  file_id uuid references file on delete cascade,
  folder_id uuid references folder on delete cascade,
  account_id uuid not null references account on delete cascade,
  want text not null check (want in ('view', 'edit')),
  note text check (length(note) <= 1000),
  status text not null default 'open' check (status in ('open', 'approved', 'declined')),
  granted text check (granted in ('view', 'edit')),
  message text check (length(message) <= 1000),
  decided_by uuid references account,
  decided_at timestamptz,
  created_at timestamptz not null default now(),
  check (num_nonnulls(file_id, folder_id) = 1)
);
create unique index access_request_one_open on access_request (account_id, coalesce(file_id, folder_id)) where status = 'open';
create index access_request_room on access_request (room_id, status);
alter table access_request enable row level security;
create policy own_read on access_request for select using (account_id = me());
create policy staff_read on access_request for select using (can_room(room_id));
create policy staff_decide on access_request for update using (can_in_room('people.access', room_id)) with check (can_in_room('people.access', room_id));
grant select, update on access_request to vdr_app;

-- Ask for a folder or a file. Only someone already in that room may ask; anyone else, and anything
-- that does not exist, gets the same empty answer, so the request tells them nothing. The answer
-- carries what the email to Surge needs (the room's creator is told), since the asker cannot read
-- staff accounts themselves.
create function request_access(fi uuid, fo uuid, p_want text, p_note text)
  returns table (id uuid, notify_email citext, notify_name text, person_name text, person_org text, item_name text, room_name text)
  language plpgsql volatile security definer set search_path = vdr, pg_temp as $$
declare rm uuid; rid uuid; nm text;
begin
  if vdr.is_staff() or vdr.me() is null or num_nonnulls(fi, fo) <> 1 or p_want not in ('view', 'edit') then return; end if;
  if fi is not null then
    select f.room_id, f.name into rm, nm from file f where f.id = fi and f.status <> 'removed';
  else
    select f.room_id, f.name into rm, nm from folder f where f.id = fo and f.removed_at is null;
  end if;
  if rm is null or not exists (select 1 from membership m join room_group g on g.id = m.group_id
                               where m.account_id = vdr.me() and g.room_id = rm and m.status in ('invited', 'active')) then
    return;
  end if;
  select r.id into rid from access_request r where r.account_id = vdr.me() and coalesce(r.file_id, r.folder_id) = coalesce(fi, fo) and r.status = 'open';
  if found then
    update access_request r set note = nullif(btrim(p_note), ''), want = p_want, created_at = now() where r.id = rid;
  else
    insert into access_request (room_id, file_id, folder_id, account_id, want, note)
      values (rm, fi, fo, vdr.me(), p_want, nullif(btrim(p_note), '')) returning access_request.id into rid;
  end if;
  perform vdr.log('access.requested', rm, jsonb_build_object('request', rid, 'file', fi, 'folder', fo, 'want', p_want));
  return query select rid, s.email, s.name, a.name, o.name, nm, r.name
    from room r left join account s on s.id = r.created_by, account a left join org o on o.id = a.org_id
    where r.id = rm and a.id = vdr.me();
end $$;

revoke execute on function folder_group_source(uuid, uuid), folder_person_source(uuid, uuid), request_access(uuid, uuid, text, text) from public;
grant execute on function folder_group_source(uuid, uuid), folder_person_source(uuid, uuid), request_access(uuid, uuid, text, text) to vdr_app;
