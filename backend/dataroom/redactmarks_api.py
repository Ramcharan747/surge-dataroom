"""The Redact panel's own routes (Package H of the content editing and branches plan, sections 5.1, 5.4 and 12).

Nothing here writes to the database. The panel saves through routes that already exist:

- Save to Main: `POST /api/files/{id}/redact` (api.py), which makes a new version as before. The branch API
  says main-line marks stay there until a main-line layer route exists (BRANCH_API.md 3.5).
- Save to a branch: `POST /api/branches/{id}/layers` (Package I), with marks in the anchor form these routes make.
- New branch for chosen people: `POST /api/files/{id}/branches` with `audience`, `starts_from` and `layer`.

What this module adds:

    POST /api/files/{id}/redact/v/{version}/marks     boxes as drawn, grouped as the panel groups them, in;
                                                      marks with anchors out (plan 5.1): the payload v1 mark
                                                      shape Package F builds ({"id", "anchor", "boxes", "reason"})
                                                      plus the quoted words, for the panel's list
    GET  /api/files/{id}/redact/v/{version}/text/{n}  a page's text layout on that version (a branch on an older
                                                      base is marked on its own base's text, not main's)
    POST /api/files/{id}/redact/v/{version}/find      Find on that version
    GET  /api/files/{id}/redact/verify/{version}      the section 5.4 report on a main version a redaction made,
                                                      against the version before it (202 while it is checked)
    GET  /api/files/{id}/renditions/{rendition}/verify  the report Package F stored on a branch's rendition

Every route is staff with Redact on the file, read through the person's own row-level security, exactly as
api.py's redaction routes check it.

From boxes to anchors (plan 5.1). A group is what the panel lists as one mark: one text selection (one box
per line), one Find hit, one accepted suggestion, or one area. The characters whose centre lies in any of a
group's boxes are read from the page layout (`redact.text_layout`, the OCR copy on a scanned page, the layout
the panel itself selects text on). Each run of characters that follow one another becomes a text anchor (any
word touched is taken whole, anchors.text_anchor), keeping the boxes that hold it. A box with no character
under it becomes an area anchor: the page drawn at `copies.WIDTH` in grey, the rectangle grown by the anchor's
margin cut out of it and thumbnailed, exactly as Package F's builder draws a page when it resolves an area.
"""
from __future__ import annotations

import re
import threading
import time
from collections import OrderedDict

import numpy as np
from fastapi import Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import anchors, copies, redact, seams, warm

MAX_GROUPS = 2000


class BoxIn(BaseModel):
    page: int = Field(ge=1, le=100000)
    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)
    w: float = Field(gt=0, le=1)
    h: float = Field(gt=0, le=1)


class GroupIn(BaseModel):
    boxes: list[BoxIn] = Field(min_length=1, max_length=200)
    reason: str = Field("manual", max_length=60)
    kind: str = Field("area", pattern=r"^(text|area|find|suggest)$")


class MarksIn(BaseModel):
    groups: list[GroupIn] = Field(min_length=1, max_length=MAX_GROUPS)


class FindIn(BaseModel):
    text: str = Field(min_length=2, max_length=200)


# ------------------------------------------------------------------------------------------------ pages
def region_of(pdf: bytes, page: int, rect, grey_cache: dict) -> tuple[int, int, bytes]:
    """Grey pixels of `rect` (fractions) on a page drawn at copies.WIDTH: the same drawing and cut as
    Package F's renditions._Pages.region, so an area anchor made here is compared like for like."""
    g = grey_cache.get(page)
    if g is None:
        g = copies.render_page(pdf, page, copies.WIDTH).mean(axis=2).round().astype(np.uint8)
        grey_cache[page] = g
    h, w = g.shape
    x, y, rw, rh = rect
    x0, y0 = int(round(x * w)), int(round(y * h))
    x1, y1 = max(x0 + 1, int(round((x + rw) * w))), max(y0 + 1, int(round((y + rh) * h)))
    cut = np.ascontiguousarray(g[y0:y1, x0:x1])
    return cut.shape[1], cut.shape[0], cut.tobytes()


def _centre_in(ch, b) -> bool:
    cx, cy = ch[0] + ch[2] / 2, ch[1] + ch[3] / 2
    return b[0] <= cx <= b[0] + b[2] and b[1] <= cy <= b[1] + b[3]


