#!/usr/bin/env bash
# Apply any new files in db/migrations to the real database, once each, in order.
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; . ./.env; set +a
psql "$VDR_OWNER_DSN" -v ON_ERROR_STOP=1 -q -c "create table if not exists public.schema_migrations (name text primary key, applied_at timestamptz not null default now())"
for f in db/migrations/*.sql; do
  n=$(basename "$f")
  if [ "$(psql "$VDR_OWNER_DSN" -Atc "select 1 from public.schema_migrations where name = '$n'")" != "1" ]; then
    psql "$VDR_OWNER_DSN" -v ON_ERROR_STOP=1 -q --single-transaction -f "$f" -c "insert into public.schema_migrations (name) values ('$n')"
    echo "applied $n"
  fi
done
echo "database is up to date"
