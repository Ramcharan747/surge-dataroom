"""Renditions: what a person is served, built from a version's immutable original plus an ordered list of
layers (plan sections 1, 3, 4 and 15; Package F). Disposable and content-addressed: the same key always
gives the same bytes, so an evicted rendition is built again and is pixel for pixel what was served.

    key     sha256 of the engine, the original (file, version, storage key: an original is never
            rewritten, 038) and each layer's content hash, in order. rendition_key() in SQL (044) is the
            same function; a row whose key does not match its recipe is never built.
    build   the marks of every redaction layer resolved to boxes on the base version (anchors.py; a mark
            on its own base version keeps the boxes it was drawn as), then redact_pdf.apply (package D),
            whose verification gate must pass for every page or nothing is produced. Per page: only
            pages a layer touches are built; every other page is main's page, by reference.
    stored  the "patch": the rendition with every untouched page emptied (only the built pages and the
            document's own cleaned dictionary remain), encrypted, under a key of its own per build. The
            page map lists the built pages and the sha256 of the whole rendition.
    read    the patch with the original's untouched pages put back in (pikepdf), cleaned as the engine
            cleans a file, and written the same way, so the bytes are exactly the ones the build proved:
            at build time every page of the put-together file must draw from exactly the same objects as
            the verified file (copies.page_prints) and the document dictionary must be the same, or the
            whole rendition is stored instead. On every read the sha256 is compared with the record.

What a reader calls (Package G owns the call sites):

    renditions.read(db, uid, file_id, rendition_id, store=, master=)   -> bytes (the PDF), waiting up to
        WAIT seconds for a build; Pending when it is still being built, Unavailable when the caller may
        not have it or it failed. Main (main_rendition) is the version's own PDF, through rendition_blob.
    renditions.cache_key(content_key)                                   -> the key for copies.clean_render

The worker side (renditions_jobs.py): build(c, ctx, rendition_id), build_state(c, ctx, state_id),
rebase(c, ctx, branch_id, version), copy(c, ctx, job) for marked copies of a rendition.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pikepdf
import pypdfium2 as pdfium
import pypdfium2.version as _pdfium_version

from . import anchors, copies, redact, redact_pdf, verify, warm
from .crypto import decrypt_bytes, encrypt_bytes

MAIN = "00000000-0000-0000-0000-000000000000"
FORMAT = 1                                    # of the patch, the page map and the assembly below
ENGINE = "|".join([
    f"renditions/{FORMAT}",
    redact_pdf.ENGINE,
    f"anchors/{anchors.VERSION}",
    f"pikepdf/{pikepdf.__version__}",
    f"qpdf/{pikepdf.__libqpdf_version__}",
    f"pdfium/{_pdfium_version.PDFIUM_INFO}",
])
WAIT = float(os.environ.get("VDR_RENDITION_WAIT", "2.5"))     # as api.PREP_WAIT: a reader waits this long for a build
HASH_WIDTH = copies.WIDTH                     # pixel hash per page at the width every copy is built at
SAVE = dict(deterministic_id=True, object_stream_mode=pikepdf.ObjectStreamMode.generate, compress_streams=True,
            linearize=False, fix_metadata_version=False)


class Pending(Exception):
    """Still being built after the wait. The caller answers "being prepared" and asks again."""


class Unavailable(Exception):
    """Not for this caller, or it cannot be built (the reason is in the record). Never main instead."""


class Fail(Exception):
    """A build that will fail the same way every time (a mark that cannot be placed, a check that does not
    pass, a layer the engine does not build). The rendition is marked failed with the reason."""


# =============================================================================================== keys
def layer_hash(kind: str, payload: dict) -> bytes:
    """file_layer.content_hash: sha256 of the kind and the payload as canonical JSON. Whoever writes a layer
    (Packages G, H, I, Q) computes it with this; the builder recomputes it and refuses a layer that differs."""
    body = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(b"vdr-layer/1\0" + kind.encode() + b"\0" + body.encode()).digest()


def original_id(file_id: str, version: int, storage_key: str) -> bytes:
    return hashlib.sha256(f"{file_id}/{version}/{storage_key}".encode()).digest()


def content_key(engine: str, file_id: str, version: int, storage_key: str, layer_hashes) -> bytes:
    """The same bytes as rendition_key() in SQL (044)."""
    h = hashlib.sha256()
    h.update(b"vdr-rendition/1\0" + engine.encode() + b"\0" + original_id(file_id, version, storage_key))
    for lh in layer_hashes:
        lh = bytes(lh)
        if len(lh) != 32:
            raise ValueError("a layer hash is a sha256")
        h.update(lh)
    return h.digest()


def cache_key(content: bytes) -> str:
    """The key copies.clean_render (and anything else per rendition) caches drawn pages under: the same as
    lines.cache_key (it was "rendition:" here and "rendition/" there, so each rendition was cached twice)."""
    return "rendition/" + bytes(content).hex()


# ============================================================================================ marks
@dataclass
class Resolved:
    boxes: list = field(default_factory=list)       # redact.Box, in layer then mark order
    strings: list = field(default_factory=list)     # rule terms, checked for everywhere in the output
    report: dict = field(default_factory=dict)      # the carry report: counts and one line per mark (no text)

    @property
    def held(self) -> bool:
        return bool(self.report.get("lost") or self.report.get("ambiguous"))


class _Pages:
    """What anchors need of a version, made only when a mark needs it: the text of every page, and pages
    drawn in grey for area marks."""

    def __init__(self, pdf: bytes, source: tuple | None):
        self.pdf, self.source = pdf, source
        self._text = None
        self._n = None
        self._grey: dict[int, np.ndarray] = {}

    @property
    def count(self) -> int:
        if self._n is None:
            with copies._pdfium:
                doc = pdfium.PdfDocument(self.pdf)
                self._n = len(doc)
                doc.close()
        return self._n

    def text(self) -> anchors.Text:
        if self._text is None:
            if self.source is not None:
                lays = [(n, warm.layout(self.source, n, False, lambda n=n: redact.text_layout(self.pdf, n)))
                        for n in range(1, self.count + 1)]
            else:
                lays = list(redact.text_layouts(self.pdf, range(1, self.count + 1)))
            self._text = anchors.Text(lays)
        return self._text

    def region(self, page: int, rect) -> tuple | None:
        if not 1 <= page <= self.count:
            return None
        g = self._grey.get(page)
        if g is None:
            g = copies.render_page(self.pdf, page, copies.WIDTH).mean(axis=2).round().astype(np.uint8)
            self._grey[page] = g
        h, w = g.shape
        x, y, rw, rh = rect
        x0, y0 = int(round(x * w)), int(round(y * h))
        x1, y1 = max(x0 + 1, int(round((x + rw) * w))), max(y0 + 1, int(round((y + rh) * h)))
        cut = np.ascontiguousarray(g[y0:y1, x0:x1])
        return cut.shape[1], cut.shape[0], cut.tobytes()


def resolve(pdf: bytes, version: int, layers: list[dict], source: tuple | None = None) -> Resolved:
    """Every mark of every redaction layer, as boxes on `version`. A mark on its own base version keeps the
    boxes it was drawn as; on another version its anchor is resolved (text and rules against the version's
    text, areas by their pixels). A rule runs in full on every version. Anything ambiguous or lost is
    counted and listed, never guessed: the caller holds the branch."""
    pages = _Pages(pdf, source)
    out = Resolved(report={"placed": 0, "moved": 0, "lost": 0, "ambiguous": 0, "rule_places": 0, "marks": []})
    rep = out.report
    for layer in layers:
        if layer["kind"] != "redaction_set":
            raise Fail(f"layer {layer['id']}: {layer['kind']} layers are not built by this engine yet")
        payload = layer["payload"] or {}
        same_base = int(layer["base_version"]) == int(version)
        for i, mark in enumerate(payload.get("marks", [])):
            mid = str(mark.get("id", i))
            anchor = mark.get("anchor") or {}
            kind = anchor.get("kind")
            line = {"layer": str(layer["id"]), "mark": mid, "kind": kind}
            drawn = mark.get("boxes")
            if same_base and drawn and kind != "rule":
                boxes = [redact.Box(int(b[0]), float(b[1]), float(b[2]), float(b[3]), float(b[4])) for b in drawn]
                line.update(status="placed", method="as_drawn", pages=sorted({b.page for b in boxes}))
                out.boxes += boxes
                rep["placed"] += 1
                rep["marks"].append(line)
                continue
            try:
                if kind in ("text", "rule"):
                    res = anchors.resolve(anchor, text=pages.text())
                elif kind == "area":
                    res = anchors.resolve(anchor, pages=range(1, pages.count + 1), region=pages.region)
                elif kind == "cells":
                    res = anchors.Resolution("lost", "cells_not_in_pdf_renditions")
                else:
                    res = anchors.Resolution("lost", f"unknown_anchor_{kind}")
            except ValueError as e:
                res = anchors.Resolution("lost", f"unreadable: {e}"[:120])
            line.update(status=res.status, method=res.method)
            if res.status == "placed":
                boxes = [redact.Box(int(p["page"]), *map(float, b)) for p in res.places for b in p["boxes"]]
                out.boxes += boxes
                line["pages"] = sorted({b.page for b in boxes})
                if kind == "rule":
                    rep["rule_places"] += len(boxes)
                    if anchor.get("term"):
                        out.strings.append(anchor["term"])
                rep["placed"] += 1
                if kind != "rule" and (not same_base or res.method not in ("exact", "same_text", "same_page")):
                    rep["moved"] += 1
            else:
                rep[res.status if res.status in ("lost", "ambiguous") else "lost"] += 1
                if res.count:
                    line["candidates"] = res.count
            rep["marks"].append(line)
    return out


# ========================================================================================= the build
def _scrubbed(pdf_bytes: bytes) -> bytes:
    """The file with only redact_pdf's document cleaning applied: what a rendition with no marks is."""
    with pikepdf.open(io.BytesIO(pdf_bytes)) as pdf:
        redact_pdf._scrub(pdf)
        buf = io.BytesIO()
        pdf.save(buf, **SAVE)
    return buf.getvalue()


