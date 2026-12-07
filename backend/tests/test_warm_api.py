"""Warm-ups through the API (warm.py): who may ask for one, that entries expire, that Apply redaction gives
the same version with or without one, that Apply can open the new version in the same answer, and that a
page someone is looking at waits for its copy instead of being asked for again.

People: Jim (Surge, Admin), Rita (Surge, Read only), Sid (Surge, Member, only another room), Jane
(lender in the room)."""
import os
import re
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pikepdf
import psycopg
import pytest

pytest.importorskip("trustmark")
from fastapi.testclient import TestClient  # noqa: E402

from dataroom import copies, pipeline, redact, warm, worker  # noqa: E402
from dataroom.api import create_app  # noqa: E402
from dataroom.config import Settings  # noqa: E402
from dataroom.crypto import Master, decrypt_bytes  # noqa: E402
from dataroom.mailer import MemoryMailer  # noqa: E402
from test_pipeline import make_pdf  # noqa: E402
from uploads import settle  # noqa: E402

OWNER, APP, WORKER = (os.environ.get(k) for k in ("VDR_OWNER_DSN", "VDR_APP_DSN", "VDR_WORKER_DSN"))
pytestmark = pytest.mark.skipif(not (OWNER and APP and WORKER), reason="set VDR_OWNER_DSN, VDR_APP_DSN and VDR_WORKER_DSN")
MIGRATIONS = sorted((Path(__file__).parents[2] / "db" / "migrations").glob("*.sql"))
HDR = {"x-requested-with": "dataroom"}
GATE = ("scan", "check", "convert")
S: dict = {}
BOXES = [{"page": 1, "x": 0.1, "y": 0.2, "w": 0.5, "h": 0.06}, {"page": 1, "x": 0.1, "y": 0.5, "w": 0.3, "h": 0.04, "reason": "find"}]


def owner(sql, args=()):
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else None


@pytest.fixture(scope="module")
def ctx(tmp_path_factory):
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("drop schema if exists vdr cascade")
        for m in MIGRATIONS:
            c.execute(m.read_text())
    org = "00000000-0000-4000-a000-000000000001"
    owner("insert into org (id, name, domain) values (%s, 'Surge Private Equity', 'surge.example')", (org,))
    owner("insert into account (email, name, org_id, is_staff) values ('jim@surge.example', 'Jim Bennett', %s, true)", (org,))
    owner("insert into account (email, name, org_id, is_staff, role) values ('rita@surge.example', 'Rita Read', %s, true, 'read_only')", (org,))
    owner("insert into account (email, name, org_id, is_staff, role, all_rooms) values ('sid@surge.example', 'Sid Scoped', %s, true, 'member', false)", (org,))
    tmp = tmp_path_factory.mktemp("warm")
    settings = Settings(APP, os.urandom(32), b"k" * 32, str(tmp / "store"), cookie_secure=False)
    mailer = MemoryMailer()
    app = create_app(settings, mailer)
    yield SimpleNamespace(app=app, mailer=mailer, settings=settings, tmp=tmp, client=lambda: TestClient(app, headers=HDR))
    app.state.db.close()


def sign_in(ctx, email):
    c = ctx.client()
    c.post("/api/auth/start", json={"email": email})
    code = re.search(r"\b(\d{6})\b", [m for m in ctx.mailer.sent if m[0] == email][-1][2]).group(1)
    assert c.post("/api/auth/verify", json={"email": email, "code": code}).status_code == 200
    return c


def upload(client, folder, path):
    r = client.post(f"/api/folders/{folder}/files", files={"file": (path.name, path.read_bytes(), "application/pdf")}).json()
    settle(client.app, GATE)
    assert client.get(f"/api/uploads/{r['upload_id']}").json()["stage"] == "ready"
    assert client.post(f"/api/files/{r['id']}/publish").status_code == 200
    return r["id"]


def marks(ctx):
    s = ctx.settings
    while worker.run_once(WORKER, ctx.app.state.store, Master(s.master_key), s.mark_key, kinds=("mark_copy",)):
        pass


def idle(timeout=60):
    end = time.time() + timeout
    while warm._running and time.time() < end:
        time.sleep(0.05)
    assert not warm._running


def current(ctx, fid):
    k, w, a, v = owner("""select fv.storage_key, fv.wrapped_key, fv.aad, f.version from file f
                          join file_version fv on fv.file_id = f.id and fv.version = f.version where f.id = %s""", (fid,))[0]
    return k, bytes(w), a, v


