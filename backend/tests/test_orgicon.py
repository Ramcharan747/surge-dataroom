"""Firm website icons (migration 028, dataroom/orgicon.py, convert.icon_to_png).

Nothing here reaches the internet: the network is a stand-in (`icon_get`), and the SSRF checks are
exercised with a stand-in resolver and a socket that fails the test if anything tries to connect.
The decoding runs in the real document service (the session's spool), as it would in production.
The database tests run in order and build on each other.
"""
import gzip
import io
import os
import re
import socket
import struct
import tempfile
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest
from PIL import Image

from dataroom import convert, orgicon
from dataroom.orgicon import Refused, Resp, Unreachable

OWNER, APP, WORKER = (os.environ.get(k) for k in ("VDR_OWNER_DSN", "VDR_APP_DSN", "VDR_WORKER_DSN"))
needs_db = pytest.mark.skipif(not (OWNER and APP and WORKER), reason="set VDR_OWNER_DSN, VDR_APP_DSN and VDR_WORKER_DSN")
MIGRATIONS = sorted((Path(__file__).parents[2] / "db" / "migrations").glob("*.sql"))
HDR = {"x-requested-with": "dataroom"}
PUBLIC = "93.184.216.34"
S = {}


# ------------------------------------------------------------------------------------ helpers
def png(w, h, colour=(0, 90, 200, 255), mode="RGBA", **kw) -> bytes:
    b = io.BytesIO()
    Image.new(mode, (w, h), colour if mode == "RGBA" else colour[:3]).save(b, "PNG", **kw)
    return b.getvalue()


def ico(frames) -> bytes:
    """An .ico holding PNG frames, in the order given: [(png bytes, (w, h))]."""
    head = struct.pack("<HHH", 0, 1, len(frames))
    off, entries, data = 6 + 16 * len(frames), b"", b""
    for body, (w, h) in frames:
        entries += struct.pack("<BBBBHHII", w % 256, h % 256, 0, 0, 1, 32, len(body), off + len(data))
        data += body
    return head + entries + data


def site(routes: dict, calls: list):
    """A stand-in for the network: {address: Resp | (status, body[, headers])}; anything else is 404."""
    def get(url, cap, truncate, domain):
        calls.append(url)
        got = routes.get(url)
        if isinstance(got, Exception):
            raise got
        if got is None:
            return Resp(404, {}, b"", url)
        if isinstance(got, Resp):
            return got
        status, body, *headers = got
        return Resp(status, headers[0] if headers else {}, body, url)
    return get


def decode(data: bytes) -> Image.Image:
    im = Image.open(io.BytesIO(data))
    im.load()
    return im


@pytest.fixture
def no_sockets(monkeypatch):
    def refuse(*a, **k):
        raise AssertionError("a connection was attempted")
    monkeypatch.setattr(socket, "create_connection", refuse)


# ------------------------------------------------------------------------------------ skip lists
@pytest.mark.parametrize("domain, why", [
    (None, "No domain"), ("", "No domain"), ("gmail.com", "Personal email domain"), ("Outlook.com", "Personal email domain"),
    ("hotmail.com", "Personal email domain"), ("yahoo.com", "Personal email domain"), ("icloud.com", "Personal email domain"),
    ("proton.me", "Personal email domain"), ("aol.com", "Personal email domain"), ("live.com", "Personal email domain"),
    ("halcyon.example", "Test or reserved domain"), ("acme.test", "Test or reserved domain"), ("x.invalid", "Test or reserved domain"),
    ("localhost", "Test or reserved domain"), ("example.com", "Test or reserved domain"), ("files.corp", "Test or reserved domain"),
    ("10.0.0.1", "Not a website domain"), ("bad_name.com", "Not a website domain"),
    ("surgepe.com", None), ("northgate-capital.co.uk", None),
])
def test_skip_list(domain, why):
    assert orgicon.skip_reason(domain) == why


