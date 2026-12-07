-- View as, and who sees which line across a room (Package I, docs/BRANCH_API.md sections 2.6, 2.7, 3.12).
--
--   branch_view_as(f, b, st)   staff who work in the file's room read a branch's live state (or any state of
--                              it with a rendition: history, a draft) as its audience gets it, on THEIR OWN
--                              visit and THEIR OWN marked copy of that rendition: their code and email are
--                              on every page. Nothing of any recipient is made or touched: no visit, copy,
--                              token or share link. The copy keeps the staff member's own code when they
--                              already hold a copy of the file and the builder's carry exists (Package F's
--                              rendition_carry_copy, called only when present, so merging F changes no line
--                              here); else a new code of theirs. The visit records the rendition and leaves
--                              branch_state_id null: that column means "a visit the audience was served"
--                              (history, disclosure record), and with it null the visit readers of
--                              Package G take a staff visit as it is, without asking whether the staff
--                              member's own line moved. The state is in the audit log (branch.viewed_as).
--                              Not built, or evicted: a build is queued at priority 10 and the answer is
--                              "preparing"; never main's pages in place of the branch's. With p_rendition:
--                              a version from the branch's history (a rendition made of this branch's and
--                              its ancestors' layers only), for the history preview; state_id is null.
--   branch_builds(f)           staff: the build job of each draft that has no rendition yet.
--   branch_room_lines(rm, f)   staff: every outside person in the room's groups, for every file of the
--                              room (or one), with whether they may see it, the entry that decides their
--                              line, held, and the rendition served. For the Share "Sees" column and the
--                              Who sees what grid. Nothing for anyone who does not work in the room.
--
-- Safe on the live database: two new functions; no table or existing function is touched.
set search_path = vdr, public;
set local lock_timeout = '3s';

create function branch_view_as(f uuid, b uuid, st uuid default null, client_ip inet default null, agent text default null,
                               p_rendition uuid default null)
  returns table (session_id uuid, copy_id uuid, code char(8), copy_status text, pages_done int, reused boolean,
                 rendition_id uuid, state_id uuid)
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare fl file; br branch; s branch_state; rn rendition; c marked_copy; src marked_copy; sid uuid; again boolean := true; cid uuid;
begin
  select * into fl from file where id = f;
  if not found or me() is null or not is_staff() or not can_room(fl.room_id) then
    raise exception 'not found' using errcode = '42704';
  end if;
  select * into br from branch x where x.id = b and x.file_id = f;
  if not found then raise exception 'not found' using errcode = '42704'; end if;
  if p_rendition is not null then                     -- a version from the history (preview): a recipe of this branch's own layers
    select * into rn from rendition x where x.id = p_rendition and x.file_id = f;
    if not found then raise exception 'not found' using errcode = '42704'; end if;
    if exists (select 1 from unnest(rn.layers) u(l) left join file_layer lay on lay.id = u.l
               where lay.id is null or lay.branch_id is null
                  or lay.branch_id not in (with recursive up as (select x.id, x.parent_id from branch x where x.id = b
                                                                union all select p.id, p.parent_id from branch p join up on p.id = up.parent_id)
                                          select up.id from up)) then
      raise exception 'That is not a version of this branch' using errcode = '22023';
    end if;
  elsif st is null then
    select * into s from branch_state x where x.branch_id = b and x.status = 'live';
    if not found then raise exception 'This branch has nothing live yet' using errcode = '55000'; end if;
  else
    select * into s from branch_state x where x.id = st and x.branch_id = b;
    if not found then raise exception 'not found' using errcode = '42704'; end if;
  end if;
  if p_rendition is null and s.rendition_id is null then
    if s.status = 'needs_update' then raise exception 'Some marks have to be placed again first' using errcode = '55000'; end if;
    if s.status in ('superseded', 'discarded', 'live') then raise exception 'That state has no rendition' using errcode = '55000'; end if;
    return query select null::uuid, null::uuid, null::char(8), 'preparing'::text, 0, false, null::uuid, s.id;
    return;
  end if;
  if p_rendition is null then
    select * into rn from rendition x where x.id = s.rendition_id;
  end if;
  if rn.status = 'failed' and rn.blob_key is null then
    raise exception 'This rendition could not be built' using errcode = '55000';
  end if;
  if rn.blob_key is null or rn.status <> 'ready' then
    perform pg_advisory_xact_lock(hashtext('rendition' || rn.id::text));
    if not exists (select 1 from job j where j.kind = 'build_rendition' and j.status in ('queued', 'running') and j.payload->>'rendition' = rn.id::text) then
      insert into job (kind, file_id, payload, priority) values ('build_rendition', f, jsonb_build_object('rendition', rn.id), 10);
    else
      update job j set priority = 10 where j.kind = 'build_rendition' and j.status = 'queued' and j.payload->>'rendition' = rn.id::text and j.priority > 10;
    end if;
    return query select null::uuid, null::uuid, null::char(8), 'preparing'::text, 0, false, rn.id, case when p_rendition is null then s.id end;
    return;
  end if;
  perform pg_advisory_xact_lock(hashtext(f::text || me()::text));
  select * into c from marked_copy m where m.file_id = f and m.version = rn.base_version and m.rendition_id = rn.id and m.account_id = me();
  if not found then
    again := false;
    select * into src from marked_copy m where m.file_id = f and m.account_id = me() and m.status = 'ready' and m.version <= rn.base_version
      order by m.version desc, m.created_at desc limit 1;
    if src.id is not null and to_regprocedure('vdr.rendition_carry_copy(uuid, uuid, integer)') is not null then
      execute 'select vdr.rendition_carry_copy($1, $2, 10)' into cid using src.id, rn.id;     -- Package F, once merged
      select * into c from marked_copy where id = cid;
    else
      insert into marked_copy (file_id, version, code, rendition_id, account_id, assigned_at)
        values (f, rn.base_version, new_code(), rn.id, me(), now()) returning * into c;
      insert into job (kind, file_id, payload, priority) values ('mark_copy', f, jsonb_build_object('copy', c.id), 10);
    end if;
  elsif c.status = 'failed' then
    update marked_copy set status = 'queued', pages_done = 0 where id = c.id returning * into c;
    insert into job (kind, file_id, payload, priority) values ('mark_copy', f, jsonb_build_object('copy', c.id), 10);
  end if;
  if c.status <> 'ready' then perform hurry_copy(c.id); end if;
  insert into view_session (code, account_id, file_id, copy_id, ip, user_agent, rendition_id)
    values (c.code, me(), f, c.id, client_ip, agent, rn.id) returning id into sid;
  perform log('branch.viewed_as', fl.room_id, jsonb_build_object('file', f, 'branch', b, 'state', case when p_rendition is null then s.id end, 'seq', case when p_rendition is null then s.seq end,
                                                                'preview', p_rendition is not null,
                                                                'rendition', rn.id, 'session', sid, 'copy', c.id));
  return query select sid, c.id, c.code, c.status, c.pages_done, again, rn.id, case when p_rendition is null then s.id end;
