"""What an evicted cache costs to make again, measured on the stress instance (Package L). Test database only.

    rebuild_cost.py BASE_URL OUT_DIR

1. Marked copies: three readers' 2-page copies and one 12-page CIM copy are evicted (copy_evict, pages
   deleted), then asked for again (copy_rebuild, as the page route does). Timed: until page 1 is back, and
   until the whole copy is.
2. A redaction on main: the 12-page CIM with one box on every page. Timed: the sweep's proof (made again
   in memory and compared), and a read of the dropped version (made again and stored back).
Writes OUT_DIR/rebuild.json.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from pathlib import Path

import psycopg

TREE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(TREE / "backend"))
from dataroom import derive  # noqa: E402
from dataroom.crypto import Master, decrypt_bytes  # noqa: E402
from dataroom.storage import LocalStore  # noqa: E402

import httpx  # noqa: E402

BASE, OUT = sys.argv[1], Path(sys.argv[2])
OWNER, WORKER = os.environ["VDR_OWNER_DSN"], os.environ["VDR_WORKER_DSN"]
assert OWNER.rsplit("/", 1)[-1] == "dataroom_test" and WORKER.rsplit("/", 1)[-1] == "dataroom_test"
H = {"x-requested-with": "dataroom"}
SEED = json.loads((OUT / "seed.json").read_text())


def q(sql, args=()):
    with psycopg.connect(OWNER, autocommit=True) as c:
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else None


def sign_in(email):
    cl = httpx.Client(base_url=BASE, headers=H, timeout=600)
    code = cl.post("/api/auth/start", json={"email": email}).json()["dev_code"]
    cl.post("/api/auth/verify", json={"email": email, "code": code}).raise_for_status()
    return cl


def wait(sql, args, until, timeout=1800):
    t = time.monotonic()
    while time.monotonic() - t < timeout:
        if until(q(sql, args)):
            return time.monotonic() - t
        time.sleep(0.25)
    raise TimeoutError(sql)


def idle_workers():
    wait("select count(*) from vdr.job where status in ('queued', 'running') and kind <> 'cache_sweep'", (), lambda r: r[0][0] == 0, 3600)


def main():
    store, master = LocalStore(os.environ["VDR_STORE_DIR"]), Master.from_env()
    res = {"label": "demo data on the stress instance (dataroom_test), server shared with other work", "copies": [], "redaction": {}}

    # a CIM copy for one reader (12 pages): opened once, which takes a spare, then made ready
    lp = q("select email from vdr.account where not is_staff order by email desc limit 1")[0][0]
    cl = sign_in(lp)
    o = cl.post(f"/api/files/{SEED['files']['cim']}/open").json()
    cim_copy = q("select copy_id::text from vdr.view_session where id = %s", (o["session_id"],))[0][0]
    wait("select status from vdr.marked_copy where id = %s", (cim_copy,), lambda r: r[0][0] == "ready")
    idle_workers()

    warm = [r[0] for r in q("""select id::text from vdr.marked_copy where file_id = %s and account_id is not null and status = 'ready'
                                order by created_at limit 3""", (SEED["files"]["report"],))]
    for cid in warm + [cim_copy]:
        pages, size = q("select pages_done, bytes from vdr.marked_copy where id = %s", (cid,))[0]
        assert q("select vdr.copy_evict(%s, '0 seconds'::interval)", (cid,))[0][0], cid
        store.delete_prefix(f"copies/{cid}")
        t = time.monotonic()
        q("select vdr.copy_rebuild(%s)", (cid,))
        first = wait("select pages_done from vdr.marked_copy where id = %s", (cid,), lambda r: r[0][0] >= 1)
        whole = wait("select status from vdr.marked_copy where id = %s", (cid,), lambda r: r[0][0] == "ready") + first
        res["copies"].append({"copy": cid, "pages": pages, "bytes": size, "first_page_s": round(first, 1),
                              "whole_copy_s": round(time.monotonic() - t, 1), "s_per_page": round((time.monotonic() - t) / max(pages, 1), 2)})
        print(res["copies"][-1], flush=True)

    # a redaction on main: one box on each of the CIM's 12 pages
    admin = sign_in("admin@surge.example")
    f = SEED["files"]["cim"]
    v0 = q("select version from vdr.file where id = %s", (f,))[0][0]
    t = time.monotonic()
    r = admin.post(f"/api/files/{f}/redact", json={"boxes": [{"page": p, "x": 0.1, "y": 0.2, "w": 0.5, "h": 0.03, "reason": "manual"}
                                                              for p in range(1, 13)], "version": v0})
    r.raise_for_status()
    applied = time.monotonic() - t
    # a further edit so the redaction is no longer current (only versions that are not current are dropped)
    r = admin.post(f"/api/files/{f}/redact", json={"boxes": [{"page": 1, "x": 0.1, "y": 0.5, "w": 0.3, "h": 0.03, "reason": "manual"}]})
    r.raise_for_status()
    idle_workers()
    key, size, parent_size = q("""select v.storage_key, v.bytes, (select bytes from vdr.file_version p where p.file_id = v.file_id and p.version = v.derived_from)
                                  from vdr.file_version v where v.file_id = %s and v.version = %s""", (f, v0 + 1))[0]
    st = derive.wrap(store, WORKER, master, Path(os.environ["VDR_CONVERT_DIR"]))
    with psycopg.connect(WORKER, autocommit=True) as c:
        t = time.monotonic()
        gone = derive.enforce(c, st, cap=0, idle="0 seconds")
        proof = time.monotonic() - t
    t = time.monotonic()
    row = st._recipe_row(key)
    blob = st.get(key)
    read_again = time.monotonic() - t
    plain = decrypt_bytes(blob, master, bytes(row[5]), row[6])
    res["redaction"] = {"pages": 12, "boxes": 12, "apply_request_s": round(applied, 2), "version_bytes": size, "parent_bytes": parent_size,
                        "dropped": [list(g) for g in gone], "proof_s_for_all_dropped": round(proof, 2),
                        "read_after_drop_s": round(read_again, 2), "identical": hashlib.sha256(plain).digest() == bytes(row[4])}
    print(res["redaction"], flush=True)
    (OUT / "rebuild.json").write_text(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