# ------------------------------------------------------------------------------------ SSRF
@pytest.mark.parametrize("addr, ok", [
    (PUBLIC, True), ("2606:2800:220:1:248:1893:25c8:1946", True),
    ("127.0.0.1", False), ("10.1.2.3", False), ("172.16.0.9", False), ("192.168.1.1", False), ("169.254.169.254", False),
    ("100.64.0.1", False), ("0.0.0.0", False), ("::1", False), ("fd00::1", False), ("fe80::1", False),
    ("::ffff:192.168.1.1", False), ("::ffff:127.0.0.1", False), ("2002:c0a8:0101::1", False), ("224.0.0.1", False), ("nonsense", False),
])
def test_only_public_addresses(addr, ok):
    assert orgicon.public_ip(addr) is ok


@pytest.mark.parametrize("addrs", [["127.0.0.1"], ["10.0.0.5"], ["169.254.169.254"], ["::1"], ["fd00::1"], ["::ffff:10.0.0.1"],
                                   [PUBLIC, "10.0.0.1"]])
def test_a_name_resolving_to_a_private_address_is_never_connected_to(addrs, no_sockets):
    with pytest.raises(Refused, match="private or local"):
        orgicon.http_get("https://rebind-firm.com/", orgicon.HOME_CAP, True, "rebind-firm.com", resolver=lambda h: addrs)


@pytest.mark.parametrize("url, why", [
    ("http://northgate.com/", "Not https"), ("ftp://northgate.com/x.ico", "Not https"), ("javascript:alert(1)", "Not https"),
    ("data:image/png;base64,AAAA", "Not https"), ("file:///etc/passwd", "Not https"),
    ("https://evil.com/favicon.ico", "Not on northgate.com"), ("https://northgate.com.evil.com/", "Not on northgate.com"),
    ("https://northgate.com:8443/", "Port other than 443"), ("https://a:b@northgate.com/", "user name"),
    ("https://127.0.0.1/", "Not on northgate.com"), ("https://[::1]/", "Not on northgate.com"),
])
def test_only_https_on_the_firms_own_domain(url, why, no_sockets):
    with pytest.raises(Refused, match=why):
        orgicon.check_url(url, "northgate.com")
    with pytest.raises(Refused):
        orgicon.http_get(url, orgicon.ICON_CAP, False, "northgate.com", resolver=lambda h: [PUBLIC])


def test_own_domain_its_www_and_subdomains_are_allowed():
    for url in ("https://northgate.com/", "https://www.northgate.com/x.png", "https://static.northgate.com/i.ico", "https://NorthGate.com./"):
        orgicon.check_url(url, "northgate.com")
    orgicon.check_url("https://northgate.com/", "www.northgate.com")          # a www domain may drop the www


def test_redirects_are_checked_and_limited():
    calls = []
    get = site({"https://northgate.com/": (301, b"", {"location": "https://www.northgate.com/"}),
                "https://www.northgate.com/": (200, b"<html></html>")}, calls)
    assert orgicon.follow("https://northgate.com/", 100, True, "northgate.com", get).url == "https://www.northgate.com/"
    for to, why in (("https://northgate-login.com/", "Not on northgate.com"), ("http://www.northgate.com/", "Not https"),
                    ("https://169.254.169.254/latest/meta-data", "Not on northgate.com")):
        get = site({"https://northgate.com/": (302, b"", {"location": to})}, calls := [])
        with pytest.raises(Refused, match=why):
            orgicon.follow("https://northgate.com/", 100, True, "northgate.com", get)
        assert calls == ["https://northgate.com/"]                             # the redirect itself was never fetched
    loop = {f"https://northgate.com/{i}": (302, b"", {"location": f"/{i + 1}"}) for i in range(10)}
    with pytest.raises(Refused, match="Too many redirects"):
        orgicon.follow("https://northgate.com/0", 100, True, "northgate.com", site(loop, calls := []))
    assert len(calls) == orgicon.MAX_REDIRECTS + 1


# ------------------------------------------------------------------------------------ size caps
class FakeResp:
    def __init__(self, body: bytes, headers=(), status=200):
        self.fp, self.status, self._h, self.reads = io.BytesIO(body), status, list(headers), 0

    def getheaders(self):
        return self._h

    def read(self, n):
        self.reads += 1
        return self.fp.read(n)


