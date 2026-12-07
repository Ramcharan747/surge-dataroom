"""One-off: give spreadsheets uploaded before the sheet view (13 Nov 2026) their sheet layout.

    sudo -u dataroom -H bash -c 'cd /srv/dataroom/backend && set -a && . ../.env && set +a &&
        .venv/bin/python -m dataroom.backfill_sheets --dry-run [--room NAME]'

An upload now keeps a layout next to its PDF (api.py, sheet_layout); older Excel, OpenDocument and
CSV files have none and are still shown as pages. For every file whose current version has a kept
original of a spreadsheet type and no layout, this does what an upload does:

- the original is decrypted exactly as the editor reads it (editing.py, original_bytes);
- a CSV or TSV is first made UTF-8 the way the checks did at upload (pipeline.normalise_text);
- the layout is read by the sandboxed document service through the spool (sheet_api.build_layout),
  never in this process;
- it is kept with sheet_api.keep_layout under that file id and version, recorded as the person who
  added the version (set_sheet_layout allows whoever was allowed to add it), and the audit log gets
  `file.sheet_layout_added` with no actor, as other server-side scripts write it ("System" in Activity).

A file that fails is reported and skipped; the rest carry on. Running it again only touches files
still without a layout, so it is safe to repeat. It connects as the database owner (VDR_OWNER_DSN,
as scripts/migrate.sh does) because it must see every room. Nothing is served or changed for
readers except that the file opens as a sheet from then on.
"""
from __future__ import annotations

import argparse
import os
import sys
import tempfile
import time
from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from . import convert, pipeline, sheet_api
from .crypto import Master, decrypt_bytes
from . import storage

ACTION = "file.sheet_layout_added"


def candidates(dsn: str, room: str | None) -> list[dict]:
    """Current versions of spreadsheets that have a kept original and no layout, by room and name."""
    with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as c:
        c.execute("set search_path = vdr, public")
        return c.execute("""
            select f.id::text as file_id, f.room_id::text as room_id, r.name as room, f.name, f.version,
                   fo.kind, fo.storage_key, fo.wrapped_key, fo.aad, coalesce(fv.created_by, f.uploaded_by)::text as actor
            from file f
            join room r on r.id = f.room_id
            join file_version fv on fv.file_id = f.id and fv.version = f.version
            join file_original fo on fo.file_id = f.id and fo.version = f.version
            where fo.kind = any(%s) and f.status not in ('removed', 'blocked', 'checking')
              and not exists (select 1 from sheet_layout sl where sl.file_id = f.id and sl.version = f.version)
              -- never from bytes the virus scanner has not passed (020): versions from before the gate have no row
              and not exists (select 1 from file_gate g where g.file_id = f.id and g.version = f.version and g.scan <> 'clean')
              and (%s::text is null or lower(r.name) = lower(%s::text))
            order by r.name, f.name, f.id""", (sorted(sheet_api.SHEET_KINDS), room, room)).fetchall()


def room_exists(dsn: str, room: str) -> bool:
    with psycopg.connect(dsn, autocommit=True) as c:
        return c.execute("select 1 from vdr.room where lower(name) = lower(%s)", (room,)).fetchone() is not None


def service_alive(spool: Path | None) -> bool:
    alive = (spool or convert.SPOOL) / ".alive"
    return alive.exists() and time.time() - alive.stat().st_mtime <= convert.ALIVE_WITHIN


def read_original(f: dict, store, master: Master, tmp: Path) -> Path:
    """The kept original in tmp, and what the document service should be given: for a CSV or TSV
    the UTF-8 text the upload fed it, otherwise the original itself."""
    src = tmp / f"original.{f['kind']}"
    src.write_bytes(decrypt_bytes(store.get(f["storage_key"]), master, bytes(f["wrapped_key"]), f["aad"]))
    if pipeline.family_of(f["kind"]) == "text":
        feed = tmp / "text.utf8"
        pipeline.normalise_text(src, feed)
        return feed
    return src


