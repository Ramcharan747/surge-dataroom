"""Staff-written regular expressions (branch rules), run with a deadline (security review M11, 23 Nov 2026).

Python's `re` can take exponential time on a pattern like `(a+)+$`, and it holds the interpreter while it runs,
so one such rule stalled every API thread. Each run here happens in a separate process (forkserver: a clean
single-threaded parent, so no lock of the API is inherited), which is killed at the deadline.

    spans(pattern, flags, text)       [(start, end), ...] of every match (at most MAX_MATCHES)
    search_many(pattern, flags, texts) [bool, ...]: does each text contain a match

Both raise ValueError for a pattern that does not compile, is too long, or runs past the deadline, so callers
treat it like any unreadable rule. A run costs a process start (about 10 ms after the first), which is paid only
by pattern rules; term rules never come here.
"""
from __future__ import annotations

import multiprocessing as mp
import re

DEADLINE = 2.0              # seconds per run
MAX_PATTERN = 1000          # characters
MAX_MATCHES = 100_000

_ctx = None


def _context():
    global _ctx
    if _ctx is None:
        try:
            _ctx = mp.get_context("forkserver")
        except ValueError:                       # not on Linux
            _ctx = mp.get_context("spawn")
    return _ctx


def compile_checked(pattern: str, flags: int = 0) -> re.Pattern:
    """The pattern compiled here (compiling is quick), or ValueError with plain words."""
    if not isinstance(pattern, str) or not pattern:
        raise ValueError("The pattern is empty")
    if len(pattern) > MAX_PATTERN:
        raise ValueError(f"A pattern is at most {MAX_PATTERN} characters")
    try:
        return re.compile(pattern, flags)
    except re.error as e:
        raise ValueError(f"The pattern is not valid: {e}") from None


def _spans(conn, pattern, flags, text):
    try:
        rx = re.compile(pattern, flags)
        out = []
        for m in rx.finditer(text):
            out.append((m.start(), m.end()))
            if len(out) >= MAX_MATCHES:
                break
        conn.send(("ok", out))
    except Exception as e:  # noqa: BLE001
        conn.send(("error", str(e)[:200]))
    finally:
        conn.close()


def _search_many(conn, pattern, flags, texts):
    try:
        rx = re.compile(pattern, flags)
        conn.send(("ok", [rx.search(t) is not None for t in texts]))
    except Exception as e:  # noqa: BLE001
        conn.send(("error", str(e)[:200]))
    finally:
        conn.close()


def _run(target, pattern: str, flags: int, arg, deadline: float):
    compile_checked(pattern, flags)
    ctx = _context()
    recv, send = ctx.Pipe(duplex=False)
    p = ctx.Process(target=target, args=(send, pattern, flags, arg), daemon=True)
    p.start()
    send.close()
    try:
        if not recv.poll(deadline):
            raise ValueError(f"The pattern took longer than {deadline:g} seconds and was stopped")
        try:
            status, value = recv.recv()
        except EOFError:
            raise ValueError("The pattern could not be run") from None
    finally:
        recv.close()
        if p.is_alive():
            p.kill()
        p.join(5)
    if status != "ok":
        raise ValueError(f"The pattern could not be run: {value}")
    return value


def spans(pattern: str, flags: int, text: str, deadline: float = DEADLINE) -> list[tuple[int, int]]:
    return [tuple(x) for x in _run(_spans, pattern, flags, text, deadline)]


def search_many(pattern: str, flags: int, texts: list[str], deadline: float = DEADLINE) -> list[bool]:
    return _run(_search_many, pattern, flags, list(texts), deadline)