def fake_conn(resp, seen):
    class Conn:
        def __init__(self, host, ip, timeout):
            seen.append((host, ip))

        def request(self, method, path, headers):
            seen.append((method, path, headers["User-Agent"]))

        def getresponse(self):
            return resp

        def close(self):
            pass
    return Conn


def test_icon_over_512_kb_is_refused_and_the_home_page_is_cut_at_256_kb(monkeypatch):
    seen = []
    big = FakeResp(b"\x00" * (orgicon.ICON_CAP + 10), [("Content-Length", str(orgicon.ICON_CAP + 10))])
    monkeypatch.setattr(orgicon, "_Pinned", fake_conn(big, seen))
    with pytest.raises(Refused, match="Larger than 512 KB"):
        orgicon.http_get("https://northgate.com/favicon.ico", orgicon.ICON_CAP, False, "northgate.com", resolver=lambda h: [PUBLIC])
    assert big.reads == 0                                                   # refused on its stated length, nothing read
    assert seen[0] == ("northgate.com", PUBLIC)                             # connected to the address that was checked
    assert "data room" not in seen[1][2].lower() and "surge" not in seen[1][2].lower()
    unstated = FakeResp(b"\x00" * (orgicon.ICON_CAP + 10))                  # no length given: stops one chunk past the cap
    monkeypatch.setattr(orgicon, "_Pinned", fake_conn(unstated, []))
    with pytest.raises(Refused, match="Larger than 512 KB"):
        orgicon.http_get("https://northgate.com/favicon.ico", orgicon.ICON_CAP, False, "northgate.com", resolver=lambda h: [PUBLIC])
    assert unstated.fp.tell() < orgicon.ICON_CAP + 16384 + 1
    bomb = gzip.compress(b"\x00" * (20 * 1024 * 1024))                    # 20 MB of zeros in about 20 KB
    monkeypatch.setattr(orgicon, "_Pinned", fake_conn(FakeResp(bomb, [("Content-Encoding", "gzip")]), []))
    with pytest.raises(Refused, match="Larger than 512 KB"):
        orgicon.http_get("https://northgate.com/favicon.ico", orgicon.ICON_CAP, False, "northgate.com", resolver=lambda h: [PUBLIC])
    page = b"<html>" + b"x" * (1024 * 1024)
    monkeypatch.setattr(orgicon, "_Pinned", fake_conn(FakeResp(page), []))
    got = orgicon.http_get("https://northgate.com/", orgicon.HOME_CAP, True, "northgate.com", resolver=lambda h: [PUBLIC])
    assert got.status == 200 and len(got.body) == orgicon.HOME_CAP
    monkeypatch.setattr(orgicon, "_Pinned", fake_conn(FakeResp(b"x", [("Content-Encoding", "br")]), []))
    with pytest.raises(Refused, match="encoding"):
        orgicon.http_get("https://northgate.com/", orgicon.HOME_CAP, True, "northgate.com", resolver=lambda h: [PUBLIC])


def test_a_site_that_trickles_is_cut_off_at_the_deadline(monkeypatch):
    import threading
    import time

    class Trickle:
        """Never finishes sending its headers, each byte inside the socket's own timeout."""
        def __init__(self, *a):
            self.gone = threading.Event()

        def request(self, *a, **k):
            pass

        def getresponse(self):
            if self.gone.wait(30):
                raise ConnectionResetError()
            raise AssertionError("not cut off")

        def cut(self):
            self.gone.set()

        def close(self):
            pass
    monkeypatch.setattr(orgicon, "TIMEOUT", 0.3)
    monkeypatch.setattr(orgicon, "_Pinned", Trickle)
    t = time.monotonic()
    with pytest.raises(Unreachable, match="Too slow"):
        orgicon.http_get("https://northgate.com/", orgicon.HOME_CAP, True, "northgate.com", resolver=lambda h: [PUBLIC])
    assert time.monotonic() - t < 3


def test_a_connection_failure_is_unreachable_not_a_crash(monkeypatch):
    class Down:
        def __init__(self, *a):
            pass

        def request(self, *a, **k):
            raise ConnectionRefusedError()

        def close(self):
            pass
    monkeypatch.setattr(orgicon, "_Pinned", Down)
    with pytest.raises(Unreachable):
        orgicon.http_get("https://northgate.com/", orgicon.HOME_CAP, True, "northgate.com", resolver=lambda h: [PUBLIC])
    def no_name(*a, **k):
        raise socket.gaierror(-2, "Name or service not known")
    monkeypatch.setattr(socket, "getaddrinfo", no_name)                    # never a real lookup in tests
    with pytest.raises(Unreachable, match="no such name"):
        orgicon.resolve("northgate.com")


