-- Real email: a durable outbox and the send_mail job (Package Z, 23 Nov 2026).
--
-- Used only when VDR_MAIL_MODE=smtp. In the default log mode nothing writes here and mail goes to the log
-- file exactly as before.
--
-- A message is one row. Its text and HTML are encrypted by the API with the master key before they reach
-- the database (a sign-in code is in the text, and a database copy must not give anyone a working code),
-- bound to the row's id, and are wiped once the message is sent or has failed for good; the row itself
-- stays as a record of what was sent to whom and when.
--
-- Each row queues one send_mail job (its own small pool, dataroom/mail_jobs.py). Sign-in codes are urgent
-- (priority 10) and go before everything else. A failed send never fails the request that queued it: the
-- row waits for its next try with growing gaps (1, 2, 5, 15, 30, 60, 120 minutes), and the worker's
-- minute chores queue a job for each row whose time has come. After 8 tries it is failed for good.
--
-- Safe on the live database: one new, empty table, its functions and grants. Nothing existing changes.
set search_path = vdr, public;

create table mail_outbox (
  id uuid primary key,                       -- made by the API, so the encryption can be bound to it
  to_email citext not null,
  subject text not null check (length(subject) between 1 and 300),
  body bytea,                                -- encrypted text and HTML (JSON); null once sent or failed
  kind text not null default 'notice' check (kind ~ '^[a-z_]{1,32}$'),
  priority smallint not null default 100,
  status text not null default 'queued' check (status in ('queued', 'sending', 'sent', 'failed')),
  attempts int not null default 0,
  next_at timestamptz not null default now(),
  locked_at timestamptz,
  last_error text,
  created_at timestamptz not null default now(),
  sent_at timestamptz
);
create index mail_outbox_due on mail_outbox (next_at) where status in ('queued', 'sending');
alter table mail_outbox enable row level security;
create policy worker_all on mail_outbox for all to vdr_worker using (true) with check (true);
grant select, update on mail_outbox to vdr_worker;

-- The API (and the worker, for its own notices) queue a message. Returns nothing the caller can misuse.
create function mail_queue(p_id uuid, p_to citext, p_subject text, p_body bytea, p_kind text, p_priority int)
  returns void language plpgsql security definer set search_path = vdr, pg_temp as $$
begin
  insert into mail_outbox (id, to_email, subject, body, kind, priority) values (p_id, p_to, left(p_subject, 300), p_body, p_kind, p_priority);
  insert into job (kind, payload, priority) values ('send_mail', jsonb_build_object('mail', p_id), p_priority);
end $$;

-- Rows whose next try is due and that have no job waiting: the worker's minute chores queue one each.
create function mail_requeue_due() returns int language plpgsql security definer set search_path = vdr, pg_temp as $$
declare n int;
begin
  -- a send that stopped mid-way (a worker restart) is tried again after 5 minutes
  update mail_outbox set status = 'queued' where status = 'sending' and locked_at < now() - interval '5 minutes';
  insert into job (kind, payload, priority)
    select 'send_mail', jsonb_build_object('mail', m.id), m.priority from mail_outbox m
    where m.status = 'queued' and m.next_at <= now()
      and not exists (select 1 from job j where j.kind = 'send_mail' and j.status in ('queued', 'running') and j.payload->>'mail' = m.id::text);
  get diagnostics n = row_count;
  return n;
end $$;

revoke all on function mail_queue(uuid, citext, text, bytea, text, int), mail_requeue_due() from public;
grant execute on function mail_queue(uuid, citext, text, bytea, text, int) to vdr_app, vdr_worker;
grant execute on function mail_requeue_due() to vdr_worker;
