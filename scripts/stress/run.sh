#!/bin/bash
# The Package L stress test: a throwaway instance on the FIRST test database (dataroom_test), never live.
#
#   sudo flock /tmp/vdr-pytest.lock env VDR_TREE=/tmp/vdr-capacity LOCUST_VENV=/tmp/vdr-capacity-venv \
#        /tmp/vdr-capacity/scripts/stress/run.sh [scenario ...]
#
# Scenarios (default: all, in this order): read1 read50 read200 read500 rebuild free mix drop free upload
# ("free" deletes the readers' copies once measured: generated data stays under 500 MB)
# Starts, as its own processes: a stand-in clamd, the document service, the API (2 uvicorn workers, as live)
# and the job workers (VDR_RAM_BUDGET 3072, as live), all on 2 cores (taskset 4,5) at nice 19. locust runs on a third
# core (taskset 3) so the load generator does not take the server's CPU. Store and spool live in
# /dev/shm/vdr-cap (the disk is under its 10 GB floor); generated data is capped at 1 GB and deleted at the end.
# Results: $RESULTS (default /tmp/vdr-capacity-results), small CSVs and JSON only.
set -euo pipefail
: "${VDR_TREE:?set VDR_TREE}" "${LOCUST_VENV:?set LOCUST_VENV}"
RESULTS=${RESULTS:-/tmp/vdr-capacity-results}
SCENARIOS=${*:-read1 read50 read200 read500 rebuild free mix drop free upload}
LPS=${LPS:-2000} WARM=${WARM:-300}     # 300 readers with a copy (about 430 MB); 500 users share them

avail() { awk '/MemAvailable/ {print int($2/1024)}' /proc/meminfo; }
if [ "$(avail)" -lt 3072 ]; then echo "refusing: MemAvailable $(avail) MB is under 3 GB"; exit 1; fi

set -a; . /srv/dataroom/.env; set +a
export VDR_OWNER_DSN=$VDR_TEST_OWNER_DSN VDR_APP_DSN=$VDR_TEST_APP_DSN VDR_WORKER_DSN=${VDR_WORKER_DSN%/dataroom}/dataroom_test
for d in "$VDR_OWNER_DSN" "$VDR_APP_DSN" "$VDR_WORKER_DSN"; do case "$d" in */dataroom_test) ;; *) echo "refusing: not dataroom_test"; exit 1;; esac; done
ROOT=/dev/shm/vdr-cap
rm -rf "$ROOT"; mkdir -p "$ROOT/store" "$ROOT/spool" "$RESULTS"
# never the live keys or mail: a key made for this run, codes on screen, mail to a log
export VDR_MASTER_KEY=$(openssl rand -hex 32) VDR_MARK_KEY=$(openssl rand -hex 32)
export VDR_STORE_DIR=$ROOT/store VDR_CONVERT_DIR=$ROOT/spool VDR_CLAMD_SOCKET=$ROOT/clamd.ctl
export VDR_DEV_CODES=1 VDR_COOKIE_SECURE=0 VDR_PUBLIC_URL= VDR_MAIL_MODE=log VDR_MAIL_LOG=$ROOT/mail.log VDR_OCR=0 VDR_ICONS=0
# never the live servers' shared page and warm-up caches in /dev/shm (asgi.py defaults)
export VDR_SHARED_CACHE=$ROOT/pages VDR_WARM_SHARED=$ROOT/warm
# glibc keeps freed page-sized arrays in up to 8 x cores arenas; capped here (and proposed for live, CAPACITY.md)
export MALLOC_ARENA_MAX=2
export VDR_RAM_BUDGET=3072 VDR_CONVERT_WORKERS=2 VDR_CONVERT_CHECKERS=2 VDR_OCR_WORKERS=1
export XDG_CACHE_HOME=/srv/dataroom/var/cache HOME=/srv/dataroom/var PYTHONDONTWRITEBYTECODE=1
PY=/srv/dataroom/backend/.venv/bin/python
SRV="nice -n 19 ionice -c3 taskset -c 4,5"
# Each service in a transient scope with the live unit's memory limit (dataroom-api 4G, dataroom-convert 1536M; the
# worker's budget 3072 plus the supervisor), so a blow-up is killed inside its own cgroup, never by the global OOM
# killer on this shared server. systemd-run --scope writes nothing under /etc.
scope() { local mem=$1; shift; exec systemd-run --scope --quiet --collect -p MemoryMax=$mem -p MemorySwapMax=0 "$@"; }
PORT=18890 BASE=http://127.0.0.1:18890
PIDS=() CGROUPS=()
cg_of() {   # the transient scope of a process started with scope(); never this script's own cgroup
  local cg
  for _ in $(seq 50); do
    cg=$(cut -d: -f3 /proc/$1/cgroup 2>/dev/null | sed "s/\(\.scope\).*/\1/")
    case "$cg" in */run-r*.scope) echo "/sys/fs/cgroup$cg"; return 0;; esac
    sleep 0.1
  done
  echo "no scope found for $1" >&2
}
cleanup() {
  touch "$RESULTS"/*-monitor.csv.stop 2>/dev/null || true
  for p in ${LP:-} ${MON:-} "${PIDS[@]}"; do kill "$p" 2>/dev/null || true; done
  sleep 3
  for p in ${LP:-} ${MON:-}; do kill -9 "$p" 2>/dev/null || true; done
  # every process left in this run's scopes (the job supervisor's workers sit in sub-cgroups and outlive it)
  for cg in "${CGROUPS[@]}"; do
    case "$cg" in /sys/fs/cgroup/*/run-r*.scope) ;; *) continue;; esac
    for p in $(find "$cg" -name cgroup.procs -exec cat {} + 2>/dev/null | sort -u); do kill -9 "$p" 2>/dev/null || true; done
  done
  for p in "${PIDS[@]}"; do kill -9 "$p" 2>/dev/null || true; done
  du -sh "$ROOT" 2>/dev/null || true
  rm -rf "$ROOT"
  echo "cleaned up $ROOT"
}
trap cleanup EXIT; trap "exit 1" INT TERM