# ------------------------------------------------------------------------------------ choosing the icon
HOME = b"""<html><head>
<link rel="icon" href="/favicon-32.png" sizes="32x32">
<link rel="apple-touch-icon" href="/apple.png">
<link rel="manifest" href="/site.webmanifest">
<link rel="icon" type="image/svg+xml" href="/icon.svg">
<link rel="mask-icon" href="/safari.png">
<link rel="icon" href="https://cdn.elsewhere.com/i.png" sizes="512x512">
<link rel="shortcut icon" href="/old.ico">
</head><body>"""
MANIFEST = b"""{"icons": [{"src": "/android-512.png", "sizes": "512x512", "type": "image/png"},
                          {"src": "/mask.png", "sizes": "512x512", "purpose": "maskable"},
                          {"src": "/i.svg", "sizes": "any", "type": "image/svg+xml"},
                          {"src": "https://cdn.elsewhere.com/m.png", "sizes": "1024x1024"}]}"""


def test_the_largest_raster_comes_first_and_svg_and_other_hosts_never():
    found, manifest = orgicon.page_icons(HOME, "https://www.northgate.com/", "northgate.com")
    assert manifest == "https://www.northgate.com/site.webmanifest"
    assert orgicon.ranked(found) == ["https://www.northgate.com/apple.png", "https://www.northgate.com/favicon-32.png",
                                     "https://www.northgate.com/old.ico"]
    calls = []
    routes = {"https://northgate.com/": (301, b"", {"location": "https://www.northgate.com/"}),
              "https://www.northgate.com/": (200, HOME), "https://www.northgate.com/site.webmanifest": (200, MANIFEST)}
    assert list(orgicon.candidates("northgate.com", site(routes, calls), orgicon.Tries())) == []
    assert calls == ["https://northgate.com/", "https://www.northgate.com/", "https://www.northgate.com/site.webmanifest",
                     "https://www.northgate.com/android-512.png", "https://www.northgate.com/mask.png",
                     "https://www.northgate.com/apple.png", "https://www.northgate.com/favicon-32.png"]   # four tries at most
    calls = []
    big_manifest = {**routes, "https://www.northgate.com/site.webmanifest": Refused("Larger than 64 KB")}
    t = orgicon.Tries()
    list(orgicon.candidates("northgate.com", site(big_manifest, calls), t))
    assert "https://www.northgate.com/android-512.png" not in calls and any("64 KB" in n for n in t.notes)


def test_no_links_falls_back_to_favicon_ico():
    calls = []
    got = list(orgicon.candidates("eastbank.com", site({"https://eastbank.com/": (200, b"<html>no icons</html>"),
                                                         "https://eastbank.com/favicon.ico": (200, b"ICO")}, calls), orgicon.Tries()))
    assert got == [(b"ICO", "https://eastbank.com/favicon.ico")]


# ------------------------------------------------------------------------------------ decoding, in the document service
def to_png(data: bytes):
    with tempfile.TemporaryDirectory() as tmp:
        return convert.icon_png(data, Path(tmp))


def test_ico_largest_frame_is_used(services):
    red16, blue48 = png(16, 16, (220, 0, 0, 255)), png(48, 48, (0, 0, 220, 255))
    out, w, h = to_png(ico([(red16, (16, 16)), (blue48, (48, 48))]))       # the largest is not the first frame
    im = decode(out)
    assert (im.size, (w, h)) == ((128, 128), (48, 48))
    assert im.convert("RGBA").getpixel((64, 64)) == (0, 0, 220, 255)
    assert red16 not in out and blue48 not in out


