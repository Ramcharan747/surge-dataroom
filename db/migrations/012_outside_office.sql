-- Ram, 12 Nov 2026: outside people see Word, Excel and PowerPoint files in the Office viewer, view
-- only, with their name and code painted into the page images. A group starts with no access; when
-- a folder or file is given to it the choice is View only (the default) or Edit. Two extras are set
-- per group: "Can comment and ask" and "Sees their firm's questions", both off for a new group.
set search_path = vdr, public;

-- ---------------------------------------------------------------- Edit, next to View only
-- Edit is View only plus changing the file in the browser. It never comes with downloading: an
-- outside editor cannot copy, print or download either.
alter table folder_perm add column can_edit boolean not null default false;
alter table folder_perm add constraint edit_is_view check (not can_edit or level = 'view');
alter table file_perm add column can_edit boolean not null default false;
alter table file_perm add constraint edit_is_view check (not can_edit or level = 'view');

-- Whether these groups (and this person) may edit a file. Read like file_level_core
-- (008_file_sharing.sql) with one difference: an entry on the file itself decides Edit for its group
-- or person, so choosing Viewer on a file in a folder the group may edit makes it Viewer there.
create function file_edit_core(f uuid, acc uuid, grps uuid[]) returns boolean
  language plpgsql stable security definer set search_path = vdr, pg_temp as $$
declare fl record; st file_setting; p record;
begin
  if file_level_core(f, acc, grps) is distinct from 'view' then return false; end if;
  select id, folder_id into fl from file where id = f;
  select * into st from file_setting where file_id = f;
  if acc is not null then
    select x.can_edit into p from file_perm x where x.file_id = f and x.account_id = acc and not x.hidden and (x.ends_at is null or x.ends_at > now());
    if found then return p.can_edit; end if;
  end if;
  return coalesce((
    select bool_or(case when e.file_id is not null then e.can_edit
                        else not coalesce(st.restricted, false) and coalesce(fp.can_edit, false) end)
    from unnest(grps) as g(id)
    left join file_perm e on e.file_id = f and e.group_id = g.id and not e.hidden and (e.ends_at is null or e.ends_at > now())
    left join folder_perm fp on fp.folder_id = fl.folder_id and fp.group_id = g.id), false);
end $$;

-- Whether the caller may edit a file. Staff: their role's permission in that room. Outside people:
-- a published file they were given Edit on.
create function my_file_can_edit(f uuid) returns boolean language sql stable security definer set search_path = vdr, pg_temp as $$
  select case when vdr.is_staff() then vdr.can_in_room('files.edit', vdr.file_room(f))
              else coalesce((select status from vdr.file where id = f) = 'published', false)
                   and vdr.file_edit_core(f, vdr.me(), vdr.groups_of(vdr.me())) end
$$;
-- What one group gets, for the access screens. Staff only.
create function file_group_can_edit(f uuid, g uuid) returns boolean language sql stable security definer set search_path = vdr, pg_temp as $$
  select vdr.is_staff() and vdr.file_edit_core(f, null, array[g])
$$;

-- ---------------------------------------------------------------- per-group extras
alter table room_group add column can_ask boolean not null default false,       -- comment on pages and ask questions
                       add column sees_firm boolean not null default false;     -- see colleagues' questions and comments
update room_group set can_ask = true;      -- groups made before today keep what they could already do

create function my_group_can_ask(r uuid) returns boolean language sql stable security definer set search_path = vdr, pg_temp as $$
  select exists (select 1 from vdr.room_group g where g.room_id = r and g.can_ask and g.id in (select vdr.my_groups()))
$$;
create function my_group_sees_firm(r uuid) returns boolean language sql stable security definer set search_path = vdr, pg_temp as $$
  select exists (select 1 from vdr.room_group g where g.room_id = r and g.sees_firm and g.id in (select vdr.my_groups()))
$$;

-- Same as 007/008 with the group's switches. The room-wide switch (qa_enabled) and the file's own
-- switch still apply; the room-wide firm sharing stays off (010) and is replaced by the group's.
drop policy shared_thread on thread;
create policy shared_thread on thread for select using (
  in_room(room_id)
  and (file_id is null or exists (select 1 from file f where f.id = file_id))
  and (visibility = 'all'
       or (visibility = 'group' and vis_group_id in (select my_groups()))
       or (visibility = 'org' and vis_org_id = my_org()
           and (created_by = me() or my_group_sees_firm(room_id) or is_staff_account(created_by)))));
