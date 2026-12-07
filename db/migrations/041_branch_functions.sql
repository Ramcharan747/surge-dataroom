-- Who is served which line, and every change to a branch (Package E, plan sections 4, 8 and 9).
--
--   my_rendition(f)    the real one: main for staff and for anyone on no branch; the rendition of their
--                      branch's live state; null (served nothing, "being prepared") when they are held by
--                      a clash, their branch has nothing live, has ended or was removed, or they may not
--                      see the file. Null never means main. It costs one open's worth (about 1.4 ms in
--                      038, most of it can_view_file), so Package G resolves it once at open into
--                      view_session.rendition_id and never per page.
--   branch_publish(s)  the one way a state goes live: built and verified clean, no mark to place again,
--                      every edit approved by a second person and edits switched on in the room, a child
--                      made from its parent's live state, nobody held because of this branch, and the
--                      branch not frozen, ended or removed.
--   branch_create, branch_rename, branch_audience_add/remove, branch_layer_add/switch, branch_draft,
--   branch_edit_request/approve/send_back, branch_follow, branch_follow_approve, branch_freeze,
--   branch_set_end, branch_remove (soft, branches.manage), branch_purge (hard, Admin only, after a remove).
--   branch_line(f, who) and branch_held(f): staff's view of who gets what, and who is held.
-- Every change is in the audit log. None of the five existing readers (open_document, session_copy,
-- session_source, session_text_source, compare_sources), the doc_chunk policy or the file listing calls
-- my_rendition yet: Package G switches them, once, with their call sites.
--
-- Safe on the live database: functions only, plus one replaced (my_rendition, same signature, still
-- called by nothing but rendition_blob). No table is touched. lock_timeout as the others.
set search_path = vdr, public;
set local lock_timeout = '3s';

-- ---------------------------------------------------------------- resolution
-- Which line a person is on for a file: the entry that decides (1 person, 2 firm, 3 group), its branch
-- (null: main), and held when the deciding level has entries naming different lines. No entry at all:
-- level null, main. Internal; staff reach it through branch_line.
create function branch_for(f uuid, acc uuid, out level int, out branch_id uuid, out held boolean)
  language plpgsql stable security definer set search_path = vdr, pg_temp as $$
declare n int; gs uuid[];
begin
  held := false;
  select 1, ba.branch_id into level, branch_id from branch_audience ba
   where ba.file_id = f and ba.account_id = acc and ba.removed_at is null;
  if found then return; end if;
  select 2, ba.branch_id into level, branch_id from branch_audience ba join account a on a.org_id = ba.org_id
   where ba.file_id = f and a.id = acc and ba.removed_at is null;
  if found then return; end if;
  level := null; branch_id := null;
  if not exists (select 1 from branch_audience ba where ba.file_id = f and ba.removed_at is null and ba.group_id is not null) then
    return;                                         -- no group entries on this file: skip working out their groups
  end if;
  gs := groups_of(acc);                             -- once, not per row
  select count(distinct coalesce(ba.branch_id, main_rendition())), min(ba.branch_id::text)::uuid into n, branch_id
    from branch_audience ba where ba.file_id = f and ba.removed_at is null and ba.group_id = any(gs);
  if n = 0 then
    level := null; branch_id := null;
  elsif n = 1 then
    level := 3;
  else
    level := 3; branch_id := null; held := true;
  end if;
end $$;

-- The rendition a branch serves now: its live state's, or null when it has nothing live, or it or any
-- branch above it has ended or was removed. Internal.
create function branch_served(b uuid) returns uuid language sql stable security definer set search_path = vdr, pg_temp as $$
  with recursive up as (
    select id, parent_id, expires_at, removed_at from vdr.branch where id = b
    union all
    select p.id, p.parent_id, p.expires_at, p.removed_at from vdr.branch p join up on p.id = up.parent_id
  )
  select s.rendition_id from vdr.branch_state s
  where s.branch_id = b and s.status = 'live'
    and not exists (select 1 from up where up.removed_at is not null or up.expires_at <= now())