def test_letterboxed_on_transparent_small_icons_stay_crisp_and_metadata_goes(services):
    wide = png(64, 32, (10, 120, 40, 255), pnginfo=_text("Author", "secret-author"))
    out, w, h = to_png(wide)
    im = decode(out).convert("RGBA")
    assert (w, h) == (64, 32) and im.size == (128, 128)
    assert im.getpixel((64, 5))[3] == 0 and im.getpixel((64, 122))[3] == 0      # transparent above and below
    assert im.getpixel((64, 64)) == (10, 120, 40, 255)
    assert b"secret-author" not in out and b"tEXt" not in out and b"iCCP" not in out
    checker = Image.new("RGBA", (16, 16))
    checker.putdata([(255, 255, 255, 255) if (x + y) % 2 else (0, 0, 0, 255) for y in range(16) for x in range(16)])
    b = io.BytesIO()
    checker.save(b, "PNG")
    out, w, h = to_png(b.getvalue())
    im = decode(out)
    assert (w, h) == (16, 16) and im.mode == "P"                            # two colours: written as a palette PNG
    rgba = im.convert("RGBA")
    assert {rgba.getpixel((x, y)) for x in range(8) for y in range(8)} == {(0, 0, 0, 255)}   # 8 x 8 blocks, no smoothing
    assert rgba.getpixel((8, 0)) == (255, 255, 255, 255)


def _text(k, v):
    from PIL import PngImagePlugin
    info = PngImagePlugin.PngInfo()
    info.add_text(k, v)
    return info


@pytest.mark.parametrize("data", [
    b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
    b'<?xml version="1.0"?>\n<svg xmlns="http://www.w3.org/2000/svg"/>',
    b'  \n<!DOCTYPE svg><svg/>',
])
def test_svg_is_refused(services, data):
    with pytest.raises(convert.ConvertError, match="SVG"):
        to_png(data)


@pytest.mark.parametrize("data", [b"GIF89a" + b"\x00" * 10, b"\x89PNG\r\n\x1a\nnonsense", b"<html>hello</html>", os.urandom(200),
                                  b"\x00\x00\x01\x00" + b"\xff" * 30])
def test_damaged_or_unknown_bytes_are_refused(services, data):
    with pytest.raises(convert.ConvertError):
        to_png(data)


def test_jpeg_gif_and_webp_are_read(services):
    for fmt in ("JPEG", "GIF", "WEBP"):
        b = io.BytesIO()
        Image.new("RGB", (40, 40), (200, 100, 0)).save(b, fmt)
        out, w, h = to_png(b.getvalue())
        assert decode(out).size == (128, 128) and (w, h) == (40, 40)


def test_too_large_is_refused_by_the_service_too(services):
    with pytest.raises(convert.ConvertError, match="too large"):
        to_png(png(16, 16) + b"\x00" * convert.ICON_MAX_BYTES)


# ------------------------------------------------------------------------------------ database and API
def owner(sql, args=()):
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else None


@pytest.fixture(scope="module")
def ctx(tmp_path_factory, services):
    if not (OWNER and APP and WORKER):
        pytest.skip("set VDR_OWNER_DSN, VDR_APP_DSN and VDR_WORKER_DSN")
    pytest.importorskip("trustmark")
    from fastapi.testclient import TestClient

    from dataroom.api import create_app
    from dataroom.config import Settings
    from dataroom.mailer import MemoryMailer
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("drop schema if exists vdr cascade")
        for m in MIGRATIONS:
            c.execute(m.read_text())
    owner("insert into org (id, name, domain) values ('00000000-0000-4000-a000-000000000001', 'Surge Private Equity', 'surge.example')")
    owner("insert into account (email, name, org_id, is_staff, role) values ('jim@surge.example', 'Jim Bennett', '00000000-0000-4000-a000-000000000001', true, 'admin')")
    tmp = tmp_path_factory.mktemp("orgicon")
    settings = Settings(APP, os.urandom(32), b"k" * 32, str(tmp / "store"), cookie_secure=False, convert_dir=str(services["spool"]))
    mailer = MemoryMailer()
    app = create_app(settings, mailer)
    yield SimpleNamespace(app=app, mailer=mailer, settings=settings, spool=services["spool"], client=lambda: TestClient(app, headers=HDR))
    app.state.db.close()


