set search_path = vdr, public;

-- Ram, 12 Nov 2026: "no restrictions, a folder can have more folders". Folders nest to any depth.
-- The tree keeps its two rules: a folder stays in its room and never goes inside itself.
-- The walks up and down the tree keep a guard far beyond any real tree, so a bad row can never
-- make a query run forever.

create or replace function folder_chain(fo uuid) returns table (id uuid, depth int)
  language sql stable security definer set search_path = vdr, pg_temp as $$
  with recursive up(id, parent_id, depth) as (
    select f.id, f.parent_id, 0 from vdr.folder f where f.id = fo
    union all
    select f.id, f.parent_id, up.depth + 1 from vdr.folder f join up on f.id = up.parent_id where up.depth < 1000)
  select up.id, up.depth from up
$$;

create or replace function folder_tree_check() returns trigger language plpgsql security definer set search_path = vdr, pg_temp as $$
begin
  if new.parent_id is null then return new; end if;
  if not exists (select 1 from folder where id = new.parent_id and room_id = new.room_id and removed_at is null) then
    raise exception 'That folder is not in this room' using errcode = '22023';
  end if;
  if exists (select 1 from folder_chain(new.parent_id) c where c.id = new.id) then
    raise exception 'A folder cannot go inside itself' using errcode = '22023';
  end if;
  return new;
end $$;

revoke execute on function folder_chain(uuid), folder_tree_check() from public, vdr_app;

-- ---------------------------------------------------------------- thumbnails
-- A first-page picture for the grid view, made from any finished marked copy of the current
-- version. The picture is 240 px wide: enough to recognise a document, too small to read it.
-- The same people who may see the file in the list may see its picture.
create function file_thumb_copy(fi uuid) returns table (copy_id uuid, version int)
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select m.id, m.version
  from vdr.file f join vdr.marked_copy m on m.file_id = f.id and m.version = f.version and m.status = 'ready'
  where f.id = fi and f.status not in ('removed', 'blocked', 'checking')
    and (vdr.can_room(f.room_id) or (f.status = 'published' and vdr.can_view_file(f.id)))
  order by m.ready_at nulls last limit 1
$$;
revoke execute on function file_thumb_copy(uuid) from public;
grant execute on function file_thumb_copy(uuid) to vdr_app;
