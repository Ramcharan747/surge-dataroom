"""The upload scanner's settings, its one type allow-list, and how a hold is described.

Limits are server settings (environment, read by the API and the worker, which hand them to the
document service with each job, so the sandbox never reads its own environment). Two choices are
Surge's and live in app_settings (migration 055), changed by an admin in Settings: how old the virus
signatures may be, and whether a password-protected file is held for staff or refused.

    VDR_SCAN_MAX_PAGES        5000         pages in one PDF (also after conversion)
    VDR_SCAN_MAX_OBJECTS      1000000      objects in one PDF
    VDR_SCAN_MAX_PIXELS       80000000     pixels in one picture: an upload, a picture inside a PDF or an Office file
    VDR_SCAN_MAX_DEPTH        64           nesting of arrays and dictionaries inside one PDF object, and of the page tree
    VDR_SCAN_TIME             120          seconds one file may take in the sandboxed check (and in conversion)
    VDR_SCAN_DECODE_MB        256          MB of PDF streams and Office parts the second engine reads unpacked, per file
"""
from __future__ import annotations

import os
from dataclasses import asdict, dataclass, field, fields


def _env_int(name: str, default: int, lo: int, hi: int) -> int:
    try:
        v = int(os.environ.get(name, default))
    except ValueError:
        return default
    return min(max(v, lo), hi)


@dataclass
class Policy:
    max_pages: int = 5000
    max_objects: int = 1_000_000
    max_pixels: int = 80_000_000
    max_depth: int = 64
    time_budget: int = 120
    decode_mb: int = 256
    waive: list[str] = field(default_factory=list)      # holds an admin released for this upload: "yara:<rule>", "exe", "macro", "link"

    @classmethod
    def from_env(cls) -> "Policy":
        return cls(max_pages=_env_int("VDR_SCAN_MAX_PAGES", 5000, 1, 100_000),
                   max_objects=_env_int("VDR_SCAN_MAX_OBJECTS", 1_000_000, 1000, 50_000_000),
                   max_pixels=_env_int("VDR_SCAN_MAX_PIXELS", 80_000_000, 1_000_000, 1_000_000_000),
                   max_depth=_env_int("VDR_SCAN_MAX_DEPTH", 64, 8, 1000),
                   time_budget=_env_int("VDR_SCAN_TIME", 120, 10, 1800),
                   decode_mb=_env_int("VDR_SCAN_DECODE_MB", 256, 16, 4096))

    def as_json(self) -> dict:
        return asdict(self)

    @classmethod
    def from_json(cls, d: dict | None) -> "Policy":
        if not isinstance(d, dict):
            return cls()
        known = {f.name for f in fields(cls)}
        p = cls(**{k: v for k, v in d.items() if k in known})
        # values come from our own API or worker, but they reach the sandbox as text: keep them sane
        for f in fields(cls):
            v = getattr(p, f.name)
            if f.name == "waive":
                p.waive = [str(x)[:120] for x in v][:50] if isinstance(v, list) else []
            elif not isinstance(v, int) or isinstance(v, bool) or v <= 0:
                setattr(p, f.name, getattr(cls(), f.name))
        return p


# ------------------------------------------------------------------ holds
# Each hold says which engine held the file, a code, whether an admin may release it, and whether the
# person who sent it is told why. Threats are never explained to the sender: an outside uploader sees
# only "Being checked" (Ram's brief, 23 Nov). Problems the sender can fix (a wrong type, a damaged file,
# too many pages) are told to them, as before.
ENGINES = {
    "clamav": "ClamAV",
    "yara": "YARA rules",
    "macros": "Office macros (olevba)",
    "active": "Active content",
    "type": "Type policy",
    "limits": "Limits",
    "structure": "Structure",
}
# code -> (engine, releasable, the sender is told)
HOLDS = {
    "virus": ("clamav", False, False),
    "scan_limits": ("clamav", False, False),
    "yara": ("yara", True, False),
    "exe": ("yara", True, False),
    "macro": ("macros", True, False),
    "link": ("active", True, False),
    "encrypted": ("structure", False, False),
    "polyglot": ("type", False, True),
    "type": ("type", False, True),
    "archive": ("type", False, True),
    "limits": ("limits", False, True),
    "damaged": ("structure", False, True),
}


