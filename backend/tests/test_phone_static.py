"""The phone shell's static files (docs/PHONE.md section 14): the service worker, the web app manifest
and the icons are served from the built frontend with the headers they need, and nothing about them
loosens the rules for anything else. The worker itself (frontend/public/sw.js) only ever touches the
built files and the page: never /api.
"""
import gzip
import os
import re
from pathlib import Path

import pytest

from fastapi.testclient import TestClient

from dataroom.api import create_app
from dataroom.config import Settings
from dataroom.mailer import MemoryMailer

APP = os.environ.get("VDR_APP_DSN")
pytestmark = pytest.mark.skipif(not APP, reason="set VDR_APP_DSN")
SW = Path(__file__).parents[2] / "frontend" / "public" / "sw.js"
MANIFEST = Path(__file__).parents[2] / "frontend" / "public" / "manifest.webmanifest"
PAGE = """<!doctype html><html><head><script>document.documentElement.dataset.theme=""</script>
<link rel="manifest" href="/manifest.webmanifest" /></head><body><div id="root"></div></body></html>"""


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    web = tmp_path_factory.mktemp("web")
    (web / "index.html").write_text(PAGE)
    (web / "sw.js").write_text(SW.read_text().replace("__VDR_BUILD__", "test123"))
    (web / "manifest.webmanifest").write_text(MANIFEST.read_text())
    (web / "assets").mkdir()
    (web / "assets" / "index-abc123.js").write_text("console.log(1)")
    (web / "icons").mkdir()
    (web / "icons" / "icon-192.png").write_bytes((Path(__file__).parents[2] / "frontend" / "public" / "icons" / "icon-192.png").read_bytes())
    # the deploy leaves a gzip copy beside each text file (scripts/deploy.sh)
    for f in ("sw.js", "manifest.webmanifest"):
        (web / (f + ".gz")).write_bytes(gzip.compress((web / f).read_bytes()))
    settings = Settings(APP, os.urandom(32), b"k" * 32, str(tmp_path_factory.mktemp("store")), cookie_secure=False, frontend_dir=str(web))
    app = create_app(settings, MemoryMailer())
    yield TestClient(app)
    app.state.db.close()


def test_the_service_worker_is_a_script_checked_on_every_visit(client):
    for enc in ("identity", "gzip"):
        r = client.get("/sw.js", headers={"accept-encoding": enc})
        assert r.status_code == 200
        assert re.match(r"(text|application)/javascript", r.headers["content-type"])
        assert r.headers["cache-control"] == "no-cache"          # a new deploy reaches browsers at once
        assert "default-src 'self'" in r.headers["content-security-policy"]
        assert 'VERSION = "test123"' in r.text


def test_the_manifest_has_its_own_type_and_is_checked_on_every_visit(client):
    for enc in ("identity", "gzip"):
        r = client.get("/manifest.webmanifest", headers={"accept-encoding": enc})
        assert r.status_code == 200 and r.headers["content-type"].startswith("application/manifest+json")
        assert r.headers["cache-control"] == "no-cache"
        m = r.json()
        assert m["display"] == "standalone" and m["short_name"] == "Data Room" and m["name"] == "Surge Data Room"
        assert {i["purpose"] for i in m["icons"]} == {"any", "maskable"}
        assert {i["sizes"] for i in m["icons"]} == {"192x192", "512x512"}


def test_icons_are_images_and_built_files_stay_immutable(client):
    r = client.get("/icons/icon-192.png")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png" and r.content[:8] == b"\x89PNG\r\n\x1a\n"
    assert client.get("/assets/index-abc123.js").headers["cache-control"] == "public, max-age=31536000, immutable"


def test_the_page_policy_still_allows_only_its_own_inline_script(client):
    csp = client.get("/").headers["content-security-policy"]
    assert csp.count("'sha256-") == 1 and "'unsafe-inline'" not in csp.split("script-src")[1].split(";")[0]
    assert "frame-ancestors 'none'" in csp


def test_data_is_still_never_stored(client):
    r = client.get("/api/rooms")
    assert r.status_code == 401 and r.headers["cache-control"] == "no-store"


def test_the_worker_only_touches_built_files_and_the_page():
    """The worker never caches data: it answers only built files and the page; everything else, /api
    first, goes to the network untouched. Checked on the source, since it runs in the browser."""
    src = SW.read_text()
    code = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    assert "/api" not in code and "/office" not in code and "/wopi" not in code
    handled = re.findall(r'pathname(?:\.startsWith\(|\s*===\s*)"([^"]+)"', code)
    assert sorted(set(handled)) == ["/", "/assets/", "/fonts/", "/index.html"]
    assert 'req.method !== "GET"' in code                          # never a POST or PATCH
    assert "const KILL = false;" in code                           # the kill switch exists and is off
    assert "skipWaiting" in code and "caches.delete" in code       # a new version takes over and clears old caches
