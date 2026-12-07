"""Virus scan through a ClamAV daemon (clamd) on its local socket.

ClamAV is GPL-2.0, so it is never linked or imported: it runs as its own service
(deploy/clamav-daemon.override.conf) and we only speak its socket protocol. The bytes are
streamed to it with INSTREAM; clamd itself does the parsing, in its own process, as its own user.

    zINSTREAM\\0  then  <4-byte big-endian length><chunk> ...  <0x00000000>
    reply:  "stream: OK\\0"  |  "stream: <signature> FOUND\\0"  |  "<message> ERROR\\0"

Signature freshness: clamd's version line ends with the date of its newest signatures
("ClamAV 1.5.4/28181/Sun Nov 23 08:22:01 2026", in the server's local time, which is UTC here). When
they are older than the admin's setting (app_settings.sig_max_age_hours, 48 by default) a clean answer
counts as not_scanned: old signatures miss new viruses. A find still holds. The worker's chores alert
the room admins once every 12 hours while it lasts (worker.signature_alert; docs/FRESHCLAM.md).

Three outcomes matter to the gate:
- clean:        clamd read the whole file and found nothing.
- infected:     clamd named a signature. The file is held and never converted or shown.
- not_scanned:  clamd is not running, not reachable, or could not finish. The file goes on to the
                other checks so Surge can see it, but outside people cannot open it until a later
                scan passes (the scan_hold setting, on by default). Never fail open.
"""
from __future__ import annotations

import os
import re
import socket
import struct
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_SOCKET = "/run/clamav/clamd.ctl"      # Ubuntu's clamav-daemon (LocalSocket in /etc/clamav/clamd.conf)
CHUNK = 1 << 20                               # bytes per INSTREAM chunk; clamd's own default is 2 KB to 1 MB
CONNECT_TIMEOUT = 2.0                         # seconds: a daemon that does not answer this fast is treated as down
SCAN_TIMEOUT = 120.0                          # seconds for the whole scan of one file (clamd.conf ReadTimeout and limits are below this)


def socket_path(explicit: str | None = None) -> str:
    return explicit or os.environ.get("VDR_CLAMD_SOCKET") or DEFAULT_SOCKET


@dataclass
class Result:
    status: str                     # clean | infected | not_scanned
    signature: str | None = None    # what clamd found, when infected
    engine: str | None = None       # "ClamAV 1.4.3/27820/..." from VERSION, when it answered
    detail: str | None = None       # why it is not_scanned (for the audit log, not for people)
    ms: int = 0
    sig_version: int | None = None  # ClamAV's signature database number (28181), recorded so updates trigger rescans
    sig_age_hours: int | None = None

    def as_json(self) -> dict:
        return {"status": self.status, "signature": self.signature, "engine": self.engine, "detail": self.detail, "ms": self.ms,
                "sig_version": self.sig_version, "sig_age_hours": self.sig_age_hours}


_VERSION = re.compile(r"^ClamAV [^/]+/(\d+)/(.+)$")


def signatures(engine: str | None) -> tuple[int | None, int | None]:
    """(database number, age in whole hours) from clamd's version line, or None for what it does not say."""
    m = _VERSION.match((engine or "").strip())
    if not m:
        return None, None
    number = int(m.group(1))
    try:
        when = datetime.strptime(m.group(2).strip(), "%a %b %d %H:%M:%S %Y").replace(tzinfo=timezone.utc)
    except ValueError:
        return number, None
    return number, max(0, int((datetime.now(timezone.utc) - when).total_seconds() // 3600))


def max_age_default() -> int:
    try:
        return max(1, int(os.environ.get("VDR_SIG_MAX_HOURS", "48")))
    except ValueError:
        return 48


def _connect(path: str, timeout: float) -> socket.socket:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(path)
    except OSError:
        s.close()
        raise
    return s


def _read_reply(s: socket.socket) -> str:
    buf = b""
    while not buf.endswith(b"\0"):
        part = s.recv(4096)
        if not part:
            break
        buf += part
        if len(buf) > 65536:          # a sane daemon never says this much
            break
    return buf.rstrip(b"\0").decode("utf-8", "replace").strip()


def command(cmd: str, path: str | None = None, timeout: float = CONNECT_TIMEOUT) -> str:
    """One short command (PING, VERSION) with the z (NUL-terminated) form."""
    with _connect(socket_path(path), timeout) as s:
        s.sendall(b"z" + cmd.encode() + b"\0")
        return _read_reply(s)


def available(path: str | None = None) -> bool:
    try:
        return command("PING", path) == "PONG"
    except OSError:
        return False


def version(path: str | None = None) -> str | None:
    """"ClamAV 1.5.4/28181/<signature date>". clamd 1.5.4 as packaged for Ubuntu 24.04 answers
    VERSION with "COMMAND UNAVAILABLE" (measured 13 Nov 2026), so VERSIONCOMMANDS is asked next;
    its answer starts with the same text, then "| COMMANDS: ..."."""
    try:
        for cmd in ("VERSION", "VERSIONCOMMANDS"):
            reply = command(cmd, path).split("|", 1)[0].strip()
            if reply.startswith("ClamAV"):
                return reply
        return "clamd" if available(path) else None      # it answers but will not say which version
    except OSError:
        return None


def scan_file(src: Path, path: str | None = None, timeout: float = SCAN_TIMEOUT, max_age_hours: int | None = None) -> Result:
    """Stream one file to clamd. Never raises: anything that is not a clear answer is not_scanned, and so
    is a clean answer from signatures older than max_age_hours (default: VDR_SIG_MAX_HOURS, else 48)."""
    started = time.monotonic()
    sock = socket_path(path)
    max_age = max_age_hours if max_age_hours is not None else max_age_default()
    sig: dict = {}

    def done(status: str, **kw) -> Result:
        return Result(status, ms=int((time.monotonic() - started) * 1000), **sig, **kw)

    engine = version(sock)
    if engine is None:
        return done("not_scanned", detail="the virus scanner is not running")
    sig["sig_version"], sig["sig_age_hours"] = signatures(engine)
    try:
        with _connect(sock, CONNECT_TIMEOUT) as s, Path(src).open("rb") as f:
            s.settimeout(timeout)
            s.sendall(b"zINSTREAM\0")
            while block := f.read(CHUNK):
                s.sendall(struct.pack(">I", len(block)) + block)
            s.sendall(struct.pack(">I", 0))
            reply = _read_reply(s)
    except (OSError, socket.timeout) as e:
        # clamd closes the connection when a stream passes StreamMaxLength; that and a timeout both
        # mean the file was not read in full.
        return done("not_scanned", engine=engine, detail=f"the scan did not finish: {type(e).__name__}")
    if reply.startswith("stream:"):
        reply = reply[len("stream:"):].strip()
    if reply == "OK":
        if sig["sig_age_hours"] is not None and sig["sig_age_hours"] > max_age:
            return done("not_scanned", engine=engine,
                        detail=f"the virus signatures are {sig['sig_age_hours']} hours old (the limit is {max_age})")
        return done("clean", engine=engine)
    if reply.endswith(" FOUND"):
        return done("infected", engine=engine, signature=reply[: -len(" FOUND")].strip()[:200] or "unknown")
    return done("not_scanned", engine=engine, detail=f"the scanner answered: {reply[:200]}")