def _prints(pdf_bytes: bytes) -> list[str]:
    return copies.page_prints(io.BytesIO(pdf_bytes))


def _root_print(pdf_bytes: bytes) -> str:
    """Everything the document dictionary holds apart from its pages, followed through every object."""
    h = hashlib.sha256()
    with pikepdf.open(io.BytesIO(pdf_bytes)) as pdf:
        seen: set = set()

        def walk(o, depth=0):
            if depth > 64:
                raise ValueError("too deep")
            if isinstance(o, pikepdf.Object) and o.is_indirect:
                og = o.objgen
                if og in seen:
                    h.update(b"@")
                    return
                seen.add(og)
            if isinstance(o, pikepdf.Stream):
                h.update(b"S" + o.read_raw_bytes())
                walk(o.stream_dict, depth + 1)
            elif isinstance(o, pikepdf.Dictionary):
                for k in sorted(o.keys()):
                    if k in ("/Pages", "/Parent", "/Length"):
                        continue
                    h.update(k.encode())
                    walk(o[k], depth + 1)
            elif isinstance(o, pikepdf.Array):
                h.update(b"[%d" % len(o))
                for x in o:
                    walk(x, depth + 1)
            else:
                h.update(repr(o).encode())
        walk(pdf.Root)
    return h.hexdigest()


