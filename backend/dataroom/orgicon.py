"""Each firm's own website icon, shown wherever firms appear (migration 028).

Who does what:

    worker    fetches from https://<domain> only (this file): from the home page's first 256 KB, its
              <link rel="apple-touch-icon">, "icon" and "shortcut icon" links and the icons of its web
              app manifest (<link rel="manifest">, JSON, at most 64 KB), the largest first; then
              /favicon.ico (its largest frame). Never
              through a third-party favicon service (Google's s2, DuckDuckGo and the like would learn
              which firms are in our deals). Network work never happens in the API request, and the
              document service has no network at all.
    document  decodes what came back (a stranger's bytes: ICO, PNG, JPEG, GIF or WebP; never SVG) in a
    service   capped child and gives back a 128 x 128 PNG of its pixels only (convert.icon_to_png),
              crisp at 2x for 32 px tiles, with the size of the frame it came from. Only that PNG is
              kept, in org_icon; never the bytes the website sent. A source under 32 px is kept too,
              and its size recorded (source_w, source_h).
    API       GET /api/orgs/{id}/icon serves it as the caller, so the org table's own rules decide
              who sees which firm's icon (staff_sees_org, own_org). Each icon has a version (the
              first 12 hex digits of its sha256): ETag, If-None-Match gives 304, and ?v=<version>
              matching the current icon is cached for a year. GET /api/orgs/icons?ids=a,b,c gives
              up to 100 firms' versions in one call, so the page can ask for each icon with ?v=.

What a fetch may do: https only, port 443, at most 3 redirects, every address (redirects and icon links
too) on the firm's own domain, a subdomain of it, or its www; every name resolved here and refused if
any address it resolves to is private, loopback, link-local or otherwise not public, then connected to
by that checked address (so a second lookup cannot point it elsewhere); 5 s per request; 256 KB of the
home page read, an icon over 512 KB refused. Personal email domains (gmail.com and the like) and test
names (*.example, *.test, *.invalid, localhost) are never fetched: outcome none, no request.

When: the org table's trigger queues a job when a firm is added or its domain changes; the worker's
minute chores queue up to DUE_PER_MINUTE firms that are due (never fetched, fetched for another domain,
30 days after ok or none, a day after a failure). `python -m dataroom.worker icons` queues every firm
that is due at once (the one-off backfill). VDR_ICONS=0 switches fetching off (tests set it).
"""
from __future__ import annotations

import concurrent.futures
import http.client
import ipaddress
import os
import re
import socket
import ssl
import tempfile
import threading
import time
import zlib
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote, urljoin, urlsplit

from starlette.requests import Request      # at module level: the route's annotations are read from here

TIMEOUT = 5.0                 # seconds for each request: name lookup, then connect and read together
HOME_CAP = 256 * 1024         # of the home page, only this much is read for <link> tags
MANIFEST_CAP = 64 * 1024      # a web app manifest larger than this is refused
ICON_CAP = 512 * 1024         # an icon larger than this is refused
MAX_REDIRECTS = 3
MAX_TRIES = 4                 # icon addresses fetched per firm, /favicon.ico included (a manifest is one more)
SMALL = 32                    # a source smaller than this a side is kept, and its size recorded
REFRESH_DAYS = 30             # an icon (or "none") is fetched again after this long
RETRY_DAYS = 1                # a failed fetch (the site did not answer) is tried again after this long
DUE_PER_MINUTE = 20           # firms the worker's chores queue each minute
USER_AGENT = "Mozilla/5.0 (compatible; icon-fetch/1.0)"      # says nothing about who is asking

# Anyone can have an address at these, so they say nothing about a firm. api.FREE_MAIL plus a few.
PERSONAL = frozenset({
    "gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "msn.com", "yahoo.com", "ymail.com", "rocketmail.com",
    "icloud.com", "me.com", "mac.com", "aol.com", "proton.me", "protonmail.com", "protonmail.ch", "pm.me", "gmx.com", "gmx.net",
    "gmx.de", "web.de", "mail.com", "zoho.com", "yandex.com", "yandex.ru", "qq.com", "163.com", "126.com", "hey.com", "fastmail.com",
    "tutanota.com", "rediffmail.com", "hotmail.co.uk", "outlook.co.uk", "live.co.uk", "yahoo.co.uk", "yahoo.co.in", "yahoo.ca",
    "btinternet.com", "comcast.net", "verizon.net", "att.net", "sbcglobal.net", "bellsouth.net", "cox.net", "mail.ru", "t-online.de",
    "orange.fr", "free.fr", "libero.it", "naver.com",
})
# Names that are never a real firm's website (RFC 2606, RFC 6761, and private-network habits).
RESERVED_TLDS = frozenset({"example", "test", "invalid", "localhost", "local", "internal", "arpa", "onion", "lan", "home", "corp", "intranet"})
RESERVED_NAMES = frozenset({"example.com", "example.net", "example.org"})
DOMAIN_RE = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*\.[a-z][a-z0-9-]*[a-z0-9]$")
UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


