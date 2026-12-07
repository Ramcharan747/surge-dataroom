-- Conversations at scale: what each person has already read, and which Surge teammate owns a thread.
-- Additive only: no existing table, policy or function changes here.
set search_path = vdr, public;

-- How far each person has read each thread. A thread is new to someone when a comment by anyone
-- else is later than their mark. Each person only ever sees and writes their own marks.
create table thread_read (
  thread_id uuid not null references thread on delete cascade,
  account_id uuid not null references account on delete cascade,
  read_at timestamptz not null default now(),
  primary key (account_id, thread_id)
);
alter table thread_read enable row level security;
create policy own_marks on thread_read for all
  using (account_id = me())
  with check (account_id = me() and exists (select 1 from thread t where t.id = thread_id));   -- only threads they can see
grant select, insert, update, delete on thread_read to vdr_app;

-- Existing threads start as read by Surge and by everyone up to their own last comment, so the
-- first day does not open with every old thread marked new.
insert into thread_read (thread_id, account_id, read_at)
  select t.id, a.id, now() from thread t cross join account a where a.is_staff
  on conflict do nothing;
insert into thread_read (thread_id, account_id, read_at)
  select c.thread_id, c.author_id, max(c.created_at) from comment c group by c.thread_id, c.author_id
  on conflict do nothing;

-- The Surge teammate who owns the answer. Only staff can update threads (policy staff_all), and
-- the owner must be on the Surge team. Outside people are never sent this column by the API.
alter table thread add column assignee_id uuid references account;
create function thread_assignee_check() returns trigger language plpgsql security definer set search_path = vdr, pg_temp as $$
begin
  if new.assignee_id is not null and not exists (select 1 from account where id = new.assignee_id and is_staff) then
    raise exception 'A thread can only be assigned to someone on the Surge team' using errcode = '22023';
  end if;
  return new;
end $$;
create trigger thread_assignee_check before insert or update of assignee_id on thread
  for each row execute function thread_assignee_check();
create index thread_room_assignee on thread (room_id, assignee_id) where resolved_at is null;
create index comment_thread_time on comment (thread_id, created_at);
create index thread_room_time on thread (room_id, created_at desc);
