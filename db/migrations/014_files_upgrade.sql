-- 014: subfolders, one person set apart from their firm, marked-PDF downloads per folder, folder and
-- room alerts, stars, recent files, the portfolio company room type and a time zone per person.
-- The plan and the reasons are in docs/FILES_UPGRADE.md.
set search_path = vdr, public;

-- ---------------------------------------------------------------- subfolders
alter table folder add column parent_id uuid references folder,
                   add column downloads boolean,              -- null: as the folder above (a top folder: off)
                   add column removed_at timestamptz;         -- an empty folder that was deleted
create index folder_parent on folder (parent_id);

-- A folder and the folders above it, nearest first (depth 0 is the folder itself).
create function folder_chain(fo uuid) returns table (id uuid, depth int)
  language sql stable security definer set search_path = vdr, pg_temp as $$
  with recursive up(id, parent_id, depth) as (
    select f.id, f.parent_id, 0 from vdr.folder f where f.id = fo
    union all
    select f.id, f.parent_id, up.depth + 1 from vdr.folder f join up on f.id = up.parent_id where up.depth < 10)
  select up.id, up.depth from up
$$;

-- A subfolder stays in its room, never goes inside itself, and the tree is at most four levels.
create function folder_tree_check() returns trigger language plpgsql security definer set search_path = vdr, pg_temp as $$
declare above int; below int;
begin
  if new.parent_id is null then return new; end if;
  if not exists (select 1 from folder where id = new.parent_id and room_id = new.room_id and removed_at is null) then
    raise exception 'That folder is not in this room' using errcode = '22023';
  end if;
  if exists (select 1 from folder_chain(new.parent_id) c where c.id = new.id) then
    raise exception 'A folder cannot go inside itself' using errcode = '22023';
  end if;
  select max(depth) into above from folder_chain(new.parent_id);
  with recursive d(id, h) as (select new.id, 0 union all select f.id, d.h + 1 from folder f join d on f.parent_id = d.id where d.h < 10)
    select max(h) into below from d;
  if above + 1 + coalesce(below, 0) > 3 then
    raise exception 'Folders go at most four levels deep' using errcode = '22023';
  end if;
  return new;
end $$;
create trigger folder_tree_check before insert or update of parent_id on folder for each row execute function folder_tree_check();

-- ---------------------------------------------------------------- access through the tree
-- A folder_perm row with no level is an explicit "No access" (on a subfolder). No row at all
-- means "same as the folder above".
alter table folder_perm alter column level drop not null;
alter table folder_perm drop constraint edit_is_view;
alter table folder_perm add constraint edit_is_view check (not can_edit or coalesce(level = 'view', false));

-- One person set differently from their firm on a folder (and the folders under it).
create table folder_person_perm (
  folder_id uuid not null references folder on delete cascade,
  account_id uuid not null references account on delete cascade,
  level access_level,                            -- null: no access here
  can_edit boolean not null default false,
  set_by uuid references account,
  set_at timestamptz not null default now(),
  primary key (folder_id, account_id),
  constraint person_edit_is_view check (not can_edit or coalesce(level = 'view', false))
);
alter table folder_person_perm enable row level security;
create policy staff_read on folder_person_perm for select using (can_room(folder_room(folder_id)));
create policy staff_write on folder_person_perm for all using (can_in_room('people.access', folder_room(folder_id)))
  with check (can_in_room('people.access', folder_room(folder_id)));
grant select, insert, update, delete on folder_person_perm to vdr_app;

create function folder_person_in_room() returns trigger language plpgsql security definer set search_path = vdr, pg_temp as $$
begin
  if not exists (select 1 from folder f join room_group g on g.room_id = f.room_id join membership m on m.group_id = g.id
                 where f.id = new.folder_id and m.account_id = new.account_id and m.status <> 'removed') then
    raise exception 'That person is not in this room' using errcode = '22023';
  end if;
  return new;
end $$;
create trigger folder_person_in_room before insert or update on folder_person_perm for each row execute function folder_person_in_room();

-- The single rule for folders. For one person (acc, may be null) with these groups:
--   1. an entry for the person on the folder or the nearest folder above it decides;
--   2. otherwise each group's nearest entry counts (no level = no access), and the highest wins.
-- Internal: not callable by the API role.
create function folder_level_core(fo uuid, acc uuid, grps uuid[]) returns access_level
  language plpgsql stable security definer set search_path = vdr, pg_temp as $$
