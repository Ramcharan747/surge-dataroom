-- Office edits stored as deltas (Package X, plan sections 3.1, 3.2 and 15; docs/DECISIONS.md, "Office deltas").
--
-- An Office edit is a file_layer of kind 'office_delta' on a version's original. Its content is the whole
-- file the editor saved; how that content is stored is kept here, apart from the layer, because the layer
-- never changes (038) and the storing does, once:
--   pending  the saved file is stored whole (sealed, at whole_key) and a make_delta job is queued
--   whole    it stays whole for good: small, not a zip (.doc, .xls, .ppt, RTF), the delta saved too little,
--            or the rebuilt file failed the proof
--   delta    the changed parts against the version's original are stored at delta_key, proved to rebuild a
--            file with identical parts; the whole file was then deleted from the store
-- Once whole or delta, a row never changes again.
--
--   office_delta_queue(layer, kind, key, bytes)  the one way a row is made: someone who may edit files in
--   the room, for an office_delta layer, with the saved file already stored under the layer's own key.
--
-- Safe on the live database: one new, empty table, its policies and grants, two functions and a trigger
-- on it. No existing table, row or function is touched. lock_timeout as the others.
set search_path = vdr, public;
set local lock_timeout = '3s';

create table office_delta (
  layer_id uuid primary key references file_layer on delete cascade,
  file_id uuid not null,                         -- the layer's, for the read policy
  kind text not null check (kind ~ '^[a-z0-9]{1,10}$'),
  status text not null default 'pending' check (status in ('pending', 'whole', 'delta')),
  whole_key text not null,                       -- the saved file, sealed; deleted from the store once a delta is kept
  whole_bytes bigint not null check (whole_bytes > 0),
  delta_key text,                                -- the sealed delta, when status = 'delta'
  stored_bytes bigint,                           -- what is kept for this edit once decided
  report jsonb,                                  -- parts, renamed, changed, removed, timings; or why it stays whole
  created_by uuid not null references account,
  created_at timestamptz not null default now(),
  done_at timestamptz,
  check ((status = 'delta') = (delta_key is not null)),
  check ((status = 'pending') = (done_at is null))
);
create index on office_delta (file_id);

-- Decided once: pending -> whole or delta, and then never changed. A layer's stored form is what every
-- later rebuild reads, so it must not move under a reader.
create function office_delta_once() returns trigger language plpgsql set search_path = vdr, pg_temp as $$
begin
  if (new.layer_id, new.file_id, new.kind, new.whole_key, new.whole_bytes, new.created_by, new.created_at)
     is distinct from (old.layer_id, old.file_id, old.kind, old.whole_key, old.whole_bytes, old.created_by, old.created_at) then
    raise exception 'an Office edit''s record is never rewritten' using errcode = '42501';
  end if;
  if old.status <> 'pending' then
    raise exception 'an Office edit''s stored form is decided once' using errcode = '42501';
  end if;
  return new;
end $$;
create trigger office_delta_once before update on office_delta for each row execute function office_delta_once();

alter table office_delta enable row level security;
create policy staff_read on office_delta for select using (can_room(file_room(file_id)));
create policy worker_read on office_delta for select to vdr_worker using (true);
create policy worker_decide on office_delta for update to vdr_worker using (status = 'pending') with check (true);
grant select on office_delta to vdr_app, vdr_worker;
grant update (status, delta_key, stored_bytes, report, done_at) on office_delta to vdr_worker;

create function office_delta_queue(layer uuid, p_kind text, p_key text, p_bytes bigint) returns void
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare
  l file_layer;
begin
  select * into l from file_layer where id = layer;
  if not found or not can_room(file_room(l.file_id)) then
    raise exception 'not found' using errcode = '42704';
  end if;
  if not can_in_room('files.edit', file_room(l.file_id)) then
    raise exception 'Your role cannot edit files' using errcode = '42501';
  end if;
  if l.kind <> 'office_delta' then
    raise exception 'not an Office edit' using errcode = '22023';
  end if;
  -- the saved file sits under the layer's own key, so one layer can never point at another's bytes
  if p_key is distinct from format('files/%s/layers/%s.%s', l.file_id, l.id, lower(p_kind)) then
    raise exception 'the saved file is not stored under this layer''s key' using errcode = '22023';
  end if;
  insert into office_delta (layer_id, file_id, kind, whole_key, whole_bytes, created_by)
    values (l.id, l.file_id, lower(p_kind), p_key, p_bytes, me());
  -- off the save path, behind everything a person waits for (jobs.BACKFILL)
  insert into job (kind, file_id, payload, priority) values ('make_delta', l.file_id, jsonb_build_object('layer', l.id), 200);
end $$;
revoke all on function office_delta_queue(uuid, text, text, bigint) from public;
grant execute on function office_delta_queue(uuid, text, text, bigint) to vdr_app;