def make_marks(groups: list[dict], layouts: dict[int, dict], text: anchors.Text, pdf_bytes) -> list[dict]:
    """The marks of the panel's groups, in order. `layouts` are the pages' layouts as given to `text`;
    `pdf_bytes()` gives the version's PDF when an area needs drawing. Pure apart from drawing."""
    out: list[dict] = []
    grey: dict = {}
    for gi, g in enumerate(groups):
        reason = g.get("reason") or "manual"
        by_page: dict[int, list] = {}
        for b in g["boxes"]:
            by_page.setdefault(int(b["page"]), []).append((float(b["x"]), float(b["y"]), float(b["w"]), float(b["h"])))
        k = 0
        for page, boxes in sorted(by_page.items()):
            chars = (layouts.get(page) or {}).get("chars") or []
            hit = [i for i, ch in enumerate(chars) if any(_centre_in(ch, b) for b in boxes)]
            runs: list[list[int]] = []
            for i in hit:
                if runs and i == runs[-1][1] + 1:
                    runs[-1][1] = i
                else:
                    runs.append([i, i])
            used: set[int] = set()
            for a, z in runs:
                an = anchors.text_anchor(text, page, a, z) if page in text.pages else None
                if an is None:
                    continue
                mine = [bi for bi, b in enumerate(boxes) if any(_centre_in(chars[i], b) for i in range(a, z + 1))]
                used.update(mine)
                k += 1
                out.append({"id": f"g{gi}m{k}", "anchor": an, "reason": reason, "words": an["quote"],
                            "boxes": [[page, *[round(v, 6) for v in boxes[bi]]] for bi in mine]})
            for bi, b in enumerate(boxes):
                if bi in used:
                    continue
                probe = {"rect": list(b), "margin": 0.01}
                an = anchors.area_anchor(page, b, region_of(pdf_bytes(), page, anchors.area_region(probe), grey))
                k += 1
                out.append({"id": f"g{gi}m{k}", "anchor": an, "reason": reason, "words": None,
                            "boxes": [[page, *[round(v, 6) for v in b]]]})
    return out


# ------------------------------------------------------------------------------------------------ reports
CHECKS = [("pages", "Every page kept"), ("black", "Each box is solid black"), ("text", "No character left under a box"),
          ("pixels", "Nothing else on the page changed"), ("annots", "No note or link left under a box"),
          ("strings", "The words are gone from the whole file"), ("revision", "One clean revision, nothing of the old file"),
          ("clean", "Outline, attachments and metadata removed")]


def summary(ver: dict, elsewhere: list | None = None, modes: dict | None = None) -> dict:
    """verify.check's report as the panel shows it: one line per check, failing pages, and what is
    still visible elsewhere (plan 5.4 item 4, a warning). Words are sent to staff with Redact only."""
    pages = ver.get("pages") or {}
    doc = ver.get("doc") or {}
    ok_of = {
        "pages": doc.get("pages", True),
        "black": all(r.get("black", True) for r in pages.values()),
        "text": all(not r.get("pdfium_under") and not r.get("own_under") and not r.get("own_unreadable_near") for r in pages.values()),
        "pixels": all(r.get("pixels", True) for r in pages.values()),
        "annots": all(not r.get("annots_over") for r in pages.values()),
        "strings": not doc.get("strings_found"),
        "revision": doc.get("revision", True),
        "clean": doc.get("clean", True),
    }
    return {"status": "ok" if ver.get("ok") else "failed",
            "checks": [{"key": k, "label": lab, "ok": bool(ok_of[k])} for k, lab in CHECKS],
            "pages": [{"page": int(p), "ok": bool(r.get("ok")), "mode": (modes or {}).get(int(p))} for p, r in sorted(pages.items(), key=lambda x: int(x[0]))],
            "failures": list(ver.get("failures") or [])[:12],
            "elsewhere": [{"words": e.get("text"), "count": e.get("unmarked")} for e in (elsewhere or [])][:50],
            "targets": ver.get("targets_scanned")}


class _Reports:
    """Verify reports of main versions, worked out once per process in the background and kept a while.
    A version never changes, so a report never goes stale."""

    def __init__(self, cap: int = 64):
        self.items: OrderedDict = OrderedDict()
        self.running: set = set()
        self.lock = threading.Lock()
        self.cap = cap

    def get(self, key):
        with self.lock:
            v = self.items.get(key)
            if v is not None:
                self.items.move_to_end(key)
            return v

    def start(self, key, fn) -> None:
        with self.lock:
            if key in self.items or key in self.running:
                return
            self.running.add(key)

        def run():
            try:
                rep = fn()
            except Exception as e:  # noqa: BLE001 - the panel says the check could not run, never that it passed
                rep = {"status": "error", "error": f"{type(e).__name__}: {e}"[:300]}
            with self.lock:
                self.running.discard(key)
                self.items[key] = rep
                while len(self.items) > self.cap:
                    self.items.popitem(last=False)
        threading.Thread(target=run, daemon=True, name="vdr-verify").start()


REPORTS = _Reports()


def readable(marked: str, words: str) -> str:
    """A marked string as the page writes it. redact_pdf collects the glyphs under a box, which leaves out the
    spaces (they have no ink), so "Acme Holdings" comes back "AcmeHoldings"; the same glyphs are found in the
    page's text with any spacing between them, and the panel shows that."""
    if not marked or len(marked) > 400:
        return marked
    m = re.search(r"\s*".join(map(re.escape, marked)), words)
    return " ".join(m.group(0).split()) if m else marked


