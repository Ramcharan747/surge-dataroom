-- 028: each firm's own website icon (13 Nov 2026).
--
-- Firms (org) are shown with their website's icon wherever they appear. The worker fetches it from
-- https://<domain> (never through a third-party favicon service, which would learn which firms are in
-- our deals), the document service decodes it (a stranger's bytes) and gives back a 128 x 128 PNG, and
-- only that PNG is kept here, never what the website sent. dataroom/orgicon.py has the details.
--
-- A job is queued when a firm is added or its domain changes. The worker's minute chores queue the rest:
-- firms never fetched, fetched for another domain, or fetched more than 30 days ago (a failed fetch is
-- tried again after a day). `python -m dataroom.worker icons` queues everything due at once (the
-- one-off backfill after this migration).
--
-- Who may see an icon is who may see the firm: the read rule asks the org table, as the caller, so
-- staff_sees_org (011) and own_org (001) decide, and nothing about it needs changing when they do.
set search_path = vdr, public;

create table org_icon (
  org_id uuid primary key references org on delete cascade,
  domain citext,                                    -- the domain this was fetched for; another domain on the org means stale
  outcome text not null check (outcome in ('ok', 'none', 'failed')),
  png bytea,                                        -- 128 x 128 PNG made by the document service; only when outcome is ok
  version text generated always as (substr(encode(sha256(png), 'hex'), 1, 12)) stored,   -- ETag and ?v= for browsers
  source text,                                      -- where it came from (the icon's address), for staff checking a wrong icon
  source_w int,                                     -- the size of the frame it was made from (under 32 px is kept, but blurry)
  source_h int,
  error text,                                       -- why none or failed, one plain line
  fetched_at timestamptz not null default now(),   -- the last try
  next_at timestamptz not null,                    -- when to try again: 30 days after ok or none, a day after a failure
  check ((outcome = 'ok') = (png is not null)),
  check (png is null or (octet_length(png) <= 131072 and substring(png from 1 for 8) = '\x89504e470d0a1a0a'::bytea))
);
create index org_icon_next on org_icon (next_at);

alter table org_icon enable row level security;
-- Seen exactly when the firm is seen: the subquery on org runs under org's own rules for the caller.
create policy as_org on org_icon for select using (exists (select 1 from org o where o.id = org_id));
create policy worker_all on org_icon for all to vdr_worker using (true) with check (true);
grant select on org_icon to vdr_app;
grant select, insert, update, delete on org_icon to vdr_worker;

-- The worker reads a firm's domain to fetch for it, and nothing else of the org table.
create policy worker_read on org for select to vdr_worker using (true);
grant select (id, domain) on org to vdr_worker;

-- A new firm, or a firm whose domain changed: queue a fetch (once; a fetch already waiting is enough,
-- it reads the domain when it runs). Security definer because the API role has no rights on job.
create function org_icon_queue() returns trigger language plpgsql security definer set search_path = vdr, pg_temp as $$
begin
  -- only a waiting fetch counts: one already running may have read the old domain
  if not exists (select 1 from job where kind = 'org_icon' and status = 'queued' and payload->>'org' = new.id::text) then
    insert into job (kind, payload, priority) values ('org_icon', jsonb_build_object('org', new.id), 100);
  end if;
  return new;
end $$;
create trigger org_icon_new after insert on org for each row execute function org_icon_queue();
create trigger org_icon_domain after update of domain on org for each row
  when (new.domain is distinct from old.domain) execute function org_icon_queue();
revoke execute on function org_icon_queue() from public;

-- Firms whose icon is due: never fetched, fetched for another domain, or past next_at; none already
-- waiting or running. For the worker's chores and the backfill.
create function org_icon_due(n int) returns table (org_id uuid)
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select o.id from org o left join org_icon i on i.org_id = o.id
   where (i.org_id is null or i.domain is distinct from o.domain or i.next_at <= now())
     and not exists (select 1 from job j where j.kind = 'org_icon' and j.status in ('queued', 'running')
                     and j.payload->>'org' = o.id::text)
   order by i.next_at nulls first
   limit n
$$;
revoke execute on function org_icon_due(int) from public;
grant execute on function org_icon_due(int) to vdr_worker;