declare rm uuid; lvl access_level;
begin
  select room_id into rm from folder where id = fo and removed_at is null;
  if not found then return null; end if;
  if not exists (select 1 from room_group g where g.id = any(grps) and g.room_id = rm) then return null; end if;
  if acc is not null then
    select p.level into lvl from folder_chain(fo) c join folder_person_perm p on p.folder_id = c.id and p.account_id = acc
     order by c.depth limit 1;
    if found then return lvl; end if;
  end if;
  select max(n.level) into lvl from (
    select distinct on (p.group_id) p.level from folder_chain(fo) c join folder_perm p on p.folder_id = c.id
     where p.group_id = any(grps) order by p.group_id, c.depth) n;
  return lvl;
end $$;

-- Whether that person may edit files of the folder (when the file itself says nothing). Read the
-- same way: the person's nearest entry, otherwise any group whose nearest entry is Edit.
create function folder_edit_core(fo uuid, acc uuid, grps uuid[]) returns boolean
  language plpgsql stable security definer set search_path = vdr, pg_temp as $$
declare e boolean;
begin
  if folder_level_core(fo, acc, grps) is distinct from 'view' then return false; end if;
  if acc is not null then
    select p.can_edit into e from folder_chain(fo) c join folder_person_perm p on p.folder_id = c.id and p.account_id = acc
     order by c.depth limit 1;
    if found then return e; end if;
  end if;
  return coalesce((select bool_or(n.can_edit) from (
    select distinct on (p.group_id) p.level, p.can_edit from folder_chain(fo) c join folder_perm p on p.folder_id = c.id
     where p.group_id = any(grps) order by p.group_id, c.depth) n where n.level = 'view'), false);
end $$;

-- The doors of 001, now read through the tree.
create or replace function can_view(f uuid) returns boolean language sql stable security definer set search_path = vdr, pg_temp as
  $$ select coalesce(vdr.folder_level_core(f, vdr.me(), vdr.groups_of(vdr.me())) >= 'view', false) $$;
create or replace function can_upload(f uuid) returns boolean language sql stable security definer set search_path = vdr, pg_temp as
  $$ select coalesce(vdr.folder_level_core(f, vdr.me(), vdr.groups_of(vdr.me())) = 'upload', false) $$;
create or replace function my_level(f uuid) returns access_level language sql stable security definer set search_path = vdr, pg_temp as
  $$ select case when l >= 'view' then l end from (select vdr.folder_level_core(f, vdr.me(), vdr.groups_of(vdr.me())) as l) x $$;