end $$;

create function branch_room_lines(rm uuid, only_file uuid default null)
  returns table (file_id uuid, account_id uuid, name text, email citext, org_id uuid, org_name text, sees boolean,
                 level int, branch_id uuid, held boolean, served uuid)
  language sql stable security definer set search_path = vdr, pg_temp as $$
  with people as (
    select distinct a.id, a.name, a.email, a.org_id, o.name as org_name
    from vdr.membership m join vdr.room_group g on g.id = m.group_id join vdr.account a on a.id = m.account_id
    left join vdr.org o on o.id = a.org_id
    where g.room_id = rm and m.status <> 'removed' and not a.is_staff),
  files as (
    select f.id, f.status from vdr.file f
    where f.room_id = rm and f.status not in ('removed', 'blocked', 'checking') and (only_file is null or f.id = only_file))
  select fl.id, p.id, p.name, p.email, p.org_id, p.org_name,
         fl.status = 'published' and coalesce(vdr.file_level_core(fl.id, p.id, vdr.groups_of(p.id)) >= 'view', false),
         bf.level, bf.branch_id, bf.held,
         case when bf.held then null when bf.branch_id is null then vdr.main_rendition() else vdr.branch_served(bf.branch_id) end
  from files fl cross join people p cross join lateral vdr.branch_for(fl.id, p.id) bf
  where vdr.can_room(rm)
  order by fl.id, p.org_name, p.name
$$;

-- Staff: where each draft of a file's branches is in its build before it has a rendition (the API's role
-- cannot read job): the newest build_rendition job of each state, with its error when it failed.
create function branch_builds(f uuid) returns table (state_id uuid, status text, error text)
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select distinct on (j.payload->>'state') (j.payload->>'state')::uuid, j.status, left(j.error, 300)
  from vdr.job j
  where vdr.can_room(vdr.file_room(f)) and j.file_id = f and j.kind = 'build_rendition' and j.payload ? 'state'
  order by j.payload->>'state', j.id desc
$$;

revoke all on function branch_view_as(uuid, uuid, uuid, inet, text, uuid), branch_room_lines(uuid, uuid), branch_builds(uuid) from public;
grant execute on function branch_view_as(uuid, uuid, uuid, inet, text, uuid), branch_room_lines(uuid, uuid), branch_builds(uuid) to vdr_app;
