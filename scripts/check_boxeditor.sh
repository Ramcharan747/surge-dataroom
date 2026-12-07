#!/bin/bash
# Browser check of the PDF box editor (package T) on one throwaway instance of this tree on a TEST database,
# with the engine stand-in (VDR_BOXEDIT_STANDIN=1), or with STANDIN=0 package S's engine only. Run as root, inside that database's pytest lock, because
# the seed drops the TEST schema:
#   flock /tmp/vdr-pytest2.lock scripts/check_boxeditor.sh /tmp/vdr-boxeditor dataroom_test2 [hold]
# "hold" leaves the instance running for the phone check from the Mac (stop it with: check_boxeditor.sh CODE DB stop).
# Adapted from the redact panel check (/tmp/vdr-redactpanel-check). Port 18751, files under /tmp/vdr-bx.
set -u
HERE=$(cd "$(dirname "$0")" && pwd); STANDIN=${STANDIN:-1}     # STANDIN=0: package S's engine only
CODE=$1; DB=${2:-dataroom_test}; MODE=${3:-}; PORT=18751; R=/tmp/vdr-bx; PY=/srv/dataroom/backend/.venv/bin/python
case $DB in dataroom_test|dataroom_test2) ;; *) echo "refusing: $DB"; exit 1;; esac
stop() {
  [ -f $R/pids ] || return 0
  kids() { for c in $(cat /proc/$1/task/*/children 2>/dev/null); do kids $c; echo $c; done; }
  for p in $(cat $R/pids); do for c in $(kids $p); do kill -TERM $c 2>/dev/null; done; kill -TERM $p 2>/dev/null; done
  sleep 3; rm -f $R/pids; rm -rf /dev/shm/vdr-bx-*; echo stopped
}
if [ "$MODE" = stop ]; then stop; rm -rf $R; exit 0; fi
textlayer() {   # what the saved versions still hold in their text layer, read on the server (never sent to a browser)
  sed -n '1,/^cd /p' $R/serve.sh | grep -v '^cd ' > $R/env.sh
  su -s /bin/bash dataroom -c "set -a; . $R/env.sh; set +a; cd $CODE/backend && $PY $HERE/boxeditor_textlayer.py"
}
[ "$MODE" = textlayer ] && { textlayer; exit 0; }
free -m | sed -n 2p; df -h / | tail -1
avail=$(free -m | awk 'NR==2{print $7}'); [ "$avail" -gt 3000 ] || { echo "refusing: only $avail MB available"; exit 1; }
stop; rm -rf $R; mkdir -p $R/store $R/spool $R/shots; chmod -R a+rwX $R; chmod -R a+rX $CODE

cat > $R/serve.sh <<EOF
set -a; . /srv/dataroom/.env; set +a
export VDR_TEST_APP_DSN=\${VDR_TEST_APP_DSN%/dataroom_test}/$DB VDR_TEST_OWNER_DSN=\${VDR_TEST_OWNER_DSN%/dataroom_test}/$DB
export VDR_APP_DSN=\$VDR_TEST_APP_DSN VDR_OWNER_DSN=\$VDR_TEST_OWNER_DSN VDR_WORKER_DSN=\${VDR_WORKER_DSN%/dataroom}/$DB
for d in "\$VDR_APP_DSN" "\$VDR_OWNER_DSN" "\$VDR_WORKER_DSN"; do echo "\$d" | grep -q dataroom_test || { echo "refusing: not the test db"; exit 1; }; done
export VDR_STORE_DIR=$R/store VDR_CONVERT_DIR=$R/spool VDR_DEV_CODES=1 VDR_COOKIE_SECURE=0 VDR_FRONTEND_DIR=$CODE/frontend/dist
export VDR_SHARED_CACHE=/dev/shm/vdr-bx-pages VDR_WARM_SHARED=/dev/shm/vdr-bx-warm VDR_CLAMD_SOCKET=$R/clamd.ctl
export VDR_OCR=0 VDR_ICONS=0 VDR_WOPI_BASE=http://127.0.0.1:$PORT VDR_MAIL_LOG=$R/mail.log VDR_RAM_BUDGET=3072 OMP_NUM_THREADS=2
export VDR_CONVERT_CHECKERS=2 VDR_CONVERT_WORKERS=2 XDG_CACHE_HOME=/srv/dataroom/var/cache HOME=/srv/dataroom/var
export VDR_BOXEDIT_STANDIN=${STANDIN:-1}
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
    c.execute("insert into account (email, name, org_id, is_staff) values ('perf@surge.example', 'Perf Admin', %s, true)", (org,))
print("seeded")
PYEOF
$PY -c "import sys, time; sys.path.insert(0,'tests'); from fake_clamd import FakeClamd; from pathlib import Path; FakeClamd(Path('$R/clamd.ctl')).start(); time.sleep(10**7)" > $R/clamd.log 2>&1 & echo \$! >> $R/pids
$PY -m dataroom.convert $R/spool > $R/convert.log 2>&1 & echo \$! >> $R/pids
$PY -m dataroom.jobs > $R/worker.log 2>&1 & echo \$! >> $R/pids
/srv/dataroom/backend/.venv/bin/uvicorn dataroom.asgi:app --host 127.0.0.1 --port $PORT --workers 2 > $R/api.log 2>&1 & echo \$! >> $R/pids
echo started on $PORT
EOF
su -s /bin/bash dataroom -c "taskset -c 4,5 bash $R/serve.sh"
for _ in $(seq 90); do curl -s -o /dev/null http://127.0.0.1:$PORT/api/me && break; sleep 1; done
[ "$MODE" = hold ] && { echo "holding on $PORT"; exit 0; }
nice -n 19 /tmp/vdrpw/bin/python $HERE/check_boxeditor.py http://127.0.0.1:$PORT $R/shots chromium
rc=$?
textlayer
tail -3 $R/api.log
stop
exit $rc
