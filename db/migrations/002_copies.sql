-- Spare marked copies.
-- The robust watermark takes about two seconds a page, so it is never done while someone waits.
-- Each published file keeps one spare copy, already marked with a code nobody owns yet. When a
-- person opens the file for the first time the spare becomes theirs, and a new spare is queued
-- for the next person. Opening the same file again reuses their copy.
set search_path = vdr, public;

create table marked_copy (
  id uuid primary key default gen_random_uuid(),
  file_id uuid not null references file on delete cascade,
  version int not null,                       -- the file version this copy was made from
  code char(8) not null unique,               -- hidden in every page of this copy
  status text not null default 'queued' check (status in ('queued', 'building', 'ready', 'failed')),
  pages_done int not null default 0,
  account_id uuid references account,         -- null while it is a spare
  created_at timestamptz not null default now(),
  ready_at timestamptz,
  assigned_at timestamptz,
  unique (file_id, version, account_id)
);
create index on marked_copy (file_id, version) where account_id is null;

alter table job add column payload jsonb not null default '{}';
alter table view_session drop constraint view_session_code_key;   -- every visit by one person shares their copy's code
alter table view_session add column copy_id uuid references marked_copy;

alter table marked_copy enable row level security;
create policy staff_read on marked_copy for select using (is_staff());
create policy worker_all on marked_copy for all to vdr_worker using (true) with check (true);
grant select on marked_copy to vdr_app;
grant select, insert, update on marked_copy to vdr_worker;

create function new_code() returns char(8) language sql volatile as $$
  select string_agg(substr('0123456789ABCDEFGHJKMNPQRSTVWXYZ', 1 + get_byte(u, i) % 32, 1), '' order by i)
  from (select uuid_send(gen_random_uuid()) as u) s, unnest(array[0, 1, 2, 3, 4, 5, 10, 11]) as i
$$;

-- Make sure one spare exists (or is on its way) for the current version of a file.
create function ensure_spare(f uuid) returns uuid
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare v int; c uuid;
begin
  select version into v from file where id = f and status = 'published';
  if not found then return null; end if;
  select id into c from marked_copy where file_id = f and version = v and account_id is null and status <> 'failed' limit 1;
  if c is null then
    insert into marked_copy (file_id, version, code) values (f, v, new_code()) returning id into c;
    insert into job (kind, file_id, payload) values ('mark_copy', f, jsonb_build_object('copy', c));
  end if;
  return c;
end $$;

-- The one way a document is opened. Checks the caller may see it, gives them their copy
-- (their existing one, else the spare, else a new one built while they wait), records the
-- visit, and queues the next spare.
create function open_document(f uuid, client_ip inet default null, agent text default null)
  returns table (session_id uuid, copy_id uuid, code char(8), copy_status text, pages_done int, reused boolean)
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare fl file; c marked_copy; s uuid; again boolean := true;
begin
  select * into fl from file where id = f;
  if not found or me() is null or not (is_staff() or (fl.status = 'published' and can_view(fl.folder_id))) then
    raise exception 'not allowed' using errcode = '42501';
  end if;
  perform pg_advisory_xact_lock(hashtext(f::text || me()::text));   -- one person opening one file twice at once gets one copy
  select * into c from marked_copy m where m.file_id = f and m.version = fl.version and m.account_id = me();
  if not found then
    again := false;
    -- ready spare first, then one still being built; skip any that another request is taking right now
    select * into c from marked_copy m where m.file_id = f and m.version = fl.version and m.account_id is null and m.status <> 'failed'
      order by (m.status = 'ready') desc, m.created_at for update skip locked limit 1;
    if not found then
      insert into marked_copy (file_id, version, code) values (f, fl.version, new_code()) returning * into c;
      insert into job (kind, file_id, payload) values ('mark_copy', f, jsonb_build_object('copy', c.id));
    end if;
    update marked_copy set account_id = me(), assigned_at = now() where id = c.id;
  end if;
  insert into view_session (code, account_id, file_id, copy_id, ip, user_agent)
    values (c.code, me(), f, c.id, client_ip, agent) returning id into s;
  if fl.status = 'published' then perform ensure_spare(f); end if;
  perform log('file.opened', fl.room_id, jsonb_build_object('file', f, 'session', s, 'copy', c.id, 'reused', again));
  return query select s, c.id, c.code, c.status, c.pages_done, again;
end $$;

grant execute on function open_document(uuid, inet, text) to vdr_app;
revoke execute on function ensure_spare(uuid), new_code() from public, vdr_app;
grant execute on function ensure_spare(uuid) to vdr_worker;
