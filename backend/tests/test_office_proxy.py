"""The Office editor's way in (package B, editor speed): one HTTP client to Collabora kept open, the editor page
opened with its token made in the same request, nothing that carries a token cached, and Server-Timing on the
editor's own requests and on WOPI.

The unit tests need nothing; the rest needs the test database and the Collabora service (CODE) on this machine."""
import asyncio
import os
import re
import threading
from pathlib import Path
from types import SimpleNamespace

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient

from dataroom import editing
from dataroom.api import create_app
from dataroom.config import Settings
from dataroom.mailer import MemoryMailer

OWNER, APP = os.environ.get("VDR_OWNER_DSN"), os.environ.get("VDR_APP_DSN")
MIGRATIONS = sorted((Path(__file__).parents[2] / "db" / "migrations").glob("*.sql"))
HDR = {"x-requested-with": "dataroom"}
ORIGIN = "http://testserver"
TOKEN = re.compile(r'data-access-token\s*=\s*"([^"]*)"')


def _office_up():
    try:
        return httpx.get(editing.office_url() + "/hosting/discovery", timeout=3).status_code == 200
    except httpx.HTTPError:
        return False


needs_office = [pytest.mark.skipif(not (OWNER and APP), reason="set VDR_OWNER_DSN and VDR_APP_DSN"),
                pytest.mark.skipif(not _office_up(), reason="the Collabora service is not running here")]
S = {}


# ------------------------------------------------------------------ the shared clients (no database)
def test_one_async_client_per_event_loop_and_ended_loops_are_dropped():
    async def two():
        return editing.office_client(), editing.office_client()
    a, b = asyncio.run(two())
    assert a is b                                              # every request in one loop shares it
    c, _ = asyncio.run(two())
    assert c is not a                                          # a new loop (tests) gets its own; the old loop's is gone
    assert len(editing._async_clients) == 1
    assert str(c.base_url).rstrip("/") == editing.office_url()