def plain(ctx, fid) -> bytes:
    k, w, a, _ = current(ctx, fid)
    return decrypt_bytes(ctx.app.state.store.get(k), Master(ctx.settings.master_key), w, a)


def test_setup(ctx):
    jim = S["jim"] = sign_in(ctx, "jim@surge.example")
    S["rita"], S["sid"] = sign_in(ctx, "rita@surge.example"), sign_in(ctx, "sid@surge.example")
    S["room"] = jim.post("/api/rooms", json={"name": "Project Cedar", "kind": "deal"}).json()["id"]
    other = jim.post("/api/rooms", json={"name": "Project Harbor", "kind": "deal"}).json()["id"]
    owner("insert into room_staff (room_id, account_id) select %s, id from account where email = 'sid@surge.example'", (other,))
    fin = S["fin"] = {x["name"]: x["id"] for x in jim.get(f"/api/rooms/{S['room']}").json()["folders"]}["Financials"]
    g = jim.post(f"/api/rooms/{S['room']}/groups", json={"name": "Lenders", "days": 30}).json()["id"]
    jim.put(f"/api/folders/{fin}/perms/{g}", json={"level": "view"})
    jim.post(f"/api/groups/{g}/members", json={"email": "jane@northgate.example"})
    jane = S["jane"] = sign_in(ctx, "jane@northgate.example")
    for inv in jane.get("/api/me").json()["invitations"]:
        jane.post(f"/api/groups/{inv['group_id']}/accept-terms")
    # two files with the same pages (different titles, so not one file uploaded twice)
    for k, title in (("a", "Model A"), ("b", "Model B")):
        p = make_pdf(ctx.tmp / f"{title}.pdf", pages=2)
        with pikepdf.open(p, allow_overwriting_input=True) as pdf:
            pdf.docinfo["/Title"] = title
            pdf.save(p)
        S[k] = upload(jim, fin, p)
    marks(ctx)


@pytest.mark.parametrize("route", ["redact/warm", "edit/warm"])
@pytest.mark.parametrize("who,status", [("jane", 403), ("rita", 403), ("sid", 404)])
def test_only_people_who_can_redact_or_edit_may_warm_up(ctx, route, who, status):
    warm.cache.clear()
    r = S[who].post(f"/api/files/{S['a']}/{route}")
    assert r.status_code == status, r.text
    idle()
    assert not warm.cache.items                                  # nothing was prepared for them


def test_a_warm_up_prepares_the_file_and_its_text_and_says_nothing_new(ctx):
    warm.cache.clear()
    r = S["jim"].post(f"/api/files/{S['a']}/redact/warm")
    assert r.status_code == 200 and r.json() == {"ok": True, "version": 1}
    idle()
    k, w, _, _ = current(ctx, S["a"])
    assert warm.cache.peek(warm._plain_key(k, w)) == plain(ctx, S["a"])
    for n in (1, 2):
        assert warm.has_layout((k, w), n, False)
    got = S["jim"].get(f"/api/files/{S['a']}/redact/text/2").json()
    assert got == redact.text_layout(plain(ctx, S["a"]), 2)      # the prepared layout is the one worked out on the spot
    assert S["jim"].get(f"/api/files/{S['a']}/redact/text/9").status_code == 404


def test_warm_entries_expire_and_everything_still_works_without_them(ctx, monkeypatch):
    monkeypatch.setattr(warm, "cache", warm.Cache(64 << 20, ttl=0.4))
    assert S["jim"].post(f"/api/files/{S['a']}/redact/warm").status_code == 200
    idle()
    k, w, _, _ = current(ctx, S["a"])
    assert warm.cache.peek(warm._plain_key(k, w)) is not None
    time.sleep(0.6)
    assert warm.cache.peek(warm._plain_key(k, w)) is None and not warm.has_layout((k, w), 1, False)
    r = S["jim"].post(f"/api/files/{S['a']}/redact/find", json={"text": "line 3 of"})
    assert r.status_code == 200 and r.json()["pages"] == [1, 2]


