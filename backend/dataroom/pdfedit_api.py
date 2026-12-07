"""The PDF box editor's routes (package T; docs/DECISIONS.md "PDF box editor").

Staff with Edit in the file's room open a PDF's text as boxes on its page images, change text, font,
size, bold, italic and alignment, move and resize boxes, undo, and save the result as a new version.
The work is done by package S's engine (`boxedit.py`, interface in
surge-dataroom-briefs/BOXEDIT_API.md); this module is the HTTP side and the permission checks.

What reaches the browser: page images (WebP) and block maps (box positions and the blocks' text). Never
the PDF, never a font file. The server keeps no session: the browser holds the list of operations and
sends the whole list with every preview and with the save, so undo is the browser dropping the last one.

Routes, all staff only and all checked like opening the editor (`files.edit` in the file's room):
    GET  /api/files/{id}/boxedit                    open: versions, page sizes, ops, page 1's blocks
    GET  /api/files/{id}/boxedit/blocks/{n}?base=   block map of page n of the base
    GET  /api/files/{id}/boxedit/page/{n}?base=&w=  page n of the base as WebP, w px wide
    POST /api/files/{id}/boxedit/preview            {base_version, page, ops, w} -> page image with the ops, blocks, report
    GET  /api/files/{id}/boxedit/fonts?base=&q=     the document's fonts, then the library
    POST /api/files/{id}/boxedit/save               {base_version, version, ops, note} -> the new version
    POST /api/files/{id}/boxedit/warm               the pointer is on Edit: decrypt and map page 1 now
"""
from __future__ import annotations

import base64
import importlib
import io
import os
import threading
import time
from collections import OrderedDict

from fastapi import Depends, HTTPException, Response
from pydantic import BaseModel, Field

from . import seams

MAX_W = 2600            # widest page image asked for (a 4K screen at 2x shows about 1,900)
MIN_W = 120
PREVIEW_Q = 88          # WebP quality: text stays sharp, a page is 40 to 120 KB
STATUS = {"bad_op": 400, "unknown_block": 409, "stale": 409, "check": 422, "not_pdf": 409, "no_text": 409}


def engine():
    """Package S's engine. Until it is merged, the stand-in when VDR_BOXEDIT_STANDIN=1 (tests and
    browser checks only), else 503 so the editor tab can offer the old editor."""
    try:
        return importlib.import_module("dataroom.boxedit")
    except ModuleNotFoundError as e:
        if e.name != "dataroom.boxedit":
            raise
    if os.environ.get("VDR_BOXEDIT_STANDIN") == "1":
        return importlib.import_module("dataroom.boxedit_standin")
    raise HTTPException(503, "The PDF box editor is not installed on this server yet.")


class PreviewIn(BaseModel):
    base_version: int
    page: int = Field(ge=1)
    ops: list = Field(default_factory=list, max_length=2000)
    w: int = Field(1300, ge=MIN_W, le=MAX_W)


class SaveIn(BaseModel):
    base_version: int
    version: int
    ops: list = Field(min_length=1, max_length=2000)
    note: str = Field("", max_length=300)


class _Lru:
    """Small in-process cache for things that never change for a key (a base version's page sizes)."""
    def __init__(self, n: int):
        self.n, self.d, self.lock = n, OrderedDict(), threading.Lock()

    def get(self, k, make):
        with self.lock:
            if k in self.d:
                self.d.move_to_end(k)
                return self.d[k]
        v = make()
        with self.lock:
            self.d[k] = v
            while len(self.d) > self.n:
                self.d.popitem(last=False)
        return v


_sizes = _Lru(64)


def page_sizes(pdf: bytes) -> list[list[float]]:
    """Each page's size in points as shown (crop box and rotation applied)."""
    import pypdfium2 as pdfium
    doc = pdfium.PdfDocument(pdf)
    try:
        out = []
        for i in range(len(doc)):
            pg = doc[i]
            w, h = pg.get_size()
            if pg.get_rotation() in (90, 270):
                w, h = h, w
            out.append([round(w, 2), round(h, 2)])
            pg.close()
        return out
    finally:
        doc.close()


