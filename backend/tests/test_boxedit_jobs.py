"""The real worker supervisor, started the way the live unit starts it (`python -m dataroom.jobs`, see
deploy/dataroom-worker.service), with dataroom/boxedit_jobs.py present: it must stay up, list the boxedit
pool, spawn a worker for a queued block_map job and store the map. A job queued for another engine is done
without work. (16 Nov: the live worker crash-looped on start because of a *_jobs module; only a real start
shows that.)

Against the TEST database only; per-worker cgroups off (VDR_CGROUPS=0); the store is a throwaway directory;
the supervisor is stopped by its own PID."""
from __future__ import annotations

import json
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
MIGRATIONS = sorted((BACKEND.parent / "db" / "migrations").glob("*.sql"))


def owner(sql, args=()):
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else None


def test_the_real_supervisor_starts_with_boxedit_jobs_and_makes_a_block_map(tmp_path):
    from dataroom import boxedit, pdffonts
    from dataroom.crypto import Master, encrypt_bytes
    from dataroom.storage import LocalStore

    import boxedit_corpus as bc
    assert "dataroom_test" in WORKER and "dataroom_test" in OWNER
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("drop schema if exists vdr cascade")
        for m in MIGRATIONS:
            c.execute(m.read_text())
    ids = {n: f"00000000-0000-4000-9052-{i:012d}" for i, n in enumerate(["org", "jim", "room", "fin", "doc"], 1)}
    owner("insert into org (id, name) values (%s, 'surge')", (ids["org"],))
    owner("insert into account (id, email, name, org_id, is_staff, role) values (%s, 'jim@x.example', 'Jim', %s, true, 'member')",
          (ids["jim"], ids["org"]))
    owner("insert into room (id, name, kind) values (%s, 'cedar', 'deal')", (ids["room"],))
    owner("insert into folder (id, room_id, name) values (%s, %s, 'fin')", (ids["fin"], ids["room"]))
    store = LocalStore(str(tmp_path / "store"))
    master = Master.from_env()
    pdf = bc.memo_helvetica()
    key = f"files/{ids['doc']}/v1.pdf"
    wrapped, blob = encrypt_bytes(pdf, master, key)
    store.put(key, blob)
    owner("""insert into file (id, room_id, folder_id, name, kind, status, uploaded_by, storage_key, wrapped_key, pages)
             values (%s, %s, %s, 'memo', 'pdf', 'published', %s, %s, %s, 1)""", (ids["doc"], ids["room"], ids["fin"], ids["jim"], key, wrapped))
    owner("""insert into file_version (file_id, version, storage_key, wrapped_key, aad, pages, bytes) values (%s, 1, %s, %s, %s, 1, %s)
             on conflict (file_id, version) do update set storage_key = excluded.storage_key, wrapped_key = excluded.wrapped_key,
             aad = excluded.aad""", (ids["doc"], key, wrapped, key, len(pdf)))
    fonts = os.environ.get("VDR_FONT_DIRS", "/usr/share/fonts")
    lib = pdffonts.Library.build([Path(p) for p in fonts.split(":")])
    engine = boxedit.engine_key(lib)

    env = {**os.environ, "VDR_CGROUPS": "0", "VDR_RAM_BUDGET": "4000", "VDR_STORE_DIR": str(tmp_path / "store"),
           "VDR_MAIL_LOG": str(tmp_path / "mail.log"), "VDR_POOLS": "", "VDR_FONT_DIRS": fonts,
           "VDR_FONT_INDEX": str(tmp_path / "no-index"),
           "PYTHONPATH": os.pathsep.join([str(BACKEND)] + [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p])}
    log = open(tmp_path / "supervisor.log", "w")
    sup = subprocess.Popen([sys.executable, "-m", "dataroom.jobs", "boxedit"], cwd=BACKEND, env=env, stdout=log, stderr=subprocess.STDOUT)
    try:
        jobs = [owner("insert into job (kind, file_id, payload) values ('block_map', %s, %s) returning id",
                      (ids["doc"], json.dumps({"version": 1, "engine": e})))[0][0] for e in ("boxedit-0.0+old", engine)]
        deadline = time.monotonic() + 120
        st: dict = {}
        while time.monotonic() < deadline:
            st = dict(owner("select id, status from job where kind = 'block_map'"))
            if all(st.get(j) in ("done", "failed") for j in jobs) or sup.poll() is not None:
                break
            time.sleep(1)
        text = (tmp_path / "supervisor.log").read_text()
        assert sup.poll() is None, text[-3000:]                                   # still up
        assert "boxedit 0..1 x 600 MB" in text, text[-3000:]
        assert [st.get(j) for j in jobs] == ["done", "done"], (st, owner("select error from job"), text[-3000:])
        rows = owner("select engine, pages, blocks, storage_key from pdf_block_map where file_id = %s", (ids["doc"],))
        assert [(r[0], r[1], r[2]) for r in rows] == [(engine, 1, 4)]              # the old engine's job made nothing
        maps = json.loads(boxedit._unseal(store, master, rows[0][3]))
        assert maps["engine"] == engine and [b["text"] for b in maps["pages"][0]["blocks"]][0] == "Project Cedar: overview"
        time.sleep(3)
        assert sup.poll() is None and "Traceback" not in (tmp_path / "supervisor.log").read_text()
    finally:
        sup.send_signal(signal.SIGTERM)                                           # by its own PID
        try:
            sup.wait(30)
        except subprocess.TimeoutExpired:
            sup.kill()
            sup.wait(10)
        log.close()
        owner("delete from job where kind = 'block_map'")
