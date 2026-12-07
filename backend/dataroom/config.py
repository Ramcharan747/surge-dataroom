"""Settings come from the environment (/srv/dataroom/.env on the server). Nothing secret is in git."""
from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass
class Settings:
    app_dsn: str
    master_key: bytes
    mark_key: bytes
    store_dir: str
    cookie_secure: bool = True          # only switched off for tests on plain http
    max_upload: int = 200 * 1024 * 1024
    config_ttl: float = 15.0            # seconds the API keeps the app settings (idle time, page rate) before reading them again
    dev_codes: bool = False             # dev server only: show the sign-in code on screen instead of relying on email
    frontend_dir: str | None = None
    convert_dir: str | None = None      # spool shared with the document service (dataroom/convert.py)
    clamd_socket: str | None = None     # ClamAV's socket; None: $VDR_CLAMD_SOCKET or /run/clamav/clamd.ctl (dataroom/scan.py)
    part_size: int = 8 * 1024 * 1024    # uploads arrive in parts of this size and can resume after a dropped connection
    public_url: str | None = None       # the address outside people use (share links are built from it); none: the request's own origin

    @classmethod
    def from_env(cls) -> "Settings":
        e = os.environ
        return cls(e["VDR_APP_DSN"], bytes.fromhex(e["VDR_MASTER_KEY"]), bytes.fromhex(e["VDR_MARK_KEY"]),
                   e.get("VDR_STORE_DIR", "/srv/dataroom/var/store"), e.get("VDR_COOKIE_SECURE", "1") != "0",
                   dev_codes=e.get("VDR_DEV_CODES") == "1", frontend_dir=e.get("VDR_FRONTEND_DIR"),
                   convert_dir=e.get("VDR_CONVERT_DIR"), clamd_socket=e.get("VDR_CLAMD_SOCKET"),
                   public_url=(e.get("VDR_PUBLIC_URL") or "").strip().rstrip("/") or None).checked()

    def checked(self) -> "Settings":
        """Refuse settings that would be unsafe on a server people can reach (security review, 23 Nov 2026).
        dev_codes puts the sign-in code in the answer to /api/auth/start, so anyone who can reach the API
        can sign in as anyone: it is for a dev server on plain http with no public address only."""
        public = bool(self.public_url and not self.public_url.startswith(("http://localhost", "http://127.0.0.1")))
        if self.dev_codes and (self.cookie_secure or public):
            raise ValueError("VDR_DEV_CODES=1 shows sign-in codes on screen; it is refused with VDR_COOKIE_SECURE on "
                             "or a public VDR_PUBLIC_URL. Remove VDR_DEV_CODES from the server's .env.")
        return self