def make_patch(original: bytes, out: bytes) -> tuple[bytes, dict]:
    """The stored form of a verified rendition `out` of `original`, and its page map. Patch mode keeps only
    the built pages; whole mode (forms, or a proof that does not hold) keeps every page."""
    built_by_print = None
    try:
        base, mine = _prints(_scrubbed(original)), _prints(out)
        if len(base) == len(mine):
            built_by_print = [n for n, (a, b) in enumerate(zip(base, mine), 1) if a != b]
    except Exception:  # noqa: BLE001 - an unreadable structure: keep the whole rendition
        built_by_print = None
    n = len(_prints(out))
    whole = {"v": FORMAT, "mode": "whole", "pages": n, "built": list(range(1, n + 1)),
             "sha256": hashlib.sha256(out).hexdigest(), "bytes": len(out), "patch_bytes": len(out)}
    if built_by_print is None or len(built_by_print) == n:
        return out, whole
    with pikepdf.open(io.BytesIO(out)) as pdf:
        if "/AcroForm" in pdf.Root:               # fields tie widgets on every page to the document: keep it whole
            return out, whole
        built = set(built_by_print)
        for i, page in enumerate(pdf.pages, 1):
            if i in built:
                continue
            for k in list(page.obj.keys()):
                if k not in ("/Type", "/Parent", "/MediaBox"):
                    del page.obj[k]
        buf = io.BytesIO()
        pdf.save(buf, **SAVE)
        patch = buf.getvalue()
    page_map = {"v": FORMAT, "mode": "patch", "pages": n, "built": sorted(built),
                "sha256": "", "bytes": 0, "patch_bytes": len(patch)}
    try:
        whole_bytes = assemble(original, patch, page_map, check=False)
        same = _prints(whole_bytes) == _prints(out) and _root_print(whole_bytes) == _root_print(out)
    except Exception:  # noqa: BLE001
        same = False
    if not same:
        return out, whole
    page_map.update(sha256=hashlib.sha256(whole_bytes).hexdigest(), bytes=len(whole_bytes))
    return patch, page_map


def _put_pages(original: bytes, sub: bytes, built: list[int], targets=()) -> bytes:
    """The original with page built[k] replaced by page k+1 of `sub`, cleaned as redact_pdf cleans a file,
    written the same way every time."""
    with pikepdf.open(io.BytesIO(sub)) as s, pikepdf.open(io.BytesIO(original)) as o:
        if len(s.pages) != len(built) or any(not 1 <= p <= len(o.pages) for p in built):
            raise Unavailable("the stored pages do not fit their original")
        for k, p in enumerate(built):
            o.pages[p - 1] = s.pages[k]
        redact_pdf._scrub(o, targets)
        buf = io.BytesIO()
        o.save(buf, **SAVE)
        return buf.getvalue()


def assemble(original: bytes, patch: bytes, page_map: dict, check: bool = True) -> bytes:
    """The rendition's bytes from its stored form and its original."""
    if page_map.get("mode") == "whole":
        data = patch
    elif page_map.get("mode") == "pages":
        data = _put_pages(original, patch, page_map["built"])
    else:
        built = set(page_map["built"])
        with pikepdf.open(io.BytesIO(patch)) as p, pikepdf.open(io.BytesIO(original)) as o:
            if len(p.pages) != len(o.pages) or len(p.pages) != page_map["pages"]:
                raise Unavailable("the stored rendition does not fit its original")
            for i in range(len(p.pages)):
                if i + 1 not in built:
                    p.pages[i] = o.pages[i]
            redact_pdf._scrub(p)
            buf = io.BytesIO()
            p.save(buf, **SAVE)
            data = buf.getvalue()
    if check and hashlib.sha256(data).hexdigest() != page_map["sha256"]:
        raise Unavailable("the rendition put together is not the one that was verified")
    return data