class Refused(Exception):
    """A request we will not make, or an answer we will not take (wrong host, private address, too big)."""


class Unreachable(Exception):
    """The site did not answer properly (no such name, timeout, TLS error). Tried again later."""


def skip_reason(domain: str | None) -> str | None:
    """Why this firm's domain is never fetched, or None when it may be."""
    d = (domain or "").strip().lower().rstrip(".")
    if not d:
        return "No domain"
    if d == "localhost" or d.rsplit(".", 1)[-1] in RESERVED_TLDS or d in RESERVED_NAMES:
        return "Test or reserved domain"
    if not DOMAIN_RE.match(d) or len(d) > 253:
        return "Not a website domain"
    if d in PERSONAL:
        return "Personal email domain"
    return None


def enabled() -> bool:
    return os.environ.get("VDR_ICONS", "1") != "0"


# ------------------------------------------------------------------------------------ the network
def allowed_host(host: str | None, domain: str) -> bool:
    """The firm's own domain, a subdomain of it, or its www (and the bare name when the domain is a www one)."""
    h = (host or "").lower().rstrip(".")
    base = domain.lower().rstrip(".")
    base = base[4:] if base.startswith("www.") else base
    return h == base or h.endswith("." + base)


def check_url(url: str, domain: str) -> tuple[str, str]:
    """(host, path and query) of an address we may fetch for this domain; Refused otherwise."""
    try:
        u = urlsplit(url)
        port = u.port
    except ValueError:
        raise Refused("Not a valid address") from None
    if u.scheme.lower() != "https":
        raise Refused(f"Not https: {u.scheme or 'no scheme'}")
    if u.username is not None or u.password is not None:
        raise Refused("Address with a user name")
    if port not in (None, 443):
        raise Refused("Port other than 443")
    if not allowed_host(u.hostname, domain):
        raise Refused(f"Not on {domain}: {u.hostname}")
    path = quote(u.path or "/", safe="/%:@!$&'()*+,;=-._~")
    if u.query:
        path += "?" + quote(u.query, safe="/%:@!$&'()*+,;=-._~?")
    return u.hostname.lower().rstrip("."), path


def public_ip(addr: str) -> bool:
    """True only for an address on the public internet."""
    try:
        ip = ipaddress.ip_address(addr.split("%", 1)[0])
    except ValueError:
        return False
    if ip.version == 6:
        if ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        elif ip.sixtofour is not None or ip.teredo is not None:
            return False                  # tunnels carry an IPv4 address inside; not worth reasoning about
    return ip.is_global and not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast
                                 or ip.is_reserved or ip.is_unspecified)


def resolve(host: str, timeout: float = TIMEOUT) -> list[str]:
    """Every address the name resolves to, with a time limit (getaddrinfo has none of its own)."""
    ex = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    try:
        infos = ex.submit(socket.getaddrinfo, host, 443, 0, socket.SOCK_STREAM).result(timeout=timeout)
    except concurrent.futures.TimeoutError:
        raise Unreachable(f"{host}: name lookup took too long") from None
    except OSError as e:
        raise Unreachable(f"{host}: no such name ({e.__class__.__name__})") from None
    finally:
        ex.shutdown(wait=False)
    return list(dict.fromkeys(i[4][0] for i in infos))