def test_one_sync_client_for_conversions_and_discovery():
    assert editing.office_sync() is editing.office_sync()
    seen = []

    def go():
        seen.append(editing.office_sync())
    ts = [threading.Thread(target=go) for _ in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len({id(x) for x in seen}) == 1


def test_server_timing_names_steps_and_nothing_else():
    t = editing.Timing()
    t.step("auth")
    t.step("db")
    h = t.header()
    assert re.fullmatch(r"auth;dur=\d+\.\d, db;dur=\d+\.\d", h)


# ------------------------------------------------------------------ through the API
def owner(sql, args=()):
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else None


@pytest.fixture(scope="module")
def ctx(tmp_path_factory):
    if not (OWNER and APP) or not _office_up():
        pytest.skip("needs the test database and Collabora")
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("drop schema if exists vdr cascade")
        for m in MIGRATIONS:
            c.execute(m.read_text())
    owner("insert into org (id, name, domain) values ('00000000-0000-4000-a000-000000000001', 'Surge Private Equity', 'surge.example')")
    owner("insert into account (email, name, org_id, is_staff) values ('jim@surge.example', 'Jim Bennett', '00000000-0000-4000-a000-000000000001', true)")
    tmp = tmp_path_factory.mktemp("proxy")
    settings = Settings(APP, os.urandom(32), b"k" * 32, str(tmp / "store"), cookie_secure=False)
    mailer = MemoryMailer()
    app = create_app(settings, mailer)
    yield SimpleNamespace(app=app, mailer=mailer, client=lambda: TestClient(app, headers=HDR, client=("127.0.0.1", 50000)))
    app.state.db.close()


def sign_in(ctx, email):
    c = ctx.client()
    c.post("/api/auth/start", json={"email": email})
    code = re.search(r"\b(\d{6})\b", ctx.mailer.sent[-1][2]).group(1)
    assert c.post("/api/auth/verify", json={"email": email, "code": code}).status_code == 200
    return c


def open_page(client, frame: str, origin: str | None = ORIGIN, **extra):
    """The editor frame as OfficeEditor.tsx posts it: a form with vdr_open, no token."""
    h = {"origin": origin} if origin else {}
    h.update(extra.pop("headers", {}))
    return client.post(frame, data={"vdr_open": "1", "theme": "light", **extra}, headers=h)


@pytest.mark.usefixtures("ctx")
class TestThroughTheApi:
    pytestmark = needs_office

    def test_setup(self, ctx):
        jim = S["jim"] = sign_in(ctx, "jim@surge.example")
        S["room"] = jim.post("/api/rooms", json={"name": "Project Alder", "kind": "deal"}).json()["id"]
        r = jim.get(f"/api/rooms/{S['room']}").json()
        S["fin"] = next(f["id"] for f in r["folders"] if f["name"] == "Financials")
        S["docx"] = jim.post(f"/api/rooms/{S['room']}/documents", json={"folder_id": S["fin"], "name": "Term sheet", "kind": "docx"}).json()["id"]
        S["md"] = jim.post(f"/api/rooms/{S['room']}/documents", json={"folder_id": S["fin"], "name": "Notes", "kind": "md"}).json()["id"]
        g = jim.post(f"/api/rooms/{S['room']}/groups", json={"name": "Lenders", "days": 30, "requires_terms": False}).json()["id"]
        jim.put(f"/api/folders/{S['fin']}/perms/{g}", json={"level": "view"})
        jim.post(f"/api/groups/{g}/members", json={"email": "jane@northgate.example"})
        S["jane"] = sign_in(ctx, "jane@northgate.example")
        S["jane"].post(f"/api/groups/{g}/accept-terms")

    def test_edit_info_names_the_frame_and_it_matches_the_token_route(self, ctx):
        jim = S["jim"]
        info = jim.get(f"/api/files/{S['docx']}/edit").json()
        S["frame"] = info["frame"]
        assert info["frame"].startswith("/office/browser/") and "/cool.html?WOPISrc=" in info["frame"]
        g = jim.post(f"/api/files/{S['docx']}/edit/office")
        assert g.json()["action"] == info["frame"]
        assert jim.get(f"/api/files/{S['md']}/edit").json()["frame"] is None            # Markdown opens in our own page

    def test_the_page_comes_with_its_own_token_in_one_request(self, ctx):
        jim, w = S["jim"], ctx.client()
        r = open_page(jim, S["frame"])
        assert r.status_code == 200 and "<html" in r.text.lower()
        tok = TOKEN.search(r.text).group(1)
        assert len(tok) > 30
        assert not re.search(r'data-auto-show-welcome\s*=\s*"true"', r.text)                 # quiet_page still applies
        info = w.get(f"/wopi/files/{S['docx']}?access_token={tok}")                         # Collabora can use it at once
        assert info.status_code == 200 and info.json()["BaseFileName"] == "Term sheet.docx"
        assert info.json()["PostMessageOrigin"] == ORIGIN
        assert w.get(f"/wopi/files/{S['md']}?access_token={tok}").status_code == 401        # for this file only
        S["page_tok"] = tok

    def test_a_page_with_a_token_is_never_cached(self, ctx):
        jim = S["jim"]
        a, b = open_page(jim, S["frame"]), open_page(jim, S["frame"])
        ta, tb = TOKEN.search(a.text).group(1), TOKEN.search(b.text).group(1)
        assert ta != tb                                                                       # every opening its own token
        for r in (a, b):
            assert "no-store" in r.headers["cache-control"]
            assert "max-age" not in r.headers["cache-control"]

    def test_page_is_compressed_when_the_browser_accepts_it(self, ctx):
        jim = S["jim"]
        gz = open_page(jim, S["frame"], headers={"accept-encoding": "gzip"})
        assert gz.headers.get("content-encoding") == "gzip" and gz.headers.get("vary") == "Accept-Encoding"
        assert TOKEN.search(gz.text)                                                          # the client undid it
        plain = open_page(jim, S["frame"], headers={"accept-encoding": "identity"})
        assert "content-encoding" not in plain.headers and TOKEN.search(plain.text)

    def test_server_timing_on_page_token_and_wopi(self, ctx):
        jim, w = S["jim"], ctx.client()
        page = open_page(jim, S["frame"])
        assert re.match(r"auth;dur=[\d.]+, grant;dur=[\d.]+, office;dur=[\d.]+, page;dur=[\d.]+$", page.headers["server-timing"])
        g = jim.post(f"/api/files/{S['docx']}/edit/office")
        assert re.match(r"grant;dur=[\d.]+, discovery;dur=[\d.]+$", g.headers["server-timing"])
        tok = g.json()["access_token"]
        assert re.match(r"auth;dur=[\d.]+, db;dur=[\d.]+, size;dur=[\d.]+$", w.get(f"/wopi/files/{S['docx']}?access_token={tok}").headers["server-timing"])
        body = w.get(f"/wopi/files/{S['docx']}/contents?access_token={tok}")
        assert body.content[:2] == b"PK" and re.match(r"auth;dur=[\d.]+, db;dur=[\d.]+, read;dur=[\d.]+$", body.headers["server-timing"])
        lk = w.post(f"/wopi/files/{S['docx']}?access_token={tok}", headers={"X-WOPI-Override": "GET_LOCK"})
        assert lk.status_code == 200 and lk.headers["server-timing"].startswith("auth;dur=")
        # the editor's own files are streamed and keep Collabora's caching; no timing there (40 of them)
        js = jim.get(S["frame"].split("?")[0].replace("cool.html", "bundle.js"))
        assert js.status_code == 200 and "server-timing" not in js.headers

    def test_opening_needs_our_own_origin(self, ctx):
        jim = S["jim"]
        assert open_page(jim, S["frame"], origin=None).status_code == 403                 # neither header: refused
        bad = open_page(jim, S["frame"], origin="https://evil.example")
        assert bad.status_code == 403 and 'name="vdr-error"' in bad.text and "access-token" not in bad.text
        for site in ("cross-site", "same-site", "none"):                                 # another site, or typed in the address bar
            assert open_page(jim, S["frame"], headers={"sec-fetch-site": site}).status_code == 403
        # what Chromium sends from our page (Referrer-Policy no-referrer): Origin null, Sec-Fetch-Site same-origin
        ok = open_page(jim, S["frame"], origin="null", headers={"sec-fetch-site": "same-origin"})
        assert ok.status_code == 200 and TOKEN.search(ok.text)
        tok = TOKEN.search(ok.text).group(1)
        assert ctx.client().get(f"/wopi/files/{S['docx']}?access_token={tok}").json()["PostMessageOrigin"] == ORIGIN

    def test_the_page_names_the_origin_collabora_posts_to(self, ctx):
        jim, w = S["jim"], ctx.client()
        same = {"sec-fetch-site": "same-origin"}

        def posted_to(**extra):
            tok = TOKEN.search(open_page(jim, S["frame"], origin="null", headers=same, **extra).text).group(1)
            return w.get(f"/wopi/files/{S['docx']}?access_token={tok}").json()["PostMessageOrigin"]
        # behind a proxy that ends TLS the API may see http: the page says its own origin, and only our host is taken
        assert posted_to(vdr_origin="https://testserver") == "https://testserver"
        assert posted_to(vdr_origin="https://evil.example") == ORIGIN
        assert posted_to(vdr_origin="javascript://testserver") == ORIGIN
        assert posted_to() == ORIGIN

    def test_opening_names_only_a_staff_file_of_this_service(self, ctx):
        jim = S["jim"]
        other = S["frame"].replace("WOPISrc=http", "WOPISrc=https%3A%2F%2Fevil.example%2F")
        r = open_page(jim, other)
        assert r.status_code == 404 and 'name="vdr-error"' in r.text                     # the tab says why, not a spinner
        guest = re.sub(r"wopi%2Ffiles%2F[0-9a-f-]+", "wopi%2Fguest%2F" + S["docx"], S["frame"])
        assert open_page(jim, guest).status_code == 404
        md = S["frame"].replace(S["docx"], S["md"])                                         # a file that does not open in Collabora
        r = open_page(jim, md)
        assert r.status_code == 400 and 'name="vdr-error"' in r.text

    def test_outside_people_and_strangers_get_nothing(self, ctx):
        assert open_page(S["jane"], S["frame"]).status_code == 404
        assert open_page(ctx.client(), S["frame"]).status_code == 404
        assert S["jane"].get("/office/hosting/discovery").status_code == 404

    def test_signing_out_ends_a_token_made_with_the_page(self, ctx):
        w = ctx.client()
        jim2 = sign_in(ctx, "jim@surge.example")
        tok = TOKEN.search(open_page(jim2, S["frame"]).text).group(1)
        assert w.get(f"/wopi/files/{S['docx']}?access_token={tok}").status_code == 200
        jim2.post("/api/auth/signout")
        assert w.get(f"/wopi/files/{S['docx']}?access_token={tok}").status_code == 401

    def test_discovery_is_asked_once_an_hour(self, ctx, monkeypatch):
        calls = []
        real = editing.office_sync()

        class Counting:
            def get(self, *a, **k):
                calls.append(a)
                return real.get(*a, **k)
        monkeypatch.setattr(editing, "_discovery_at", 0.0)
        monkeypatch.setattr(editing, "office_sync", lambda: Counting())
        p1, p2 = editing.action_path("docx"), editing.action_path("xlsx")
        assert p1 and p2 and len(calls) == 1
