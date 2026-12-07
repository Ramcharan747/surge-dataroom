"""The Redact panel's server side (Package H, redactmarks_api.py): boxes turned into anchors (plan 5.1), the page
text and Find on a given version, and the verify report (plan 5.4) for a main version and for a branch's rendition.

People: Jim (Surge, Admin), Rita (Surge, Read only), Jane (lender in the room)."""
import os
import re
import time
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest

pytest.importorskip("trustmark")
from fastapi.testclient import TestClient  # noqa: E402

from dataroom import anchors, redactmarks_api, worker  # noqa: E402
from dataroom.api import create_app  # noqa: E402
from dataroom.config import Settings  # noqa: E402
from dataroom.crypto import Master  # noqa: E402
from dataroom.mailer import MemoryMailer  # noqa: E402
from test_pipeline import make_pdf  # noqa: E402
from uploads import settle  # noqa: E402

OWNER, APP, WORKER = (os.environ.get(k) for k in ("VDR_OWNER_DSN", "VDR_APP_DSN", "VDR_WORKER_DSN"))
pytestmark = pytest.mark.skipif(not (OWNER and APP and WORKER), reason="set VDR_OWNER_DSN, VDR_APP_DSN and VDR_WORKER_DSN")
MIGRATIONS = sorted((Path(__file__).parents[2] / "db" / "migrations").glob("*.sql"))
HDR = {"x-requested-with": "dataroom"}
GATE = ("scan", "check", "convert")
S: dict = {}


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
    tmp = tmp_path_factory.mktemp("redactpanel")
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


def marks(ctx):
    s = ctx.settings
    while worker.run_once(WORKER, ctx.app.state.store, Master(s.master_key), s.mark_key, kinds=("mark_copy",)):
        pass


def line_box(page_layout, line_no):
    """The box round one whole line of a page layout (fractions), as a text selection draws it."""
    ch = [c for c in page_layout["chars"] if c[4] == sorted({c[4] for c in page_layout["chars"]})[line_no]]
    x0, y0 = min(c[0] for c in ch), min(c[1] for c in ch)
    x1, y1 = max(c[0] + c[2] for c in ch), max(c[1] + c[3] for c in ch)
    return {"x": x0, "y": y0, "w": x1 - x0, "h": y1 - y0}


def test_setup(ctx):
    jim = S["jim"] = sign_in(ctx, "jim@surge.example")
    S["rita"] = sign_in(ctx, "rita@surge.example")
    S["room"] = jim.post("/api/rooms", json={"name": "Project Cedar", "kind": "deal"}).json()["id"]
    fin = {x["name"]: x["id"] for x in jim.get(f"/api/rooms/{S['room']}").json()["folders"]}["Financials"]
    g = jim.post(f"/api/rooms/{S['room']}/groups", json={"name": "Lenders", "days": 30}).json()["id"]
    jim.put(f"/api/folders/{fin}/perms/{g}", json={"level": "view"})
    jim.post(f"/api/groups/{g}/members", json={"email": "jane@northgate.example"})
    jane = S["jane"] = sign_in(ctx, "jane@northgate.example")
    for inv in jane.get("/api/me").json()["invitations"]:
        jane.post(f"/api/groups/{inv['group_id']}/accept-terms")
    p = make_pdf(ctx.tmp / "Cedar model.pdf", pages=2)
    r = jim.post(f"/api/folders/{fin}/files", files={"file": (p.name, p.read_bytes(), "application/pdf")}).json()
    settle(jim.app, GATE)
    assert jim.post(f"/api/files/{r['id']}/publish").status_code == 200
    S["f"] = r["id"]
    marks(ctx)