$$;

-- Same signature and the same answer for staff and for anyone on no branch as 038.
create or replace function my_rendition(f uuid) returns uuid language plpgsql stable security definer set search_path = vdr, pg_temp as $$
declare fl file; e record;
begin
  if me() is null then return null; end if;
  select * into fl from file where id = f;
  if not found then return null; end if;
  if can_room(fl.room_id) then return main_rendition(); end if;
  if not (fl.status = 'published' and can_view_file(f)) then return null; end if;
  if is_staff() then return main_rendition(); end if;        -- staff never sit on a branch (view as is Package J)
  select * into e from branch_for(f, me());
  if e.held then return null; end if;
  if e.branch_id is null then return main_rendition(); end if;
  return branch_served(e.branch_id);
end $$;

-- Staff: which line someone gets on a file, and what they are served now. For "who sees what" and "view
-- as". Nothing for anyone who does not work in the file's room.
create function branch_line(f uuid, who uuid)
  returns table (level int, branch_id uuid, held boolean, rendition_id uuid)
  language plpgsql stable security definer set search_path = vdr, pg_temp as $$
declare e record;
begin
  if not can_room(file_room(f)) then return; end if;
  select * into e from branch_for(f, who);
  return query select e.level, e.branch_id, e.held,
    case when e.held then null when e.branch_id is null then main_rendition() else branch_served(e.branch_id) end;
end $$;

-- Staff: everyone held on a file (two groups on different lines and no person or firm entry above them),
-- with the lines that clash. A needs-attention item; never resolved silently.
create function branch_held(f uuid) returns table (account_id uuid, name text, lines uuid[])
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select a.id, a.name, array_agg(distinct coalesce(ba.branch_id, vdr.main_rendition()))
  from vdr.branch_audience ba
  join vdr.membership m on m.group_id = ba.group_id
  join vdr.account a on a.id = m.account_id
  where vdr.can_room(vdr.file_room(f)) and ba.file_id = f and ba.removed_at is null and ba.group_id = any(vdr.groups_of(a.id))
    and not exists (select 1 from vdr.branch_audience x where x.file_id = f and x.removed_at is null
                    and (x.account_id = a.id or x.org_id = a.org_id))
  group by a.id, a.name
  having count(distinct coalesce(ba.branch_id, vdr.main_rendition())) > 1
$$;

-- ---------------------------------------------------------------- helpers
create function branch_need(p text, r uuid) returns void language plpgsql stable set search_path = vdr, pg_temp as $$
begin
  if not can_in_room(p, r) then
    raise exception '%', case p when 'branches.approve' then 'Your role cannot approve branch changes'
                                else 'Your role cannot manage branches' end using errcode = '42501';
  end if;
end $$;

-- The branch, locked, for a change by someone who holds perm in its room. Refused when it was removed,
-- and (unless lifecycle) when it is frozen or has ended: a frozen branch accepts no changes.
create function branch_for_change(b uuid, lifecycle boolean default false, perm text default 'branches.manage') returns branch
  language plpgsql set search_path = vdr, pg_temp as $$
declare br branch;
begin
  select * into br from branch where id = b for update;
  if not found or not can_room(file_room(br.file_id)) then
    raise exception 'not found' using errcode = '42704';
  end if;
  perform branch_need(perm, file_room(br.file_id));
  if br.removed_at is not null then raise exception 'That branch was removed' using errcode = '55000'; end if;
  if not lifecycle then
    if br.frozen_at is not null then raise exception 'That branch is frozen' using errcode = '55000'; end if;
    if br.expires_at <= now() then raise exception 'That branch has ended' using errcode = '55000'; end if;
  end if;
  return br;
end $$;

create function branch_log(action text, br branch, detail jsonb default '{}') returns void
  language plpgsql set search_path = vdr, pg_temp as $$
