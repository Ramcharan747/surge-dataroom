-- Per-file sharing and settings. (Originals of converted uploads go in file_original, 009_editing.sql.)
--
-- Until now access was set per folder, per group (folder_perm). Each file can now also have its
-- own sharing, the way a file in Google Drive can:
--
--   * add a group or one person to a file, with a level and an optional end date;
--   * hide a file from a group (or a person) even though its folder is shared with them;
--   * restrict a file to only the groups and people added on it, ignoring its folder;
--   * end access to one file on a date;
--   * notify the Surge person who asked when someone outside Surge opens it;
--   * switch questions off on one file.
--
-- The database decides, exactly as for folders: file_level_core() is the one place the rule
-- lives; the file policy, open_document() and session_copy() all go through can_view_file().
-- Rules, most specific first:
--   1. Staff see everything.
--   2. Nobody outside Surge sees a file that is not published, or whose access has ended.
--   3. A person must be in the room (an active member of one of its groups) to see any file.
--   4. A person hidden on the file sees nothing of it, whatever else applies.
--   5. A person added by name gets that level (until their end date).
--   6. Otherwise their groups decide: if any of their groups is hidden on the file, the groups
--      give nothing; else the best of the folder's level (unless the file is restricted) and any
--      level added on the file for one of their groups (until its end date).
set search_path = vdr, public;

-- ---------------------------------------------------------------- tables
create table file_setting (
  file_id uuid primary key references file on delete cascade,
  restricted boolean not null default false,    -- ignore the folder: only groups and people added on the file
  access_ends_at timestamptz,                   -- nobody outside Surge can open the file after this
  notify_on_open boolean not null default false,
  notify_account_id uuid references account,    -- the Surge person who asked to be told
  questions boolean not null default true,      -- outside people may ask and reply on this file
  updated_by uuid references account,
  updated_at timestamptz not null default now(),
  check (not notify_on_open or notify_account_id is not null)
);

create table file_perm (
  id uuid primary key default gen_random_uuid(),
  file_id uuid not null references file on delete cascade,
  group_id uuid references room_group on delete cascade,
  account_id uuid references account on delete cascade,
  level access_level,                           -- null only when hidden
  hidden boolean not null default false,        -- hide the file from this group or person
  ends_at timestamptz,                          -- this grant stops working after this
  created_by uuid references account,
  created_at timestamptz not null default now(),
  check (num_nonnulls(group_id, account_id) = 1),
  check (hidden = (level is null)),
  check (level is null or level <> 'upload')    -- upload is a folder idea; a file is viewed or downloaded
);
create unique index file_perm_group on file_perm (file_id, group_id) where group_id is not null;
create unique index file_perm_account on file_perm (file_id, account_id) where account_id is not null;

-- A group on a file must belong to the file's room, and a person must be in that room. Checked by
-- the database, so no request can point a file at another deal's group or at a stranger.
create function file_perm_same_room() returns trigger language plpgsql security definer set search_path = vdr, pg_temp as $$
begin
  if new.group_id is not null and not exists (
       select 1 from file f join room_group g on g.room_id = f.room_id where f.id = new.file_id and g.id = new.group_id) then
    raise exception 'that group is not in this file''s room' using errcode = '22023';
  end if;
  if new.account_id is not null and not exists (
       select 1 from file f join room_group g on g.room_id = f.room_id join membership m on m.group_id = g.id
       where f.id = new.file_id and m.account_id = new.account_id and m.status <> 'removed') then
    raise exception 'that person is not in this file''s room' using errcode = '22023';
  end if;
  return new;
end $$;
create trigger file_perm_same_room before insert or update on file_perm for each row execute function file_perm_same_room();

-- At most one email per person per file per 12 hours when "notify on open" is on.
create table open_notice (
  file_id uuid not null references file on delete cascade,
  account_id uuid not null references account,
  sent_at timestamptz not null,
  primary key (file_id, account_id)
);

alter table file_setting enable row level security;
alter table file_perm enable row level security;
alter table open_notice enable row level security;
create policy staff_all on file_setting for all using (is_staff()) with check (is_staff());
create policy staff_all on file_perm for all using (is_staff()) with check (is_staff());
create policy staff_read on open_notice for select using (is_staff());
grant select, insert, update, delete on file_setting, file_perm to vdr_app;
grant select on open_notice to vdr_app;

-- ---------------------------------------------------------------- the rule
-- Groups a given person is an active, terms-accepted member of. Same test as my_groups() in 007:
-- keep the two in step.
create function groups_of(acc uuid) returns uuid[] language sql stable security definer set search_path = vdr, pg_temp as $$
  select coalesce(array_agg(m.group_id), '{}')
  from membership m
  join room_group g on g.id = m.group_id
  join room r on r.id = g.room_id
  join account a on a.id = m.account_id
  where m.account_id = acc
    and a.status = 'active'
    and m.status = 'active'
    and coalesce(m.access_ends_at, g.access_ends_at) > now()
    and (not g.requires_terms or m.terms_accepted_at is not null)
    and (r.closed_at is null or r.closed_at > now())
$$;

-- The level a person with these groups has on a file, published or not. Null means no access.
-- Internal: not callable by the API role.
create function file_level_core(f uuid, acc uuid, grps uuid[]) returns access_level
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
      select max(p.level) into inherited from folder_perm p where p.folder_id = fl.folder_id and p.level >= 'view' and p.group_id = any(grps);
    end if;
  end if;
  return greatest(p_level, g_level, inherited);
end $$;