def _linearized(data: bytes) -> bool:
    import io
    import pikepdf
    with pikepdf.open(io.BytesIO(data)) as p:
        return bool(p.is_linearized)


def verify_main(base: bytes, out: bytes, boxes: list[redact.Box]) -> dict:
    """Section 5.4 on a main version made by `POST /redact` (pages redrawn as pictures), against the version
    it was made from, with the boxes that redaction recorded (redaction_box)."""
    import pypdfium2 as pdfium
    from . import redact_pdf, verify
    t = time.perf_counter()
    with copies._pdfium:
        doc = pdfium.PdfDocument(base)
    try:
        with copies._pdfium:
            rects = redact_pdf._user_rects(doc, boxes)
            targets, elsewhere = redact_pdf._targets(doc, rects, ())
            if elsewhere:
                words = " ".join(doc[i].get_textpage().get_text_range() for i in range(len(doc)))
                for e in elsewhere:
                    e["text"] = readable(e["text"], words)
    finally:
        with copies._pdfium:
            doc.close()
    # redact.py draws a marked page as one 200 dpi picture: its pixels are compared at that resolution, where
    # the picture is drawn one to one (at 300 dpi the upscaled JPEG differs from the vector page past the tolerance)
    ver = verify.check(base, out, rects, rects, targets, picture_pages=sorted(rects), picture_dpi=redact.DPI)
    # A stored version is linearized (pipeline.clean). qpdf gives a linearized file a first-page trailer whose
    # /Prev points at the main cross-reference: that is not an earlier save. An appended save adds a second
    # startxref, so one startxref in a linearized file is one revision.
    if not ver["doc"].get("revision") and out.count(b"startxref") == 1 and _linearized(out):
        ver["doc"]["revision"] = True
        ver["failures"] = [f for f in ver["failures"] if not f.endswith("revisions in the file")]
        ver["ok"] = not ver["failures"]
    rep = summary(ver, elsewhere, {p: "picture" for p in rects})
    rep["ms"] = round((time.perf_counter() - t) * 1000)
    return rep