begin
  perform log(action, file_room(br.file_id), jsonb_build_object('file', br.file_id, 'branch', br.id) || detail);
end $$;

-- ---------------------------------------------------------------- making and naming
-- A new branch of a file, optionally under a parent (same file, at most 4 deep). With follow, Follow main
-- is asked for at once (share time); it is on only when a second person approves.
create function branch_create(f uuid, p_name text, parent uuid default null, p_reason text default null,
                              follow boolean default false, ask uuid default null) returns uuid
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare fl file; br branch;
begin
  select * into fl from file where id = f;
  if not found or not can_room(fl.room_id) then raise exception 'not found' using errcode = '42704'; end if;
  perform branch_need('branches.manage', fl.room_id);
  if parent is not null and exists (select 1 from branch where id = parent and (frozen_at is not null or expires_at <= now())) then
    raise exception 'That branch is frozen or has ended' using errcode = '55000';
  end if;
  insert into branch (file_id, parent_id, name, reason, created_by) values (f, parent, btrim(p_name), p_reason, me()) returning * into br;
  perform branch_log('branch.created', br, jsonb_build_object('name', br.name, 'parent', parent));
  if follow then perform branch_follow(br.id, true, ask); end if;
  return br.id;
end $$;

create function branch_rename(b uuid, p_name text) returns void language plpgsql security definer set search_path = vdr, pg_temp as $$
declare br branch := branch_for_change(b, true);
begin
  update branch set name = btrim(p_name) where id = b;
  perform branch_log('branch.renamed', br, jsonb_build_object('old', br.name, 'new', btrim(p_name)));
end $$;

-- ---------------------------------------------------------------- audience
-- Put a person, a firm or a room group on a line of a file: a branch, or main (b null) to set someone
-- apart from the branch their firm or group is on. Refused: staff (they are always on main), a group of
-- another room, a second entry at the same level, or a group entry that would leave someone on two
-- lines at once (the names are given). Takes effect at once; what each line serves still changes only
-- when that line publishes.
create function branch_audience_add(f uuid, b uuid, who uuid default null, firm uuid default null, grp uuid default null) returns uuid
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare fl file; br branch; id_ uuid; clash text;
begin
  select * into fl from file where id = f;
  if not found or not can_room(fl.room_id) then raise exception 'not found' using errcode = '42704'; end if;
  perform branch_need('branches.manage', fl.room_id);
  if b is not null then
    select * into br from branch where id = b and file_id = f for update;
    if not found then raise exception 'not found' using errcode = '42704'; end if;
    if br.removed_at is not null then raise exception 'That branch was removed' using errcode = '55000'; end if;
  end if;
  if num_nonnulls(who, firm, grp) <> 1 then raise exception 'one person, firm or group' using errcode = '22023'; end if;
  if who is not null and exists (select 1 from account where id = who and is_staff) then
    raise exception 'People on the Surge team always see main' using errcode = '22023';
  end if;
  if firm is not null and exists (select 1 from account where org_id = firm and is_staff) then
    raise exception 'People on the Surge team always see main' using errcode = '22023';
  end if;
  if grp is not null and not exists (select 1 from room_group where id = grp and room_id = fl.room_id) then
    raise exception 'That group is not in this room' using errcode = '22023';
  end if;
  perform pg_advisory_xact_lock(hashtext('branch_audience' || f::text));
  select string_agg(coalesce(a.name, o.name, g.name), ', ') into clash from branch_audience x
    left join account a on a.id = x.account_id left join org o on o.id = x.org_id left join room_group g on g.id = x.group_id
   where x.file_id = f and x.removed_at is null
     and (x.account_id = who or x.org_id = firm or x.group_id = grp);
  if clash is not null then
    raise exception '% is already on a line of this file; move them instead', clash using errcode = '23505';
  end if;
  insert into branch_audience (file_id, branch_id, account_id, org_id, group_id, added_by)
    values (f, b, who, firm, grp, me()) returning id into id_;
  if grp is not null then
    select string_agg(h.name, ', ' order by h.name) into clash from branch_held(f) h
     where exists (select 1 from membership m where m.group_id = grp and m.account_id = h.account_id);
    if clash is not null then
      raise exception 'That would put % on two lines of this file. Set them apart first.', clash using errcode = '23505';
    end if;
  end if;
  perform log('branch.audience_added', fl.room_id, jsonb_build_object('file', f, 'branch', b, 'entry', id_,
              'account', who, 'org', firm, 'group', grp));
  return id_;