cd "$VDR_TREE/backend"
$SRV $PY -c "import sys,time; sys.path.insert(0,'tests'); from fake_clamd import FakeClamd; from pathlib import Path; FakeClamd(Path('$VDR_CLAMD_SOCKET')).start(); time.sleep(10**7)" &
PIDS+=($!)
scope 1536M $SRV $PY -m dataroom.convert "$VDR_CONVERT_DIR" > "$RESULTS/convert.log" 2>&1 &
PIDS+=($!); CONVERT=$!; sleep 0.5; CGROUPS+=("$(cg_of $CONVERT)")
start_api() {   # MemoryMax 4G as the live unit (its drop-in), OOMPolicy stop as live: an OOM kill stops the whole API
  scope 4G $SRV $PY -m uvicorn dataroom.asgi:app --host 127.0.0.1 --port $PORT --workers 2 --log-level info --no-access-log >> "$RESULTS/api.log" 2>&1 &
  API=$!; PIDS+=($API); sleep 0.5; CGROUPS+=("$(cg_of $API)")
  for _ in $(seq 120); do curl -s -o /dev/null "$BASE/api/me" && break; sleep 0.5; done
}
start_api

# the schema is made by seed.py; the workers start after it
$PY "$VDR_TREE/scripts/stress/seed.py" "$BASE" "$ROOT/seed" "$LPS" "$WARM" > "$RESULTS/seed.log" 2>&1 &
SEEDPID=$!
sleep 20       # the schema is in place well before the first upload
scope 3584M $SRV $PY -m dataroom.jobs > "$RESULTS/worker.log" 2>&1 &
PIDS+=($!); WORKER=$!; sleep 0.5; CGROUPS+=("$(cg_of $WORKER)")
wait $SEEDPID || { echo "seed failed"; tail -30 "$RESULTS/seed.log"; exit 1; }
cp "$ROOT/seed/seed.json" "$ROOT/seed/users.csv" "$RESULTS/"
echo "seeded: $(cat "$RESULTS/seed.json" | tr -d '\n' | cut -c1-400)"

guard() {   # end the scenario early when the server's memory or the store runs short
  [ "$(avail)" -lt 1000 ] && { echo "MemAvailable $(avail) MB, under 1 GB: scenario ended early"; return 1; }
  local mb; mb=$(du -scm "$ROOT/store" "$ROOT/seed" "$ROOT/spool" | tail -1 | cut -f1)    # not the in-memory page caches
  [ "$mb" -gt 500 ] && { echo "generated data over 500 MB ($mb MB): scenario ended early"; return 1; }
  local disk; disk=$(df -BM --output=avail / | tail -1 | tr -dc 0-9)
  [ "$disk" -lt 7168 ] && { echo "free disk $disk MB, under 7 GB: scenario ended early"; return 1; }
  return 0
}