def sign_in(ctx, email):
    c = ctx.client()
    c.post("/api/auth/start", json={"email": email})
    code = re.search(r"\b(\d{6})\b", [m for m in ctx.mailer.sent if m[0] == email][-1][2]).group(1)
    assert c.post("/api/auth/verify", json={"email": email, "code": code}).status_code == 200
    return c


def run_icons(ctx, routes, calls=None) -> int:
    """Every queued icon job, with this stand-in for the network and the real document service."""
    from dataroom import worker
    from dataroom.crypto import Master
    calls = [] if calls is None else calls
    w = worker.Context(WORKER, ctx.app.state.store, Master(ctx.settings.master_key), ctx.settings.mark_key, spool=ctx.spool,
                       extra={"icon_get": site(routes, calls)})
    n = 0
    while worker.run_once(WORKER, w.store, w.master, w.mark_key, kinds=("org_icon",), ctx=w):
        n += 1
    return n


def org(domain):
    if domain == "gmail.com":       # a personal address is a firm of its own, with no domain (057, security review 23 Nov)
        return owner("select org_id::text from account where email = 'sam@gmail.com'")[0][0]
    return owner("select id::text from org where domain = %s", (domain,))[0][0]


def icon_row(domain):
    return owner("""select i.outcome, i.png, i.version, i.source, i.source_w, i.source_h, i.error, i.next_at - now(), i.domain
                    from org_icon i where i.org_id = %s::uuid""", (org(domain),))[0]


APPLE = png(180, 180, (0, 70, 160, 255))
EAST = ico([(png(16, 16, (150, 0, 0, 255)), (16, 16)), (png(32, 32, (190, 20, 20, 255)), (32, 32))])


@needs_db
def test_setup_a_new_firm_queues_its_icon(ctx):
    jim = S["jim"] = sign_in(ctx, "jim@surge.example")
    for room, people in (("A", ["jane@northgate.com", "sam@gmail.com"]), ("B", ["bob@eastbank.com"])):
        rid = S[room] = jim.post("/api/rooms", json={"name": f"Project {room}", "kind": "deal"}).json()["id"]
        g = jim.post(f"/api/rooms/{rid}/groups", json={"name": "Lenders", "days": 30, "requires_terms": False}).json()["id"]
        for email in people:
            assert jim.post(f"/api/groups/{g}/members", json={"email": email}).status_code == 200
    assert jim.post("/api/team", json={"email": "sid@surge.example", "name": "Sid Scoped", "role": "member", "all_rooms": False,
                                       "rooms": [S["A"]]}).status_code == 200
    for k in ("jane@northgate.com", "bob@eastbank.com", "sid@surge.example"):
        S[k.split("@")[0]] = sign_in(ctx, k)
    queued = owner("select payload->>'org', priority from job where kind = 'org_icon' and status = 'queued'")
    assert {o for o, _ in queued} == {org(d) for d in ("surge.example", "northgate.com", "gmail.com", "eastbank.com")}
    assert len(queued) == 4                                                 # one each


@needs_db
def test_the_worker_fetches_and_keeps_only_a_128_png(ctx):
    calls = []
    routes = {"https://northgate.com/": (200, b'<html><head><link rel="apple-touch-icon" href="/apple-touch-icon.png"></head>'),
              "https://northgate.com/apple-touch-icon.png": (200, APPLE),
              "https://eastbank.com/": (200, b"<html></html>"), "https://eastbank.com/favicon.ico": (200, EAST)}
    assert run_icons(ctx, routes, calls) == 4
    assert not any("gmail" in u or "surge.example" in u for u in calls)    # skipped firms: no request at all
    outcome, data, version, source, sw, sh, err, wait, _ = icon_row("northgate.com")
    assert (outcome, source, sw, sh, err) == ("ok", "https://northgate.com/apple-touch-icon.png", 180, 180, None)
    assert decode(bytes(data)).size == (128, 128) and bytes(data) != APPLE and len(version) == 12
    assert 29.9 < wait.total_seconds() / 86400 < 30.1                      # next try in 30 days
    outcome, data, _, source, sw, sh, err, *_ = icon_row("eastbank.com")
    assert (outcome, source, sw, sh) == ("ok", "https://eastbank.com/favicon.ico", 32, 32)     # largest frame of the .ico
    assert decode(bytes(data)).convert("RGBA").getpixel((64, 64)) == (190, 20, 20, 255)
    assert err is None
    assert icon_row("gmail.com")[0::6][:2] == ("none", "No domain")           # sam's own firm (057)
    assert icon_row("surge.example")[0::6][:2] == ("none", "Test or reserved domain")
    assert owner("select count(*) from job where kind = 'org_icon' and status <> 'done'") == [(0,)]