end $$;

create function branch_audience_remove(entry uuid) returns void language plpgsql security definer set search_path = vdr, pg_temp as $$
declare x branch_audience;
begin
  select * into x from branch_audience where id = entry and removed_at is null for update;
  if not found or not can_room(file_room(x.file_id)) then raise exception 'not found' using errcode = '42704'; end if;
  perform branch_need('branches.manage', file_room(x.file_id));
  update branch_audience set removed_at = now(), removed_by = me() where id = entry;
  perform log('branch.audience_removed', file_room(x.file_id), jsonb_build_object('file', x.file_id, 'branch', x.branch_id, 'entry', entry,
              'account', x.account_id, 'org', x.org_id, 'group', x.group_id));
end $$;

-- ---------------------------------------------------------------- layers
-- A redaction layer made for this branch (file_layer.branch_id = b) joins it. A content edit goes
-- through branch_edit_request, which needs a reason. A child cannot touch its ancestors' layers: they
-- are not its own, and it gets them through its parent's live state.
create function branch_layer_add(b uuid, layer uuid) returns void language plpgsql security definer set search_path = vdr, pg_temp as $$
declare br branch := branch_for_change(b); l file_layer;
begin
  select * into l from file_layer where id = layer;
  if not found or l.file_id <> br.file_id or l.branch_id is distinct from b then
    raise exception 'That layer is not this branch''s' using errcode = '22023';
  end if;
  if l.kind <> 'redaction_set' then
    raise exception 'An edit needs a reason and a second person''s approval' using errcode = '22023';
  end if;
  insert into branch_layer (branch_id, layer_id, added_by) values (b, layer, me());
  perform branch_log('branch.layer_added', br, jsonb_build_object('layer', layer));
end $$;

create function branch_layer_switch(b uuid, layer uuid, p_on boolean) returns void language plpgsql security definer set search_path = vdr, pg_temp as $$
declare br branch := branch_for_change(b);
begin
  update branch_layer set enabled = p_on, changed_by = me(), changed_at = now() where branch_id = b and layer_id = layer;
  if not found then
    raise exception 'Only this branch''s own layers can be switched; inherited ones come from the branch above' using errcode = '22023';
  end if;
  perform branch_log(case when p_on then 'branch.layer_on' else 'branch.layer_off' end, br, jsonb_build_object('layer', layer));
end $$;

-- ---------------------------------------------------------------- edits
create function branch_edit_request(b uuid, layer uuid, p_reason text) returns uuid
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare br branch := branch_for_change(b); l file_layer; id_ uuid;
begin
  if not (select branch_edits from room where id = file_room(br.file_id)) then
    raise exception 'Edited branches are switched off in this room' using errcode = '55000';
  end if;
  select * into l from file_layer where id = layer;
  if not found or l.file_id <> br.file_id or l.branch_id is distinct from b or l.kind = 'redaction_set' then
    raise exception 'That is not an edit on this branch' using errcode = '22023';
  end if;
  insert into branch_edit (branch_id, layer_id, reason, requested_by) values (b, layer, btrim(p_reason), me()) returning id into id_;
  insert into branch_layer (branch_id, layer_id, added_by) values (b, layer, me());
  perform branch_log('branch.edit_requested', br, jsonb_build_object('edit', id_, 'layer', layer, 'reason', btrim(p_reason)));
  return id_;