def page_hashes(pdf: bytes, width: int = HASH_WIDTH) -> list[bytes]:
    """Pixel hash of every page at the standard width (copies.pixel_hash of copies.render_page)."""
    out = []
    with copies._pdfium:
        doc = pdfium.PdfDocument(pdf)
        n = len(doc)
    try:
        for i in range(n):
            with copies._pdfium:
                pg = doc[i]
                pw, _ = pg.get_size()
                img = pg.render(scale=width / pw, rev_byteorder=True).to_numpy()
                pg.close()
            out.append(bytes.fromhex(copies.pixel_hash(np.ascontiguousarray(img[..., :3]))))
    finally:
        with copies._pdfium:
            doc.close()
    return out


class _Whole(Exception):
    """The per-page build cannot stand for the whole file here; build the whole file instead."""


def _sub_pdf(original: bytes, pages: list[int]) -> bytes:
    """Only these pages of the original (resources, annotations and links come along), written fresh."""
    with pikepdf.open(io.BytesIO(original)) as o:
        sub = pikepdf.Pdf.new()
        for p in pages:
            sub.pages.append(o.pages[p - 1])
        buf = io.BytesIO()
        sub.save(buf, **SAVE)
        return buf.getvalue()


def _per_page_possible(original: bytes) -> bool:
    """Forms and optional content (hidden layers) belong to the whole document: those files are built whole."""
    with pikepdf.open(io.BytesIO(original)) as o:
        return "/AcroForm" not in o.Root and "/OCProperties" not in o.Root


def _page_texts(pdf: bytes, pages) -> dict[int, str]:
    out = {}
    with copies._pdfium:
        doc = pdfium.PdfDocument(pdf)
    try:
        for p in pages:
            with copies._pdfium:
                tp = doc[p - 1].get_textpage()
                out[p] = po_normalise(tp.get_text_range())
                tp.close()
    finally:
        with copies._pdfium:
            doc.close()
    return out


def po_normalise(t: str) -> str:
    from . import pdfobjects
    return pdfobjects.normalise(t)


def _build_pages(original: bytes, n: int, boxes: list, strings: list) -> tuple[bytes, bytes, dict, dict, dict]:
    """Plan 3 and 15.3, 4: only the pages a layer touches are built and verified. redact_pdf runs on a file
    of just those pages (its whole ladder and gate, on them); they are put back into the original, and the
    whole file is then checked for what verification does across a file: no target (a string marked
    everywhere it shows) anywhere else in it, in any string, name, stream or annotation, unless it shows
    as text on an untouched page (then it is not a target: "still visible elsewhere", as redact_pdf
    reports it). Raises _Whole when that check finds something, so the whole file is built instead."""
    marked = sorted({int(b.page) for b in boxes})
    index = {p: k + 1 for k, p in enumerate(marked)}
    local = [redact.Box(index[int(b.page)], b.x, b.y, b.w, b.h) for b in boxes]
    sub = _sub_pdf(original, marked)
    t0 = time.perf_counter()
    try:
        r = redact_pdf.apply(sub, local, strings)
    except redact_pdf.NotRedacted as e:
        raise Fail(f"the redaction could not be verified: {e}") from e
    verify.require(r.report.get("verify", {}))
    t1 = time.perf_counter()
    with copies._pdfium:
        doc = pdfium.PdfDocument(sub)
        try:
            rects = redact_pdf._user_rects(doc, local)
            targets, _ = redact_pdf._targets(doc, rects, strings)
        finally:
            doc.close()
    untouched = [p for p in range(1, n + 1) if p not in index]
    texts = _page_texts(original, untouched)
    shown = {t for t in targets if any(t in x for x in texts.values())}
    whole_targets = [t for t in targets if t not in shown and len(t) >= verify.MIN_TARGET]
    out = _put_pages(original, r.pdf, marked, targets)
    if out != _put_pages(original, r.pdf, marked):
        raise _Whole("the document dictionary names a target")       # the read side cleans without the targets
    with pikepdf.open(io.BytesIO(out)) as pk:
        hits = verify._scan_objects(pk, whole_targets)
        left = [k for k in verify.DROPPED_ROOT if k in pk.Root] + (["/Info"] if "/Info" in pk.trailer else [])
        for obj in pk.objects:
            if isinstance(obj, (pikepdf.Dictionary, pikepdf.Stream)):
                left += [k for k in verify.DROPPED_ANYWHERE if k in obj]
                if str(obj.get("/Type", "")) == "/EmbeddedFile":
                    left.append("embedded file")
    if hits or left or out.count(b"startxref") != 1:
        raise _Whole("; ".join((hits + left)[:5]) or "revisions")
    # what is put back must draw every page exactly as verified: built pages from the redacted pages,
    # untouched ones from the original's
    mine, red, base = _prints(out), _prints(r.pdf), _prints(_scrubbed(original))
    if [mine[p - 1] for p in marked] != red or any(mine[p - 1] != base[p - 1] for p in untouched):
        raise _Whole("the pages put back do not draw as verified")
    t2 = time.perf_counter()
    elsewhere = list(r.report.get("still_visible_elsewhere", []))
    for t in sorted(shown):
        elsewhere.append({"text": t, "pages": [p for p, x in texts.items() if t in x][:20]})
    pages = {str(marked[int(p) - 1]): {"mode": v.get("mode"), "ms": v.get("ms")} for p, v in (r.report.get("pages") or {}).items()}
    report = {"clean": True, "engine": ENGINE, "scope": "pages", "marked_pages": r.report.get("marked_pages", 0),
              "native_pages": r.report.get("native_pages", 0), "fallback_pages": r.report.get("fallback_pages", 0),
              "targets": len(targets), "targets_checked_across_file": len(whole_targets), "still_visible_elsewhere": elsewhere,
              "pages": pages, "attempts": len(r.report.get("attempts", [])), "redact_ms": r.report.get("ms", {}),
              "whole_file_check_ms": round((t2 - t1) * 1000, 1)}
    page_map = {"v": FORMAT, "mode": "pages", "pages": n, "built": marked,
                "sha256": hashlib.sha256(out).hexdigest(), "bytes": len(out), "patch_bytes": len(r.pdf)}
    return out, r.pdf, page_map, report, {"redact_and_verify": round((t1 - t0) * 1000, 1)}


