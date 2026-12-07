"""Sign-in protection helpers (Package Z): the device cookie, the addresses never banned, how a browser and a
place are named in emails and lists, and who is told about a lock. The rules themselves are in the database
(db/migrations/053_signin_protection.sql); the routes are in api.py (sign-in) and security_api.py (the rest).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import os
import re
import secrets
import socket
from datetime import datetime, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo

DEVICE_COOKIE = "vdr_d"
DEVICE_DAYS = 400                       # the longest a browser keeps a cookie (Chrome caps at 400 days)
REFUSED = "Sign-in is paused here for now. Try again later, or ask your Surge contact to let you back in."
REFUSED_STATUS = 423                    # one answer for a locked address, a banned network and a banned device
FRESH_MINUTES = 10                      # a risky action needs a right emailed code within this long
RECHECK = "Confirm it is you with a fresh code"
SURGE_TZ = ZoneInfo("America/Chicago")  # Surge works in Dallas; emails say "Dallas time"
_ID = re.compile(r"^[A-Za-z0-9_-]{32}\.[A-Za-z0-9_-]{22}$")


def _sig(key: bytes, did: str) -> str:
    return base64.urlsafe_b64encode(hmac.new(key, b"vdr device|" + did.encode(), hashlib.sha256).digest()[:16]).decode().rstrip("=")


def new_device_cookie(key: bytes) -> str:
    did = secrets.token_urlsafe(24)
    return f"{did}.{_sig(key, did)}"


def device_id(key: bytes, cookie: str | None) -> str | None:
    """The device id in a cookie we signed, or None for a missing or forged one."""
    if not cookie or not _ID.match(cookie):
        return None
    did, sig = cookie.split(".")
    return did if hmac.compare_digest(sig, _sig(key, did)) else None


def device_key(key: bytes, did: str | None) -> bytes | None:
    """What the database stores for a device: a keyed hash, so the database alone cannot make a cookie."""
    return hmac.new(key, b"vdr device key|" + did.encode(), hashlib.sha256).digest() if did else None


@lru_cache(maxsize=1)
def never_ban() -> list[str]:
    """Loopback, every address of this machine, and any in VDR_NEVER_BAN (comma separated). Loopback is also
    refused by the database itself, so a proxy that hides every caller behind 127.0.0.1 can never ban everyone."""
    out = {"127.0.0.1", "::1"}
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None):
            out.add(info[4][0].split("%")[0])
    except OSError:
        pass
    for a in (os.environ.get("VDR_NEVER_BAN") or "").split(","):
        try:
            out.add(str(ipaddress.ip_address(a.strip())))
        except ValueError:
            pass
    return sorted(x for x in out if _is_ip(x))


def _is_ip(x: str) -> bool:
    try:
        ipaddress.ip_address(x)
        return True
    except ValueError:
        return False


def browser(ua: str | None) -> str:
    """'Chrome on Windows', as the account page names it (frontend Settings.tsx, browser())."""
    if not ua:
        return "an unknown browser"
    b = ("Edge" if "Edg/" in ua else "Firefox" if "Firefox/" in ua else "Chrome" if "Chrome/" in ua else "Safari" if "Safari/" in ua
         else "a script or tool" if re.search(r"python|curl|httpx|testclient", ua, re.I) else "a browser")
    os_ = ("iPhone" if "iPhone" in ua else "iPad" if "iPad" in ua else "Android" if "Android" in ua else "macOS" if "Mac OS X" in ua
           else "Windows" if "Windows" in ua else "Linux" if "Linux" in ua else "")
    return f"{b} on {os_}" if os_ else b


def place(ip: str | None) -> str:
    """A rough place for an address. Needs a GeoLite2 City file (VDR_GEOIP_DB) and the maxminddb package; without
    them (today) there is no place, and lists show the network address instead."""
    path = os.environ.get("VDR_GEOIP_DB")
    if not ip or not path:
        return ""
    try:
        import maxminddb  # optional
        with maxminddb.open_database(path) as r:
            rec = r.get(ip) or {}
        city = (rec.get("city") or {}).get("names", {}).get("en")
        region = ((rec.get("subdivisions") or [{}])[0]).get("names", {}).get("en")
        country = (rec.get("country") or {}).get("names", {}).get("en")
        name = city or region or country
        return f"near {name}" if name else ""
    except Exception:  # noqa: BLE001 - a place is a nicety, never a reason to fail sign-in
        return ""


def when(at: datetime | None = None) -> str:
    t = (at or datetime.now(timezone.utc)).astimezone(SURGE_TZ)
    return f"{t:%d %b %Y, %H:%M} (Dallas time)"