end $$;

-- A second person with branches.approve approves, never the one who asked. An open state that waited
-- only on this approval becomes a draft that can be published.
create function branch_edit_approve(edit uuid) returns void language plpgsql security definer set search_path = vdr, pg_temp as $$
declare e branch_edit; br branch;
begin
  select * into e from branch_edit where id = edit for update;
  if not found or not can_room(file_room((select file_id from branch where id = e.branch_id))) then
    raise exception 'not found' using errcode = '42704';
  end if;
  br := branch_for_change(e.branch_id, false, 'branches.approve');
  if e.requested_by = me() then raise exception 'Someone else has to approve your own edit' using errcode = '42501'; end if;
  update branch_edit set approved_by = me(), approved_at = now(), sent_back_by = null, sent_back_at = null, sent_back_note = null where id = edit;
  update branch_state s set status = 'draft' where s.branch_id = br.id and s.status = 'needs_approval'
     and not exists (select 1 from file_layer l join branch_edit x on x.layer_id = l.id
                     where l.id = any(s.layers) and l.kind <> 'redaction_set' and x.approved_by is null);
  perform branch_log('branch.edit_approved', br, jsonb_build_object('edit', edit, 'requested_by', e.requested_by));
end $$;

create function branch_edit_send_back(edit uuid, note text default null) returns void language plpgsql security definer set search_path = vdr, pg_temp as $$
declare e branch_edit; br branch;
begin
  select * into e from branch_edit where id = edit for update;
  if not found or not can_room(file_room((select file_id from branch where id = e.branch_id))) then
    raise exception 'not found' using errcode = '42704';
  end if;
  br := branch_for_change(e.branch_id, false, 'branches.approve');
  update branch_edit set approved_by = null, approved_at = null, sent_back_by = me(), sent_back_at = now(), sent_back_note = note where id = edit;
  perform branch_log('branch.edit_sent_back', br, jsonb_build_object('edit', edit, 'note', note));
end $$;

-- ---------------------------------------------------------------- follow main
-- On: a request (who asked, when, optionally a named teammate). It is on only once someone else with
-- branches.approve approves it. Off: at once, no approval, and any request is withdrawn.
create function branch_follow(b uuid, p_on boolean, ask uuid default null) returns void
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare br branch := branch_for_change(b, not p_on);    -- switching off is always allowed, even when frozen
begin
  if not p_on then
    update branch set follow_main = false, follow_requested_by = null, follow_requested_at = null, follow_asked_of = null,
                      follow_approved_by = null, follow_approved_at = null where id = b;
    perform branch_log('branch.follow_off', br);
    return;
  end if;
  if br.follow_main then return; end if;
  if ask is not null and (ask = me() or not acct_can(ask, 'branches.approve') or not acct_can_room(ask, file_room(br.file_id))) then
    raise exception 'Ask someone else on the team who can approve branch changes in this room' using errcode = '22023';
  end if;
  update branch set follow_requested_by = me(), follow_requested_at = now(), follow_asked_of = ask,
                    follow_approved_by = null, follow_approved_at = null where id = b;
  perform branch_log('branch.follow_asked', br, jsonb_build_object('asked_of', ask));
end $$;

create function branch_follow_approve(b uuid) returns void language plpgsql security definer set search_path = vdr, pg_temp as $$
declare br branch := branch_for_change(b, false, 'branches.approve');
begin
  if br.follow_requested_by is null then raise exception 'Nobody asked for this branch to follow main' using errcode = '55000'; end if;
  if br.follow_requested_by = me() then raise exception 'Someone else has to approve your own request' using errcode = '42501'; end if;
  update branch set follow_main = true, follow_approved_by = me(), follow_approved_at = now() where id = b;
  perform branch_log('branch.follow_on', br, jsonb_build_object('requested_by', br.follow_requested_by));
end $$;

