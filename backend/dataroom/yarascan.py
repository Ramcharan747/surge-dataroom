"""The second engine: YARA rules kept in this repo (dataroom/rules/*.yar, version in rules/VERSION).

ClamAV reads the bytes as they came. This engine reads them again, and also what is packed inside:
every part of an Office or OpenDocument file unpacked, every PDF stream decoded, and the macro source
olevba unpacks. A rule hit holds the file like a virus does. It runs only inside the document service's
sandboxed child (dataroom/sandbox.py), never in the API or the worker: unpacking is parsing.

yara-python is Apache-2.0 and YARA itself BSD-3-Clause; both are linked as a library (requirements-scan.txt).
"""
from __future__ import annotations

import time
from pathlib import Path

RULES_DIR = Path(__file__).with_name("rules")
_compiled = None


def rules_version() -> str:
    """"2026.11.23-1": the version of our rule set, recorded with every scan. A change queues rescans."""
    try:
        return (RULES_DIR / "VERSION").read_text().strip()[:40]
    except OSError:
        return "unknown"


def available() -> bool:
    try:
        import yara  # noqa: F401
        return True
    except ImportError:
        return False


def engine_version() -> str:
    try:
        import yara
        return f"YARA {yara.__version__}, rules {rules_version()}"
    except ImportError:
        return f"YARA (not installed), rules {rules_version()}"


def compiled():
    global _compiled
    if _compiled is None:
        import yara
        _compiled = yara.compile(filepaths={p.stem: str(p) for p in sorted(RULES_DIR.glob("*.yar"))})
    return _compiled


class Scanner:
    """Collects hits over many pieces of one file, within a byte budget and a time budget."""

    def __init__(self, waive: list[str] | None = None, budget_bytes: int = 256 << 20, deadline: float | None = None):
        self.rules = compiled()
        self.waive = set(waive or [])
        self.left = budget_bytes
        self.deadline = deadline
        self.hits: list[dict] = []
        self.pieces = 0
        self.skipped = 0          # pieces left unread because the budget ran out (reported, never silently)
        self.started = time.monotonic()

    def _timeout(self) -> int:
        if self.deadline is None:
            return 60
        return max(1, int(self.deadline - time.monotonic()))

    def match(self, data: bytes, where: str) -> None:
        if not data:
            return
        if len(data) > self.left or (self.deadline is not None and time.monotonic() > self.deadline):
            self.skipped += 1
            return
        self.left -= len(data)
        self.pieces += 1
        for m in self.rules.match(data=data, timeout=self._timeout()):
            code = str(m.meta.get("code", "yara"))
            if f"yara:{m.rule}" in self.waive or code in self.waive:
                continue
            if not any(h["rule"] == m.rule for h in self.hits):
                self.hits.append({"rule": m.rule, "code": code, "where": where[:120],
                                  "description": str(m.meta.get("description", ""))[:200]})

    def match_file(self, path: Path, where: str = "the file as uploaded") -> None:
        """The raw bytes, always read whole (YARA maps the file itself); the budget is for what is unpacked."""
        self.pieces += 1
        for m in self.rules.match(filepath=str(path), timeout=self._timeout()):
            code = str(m.meta.get("code", "yara"))
            if f"yara:{m.rule}" in self.waive or code in self.waive:
                continue
            if not any(h["rule"] == m.rule for h in self.hits):
                self.hits.append({"rule": m.rule, "code": code, "where": where,
                                  "description": str(m.meta.get("description", ""))[:200]})

    def ms(self) -> int:
        return int((time.monotonic() - self.started) * 1000)
