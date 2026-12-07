#!/usr/bin/env bash
# Create (or re-enable) a Surge admin account on the server. Usage: scripts/create_staff.sh email "Full Name"
# Use it for the first admin, or to get back in if every admin is locked out. Everyone else is
# added by an admin in Settings, Surge team, which the database allows only for active admins.
set -euo pipefail
cd "$(dirname "$0")/.."
[ $# -eq 2 ] || { echo 'usage: create_staff.sh email "Full Name"'; exit 1; }
set -a; . ./.env; set +a
psql "$VDR_OWNER_DSN" -v ON_ERROR_STOP=1 -q -v email="$1" -v name="$2" <<'SQL'
set search_path = vdr, public;
insert into org (name, domain) values ('Surge Private Equity', 'surgepe.com') on conflict (domain) do nothing;
insert into account (email, name, org_id, is_staff, role)
  values (:'email', :'name', (select id from org where domain = 'surgepe.com'), true, 'admin')
  on conflict (email) do update set is_staff = true, role = 'admin', status = 'active', name = excluded.name;
insert into audit (action, detail) values ('staff.added_on_server', jsonb_build_object('email', :'email', 'role', 'admin'));
select 'admin account ready: ' || :'email';
SQL