-- ---------------------------------------------------------------- freeze, end, remove
-- Frozen: keeps serving its last live state and accepts no change until unfrozen. Ended (end date
-- reached): serves nothing, children included; its history stays.
create function branch_freeze(b uuid, p_on boolean) returns void language plpgsql security definer set search_path = vdr, pg_temp as $$
declare br branch := branch_for_change(b, true);
begin
  update branch set frozen_at = case when p_on then coalesce(frozen_at, now()) end,
                    frozen_by = case when p_on then coalesce(frozen_by, me()) end where id = b;
  perform branch_log(case when p_on then 'branch.frozen' else 'branch.unfrozen' end, br);
end $$;

create function branch_set_end(b uuid, at timestamptz) returns void language plpgsql security definer set search_path = vdr, pg_temp as $$
declare br branch := branch_for_change(b, true);
begin
  update branch set expires_at = at where id = b;
  perform branch_log('branch.end_set', br, jsonb_build_object('old', br.expires_at, 'new', at));
end $$;

-- Removed: serves nothing (its people, and its children's, are held until staff put them on another
-- line), never falls back to main, and is kept with its history.
create function branch_remove(b uuid) returns void language plpgsql security definer set search_path = vdr, pg_temp as $$
declare br branch := branch_for_change(b, true);
begin
  update branch set removed_at = now(), removed_by = me() where id = b;
  update branch_state set status = 'discarded' where branch_id = b and status in ('draft', 'needs_approval', 'needs_update');
  perform branch_log('branch.removed', br);
end $$;

-- Hard remove, Admin only, of a branch already removed: the branch, its children, audience, own layers,
-- edits and states are deleted. Renditions (the recipe and per-page hashes of what was served) and the
-- visits that name them stay; the audit log keeps what the branch was.
create function branch_purge(b uuid) returns void language plpgsql security definer set search_path = vdr, pg_temp as $$
declare br branch; snap jsonb;
begin
  select * into br from branch where id = b for update;
  if not found or not can_room(file_room(br.file_id)) then raise exception 'not found' using errcode = '42704'; end if;
  if not exists (select 1 from account where id = me() and is_staff and status = 'active' and role = 'admin') then
    raise exception 'Only an Admin can delete a branch for good' using errcode = '42501';
  end if;
  if br.removed_at is null then raise exception 'Remove the branch first' using errcode = '55000'; end if;
  with recursive t as (select id from branch where id = b union all select c.id from branch c join t on c.parent_id = t.id)
  select jsonb_build_object(
    'branches', (select jsonb_agg(to_jsonb(x)) from branch x where x.id in (select id from t)),
    'audience', (select jsonb_agg(to_jsonb(x)) from branch_audience x where x.branch_id in (select id from t)),
    'states', (select jsonb_agg(jsonb_build_object('id', s.id, 'branch', s.branch_id, 'seq', s.seq, 'base_version', s.base_version,
                                                   'layers', s.layers, 'rendition', s.rendition_id, 'status', s.status,
                                                   'published_at', s.published_at, 'superseded_at', s.superseded_at))
               from branch_state s where s.branch_id in (select id from t))) into snap;
  perform branch_log('branch.purged', br, jsonb_build_object('was', snap));
  delete from branch where id = b;
end $$;

