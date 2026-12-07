"""The box editor's engine as package T calls it (interface 1: ~/Work/surge-dataroom-briefs/BOXEDIT_API.md).

T owns the routes (pdfedit_api.py) and checks who may edit; this module reads through the connection T
passes, so row-level security still applies, and writes only through the database functions of migration
052 and add_version.

The model: an edit session works on a base version's PDF (the checked copy readers get pages of). When the
current version was made by the box editor, the base is that edit's base and the session starts with its
operations, so every edit is one replay from the base, never an edit of an edit (plan 3.1). The browser holds
the list of operations; preview, undo and save take the whole list, and nothing is kept between requests here.
"""
from __future__ import annotations

import hashlib
import json
import secrets
import tempfile
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path

from psycopg.types.json import Jsonb

from . import pdfblocks, pdffonts, pdfwrite, warm
from .crypto import decrypt_bytes, encrypt_bytes
from .pdfwrite import Refused

FORMAT = pdfwrite.FORMAT
ENGINE = pdfwrite.ENGINE
VERSION = 1                              # of this interface (BOXEDIT_API.md)
MAX_PX = 4000                            # longest side of a preview image
__all__ = ["Refused", "Preview", "open_edit", "page_blocks", "preview", "undo", "save_version", "list_fonts",
           "validate_ops", "engine_key", "make_maps", "ENGINE", "FORMAT"]


@dataclass
class Preview:
    png: bytes
    blocks: dict
    report: list
    timings: dict


def engine_key(lib: pdffonts.Library | None = None) -> str:
    """The engine a stored block map was made with: our code and the font library (matches depend on it)."""
    lib = lib or pdffonts.library()
    return f"{ENGINE}+{lib.hash}"


def validate_ops(ops) -> list[dict]:
    return pdfwrite.normalise(ops)


def undo(ops: list) -> list:
    return list(ops[:-1])


# ----------------------------------------------------------------------------------------------- reading
def _file(c, file_id: str) -> dict:
    cur = c.execute("""select f.id, f.room_id, f.version, f.status, fo.kind as orig_kind,
                              e.base_version as edit_base, l.payload as edit_payload
                       from file f
                       left join file_original fo on fo.file_id = f.id and fo.version = f.version
                       left join pdf_edit_version e on e.file_id = f.id and e.version = f.version
                       left join file_layer l on l.id = e.layer_id
                       where f.id = %s and f.status not in ('removed', 'blocked', 'checking')""", (file_id,))
    row = cur.fetchone()
    if row is None:
        raise Refused("not_pdf", "No such file")
    f = row if isinstance(row, dict) else dict(zip([d.name for d in cur.description], row))
    if f["orig_kind"] not in (None, "pdf"):
        raise Refused("not_pdf", "This file opens in the Office editor")
    return f


def _version_row(c, file_id: str, version: int) -> dict:
    cur = c.execute("select storage_key, wrapped_key, aad, pages from file_version where file_id = %s and version = %s",
                    (file_id, version))
    row = cur.fetchone()
    if row is None:
        raise Refused("not_pdf", f"No version {version}")
    return row if isinstance(row, dict) else dict(zip([d.name for d in cur.description], row))


def base_pdf(c, store, master, file_id: str, version: int) -> bytes:
    """The PDF the operations replay on: the version's checked copy, through the warm cache (plan 17)."""
    v = _version_row(c, file_id, version)
    return warm.plain(store, master, v["storage_key"], bytes(v["wrapped_key"]), v["aad"])


def open_edit(c, store, master, file_id: str) -> dict:
    f = _file(c, file_id)
    base = f["edit_base"] or f["version"]
    ops = (f["edit_payload"] or {}).get("ops", []) if f["edit_base"] else []
    v = _version_row(c, file_id, base)
    return {"file": str(f["id"]), "version": f["version"], "base_version": base, "pages": v["pages"],
            "engine": ENGINE, "format": FORMAT, "ops": ops}


# ------------------------------------------------------------------------------------------- block maps
_MAPS: "OrderedDict[tuple, dict]" = OrderedDict()
_MAPS_LOCK = threading.Lock()
_MAPS_MAX = 32


def map_key(file_id: str, version: int, engine: str) -> str:
    return f"files/{file_id}/boxedit/v{version}-{hashlib.sha256(engine.encode()).hexdigest()[:16]}.json"