def webp(img, q: int = PREVIEW_Q) -> bytes:
    """A page image as WebP (an array from copies.clean_render or a PIL image)."""
    from PIL import Image
    if not isinstance(img, Image.Image):
        img = Image.fromarray(img)
    buf = io.BytesIO()
    img.save(buf, "WEBP", quality=q, method=0)
    return buf.getvalue()


@seams.routes
def mount(x: seams.Ctx) -> None:
    def file_for_edit(c, file_id: str) -> dict:
        """The file as the editor opens it, after the same checks as opening any editor."""
        x.staff_only(c)
        f = x.one(c, """select f.id, f.room_id, f.name, f.version, fo.kind as orig_kind
                        from file f left join file_original fo on fo.file_id = f.id and fo.version = f.version
                        where f.id = %s and f.status not in ('removed', 'blocked', 'checking')""", (file_id,))
        x.need(c, "files.edit", f["room_id"])
        if f["orig_kind"] and f["orig_kind"] != "pdf":
            raise HTTPException(409, "This file opens in the Office editor.")
        return f

    def base_row(c, file_id: str, base: int) -> dict:
        # a version from before a redaction of main is for staff who can see through redactions (security review M11)
        if not c.execute("select can_read_version(%s, %s) as ok", (file_id, base)).fetchone()["ok"]:
            if c.execute("select exists (select 1 from file_version where file_id = %s and version = %s) as ok", (file_id, base)).fetchone()["ok"]:
                raise HTTPException(403, "This version is from before a redaction. Your role cannot see through redactions.")
        r = c.execute("select storage_key, wrapped_key, aad, pages from file_version where file_id = %s and version = %s",
                      (file_id, base)).fetchone()
        if not r:
            raise HTTPException(404, "That version does not exist.")
        return r

    def base_pdf(r) -> bytes:
        from . import warm
        return warm.plain(x.store, x.master, r["storage_key"], r["wrapped_key"], r["aad"])

    def refused(e) -> HTTPException:
        return HTTPException(STATUS.get(getattr(e, "code", ""), 400), {"code": e.code, "message": e.message})

    def run(fn, *a, **k):
        E = engine()
        try:
            return fn(E, *a, **k)
        except E.Refused as e:
            raise refused(e) from None

    @x.app.get("/api/files/{file_id}/boxedit")
    def box_open(file_id: str, uid: str = Depends(x.user)):
        """Everything the editor needs to draw the first page: versions, the ops already made on this base
        (a version saved by the box editor reopens with its changes), every page's size, page 1's blocks."""
        t0 = time.perf_counter()
        with x.db.tx(uid) as c:
            f = file_for_edit(c, file_id)
            s = run(lambda E: E.open_edit(c, x.store, x.master, file_id))
            r = base_row(c, file_id, s["base_version"])
            pdf = base_pdf(r)
            sizes = _sizes.get((r["storage_key"], bytes(r["wrapped_key"]).hex()[:32]), lambda: page_sizes(pdf))
            first = run(lambda E: E.page_blocks(c, x.store, x.master, file_id, s["base_version"], 1)) if sizes else None
        return {**s, "name": f["name"], "room_id": str(f["room_id"]), "sizes": sizes, "blocks": {"1": first} if first else {},
                "ms": round((time.perf_counter() - t0) * 1000, 1)}

    @x.app.get("/api/files/{file_id}/boxedit/blocks/{n}")
    def box_blocks(file_id: str, n: int, base: int, uid: str = Depends(x.user)):
        with x.db.tx(uid) as c:
            file_for_edit(c, file_id)
            r = base_row(c, file_id, base)
            if not 1 <= n <= (r["pages"] or 0):          # page 0, a page past the end or a huge number: 404, not a 500
                raise HTTPException(404, "There is no such page.")
            return run(lambda E: E.page_blocks(c, x.store, x.master, file_id, base, n))

    @x.app.get("/api/files/{file_id}/boxedit/page/{n}")
    def box_page(file_id: str, n: int, base: int, w: int = 1300, uid: str = Depends(x.user)):
        """A page of the base version as staff see it in the editor: clean, no watermark (staff only)."""
        from . import copies
        w = max(MIN_W, min(MAX_W, w))
        with x.db.tx(uid) as c:
            file_for_edit(c, file_id)
            r = base_row(c, file_id, base)
        if not 1 <= n <= (r["pages"] or 0):
            raise HTTPException(404, "There is no such page.")
        img = copies.clean_render(r["storage_key"], lambda: base_pdf(r), n, w)
        return Response(webp(img), media_type="image/webp",
                        headers={"Cache-Control": "private, max-age=86400, immutable", "X-Content-Type-Options": "nosniff"})

    @x.app.post("/api/files/{file_id}/boxedit/preview")
    def box_preview(file_id: str, body: PreviewIn, uid: str = Depends(x.user)):
        """The page with the ops applied, drawn by the engine, as the reader will see it."""
        t0 = time.perf_counter()
        with x.db.tx(uid) as c:
            file_for_edit(c, file_id)
            sizes_row = base_row(c, file_id, body.base_version)
            if not 1 <= body.page <= (sizes_row["pages"] or 0):
                raise HTTPException(404, "There is no such page.")
            pdf = base_pdf(sizes_row)
            sizes = _sizes.get((sizes_row["storage_key"], bytes(sizes_row["wrapped_key"]).hex()[:32]), lambda: page_sizes(pdf))
            scale = body.w / max(1.0, sizes[body.page - 1][0])
            p = run(lambda E: E.preview(c, x.store, x.master, file_id, body.base_version, body.page, body.ops, scale=scale))
        t1 = time.perf_counter()
        from PIL import Image
        img = webp(Image.open(io.BytesIO(p.png)))
        return {"image": "data:image/webp;base64," + base64.b64encode(img).decode(), "blocks": p.blocks, "report": p.report,
                "ms": {"engine": round((t1 - t0) * 1000, 1), "encode": round((time.perf_counter() - t1) * 1000, 1)}}

    @x.app.get("/api/files/{file_id}/boxedit/fonts")
    def box_fonts(file_id: str, base: int, q: str | None = None, uid: str = Depends(x.user)):
        with x.db.tx(uid) as c:
            file_for_edit(c, file_id)
            base_row(c, file_id, base)
            return run(lambda E: E.list_fonts(c, x.store, x.master, file_id, base, query=(q or None), limit=200))

    @x.app.post("/api/files/{file_id}/boxedit/save")
    def box_save(file_id: str, body: SaveIn, uid: str = Depends(x.user)):
        """Every op replayed on the base, checked like any edit, and made the next version."""
        with x.db.tx(uid) as c:
            file_for_edit(c, file_id)
            base_row(c, file_id, body.base_version)
        out = run(lambda E: E.save_version(x.db, uid, x.settings, x.store, x.master, file_id, body.base_version, body.ops,
                                           note=body.note, expect_version=body.version))
        return {"version": out["version"], "pages": out.get("pages"), "report": out.get("report", [])}

    @x.app.post("/api/files/{file_id}/boxedit/warm")
    def box_warm(file_id: str, uid: str = Depends(x.user)):
        """The pointer is on Edit: decrypt the base and map its first page in the background (warm.py).
        Checked like opening the editor; answers nothing the person could not already ask for."""
        from . import warm
        with x.db.tx(uid) as c:
            f = file_for_edit(c, file_id)
        if not f["orig_kind"] or f["orig_kind"] == "pdf":
            def prepare():
                with x.db.tx(uid) as c2:
                    E = engine()
                    s = E.open_edit(c2, x.store, x.master, file_id)
                    E.page_blocks(c2, x.store, x.master, file_id, s["base_version"], 1)
            warm.background(("boxedit", file_id, f["version"]), prepare)
        return {"ok": True}
