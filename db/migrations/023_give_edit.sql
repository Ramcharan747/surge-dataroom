set search_path = vdr, public;
-- Who may give Edit (13 Nov, Ram: "decided by admin"). Kept apart from 019, which the live database
-- had already applied when this was built.

-- Share links: making a link at Edit, raising one to Edit or turning an Edit link back on needs share.edit.
create or replace function share_link_check() returns trigger language plpgsql security definer set search_path = vdr, pg_temp as $$
begin
  if tg_op = 'INSERT' then
    if new.file_id is not null and not exists (select 1 from file f where f.id = new.file_id and f.room_id = new.room_id and f.status <> 'removed') then
      raise exception 'That file is not in this room' using errcode = '22023';
    end if;
    if new.folder_id is not null and not exists (select 1 from folder f where f.id = new.folder_id and f.room_id = new.room_id and f.removed_at is null) then
      raise exception 'That folder is not in this room' using errcode = '22023';
    end if;
    if not (acct_can_room(new.created_by, new.room_id) and acct_can(new.created_by, link_perm(new))) then
      raise exception 'Your role cannot change who a file is shared with' using errcode = '42501';
    end if;
    if new.level = 'edit' and not acct_can(new.created_by, 'share.edit') then
      raise exception 'Your role cannot give Edit. An admin decides who can.' using errcode = '42501';
    end if;
  elsif new.edited_at is distinct from old.edited_at then
    if not (acct_can_room(new.edited_by, new.room_id) and acct_can(new.edited_by, link_perm(new))) then
      raise exception 'Your role cannot change who a file is shared with' using errcode = '42501';
    end if;
    -- raising a link to Edit, or turning an Edit link back on, gives Edit
    if new.level = 'edit' and (old.level <> 'edit' or (old.off_at is not null and new.off_at is null))
       and not acct_can(new.edited_by, 'share.edit') then
      raise exception 'Your role cannot give Edit. An admin decides who can.' using errcode = '42501';
    end if;
  end if;
  if new.domain is not null and (tg_op = 'INSERT' or new.domain is distinct from old.domain)
     and exists (select 1 from account a join org o on o.id = a.org_id where a.is_staff and o.domain = new.domain) then
    raise exception 'A link for the Surge domain is not needed: add the person to the room under Surge team' using errcode = '22023';
  end if;
  return new;
end $$;

-- ---------------------------------------------------------------- who may give Edit
-- 13 Nov, Ram: "Who can give Edit is decided by admin." A role permission, share.edit ("Give Edit
-- when sharing"), set in Settings > Roles. Without it a person may still share View only. It covers
-- every way Edit is given: a firm or a person on a folder or a file (by hand, by invitation or by
-- approving a request) and share links (making one at Edit, raising one to Edit, turning an Edit
-- link back on). Admins always have it.
create or replace function grantable_perms() returns text[] language sql immutable as $$
  select array['rooms.create', 'rooms.settings',
               'files.upload', 'files.create', 'files.publish', 'files.delete', 'files.redact', 'files.edit', 'files.share',
               'people.invite', 'people.access', 'share.edit',
               'questions.answer',
               'oversight.activity', 'oversight.trace']
$$;
-- Until today anyone who could share could give Edit, so every role that can share keeps it and
-- nothing anyone can do changes on deploy. Read only (and any role that cannot share) does not get it.
-- Kept in catalogue order, as the Roles screen lists them.
update staff_role r set perms = array(select g.p from unnest(grantable_perms()) with ordinality g(p, n)
                                      where g.p = any(r.perms) or g.p = 'share.edit' order by g.n)
 where r.perms && array['files.share', 'people.access'] and not 'share.edit' = any(r.perms);

-- Entries the API's role writes: giving Edit (a new entry at Edit, or raising one to Edit) needs
-- share.edit in that room. Keeping or lowering Edit does not. Not security definer, so current_user
-- tells the API's statements apart from link_redeem(), whose link was checked when it was set.
create function give_edit_check() returns trigger language plpgsql set search_path = vdr, pg_temp as $$
declare r uuid; had boolean := false;
begin
  if current_user <> 'vdr_app' or not new.can_edit or (tg_op = 'UPDATE' and old.can_edit) then return new; end if;
  -- an upsert fires this for the row it would insert: an existing entry at Edit is kept, not given
  if tg_table_name = 'file_perm' then
    r := file_room(new.file_id);
    if tg_op = 'INSERT' then
      had := exists (select 1 from file_perm p where p.file_id = new.file_id and p.can_edit
                     and (p.group_id = new.group_id or p.account_id = new.account_id));
    end if;
  elsif tg_table_name = 'folder_perm' then
    r := folder_room(new.folder_id);
    if tg_op = 'INSERT' then
      had := exists (select 1 from folder_perm p where p.folder_id = new.folder_id and p.group_id = new.group_id and p.can_edit);
    end if;
  else
    r := folder_room(new.folder_id);
    if tg_op = 'INSERT' then
      had := exists (select 1 from folder_person_perm p where p.folder_id = new.folder_id and p.account_id = new.account_id and p.can_edit);
    end if;
  end if;
  if not had and not can_in_room('share.edit', r) then
    raise exception 'Your role cannot give Edit. An admin decides who can.' using errcode = '42501';
  end if;
  return new;
end $$;
create trigger give_edit_check before insert or update on file_perm for each row execute function give_edit_check();
create trigger give_edit_check before insert or update on folder_perm for each row execute function give_edit_check();
create trigger give_edit_check before insert or update on folder_person_perm for each row execute function give_edit_check();
revoke execute on function give_edit_check() from public;
