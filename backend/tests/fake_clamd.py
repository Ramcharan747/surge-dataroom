"""A small stand-in for clamd, speaking the same socket protocol, for tests and timing.

It answers PING, VERSION, VERSIONCOMMANDS and INSTREAM like clamd does. It "finds" the EICAR test
string anywhere in a stream and nothing else. Real ClamAV is stricter about where: its EICAR
signature matches only a file, or a file inside an archive, that starts with the string
(tests/test_gate.py checks the real daemon when one is installed). It can be
stopped and started again to test what the gate does when the scanner is down.
"""
from __future__ import annotations

import os
import socket
import struct
import threading
import time
from pathlib import Path

# The EICAR test string, put together at run time so this source file is not itself flagged
# by mail and file-sharing virus scanners (the bytes are the same 68 as the published file).
EICAR = rb"X5O!P%@AP[4\PZX54(P^)7CC)7}$" + b"EICAR" + rb"-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"
VERSION = "ClamAV 1.4.3/27820/fake"       # the start of every version line; the date follows (sig_date)


def sig_line(when: float | None = None) -> str:
    """The version line clamd gives, with the date of its newest signatures (UTC, as on the server)."""
    return "ClamAV 1.4.3/27820/" + time.strftime("%a %b %d %H:%M:%S %Y", time.gmtime(time.time() if when is None else when))


class FakeClamd:
    def __init__(self, path: Path, stream_max: int = 210 * 1024 * 1024):
        self.path, self.stream_max = Path(path), stream_max
        self.scans = 0
        self.version_unavailable = False     # clamd 1.5.4 on Ubuntu 24.04 answers VERSION this way
        self.sig_date: float | None = None   # when its signatures are from (epoch seconds); None: now
        self.sig_number = 27820
        self._srv: socket.socket | None = None
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------ life
    def start(self) -> "FakeClamd":
        self.path.unlink(missing_ok=True)
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(str(self.path))
        os.chmod(self.path, 0o660)
        srv.listen(16)
        self._srv = srv
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._srv is not None:
            self._srv.close()
            self._srv = None
        self.path.unlink(missing_ok=True)
        if self._thread is not None:
            self._thread.join(timeout=2)

    def line(self) -> str:
        return sig_line(self.sig_date).replace("/27820/", f"/{self.sig_number}/")

    # ------------------------------------------------------------ protocol
    def _serve(self) -> None:
        srv = self._srv
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(conn,), daemon=True).start()

    @staticmethod
    def _read_exact(conn: socket.socket, n: int) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            part = conn.recv(min(n - len(buf), 1 << 20))
            if not part:
                raise ConnectionError("closed")
            buf += part
        return bytes(buf)

    def _read_command(self, conn: socket.socket) -> str:
        """zCOMMAND\\0 or nCOMMAND\\n, as clamd reads them."""
        first = self._read_exact(conn, 1)
        if first not in (b"z", b"n"):
            raise ConnectionError("bad command")
        end, buf = (b"\0" if first == b"z" else b"\n"), b""
        while (ch := self._read_exact(conn, 1)) != end:
            buf += ch
            if len(buf) > 64:
                raise ConnectionError("bad command")
        return buf.decode()

    def _one(self, conn: socket.socket) -> None:
        with conn:
            try:
                cmd = self._read_command(conn)
                if cmd == "PING":
                    conn.sendall(b"PONG\0")
                elif cmd == "VERSION":
                    conn.sendall(b"COMMAND UNAVAILABLE\0" if self.version_unavailable else self.line().encode() + b"\0")
                elif cmd == "VERSIONCOMMANDS":
                    conn.sendall(self.line().encode() + b"| COMMANDS: SCAN PING VERSION INSTREAM\0")
                elif cmd == "INSTREAM":
                    found, total, tail = False, 0, b""
                    while True:
                        (n,) = struct.unpack(">I", self._read_exact(conn, 4))
                        if n == 0:
                            break
                        total += n
                        if total > self.stream_max:
                            conn.sendall(b"INSTREAM size limit exceeded. ERROR\0")
                            return
                        data = self._read_exact(conn, n)
                        if EICAR in tail + data:
                            found = True
                        tail = data[-len(EICAR):]
                    self.scans += 1
                    conn.sendall(b"stream: Eicar-Signature FOUND\0" if found else b"stream: OK\0")
                else:
                    conn.sendall(b"UNKNOWN COMMAND\0")
            except (ConnectionError, OSError, struct.error):
                return