def _seal(store, master, key: str, data: bytes) -> None:
    wrapped, blob = encrypt_bytes(data, master, key)
    store.put(key, len(wrapped).to_bytes(2, "big") + wrapped + blob)


def _unseal(store, master, key: str) -> bytes:
    raw = store.get(key)
    k = int.from_bytes(raw[:2], "big")
    return decrypt_bytes(raw[2 + k:], master, raw[2:2 + k], key)


def stored_maps(c, store, master, file_id: str, version: int, engine: str) -> dict[int, dict] | None:
    """The whole document's block maps made by the job, or None while there are none for this engine."""
    ck = (file_id, version, engine)
    with _MAPS_LOCK:
        got = _MAPS.get(ck)
        if got is not None:
            _MAPS.move_to_end(ck)
            return got
    row = c.execute("select storage_key from pdf_block_map where file_id = %s and version = %s and engine = %s",
                    (file_id, version, engine)).fetchone()
    if row is None:
        return None
    key = row["storage_key"] if isinstance(row, dict) else row[0]
    try:
        maps = {m["page"]: m for m in json.loads(_unseal(store, master, key))["pages"]}
    except (OSError, ValueError, KeyError):
        return None
    with _MAPS_LOCK:
        _MAPS[ck] = maps
        while len(_MAPS) > _MAPS_MAX:
            _MAPS.popitem(last=False)
    return maps


def make_maps(c, store, master, file_id: str, version: int, pages: set[int] | None, queue: bool = True) -> dict[int, dict]:
    """Block maps for these pages (None: all): stored ones when the job has run, else made now (and the job
    queued, so the next request finds them)."""
    lib = pdffonts.library()
    eng = engine_key(lib)
    got = stored_maps(c, store, master, file_id, version, eng)
    if got is not None:
        return got if pages is None else {p: got[p] for p in pages if p in got}
    pdf = base_pdf(c, store, master, file_id, version)
    maps = {m["page"]: m for m in pdfblocks.document_map(pdf, sorted(pages) if pages else None, lib)}
    if queue:
        c.execute("select block_map_queue(%s, %s, %s)", (file_id, version, eng))
    return maps


def page_blocks(c, store, master, file_id: str, base_version: int, page: int) -> dict:
    maps = make_maps(c, store, master, file_id, base_version, {page})
    if page not in maps:
        raise Refused("unknown_block", f"there is no page {page}")
    return pdfblocks.public(maps[page])


# --------------------------------------------------------------------------------------------- preview
def preview(c, store, master, file_id: str, base_version: int, page: int, ops, scale: float = 2.0) -> Preview:
    t0 = time.perf_counter()
    ops = pdfwrite.normalise(ops)
    if not isinstance(scale, (int, float)) or not scale > 0:
        raise Refused("bad_op", "scale is a positive number")
    pdf = base_pdf(c, store, master, file_id, base_version)
    touched = pdfwrite.pages_of(ops)
    maps = make_maps(c, store, master, file_id, base_version, touched | {page})
    if page not in maps:
        raise Refused("unknown_block", f"there is no page {page}")
    # at most MAX_PX on the page's longer side, whatever T asks for (a small page at a wide preview)
    scale = min(float(scale), MAX_PX / max(1.0, *maps[page]["size"]))
    t1 = time.perf_counter()
    if page in touched:
        res = pdfwrite.apply(pdf, ops, maps=maps, only_page=page, subset=False)
        img = pdfwrite.png(res.pdf, 1, scale)
        blocks = pdfwrite.state_map(maps[page], ops, res)
        report, timings = res.report, res.timings
    else:
        img = pdfwrite.png(pdf, page, scale)
        blocks, report, timings = maps[page], [], {}
    t2 = time.perf_counter()
    return Preview(img, pdfblocks.public(blocks), report,
                   {**{k: round(v, 4) for k, v in timings.items()}, "maps": round(t1 - t0, 4), "all": round(t2 - t0, 4)})