class _Pinned(http.client.HTTPSConnection):
    """HTTPS to one already-checked address, with the certificate checked against the host name."""

    def __init__(self, host: str, ip: str, timeout: float):
        super().__init__(host, 443, timeout=timeout, context=ssl.create_default_context())
        self._ip, self._raw, self._cut = ip, None, False

    def connect(self):
        sock = socket.create_connection((self._ip, 443), self.timeout)
        self._raw = sock
        if self._cut:
            sock.close()
            raise TimeoutError("cut off")
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)

    def cut(self):
        """Called by the watchdog at the deadline: a read blocked on a site that trickles bytes (each one
        inside the socket's own timeout) wakes up with an error."""
        self._cut = True
        try:
            if self._raw is not None:
                self._raw.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


@dataclass
class Resp:
    status: int
    headers: dict
    body: bytes
    url: str


def http_get(url: str, cap: int, truncate: bool, domain: str, resolver=resolve) -> Resp:
    """One GET, no redirects followed (follow() does that, checking each). truncate: keep the first
    `cap` bytes (the home page); otherwise anything longer is refused (an icon)."""
    host, path = check_url(url, domain)
    ips = resolver(host)
    if not ips:
        raise Unreachable(f"{host}: no address")
    if not all(public_ip(ip) for ip in ips):
        raise Refused(f"{host} resolves to a private or local address")
    deadline = time.monotonic() + TIMEOUT
    conn = _Pinned(host, ips[0], TIMEOUT)
    watchdog = threading.Timer(TIMEOUT, getattr(conn, "cut", lambda: None))   # the whole request, headers included
    watchdog.daemon = True
    watchdog.start()
    try:
        conn.request("GET", path, headers={"User-Agent": USER_AGENT, "Accept-Encoding": "gzip, identity",
                                           "Accept": "text/html,image/*;q=0.9,*/*;q=0.5"})
        r = conn.getresponse()
        headers = {k.lower(): v for k, v in r.getheaders()}
        if r.status != 200:
            return Resp(r.status, headers, b"", url)
        size = headers.get("content-length", "")
        if not truncate and size.isdigit() and int(size) > cap:
            raise Refused(f"Larger than {cap // 1024} KB")
        return Resp(200, headers, _read(r, cap, truncate, deadline, headers.get("content-encoding", "")), url)
    except (OSError, http.client.HTTPException) as e:
        raise Unreachable(f"{host}: {'Too slow' if time.monotonic() >= deadline else e.__class__.__name__}") from None
    finally:
        watchdog.cancel()
        conn.close()


def _read(r, cap: int, truncate: bool, deadline: float, encoding: str) -> bytes:
    enc = encoding.strip().lower()
    if enc in ("gzip", "x-gzip"):
        dec = zlib.decompressobj(16 + zlib.MAX_WBITS)
    elif enc == "deflate":
        dec = zlib.decompressobj()
    elif enc in ("", "identity"):
        dec = None
    else:
        raise Refused(f"Sent in an encoding not read here ({enc[:20]})")
    out, raw = bytearray(), 0
    read = getattr(r, "read1", r.read)       # read1: whatever has arrived, so the deadline is checked often
    while True:
        if time.monotonic() > deadline:
            raise Unreachable("Too slow")
        chunk = read(16384)
        if not chunk:
            break
        raw += len(chunk)
        out += dec.decompress(chunk, cap + 1 - len(out)) if dec else chunk
        if len(out) > cap or raw > cap:
            if truncate:
                return bytes(out[:cap])
            raise Refused(f"Larger than {cap // 1024} KB")
    return bytes(out)


def follow(url: str, cap: int, truncate: bool, domain: str, get) -> Resp:
    """GET, following at most MAX_REDIRECTS redirects, each checked like the first address."""
    for hop in range(MAX_REDIRECTS + 1):
        check_url(url, domain)
        r = get(url, cap, truncate, domain)
        loc = (r.headers.get("location") or "").strip()
        if 300 <= r.status < 400 and loc:
            if hop == MAX_REDIRECTS:
                raise Refused("Too many redirects")
            url = urljoin(url, loc)
            continue
        return r
    raise Refused("Too many redirects")         # not reached


