#!/bin/bash
# Browser check of the sign-in and devices screens (Package Z) on one throwaway instance of this tree on a TEST
# database. Run as root, inside that database's pytest lock, because the seed drops the TEST schema:
#   flock -o /tmp/vdr-pytest.lock scripts/check_signin.sh /tmp/vdr-signin dataroom_test [hold]
# "hold" leaves the instance running for the WebKit check from the Mac (ssh -L 18753:127.0.0.1:18753), then:
#   scripts/check_signin.sh CODE DB stop
# Port 18753, files under /tmp/vdr-sgn. Mail is in log mode (the codes are read from the dev-code note on screen).
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
CODE=$1; DB=${2:-dataroom_test}; MODE=${3:-}; PORT=18753; R=/tmp/vdr-sgn; PY=/srv/dataroom/backend/.venv/bin/python
case $DB in dataroom_test|dataroom_test2) ;; *) echo "refusing: $DB"; exit 1;; esac
stop() {
  [ -f $R/pids ] || return 0
  kids() { for c in $(cat /proc/$1/task/*/children 2>/dev/null); do kids $c; echo $c; done; }
  for p in $(cat $R/pids); do for c in $(kids $p); do kill -TERM $c 2>/dev/null; done; kill -TERM $p 2>/dev/null; done
  sleep 2; rm -f $R/pids; echo stopped
}
if [ "$MODE" = stop ]; then stop; rm -rf $R; exit 0; fi
free -m | sed -n 2p; df -h / | tail -1
avail=$(free -m | awk 'NR==2{print $7}'); [ "$avail" -gt 3000 ] || { echo "refusing: only $avail MB available"; exit 1; }
stop; rm -rf $R; mkdir -p $R/store $R/shots; chmod -R a+rwX $R; chmod -R a+rX $CODE

cat > $R/serve.sh <<EOF
set -a; . /srv/dataroom/.env; set +a
export VDR_TEST_APP_DSN=\${VDR_TEST_APP_DSN%/dataroom_test}/$DB VDR_TEST_OWNER_DSN=\${VDR_TEST_OWNER_DSN%/dataroom_test}/$DB
export VDR_APP_DSN=\$VDR_TEST_APP_DSN VDR_OWNER_DSN=\$VDR_TEST_OWNER_DSN VDR_WORKER_DSN=\${VDR_WORKER_DSN%/dataroom}/$DB
for d in "\$VDR_APP_DSN" "\$VDR_OWNER_DSN" "\$VDR_WORKER_DSN"; do echo "\$d" | grep -q dataroom_test || { echo "refusing: not the test db"; exit 1; }; done
export VDR_STORE_DIR=$R/store VDR_DEV_CODES=1 VDR_COOKIE_SECURE=0 VDR_FRONTEND_DIR=$CODE/frontend/dist VDR_MAIL_MODE=log
export VDR_OCR=0 VDR_ICONS=0 VDR_MAIL_LOG=$R/mail.log XDG_CACHE_HOME=/srv/dataroom/var/cache HOME=/srv/dataroom/var
cd $CODE/backend
$PY - <<'PYEOF' || exit 1
import os, psycopg
from pathlib import Path
dsn = os.environ["VDR_TEST_OWNER_DSN"]; assert "dataroom_test" in dsn
with psycopg.connect(dsn, autocommit=True) as c:
    c.execute("drop schema if exists vdr cascade")
    for m in sorted(Path("$CODE/db/migrations").glob("*.sql")):
        c.execute(m.read_text())
    c.execute("set search_path = vdr, public")
    org = "00000000-0000-4000-a000-000000000001"
    c.execute("insert into org (id, name, domain) values (%s, 'Surge Private Equity', 'surge.example')", (org,))
    c.execute("insert into org (name, domain) values ('Northgate Capital', 'northgate.example')")
    c.execute("""insert into account (email, name, org_id, is_staff, role) values
                 ('dana@surge.example', 'Dana Whitfield', %s, true, 'admin'), ('jacob@surge.example', 'Jacob Lane', %s, true, 'member')""", (org, org))
    c.execute("""insert into account (email, name, org_id) values ('jane.okafor@northgate.example', 'Jane Okafor', (select id from org where domain = 'northgate.example'))""")
    # a past lock and a live one, so the Security list has rows (invented)
    c.execute("""insert into signin_block (kind, email, ip, reason, created_at, ends_at) values
                 ('email', 'lee.park@harborridge.example', null, 'Six wrong tries in a row', now() - interval '40 minutes', now() + interval '23 hours'),
                 ('ip', null, '198.51.100.23', 'Six wrong tries in a row', now() - interval '40 minutes', now() + interval '23 hours')""")
print("seeded")
PYEOF
/srv/dataroom/backend/.venv/bin/uvicorn dataroom.asgi:app --host 127.0.0.1 --port $PORT --workers 1 > $R/api.log 2>&1 & echo \$! >> $R/pids
echo started on $PORT
EOF
su -s /bin/bash dataroom -c "taskset -c 4,5 bash $R/serve.sh"
for _ in $(seq 60); do curl -s -o /dev/null http://127.0.0.1:$PORT/api/me && break; sleep 1; done
OWN=$(set -a; . /srv/dataroom/.env; echo "${VDR_TEST_OWNER_DSN%/dataroom_test}/$DB"); echo "$OWN" | grep -q "/$DB$" || { echo "refusing: owner dsn"; stop; exit 1; }
CHECK_OWNER_DSN=$OWN nice -n 19 /tmp/vdrpw/bin/python $HERE/check_signin.py http://127.0.0.1:$PORT $R/shots chromium; rc=$?
[ "$MODE" = hold ] || stop
exit $rc