def keep(dsn: str, f: dict, store, master: Master, built: tuple[bytes, dict]) -> str | None:
    """Store the layout and log it, in one transaction, unless the file moved on or another run got
    there first. Returns why it was skipped, or None when it was kept."""
    with psycopg.connect(dsn, row_factory=dict_row) as c:          # one transaction, committed on leaving
        c.execute("set search_path = vdr, public")
        # add_version locks this row too, so a new version cannot slip in between the check and the write
        now = c.execute("select version, status from file where id = %s for update", (f["file_id"],)).fetchone()
        if now is None or now["status"] in ("removed", "blocked", "checking"):
            return "the file was removed while it was being read"
        if now["version"] != f["version"]:
            return f"version {now['version']} was added while this one was being read; run again for it"
        if c.execute("select 1 from sheet_layout where file_id = %s and version = %s", (f["file_id"], f["version"])).fetchone():
            return "it already has a layout"
        c.execute("select set_config('vdr.account_id', %s, true)", (f["actor"],))
        try:
            sheet_api.keep_layout(c, store, master, f["file_id"], f["version"], built)
        except psycopg.errors.InsufficientPrivilege:
            raise RuntimeError("the person who added this version may no longer add files in this room, "
                               "so the database would not record the layout as theirs") from None
        c.execute("select set_config('vdr.account_id', '', true)")
        c.execute("select log(%s, %s, %s)", (ACTION, f["room_id"], Jsonb({
            "file": f["file_id"], "name": f["name"], "version": f["version"], "kind": f["kind"],
            "sheets": len(built[1]["sheets"]), "by": "backfill_sheets"})))
    return None


def line(status: str, f: dict, detail: str, out) -> None:
    out(f"{status:<11} {f['file_id']}  v{f['version']:<3} {f['kind']:<5} {f['room']} / {f['name']}  {detail}".rstrip())


def run(dsn: str, store, master: Master, spool: Path | None, room: str | None = None, dry_run: bool = False, out=print) -> dict:
    """Backfill every file in scope. Returns the counts printed in the summary."""
    todo = candidates(dsn, room)
    counts = {"found": len(todo), "built": 0, "failed": 0, "skipped": 0}
    for f in todo:
        started = time.monotonic()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                feed = read_original(f, store, master, Path(tmp))
                if dry_run:
                    line("would build", f, f"original {feed.stat().st_size:,} bytes, decrypts", out)
                    continue
                built = sheet_api.build_layout(feed, f["kind"], f["name"], Path(tmp), spool)
            if built is None:
                counts["failed"] += 1
                line("failed", f, "the document service could not read it cell by cell (too large, or unreadable); still shown as pages", out)
                continue
            why = keep(dsn, f, store, master, built)
        except Exception as e:  # noqa: BLE001  one bad file is reported and the rest carry on
            counts["failed"] += 1
            line("failed", f, f"{type(e).__name__}: {e}"[:300].replace("\n", " "), out)
            continue
        if why:
            counts["skipped"] += 1
            line("skipped", f, why, out)
        else:
            counts["built"] += 1
            n = len(built[1]["sheets"])
            line("built", f, f"{n} sheet{'s' if n != 1 else ''}, {time.monotonic() - started:.1f} s", out)
    where = f" in room {room!r}" if room else ""
    if dry_run:
        out(f"{counts['found']} spreadsheet{'s' if counts['found'] != 1 else ''} without a sheet view{where}. Dry run: nothing was changed.")
    else:
        out(f"{counts['found']} spreadsheet{'s' if counts['found'] != 1 else ''} without a sheet view{where}: "
            f"{counts['built']} built, {counts['failed']} failed, {counts['skipped']} skipped.")
    return counts


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m dataroom.backfill_sheets",
                                description="Give spreadsheets uploaded before the sheet view their sheet layout. Safe to run again.")
    p.add_argument("--dry-run", action="store_true", help="list what would be built and check each original decrypts; change nothing")
    p.add_argument("--room", metavar="NAME", help="only this room (its name, any case)")
    a = p.parse_args(argv)
    for need in ("VDR_OWNER_DSN", "VDR_MASTER_KEY"):
        if not os.environ.get(need):
            print(f"{need} is not set. Load the app's .env first.", file=sys.stderr)
            return 2
    dsn = os.environ["VDR_OWNER_DSN"]
    store = storage.from_env()
    spool = Path(os.environ["VDR_CONVERT_DIR"]) if os.environ.get("VDR_CONVERT_DIR") else None
    if a.room and not room_exists(dsn, a.room):
        print(f"No room is named {a.room!r}.", file=sys.stderr)
        return 2
    if not service_alive(spool):
        msg = f"The document service is not running (no fresh {(spool or convert.SPOOL) / '.alive'})."
        if not a.dry_run:
            print(msg + " Start dataroom-convert and run again.", file=sys.stderr)
            return 1
        print(msg + " A real run needs it.")
    counts = run(dsn, store, Master.from_env(), spool, a.room, a.dry_run)
    return 1 if counts["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