-- What the caller may do with a file right now. Staff: everything they could already do.
create function my_file_level(f uuid) returns access_level language sql stable security definer set search_path = vdr, pg_temp as $$
  select case when vdr.is_staff() then 'download_original'::vdr.access_level
              when (select status from vdr.file where id = f) = 'published' then vdr.file_level_core(f, vdr.me(), vdr.groups_of(vdr.me()))
         end
$$;
create function can_view_file(f uuid) returns boolean language sql stable security definer set search_path = vdr, pg_temp as $$
  select coalesce(vdr.my_file_level(f) >= 'view', false)
$$;

-- Whether outside people may ask about this file. Anyone who can see the file may know this.
create function file_questions_on(f uuid) returns boolean language sql stable security definer set search_path = vdr, pg_temp as $$
  select coalesce((select questions from vdr.file_setting where file_id = f), true)
$$;

-- What one group gets on a file, ignoring publishing. Staff only (who-sees-what is staff knowledge).
create function file_group_level(f uuid, g uuid) returns access_level language sql stable security definer set search_path = vdr, pg_temp as $$
  select case when vdr.is_staff() then vdr.file_level_core(f, null, array[g]) end
$$;

-- ---------------------------------------------------------------- the file policy and the two doors
drop policy read_published on file;
create policy read_published on file for select using (status = 'published' and can_view_file(id));

-- Same as 002_copies.sql, with the access test moved to can_view_file().
create or replace function open_document(f uuid, client_ip inet default null, agent text default null)
  returns table (session_id uuid, copy_id uuid, code char(8), copy_status text, pages_done int, reused boolean)
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare fl file; c marked_copy; s uuid; again boolean := true;
begin
  select * into fl from file where id = f;
  if not found or me() is null or not (is_staff() or (fl.status = 'published' and can_view_file(f))) then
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

-- Same as 004_versions.sql, with the access test moved to can_view_file(): hiding a file,
-- restricting it, or reaching its end date stops pages at once, even mid-document.
create or replace function session_copy(s uuid)
  returns table (copy_id uuid, code char(8), copy_status text, pages_done int, pages int, file_id uuid, email citext,
                 started_at timestamptz, copy_version int, file_version int, updated_at timestamptz)
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select m.id, m.code, m.status, m.pages_done, coalesce(fv.pages, f.pages), f.id, a.email, vs.started_at, m.version, f.version, f.updated_at
  from view_session vs join marked_copy m on m.id = vs.copy_id join file f on f.id = vs.file_id join account a on a.id = vs.account_id
  left join file_version fv on fv.file_id = f.id and fv.version = m.version
  where vs.id = s and vs.account_id = vdr.me()
    and (vdr.is_staff() or (f.status = 'published' and vdr.can_view_file(f.id)))
$$;

-- ---------------------------------------------------------------- questions on or off per file
-- Same as 007_settings.sql (room Q&A on) plus the file's own switch.
drop policy ask on thread;
create policy ask on thread for insert with check (
  created_by = me() and visibility = 'org' and vis_org_id = my_org() and in_room(room_id) and qa_open(room_id)
  and (file_id is null or (exists (select 1 from file f where f.id = file_id) and file_questions_on(file_id))));
drop policy add_comment on comment;
create policy add_comment on comment for insert with check (
  author_id = me() and exists (select 1 from thread t where t.id = thread_id and t.visibility = 'org' and t.vis_org_id = my_org()
                                 and qa_open(t.room_id) and (t.file_id is null or file_questions_on(t.file_id))));

-- ---------------------------------------------------------------- notify on open
-- Called by the API right after open_document(). Returns whom to email, at most once per person
-- per file per 12 hours, and only for people outside Surge. Writes the audit line itself.
create function open_notice_due(s uuid) returns table (notify_email citext, notify_name text, file_name text, room_name text,
                                                       person_name text, person_email citext, person_org text)
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare vs view_session; st file_setting;
begin
  select * into vs from view_session where id = s and account_id = me();
  if not found or is_staff() then return; end if;
  select * into st from file_setting where file_id = vs.file_id and notify_on_open;
  if not found then return; end if;
  if exists (select 1 from open_notice n where n.file_id = vs.file_id and n.account_id = me() and n.sent_at > now() - interval '12 hours') then return; end if;
  insert into open_notice (file_id, account_id, sent_at) values (vs.file_id, me(), now())
    on conflict (file_id, account_id) do update set sent_at = excluded.sent_at;
  perform log('file.open_notified', (select room_id from file where id = vs.file_id), jsonb_build_object('file', vs.file_id, 'to', st.notify_account_id));
  return query
    select n.email, n.name, f.name, r.name, a.name, a.email, o.name
    from file f join room r on r.id = f.room_id, account n, account a join org o on o.id = a.org_id
    where f.id = vs.file_id and n.id = st.notify_account_id and n.status = 'active' and a.id = me();
end $$;

-- ---------------------------------------------------------------- who has access, for the Share dialog
-- Every person in the file's room (not removed) with the level they get on this file, the level
-- they would get once their membership is active, and why. Staff only.
create function file_people(f uuid) returns table (account_id uuid, name text, email citext, org text, groups text[],
                                                   member_status text, level access_level, would_have access_level,
                                                   by_name boolean, hidden boolean)
  language sql stable security definer set search_path = vdr, pg_temp as $$
  with fl as (select id, room_id from vdr.file where id = f and vdr.is_staff()),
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

revoke execute on function groups_of(uuid), file_level_core(uuid, uuid, uuid[]), file_perm_same_room() from public, vdr_app;
grant execute on function my_file_level(uuid), can_view_file(uuid), file_questions_on(uuid), file_group_level(uuid, uuid),
      open_notice_due(uuid), file_people(uuid) to vdr_app;
