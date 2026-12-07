"""Entry point for the server: uvicorn dataroom.asgi:app"""
import logging
import os
import re

# The server runs two API processes; they share built pages through memory (copies._Shared) so a page
# whose strips land on both is built once. Set before copies is imported. Empty turns it off.
os.environ.setdefault("VDR_SHARED_CACHE", "/dev/shm/dataroom-pages")
# Files decrypted ahead by a warm-up (warm.py), shared the same way so a warm-up and the save it prepares
# for may land on different processes. Set before warm is imported. Empty keeps them per process.
os.environ.setdefault("VDR_WARM_SHARED", "/dev/shm/dataroom-warm")

from .api import create_app  # noqa: E402
from .config import Settings  # noqa: E402
from .crypto import Master  # noqa: E402
from .mailer import mailer_from_env  # noqa: E402


class _HideTokens(logging.Filter):
    """Collabora puts the WOPI access token in the address; keep it out of the access log."""
    _pat = re.compile(r"(access_token=)[^&\s]+")

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(self._pat.sub(r"\1[hidden]", a) if isinstance(a, str) else a for a in record.args)
        return True


logging.getLogger("uvicorn.access").addFilter(_HideTokens())

_settings = Settings.from_env()
if _settings.frontend_dir is None:
    _settings.frontend_dir = "/srv/dataroom/frontend/dist"
# VDR_MAIL_MODE: log (the default: the same log file as always) or smtp (the outbox; dataroom/mailer.py)
app = create_app(_settings, mailer_from_env(_settings.app_dsn, Master(_settings.master_key), _settings.store_dir + "/../mail.log"))
