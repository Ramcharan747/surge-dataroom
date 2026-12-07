"""The real worker supervisor, started the way the live unit starts it (`python -m dataroom.jobs`, see
deploy/dataroom-worker.service), with every dataroom/*_jobs.py module present plus a probe module that
brings a pool of its own, as packages F and Y will. It must stay up, list the new pools, and spawn a
worker in each new pool when a job of its kind is queued.

Why: on 16 Nov the live worker crash-looped on start with "job kind make_delta: no pool deltas and no
new_pool given". Under `-m`, jobs.py runs as __main__, a second copy of the module, so the Pool class the
*_jobs modules registered with was not the class all_pools() checked against. Every unit test imported
dataroom.jobs normally and passed. Only a real start shows it.

Against the TEST database only (the supervisor's chores and workers use VDR_WORKER_DSN); per-worker
cgroups are off (VDR_CGROUPS=0) so nothing is written outside this process tree; the store is a
throwaway directory."""
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import psycopg
import pytest

OWNER, WORKER = os.environ.get("VDR_OWNER_DSN"), os.environ.get("VDR_WORKER_DSN")
pytestmark = pytest.mark.skipif(not (OWNER and WORKER and os.environ.get("VDR_MASTER_KEY") and os.environ.get("VDR_MARK_KEY")),
                                reason="set VDR_OWNER_DSN, VDR_WORKER_DSN, VDR_MASTER_KEY and VDR_MARK_KEY")
BACKEND = Path(__file__).parents[1]
PROBE = BACKEND / "dataroom" / "zz_supervisor_probe_jobs.py"
MIGRATIONS = sorted((BACKEND.parent / "db" / "migrations").glob("*.sql"))


def owner(sql, args=()):
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else None


def test_the_real_supervisor_starts_with_every_jobs_module_and_runs_the_new_pools(tmp_path):
    assert "dataroom_test" in WORKER and "dataroom_test" in OWNER
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("drop schema if exists vdr cascade")
        for m in MIGRATIONS:
            c.execute(m.read_text())
    # a module like F's or Y's: a kind with a pool of its own, imported with a relative import as theirs are
    PROBE.write_text(
        "from . import worker\nfrom .jobs import Pool\n\n\n"
        "def probe(c, ctx, job):\n    c.execute(\"update job set error = 'ran in pool zz_probes' where id = %s\", (job.id,))\n\n\n"
        "worker.register_kind('zz_probe', probe, pool='zz_probes', new_pool=Pool((), 0, 1, 200, scale=True))\n")
    env = {**os.environ, "VDR_CGROUPS": "0", "VDR_RAM_BUDGET": "4000", "VDR_STORE_DIR": str(tmp_path / "store"),
           "VDR_MAIL_LOG": str(tmp_path / "mail.log"), "PYTHONPATH": str(BACKEND), "VDR_POOLS": ""}
    log = open(tmp_path / "supervisor.log", "w")
    sup = subprocess.Popen([sys.executable, "-m", "dataroom.jobs", "deltas", "zz_probes"], cwd=BACKEND, env=env,
                           stdout=log, stderr=subprocess.STDOUT)
    try:
        delta = owner("insert into job (kind, payload, priority) values ('make_delta', %s, 200) returning id",
                      ('{"layer": "00000000-0000-4000-b047-999999999999"}',))[0][0]       # no such layer: done, nothing to keep
        probe = owner("insert into job (kind, payload) values ('zz_probe', '{}') returning id")[0][0]
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            st = dict(owner("select id, status from job where id in (%s, %s)", (delta, probe)))
            if st == {delta: "done", probe: "done"} or sup.poll() is not None:
                break
            time.sleep(1)
        assert sup.poll() is None, (tmp_path / "supervisor.log").read_text()[-3000:]      # still up
        text = (tmp_path / "supervisor.log").read_text()
        assert "deltas 0..1 x 900 MB" in text and "zz_probes 0..1 x 200 MB" in text, text[-3000:]
        assert st == {delta: "done", probe: "done"}, (st, text[-3000:])
        assert owner("select error from job where id = %s", (probe,)) == [("ran in pool zz_probes",)]
        time.sleep(3)
        assert sup.poll() is None and "Traceback" not in (tmp_path / "supervisor.log").read_text()
    finally:
        sup.send_signal(signal.SIGTERM)                                                      # by its own PID
        try:
            sup.wait(30)
        except subprocess.TimeoutExpired:
            sup.kill()
            sup.wait(10)
        log.close()
        PROBE.unlink(missing_ok=True)
        owner("delete from job where kind in ('make_delta', 'zz_probe')")
