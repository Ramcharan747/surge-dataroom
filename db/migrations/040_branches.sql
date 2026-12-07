-- Branches: per-audience lines of a file, built from layers (Package E of the content editing and
-- branches plan, sections 4 and 8; Ram's decisions of 16 Nov 2026).
--
-- A branch hangs off a file. Its content is layers only: every layer of its ancestors plus its own. It
-- is never a version: no file_version row is ever made for one, so branches never appear in main's
-- version history. What its audience is served is a published state (branch_state, status 'live')
-- that names the rendition built for it. A change (a layer switched on or off, an edit, a new main
-- version) makes a draft state; nothing reaches the audience until a draft is published.
--
--   branch           the tree (parent, at most 4 deep, same file), name and reason (staff only), follow
--                    main with who asked and who approved, freeze, end date, soft remove.
--   branch_audience  who is on which line of a file: a person, a firm or a room group, each on a
--                    branch or explicitly on main (null branch). A person entry beats a firm entry, which
--                    beats a group entry, so a person can be set apart from their firm. Two entries at
--                    the same level can never name one person: refused when added, and if a membership
--                    change makes one later, that person is held (served nothing) until staff choose.
--   branch_layer     a branch's own layers, each on or off for that branch. A child inherits its
--                    ancestors' layers through their live state and can only add.
--   branch_edit      the approval record of a content edit on a branch (a reason, who asked, a second
--                    person who approved, or sent it back).
--   branch_state     every state of a branch: base version, the layer list, the rendition, the parent's
--                    state it was made from, status, carry report, who published it and when it stopped
--                    being live. Kept for good: the history of what each audience was shown.
--   room.branch_edits  edited branches are off by default and switched on per room (Ram, decision 3).
--   view_session.branch_state_id  the state a visit was served (set at open by Package G), so a trace
--                    names the person, the branch and the state; renditions alone are shared between
--                    branches whose content is the same.
--   Permissions: branches.manage (make and change branches, who is on them, publish) and
--   branches.approve (approve follow main and edits; never one's own request).
--
-- Every change goes through the functions in 041; the API's role only reads these tables, and only staff
-- who work in the room read them. Outside people read none of it: a branch name is never shown to the
-- people on it.
--
-- Safe on the live database: additive only. New tables are empty. room gains a NOT NULL column with a
-- constant default (stored in the catalogue since PostgreSQL 11: no rewrite, no scan). view_session and
-- file_layer gain a nullable column or a foreign key added NOT VALID (no scan; file_layer is empty and
-- every view_session value is null). staff_role (a handful of rows) gets the two permissions for the
-- three built-in roles that already hold everything, as 026 did, so nothing anyone can do today changes.
-- lock_timeout 3s: it fails rather than queue the API behind a long transaction, and is run again.
set search_path = vdr, public;
set local lock_timeout = '3s';

-- ---------------------------------------------------------------- the permissions
-- After files.share, as the Roles screen lists them. Deal lead and Member get both on deploy (as does
-- Admin's row, which allows everything anyway); Read only and custom roles do not.
create or replace function grantable_perms() returns text[] language sql immutable as $$
  select array['rooms.create', 'rooms.settings',
               'files.upload', 'files.create', 'files.publish', 'files.delete', 'files.redact', 'files.edit', 'files.share',
               'branches.manage', 'branches.approve',
               'people.invite', 'people.access', 'share.edit',
               'questions.answer', 'requests.manage',
               'oversight.activity', 'oversight.trace']
$$;
update staff_role r set perms = array(select g.p from unnest(grantable_perms()) with ordinality g(p, n)
                                      where g.p = any(r.perms) or g.p in ('branches.manage', 'branches.approve') order by g.n)
 where r.id in ('admin', 'deal_lead', 'member') and not r.perms @> array['branches.manage', 'branches.approve'];

-- ---------------------------------------------------------------- edited branches, per room
alter table room add column branch_edits boolean not null default false;
-- Only someone who may change the room's settings may change this one (own trigger, as 026 did).
create function room_branch_edits_check() returns trigger language plpgsql set search_path = vdr, pg_temp as $$
begin
  if current_user = 'vdr_app' and new.branch_edits is distinct from old.branch_edits
     and not can_in_room('rooms.settings', old.id) then
    raise exception 'Your role cannot change room settings' using errcode = '42501';
  end if;
  return new;
end $$;
create trigger room_branch_edits_check before update on room for each row execute function room_branch_edits_check();

-- ---------------------------------------------------------------- branch
create table branch (
  id uuid primary key default gen_random_uuid(),
  file_id uuid not null references file on delete cascade,
  parent_id uuid,
  depth int not null default 1 check (depth between 1 and 4),       -- a root is 1; set by the tree check
  name text not null check (length(name) between 1 and 120 and name = btrim(name)),   -- staff only
  reason text check (reason is null or length(reason) <= 2000),
  follow_main boolean not null default false,                        -- on only once a second person approved
  follow_requested_by uuid references account,
  follow_requested_at timestamptz,
  follow_asked_of uuid references account,                           -- the teammate named in the request (shown and told; any approver may answer)
  follow_approved_by uuid references account,
  follow_approved_at timestamptz,
  frozen_at timestamptz,
  frozen_by uuid references account,
  expires_at timestamptz,                                            -- end date: from then on it serves nothing
  removed_at timestamptz,
  removed_by uuid references account,
  created_by uuid not null references account,
  created_at timestamptz not null default now(),
  unique (id, file_id),
  foreign key (parent_id, file_id) references branch (id, file_id) on delete cascade,   -- a parent is on the same file
  check (parent_id is null or parent_id <> id),
  check ((follow_requested_by is null) = (follow_requested_at is null)),
  check ((follow_approved_by is null) = (follow_approved_at is null)),
  check (not follow_main or (follow_approved_by is not null and follow_requested_by is not null
                             and follow_approved_by <> follow_requested_by)),
  check ((frozen_at is null) = (frozen_by is null)),
  check ((removed_at is null) = (removed_by is null))
);
create index branch_file on branch (file_id);
create index branch_parent on branch (parent_id);

-- The tree: the parent is fixed when the branch is made (so no cycle can ever form), on the same file,
-- not removed, and the branch is at most 4 deep. The file never changes either.
create function branch_tree_check() returns trigger language plpgsql set search_path = vdr, pg_temp as $$
declare p branch;
begin
  if tg_op = 'UPDATE' then
    if new.parent_id is distinct from old.parent_id or new.file_id <> old.file_id or new.depth <> old.depth then
      raise exception 'a branch keeps its file and its parent' using errcode = '23514';
    end if;
    return new;
  end if;
  if new.parent_id is null then
    new.depth := 1;
    return new;
  end if;
  select * into p from branch where id = new.parent_id;
  if not found or p.file_id <> new.file_id then
    raise exception 'a branch''s parent is a branch of the same file' using errcode = '23503';
  end if;
  if p.removed_at is not null then
    raise exception 'That branch was removed' using errcode = '23514';
  end if;
  if p.depth >= 4 then
    raise exception 'Branches go at most 4 deep' using errcode = '23514';
  end if;
  new.depth := p.depth + 1;
  return new;
end $$;
create trigger branch_tree_check before insert or update on branch for each row execute function branch_tree_check();

-- file_layer.branch_id (038) now names a branch of the same file. Removing a branch never deletes its
-- layers; only an Admin's hard remove (branch_purge) does, through this cascade.
alter table file_layer add constraint file_layer_branch foreign key (branch_id, file_id) references branch (id, file_id)
  on delete cascade not valid;

-- ---------------------------------------------------------------- who is on which line
create table branch_audience (
  id uuid primary key default gen_random_uuid(),
  file_id uuid not null references file on delete cascade,
  branch_id uuid,                                   -- null: main (someone set apart from a branch their firm or group is on)
  account_id uuid references account,
  org_id uuid references org,
  group_id uuid references room_group on delete cascade,
  added_by uuid not null references account,
  added_at timestamptz not null default now(),
  removed_by uuid references account,
  removed_at timestamptz,
  foreign key (branch_id, file_id) references branch (id, file_id) on delete cascade,
  check (num_nonnulls(account_id, org_id, group_id) = 1),
  check ((removed_at is null) = (removed_by is null))
);
-- One entry per person, per firm and per group on a file at a time: the same-level clash is refused when
-- it is added. (Two groups naming one person is checked in branch_audience_add, with the names shown.)
create unique index branch_audience_person on branch_audience (file_id, account_id) where removed_at is null and account_id is not null;
create unique index branch_audience_firm on branch_audience (file_id, org_id) where removed_at is null and org_id is not null;
create unique index branch_audience_group on branch_audience (file_id, group_id) where removed_at is null and group_id is not null;
create index branch_audience_branch on branch_audience (branch_id);

-- ---------------------------------------------------------------- a branch's own layers
create table branch_layer (
  branch_id uuid not null references branch on delete cascade,
  layer_id uuid not null references file_layer on delete cascade,
  enabled boolean not null default true,            -- on or off for this branch (file_layer.enabled is the layer itself)
  added_by uuid not null references account,
  added_at timestamptz not null default now(),
  changed_by uuid references account,
  changed_at timestamptz,
  primary key (branch_id, layer_id)
);
create index branch_layer_layer on branch_layer (layer_id);

-- ---------------------------------------------------------------- edits need a reason and a second person
create table branch_edit (
  id uuid primary key default gen_random_uuid(),
  branch_id uuid not null references branch on delete cascade,
  layer_id uuid not null unique references file_layer on delete cascade,
  reason text not null check (length(btrim(reason)) between 1 and 2000),
  requested_by uuid not null references account,
  requested_at timestamptz not null default now(),
  approved_by uuid references account,
  approved_at timestamptz,
  sent_back_by uuid references account,
  sent_back_at timestamptz,
  sent_back_note text check (sent_back_note is null or length(sent_back_note) <= 2000),
  check (approved_by is null or approved_by <> requested_by),
  check ((approved_by is null) = (approved_at is null)),
  check ((sent_back_by is null) = (sent_back_at is null)),
  check (approved_by is null or sent_back_by is null)
);
create index branch_edit_branch on branch_edit (branch_id);

-- ---------------------------------------------------------------- states: what was, is and will be shown
create table branch_state (
  id uuid primary key default gen_random_uuid(),
  branch_id uuid not null,
  file_id uuid not null,
  seq int not null,                                  -- 1, 2, 3 ... per branch ("State 3")
  base_version int not null,                         -- the main version it is built on
  layers uuid[] not null default '{}',               -- every layer applied, ancestors' first, then its own by order
  parent_state_id uuid references branch_state,      -- for a child: the parent's live state it was made from
  rendition_id uuid references rendition,            -- set when built (Package F); required to publish
  status text not null default 'draft'
    check (status in ('draft', 'needs_approval', 'needs_update', 'live', 'superseded', 'discarded')),
  carry_report jsonb,                                -- from a rebase: {"lost": n, "ambiguous": n, ...}
  created_by uuid references account,                -- null when a rebase job made it
  created_at timestamptz not null default now(),
  published_by uuid references account,              -- null when it went live on its own (follow main, Package F)
  published_at timestamptz,
  superseded_at timestamptz,                         -- live from published_at until here
  foreign key (branch_id, file_id) references branch (id, file_id) on delete cascade,
  foreign key (file_id, base_version) references file_version on delete cascade,
  unique (branch_id, seq),
  check ((status in ('live', 'superseded')) = (published_at is not null)),
  check ((status = 'superseded') = (superseded_at is not null))
);
create unique index branch_state_live on branch_state (branch_id) where status = 'live';
create unique index branch_state_open on branch_state (branch_id) where status in ('draft', 'needs_approval', 'needs_update');
create index branch_state_rendition on branch_state (rendition_id);

-- A state's recipe never changes. Its rendition and carry report are filled in while it is a draft and
-- fixed once it has been live. Only branch_publish (which runs as the owner) makes a state live or
-- superseded; neither the API's role nor the worker can, whatever they update. Never deleted, except
-- with its branch (an Admin's hard remove) or its version.
create function branch_state_check() returns trigger language plpgsql set search_path = vdr, pg_temp as $$
begin
  if tg_op = 'DELETE' then
    if pg_trigger_depth() > 1 then return old; end if;
    raise exception 'a branch''s states are its history; they are kept' using errcode = '42501';
  end if;
  if tg_op = 'INSERT' then
    if current_user in ('vdr_app', 'vdr_worker') and new.status not in ('draft', 'needs_approval', 'needs_update') then
      raise exception 'only a draft can be made; publishing makes it live' using errcode = '42501';
    end if;
    return new;
  end if;
  if (new.id, new.branch_id, new.file_id, new.seq, new.base_version, new.layers, new.parent_state_id, new.created_by, new.created_at)
     is distinct from (old.id, old.branch_id, old.file_id, old.seq, old.base_version, old.layers, old.parent_state_id, old.created_by, old.created_at) then
    raise exception 'a branch state''s recipe never changes; make another' using errcode = '42501';
  end if;
  if old.status in ('live', 'superseded', 'discarded')
     and (new.rendition_id is distinct from old.rendition_id or new.carry_report is distinct from old.carry_report) then
    raise exception 'what a published state served never changes' using errcode = '42501';
  end if;
  if new.status is distinct from old.status then
    if old.status in ('superseded', 'discarded') or (old.status = 'live' and new.status <> 'superseded') then
      raise exception 'a state that was live is only ever superseded' using errcode = '42501';
    end if;
    if current_user in ('vdr_app', 'vdr_worker') and new.status in ('live', 'superseded') then
      raise exception 'only publishing makes a state live' using errcode = '42501';
    end if;
  end if;
  return new;
end $$;
create trigger branch_state_check before insert or update or delete on branch_state for each row execute function branch_state_check();

-- ---------------------------------------------------------------- which state a visit was served
alter table view_session add column branch_state_id uuid;
alter table view_session add constraint view_session_branch_state foreign key (branch_state_id) references branch_state
  on delete set null not valid;

-- ---------------------------------------------------------------- row-level security
-- Staff who work in the room read everything about a file's branches; nobody outside Surge reads any
-- of it. The API's role writes nothing directly: every change is a function in 041 that checks the
-- permission, freeze, end date, approval and conflicts, and writes the audit log. The worker (Package F)
-- reads, makes drafts (a rebase) and fills in a draft's rendition and carry report.
alter table branch enable row level security;
alter table branch_audience enable row level security;
alter table branch_layer enable row level security;
alter table branch_edit enable row level security;
alter table branch_state enable row level security;
create policy staff_read on branch for select using (can_room(file_room(file_id)));
create policy staff_read on branch_audience for select using (can_room(file_room(file_id)));
create policy staff_read on branch_layer for select using (exists (select 1 from branch b where b.id = branch_id));   -- branch's own policy applies
create policy staff_read on branch_edit for select using (exists (select 1 from branch b where b.id = branch_id));
create policy staff_read on branch_state for select using (can_room(file_room(file_id)));
create policy worker_read on branch for select to vdr_worker using (true);
create policy worker_read on branch_audience for select to vdr_worker using (true);
create policy worker_read on branch_layer for select to vdr_worker using (true);
create policy worker_read on branch_edit for select to vdr_worker using (true);
create policy worker_all on branch_state for all to vdr_worker using (true) with check (true);
grant select on branch, branch_audience, branch_layer, branch_edit, branch_state to vdr_app, vdr_worker;
grant insert, update (rendition_id, carry_report, status) on branch_state to vdr_worker;
revoke all on function room_branch_edits_check(), branch_tree_check(), branch_state_check() from public;
