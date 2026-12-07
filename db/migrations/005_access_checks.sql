-- Server-side checks on page fetches. Nothing in the browser can stop someone reading the page
-- bytes with developer tools or a script (docs/research/devtools-extraction.md), so the server
-- watches how pages are fetched instead: it slows a visit that fetches faster than anyone reads,
-- and flags patterns that only a script or a shared login produces. Flags are for Surge to look
-- at; only the rate limit acts on its own.
--
-- Only what every request carries anyway is kept (address, browser string, request headers).
-- Nothing is read from the person's device.
set search_path = vdr, public;

create table page_fetch (
  id bigint generated always as identity primary key,
  session_id uuid not null references view_session on delete cascade,
  page_no int not null,
  at timestamptz not null default now(),
  ip inet,
  agent text,
  from_viewer boolean not null,     -- carried the headers our viewer sends from our own page
  throttled boolean not null default false
);
create index page_fetch_session on page_fetch (session_id, at);

alter table page_fetch enable row level security;
create policy staff_read on page_fetch for select using (is_staff());
grant select on page_fetch to vdr_app;

-- Record one fetch and say whether to serve it. A visit may fetch RATE_LIMIT pages a minute:
-- fast scrolling with prefetch stays well below it; a script pulling a whole document does not.
create function record_fetch(s uuid, p_page int, p_ip inet, p_agent text, p_from_viewer boolean, rate_limit int default 40)
  returns boolean language plpgsql security definer set search_path = vdr, pg_temp as $$
declare recent int;
begin
  if not exists (select 1 from view_session where id = s and account_id = me()) then
    raise exception 'not allowed' using errcode = '42501';
  end if;
  select count(*) into recent from page_fetch where session_id = s and at > now() - interval '1 minute' and not throttled;
  insert into page_fetch (session_id, page_no, ip, agent, from_viewer, throttled)
    values (s, p_page, p_ip, left(p_agent, 300), p_from_viewer, recent >= rate_limit);
  return recent < rate_limit;
end $$;

-- Visits in a room that look unusual, newest first. Staff only.
create function access_flags(r uuid, since interval default '30 days')
  returns table (session_id uuid, account_id uuid, name text, email citext, org text, file_id uuid, file text,
                 started_at timestamptz, pages_fetched int, seconds int, addresses int, browsers int,
                 not_from_viewer int, throttled int, reasons text[])
  language sql stable security definer set search_path = vdr, pg_temp as $$
  with v as (
    select vs.id, vs.account_id, vs.file_id, vs.started_at,
           count(distinct pf.page_no) filter (where not pf.throttled)::int as pages_fetched,
           coalesce((select sum(pv.seconds) from page_view pv where pv.session_id = vs.id), 0)::int as seconds,
           count(distinct pf.ip)::int as addresses,
           count(distinct pf.agent)::int as browsers,
           count(*) filter (where not pf.from_viewer)::int as not_from_viewer,
           count(*) filter (where pf.throttled)::int as throttled
    from view_session vs join file f on f.id = vs.file_id join page_fetch pf on pf.session_id = vs.id
    where f.room_id = r and vs.started_at > now() - since
    group by vs.id
  )
  select v.id, a.id, a.name, a.email, o.name, f.id, f.name, v.started_at, v.pages_fetched, v.seconds,
         v.addresses, v.browsers, v.not_from_viewer, v.throttled,
         array_remove(array[
           case when v.throttled >= 3 then 'fetched pages faster than anyone reads' end,
           case when v.pages_fetched >= 15 and v.seconds = 0 and v.started_at < now() - interval '2 minutes'
                then 'fetched many pages but none was on screen' end,
           case when v.not_from_viewer > 0 then 'pages fetched from outside the viewer' end,
           case when v.addresses > 1 then 'one visit used from several addresses' end,
           case when v.browsers > 1 then 'one visit used from several browsers' end
         ], null)
  from v join account a on a.id = v.account_id left join org o on o.id = a.org_id join file f on f.id = v.file_id
  where vdr.is_staff() and not a.is_staff
    and (v.throttled >= 3 or (v.pages_fetched >= 15 and v.seconds = 0 and v.started_at < now() - interval '2 minutes')
         or v.not_from_viewer > 0 or v.addresses > 1 or v.browsers > 1)
  order by v.started_at desc
$$;

revoke execute on function record_fetch(uuid, int, inet, text, boolean, int), access_flags(uuid, interval) from public;
grant execute on function record_fetch(uuid, int, inet, text, boolean, int), access_flags(uuid, interval) to vdr_app;