drop policy ask on thread;
create policy ask on thread for insert with check (
  created_by = me() and visibility = 'org' and vis_org_id = my_org() and in_room(room_id) and qa_open(room_id) and my_group_can_ask(room_id)
  and (file_id is null or (exists (select 1 from file f where f.id = file_id) and file_questions_on(file_id))));
drop policy add_comment on comment;
create policy add_comment on comment for insert with check (
  author_id = me() and exists (select 1 from thread t where t.id = thread_id and t.visibility = 'org' and t.vis_org_id = my_org()
                                 and qa_open(t.room_id) and my_group_can_ask(t.room_id) and (t.file_id is null or file_questions_on(t.file_id))));

-- ---------------------------------------------------------------- the Office viewer for outside people
-- One token per opening, as for Surge's editor (009_editing.sql), plus what it allows. Each opening
-- is its own document in the Office service (its address carries the token's id), so two people
-- never share a session: nobody sees another reader's name, cursor or changes.
alter table edit_token add column id uuid not null default gen_random_uuid(),
                       add column mode text not null default 'edit' check (mode in ('edit', 'view', 'guest_edit')),
                       add column visit_id uuid references view_session on delete cascade,
                       add column label text;              -- what is painted across the pages
alter table edit_token add constraint edit_token_id unique (id);
alter table edit_token add constraint guest_has_visit check ((mode = 'edit') = (visit_id is null));

-- Surge's own tokens are mode 'edit'; the check for them is 011's apart from that.
create or replace function edit_token_check(p_token_hash bytea, f uuid)
  returns table (account_id uuid, origin text, expires_at timestamptz, created_at timestamptz)
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select t.account_id, t.origin, t.expires_at, t.created_at
  from edit_token t
  join session s on s.token_hash = t.session_hash
  join account a on a.id = t.account_id
  join file fl on fl.id = t.file_id
  where t.token_hash = p_token_hash and t.file_id = f and t.mode = 'edit' and t.expires_at > now()
    and s.revoked_at is null and s.expires_at > now()
    and a.is_staff and a.status = 'active' and fl.status not in ('removed', 'blocked', 'checking')
    and vdr.acct_can(t.account_id, 'files.edit') and vdr.acct_can_room(t.account_id, fl.room_id)
$$;

-- An outside person opens an Office file they can see, from a visit they started (open_document).
-- Edit when they were given Edit, otherwise view. The label is their email, the visit's code and
-- the time, as on the page images.
create function office_view_grant(p_visit uuid, p_session_hash bytea, p_token_hash bytea, p_origin text, p_minutes int)
  returns table (id uuid, file_id uuid, mode text, expires_at timestamptz, label text)
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare vs view_session; acc account; m text; ends timestamptz; lbl text; tid uuid;
begin
  if is_staff() or me() is null then raise exception 'not allowed' using errcode = '42501'; end if;
  select * into vs from view_session v where v.id = p_visit and v.account_id = me();
  if not found or not can_view_file(vs.file_id) then raise exception 'not allowed' using errcode = '42501'; end if;
  if not exists (select 1 from session s where s.token_hash = p_session_hash and s.account_id = me()
                 and s.revoked_at is null and s.expires_at > now()) then
    raise exception 'not allowed' using errcode = '42501';
  end if;
  select * into acc from account where account.id = me();
  m := case when my_file_can_edit(vs.file_id) then 'guest_edit' else 'view' end;
  lbl := acc.email || '  ·  ' || substr(vs.code, 1, 4) || '-' || substr(vs.code, 5) || '  ·  ' || to_char(vs.started_at at time zone 'UTC', 'DD Mon YYYY HH24:MI') || ' UTC';
  delete from edit_token where edit_token.expires_at < now();
  ends := now() + make_interval(mins => least(greatest(p_minutes, 5), 600));
  insert into edit_token (token_hash, account_id, file_id, session_hash, origin, expires_at, mode, visit_id, label)
    values (p_token_hash, me(), vs.file_id, p_session_hash, p_origin, ends, m, vs.id, lbl) returning edit_token.id into tid;
  perform log(case m when 'view' then 'file.office_viewed' else 'file.office_edit_opened' end, file_room(vs.file_id),
              jsonb_build_object('file', vs.file_id, 'session', vs.id));
  return query select tid, vs.file_id, m, ends, lbl;
end $$;

-- The token behind one outside opening, if it is still good: not expired, the sign-in it came
-- from still live, the person still active and still allowed to see the file (access taken away
-- ends it at once). Edit falls back to view the moment Edit is taken away.
create function office_token_check(p_id uuid, p_token_hash bytea default null)
  returns table (id uuid, account_id uuid, file_id uuid, mode text, origin text, label text, name text, email citext,
                 created_at timestamptz, expires_at timestamptz, session_hash bytea)
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select t.id, t.account_id, t.file_id,
         case when t.mode = 'guest_edit' and vdr.file_edit_core(t.file_id, t.account_id, vdr.groups_of(t.account_id)) then 'guest_edit' else 'view' end,
         t.origin, t.label, a.name, a.email, t.created_at, t.expires_at, t.session_hash
  from vdr.edit_token t
  join vdr.session s on s.token_hash = t.session_hash
  join vdr.account a on a.id = t.account_id
  join vdr.file fl on fl.id = t.file_id
  where t.id = p_id and (p_token_hash is null or t.token_hash = p_token_hash) and t.mode <> 'edit' and t.expires_at > now()
    and s.revoked_at is null and s.expires_at > now()
    and not a.is_staff and a.status = 'active' and fl.status = 'published'
    and vdr.file_level_core(t.file_id, t.account_id, vdr.groups_of(t.account_id)) >= 'view'
$$;

-- Whether a sign-in holds a live outside opening (that one, when an id is given). The API lets such a
-- browser load the viewer's own files and connect to that one document, nothing else.
create function office_session_ok(p_session_hash bytea, p_id uuid default null) returns boolean
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select exists (select 1 from vdr.edit_token t where t.session_hash = p_session_hash and t.mode <> 'edit' and t.expires_at > now()
                 and (p_id is null or t.id = p_id))
     and (p_id is null or exists (select 1 from vdr.office_token_check(p_id)))
$$;

-- The current version's Office original, for the Office service. Only through a good token.
create function office_source(p_id uuid, p_token_hash bytea)
  returns table (file_id uuid, room_id uuid, name text, version int, version_at timestamptz, kind text,
                 storage_key text, wrapped_key bytea, aad text, bytes bigint)
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select f.id, f.room_id, f.name, f.version, fv.created_at, fo.kind, fo.storage_key, fo.wrapped_key, fo.aad, fo.bytes
  from vdr.office_token_check(p_id, p_token_hash) t
  join vdr.file f on f.id = t.file_id
  join vdr.file_version fv on fv.file_id = f.id and fv.version = f.version
  join vdr.file_original fo on fo.file_id = f.id and fo.version = f.version
$$;

-- An outside editor's own working copy: one per person per file, never seen by anyone else, and
-- a version only when they press Save as new version.
create table guest_draft (
  file_id uuid not null references file on delete cascade,
  account_id uuid not null references account on delete cascade,
  base_version int not null,
  kind text not null,
  storage_key text not null,
  wrapped_key bytea not null,
  aad text not null,
  bytes bigint not null,
  updated_at timestamptz not null default now(),
  primary key (file_id, account_id)
);
alter table guest_draft enable row level security;
create policy own_draft on guest_draft for select using (account_id = me());
create policy own_draft_drop on guest_draft for delete using (account_id = me());
grant select, delete on guest_draft to vdr_app;

create function guest_draft_get(p_id uuid, p_token_hash bytea) returns setof guest_draft
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select d.* from vdr.office_token_check(p_id, p_token_hash) t
  join vdr.guest_draft d on d.file_id = t.file_id and d.account_id = t.account_id
  join vdr.file f on f.id = t.file_id and f.version = d.base_version
$$;

create function guest_draft_put(p_id uuid, p_token_hash bytea, p_base int, p_kind text, p_storage_key text, p_wrapped bytea,
                                 p_aad text, p_bytes bigint) returns timestamptz
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare t record; at timestamptz;
begin
  select * into t from office_token_check(p_id, p_token_hash);
  if not found or t.mode <> 'guest_edit' then raise exception 'not allowed' using errcode = '42501'; end if;
  insert into guest_draft (file_id, account_id, base_version, kind, storage_key, wrapped_key, aad, bytes)
    values (t.file_id, t.account_id, p_base, lower(p_kind), p_storage_key, p_wrapped, p_aad, p_bytes)
    on conflict (file_id, account_id) do update set base_version = excluded.base_version, kind = excluded.kind,
      storage_key = excluded.storage_key, wrapped_key = excluded.wrapped_key, aad = excluded.aad, bytes = excluded.bytes,
      updated_at = clock_timestamp()
    returning updated_at into at;
  return at;
end $$;

-- Outside editors add versions too ('edit', checked like any upload). Same as 011 otherwise.
create or replace function add_version(f uuid, p_pages int, p_bytes bigint, p_sha bytea, p_storage_key text, p_wrapped bytea,
                                       p_aad text, p_report jsonb, p_source text, p_note text)
  returns int language plpgsql security definer set search_path = vdr, pg_temp as $$
declare fl file; v int; guest boolean := not is_staff() and p_source = 'edit' and my_file_can_edit(f);
begin
  select * into fl from file where id = f for update;
  if not found or not (can_room(fl.room_id) or guest) then raise exception 'not allowed' using errcode = '42501'; end if;
  if not guest and not can(case p_source when 'redaction' then 'files.redact' when 'edit' then 'files.edit' else 'files.upload' end) then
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
  perform log('file.version_added', fl.room_id, jsonb_build_object('file', f, 'name', fl.name, 'version', v, 'source', p_source, 'note', p_note,
                                                                   'outside', guest));
  return v;
end $$;

create or replace function set_original(f uuid, v int, p_kind text, p_storage_key text, p_wrapped bytea, p_aad text,
                                        p_bytes bigint, p_sha bytea)
  returns void language plpgsql security definer set search_path = vdr, pg_temp as $$
declare r uuid := file_room(f);
begin
  if not (can_in_room('files.upload', r) or can_in_room('files.edit', r)
          or (can_in_room('files.create', r) and v = 1 and exists (select 1 from file where id = f and uploaded_by = me()))
          or (not is_staff() and v = 1 and exists (select 1 from file where id = f and uploaded_by = me()))
          or (not is_staff() and my_file_can_edit(f) and exists (select 1 from file_version x where x.file_id = f and x.version = v
                                                                  and x.created_by = me() and x.source = 'edit'))) then
    raise exception 'not allowed' using errcode = '42501';
  end if;
  insert into file_original (file_id, version, kind, storage_key, wrapped_key, aad, bytes, sha256)
    values (f, v, lower(p_kind), p_storage_key, p_wrapped, p_aad, p_bytes, p_sha);
end $$;

-- ---------------------------------------------------------------- grants
revoke execute on function file_edit_core(uuid, uuid, uuid[]), office_view_grant(uuid, bytea, bytea, text, int),
       office_token_check(uuid, bytea), office_source(uuid, bytea), guest_draft_get(uuid, bytea),
       guest_draft_put(uuid, bytea, int, text, text, bytea, text, bigint) from public;
revoke execute on function office_session_ok(bytea, uuid) from public;
grant execute on function office_session_ok(bytea, uuid) to vdr_app;
grant execute on function office_view_grant(uuid, bytea, bytea, text, int), office_token_check(uuid, bytea), office_source(uuid, bytea),
      guest_draft_get(uuid, bytea), guest_draft_put(uuid, bytea, int, text, text, bytea, text, bigint) to vdr_app;
grant execute on function my_file_can_edit(uuid), file_group_can_edit(uuid, uuid), my_group_can_ask(uuid), my_group_sees_firm(uuid) to vdr_app;

-- Which Office kind the current version of a file was made from, for someone who may see it.
-- Null for PDFs and for anything the caller cannot see. Tells the viewer which one to show.
create function file_office_kind(f uuid) returns text language sql stable security definer set search_path = vdr, pg_temp as $$
  select fo.kind from vdr.file fl join vdr.file_original fo on fo.file_id = fl.id and fo.version = fl.version
  where fl.id = f and vdr.can_view_file(f) and fo.kind in ('docx', 'xlsx', 'pptx', 'doc', 'xls', 'ppt', 'odt', 'ods', 'odp', 'rtf', 'csv')
$$;
grant execute on function file_office_kind(uuid) to vdr_app;
