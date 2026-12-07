-- Ram, 12 Nov 2026: outside people never see their colleagues' questions, and only an Admin can
-- close, reopen or schedule the closing of a room.
set search_path = vdr, public;

-- Questions stay private to the person who asked and Surge. The sharing rule itself is kept
-- (room.qa_firm_shared, qa_firm_shared(), policy shared_thread), so allowing it later, for
-- example for partner rooms, is dropping this constraint and offering the switch again.
-- A thread Surge starts with a whole firm still reaches everyone at that firm.
update room set qa_firm_shared = false where qa_firm_shared;
alter table room alter column qa_firm_shared set default false;
alter table room add constraint questions_private check (not qa_firm_shared);

-- Closing cuts every outside person at once, so it is an Admin's call. Members still run
-- everything else in a room. Enforced here so no API path can skip it; the server's own
-- maintenance (not the app role) is not affected.
create function room_close_check() returns trigger language plpgsql security definer set search_path = vdr, pg_temp as $$
begin
  if new.closed_at is distinct from old.closed_at and session_user = 'vdr_app' and not is_admin() then
    raise exception 'Only an Admin can close or reopen a room' using errcode = '42501';
  end if;
  return new;
end $$;
create trigger room_close_check before update of closed_at on room
  for each row execute function room_close_check();
