-- Pages at the screen's own resolution (13 Nov 2026).
--
-- The viewer now asks for each page at exactly the number of screen pixels it will cover, in
-- full-width strips, so text is sharp on any screen and a screenshot is pixel for pixel what was
-- sent. Three things follow in the database:
--
-- 1. What was sent is no longer stored as a file per visit and page. It is decided completely by
--    (file version, page, width, copy, code, label), so that recipe is logged here with a hash of
--    the pixels of each strip. Tracing builds the page again and checks it against the hash.
--    Visits from before this change keep their stored pages and are traced as before.
-- 2. The page limit counts distinct pages. One page is now several requests (its strips), and
--    zooming fetches the same page again at another width; neither is reading faster.
-- 3. The page route needs the clean PDF of the version a visit is reading, to draw it sharp.
set search_path = vdr, public;

alter table page_fetch add column width int, add column strip int;     -- both null: a whole page at 1224, as before

create table page_sent (
  session_id uuid not null references view_session on delete cascade,
  page_no int not null,
  width int not null,
  height int not null,
  label text not null,              -- the visible line as it was printed
  recipe int not null,              -- how the page was built (copies.RECIPE)
  hashes jsonb not null default '{}',   -- strip number, or "page" for a download: sha256 of the pixels sent
  first_at timestamptz not null default now(),
  primary key (session_id, page_no, width)
);
alter table page_sent enable row level security;
create policy staff_read on page_sent for select using (
  can_in_room('oversight.trace', visit_room(session_id)) or can_in_room('oversight.activity', visit_room(session_id)));
grant select on page_sent to vdr_app;

-- Log one strip (or one whole page) as sent. Only the person whose visit it is can add to it, and
-- a hash once written is never replaced.
create function record_sent(s uuid, p_page int, p_width int, p_height int, p_part text, p_hash text, p_label text, p_recipe int)
  returns void language plpgsql security definer set search_path = vdr, pg_temp as $$
begin
  if not exists (select 1 from view_session where id = s and account_id = me()) then
    raise exception 'not allowed' using errcode = '42501';
  end if;
  insert into page_sent (session_id, page_no, width, height, label, recipe, hashes)
    values (s, p_page, p_width, p_height, p_label, p_recipe, jsonb_build_object(p_part, p_hash))
  on conflict (session_id, page_no, width) do update
    set hashes = jsonb_build_object(p_part, p_hash) || page_sent.hashes
    where not page_sent.hashes ? p_part;
end $$;

-- The clean PDF of the version a visit is reading. Same access rule as session_copy (011).
create function session_source(s uuid)
  returns table (storage_key text, wrapped_key bytea, aad text)
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select fv.storage_key, fv.wrapped_key, fv.aad
  from view_session vs join marked_copy m on m.id = vs.copy_id join file f on f.id = vs.file_id
  join file_version fv on fv.file_id = f.id and fv.version = m.version
  where vs.id = s and vs.account_id = vdr.me()
    and (vdr.can_room(f.room_id) or (f.status = 'published' and vdr.can_view_file(f.id)))
$$;

-- Record one fetch and say whether to serve it.
--   p_width null   a whole page at 1224 (visits opened before this change, or anything not our
--                  viewer): every fetch counts, RATE_LIMIT a minute, as before.
--   p_width set    one strip of a page: RATE_LIMIT distinct pages a minute. More strips of a page
--                  already being read, or the same page at another zoom, are not counted. A hard
--                  ceiling on requests (60 per page of the limit) stops one page being hammered.
drop function record_fetch(uuid, int, inet, text, boolean, int);
create function record_fetch(s uuid, p_page int, p_ip inet, p_agent text, p_from_viewer boolean, rate_limit int default 40,
                             p_width int default null, p_strip int default null)
  returns boolean language plpgsql security definer set search_path = vdr, pg_temp as $$
declare ok boolean; pages int; total int; seen boolean;
begin
  if not exists (select 1 from view_session where id = s and account_id = me()) then
    raise exception 'not allowed' using errcode = '42501';
  end if;
  if p_width is null then
    select count(*) < rate_limit into ok from page_fetch
      where session_id = s and at > now() - interval '1 minute' and not throttled and width is null;
  else
    select count(distinct page_no), count(*), coalesce(bool_or(page_no = p_page), false) into pages, total, seen from page_fetch
      where session_id = s and at > now() - interval '1 minute' and not throttled;
    ok := total < rate_limit * 60 and (seen or pages < rate_limit);
  end if;
  insert into page_fetch (session_id, page_no, ip, agent, from_viewer, throttled, width, strip)
    values (s, p_page, p_ip, left(p_agent, 300), p_from_viewer, not ok, p_width, p_strip);
  return ok;
end $$;

revoke execute on function record_fetch(uuid, int, inet, text, boolean, int, int, int),
  record_sent(uuid, int, int, int, text, text, text, int), session_source(uuid) from public;
grant execute on function record_fetch(uuid, int, inet, text, boolean, int, int, int),
  record_sent(uuid, int, int, int, text, text, text, int), session_source(uuid) to vdr_app;