@dataclass
class Built:
    pdf: bytes                  # the rendition
    stored: bytes               # what goes in the cache (patch or whole)
    page_map: dict
    verify_report: dict
    resolved: Resolved
    ms: dict


def build_bytes(original: bytes, version: int, layers: list[dict], source: tuple | None = None) -> Built:
    """Original plus layers to a verified rendition. Pure: no database, no store. Raises Fail."""
    t0 = time.perf_counter()
    res = resolve(original, version, layers, source)
    t1 = time.perf_counter()
    if res.held:
        raise Fail(f"{res.report['lost']} mark(s) lost and {res.report['ambiguous']} ambiguous on v{version}")
    paged, why_whole = None, None
    if res.boxes:
        n = len(_prints(original))
        if len({int(b.page) for b in res.boxes}) < n and _per_page_possible(original):
            try:
                paged = _build_pages(original, n, res.boxes, res.strings)
            except _Whole as e:
                why_whole = str(e)
    if paged is not None:
        out, stored, page_map, report, _ = paged
        t2 = time.perf_counter()
    elif res.boxes:
        try:
            r = redact_pdf.apply(original, res.boxes, res.strings)
        except redact_pdf.NotRedacted as e:
            raise Fail(f"the redaction could not be verified: {e}") from e
        ver = r.report.get("verify", {})
        verify.require(ver)                                  # the gate: redact_pdf already raised if not, checked again here
        out = r.pdf
        report = {"clean": True, "engine": ENGINE, "marked_pages": r.report.get("marked_pages", 0),
                  "native_pages": r.report.get("native_pages", 0), "fallback_pages": r.report.get("fallback_pages", 0),
                  "targets": r.report.get("targets", 0), "still_visible_elsewhere": r.report.get("still_visible_elsewhere", []),
                  "pages": {str(p): {"mode": v.get("mode"), "ms": v.get("ms")} for p, v in (r.report.get("pages") or {}).items()},
                  "checks": {k: ver.get("doc", {}).get(k) for k in ("pages", "revision", "clean")},
                  "attempts": len(r.report.get("attempts", [])), "redact_ms": r.report.get("ms", {})}
    else:
        out = _scrubbed(original)
        report = {"clean": True, "engine": ENGINE, "marked_pages": 0, "native_pages": 0, "fallback_pages": 0, "targets": 0}
    if paged is None:
        if res.boxes:
            report["scope"] = "file"
            if why_whole:
                report["whole_because"] = why_whole[:300]
        t2 = time.perf_counter()
        stored, page_map = make_patch(original, out)
        if page_map["mode"] == "whole":
            page_map["sha256"] = hashlib.sha256(out).hexdigest()
    page_map["fallback"] = sorted(int(p) for p, v in report.get("pages", {}).items() if v.get("mode") == "fallback")
    t3 = time.perf_counter()
    ms = {"resolve": round((t1 - t0) * 1000, 1), "redact_and_verify": round((t2 - t1) * 1000, 1),
          "patch": round((t3 - t2) * 1000, 1), "total": round((t3 - t0) * 1000, 1)}
    report["ms"] = ms
    return Built(out, stored, page_map, report, res, ms)


# ============================================================================== the worker's side
def _row(c, sql, args=()):
    cur = c.execute(sql, args)
    row = cur.fetchone()
    if row is None:
        return None
    return dict(zip([d.name for d in cur.description], row))


