"""Where new modules plug in, so they never edit api.py or worker.py (Package A, docs/DECISIONS.md "Seams").

Routes. A module named `<something>_api.py` in this package registers a mount function; api.create_app
imports every such module and calls each mount function once per app, after its own routes and before
the web app catch-all, with one Ctx holding what api.py's own routes use:

    # dataroom/branches_api.py
    from . import seams

    @seams.routes
    def mount(x: seams.Ctx) -> None:
        @x.app.get("/api/files/{file_id}/branches")
        def branches(file_id: str, uid: str = Depends(x.user)):
            with x.db.tx(uid) as c:
                x.need_on(c, "files.view", "file", file_id)
                ...

Job kinds. A module named `<something>_jobs.py` registers each kind it runs with worker.register_kind
(see there); the worker and the pool supervisor import every such module, so a new kind gets its pool
and its dispatch without a line changed in worker.py or jobs.py.

Modules are found by file name only. Nothing else in the package is imported by discovery, so a heavy
module (PyTorch, OCR) is never loaded where it is not used. Order is by module name, so it is the same
on every start.
"""
from __future__ import annotations

import importlib
import pkgutil
from dataclasses import dataclass
from typing import Any, Callable

_MOUNTS: dict[str, Callable[["Ctx"], None]] = {}


@dataclass(frozen=True)
class Ctx:
    """What api.create_app hands every mounted module: the app, its services and the same helpers
    api.py's own routes use (all defined in create_app; see there for what each checks)."""
    app: Any               # the FastAPI app
    settings: Any          # config.Settings
    db: Any                # db.Database
    store: Any             # storage.LocalStore
    master: Any            # crypto.Master
    cfg: Any               # settings_api.AppConfig (idle time, page rate ...)
    mailer: Any
    spool: Any             # the document service's spool (Path) or None
    user: Callable         # FastAPI dependency: the signed-in account id, or 401
    one: Callable          # one(c, sql, args): the row, or 404
    staff_only: Callable   # staff_only(c): 403 for anyone outside Surge
    need: Callable         # need(c, perm, room): staff with the permission in the room
    need_on: Callable      # need_on(c, perm, table, key): need() for a file, folder, group or thread
    can: Callable          # can(c, perm) -> bool
    room_of: Callable      # room_of(c, table, key): the room id, or 404
    ip: Callable           # ip(request): the caller's address as the API records it
    cookie: str            # the session cookie's name
    sha: Callable          # sha(*parts) -> bytes, as sessions and tokens are hashed


def routes(fn: Callable[[Ctx], None]) -> Callable[[Ctx], None]:
    """Register a module's mount function. Only from a `*_api` module, so discovery finds it."""
    mod = fn.__module__
    if not mod.rsplit(".", 1)[-1].endswith("_api"):
        raise ValueError(f"routes are registered from a module named *_api, not {mod}")
    _MOUNTS[f"{mod}.{fn.__qualname__}"] = fn
    return fn


def discover(suffix: str) -> list[str]:
    """Import every module of this package whose name ends with `suffix` ("_api" or "_jobs").
    Importing is what registers them. Returns the names, in import order."""
    import dataroom
    names = sorted(m.name for m in pkgutil.iter_modules(dataroom.__path__) if m.name.endswith(suffix) and not m.ispkg)
    for name in names:
        importlib.import_module(f"dataroom.{name}")
    return names


def mount_all(ctx: Ctx) -> list[str]:
    """Called once by api.create_app: every registered module's routes, in module-name order."""
    discover("_api")
    done = []
    for key in sorted(_MOUNTS):
        _MOUNTS[key](ctx)
        done.append(key)
    return done


def mounted() -> list[str]:
    return sorted(_MOUNTS)


def forget(key: str) -> None:
    """Tests only: drop a registration made by a test module."""
    _MOUNTS.pop(key, None)