def test_apply_gives_the_same_version_with_or_without_a_warm_up(ctx):
    jim = S["jim"]
    warm.cache.clear()
    assert jim.post(f"/api/files/{S['a']}/redact/warm").status_code == 200
    idle()
    hot = jim.post(f"/api/files/{S['a']}/redact", json={"boxes": BOXES, "version": 1})
    warm.cache.clear()
    cold = jim.post(f"/api/files/{S['b']}/redact", json={"boxes": BOXES, "version": 1})
    assert hot.status_code == cold.status_code == 200, (hot.text, cold.text)
    assert {k: v for k, v in hot.json().items()} == {k: v for k, v in cold.json().items()}
    assert "read;dur=" in hot.headers["server-timing"] and "check;dur=" in hot.headers["server-timing"]
    a, b = ctx.tmp / "a2.pdf", ctx.tmp / "b2.pdf"
    a.write_bytes(plain(ctx, S["a"]))
    b.write_bytes(plain(ctx, S["b"]))
    for x, y in zip(pipeline.render_pdf(a, copies.WIDTH), pipeline.render_pdf(b, copies.WIDTH)):
        assert np.array_equal(x, y)                              # the same pages, pixel for pixel
    assert copies.page_prints(a) == copies.page_prints(b)
    rows = lambda f: owner("select version, page, x, y, w, h, reason from redaction_box where file_id = %s order by id", (f,))   # noqa: E731
    assert rows(S["a"]) == rows(S["b"]) and len(rows(S["a"])) == 2
    marks(ctx)                                                   # version 2's spares are ready, so the next redaction carries one


def test_apply_can_open_the_new_version_in_its_answer(ctx):
    jim = S["jim"]
    r = jim.post(f"/api/files/{S['a']}/redact", json={"boxes": BOXES[:1], "version": 2, "open": True, "widths": [1280, 999]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["version"] == 3 and body["visit"]["pages"] == 2
    sid = body["visit"]["session_id"]
    assert owner("""select m.version from view_session s join marked_copy m on m.id = s.copy_id where s.id = %s""", (sid,)) == [(3,)]
    assert owner("select count(*) from audit where action = 'file.opened' and detail->>'session' = %s", (sid,)) == [(1,)]
    idle()
    k, _, _, _ = current(ctx, S["a"])
    assert ("clean", k, 1, 1280) in copies._cache.items and ("clean", k, 1, copies.WIDTH) in copies._cache.items
    assert ("clean", k, 1, 999) not in copies._cache.items      # not a width this server draws: ignored
    S["visit"] = body["visit"]


def test_a_page_being_looked_at_waits_for_its_copy(ctx):
    jim, sid = S["jim"], S["visit"]["session_id"]
    assert S["visit"]["copy_status"] != "ready"                  # nothing has carried the copy yet
    t = time.time()
    r = jim.get(f"/api/sessions/{sid}/pages/1?w=1280&s=0", headers={"x-prefetch": "1"})
    assert r.status_code == 202 and "x-waited" not in r.headers and time.time() - t < 1      # fetched ahead: never waits
    t = time.time()
    r = jim.get(f"/api/sessions/{sid}/pages/1?w=1280&s=0")
    assert r.status_code == 202 and r.headers.get("x-waited") == "1" and time.time() - t >= 2.0
    marks(ctx)                                                   # the copy is carried; now take it back a step and let it catch up mid-wait
    copy = owner("select copy_id from view_session where id = %s", (sid,))[0][0]
    owner("update marked_copy set pages_done = 0 where id = %s", (copy,))
    threading.Timer(0.4, lambda: owner("update marked_copy set pages_done = 2 where id = %s", (copy,))).start()
    t = time.time()
    r = jim.get(f"/api/sessions/{sid}/pages/1?w=1280&s=0")
    assert r.status_code == 200 and r.headers["content-type"] == "image/webp" and 0.3 < time.time() - t < 2.5


def test_the_carried_copy_matches_one_marked_from_nothing(ctx):
    """The spare carried to each redacted version kept untouched pages without drawing them (copies.same_pages);
    its pages are what a copy built from nothing with the same code would be, where nothing changed."""
    store, master = ctx.app.state.store, Master(ctx.settings.master_key)
    copy, code = owner("select m.id, m.code from view_session s join marked_copy m on m.id = s.copy_id where s.id = %s", (S["visit"]["session_id"],))[0]
    pdf = ctx.tmp / "v3.pdf"
    pdf.write_bytes(plain(ctx, S["a"]))
    copies.build_copy(pdf, "fresh-v3", code, ctx.settings.mark_key, master, store)
    assert np.array_equal(copies.load_base(store, master, str(copy), 2), copies.load_base(store, master, "fresh-v3", 2))
