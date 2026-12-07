-- Spreadsheets drawn as sheets (13 Nov 2026).
--
-- An Excel, OpenDocument or CSV upload is still turned into a PDF (downloads, redaction and the
-- staff tools use it), and is now also read into a layout: sizes, looks and the text every cell
-- shows. The sheet viewer draws picture tiles from that layout; no cell text goes to the browser.
--
-- 1. sheet_layout: where the encrypted layout of a file version is stored.
-- 2. sheet_number: every number shown on every sheet, digits only, with its sheet, row and column.
--    Tracing reads the numbers in a leaked picture and looks them up here to find which workbook
--    and sheet it shows, across the whole room.
-- 3. tile_sent: what each visit was sent, as a recipe and a hash per tile (as page_sent does for
--    pages), so a trace can draw the tile again.
-- 4. sheet_view: reading time per sheet of a workbook, as page_view is per page. The Reading panel
--    shows it by sheet name (sheet_layout.names).
set search_path = vdr, public;

create table sheet_layout (
  file_id uuid not null references file on delete cascade,
  version int not null,
  storage_key text not null,
  wrapped_key bytea not null,
  aad text not null,
  sheets int not null,
  names text[] not null default '{}',     -- tab names in order, null for a hidden sheet; shown to staff in the Reading panel
  created_at timestamptz not null default now(),
  primary key (file_id, version)
);
alter table sheet_layout enable row level security;
create policy staff_read on sheet_layout for select using (can_room(file_room(file_id)));
grant select on sheet_layout to vdr_app;

create table sheet_number (
  file_id uuid not null,
  version int not null,
  sheet_no int not null,
  row_no int not null,
  col_no int not null,
  digits text not null,
  foreign key (file_id, version) references sheet_layout on delete cascade
);
create index sheet_number_digits on sheet_number (digits);
create index sheet_number_file on sheet_number (file_id, version);
alter table sheet_number enable row level security;
-- Only people who may trace a leak in the room can look numbers up.
create policy trace_read on sheet_number for select using (can_in_room('oversight.trace', file_room(file_id)));
grant select on sheet_number to vdr_app;

-- Record the layout of a version and its numbers. Allowed for whoever was allowed to add that
-- version (the same rule as set_original, 012).
create function set_sheet_layout(f uuid, v int, p_storage_key text, p_wrapped bytea, p_aad text, p_sheets int, p_names text[],
                                 p_sheet int[], p_row int[], p_col int[], p_digits text[])
  returns void language plpgsql security definer set search_path = vdr, pg_temp as $$
declare r uuid := file_room(f);
begin
  if not (can_in_room('files.upload', r) or can_in_room('files.edit', r) or can_in_room('files.redact', r)
          or (can_in_room('files.create', r) and v = 1 and exists (select 1 from file where id = f and uploaded_by = me()))
          or (not is_staff() and v = 1 and exists (select 1 from file where id = f and uploaded_by = me()))
          or (not is_staff() and my_file_can_edit(f) and exists (select 1 from file_version x where x.file_id = f and x.version = v
                                                                  and x.created_by = me() and x.source = 'edit'))) then
    raise exception 'not allowed' using errcode = '42501';
  end if;
  insert into sheet_layout (file_id, version, storage_key, wrapped_key, aad, sheets, names)
    values (f, v, p_storage_key, p_wrapped, p_aad, p_sheets, p_names);
  insert into sheet_number (file_id, version, sheet_no, row_no, col_no, digits)
    select f, v, s, rw, cl, d from unnest(p_sheet, p_row, p_col, p_digits) as t(s, rw, cl, d);
end $$;

-- The layout of the version a visit is reading. Same access rule as session_copy and session_source:
-- nothing comes back once access is withdrawn.
create function session_sheet(s uuid)
  returns table (file_id uuid, version int, storage_key text, wrapped_key bytea, aad text, sheets int)
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select sl.file_id, sl.version, sl.storage_key, sl.wrapped_key, sl.aad, sl.sheets
  from view_session vs join marked_copy m on m.id = vs.copy_id join file f on f.id = vs.file_id
  join sheet_layout sl on sl.file_id = f.id and sl.version = m.version
  where vs.id = s and vs.account_id = vdr.me()
    and (vdr.can_room(f.room_id) or (f.status = 'published' and vdr.can_view_file(f.id)))
$$;

create table tile_sent (
  session_id uuid not null references view_session on delete cascade,
  sheet_no int not null,
  scale int not null,               -- per cent: zoom times device pixels per CSS pixel
  ratio int not null,               -- device pixels per CSS pixel (the visible line is drawn that much larger)
  label text not null,              -- the visible line as it was printed
  recipe int not null,              -- how the tile was built (sheet.RECIPE)
  hashes jsonb not null default '{}',   -- "x,y" of the tile: sha256 of the pixels sent
  first_at timestamptz not null default now(),
  primary key (session_id, sheet_no, scale, ratio)
);
alter table tile_sent enable row level security;
create policy staff_read on tile_sent for select using (
  can_in_room('oversight.trace', visit_room(session_id)) or can_in_room('oversight.activity', visit_room(session_id)));