run_locust() {   # name mode users spawn_rate seconds
  local name=$1 mode=$2 users=$3 rate=$4 secs=$5
  if ! kill -0 "$API" 2>/dev/null; then echo "the API was stopped (OOM kill in its scope): started again, as systemd's Restart=on-failure does live"; start_api; fi
  echo "== $name: $users users ($mode), $secs s, MemAvailable $(avail) MB"
  $PY "$VDR_TREE/scripts/stress/monitor.py" "$RESULTS/$name-monitor.csv" "$ROOT/store" api=$API worker=$WORKER convert=$CONVERT &
  MON=$!
  STRESS_DIR=$ROOT/seed STRESS_MODE=$mode nice -n 19 taskset -c 3 "$LOCUST_VENV/bin/locust" -f "$VDR_TREE/scripts/stress/locustfile.py" \
      --headless -H "$BASE" -u "$users" -r "$rate" -t "${secs}s" --stop-timeout 10 --csv "$RESULTS/$name" --only-summary \
      > "$RESULTS/$name-locust.log" 2>&1 &
  LP=$!
  while kill -0 $LP 2>/dev/null; do
    if ! guard; then kill -INT $LP; sleep 15; kill -9 $LP 2>/dev/null || true; fi
    sleep 1
  done
  wait $LP || true
  touch "$RESULTS/$name-monitor.csv.stop"; wait $MON || true; LP= MON=
  echo "API restarts (workers killed in their cgroup): $(grep -c 'Child process .* died\|Waiting for child process' "$RESULTS/api.log" || true)"
  tail -45 "$RESULTS/$name-locust.log"
}

free_copies() {   # the readers' copies are measured: their pages go (rows evicted, as the cache would)
  $PY - <<'PYFREE'
import os, psycopg, sys
sys.path.insert(0, os.environ["VDR_TREE"] + "/backend")
from dataroom.storage import LocalStore
st = LocalStore(os.environ["VDR_STORE_DIR"])
with psycopg.connect(os.environ["VDR_OWNER_DSN"], autocommit=True) as c:
    ids = [r[0] for r in c.execute("""update vdr.marked_copy set status = 'evicted', pages_done = 0, evicted_at = now()
                                      where account_id is not null and status = 'ready' returning id::text""").fetchall()]
for i in ids:
    st.delete_prefix(f"copies/{i}")
print(f"{len(ids)} readers' copies deleted")
PYFREE
  du -sm "$ROOT"
}

drain_marks() {   # what the drop left queued is not wanted by the next scenario
  $PY - <<'EOF'
import os, psycopg
with psycopg.connect(os.environ["VDR_OWNER_DSN"], autocommit=True) as c:
    n = c.execute("update vdr.job set status = 'failed' where status = 'queued' and kind = 'mark_copy'").rowcount
    print(f"{n} queued mark_copy jobs set aside")
EOF
}

for s in $SCENARIOS; do
  case $s in
    read1)   run_locust read1 read 1 1 90 ;;
    read50)  run_locust read50 read 50 10 150 ;;
    read200) run_locust read200 read 200 20 150 ;;
    read500) run_locust read500 read 500 25 150 ;;
    mix)     run_locust mix mix 120 20 150 ;;
    drop)    run_locust drop drop 100 10 360; drain_marks ;;
    upload)  STRESS_UPLOADS=3 run_locust upload upload 20 20 240 ;;
    free)    free_copies ;;
    rebuild) $PY "$VDR_TREE/scripts/stress/rebuild_cost.py" "$BASE" "$ROOT/seed" > "$RESULTS/rebuild.log" 2>&1 || echo "rebuild measurement failed"; tail -3 "$RESULTS/rebuild.log"; cp "$ROOT/seed/rebuild.json" "$RESULTS/" || true ;;
  esac
  # sizes after each scenario: the store by category (read-only on this instance)
  $PY "$VDR_TREE/scripts/measure_store.py" --json --dsn "$VDR_OWNER_DSN" --store "$ROOT/store" > "$RESULTS/$s-store.json" 2>/dev/null || true
done
echo "results in $RESULTS"