# ------------------------------------------------------------------------------- the home page
class _Links(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links: list[dict] = []
        self.base: str | None = None
        self.manifest: str | None = None

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "base" and self.base is None and a.get("href"):
            self.base = a["href"].strip()
        elif tag == "link" and a.get("href"):
            rel = set(a.get("rel", "").lower().split())
            if rel & {"icon", "apple-touch-icon", "apple-touch-icon-precomposed"} and "mask-icon" not in rel:
                self.links.append({**a, "rel": rel})
            elif "manifest" in rel and self.manifest is None:
                self.manifest = a["href"].strip()

    handle_startendtag = handle_starttag


def _size(sizes: str, default: int) -> int:
    """The largest side a `sizes` attribute names ("16x16 32x32", "any"), or the default."""
    best = 0
    for s in (sizes or "").lower().split():
        m = re.match(r"^(\d{1,4})x(\d{1,4})$", s)
        if m:
            best = max(best, min(int(m.group(1)), int(m.group(2))))
    return best or default


def _svg(href: str, typ: str) -> bool:
    return (typ or "").lower().startswith("image/svg") or href.lower().split("?")[0].split("#")[0].endswith(".svg")


def page_icons(html: bytes, page_url: str, domain: str) -> tuple[list[tuple[int, str]], str | None]:
    """The page's icon addresses we may fetch, as (size it says, address), and its manifest's address.
    SVG ones are left out (never read), and so is anything off the firm's domain. An apple-touch-icon
    without sizes is usually 180 px, a plain icon without sizes 32 (an .ico may hold more)."""
    p = _Links()
    try:
        p.feed(html.decode("utf-8", "replace"))
        p.close()
    except Exception:  # noqa: BLE001 - a broken page gives whatever links were read before it broke
        pass
    base = page_url
    if p.base:
        b = urljoin(page_url, p.base)
        try:
            check_url(b, domain)
            base = b
        except Refused:
            pass
    found = []
    for link in p.links:
        href = link["href"].strip()
        if _svg(href, link.get("type", "")):
            continue
        url = urljoin(base, href)
        try:
            check_url(url, domain)
        except Refused:
            continue
        touch = bool(link["rel"] & {"apple-touch-icon", "apple-touch-icon-precomposed"})
        found.append((_size(link.get("sizes", ""), 180 if touch else 32), url))
    manifest = None
    if p.manifest:
        try:
            check_url(urljoin(base, p.manifest), domain)
            manifest = urljoin(base, p.manifest)
        except Refused:
            pass
    return found, manifest


def manifest_icons(body: bytes, manifest_url: str, domain: str) -> list[tuple[int, str]]:
    """A web app manifest's icons we may fetch, as (size, address). Maskable-only icons are padded for
    a phone's home screen, so they count as half their size."""
    import json
    try:
        got = json.loads(body.decode("utf-8-sig"))
    except (ValueError, UnicodeDecodeError):
        return []
    icons = got.get("icons") if isinstance(got, dict) else None
    out = []
    for icon in (icons if isinstance(icons, list) else [])[:50]:
        if not isinstance(icon, dict) or not isinstance(icon.get("src"), str):
            continue
        typ = icon.get("type") if isinstance(icon.get("type"), str) else ""
        if _svg(icon["src"], typ):
            continue
        url = urljoin(manifest_url, icon["src"].strip())
        try:
            check_url(url, domain)
        except Refused:
            continue
        size = _size(icon.get("sizes") if isinstance(icon.get("sizes"), str) else "", 0)
        purpose = (icon.get("purpose") if isinstance(icon.get("purpose"), str) else "any").split()
        out.append((size // 2 if "any" not in purpose else size, url))
    return out


def ranked(found: list[tuple[int, str]]) -> list[str]:
    """Largest first (Ram, 13 Nov: highest quality the site offers); ties keep page order."""
    order = sorted(enumerate(found), key=lambda t: (-t[1][0], t[0]))
    return list(dict.fromkeys(u for _, (_, u) in order))


def icon_links(html: bytes, page_url: str, domain: str) -> list[str]:
    """The page's own icon links, largest first (the manifest is not fetched here)."""
    return ranked(page_icons(html, page_url, domain)[0])


@dataclass
class Tries:
    """What happened on the way: whether anything answered for sure, and the last thing that went wrong."""
    answered: bool = False
    notes: list[str] = field(default_factory=list)


def candidates(domain: str, get, tries: Tries):
    """Each icon the firm's site gives, best first, as (bytes, address)."""
    start = f"https://{domain}/"
    found, base, manifest = [], start, None
    try:
        home = follow(start, HOME_CAP, True, domain, get)
        tries.answered = True
        if home.status == 200:
            base = home.url
            found, manifest = page_icons(home.body, home.url, domain)
        else:
            tries.notes.append(f"Home page: HTTP {home.status}")
    except Refused as e:
        tries.answered = True
        tries.notes.append(f"Home page: {e}")
    except Unreachable as e:
        tries.notes.append(f"Home page: {e}")
    if manifest:
        try:
            m = follow(manifest, MANIFEST_CAP, False, domain, get)
            if m.status == 200:
                found += manifest_icons(m.body, m.url, domain)
        except (Refused, Unreachable) as e:
            tries.notes.append(f"{manifest}: {e}")
    links = ranked(found)
    tried: list[str] = []
    for url in dict.fromkeys([*links, urljoin(base, "/favicon.ico"), start + "favicon.ico"]):
        if len(tried) >= MAX_TRIES:
            break
        tried.append(url)
        try:
            r = follow(url, ICON_CAP, False, domain, get)
        except Refused as e:
            tries.answered = True
            tries.notes.append(f"{url}: {e}")
            continue
        except Unreachable as e:
            tries.notes.append(f"{url}: {e}")
            continue
        tries.answered = True
        if r.status == 200 and r.body:
            yield r.body, r.url
        else:
            tries.notes.append(f"{url}: HTTP {r.status}")


# ------------------------------------------------------------------------------------ the job
def record(c, org_id: str, domain: str | None, outcome: str, png: bytes | None = None, source: str | None = None,
           error: str | None = None, size: tuple[int, int] | None = None) -> None:
    """Keep the outcome. A failure (the site did not answer) never throws away an icon already kept for
    the same domain; it only brings the next try forward to a day from now."""
    days = RETRY_DAYS if outcome == "failed" else REFRESH_DAYS
    keep = "excluded.outcome = 'failed' and org_icon.outcome = 'ok' and org_icon.domain = excluded.domain"
    c.execute(f"""insert into org_icon (org_id, domain, outcome, png, source, source_w, source_h, error, fetched_at, next_at)
                 values (%(o)s, %(d)s, %(out)s, %(png)s, %(src)s, %(w)s, %(h)s, %(err)s, now(), now() + make_interval(days => %(days)s))
                 on conflict (org_id) do update set
                   domain = excluded.domain, fetched_at = now(), next_at = excluded.next_at, error = excluded.error,
                   outcome = case when {keep} then org_icon.outcome else excluded.outcome end,
                   png = case when {keep} then org_icon.png else excluded.png end,
                   source = case when {keep} then org_icon.source else excluded.source end,
                   source_w = case when {keep} then org_icon.source_w else excluded.source_w end,
                   source_h = case when {keep} then org_icon.source_h else excluded.source_h end""",
              {"o": org_id, "d": domain, "out": outcome, "png": png, "src": (source or "")[:500] or None,
               "w": size[0] if size else None, "h": size[1] if size else None,
               "err": (error or "")[:300] or None, "days": days})


def run_job(c, ctx, org_id: str) -> str | None:
    """Fetch one firm's icon and keep the outcome. Returns the outcome, or None when nothing was done
    (the firm is gone, or fetching is switched off). `ctx.extra` may hold a test's doubles:
    "icon_get" for the network (http_get's signature), "icon_png" for the document service
    (convert.icon_png's: (data, workdir) -> (png, width, height))."""
    from . import convert
    if not UUID_RE.match(str(org_id)):
        return None
    row = c.execute("select domain from org where id = %s", (org_id,)).fetchone()
    if row is None:
        return None
    # kept against the org's domain exactly as it is stored, so the read rule's i.domain = o.domain holds
    stored, domain = row[0], (row[0] or "").strip().lower().rstrip(".") or None
    why = skip_reason(domain)
    if why:
        record(c, org_id, stored, "none", error=why)
        return "none"
    get = ctx.extra.get("icon_get") or (http_get if enabled() else None)
    if get is None:
        return None
    to_png = ctx.extra.get("icon_png")
    if to_png is None:
        try:
            convert._alive_or_raise(ctx.spool or convert.SPOOL)       # no point fetching what cannot be read
        except convert.ServiceDown:
            record(c, org_id, stored, "failed", error="The document service was not running")
            return "failed"
        to_png = lambda data, work: convert.icon_png(data, work, ctx.spool)      # noqa: E731
    tries = Tries()
    with tempfile.TemporaryDirectory(prefix="vdr-icon-") as tmp:
        for n, (data, url) in enumerate(candidates(domain, get, tries)):
            work = Path(tmp) / str(n)
            work.mkdir()
            try:
                png, w, h = to_png(data, work)
            except convert.ServiceDown:
                record(c, org_id, stored, "failed", error="The document service was not running")
                return "failed"
            except convert.ConvertError as e:
                tries.notes.append(f"{url}: {e}")
                continue
            small = f"Source is only {w} x {h} px" if max(w, h) < SMALL else None
            record(c, org_id, stored, "ok", png=png, source=url, size=(w, h), error=small)
            return "ok"
    last = tries.notes[-1] if tries.notes else "No icon found"
    outcome = "none" if tries.answered else "failed"
    record(c, org_id, stored, outcome, error=("No icon found. " if outcome == "none" else "") + last)
    return outcome


def queue_due(c, n: int = DUE_PER_MINUTE, priority: int | None = None) -> int:
    """Queue a fetch for up to n firms that are due (see org_icon_due in 028). Returns how many."""
    from psycopg.types.json import Jsonb

    from .jobs import BACKFILL
    due = [r[0] for r in c.execute("select org_id from org_icon_due(%s)", (n,)).fetchall()]
    for oid in due:
        c.execute("insert into job (kind, payload, priority) values ('org_icon', %s, %s)",
                  (Jsonb({"org": str(oid)}), BACKFILL if priority is None else priority))
    return len(due)


# ------------------------------------------------------------------------------------ the API
MISS_CACHE = "private, max-age=3600"
ICON_CACHE = "private, max-age=86400, stale-while-revalidate=604800"
PINNED_CACHE = "private, max-age=31536000, immutable"      # ?v= names this exact icon: it never changes
LIST_CACHE = "private, max-age=300"
MAX_IDS = 100
PATH_RE = re.compile(r"^/api/orgs/(icons|[^/]+/icon)$")    # api.py's guard keeps these routes' own caching and policy
_ICON_SQL = """select o.id::text as id, i.png, i.version from org o
               join org_icon i on i.org_id = o.id and i.domain = o.domain and i.outcome = 'ok'"""


def _etags(header: str | None) -> set[str]:
    return {t.strip().removeprefix("W/").strip('"') for t in (header or "").split(",") if t.strip()}


def register(app, db, user) -> None:
    from fastapi import Depends, HTTPException
    from fastapi.responses import JSONResponse, Response

    def miss():
        return JSONResponse({"detail": "Not found"}, status_code=404, headers={"Cache-Control": MISS_CACHE})

    @app.get("/api/orgs/icons")
    def org_icons(ids: str = "", uid: str = Depends(user)):
        """Up to 100 firms' icon versions in one call: {id: version or null}. Null when the firm has no
        icon or the caller may not see it (read as the caller, like the icon itself)."""
        want = list(dict.fromkeys(i.strip().lower() for i in ids.split(",") if i.strip()))
        if len(want) > MAX_IDS:
            raise HTTPException(400, f"At most {MAX_IDS} firms at a time")
        if not all(UUID_RE.match(i) for i in want):
            raise HTTPException(400, "Not a firm id")
        got = {}
        if want:
            with db.tx(uid) as c:
                got = {r["id"]: r["version"] for r in c.execute(_ICON_SQL + " where o.id = any(%s::uuid[])", (want,)).fetchall()}
        return JSONResponse({i: got.get(i) for i in want}, headers={"Cache-Control": LIST_CACHE})

    @app.get("/api/orgs/{org_id}/icon")
    def org_icon(org_id: str, request: Request, v: str | None = None, uid: str = Depends(user)):
        """The firm's icon as a 128 x 128 PNG, when it has one and the caller may see the firm. Read as
        the caller: org_icon is visible exactly when the org row is (028)."""
        if not UUID_RE.match(org_id):
            return miss()
        with db.tx(uid) as c:
            row = c.execute(_ICON_SQL + " where o.id = %s", (org_id,)).fetchone()
        if not row or not row["png"]:
            return miss()
        headers = {"ETag": f'"{row["version"]}"', "Cache-Control": PINNED_CACHE if v == row["version"] else ICON_CACHE,
                   "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'"}
        if row["version"] in _etags(request.headers.get("if-none-match")) or "*" in _etags(request.headers.get("if-none-match")):
            return Response(status_code=304, headers=headers)
        return Response(bytes(row["png"]), media_type="image/png", headers=headers)