def test_a_box_over_words_becomes_a_text_anchor_and_a_box_over_nothing_an_area(ctx):
    f, jim = S["f"], S["jim"]
    lay = jim.get(f"/api/files/{f}/redact/v/1/text/1").json()
    assert lay == jim.get(f"/api/files/{f}/redact/text/1").json()             # the same layout the panel selects on today
    sel = line_box(lay, 2)
    r = jim.post(f"/api/files/{f}/redact/v/1/marks", json={"groups": [
        {"boxes": [{"page": 1, **sel}], "kind": "text", "reason": "Customer data"},
        {"boxes": [{"page": 2, "x": 0.6, "y": 0.9, "w": 0.2, "h": 0.05}], "kind": "area"}]})
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["version"] == 1 and len(got["marks"]) == 2
    text, area = got["marks"]
    assert text["anchor"]["kind"] == "text" and text["words"] == "Page 1: line 3 of the test document"
    assert text["anchor"]["page"] == 1 and text["reason"] == "Customer data"
    assert text["boxes"] == [[1, *[round(sel[k], 6) for k in "xywh"]]]       # the box as drawn, for the build on this base
    assert area["anchor"]["kind"] == "area" and area["anchor"]["blank"] and area["words"] is None
    assert area["boxes"][0][0] == 2
    # the anchor resolves back to the same place on the same version (what Package F does on another base)
    pages = [(n, jim.get(f"/api/files/{f}/redact/v/1/text/{n}").json()) for n in (1, 2)]
    res = anchors.resolve(text["anchor"], text=anchors.Text(pages))
    assert res.status == "placed" and res.places[0]["page"] == 1


def test_a_selection_over_two_lines_is_one_mark_and_a_partial_word_is_taken_whole(ctx):
    f, jim = S["f"], S["jim"]
    lay = jim.get(f"/api/files/{f}/redact/v/1/text/2").json()
    a, b = line_box(lay, 4), line_box(lay, 5)
    ch = sorted((c for c in lay["chars"] if c[4] == sorted({c[4] for c in lay["chars"]})[5]), key=lambda c: c[0])
    half = {**b, "w": ch[1][0] + ch[1][2] * 0.9 - b["x"]}  # "Pa" of "Page" on the next line: the word is taken whole
    r = jim.post(f"/api/files/{f}/redact/v/1/marks", json={"groups": [{"boxes": [{"page": 2, **a}, {"page": 2, **half}], "kind": "text"}]}).json()
    assert len(r["marks"]) == 1
    m = r["marks"][0]
    assert m["anchor"]["kind"] == "text" and len(m["boxes"]) == 2
    first = "Page 2: line 5 of the test document"
    assert m["words"].startswith(first)
    rest = m["words"][len(first):].split()
    assert rest == ["Page"]


def test_only_staff_who_can_redact_may_make_marks_read_text_or_check(ctx):
    f = S["f"]
    body = {"groups": [{"boxes": [{"page": 1, "x": 0.1, "y": 0.1, "w": 0.2, "h": 0.05}]}]}
    for who in ("rita", "jane"):
        assert S[who].post(f"/api/files/{f}/redact/v/1/marks", json=body).status_code == 403
        assert S[who].get(f"/api/files/{f}/redact/v/1/text/1").status_code == 403
        assert S[who].post(f"/api/files/{f}/redact/v/1/find", json={"text": "line 3"}).status_code == 403
        assert S[who].get(f"/api/files/{f}/redact/verify/1").status_code == 403
    assert S["jim"].post(f"/api/files/{f}/redact/v/9/marks", json=body).status_code == 404
    bad = {"groups": [{"boxes": [{"page": 7, "x": 0.1, "y": 0.1, "w": 0.2, "h": 0.05}]}]}
    assert S["jim"].post(f"/api/files/{f}/redact/v/1/marks", json=bad).status_code == 400


def test_find_on_a_version_answers_as_find_on_the_current_one(ctx):
    f, jim = S["f"], S["jim"]
    a = jim.post(f"/api/files/{f}/redact/v/1/find", json={"text": "line 3 of"}).json()
    b = jim.post(f"/api/files/{f}/redact/find", json={"text": "line 3 of"}).json()
    assert a["boxes"] == b["boxes"] and a["pages"] == [1, 2]


def test_save_to_main_then_its_verify_report(ctx):
    """Save to Main is the existing route (a new version); the panel then shows section 5.4 on that version."""
    f, jim = S["f"], S["jim"]
    lay = jim.get(f"/api/files/{f}/redact/text/1").json()
    box = {"page": 1, **line_box(lay, 2)}
    r = jim.post(f"/api/files/{f}/redact", json={"boxes": [box], "version": 1})
    assert r.status_code == 200 and r.json()["version"] == 2
    assert jim.get(f"/api/files/{f}/redact/verify/1").status_code == 404     # version 1 was not made by a redaction
    t, rep = time.time(), None
    while time.time() - t < 60:
        x = jim.get(f"/api/files/{f}/redact/verify/2")
        if x.status_code == 200:
            rep = x.json()
            break
        assert x.status_code == 202 and x.json() == {"status": "checking"}
        time.sleep(0.2)
    assert rep is not None, "the check did not finish"
    assert rep["status"] == "ok", rep
    assert [c["key"] for c in rep["checks"]] == [k for k, _ in redactmarks_api.CHECKS] and all(c["ok"] for c in rep["checks"])
    assert rep["pages"] == [{"page": 1, "ok": True, "mode": "picture"}]
    # "Page 1: line 3 of the test document" is gone; its words of 4 letters or more also stand on page 2, which is not
    # marked: listed as still visible elsewhere only for the whole marked text, never for single words
    assert all(e["words"] for e in rep["elsewhere"])
    assert jim.get(f"/api/files/{f}/redact/verify/2").json() == rep            # kept: asked again, answered at once