# ---------------------------------------------------------------------------------------------- saving
def ops_hash(ops: list[dict]) -> bytes:
    return hashlib.sha256(json.dumps(ops, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).digest()


def save_version(db, uid: str, settings, store, master, file_id: str, base_version: int, ops, note: str | None = None,
                 expect_version: int | None = None, timings: dict | None = None) -> dict:
    """Replay, check, and add the result as a new version with its layer. See BOXEDIT_API.md."""
    from fastapi import HTTPException

    from . import gate, pipeline
    t0 = time.perf_counter()
    ops = pdfwrite.normalise(ops)
    if not ops:
        raise Refused("bad_op", "nothing to save")
    with db.tx(uid) as c:
        f = _file(c, file_id)
        if not c.execute("select can_in_room('files.edit', %s) as ok", (f["room_id"],)).fetchone()["ok"]:
            raise HTTPException(403, "Your role cannot edit files")
        if expect_version is not None and f["version"] != expect_version:
            raise Refused("stale", "Someone added a newer version while you were editing. Your changes were not saved over it.")
        if base_version != (f["edit_base"] or f["version"]):
            raise Refused("stale", "This edit started from another version")
        pdf = base_pdf(c, store, master, file_id, base_version)
        maps = make_maps(c, store, master, file_id, base_version, pdfwrite.pages_of(ops))
    t1 = time.perf_counter()
    res = pdfwrite.apply(pdf, ops, maps=maps, check=True, subset=True)
    t2 = time.perf_counter()
    lib = pdffonts.library()
    pinned = {}
    for e in res.report:
        for fid in e.get("fonts", []):
            lf = lib.get(fid)
            if lf is not None:
                pinned[fid] = lf.sha
    spool = Path(settings.convert_dir) if settings.convert_dir else None
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "edited.pdf"
        src.write_bytes(res.pdf)
        try:
            report, clean = pipeline.process(src, "edited.pdf", Path(tmp), spool, clamd=settings.clamd_socket)
        except pipeline.Blocked as b:
            raise HTTPException(400, f"Not saved: {b}") from None
        t3 = time.perf_counter()
        data = clean.read_bytes()
        pdf_key = f"files/{file_id}/{secrets.token_hex(8)}.pdf"
        wrapped, blob = encrypt_bytes(data, master, pdf_key)
        store.put(pdf_key, blob)
        payload = {"format": FORMAT, "engine": ENGINE, "ops": ops, "fonts": pinned,
                   "report": [{k: v for k, v in e.items() if k != "check"} for e in res.report]}
        with db.tx(uid) as c:
            v = c.execute("select add_version(%s, %s, %s, %s, %s, %s, %s, %s, 'edit', %s) as v",
                          (file_id, report.pages, len(data), bytes.fromhex(report.sha256), pdf_key, wrapped, pdf_key,
                           Jsonb({**report.as_json(), "edited": "pdf_ops"}), (note or "").strip() or None)).fetchone()["v"]
            if expect_version is not None and v != expect_version + 1:
                raise Refused("stale", "Someone added a newer version while you were editing. Your changes were not saved over it.")
            gate.record_gate(c, store, master, file_id, v, report)
            layer = c.execute("select pdf_ops_save(%s, %s, %s, %s, %s) as id",
                              (file_id, base_version, v, Jsonb(payload), ops_hash(ops))).fetchone()["id"]
        warm.keep_plain(pdf_key, wrapped, data)
    t4 = time.perf_counter()
    if timings is not None:
        timings.update(read=t1 - t0, replay=t2 - t1, check_file=t3 - t2, store=t4 - t3, total=t4 - t0, **{f"replay_{k}": v for k, v in res.timings.items()})
    return {"version": v, "layer": str(layer), "pages": report.pages, "report": res.report}


# ------------------------------------------------------------------------------------------------ fonts
def list_fonts(c, store, master, file_id: str, base_version: int, query: str | None = None, limit: int = 200) -> dict:
    lib = pdffonts.library()
    maps = make_maps(c, store, master, file_id, base_version, None)
    doc, seen = [], set()
    for p in sorted(maps):
        for fnt in maps[p]["fonts"]:
            if fnt["key"] in seen:
                continue
            seen.add(fnt["key"])
            doc.append({k: v for k, v in fnt.items() if k not in ("key", "problem")})
    q = (query or "").strip().lower()
    fams: dict[str, dict] = {}
    for lf in lib.fonts:
        if q and q not in lf.family.lower():
            continue
        e = fams.setdefault(lf.family, {"family": lf.family, "class": lf.cls, "styles": [], "ids": {}})
        e["styles"].append(lf.style)
        e["ids"][lf.style] = lf.id
    out = []
    for fam in sorted(fams, key=str.lower)[:max(1, min(limit, 5000))]:
        e = fams[fam]
        reg = e["ids"].get("Regular") or next(iter(e["ids"].values()))
        out.append({"id": reg, "family": fam, "class": e["class"], "styles": sorted(set(e["styles"])), "ids": e["ids"]})
    return {"document": doc, "library": out}
