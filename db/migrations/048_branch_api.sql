-- The branch API's own writes (Package I, docs/BRANCH_API.md): a redaction layer made for a branch in one
-- step ("Save to" a branch), a draft dropped ("Discard" on the carry report), and a follow-main request
-- declined by an approver. Everything else the API changes goes through 041's functions unchanged.
--
--   branch_layer.name, .reason   what staff called the layer and why, per branch (shown in the branch panel
--                                and the Redact panel's groups). Kept out of file_layer.payload on purpose:
--                                the payload is part of the rendition's content key, so two branches with the
--                                same marks under different names still share one rendition.
--   branch_layer_create(b, payload, hash, name, reason, base)
--                                a redaction_set layer of branch b on its base version (the live state's, else
--                                the open draft's, else main's current; a child: its parent's live base), its
--                                place in the order (after the branch's other layers on that base), and joined
--                                to the branch. The API computes content_hash with renditions.layer_hash (the
--                                builder recomputes it and refuses a layer whose hash differs). Content edits
--                                are not made here: they need a reason and a second person (branch_edit_request).
--   branch_state_discard(s)      an open draft of a branch is dropped: kept as 'discarded', never served.
--   branch_follow_decline(b)     someone with branches.approve withdraws a waiting follow-main request.
--
-- Ram's decisions of 16 Nov (after the first contract):
--   branch_entry                 the version history of a branch, Google Sheets style: one row per change (made,
--                                renamed, marks added, a layer on or off, an edit added, audience in or out,
--                                published, frozen, end date, follow main, removed, restored, undone, looked
--                                through), who and when, the layer it changed, and the branch's recipe right
--                                after it (its own layers that are on, in order; for a child the layers of its
--                                parent's live state; the base version). Written by triggers, so every path
--                                that changes a branch (the API, 041's functions, Package F's worker) records
--                                its entry; nobody writes the table directly. A row never changes except its
--                                name (naming a version). Restore and undo are new entries; nothing is deleted.
--   branch_restore(e), branch_undo(e), branch_entry_name(e, name)   (branches.manage)
--   branches.see_through         a permission: the words under redactions (see through, in View as and the
--                                Redact panel) are served only to staff who hold it; each look is an entry
--                                (branch_see_through). Admin and every role with files.redact get it on deploy.
--   Edits need no second person's approval (Ram): nothing here asks for one. 041's branch_draft and
--   branch_publish (and Package F's branch_publish_core) still carry the check; it is not replaced here, see
--   docs/DECISIONS.md "Branch API".
--
-- Safe on the live database: two nullable columns without defaults on branch_layer (catalogue only; the
-- table is empty on live), one new empty table, triggers on branch tables that are empty on live, new
-- functions, grantable_perms() replaced with one more name, and staff_role (a handful of rows) given the
-- new permission where files.redact or admin already is, so nothing anyone can do today is taken away.
-- lock_timeout as the others.
set search_path = vdr, public;
set local lock_timeout = '3s';

-- ---------------------------------------------------------------- the see-through permission
create or replace function grantable_perms() returns text[] language sql immutable as $$
  select array['rooms.create', 'rooms.settings',
               'files.upload', 'files.create', 'files.publish', 'files.delete', 'files.redact', 'files.edit', 'files.share',
               'branches.manage', 'branches.approve', 'branches.see_through',
               'people.invite', 'people.access', 'share.edit',
               'questions.answer', 'requests.manage',
               'oversight.activity', 'oversight.trace']
$$;
update staff_role r set perms = array(select g.p from unnest(grantable_perms()) with ordinality g(p, n)
                                      where g.p = any(r.perms) or g.p = 'branches.see_through' order by g.n)
 where (r.id = 'admin' or 'files.redact' = any(r.perms)) and not 'branches.see_through' = any(r.perms);

alter table branch_layer add column name text check (name is null or (length(name) between 1 and 120 and name = btrim(name)));
alter table branch_layer add column reason text check (reason is null or length(reason) <= 2000);

-- The version a new layer of branch b sits on (see above). Internal.
create function branch_layer_base(br branch) returns int language plpgsql stable security definer set search_path = vdr, pg_temp as $$
declare v int;
begin
  if br.parent_id is not null then
    select base_version into v from branch_state where branch_id = br.parent_id and status = 'live';
    if not found then raise exception 'The branch above has nothing live yet' using errcode = '55000'; end if;
    return v;
  end if;
  return coalesce((select base_version from branch_state where branch_id = br.id and status = 'live'),
                  (select base_version from branch_state where branch_id = br.id and status in ('draft', 'needs_approval', 'needs_update')),
                  (select version from file where id = br.file_id));
end $$;

create function branch_layer_create(b uuid, p_payload jsonb, p_hash bytea, p_name text default null, p_reason text default null,
                                    p_base int default null) returns uuid
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare br branch := branch_for_change(b); v int; o int; id_ uuid; n int;
begin
  v := branch_layer_base(br);
  if p_base is not null and p_base <> v then
    raise exception 'This branch is on v%; mark that version', v using errcode = '22023';
  end if;
  if jsonb_typeof(p_payload) <> 'object' or jsonb_typeof(p_payload->'marks') <> 'array' or (p_payload->>'v') is distinct from '1' then
    raise exception 'A layer is {"v": 1, "marks": [...]}' using errcode = '22023';
  end if;
  n := jsonb_array_length(p_payload->'marks');
  if n = 0 or n > 2000 then raise exception 'A layer has 1 to 2000 marks' using errcode = '22023'; end if;
  if p_hash is null or length(p_hash) <> 32 then raise exception 'content_hash is a sha256' using errcode = '22023'; end if;
  perform pg_advisory_xact_lock(hashtext('file_layer' || br.file_id::text || v::text));
  select coalesce(max(ord), 0) + 1 into o from file_layer where file_id = br.file_id and base_version = v and branch_id = b;
  insert into file_layer (file_id, base_version, branch_id, kind, ord, payload, content_hash, created_by)
    values (br.file_id, v, b, 'redaction_set', o, p_payload, p_hash, me()) returning id into id_;
  insert into branch_layer (branch_id, layer_id, added_by, name, reason) values (b, id_, me(), nullif(btrim(p_name), ''), p_reason);
  perform branch_log('branch.layer_added', br, jsonb_build_object('layer', id_, 'base_version', v, 'marks', n, 'name', p_name));
  return id_;
end $$;

create function branch_state_discard(st uuid) returns void language plpgsql security definer set search_path = vdr, pg_temp as $$
declare s branch_state; br branch;
begin
  select * into s from branch_state where id = st;
  if not found or not can_room(file_room(s.file_id)) then raise exception 'not found' using errcode = '42704'; end if;
  br := branch_for_change(s.branch_id, true);
  update branch_state set status = 'discarded' where id = st and status in ('draft', 'needs_approval', 'needs_update');
  if not found then raise exception 'Only a draft can be discarded' using errcode = '55000'; end if;
  perform branch_log('branch.draft_discarded', br, jsonb_build_object('state', st, 'seq', s.seq));
end $$;

create function branch_follow_decline(b uuid) returns void language plpgsql security definer set search_path = vdr, pg_temp as $$
declare br branch := branch_for_change(b, true, 'branches.approve');
begin
  if br.follow_main or br.follow_requested_by is null then
    raise exception 'Nobody asked for this branch to follow main' using errcode = '55000';
  end if;
  update branch set follow_requested_by = null, follow_requested_at = null, follow_asked_of = null where id = b;
  perform branch_log('branch.follow_declined', br, jsonb_build_object('requested_by', br.follow_requested_by));
end $$;

-- ---------------------------------------------------------------- version history (Google Sheets style)
create table branch_entry (
  id uuid primary key default gen_random_uuid(),
  branch_id uuid not null references branch on delete cascade,
  file_id uuid not null references file on delete cascade,
  seq int not null,                                  -- 1, 2, 3 ... per branch
  kind text not null check (kind in ('created', 'renamed', 'layer_added', 'edit_added', 'layer_on', 'layer_off',
                                     'audience_added', 'audience_removed', 'published', 'frozen', 'unfrozen', 'end_set',
                                     'follow_asked', 'follow_on', 'follow_off', 'removed', 'restored', 'undone', 'looked_through')),
  by_id uuid references account,                     -- null: done by the system (follow main went live on its own)
  at timestamptz not null default now(),
  layer_id uuid references file_layer on delete set null,   -- the layer this change was about
  ref_entry uuid references branch_entry on delete set null, -- restore and undo: the entry acted on
  detail jsonb not null default '{}',
  own_layers uuid[] not null default '{}',           -- after the change: the branch's own layers that are on, in order
  inherited uuid[],                                  -- a child: its parent's live state's layers at that moment
  base_version int,                                  -- the main version the branch was being worked on
  name text check (name is null or (length(name) between 1 and 120 and name = btrim(name))),   -- a named version
  named_by uuid references account,
  named_at timestamptz,
  unique (branch_id, seq)
);
create index branch_entry_file on branch_entry (file_id);
create index branch_entry_layer on branch_entry (layer_id);

-- Nothing but a version's name ever changes; never deleted except with its branch.
create function branch_entry_frozen() returns trigger language plpgsql set search_path = vdr, pg_temp as $$
begin
  if tg_op = 'DELETE' then
    if pg_trigger_depth() > 1 then return old; end if;
    raise exception 'a branch''s history is kept' using errcode = '42501';
  end if;
  if (to_jsonb(new) - array['name', 'named_by', 'named_at', 'layer_id', 'ref_entry'])
     is distinct from (to_jsonb(old) - array['name', 'named_by', 'named_at', 'layer_id', 'ref_entry'])
     or (new.layer_id is distinct from old.layer_id and new.layer_id is not null)
     or (new.ref_entry is distinct from old.ref_entry and new.ref_entry is not null) then
    raise exception 'a history entry never changes; only its name' using errcode = '42501';
  end if;
  return new;
end $$;
create trigger branch_entry_frozen before update or delete on branch_entry for each row execute function branch_entry_frozen();

-- One entry, with the branch's recipe as it is now. Internal (triggers and the functions below).
create function branch_entry_add(b uuid, p_kind text, p_layer uuid default null, p_ref uuid default null,
                                 p_detail jsonb default '{}', p_by uuid default null, p_system boolean default false) returns uuid
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare br branch; own uuid[]; inh uuid[]; v int; s int; id_ uuid;
begin
  select * into br from branch where id = b;
  if not found then return null; end if;
  select coalesce(array_agg(bl.layer_id order by l.ord, l.created_at, l.id), '{}') into own
    from branch_layer bl join file_layer l on l.id = bl.layer_id where bl.branch_id = b and bl.enabled and l.enabled;
  if br.parent_id is not null then
    select x.layers, x.base_version into inh, v from branch_state x where x.branch_id = br.parent_id and x.status = 'live';
  end if;
  if v is null then
    v := coalesce((select x.base_version from branch_state x where x.branch_id = b and x.status in ('draft', 'needs_approval', 'needs_update')),
                  (select x.base_version from branch_state x where x.branch_id = b and x.status = 'live'),
                  (select version from file where id = br.file_id));
  end if;
  perform pg_advisory_xact_lock(hashtext('branch_entry' || b::text));
  select coalesce(max(seq), 0) + 1 into s from branch_entry where branch_id = b;
  insert into branch_entry (branch_id, file_id, seq, kind, by_id, layer_id, ref_entry, detail, own_layers, inherited, base_version)
    values (b, br.file_id, s, p_kind, case when p_system then null else coalesce(p_by, me()) end, p_layer, p_ref,
            coalesce(p_detail, '{}'), own, inh, v)
    returning id into id_;
  return id_;
end $$;

-- Restore and undo switch several layers as one change: their own entry, not one per switch.
create function branch_quiet(b uuid) returns boolean language sql stable set search_path = vdr, pg_temp as $$
  select coalesce(current_setting('vdr.branch_quiet', true), '') = b::text
$$;

create function branch_entry_on_branch() returns trigger language plpgsql security definer set search_path = vdr, pg_temp as $$
begin
  if tg_op = 'INSERT' then
    perform branch_entry_add(new.id, 'created', p_detail => jsonb_build_object('name', new.name, 'parent', new.parent_id));
    return new;
  end if;
  if new.name is distinct from old.name then
    perform branch_entry_add(new.id, 'renamed', p_detail => jsonb_build_object('old', old.name, 'new', new.name));
  end if;
  if new.frozen_at is distinct from old.frozen_at then
    perform branch_entry_add(new.id, case when new.frozen_at is null then 'unfrozen' else 'frozen' end);
  end if;
  if new.expires_at is distinct from old.expires_at then
    perform branch_entry_add(new.id, 'end_set', p_detail => jsonb_build_object('old', old.expires_at, 'new', new.expires_at));
  end if;
  if new.follow_main and not old.follow_main then
    perform branch_entry_add(new.id, 'follow_on', p_detail => jsonb_build_object('requested_by', new.follow_requested_by));
  elsif new.follow_requested_by is not null and old.follow_requested_by is null then
    perform branch_entry_add(new.id, 'follow_asked', p_detail => jsonb_build_object('asked_of', new.follow_asked_of));
  elsif (old.follow_main and not new.follow_main) or (old.follow_requested_by is not null and new.follow_requested_by is null) then
    perform branch_entry_add(new.id, 'follow_off');
  end if;
  if new.removed_at is not null and old.removed_at is null then
    perform branch_entry_add(new.id, 'removed');
  end if;
  return new;
end $$;
create trigger branch_entry_on_branch after insert or update on branch for each row execute function branch_entry_on_branch();

create function branch_entry_on_layer() returns trigger language plpgsql security definer set search_path = vdr, pg_temp as $$
declare l file_layer;
begin
  if branch_quiet(new.branch_id) then return new; end if;
  select * into l from file_layer where id = new.layer_id;
  if tg_op = 'INSERT' then
    perform branch_entry_add(new.branch_id, case when l.kind = 'redaction_set' then 'layer_added' else 'edit_added' end, new.layer_id,
                             p_detail => jsonb_build_object('marks', coalesce(jsonb_array_length(l.payload->'marks'), 0), 'name', new.name,
                                                            'kind', l.kind, 'base_version', l.base_version));
  elsif new.enabled is distinct from old.enabled then
    perform branch_entry_add(new.branch_id, case when new.enabled then 'layer_on' else 'layer_off' end, new.layer_id,
                             p_detail => jsonb_build_object('name', new.name));
  end if;
  return new;
end $$;
create trigger branch_entry_on_layer after insert or update on branch_layer for each row execute function branch_entry_on_layer();

create function branch_entry_on_audience() returns trigger language plpgsql security definer set search_path = vdr, pg_temp as $$
declare d jsonb;
begin
  if new.branch_id is null then return new; end if;
  d := jsonb_build_object('entry', new.id, 'account', new.account_id, 'org', new.org_id, 'group', new.group_id,
                          'name', coalesce((select name from account where id = new.account_id), (select name from org where id = new.org_id),
                                           (select name from room_group where id = new.group_id)));
  if tg_op = 'INSERT' then
    perform branch_entry_add(new.branch_id, 'audience_added', p_detail => d);
  elsif new.removed_at is not null and old.removed_at is null then
    perform branch_entry_add(new.branch_id, 'audience_removed', p_detail => d);
  end if;
  return new;
end $$;
create trigger branch_entry_on_audience after insert or update on branch_audience for each row execute function branch_entry_on_audience();

create function branch_entry_on_state() returns trigger language plpgsql security definer set search_path = vdr, pg_temp as $$
begin
  if new.status = 'live' and old.status is distinct from 'live' then
    perform branch_entry_add(new.branch_id, 'published', p_detail => jsonb_build_object('state', new.id, 'seq', new.seq, 'base_version', new.base_version),
                             p_by => new.published_by, p_system => new.published_by is null);
  end if;
  return new;
end $$;
create trigger branch_entry_on_state after update on branch_state for each row execute function branch_entry_on_state();

-- Restore: the branch's own layers set back to what they were right after entry e (switched, never
-- deleted), as one new entry. Its base is e's; the API makes the draft (live branches change only on
-- Publish). Returns the new entry.
create function branch_restore(e uuid) returns uuid language plpgsql security definer set search_path = vdr, pg_temp as $$
declare x branch_entry; br branch; id_ uuid;
begin
  select * into x from branch_entry where id = e;
  if not found or not can_room(file_room(x.file_id)) then raise exception 'not found' using errcode = '42704'; end if;
  br := branch_for_change(x.branch_id);
  perform set_config('vdr.branch_quiet', br.id::text, true);
  update branch_layer set enabled = (layer_id = any(x.own_layers)), changed_by = me(), changed_at = now()
   where branch_id = br.id and enabled is distinct from (layer_id = any(x.own_layers));
  perform set_config('vdr.branch_quiet', '', true);
  id_ := branch_entry_add(br.id, 'restored', null, e, jsonb_build_object('to_seq', x.seq, 'to_name', x.name, 'base_version', x.base_version));
  perform branch_log('branch.restored', br, jsonb_build_object('entry', e, 'seq', x.seq));
  return id_;
end $$;

-- Undo one change to the marks: the layer it added or switched on goes off, the layer it switched off
-- comes back. A new entry; the change itself stays in the history.
create function branch_undo(e uuid) returns uuid language plpgsql security definer set search_path = vdr, pg_temp as $$
declare x branch_entry; br branch; id_ uuid; turn_on boolean;
begin
  select * into x from branch_entry where id = e;
  if not found or not can_room(file_room(x.file_id)) then raise exception 'not found' using errcode = '42704'; end if;
  br := branch_for_change(x.branch_id);
  if x.kind not in ('layer_added', 'edit_added', 'layer_on', 'layer_off') or x.layer_id is null then
    raise exception 'Only a change to the marks or an edit can be undone; restore an earlier version instead' using errcode = '55000';
  end if;
  turn_on := x.kind = 'layer_off';
  if not exists (select 1 from branch_layer where branch_id = br.id and layer_id = x.layer_id and enabled is distinct from turn_on) then
    raise exception 'That change is already undone' using errcode = '55000';
  end if;
  perform set_config('vdr.branch_quiet', br.id::text, true);
  update branch_layer set enabled = turn_on, changed_by = me(), changed_at = now() where branch_id = br.id and layer_id = x.layer_id;
  perform set_config('vdr.branch_quiet', '', true);
  id_ := branch_entry_add(br.id, 'undone', x.layer_id, e, jsonb_build_object('seq', x.seq, 'kind', x.kind, 'on', turn_on));
  perform branch_log('branch.undone', br, jsonb_build_object('entry', e, 'seq', x.seq, 'layer', x.layer_id));
  return id_;
end $$;

create function branch_entry_name(e uuid, p_name text) returns void language plpgsql security definer set search_path = vdr, pg_temp as $$
declare x branch_entry; br branch;
begin
  select * into x from branch_entry where id = e;
  if not found or not can_room(file_room(x.file_id)) then raise exception 'not found' using errcode = '42704'; end if;
  br := branch_for_change(x.branch_id, true);
  update branch_entry set name = nullif(btrim(p_name), ''), named_by = case when nullif(btrim(p_name), '') is null then null else me() end,
                          named_at = case when nullif(btrim(p_name), '') is null then null else now() end where id = e;
  perform branch_log('branch.version_named', br, jsonb_build_object('entry', e, 'seq', x.seq, 'name', p_name));
end $$;

-- A look through the redactions of a state: only staff who hold branches.see_through; each look is an
-- entry of the branch's history and an audit line. Refused (42501) without it; the API serves the words
-- only after this said yes, in the same transaction).
create function branch_see_through(st uuid, p_page int, p_marks int) returns void language plpgsql security definer set search_path = vdr, pg_temp as $$
declare s branch_state; br branch;
begin
  select * into s from branch_state where id = st;
  if not found or not can_room(file_room(s.file_id)) then raise exception 'not found' using errcode = '42704'; end if;
  if not can_in_room('branches.see_through', file_room(s.file_id)) then
    raise exception 'Your role cannot see through redactions' using errcode = '42501';
  end if;
  select * into br from branch where id = s.branch_id;
  perform branch_entry_add(br.id, 'looked_through', p_detail => jsonb_build_object('state', st, 'seq', s.seq, 'page', p_page, 'marks', p_marks));
  perform branch_log('branch.see_through', br, jsonb_build_object('state', st, 'page', p_page, 'marks', p_marks));
end $$;

alter table branch_entry enable row level security;
create policy staff_read on branch_entry for select using (can_room(file_room(file_id)));
create policy worker_read on branch_entry for select to vdr_worker using (true);
grant select on branch_entry to vdr_app, vdr_worker;
revoke all on function branch_entry_frozen(), branch_entry_add(uuid, text, uuid, uuid, jsonb, uuid, boolean), branch_quiet(uuid),
  branch_entry_on_branch(), branch_entry_on_layer(), branch_entry_on_audience(), branch_entry_on_state() from public;
revoke all on function branch_restore(uuid), branch_undo(uuid), branch_entry_name(uuid, text), branch_see_through(uuid, int, int) from public;
grant execute on function branch_restore(uuid), branch_undo(uuid), branch_entry_name(uuid, text), branch_see_through(uuid, int, int) to vdr_app;

revoke all on function branch_layer_base(branch) from public;
revoke all on function branch_layer_create(uuid, jsonb, bytea, text, text, int), branch_state_discard(uuid), branch_follow_decline(uuid) from public;
grant execute on function branch_layer_create(uuid, jsonb, bytea, text, text, int), branch_state_discard(uuid), branch_follow_decline(uuid) to vdr_app;