-- ---------------------------------------------------------------- drafts and publishing
-- A draft of the branch on a main version: its own enabled layers, after (for a child) every layer of
-- its parent's live state, on the same base as that state. Without a base: a root keeps its live base
-- (a layer change) or takes main's current version; a child takes its parent's. Any open draft is
-- discarded (kept, never served). Package F builds its rendition; nothing is served until it is published.
create function branch_draft(b uuid, base int default null) returns uuid language plpgsql security definer set search_path = vdr, pg_temp as $$
declare br branch := branch_for_change(b); par branch_state; v int; own uuid[]; st uuid; waits boolean; seq_ int; bad text;
begin
  if br.parent_id is not null then
    select * into par from branch_state where branch_id = br.parent_id and status = 'live';
    if not found then raise exception 'The branch above has nothing live yet' using errcode = '55000'; end if;
    if base is not null and base <> par.base_version then
      raise exception 'A child is on its parent''s version, v%', par.base_version using errcode = '22023';
    end if;
    v := par.base_version;
  else
    v := coalesce(base, (select base_version from branch_state where branch_id = b and status = 'live'),
                  (select version from file where id = br.file_id));
  end if;
  if not exists (select 1 from file_version where file_id = br.file_id and version = v) then
    raise exception 'There is no version %', v using errcode = '22023';
  end if;
  select array_agg(l.id order by l.ord, l.created_at) into own from branch_layer bl join file_layer l on l.id = bl.layer_id
   where bl.branch_id = b and bl.enabled and l.enabled;
  select string_agg(distinct 'v' || l.base_version, ', ') into bad from file_layer l
   where l.id = any(own) and l.kind <> 'redaction_set' and l.base_version <> v;
  if bad is not null then
    raise exception 'An edit on this branch was made on %; redo it on v%', bad, v using errcode = '55000';
  end if;
  update branch_state set status = 'discarded' where branch_id = b and status in ('draft', 'needs_approval', 'needs_update');
  select coalesce(max(seq), 0) + 1 into seq_ from branch_state where branch_id = b;
  own := coalesce(par.layers, '{}') || coalesce(own, '{}');
  waits := exists (select 1 from file_layer l left join branch_edit x on x.layer_id = l.id
                   where l.id = any(own) and l.kind <> 'redaction_set' and x.approved_by is null);
  insert into branch_state (branch_id, file_id, seq, base_version, layers, parent_state_id, status, created_by)
    values (b, br.file_id, seq_, v, own, par.id, case when waits then 'needs_approval' else 'draft' end, me()) returning id into st;
  perform branch_log('branch.draft', br, jsonb_build_object('state', st, 'base_version', v, 'layers', own));
  return st;
end $$;

