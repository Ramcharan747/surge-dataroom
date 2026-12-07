"""The part of the document service that reads PDFs and Office XML, run as a child process.

The service (dataroom/convert.py) starts this for each file with a memory cap (RLIMIT_AS) and a
time limit, inside its own sandbox (own user, no network, no /srv). A hostile file can at worst
crash this child; the service carries on and the upload is held.

    python -m dataroom.sandbox check <src> <name> <outdir> <drop_notes 0|1> [<policy json> [<declared type>]]
    python -m dataroom.sandbox clean <pdf> <outdir> <drop_notes 0|1> [<policy json>]
    python -m dataroom.sandbox yara <src> <outdir> [<policy json>]      (a rescan with the second engine only)
    python -m dataroom.sandbox wait       (a spare: reads one of the above as a JSON list on stdin)

Writes <outdir>/result.json, or <outdir>/blocked.txt (a reason for people) with <outdir>/blocked.json
(which engine held it: scanpolicy.hold_info) and exits 3.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path


def main(argv: list[str]) -> int:
    from .pipeline import Blocked, check_local, clean_local
    if argv and argv[0] == "wait":
        # A spare started ahead (convert._Spares): load what a check needs, then wait for the one job
        # this process will do, given on stdin as the arguments it would otherwise have been started with.
        from . import active, scrub, yarascan  # noqa: F401  loaded now, not while someone waits
        if yarascan.available():
            yarascan.compiled()
        try:
            from oletools import olevba  # noqa: F401
        except ImportError:
            pass
        line = sys.stdin.readline()
        if not line.strip():
            return 0
        argv = json.loads(line)
        if not isinstance(argv, list) or not argv or argv[0] == "wait" or not all(isinstance(a, str) for a in argv):
            return 2
    cmd, args = argv[0], argv[1:]
    out = None
    try:
        if cmd == "check":
            src, name, out, drop = Path(args[0]), args[1], Path(args[2]), args[3] == "1"
            policy = json.loads(args[4]) if len(args) > 4 and args[4] else None
            res = check_local(src, name, out, drop, policy, args[5] if len(args) > 5 else None)
        elif cmd == "clean":
            src, out, drop = Path(args[0]), Path(args[1]), args[2] == "1"
            res = clean_local(src, out, drop, json.loads(args[3]) if len(args) > 3 and args[3] else None)
        elif cmd == "yara":
            from .rescan import yara_local
            src, out = Path(args[0]), Path(args[1])
            res = yara_local(src, json.loads(args[2]) if len(args) > 2 and args[2] else None)
        else:
            return 2
    except Blocked as b:
        (out / "blocked.json").write_text(json.dumps(b.info()))
        (out / "blocked.txt").write_text(str(b)[:500])
        return 3
    (out / "result.json").write_text(json.dumps(res))
    return 0


if __name__ == "__main__":     # pragma: no cover
    sys.exit(main(sys.argv[1:]))
