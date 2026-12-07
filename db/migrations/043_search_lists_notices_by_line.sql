-- Search, lists and notices follow each person's line (Package G, plan section 9, 16 Nov 2026).
--
--   doc_chunk  The read policy admits a page row only when it is of what the caller is served: main's
--              rows at the current version for anyone on main, the rows of their branch's rendition for
--              anyone on a branch, nothing for anyone held. A file with no lines (file.lined false, 042)
--              takes the same path as before, with one boolean more; my_line is asked only for lined files.
--   my_lines   For the file list: what a person on a branch is shown instead of main's version, page
--              count, size and "Updated" (their live state's), and "being prepared" for anyone held.
--              Main's version number is never shown to them.
--   file_on_main  Staff: which of these people are on main for a file. "Notify people" and the upload's
--              "tell people when it is ready" email only them: a new main version is not news to
--              someone whose branch did not change, and they are not told main changed.
--
-- Safe on the live database: one policy replaced (in one transaction, so no reader ever sees doc_chunk
-- without one) and functions added. No table is touched. lock_timeout as the others.
-- See docs/DECISIONS.md, "Leak paths: every reader serves the person's own line".
set search_path = vdr, public;
set local lock_timeout = '3s';

drop policy visible on doc_chunk;
create policy visible on doc_chunk for select using (
  exists (select 1 from file f
          where f.id = doc_chunk.file_id
            and f.status not in ('removed', 'blocked', 'checking')
            and (is_staff() or (f.status = 'published' and not file_scan_held(f.id)))
            and case when doc_chunk.rendition_id is null
                     then f.version = doc_chunk.version
                          and (not f.lined or (my_line(f.id)).rendition_id = main_rendition())
                     else f.lined and doc_chunk.rendition_id = (my_line(f.id)).rendition_id end));

-- For each of these files that has lines and that the caller may see, when their line is not main:
-- the facts of what they are served. rendition_id null: held or being prepared (version, pages, size
-- and date null too). Files without lines, files they cannot see, and files on which they are on main
-- give no row: the list's own columns are theirs.
create function my_lines(fs uuid[])
  returns table (file_id uuid, rendition_id uuid, version int, pages int, bytes bigint, updated_at timestamptz)
  language plpgsql stable security definer set search_path = vdr, pg_temp as $$
declare fl file; l record; b uuid;
begin
  if me() is null or is_staff() then return; end if;              -- staff are always on main
  for fl in select * from file x where x.id = any(fs) and x.lined and x.status = 'published' loop
    l := my_line(fl.id);
    if l.rendition_id = main_rendition() then continue; end if;
    if l.rendition_id is null then
      if not can_view_file(fl.id) then continue; end if;           -- not theirs: nothing, as for any file they cannot see
      return query select fl.id, null::uuid, null::int, null::int, null::bigint, null::timestamptz;
      continue;
    end if;
    b := (branch_for(fl.id, me())).branch_id;
    return query select fl.id, r.id, r.base_version, r.pages, null::bigint,
                        (select s.published_at from branch_state s where s.branch_id = b and s.status = 'live')
                 from rendition r where r.id = l.rendition_id;
  end loop;
end $$;

-- Staff who work in the file's room: which of these accounts are served main on the file.
create function file_on_main(f uuid, who uuid[]) returns uuid[]
  language plpgsql stable security definer set search_path = vdr, pg_temp as $$
declare out uuid[] := '{}'; w uuid; e record;
begin
  if not can_room(file_room(f)) then return out; end if;
  if not coalesce((select lined from file where id = f), false) then return who; end if;
  foreach w in array coalesce(who, '{}') loop
    select * into e from branch_for(f, w);
    if not e.held and e.branch_id is null then out := out || w; end if;
  end loop;
  return out;
end $$;

revoke all on function my_lines(uuid[]), file_on_main(uuid, uuid[]) from public;
grant execute on function my_lines(uuid[]), file_on_main(uuid, uuid[]) to vdr_app;
grant execute on function file_on_main(uuid, uuid[]) to vdr_worker;
