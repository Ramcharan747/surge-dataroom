-- 055: the upload scanner upgrade (Package U, 23 Nov 2026; docs/SCANNER.md).
--
-- Adds, to what 020 records for the gate: which engines looked at each version (ClamAV, YARA, olevba,
-- type policy, limits, active content) with their versions, verdicts and times; which ClamAV signature
-- database and which YARA rule set scanned it, so stored originals are rescanned when they update; the
-- hold behind a held upload or a file held by a later rescan (engine, code, whether it can be released);
-- releasing a hold (admins, a reason, audited); and three of Surge's settings.
--
-- Safe on the live database: new nullable columns, and columns with constant defaults (no table
-- rewrite since PostgreSQL 11), one new table (empty), new functions. No existing function is changed:
-- gate_record (020) and gate_rescanned (020) keep working for code that has not moved to the _v2 ones.
-- lock_timeout keeps it from waiting behind a long transaction.
set search_path = vdr, public;
set lock_timeout = '3s';

-- ---------------------------------------------------------------- settings (admins, logged by 007's trigger)
alter table app_settings
  add column sig_max_age_hours int not null default 48 check (sig_max_age_hours between 1 and 720),
  add column encrypted_policy text not null default 'hold' check (encrypted_policy in ('hold', 'refuse')),
  add column rescan_min_hours int not null default 24 check (rescan_min_hours between 1 and 720);

-- What the worker needs from the settings, without reading the whole row.
create function scan_settings() returns table (sig_max_age_hours int, encrypted_policy text, rescan_min_hours int)
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select sig_max_age_hours, encrypted_policy, rescan_min_hours from vdr.app_settings
$$;

-- ---------------------------------------------------------------- holds
-- {"code", "engine", "engine_name", "releasable", "tell", "rule"?} from dataroom/scanpolicy.hold_info.
alter table upload add column hold jsonb,
                   add column declared_mime text check (length(declared_mime) <= 200);
-- Only for a file a later rescan held (020's gate_rescanned set status 'blocked' with a reason and kept
-- nothing else): the hold, the status it had, and the version.
alter table file add column hold jsonb;

-- ---------------------------------------------------------------- what scanned each version
alter table file_gate
  add column engines jsonb not null default '[]',        -- [{engine, key, version, outcome, verdict, ms, detail}]
  add column sig_version int,                             -- ClamAV's signature database number
  add column rules_version text,                          -- dataroom/rules/VERSION
  add column rescanned_at timestamptz,                    -- last full read (at upload, or a later rescan)
  add column waived jsonb not null default '[]';          -- holds an admin released for this version ("yara:<rule>", "exe" ...)

-- Worker-only state: when staff were last told the signatures are old, the newest signature version seen.
create table scanner_state (
  key text primary key check (length(key) <= 60),
  value jsonb not null default '{}',
  updated_at timestamptz not null default now()
);
alter table scanner_state enable row level security;
create policy worker_all on scanner_state for all to vdr_worker using (true) with check (true);
grant select, insert, update on scanner_state to vdr_worker;

-- gate_record (020) plus the engines and the versions that scanned it. Same people, once per version.
create function gate_record_v2(f uuid, v int, p_scan text, p_engine text, p_ms int, p_scrubbed jsonb, p_flags jsonb,
                               p_out_key text, p_out_wrapped bytea, p_out_aad text, p_out_bytes bigint,
                               p_engines jsonb, p_sig int, p_rules text)
  returns void language plpgsql security definer set search_path = vdr, pg_temp as $$
begin
  perform gate_record(f, v, p_scan, p_engine, p_ms, p_scrubbed, p_flags, p_out_key, p_out_wrapped, p_out_aad, p_out_bytes);
  update file_gate set engines = coalesce(p_engines, '[]'), sig_version = p_sig, rules_version = p_rules,
                       rescanned_at = case when p_scan = 'clean' then now() end
   where file_id = f and version = v;
end $$;

-- A rescan's answer for a stored original. Worker only.
--   clean: the versions are recorded (and a version not scanned before passes, as in gate_rescanned).
--   held:  ClamAV or the YARA rules found something the version was not released for: the whole file is
--          held at once, for everyone, with the hold and the status it had (so a release puts it back).
create function gate_rescanned_v2(f uuid, v int, p_status text, p_engine text, p_ms int, p_sig int, p_rules text,
                                  p_reason text, p_hold jsonb)
  returns text language plpgsql security definer set search_path = vdr, pg_temp as $$
declare fl file; g file_gate; k text;
begin
  select * into fl from file where id = f for update;
  if not found then return 'gone'; end if;
  select * into g from file_gate where file_id = f and version = v for update;
  if not found then return 'gone'; end if;
  if p_status = 'clean' then
    update file_gate set scan = 'clean', scan_engine = coalesce(p_engine, scan_engine), scan_ms = coalesce(p_ms, scan_ms),
                         scanned_at = case when scan = 'not_scanned' then now() else scanned_at end,
                         sig_version = coalesce(p_sig, sig_version), rules_version = coalesce(p_rules, rules_version), rescanned_at = now()
     where file_id = f and version = v;
    if g.scan = 'not_scanned' then
      perform log('file.scan_passed', fl.room_id, jsonb_build_object('file', f, 'version', v, 'engine', p_engine, 'ms', p_ms));
    end if;
    return 'clean';
  elsif p_status = 'held' then
    k := case p_hold->>'code' when 'yara' then 'yara:' || coalesce(p_hold->>'rule', '') else p_hold->>'code' end;
    update file_gate set rescanned_at = now(), sig_version = coalesce(p_sig, sig_version), rules_version = coalesce(p_rules, rules_version)
     where file_id = f and version = v;
    if g.waived ? k or fl.status in ('removed', 'blocked') then return 'unchanged'; end if;   -- any version: as 020 did
    update file set status = 'blocked', block_reason = left(p_reason, 300),
                    hold = coalesce(p_hold, '{}') || jsonb_build_object('prev_status', fl.status, 'version', v, 'rescan', true, 'at', now())
     where id = f;
    perform log('file.blocked', fl.room_id, jsonb_build_object('file', f, 'version', v, 'reason', left(p_reason, 300), 'engine', p_hold->>'engine_name',
                                                               'rule', p_hold->>'rule', 'code', p_hold->>'code', 'rescan', true));
    return 'held';
  end if;
  return 'unchanged';
end $$;

-- Current versions scanned with older signatures or rules than now, not read again for p_min_hours.
-- Oldest first; versions waiting for a first scan are gate_unscanned's (020).
create function gate_rescan_due(lim int, p_sig int, p_rules text, p_min_hours int) returns table (file_id uuid, version int)
  language sql stable security definer set search_path = vdr, pg_temp as $$
  select g.file_id, g.version from vdr.file_gate g join vdr.file f on f.id = g.file_id and f.version = g.version
  where g.scan = 'clean' and g.recorded_at is not null and f.status not in ('removed', 'blocked', 'checking')
    and ((p_sig is not null and g.sig_version is distinct from p_sig) or g.rules_version is distinct from p_rules)
    and (g.rescanned_at is null or g.rescanned_at < now() - make_interval(hours => greatest(p_min_hours, 1)))
    and not exists (select 1 from vdr.job j where j.kind = 'scan' and j.file_id = g.file_id and j.status in ('queued', 'running'))
  order by g.rescanned_at nulls first, g.version limit lim
$$;

-- ---------------------------------------------------------------- release (admins only, a reason, audited)
-- A held upload whose hold can be released (a YARA rule, a hidden program, a macro dropper, a remote link:
-- scanpolicy.HOLDS) goes back through the checks with that one hold waived; every other engine still runs.
-- A virus signature, a password-protected file and a refused type cannot be released.
create function upload_release(u uuid, p_reason text) returns text
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare up upload; k text;
begin
  select * into up from upload where id = u for update;
  if not found or not is_admin() or not can_room(up.room_id) then raise exception 'not allowed' using errcode = '42501'; end if;
  if up.stage <> 'held' or not coalesce((up.hold->>'releasable')::boolean, false) then
    raise exception 'This hold cannot be released' using errcode = '22023';
  end if;
  if length(btrim(coalesce(p_reason, ''))) < 4 or length(p_reason) > 500 then
    raise exception 'Say why it is safe to release (4 to 500 characters)' using errcode = '22023';
  end if;
  if not exists (select 1 from upload_part where upload_id = u) then
    raise exception 'The file was not kept, so it cannot be released. Ask for it again.' using errcode = '22023';
  end if;
  k := case up.hold->>'code' when 'yara' then 'yara:' || coalesce(up.hold->>'rule', '') else up.hold->>'code' end;
  update upload set stage = 'checking', reason = null, stage_at = now(), finished_at = null, hold = null,
                    result = result || jsonb_build_object('waive', coalesce(result->'waive', '[]') || to_jsonb(k),
                                                          'released', jsonb_build_object('by', me(), 'reason', btrim(p_reason), 'at', now(),
                                                                                         'hold', up.hold))
   where id = u;
  if up.kind = 'file' then
    update file set status = 'checking', block_reason = null where id = up.file_id and status = 'blocked';
  end if;
  insert into job (kind, file_id, payload, priority) values ('check', up.file_id, jsonb_build_object('upload', u), 10);
  perform log('file.released', up.room_id, jsonb_build_object('file', up.file_id, 'name', up.name, 'upload', u, 'reason', btrim(p_reason),
                                                              'engine', up.hold->>'engine_name', 'rule', up.hold->>'rule', 'code', up.hold->>'code'));
  return 'checking';
end $$;

-- A file a later rescan held: back to the status it had, and that hold waived for that version.
create function file_release(f uuid, p_reason text) returns text
  language plpgsql security definer set search_path = vdr, pg_temp as $$
declare fl file; k text;
begin
  select * into fl from file where id = f for update;
  if not found or not is_admin() or not can_room(fl.room_id) then raise exception 'not allowed' using errcode = '42501'; end if;
  if fl.status <> 'blocked' or fl.hold is null or not coalesce((fl.hold->>'releasable')::boolean, false) then
    raise exception 'This hold cannot be released' using errcode = '22023';
  end if;
  if length(btrim(coalesce(p_reason, ''))) < 4 or length(p_reason) > 500 then
    raise exception 'Say why it is safe to release (4 to 500 characters)' using errcode = '22023';
  end if;
  k := case fl.hold->>'code' when 'yara' then 'yara:' || coalesce(fl.hold->>'rule', '') else fl.hold->>'code' end;
  update file_gate set waived = waived || to_jsonb(k) where file_id = f and version = (fl.hold->>'version')::int;
  update file set status = coalesce(fl.hold->>'prev_status', 'unpublished')::file_status, block_reason = null, hold = null where id = f;
  perform log('file.released', fl.room_id, jsonb_build_object('file', f, 'name', fl.name, 'reason', btrim(p_reason), 'version', fl.hold->>'version',
                                                              'engine', fl.hold->>'engine_name', 'rule', fl.hold->>'rule', 'code', fl.hold->>'code',
                                                              'rescan', true));
  return fl.hold->>'prev_status';
end $$;

-- Staff see how fresh the signatures were at the worker's last look (Settings, Virus scan).
create function scanner_status() returns jsonb language sql stable security definer set search_path = vdr, pg_temp as $$
  select case when vdr.is_staff() then coalesce((select value || jsonb_build_object('checked_at', updated_at)
                                                 from vdr.scanner_state where key = 'signatures'), '{}') end
$$;

revoke execute on function scan_settings(), gate_record_v2(uuid, int, text, text, int, jsonb, jsonb, text, bytea, text, bigint, jsonb, int, text),
  gate_rescanned_v2(uuid, int, text, text, int, int, text, text, jsonb), gate_rescan_due(int, int, text, int),
  upload_release(uuid, text), file_release(uuid, text), scanner_status() from public;
grant execute on function scan_settings() to vdr_app, vdr_worker;
grant execute on function gate_record_v2(uuid, int, text, text, int, jsonb, jsonb, text, bytea, text, bigint, jsonb, int, text) to vdr_app, vdr_worker;
grant execute on function gate_rescanned_v2(uuid, int, text, text, int, int, text, text, jsonb), gate_rescan_due(int, int, text, int) to vdr_worker;
grant execute on function upload_release(uuid, text), file_release(uuid, text), scanner_status() to vdr_app;
-- The worker emails the admins when the signatures are old or a rescan holds a file.
grant select (hold) on file to vdr_worker;