# ------------------------------------------------------------------------------------------------ routes
@seams.routes
def mount(x: seams.Ctx) -> None:
    app, db, one = x.app, x.db, x.one

    def version_row(c, file_id: str, version: int) -> dict:
        x.staff_only(c)
        x.need_on(c, "files.redact", "file", file_id)
        f = one(c, """select f.id, f.room_id, f.version as current, fv.version, fv.storage_key, fv.wrapped_key, fv.aad, f.pages,
                             fv.pages as version_pages
                      from file f join file_version fv on fv.file_id = f.id and fv.version = %s
                      where f.id = %s and f.status not in ('removed', 'blocked', 'checking')""", (version, file_id))
        # a version from before a redaction of main: its words are for staff who can see through redactions (M11)
        if not c.execute("select can_read_version(%s, %s) as ok", (file_id, version)).fetchone()["ok"]:
            raise HTTPException(403, "This version is from before a redaction. Your role cannot see through redactions.")
        t = c.execute("""select status, ocr_pages, ocr_storage_key, ocr_wrapped_key, ocr_aad from file_text
                         where file_id = %s and version = %s and rendition_id is null""", (file_id, version)).fetchone()
        f["ocr"] = set(t["ocr_pages"] or []) if t else set()
        f["text_status"] = t["status"] if t else "queued"
        f["src"] = ((t["ocr_storage_key"], bytes(t["ocr_wrapped_key"]), t["ocr_aad"]) if t and t["ocr_storage_key"]
                    else (f["storage_key"], bytes(f["wrapped_key"]), f["aad"]))
        return f

    def plain(f) -> bytes:
        return warm.plain(x.store, x.master, f["storage_key"], bytes(f["wrapped_key"]), f["aad"])

    def text_bytes(f) -> bytes:
        return warm.plain(x.store, x.master, *f["src"])

    def page_layout(f, n: int) -> dict:
        loose = n in f["ocr"]
        return warm.layout(f["src"], n, loose, lambda: redact.text_layout(text_bytes(f), n, loose=loose))

    @app.post("/api/files/{file_id}/redact/v/{version}/marks")
    def redact_marks(file_id: str, version: int, body: MarksIn, uid: str = Depends(x.user)):
        """The panel's marks as anchors on `version` (plan 5.1). Nothing is stored here: the caller sends
        them on to the branch API, which stores them in a layer."""
        t = time.perf_counter()
        with db.tx(uid) as c:
            f = version_row(c, file_id, version)
        pages = f["pages"] or 0
        if f["version"] != f["current"]:
            import pypdfium2 as pdfium
            with copies._pdfium:
                d = pdfium.PdfDocument(plain(f))
                pages = len(d)
                d.close()
        if any(b.page > pages for g in body.groups for b in g.boxes):
            raise HTTPException(400, "A box is on a page this version does not have")
        # the whole document's text: a quote's context may run across a page break, and occurrence counts are per document
        lays = {n: page_layout(f, n) for n in range(1, pages + 1)}
        text = anchors.Text(sorted(lays.items()))
        data: dict = {}

        def pdf_bytes():
            if "pdf" not in data:
                data["pdf"] = plain(f)
            return data["pdf"]
        marks = make_marks([g.model_dump() for g in body.groups], lays, text, pdf_bytes)
        return {"version": version, "marks": marks, "ms": round((time.perf_counter() - t) * 1000)}

    @app.get("/api/files/{file_id}/redact/v/{version}/text/{n}")
    def redact_text_at(file_id: str, version: int, n: int, uid: str = Depends(x.user)):
        """As GET /redact/text/{n}, on a given version (a branch's base)."""
        with db.tx(uid) as c:
            f = version_row(c, file_id, version)
        if not 1 <= n <= (f["version_pages"] or 0):        # a page the version has, never any number (each was read and kept)
            raise HTTPException(404, "Not found")
        try:
            return page_layout(f, n)
        except ValueError:
            raise HTTPException(404, "Not found") from None

    @app.post("/api/files/{file_id}/redact/v/{version}/find")
    def redact_find_at(file_id: str, version: int, body: FindIn, uid: str = Depends(x.user)):
        """As POST /redact/find, on a given version (a branch's base)."""
        with db.tx(uid) as c:
            f = version_row(c, file_id, version)
        hits = redact.find(text_bytes(f), body.text, loose_pages=f["ocr"])
        return {"boxes": [vars(b) for b in hits], "pages": sorted({b.page for b in hits}),
                "text": {"status": f["text_status"], "ocr_pages": sorted(f["ocr"]), "waiting": []}}

    @app.get("/api/files/{file_id}/redact/verify/{version}")
    def redact_verify(file_id: str, version: int, uid: str = Depends(x.user)):
        """The section 5.4 checks on a main version that a redaction made, against the version before it.
        202 {"status": "checking"} while it runs (it starts on the first ask); 404 when that version was
        not made by a redaction."""
        with db.tx(uid) as c:
            out = version_row(c, file_id, version)
            if version < 2:
                raise HTTPException(404, "Not found")
            base = version_row(c, file_id, version - 1)
            rows = c.execute("select page, x, y, w, h from redaction_box where file_id = %s and version = %s",
                             (file_id, version)).fetchall()
        if not rows:
            raise HTTPException(404, "That version was not made by a redaction")
        key = (file_id, version, out["storage_key"])
        rep = REPORTS.get(key)
        if rep is not None:
            return rep
        boxes = [redact.Box(r["page"], r["x"], r["y"], r["w"], r["h"]) for r in rows]
        REPORTS.start(key, lambda: verify_main(plain(base), plain(out), boxes))
        return JSONResponse({"status": "checking"}, status_code=202)

    @app.get("/api/files/{file_id}/renditions/{rendition_id}/verify")
    def rendition_verify(file_id: str, rendition_id: str, uid: str = Depends(x.user)):
        """The report Package F's builder stored on a rendition (redact_pdf's report, verify inside it).
        {"status": "checking"} while it is queued or building."""
        with db.tx(uid) as c:
            x.staff_only(c)
            x.need_on(c, "files.redact", "file", file_id)
            r = one(c, "select status, verify_report from rendition where id = %s and file_id = %s", (rendition_id, file_id))
        if r["status"] in ("queued", "building"):
            return {"status": "checking"}
        rep = r["verify_report"] if isinstance(r["verify_report"], dict) else {}
        if r["status"] != "ready" or not rep.get("clean"):
            # the builder refused it: nothing of it is served (renditions.build stores only verified bytes)
            return {"status": "failed", "checks": [], "pages": [], "elsewhere": [],
                    "failures": [rep.get("reason") or "The render could not be built and checked"]}
        # ready: Package F stores a rendition only after verify.require passed, so every check passed
        return {"status": "ok", "checks": [{"key": k, "label": lab, "ok": True} for k, lab in CHECKS],
                "pages": [{"page": int(p), "ok": True, "mode": v.get("mode")} for p, v in sorted((rep.get("pages") or {}).items(), key=lambda x: int(x[0]))],
                "failures": [], "targets": rep.get("targets"),
                "elsewhere": [{"words": e.get("text"), "count": e.get("unmarked") if e.get("unmarked") is not None else len(e.get("pages") or [])}
                              for e in rep.get("still_visible_elsewhere") or []][:50]}