def hold_info(code: str, rule: str | None = None) -> dict:
    engine, releasable, tell = HOLDS.get(code, ("structure", False, True))
    out = {"code": code, "engine": engine, "engine_name": ENGINES[engine], "releasable": releasable, "tell": tell}
    if rule:
        out["rule"] = rule[:120]
    return out


# ------------------------------------------------------------------ declared types
# What a browser or a script may say a file is, by canonical type (pipeline.TYPES). The declared type is
# a claim like the name: the content decides. A claim that names another type is refused, with a plain
# reason; no claim, or the generic one, is fine. Lists checked against what Chrome, Safari, Firefox and
# Edge send on macOS and Windows (CSV is sent as Excel's type on Windows with Office installed).
GENERIC_MIME = {"", "application/octet-stream", "binary/octet-stream", "application/x-download", "application/download"}
_OOXML_ZIP = ("application/zip", "application/x-zip-compressed")
MIME: dict[str, tuple[str, ...]] = {
    "pdf": ("application/pdf", "application/x-pdf", "application/acrobat"),
    "docx": ("application/vnd.openxmlformats-officedocument.wordprocessingml.document", "application/msword", *_OOXML_ZIP),
    "docm": ("application/vnd.ms-word.document.macroenabled.12", "application/msword", *_OOXML_ZIP),
    "dotx": ("application/vnd.openxmlformats-officedocument.wordprocessingml.template", "application/msword", *_OOXML_ZIP),
    "xlsx": ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "application/vnd.ms-excel", *_OOXML_ZIP),
    "xlsm": ("application/vnd.ms-excel.sheet.macroenabled.12", "application/vnd.ms-excel", *_OOXML_ZIP),
    "xltx": ("application/vnd.openxmlformats-officedocument.spreadsheetml.template", "application/vnd.ms-excel", *_OOXML_ZIP),
    "pptx": ("application/vnd.openxmlformats-officedocument.presentationml.presentation", "application/vnd.ms-powerpoint", *_OOXML_ZIP),
    "pptm": ("application/vnd.ms-powerpoint.presentation.macroenabled.12", "application/vnd.ms-powerpoint", *_OOXML_ZIP),
    "ppsx": ("application/vnd.openxmlformats-officedocument.presentationml.slideshow", "application/vnd.ms-powerpoint", *_OOXML_ZIP),
    "potx": ("application/vnd.openxmlformats-officedocument.presentationml.template", "application/vnd.ms-powerpoint", *_OOXML_ZIP),
    "doc": ("application/msword", "application/vnd.ms-word"),
    "dot": ("application/msword", "application/vnd.ms-word"),
    "xls": ("application/vnd.ms-excel", "application/msexcel", "application/x-msexcel", "application/x-excel"),
    "xlt": ("application/vnd.ms-excel", "application/msexcel"),
    "ppt": ("application/vnd.ms-powerpoint", "application/mspowerpoint", "application/powerpoint"),
    "pps": ("application/vnd.ms-powerpoint", "application/mspowerpoint"),
    "odt": ("application/vnd.oasis.opendocument.text",),
    "ods": ("application/vnd.oasis.opendocument.spreadsheet",),
    "odp": ("application/vnd.oasis.opendocument.presentation",),
    "rtf": ("application/rtf", "text/rtf", "application/x-rtf", "text/richtext"),
    "txt": ("text/plain",),
    "md": ("text/markdown", "text/x-markdown", "text/plain", "text/x-web-markdown"),
    "csv": ("text/csv", "text/plain", "application/csv", "text/x-csv", "application/vnd.ms-excel", "text/comma-separated-values"),
    "tsv": ("text/tab-separated-values", "text/plain", "text/tsv"),
    "png": ("image/png", "image/x-png"),
    "jpg": ("image/jpeg", "image/jpg", "image/pjpeg"),
    "tiff": ("image/tiff", "image/tif"),
    "webp": ("image/webp",),
    "gif": ("image/gif",),
    "bmp": ("image/bmp", "image/x-bmp", "image/x-ms-bmp"),
    "heic": ("image/heic", "image/heif", "image/heic-sequence", "image/heif-sequence"),
}


def mime_ok(kind: str, declared: str | None) -> bool:
    """Whether the declared type fits the type the name gives. Parameters (";charset=...") are ignored."""
    d = (declared or "").split(";", 1)[0].strip().lower()
    return d in GENERIC_MIME or d in MIME.get(kind, ())