def get_icon(client, oid, **kw):
    return client.get(f"/api/orgs/{oid}/icon", **kw)


@needs_db
def test_the_endpoint_serves_it_with_its_headers(ctx):
    jane, nid = S["jane"], org("northgate.com")
    r = get_icon(jane, nid)
    version = icon_row("northgate.com")[2]
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    assert r.headers["cache-control"] == "private, max-age=86400, stale-while-revalidate=604800"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["content-security-policy"] == "default-src 'none'"
    assert r.headers["etag"] == f'"{version}"'
    assert decode(r.content).size == (128, 128)
    again = get_icon(jane, nid, headers={"If-None-Match": f'"{version}"'})
    assert again.status_code == 304 and again.content == b"" and again.headers["etag"] == f'"{version}"'
    assert get_icon(jane, nid, headers={"If-None-Match": '"0123456789ab"'}).status_code == 200
    pinned = get_icon(jane, nid, params={"v": version})
    assert pinned.status_code == 200 and pinned.headers["cache-control"] == "private, max-age=31536000, immutable"
    stale = get_icon(jane, nid, params={"v": "0123456789ab"})
    assert stale.headers["cache-control"] == "private, max-age=86400, stale-while-revalidate=604800"
    for bad in ("not-a-uuid", "00000000-0000-4000-a000-00000000dead", org("gmail.com")):    # bad id, no such firm, no icon
        r = get_icon(S["jim"], bad)
        assert r.status_code == 404 and r.headers["cache-control"] == "private, max-age=3600", bad
    assert ctx.client().get(f"/api/orgs/{nid}/icon").status_code == 401   # not signed in


@needs_db
def test_rls_outside_people_see_their_own_firm_and_staff_their_rooms(ctx):
    nid, eid = org("northgate.com"), org("eastbank.com")
    expect = {"jane": {nid: 200, eid: 404}, "bob": {nid: 404, eid: 200},
              "jim": {nid: 200, eid: 200}, "sid": {nid: 200, eid: 404}}     # Sid works in room A only
    for who, want in expect.items():
        for oid, code in want.items():
            r = get_icon(S[who], oid)
            assert r.status_code == code, (who, oid)
            if code == 404:
                assert r.headers["cache-control"] == "private, max-age=3600" and r.content.startswith(b"{")
    jane_id = owner("select id::text from account where email = 'jane@northgate.com'")[0][0]
    with psycopg.connect(APP) as c:                                         # and in the database itself
        c.execute("set search_path = vdr, public")
        c.execute("select set_config('vdr.account_id', %s, false)", (jane_id,))
        assert c.execute("select org_id::text from org_icon").fetchall() == [(nid,)]
        c.execute("select set_config('vdr.account_id', '', false)")
        assert c.execute("select count(*) from org_icon").fetchone()[0] == 0   # nobody signed in: nothing
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("update org_icon set png = null")


@needs_db
def test_versions_for_many_firms_in_one_call(ctx):
    nid, eid, gid = org("northgate.com"), org("eastbank.com"), org("gmail.com")
    r = S["jane"].get("/api/orgs/icons", params={"ids": f"{nid},{eid},{gid}"})
    assert r.status_code == 200 and r.headers["cache-control"] == "private, max-age=300"
    assert r.json() == {nid: icon_row("northgate.com")[2], eid: None, gid: None}     # Eastbank is not hers to see
    assert S["jim"].get("/api/orgs/icons", params={"ids": f"{nid},{eid}"}).json() == {nid: icon_row("northgate.com")[2],
                                                                                    eid: icon_row("eastbank.com")[2]}
    assert S["jim"].get("/api/orgs/icons").json() == {}
    many = ",".join(f"00000000-0000-4000-a000-{i:012d}" for i in range(101))
    assert S["jim"].get("/api/orgs/icons", params={"ids": many}).status_code == 400
    assert S["jim"].get("/api/orgs/icons", params={"ids": "x,y"}).status_code == 400
    assert ctx.client().get("/api/orgs/icons", params={"ids": nid}).status_code == 401