def test_an_earlier_main_version_opens_for_surge_on_its_own_marked_copy(ctx):
    """Version history (package J): POST /files/{id}/open {version} opens main's earlier version; its pages come
    marked from /api/version-sessions. Needs version 2, made by the save to Main above."""
    from dataroom import copies
    f, jim = S["f"], S["jim"]
    v = jim.post(f"/api/files/{f}/open", json={"version": 1}).json()
    assert v["version"] == 1 and v["current_version"] == 2 and v["base"] == "/api/version-sessions" and v["pages"] == 2
    cur = jim.post(f"/api/files/{f}/open", json={}).json()           # no version: the current one, as before
    assert "base" not in cur and cur["session_id"] != v["session_id"]
    marks(ctx)
    W = copies.WIDTH if copies.on_ladder(copies.WIDTH) else next(w for w in range(256, 4096) if copies.on_ladder(w))
    r = jim.get(f"/api/version-sessions/{v['session_id']}/pages/1?w={W}&s=0")
    assert r.status_code == 200 and r.headers["content-type"] == "image/webp" and int(r.headers["x-strips"]) >= 1
    assert jim.get(f"/api/sessions/{v['session_id']}/pages/1?w={W}&s=0").status_code in (403, 404, 409)
    assert jim.post(f"/api/files/{f}/open", json={"version": 9}).status_code == 404
    assert S["jane"].post(f"/api/files/{f}/open", json={"version": 1}).status_code == 403
    assert S["jane"].get(f"/api/version-sessions/{v['session_id']}/pages/1?w={W}&s=0").status_code in (403, 404)
    logged = owner("select count(*) from audit where action = 'file.compared'")[0][0]
    assert logged >= 1

def test_a_branch_renditions_report_is_read_as_the_panel_shows_it(ctx):
    f, jim = S["f"], S["jim"]
    ok = owner("""insert into rendition (file_id, base_version, content_key, engine, status, verify_report)
                  values (%s, 2, '\\x01', 'test', 'ready', %s) returning id""",
               (f, '{"clean": true, "pages": {"1": {"mode": "native"}}, "targets": 3, "still_visible_elsewhere": [{"text": "Falcon", "unmarked": 2, "occurrences": 3}]}'))[0][0]
    bad = owner("""insert into rendition (file_id, base_version, content_key, engine, status, verify_report)
                   values (%s, 2, '\\x02', 'test', 'failed', '{"clean": false, "reason": "1 mark(s) lost"}') returning id""", (f,))[0][0]
    wait = owner("insert into rendition (file_id, base_version, content_key, engine) values (%s, 2, '\\x03', 'test') returning id", (f,))[0][0]
    a = jim.get(f"/api/files/{f}/renditions/{ok}/verify").json()
    assert a["status"] == "ok" and all(c["ok"] for c in a["checks"]) and a["pages"] == [{"page": 1, "ok": True, "mode": "native"}]
    assert a["elsewhere"] == [{"words": "Falcon", "count": 2}]
    b = jim.get(f"/api/files/{f}/renditions/{bad}/verify").json()
    assert b["status"] == "failed" and b["failures"] == ["1 mark(s) lost"]
    assert jim.get(f"/api/files/{f}/renditions/{wait}/verify").json() == {"status": "checking"}
    assert S["jane"].get(f"/api/files/{f}/renditions/{ok}/verify").status_code == 403


def test_still_visible_elsewhere_is_shown_with_its_spaces():
    words = "Customer Acme  Holdings accounts for 31% of revenue\nAcme Holdings renewed"
    assert redactmarks_api.readable("AcmeHoldings", words) == "Acme Holdings"
    assert redactmarks_api.readable("31%of", words) == "31% of"
    assert redactmarks_api.readable("Nowhere", words) == "Nowhere"