grant select on tile_sent to vdr_app;

-- Log one tile as sent. Only the person whose visit it is can add to it, and a hash once written
-- is never replaced.
create function record_tile(s uuid, p_sheet int, p_scale int, p_ratio int, p_part text, p_hash text, p_label text, p_recipe int)
  returns void language plpgsql security definer set search_path = vdr, pg_temp as $$
begin
  if not exists (select 1 from view_session where id = s and account_id = me()) then
    raise exception 'not allowed' using errcode = '42501';
  end if;
  insert into tile_sent (session_id, sheet_no, scale, ratio, label, recipe, hashes)
    values (s, p_sheet, p_scale, p_ratio, p_label, p_recipe, jsonb_build_object(p_part, p_hash))
  on conflict (session_id, sheet_no, scale, ratio) do update
    set hashes = jsonb_build_object(p_part, p_hash) || tile_sent.hashes
    where not tile_sent.hashes ? p_part;
end $$;

revoke execute on function set_sheet_layout(uuid, int, text, bytea, text, int, text[], int[], int[], int[], text[]),
  session_sheet(uuid), record_tile(uuid, int, int, int, text, text, text, int) from public;
grant execute on function set_sheet_layout(uuid, int, text, bytea, text, int, text[], int[], int[], int[], text[]),
  session_sheet(uuid), record_tile(uuid, int, int, int, text, text, text, int) to vdr_app;

-- Reading time per sheet. Written by the reader's own viewer (as page_view is), read by people with
-- oversight of the room.
create table sheet_view (
  session_id uuid not null references view_session on delete cascade,
  sheet_no int not null check (sheet_no between 1 and 60),
  seconds int not null default 0,
  first_at timestamptz not null default now(),
  primary key (session_id, sheet_no)
);
alter table sheet_view enable row level security;
create policy own_sheets on sheet_view for all
  using (exists (select 1 from view_session s where s.id = session_id and s.account_id = me()))
  with check (exists (select 1 from view_session s where s.id = session_id and s.account_id = me()));
create policy staff_read on sheet_view for select using (can_in_room('oversight.activity', visit_room(session_id)));
grant select, insert, update on sheet_view to vdr_app;

-- Same as 011, with the time spent on sheets counted with the time spent on pages.
create or replace function access_flags(r uuid, since interval default '30 days')
  returns table (session_id uuid, account_id uuid, name text, email citext, org text, file_id uuid, file text,
                 started_at timestamptz, pages_fetched int, seconds int, addresses int, browsers int,
                 not_from_viewer int, throttled int, reasons text[])
  language sql stable security definer set search_path = vdr, pg_temp as $$
  with s as (select * from app_settings),
  v as (
    select vs.id, vs.account_id, vs.file_id, vs.started_at,
           count(distinct pf.page_no) filter (where not pf.throttled)::int as pages_fetched,
           (coalesce((select sum(pv.seconds) from page_view pv where pv.session_id = vs.id), 0)
            + coalesce((select sum(sv.seconds) from sheet_view sv where sv.session_id = vs.id), 0))::int as seconds,
           count(distinct pf.ip)::int as addresses,
           count(distinct pf.agent)::int as browsers,
           count(*) filter (where not pf.from_viewer)::int as not_from_viewer,
           count(*) filter (where pf.throttled)::int as throttled
    from view_session vs join file f on f.id = vs.file_id join page_fetch pf on pf.session_id = vs.id
    where f.room_id = r and vs.started_at > now() - since
    group by vs.id
  ),
  w as (
    select v.*, array_remove(array[
             case when v.throttled >= s.flag_throttled then 'fetched pages faster than anyone reads' end,
             case when v.pages_fetched >= s.flag_unseen_pages and v.seconds = 0 and v.started_at < now() - interval '2 minutes'
                  then 'fetched many pages but none was on screen' end,
             case when s.flag_outside_viewer and v.not_from_viewer > 0 then 'pages fetched from outside the viewer' end,
             case when s.flag_shared_login and v.addresses > 1 then 'one visit used from several addresses' end,
             case when s.flag_shared_login and v.browsers > 1 then 'one visit used from several browsers' end
           ], null) as reasons
    from v, s
  )
  select w.id, a.id, a.name, a.email, o.name, f.id, f.name, w.started_at, w.pages_fetched, w.seconds,
         w.addresses, w.browsers, w.not_from_viewer, w.throttled, w.reasons
  from w join account a on a.id = w.account_id left join org o on o.id = a.org_id join file f on f.id = w.file_id
  where vdr.can_in_room('oversight.activity', r) and not a.is_staff and cardinality(w.reasons) > 0
  order by w.started_at desc
$$;
