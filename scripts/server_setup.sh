#!/usr/bin/env bash
# One-time setup on the dev server. Run as root. Safe to run again.
# Gives the data room its own Linux user, folder and Postgres instance (port 5433),
# so it shares nothing with other projects on the box and can be moved as a unit.
set -euo pipefail
APP=/srv/dataroom
id dataroom >/dev/null 2>&1 || useradd --system --create-home --home-dir /var/lib/dataroom --shell /usr/sbin/nologin dataroom
apt-get install -y -q python3-venv >/dev/null
mkdir -p "$APP" /srv/git
[ -d /srv/git/dataroom.git ] || git init -q --bare -b main /srv/git/dataroom.git
if ! pg_lsclusters -h | awk '{print $2}' | grep -qx dataroom; then
  pg_createcluster 16 dataroom --port 5433 --start -- --auth-host=scram-sha-256 --auth-local=peer >/dev/null
fi
pg_ctlcluster 16 dataroom status >/dev/null 2>&1 || pg_ctlcluster 16 dataroom start
PSQL="sudo -u postgres psql -p 5433 -v ON_ERROR_STOP=1 -qAt"
if [ ! -f "$APP/.env" ]; then
  umask 077
  O=$(openssl rand -hex 24); A=$(openssl rand -hex 24); W=$(openssl rand -hex 24)
  for r in "vdr_owner:$O" "vdr_app:$A" "vdr_worker:$W"; do
    $PSQL -c "do \$\$ begin if not exists (select 1 from pg_roles where rolname='${r%%:*}') then create role ${r%%:*} login; end if; end \$\$; alter role ${r%%:*} password '${r##*:}' nosuperuser nobypassrls nocreatedb nocreaterole;"
  done
  for d in dataroom dataroom_test; do
    $PSQL -tc "select 1 from pg_database where datname='$d'" | grep -q 1 || $PSQL -c "create database $d owner vdr_owner"
    $PSQL -d "$d" -c "revoke all on database $d from public; grant connect on database $d to vdr_app, vdr_worker; revoke create on schema public from public;"
  done
  cat > "$APP/.env" <<ENV
VDR_OWNER_DSN=postgresql://vdr_owner:$O@127.0.0.1:5433/dataroom
VDR_APP_DSN=postgresql://vdr_app:$A@127.0.0.1:5433/dataroom
VDR_WORKER_DSN=postgresql://vdr_worker:$W@127.0.0.1:5433/dataroom
VDR_TEST_OWNER_DSN=postgresql://vdr_owner:$O@127.0.0.1:5433/dataroom_test
VDR_TEST_APP_DSN=postgresql://vdr_app:$A@127.0.0.1:5433/dataroom_test
VDR_MASTER_KEY=$(openssl rand -hex 32)
VDR_MARK_KEY=$(openssl rand -hex 32)
ENV
fi
grep -q '^VDR_STORE_DIR=' "$APP/.env" || echo "VDR_STORE_DIR=$APP/var/store" >> "$APP/.env"
mkdir -p "$APP/var/store" "$APP/var/cache"
chown -R dataroom:dataroom "$APP"; chmod 600 "$APP/.env"; chmod 750 "$APP"
# Services: only when the code and its environment are in place. Both listen on this machine only.
if [ -x "$APP/backend/.venv/bin/uvicorn" ] && [ -f "$APP/deploy/dataroom-api.service" ]; then
  sudo -u dataroom -H bash "$APP/scripts/migrate.sh"
  install -m 644 "$APP"/deploy/dataroom-api.service "$APP"/deploy/dataroom-worker.service /etc/systemd/system/
  systemctl daemon-reload
  systemctl enable -q dataroom-api dataroom-worker
  systemctl restart dataroom-api dataroom-worker
fi
echo "ready: $APP, Postgres 16 cluster 'dataroom' on 127.0.0.1:5433"