def _rows(c, sql, args=()):
    cur = c.execute(sql, args)
    names = [d.name for d in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


def _layers(c, ids) -> list[dict]:
    rows = {str(r["id"]): r for r in _rows(c, "select id, file_id, base_version, branch_id, kind, ord, payload, content_hash, enabled "
                                               "from file_layer where id = any(%s::uuid[])", (list(ids),))}
    out = []
    for i in ids:
        r = rows.get(str(i))
        if r is None:
            raise Fail(f"layer {i} is missing")
        if bytes(r["content_hash"]) != layer_hash(r["kind"], r["payload"]):
            raise Fail(f"layer {i}: its content hash is not the hash of its content")
        out.append(r)
    return out


def _original(c, ctx, file_id, version) -> tuple[dict, bytes]:
    fv = _row(c, "select storage_key, wrapped_key, aad from file_version where file_id = %s and version = %s", (file_id, version))
    if fv is None:
        raise Fail(f"there is no version {version}")
    data = warm.plain(ctx.store, ctx.master, fv["storage_key"], bytes(fv["wrapped_key"]), fv["aad"])
    return fv, data


def _blob_key(file_id, content: bytes) -> str:
    return f"renditions/{file_id}/{bytes(content).hex()}/{uuid.uuid4().hex}.bin"


def build(c, ctx, rendition_id: str) -> dict:
    """Build a rendition's cache entry (worker; `c` is an autocommit connection as vdr_worker). Nothing when
    it is cached already. A rebuild after eviction must give the bytes the record names; if it does not,
    nothing is stored and the rendition is failed (never served something else under its key)."""
    t0 = time.perf_counter()
    rn = _row(c, "select * from rendition where id = %s", (rendition_id,))
    if rn is None:
        raise Fail("no such rendition")
    if rn["blob_key"] is not None:
        return {"cached": True}
    if rn["engine"] != ENGINE:
        raise Fail(f"made for engine {rn['engine']}, this worker is {ENGINE}")
    layers = _layers(c, rn["layers"])
    fv, original = _original(c, ctx, rn["file_id"], rn["base_version"])
    key = content_key(ENGINE, str(rn["file_id"]), rn["base_version"], fv["storage_key"], [l["content_hash"] for l in layers])
    if key != bytes(rn["content_key"]):
        raise Fail("the rendition's key is not the key of its recipe")
    if rn["status"] != "ready":
        c.execute("update rendition set status = 'building' where id = %s and status in ('queued', 'building')", (rendition_id,))
    try:
        b = build_bytes(original, rn["base_version"], layers, (fv["storage_key"], bytes(fv["wrapped_key"])))
    except Fail as e:
        c.execute("update rendition set status = 'failed', verify_report = %s where id = %s and blob_key is null",
                  (json.dumps({"clean": False, "engine": ENGINE, "reason": str(e)[:500]}), rendition_id))
        raise
    record = rn["page_map"]
    if record and record.get("sha256") and record["sha256"] != b.page_map["sha256"]:
        c.execute("update rendition set status = 'failed', verify_report = verify_report || %s where id = %s",
                  (json.dumps({"rebuild_differs": True}), rendition_id))
        raise Fail("a rebuild did not give the bytes that were served under this key")
    bkey = _blob_key(rn["file_id"], key)
    wrapped, enc = encrypt_bytes(b.stored, ctx.master, bkey)
    ctx.store.put(bkey, enc)
    with c.transaction():
        c.execute("select pg_advisory_xact_lock(hashtext('rendition' || %s))", (str(rendition_id),))
        now = _row(c, "select blob_key from rendition where id = %s for update", (rendition_id,))
        if now["blob_key"] is not None:                       # another build stored it first: keep theirs
            ctx.store.delete(bkey)
            return {"cached": True}
        c.execute("""update rendition set blob_key = %s, blob_wrapped = %s, blob_aad = %s, blob_at = now(), blob_bytes = %s,
                       used_at = now(), status = 'ready', ready_at = coalesce(ready_at, now()), pages = %s, page_map = %s,
                       verify_report = case when page_map is null then %s else verify_report end
                     where id = %s""",
                  (bkey, wrapped, bkey, len(enc), b.page_map["pages"], json.dumps(b.page_map), json.dumps(b.verify_report), rendition_id))
    warm.cache.put(("rendition", key.hex()), b.pdf)
    t1 = time.perf_counter()
    if not rn["page_hashes"]:
        # once, after the entry is ready (a reader waits only for the bytes). A rebuild has already proved
        # the same sha256 as the record, so the same bytes and the same pixels; it is not drawn again.
        c.execute("update rendition set page_hashes = %s where id = %s and page_hashes is null", (page_hashes(b.pdf), rendition_id))
    t2 = time.perf_counter()
    from . import rcache
    evicted = rcache.enforce(c, ctx.store)
    return {"built": True, "ms": {**b.ms, "store": round((t1 - t0) * 1000 - b.ms["total"], 1), "hashes": round((t2 - t1) * 1000, 1)},
            "page_map": b.page_map, "evicted": len(evicted)}


def worker_pdf(c, ctx, rendition_id: str) -> bytes:
    """A rendition's bytes for the worker (marked copies of it, its text): from the cache, else built now."""
    rn = _row(c, "select * from rendition where id = %s", (rendition_id,))
    if rn is None:
        raise Fail("no such rendition")
    for _ in range(3):
        if rn["blob_key"] is None:
            build(c, ctx, rendition_id)
            rn = _row(c, "select * from rendition where id = %s", (rendition_id,))
        fv = _row(c, "select storage_key, wrapped_key, aad from file_version where file_id = %s and version = %s",
                  (rn["file_id"], rn["base_version"]))
        try:
            return _assembled(ctx.store, ctx.master, rn["blob_key"], bytes(rn["blob_wrapped"]), rn["blob_aad"],
                              fv["storage_key"], bytes(fv["wrapped_key"]), fv["aad"], bytes(rn["content_key"]), rn["page_map"])
        except FileNotFoundError:                                 # evicted between the read and the open
            rn = _row(c, "select * from rendition where id = %s", (rendition_id,))
    raise Fail("the rendition kept being evicted")


def _assembled(store, master, pkey, pwrapped, paad, bkey, bwrapped, baad, content: bytes, page_map: dict) -> bytes:
    def make() -> bytes:
        patch = decrypt_bytes(store.get(pkey), master, pwrapped, paad)
        if page_map.get("mode") == "whole":
            if hashlib.sha256(patch).hexdigest() != page_map["sha256"]:
                raise Unavailable("the stored rendition is not the one that was verified")
            return patch
        return assemble(warm.plain(store, master, bkey, bwrapped, baad), patch, page_map)
    return warm.cache.get(("rendition", bytes(content).hex()), make)


# ------------------------------------------------------------------------------------ branches
def build_state(c, ctx, state_id: str, auto: bool = False) -> dict:
    """A branch draft: resolve its marks on its base (the carry report), hold it when any is lost or
    ambiguous, else find or make its rendition by content, build it, and give the branch a spare when it
    has an audience. A rebase draft (auto) of a branch that follows main then goes live on its own."""
    st = _row(c, "select * from branch_state where id = %s", (state_id,))
    if st is None or st["status"] not in ("draft", "needs_approval"):
        return {"skipped": st["status"] if st else "missing"}
    layers = _layers(c, st["layers"])
    fv, original = _original(c, ctx, st["file_id"], st["base_version"])
    try:
        res = resolve(original, st["base_version"], layers, (fv["storage_key"], bytes(fv["wrapped_key"])))
    except Fail as e:
        c.execute("update branch_state set carry_report = %s where id = %s and status in ('draft', 'needs_approval')",
                  (json.dumps({"lost": 0, "ambiguous": 0, "unsupported": str(e)[:300]}), state_id))
        raise
    report = {k: v for k, v in res.report.items()}
    if res.held:
        c.execute("update branch_state set carry_report = %s, status = 'needs_update' where id = %s and status in ('draft', 'needs_approval')",
                  (json.dumps(report), state_id))
        return {"held": True, "carry": report}
    rid = c.execute("select rendition_ensure_internal(%s, %s, %s::uuid[], %s, 20)",
                    (st["file_id"], st["base_version"], list(st["layers"]), ENGINE)).fetchone()[0]
    c.execute("update branch_state set carry_report = %s, rendition_id = %s where id = %s and status in ('draft', 'needs_approval')",
              (json.dumps(report), rid, state_id))
    out = build(c, ctx, str(rid))
    c.execute("update job set status = 'cancelled' where kind = 'build_rendition' and status = 'queued' and payload->>'rendition' = %s",
              (str(rid),))
    live = False
    if auto:
        live = bool(c.execute("select branch_publish_follow(%s)", (state_id,)).fetchone()[0])
    if c.execute("select exists (select 1 from branch_audience where branch_id = %s and removed_at is null)",
                 (st["branch_id"],)).fetchone()[0]:
        c.execute("select rendition_spare(%s, 100)", (rid,))
    return {"rendition": str(rid), "carry": report, "live": live, **out}


def rebase(c, ctx, branch_id: str, version: int | None = None) -> dict:
    """Follow main: a draft on the new base made by the worker, then built as any draft, live on its own when
    nothing needs a person."""
    st = c.execute("select branch_rebase_draft(%s, %s)", (branch_id, version)).fetchone()[0]
    if st is None:
        return {"nothing": True}
    return {"state": str(st), **build_state(c, ctx, str(st), auto=True)}


# ------------------------------------------------------------------------- marked copies of a rendition
def _pdf_of(c, ctx, file_id, version, rendition_id) -> bytes:
    if rendition_id is None:
        return _original(c, ctx, file_id, version)[1]
    return worker_pdf(c, ctx, str(rendition_id))


def copy(c, ctx, job) -> None:
    """One marked copy of a rendition (job rendition_copy). From main's spare moved here (payload from =
    'main'): carried in place, only changed tiles marked again. From a person's copy (payload source):
    carried to the new row, same code (037, 039). Otherwise marked from nothing."""
    from . import worker
    copy_id = job.payload["copy"]
    row = _row(c, "update marked_copy set status = 'building' where id = %s and status = 'queued' "
                  "returning code, version, rendition_id, file_id", (copy_id,))
    if row is None:
        c.execute("update job set status = 'cancelled' where id = %s", (job.id,))
        return
    try:
        new_pdf = _pdf_of(c, ctx, row["file_id"], row["version"], row["rendition_id"])
        source = job.payload.get("source")
        old_pdf = None
        if source:
            src = _row(c, "select version, rendition_id, status, code from marked_copy where id = %s", (source,))
            if src and src["status"] == "ready" and src["code"] == row["code"]:
                old_pdf = _pdf_of(c, ctx, row["file_id"], src["version"], src["rendition_id"])
            else:
                source = None
        elif job.payload.get("from") == "main":
            old_pdf = _original(c, ctx, row["file_id"], row["version"])[1]
        with tempfile.TemporaryDirectory() as tmp:
            new = Path(tmp) / "new.pdf"
            new.write_bytes(new_pdf)
            if old_pdf is not None:
                old = Path(tmp) / "old.pdf"
                old.write_bytes(old_pdf)
                copies.carry_copy(old, new, str(copy_id), row["code"], ctx.mark_key, ctx.master, ctx.store,
                                  on_page=lambda n: worker.progress(c, job.id, copy_id, n), source_id=str(source) if source else None)
            else:
                copies.build_copy(new, str(copy_id), row["code"], ctx.mark_key, ctx.master, ctx.store,
                                  on_page=lambda n: worker.progress(c, job.id, copy_id, n))
        c.execute("update marked_copy set status = 'ready', ready_at = now() where id = %s and status = 'building'", (copy_id,))
    except Exception:
        c.execute("update marked_copy set status = 'failed' where id = %s", (copy_id,))
        raise


# ================================================================================= the reader's side
def _tx(db, uid):
    return db.tx(uid)


def read(db, uid: str, file_id: str, rendition_id: str, version: int | None = None, *, store, master,
         wait: float = WAIT) -> bytes:
    """The whole PDF of a rendition for the person `uid`, through the database's permission rule
    (rendition_blob for main, rendition_parts otherwise): for downloads, search and text, find, sharper
    strips. Waits up to `wait` seconds for a build it queues (each poll is its own transaction, so the
    queued job is visible to the worker). Raises Pending when still building, Unavailable when the caller
    may not have it or it cannot be built. Never returns other bytes."""
    return _read(db, uid, file_id, rendition_id, version, store, master, wait)[0]


def read_page(db, uid: str, file_id: str, rendition_id: str, page: int, version: int | None = None, *, store, master,
              wait: float = WAIT) -> bytes:
    """One page of a rendition as a one-page PDF (1-based), same rules and exceptions as read(). For a
    sharper strip or a page render outside the person's marked copy; a page at normal size comes from the
    marked copy, never from here."""
    pdf = _read(db, uid, file_id, rendition_id, version, store, master, wait)[0]
    with pikepdf.open(io.BytesIO(pdf)) as src:
        if not 1 <= page <= len(src.pages):
            raise Unavailable("no such page")
        out = pikepdf.new()
        out.pages.append(src.pages[page - 1])
        buf = io.BytesIO()
        out.save(buf, **SAVE)
        return buf.getvalue()


def changed_pages(db, uid: str, file_id: str, rendition_id: str, version: int | None = None, *, store, master,
                  wait: float = WAIT) -> list[int]:
    """The pages (1-based) of a rendition that may differ from its original: the built pages of its page
    map. Every other page is the original's page, byte for byte, so its text, chunks and thumbnails are
    main's at that version. Empty for main."""
    pm = _read(db, uid, file_id, rendition_id, version, store, master, wait)[1]
    return list(pm["built"]) if pm else []


def _read(db, uid, file_id, rendition_id, version, store, master, wait):
    if str(rendition_id) == MAIN:
        with _tx(db, uid) as c:
            row = c.execute("select * from rendition_blob(%s, %s, %s)", (file_id, MAIN, version)).fetchone()
        if not row:
            raise Unavailable("not allowed")
        row = row if isinstance(row, dict) else dict(zip(("storage_key", "wrapped_key", "aad", "ready"), row))
        return warm.plain(store, master, row["storage_key"], bytes(row["wrapped_key"]), row["aad"]), None
    deadline = time.monotonic() + wait
    pause = 0.005
    names = ("patch_key", "patch_wrapped", "patch_aad", "base_key", "base_wrapped", "base_aad", "content_key", "page_map",
             "pages", "status", "ready")
    while True:
        with _tx(db, uid) as c:
            row = c.execute("select * from rendition_parts(%s, %s, %s)", (file_id, rendition_id, version)).fetchone()
        if not row:
            raise Unavailable("not allowed")
        row = row if isinstance(row, dict) else dict(zip(names, row))
        if row["ready"]:
            try:
                return _assembled(store, master, row["patch_key"], bytes(row["patch_wrapped"]), row["patch_aad"],
                                  row["base_key"], bytes(row["base_wrapped"]), row["base_aad"], bytes(row["content_key"]),
                                  row["page_map"]), row["page_map"]
            except FileNotFoundError:
                pass                                              # evicted mid-read: the next call queues its rebuild
        elif row["status"] == "failed":
            raise Unavailable("this rendition could not be built")
        if time.monotonic() >= deadline:
            raise Pending("being prepared")
        time.sleep(min(pause, max(0.0, deadline - time.monotonic())))
        pause = min(pause * 2, 0.1)