@needs_db
def test_a_domain_change_hides_the_old_icon_and_fetches_again(ctx):
    nid, old = org("northgate.com"), icon_row("northgate.com")[2]
    owner("update org set domain = 'northgate-capital.com' where id = %s", (nid,))
    assert owner("select count(*) from job where kind = 'org_icon' and status = 'queued' and payload->>'org' = %s", (nid,)) == [(1,)]
    assert get_icon(S["jane"], nid).status_code == 404                     # never the old firm's icon under the new name
    assert S["jane"].get("/api/orgs/icons", params={"ids": nid}).json() == {nid: None}
    calls = []
    run_icons(ctx, {"https://northgate-capital.com/": (200, b"<html></html>"),
                    "https://northgate-capital.com/favicon.ico": (200, png(64, 64, (0, 140, 70, 255)))}, calls)
    assert calls[0] == "https://northgate-capital.com/"
    r = get_icon(S["jane"], nid)
    assert r.status_code == 200 and r.headers["etag"] != f'"{old}"'
    assert decode(r.content).convert("RGBA").getpixel((64, 64)) == (0, 140, 70, 255)


@needs_db
def test_refresh_after_30_days_and_a_failure_keeps_the_icon(ctx):
    nid = org("northgate-capital.com")
    due = lambda: {r[0] for r in owner("select org_id::text from org_icon_due(100)")}       # noqa: E731
    assert nid not in due()                                                 # fetched just now
    owner("update org_icon set next_at = now() - interval '1 second' where org_id = %s", (nid,))
    assert nid in due()
    from dataroom import orgicon as oi
    with psycopg.connect(WORKER, autocommit=True) as c:                     # as the worker's chores do
        c.execute("set search_path = vdr, public")
        assert oi.queue_due(c) >= 1
    assert nid not in due()                                                 # queued once, not again
    before = icon_row("northgate-capital.com")
    run_icons(ctx, {"https://northgate-capital.com/": Unreachable("northgate-capital.com: TimeoutError"),
                    "https://northgate-capital.com/favicon.ico": Unreachable("northgate-capital.com: TimeoutError")})
    outcome, data, version, *_, err, wait, _ = icon_row("northgate-capital.com")
    assert (outcome, bytes(data), version) == ("ok", bytes(before[1]), before[2])     # still served
    assert "TimeoutError" in err and 0.9 < wait.total_seconds() / 86400 < 1.1          # tried again in a day
    assert get_icon(S["jane"], nid).status_code == 200


@needs_db
def test_small_sources_are_kept_with_their_size_and_no_domain_is_none(ctx):
    eid = org("eastbank.com")
    owner("update org set domain = 'tiny-firm.com' where id = %s", (eid,))
    run_icons(ctx, {"https://tiny-firm.com/": (200, b"<html></html>"),
                    "https://tiny-firm.com/favicon.ico": (200, ico([(png(16, 16, (9, 9, 9, 255)), (16, 16))]))})
    outcome, _, _, _, sw, sh, err, *_ = icon_row("tiny-firm.com")
    assert (outcome, sw, sh, err) == ("ok", 16, 16, "Source is only 16 x 16 px")
    assert get_icon(S["bob"], eid).status_code == 200
    owner("update org set domain = null where id = %s", (eid,))
    run_icons(ctx, {})
    assert owner("select outcome, error, png is null from org_icon where org_id = %s", (eid,)) == [("none", "No domain", True)]
    assert get_icon(S["bob"], eid).status_code == 404
    owner("update org set domain = 'gone-firm.com' where id = %s", (eid,))
    run_icons(ctx, {"https://gone-firm.com/": (404, b""), "https://gone-firm.com/favicon.ico": (200, b"<svg/>")})
    assert owner("select outcome, error like 'No icon found.%%SVG%%' from org_icon where org_id = %s", (eid,)) == [("none", True)]