-- The one way a state goes live (plan section 4): the previous live state is superseded in the same
-- transaction, so the audience moves from one to the other with nothing in between.
create function branch_publish(state uuid) returns void language plpgsql security definer set search_path = vdr, pg_temp as $$
declare s branch_state; br branch; r rendition; par branch_state; held text; anc text;
begin
  select * into s from branch_state where id = state;
  if not found or not can_room(file_room(s.file_id)) then raise exception 'not found' using errcode = '42704'; end if;
  br := branch_for_change(s.branch_id);
  select * into s from branch_state where id = state for update;
  with recursive up as (select id, parent_id, expires_at, removed_at, name from branch where id = br.parent_id
                        union all select p.id, p.parent_id, p.expires_at, p.removed_at, p.name from branch p join up on p.id = up.parent_id)
  select string_agg(name, ', ') into anc from up where removed_at is not null or expires_at <= now();
  if anc is not null then raise exception 'The branch above (%) has ended or was removed', anc using errcode = '55000'; end if;
  if s.status = 'needs_update' then raise exception 'Some marks have to be placed again first' using errcode = '55000'; end if;
  if s.status not in ('draft', 'needs_approval') then raise exception 'Only a draft can be published' using errcode = '55000'; end if;
  -- built and verified
  select * into r from rendition where id = s.rendition_id;
  if not found or r.status <> 'ready' then raise exception 'This draft is still being prepared' using errcode = '55000'; end if;
  if r.file_id <> s.file_id or r.base_version <> s.base_version or r.layers is distinct from s.layers then
    raise exception 'This draft''s rendition was built from something else' using errcode = '55000';
  end if;
  if not coalesce((r.verify_report->>'clean')::boolean, false) then
    raise exception 'The check of this draft found something; it cannot go live' using errcode = '55000';
  end if;
  if coalesce((s.carry_report->>'lost')::int, 0) > 0 or coalesce((s.carry_report->>'ambiguous')::int, 0) > 0 then
    raise exception 'Some marks have to be placed again first' using errcode = '55000';
  end if;
  if exists (select 1 from unnest(s.layers) x left join file_layer l on l.id = x where l.id is null or not l.enabled) then
    raise exception 'A layer in this draft was switched off since; make a new draft' using errcode = '55000';
  end if;
  -- a child goes live only on its parent's live state
  if br.parent_id is not null then
    select * into par from branch_state where branch_id = br.parent_id and status = 'live';
    if not found or s.parent_state_id is distinct from par.id then
      raise exception 'The branch above changed; update this one first' using errcode = '55000';
    end if;
  end if;
  -- edits: switched on in the room, and each approved by someone other than who asked
  if exists (select 1 from file_layer l where l.id = any(s.layers) and l.kind <> 'redaction_set') then
    if not (select branch_edits from room where id = file_room(br.file_id)) then
      raise exception 'Edited branches are switched off in this room' using errcode = '55000';
    end if;
    if exists (select 1 from file_layer l left join branch_edit x on x.layer_id = l.id
               where l.id = any(s.layers) and l.kind <> 'redaction_set'
                 and (x.approved_by is null or x.approved_by = x.requested_by)) then
      raise exception 'An edit on this branch needs a second person''s approval' using errcode = '55000';
    end if;
  end if;
  -- nobody on two lines because of this branch
  select string_agg(h.name, ', ' order by h.name) into held from branch_held(br.file_id) h where br.id = any(h.lines);
  if held is not null then
    raise exception '% would be on two lines of this file. Set them apart first.', held using errcode = '55000';
  end if;
  update branch_state set status = 'superseded', superseded_at = now() where branch_id = br.id and status = 'live';
  update branch_state set status = 'live', published_by = me(), published_at = now() where id = state;
  perform branch_log('branch.published', br, jsonb_build_object('state', state, 'seq', s.seq, 'base_version', s.base_version,
                                                               'rendition', s.rendition_id, 'layers', s.layers));
end $$;

-- ---------------------------------------------------------------- grants
revoke all on function branch_for(uuid, uuid), branch_served(uuid), branch_need(text, uuid), branch_for_change(uuid, boolean, text),
  branch_log(text, branch, jsonb) from public;
revoke all on function my_rendition(uuid), branch_line(uuid, uuid), branch_held(uuid),
  branch_create(uuid, text, uuid, text, boolean, uuid), branch_rename(uuid, text),
  branch_audience_add(uuid, uuid, uuid, uuid, uuid), branch_audience_remove(uuid),
  branch_layer_add(uuid, uuid), branch_layer_switch(uuid, uuid, boolean),
  branch_edit_request(uuid, uuid, text), branch_edit_approve(uuid), branch_edit_send_back(uuid, text),
  branch_follow(uuid, boolean, uuid), branch_follow_approve(uuid), branch_freeze(uuid, boolean), branch_set_end(uuid, timestamptz),
  branch_remove(uuid), branch_purge(uuid), branch_draft(uuid, int), branch_publish(uuid) from public;
grant execute on function my_rendition(uuid), branch_line(uuid, uuid), branch_held(uuid),
  branch_create(uuid, text, uuid, text, boolean, uuid), branch_rename(uuid, text),
  branch_audience_add(uuid, uuid, uuid, uuid, uuid), branch_audience_remove(uuid),
  branch_layer_add(uuid, uuid), branch_layer_switch(uuid, uuid, boolean),
  branch_edit_request(uuid, uuid, text), branch_edit_approve(uuid), branch_edit_send_back(uuid, text),
  branch_follow(uuid, boolean, uuid), branch_follow_approve(uuid), branch_freeze(uuid, boolean), branch_set_end(uuid, timestamptz),
  branch_remove(uuid), branch_purge(uuid), branch_draft(uuid, int), branch_publish(uuid) to vdr_app;
