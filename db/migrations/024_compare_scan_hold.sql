-- Comparing versions (022) and the upload gate (020), 13 Nov 2026.
--
-- A version the virus scanner has not passed is never compared, by anyone: comparing reads both
-- versions' words on the server and shows what changed. A held file never has a version at all
-- (020), so this covers the rest: a version recorded while clamd was down ("Not scanned yet").
-- Once a rescan passes it, it can be compared like any other. Versions from before the gate have no
-- file_gate row and are unaffected. Same rule as 022 otherwise, with this one line added; keep it in
-- any later redefinition.
set search_path = vdr, public;

create or replace function can_compare_version(f uuid, v int) returns boolean language sql stable security definer set search_path = vdr, pg_temp as $$
  select exists (
    select 1 from vdr.file fl join vdr.file_version fv on fv.file_id = fl.id and fv.version = v join vdr.room r on r.id = fl.room_id
    where fl.id = f and fl.status not in ('removed', 'blocked', 'checking') and vdr.me() is not null
      and not exists (select 1 from vdr.file_gate g where g.file_id = f and g.version = v and g.scan <> 'clean')
      and (vdr.can_room(fl.room_id)
           or (r.outside_compare and fl.status = 'published' and vdr.can_view_file(fl.id)
               and (v = fl.version
                    or exists (select 1 from vdr.marked_copy m where m.file_id = f and m.version = v and m.account_id = vdr.me())))))
$$;

-- For staff: which of these versions is waiting for the scan (to say so instead of "does not exist").
create function versions_not_scanned(f uuid, vs int[]) returns int[] language sql stable security definer set search_path = vdr, pg_temp as $$
  select coalesce(array_agg(g.version order by g.version), '{}')
  from vdr.file_gate g where g.file_id = f and g.version = any(vs) and g.scan <> 'clean' and vdr.can_room(vdr.file_room(f))
$$;
revoke execute on function versions_not_scanned(uuid, int[]) from public;
grant execute on function versions_not_scanned(uuid, int[]) to vdr_app;