-- Same as 008 with the folder part read through the tree (and so through a person's own entry).
create or replace function file_level_core(f uuid, acc uuid, grps uuid[]) returns access_level
  language plpgsql stable security definer set search_path = vdr, pg_temp as $$
declare fl record; st file_setting; p_hidden boolean; p_level access_level; g_hidden boolean; g_level access_level; inherited access_level;
begin
  select id, room_id, folder_id into fl from file where id = f;
  if not found then return null; end if;
  select * into st from file_setting where file_id = f;
  if st.access_ends_at is not null and st.access_ends_at <= now() then return null; end if;
  if not exists (select 1 from room_group g where g.id = any(grps) and g.room_id = fl.room_id) then return null; end if;
  if acc is not null then
    select p.hidden, case when p.ends_at is null or p.ends_at > now() then p.level end into p_hidden, p_level
      from file_perm p where p.file_id = f and p.account_id = acc;
    if coalesce(p_hidden, false) then return null; end if;
  end if;
  select coalesce(bool_or(p.hidden), false) into g_hidden from file_perm p where p.file_id = f and p.group_id = any(grps);
  if not g_hidden then
    select max(p.level) into g_level from file_perm p
      where p.file_id = f and p.group_id = any(grps) and not p.hidden and (p.ends_at is null or p.ends_at > now());
    if not coalesce(st.restricted, false) then
      inherited := folder_level_core(fl.folder_id, acc, grps);
      if inherited < 'view' then inherited := null; end if;
    end if;
  end if;
  return greatest(p_level, g_level, inherited);
end $$;

-- Same as 012 with the folder part read through the tree.
create or replace function file_edit_core(f uuid, acc uuid, grps uuid[]) returns boolean
  language plpgsql stable security definer set search_path = vdr, pg_temp as $$
declare fl record; st file_setting; p record;
begin
  if file_level_core(f, acc, grps) is distinct from 'view' then return false; end if;
  select id, folder_id into fl from file where id = f;
  select * into st from file_setting where file_id = f;
  if acc is not null then
    select x.can_edit into p from file_perm x where x.file_id = f and x.account_id = acc and not x.hidden and (x.ends_at is null or x.ends_at > now());
    if found then return p.can_edit; end if;
    -- set apart from the firm on the folder, and the file says nothing for the firm: the person's entry decides
    if not coalesce(st.restricted, false)
       and not exists (select 1 from file_perm e where e.file_id = f and e.group_id = any(grps) and not e.hidden and (e.ends_at is null or e.ends_at > now()))
       and exists (select 1 from folder_chain(fl.folder_id) c join folder_person_perm pp on pp.folder_id = c.id and pp.account_id = acc) then
      return folder_edit_core(fl.folder_id, acc, grps);
    end if;
  end if;
  return coalesce((
    select bool_or(case when e.file_id is not null then e.can_edit
                        else not coalesce(st.restricted, false) and folder_edit_core(fl.folder_id, null, array[g.id]) end)
    from unnest(grps) as g(id)
    left join file_perm e on e.file_id = f and e.group_id = g.id and not e.hidden and (e.ends_at is null or e.ends_at > now())), false);
end $$;

-- What one group has on a folder, for the access screens: 'upload', 'view', 'edit' or null. Staff only.
create function folder_group_level(fo uuid, g uuid) returns text language sql stable security definer set search_path = vdr, pg_temp as $$
  select case when not vdr.is_staff() then null
              when vdr.folder_edit_core(fo, null, array[g]) then 'edit'
              else vdr.folder_level_core(fo, null, array[g])::text end
$$;

-- Everyone in the room's firms and what each has on a folder. Staff only.
create function folder_people(fo uuid) returns table (account_id uuid, name text, email citext, org text, group_ids uuid[],
                                                       member_status text, level text, own text)
  language sql stable security definer set search_path = vdr, pg_temp as $$
  with fl as (select id, room_id from vdr.folder where id = fo and vdr.is_staff() and vdr.can_room(room_id)),
  people as (
    select m.account_id, array_agg(g.id) as gids,
           case when bool_or(m.status = 'active' and m.terms_accepted_at is not null) then 'active'
                when bool_or(m.status = 'paused') then 'paused' else 'invited' end as member_status
    from vdr.membership m join vdr.room_group g on g.id = m.group_id join fl on g.room_id = fl.room_id
    where m.status <> 'removed'
    group by m.account_id)
  select a.id, a.name, a.email, o.name, p.gids, p.member_status,
         case when vdr.folder_edit_core(fo, a.id, p.gids) then 'edit' else vdr.folder_level_core(fo, a.id, p.gids)::text end,
         (select case when x.can_edit then 'edit' when x.level is null then 'none' else x.level::text end
            from vdr.folder_person_perm x where x.folder_id = fo and x.account_id = a.id)
  from people p join vdr.account a on a.id = p.account_id join vdr.org o on o.id = a.org_id
  order by o.name, a.name
$$;

-- ---------------------------------------------------------------- downloads (marked PDF)
create function folder_downloads(fo uuid) returns boolean language sql stable security definer set search_path = vdr, pg_temp as $$
  select coalesce((select f.downloads from vdr.folder_chain(fo) c join vdr.folder f on f.id = c.id
                   where f.downloads is not null order by c.depth limit 1), false)
$$;
-- Staff: any file of a room they work in (they get the original). Outside people: a published file
-- they can open, in a folder with downloads on, or given Download on the file itself.
create function my_file_can_download(f uuid) returns boolean language sql stable security definer set search_path = vdr, pg_temp as $$
  select case when vdr.is_staff() then vdr.can_room(vdr.file_room(f))
              else coalesce((select status from vdr.file where id = f) = 'published', false)
                   and coalesce((select l >= 'download_marked' or (l >= 'view' and vdr.folder_downloads(fi.folder_id))
                                 from vdr.file fi, lateral (select vdr.file_level_core(f, vdr.me(), vdr.groups_of(vdr.me())) as l) x
                                 where fi.id = f), false) end
$$;

-- ---------------------------------------------------------------- alerts (staff)
-- "Email me when someone opens a file / downloads / uploads", on a folder (and its subfolders) or
-- on the whole room. Only what people outside Surge do sends an email.
create table alert (
  id uuid primary key default gen_random_uuid(),
  room_id uuid not null references room on delete cascade,
  folder_id uuid references folder on delete cascade,
  account_id uuid not null references account on delete cascade,
  on_open boolean not null default false,
  on_download boolean not null default false,
  on_upload boolean not null default false,
  unique nulls not distinct (room_id, folder_id, account_id)
);
alter table alert enable row level security;
create policy mine on alert for all using (account_id = me() and is_staff() and can_room(room_id))
  with check (account_id = me() and is_staff() and can_room(room_id)
              and (folder_id is null or exists (select 1 from folder x where x.id = folder_id and x.room_id = alert.room_id)));
grant select, insert, update, delete on alert to vdr_app;

create table alert_sent (
  alert_id uuid not null references alert on delete cascade,
  kind text not null,
  actor_id uuid not null references account on delete cascade,
  sent_at timestamptz not null,
  primary key (alert_id, kind, actor_id)
);
alter table alert_sent enable row level security;     -- written only by alerts_due()

-- Whom to email about what the caller just did to a file. At most one email per alert, kind and
-- outside person every 12 hours. Writes the audit line itself.
create function alerts_due(f uuid, p_kind text) returns table (to_email citext, to_name text, file_name text, room_name text,
                                                               person_name text, person_email citext, person_org text)
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare fl record; a record;
begin
  if p_kind not in ('open', 'download', 'upload') or me() is null or is_staff() then return; end if;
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

-- A download, for the log; then alerts_due(f, 'download').
create function file_downloaded(f uuid) returns void language plpgsql security definer set search_path = vdr, pg_temp as $$
begin
  if not my_file_can_download(f) then raise exception 'not allowed' using errcode = '42501'; end if;
  perform log('file.downloaded', file_room(f), jsonb_build_object('file', f, 'name', (select name from file where id = f),
                                                                  'kind', case when is_staff() then 'original' else 'marked' end));
end $$;

-- ---------------------------------------------------------------- stars and recent files
create table star (
  account_id uuid not null references account on delete cascade,
  file_id uuid references file on delete cascade,
  folder_id uuid references folder on delete cascade,
  at timestamptz not null default now(),
  check (num_nonnulls(file_id, folder_id) = 1)
);
create unique index star_file on star (account_id, file_id) where file_id is not null;
create unique index star_folder on star (account_id, folder_id) where folder_id is not null;
alter table star enable row level security;
-- the file or folder must be one the person can see (the subqueries are read under their own policies)
create policy mine on star for all using (account_id = me())
  with check (account_id = me() and (file_id is null or exists (select 1 from file x where x.id = file_id))
                                and (folder_id is null or exists (select 1 from folder x where x.id = folder_id)));
grant select, insert, delete on star to vdr_app;

create index audit_actor_action on audit (actor_id, action, at desc);
-- The files the caller opened lately, newest first. The API keeps only those they can still open.
create function my_recent_files(n int) returns table (file_id uuid, at timestamptz)
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select (a.detail->>'file')::uuid, max(a.at) from vdr.audit a
  where a.actor_id = vdr.me() and a.action = 'file.opened' and a.at > now() - interval '180 days'
  group by 1 order by 2 desc limit least(greatest(n, 1), 50)
$$;

-- ---------------------------------------------------------------- portfolio company rooms
alter table room drop constraint room_kind_check;
alter table room add constraint room_kind_check check (kind in ('deal', 'investor', 'portfolio'));
alter table app_settings add column portfolio_folders text[] not null default array['Reports from Surge', 'Reports to Surge']
                           check (folders_ok(portfolio_folders)),
                         add column portfolio_upload_folder text default 'Reports to Surge';
alter table app_settings add constraint portfolio_upload_ok
  check (portfolio_upload_folder is null or portfolio_upload_folder = any(portfolio_folders));
-- folder numbers now come from position, so the default deal template drops its typed ones
alter table app_settings alter column deal_folders set default array['Financials', 'Legal', 'Commercial', 'HR', 'Operations', 'Seller uploads'];
update app_settings set deal_folders = array['Financials', 'Legal', 'Commercial', 'HR', 'Operations', 'Seller uploads']
 where deal_folders = array['01 Financials', '02 Legal', '03 Commercial', '04 HR', '05 Operations', 'Seller uploads'];

create or replace function create_room(p_name text, p_kind text, p_portal text default null) returns uuid
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare s app_settings; rid uuid; names text[]; inbox text; k int := 0; n text;
begin
  if not can('rooms.create') then raise exception 'Your role cannot create rooms' using errcode = '42501'; end if;
  if p_kind is null or p_kind not in ('deal', 'investor', 'portfolio') then
    raise exception 'kind must be deal, investor or portfolio' using errcode = '22023';
  end if;
  if length(btrim(coalesce(p_name, ''))) not between 1 and 120 then raise exception 'Enter a name' using errcode = '22023'; end if;
  select * into s from app_settings;
  if p_kind = 'deal' then names := s.deal_folders; inbox := s.deal_upload_folder;
  elsif p_kind = 'investor' then names := s.investor_folders; inbox := s.investor_upload_folder;
  else names := s.portfolio_folders; inbox := s.portfolio_upload_folder; end if;
  insert into room (name, kind, stage, portal_deal_id, created_by) values (btrim(p_name), p_kind, 'Setting up', p_portal, me()) returning id into rid;
  foreach n in array names loop
    insert into folder (room_id, name, position, is_inbox) values (rid, n, k, coalesce(n = inbox, false));
    k := k + 1;
  end loop;
  -- the person who makes a portfolio company room hears when the company sends a report
  if p_kind = 'portfolio' then
    insert into alert (room_id, folder_id, account_id, on_upload) values (rid, null, me(), true);
  end if;
  perform log('room.created', rid, jsonb_build_object('name', btrim(p_name), 'kind', p_kind));
  return rid;
end $$;

-- Where an upload into a folder lands. In a portfolio company room, what the company sends to the
-- upload folder goes into a subfolder for the month ("2026-11"), made when needed, with the same
-- access as the upload folder. Anywhere else, the folder itself.
create function upload_target(fo uuid) returns uuid language plpgsql security definer set search_path = vdr, pg_temp as $$
declare f record; month text := to_char(now(), 'YYYY-MM'); sub uuid;
begin
  select fl.id, fl.room_id, fl.is_inbox, fl.parent_id, r.kind into f from folder fl join room r on r.id = fl.room_id
   where fl.id = fo and fl.removed_at is null;
  if not found then raise exception 'not allowed' using errcode = '42501'; end if;
  if f.kind <> 'portfolio' or not f.is_inbox or f.parent_id is not null or is_staff() or not can_upload(fo) then return fo; end if;
  select id into sub from folder where parent_id = fo and name = month and removed_at is null;
  if not found then
    insert into folder (room_id, parent_id, name, position, is_inbox)
      values (f.room_id, fo, month, (select coalesce(max(position), 0) + 1 from folder where parent_id = fo), true) returning id into sub;
    perform log('folder.created', f.room_id, jsonb_build_object('folder', sub, 'name', month, 'automatic', true));
  end if;
  return sub;
end $$;

-- ---------------------------------------------------------------- time zone
alter table account add column time_zone text check (time_zone is null or length(time_zone) between 1 and 64);
create function set_my_time_zone(tz text) returns void language sql security definer set search_path = vdr, pg_temp as
  $$ update vdr.account set time_zone = nullif(btrim(tz), '') where id = vdr.me() $$;

-- ---------------------------------------------------------------- grants
revoke execute on function folder_chain(uuid), folder_tree_check(), folder_person_in_room(), folder_level_core(uuid, uuid, uuid[]),
       folder_edit_core(uuid, uuid, uuid[]) from public, vdr_app;
revoke execute on function folder_group_level(uuid, uuid), folder_people(uuid), folder_downloads(uuid), my_file_can_download(uuid),
       alerts_due(uuid, text), file_downloaded(uuid), my_recent_files(int), upload_target(uuid), set_my_time_zone(text) from public;
grant execute on function folder_group_level(uuid, uuid), folder_people(uuid), folder_downloads(uuid), my_file_can_download(uuid),
      alerts_due(uuid, text), file_downloaded(uuid), my_recent_files(int), upload_target(uuid), set_my_time_zone(text) to vdr_app;
