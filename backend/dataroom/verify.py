"""The gate a redacted rendition must pass before anyone can be served it (plan section 5.4, made exact by M2).

`check(base, out, marks, drawn, targets)` reads the redacted file back with two independent readers and looks at
its pixels, and returns a report; `require(report)` raises unless every check passed. Nothing is served from a
report that is not ok.

Definitions (every check uses exactly these):

  mark        a box the person asked for, padded as redact_pdf pads it, in PDF user space points
  drawn box   the black box actually drawn: the mark grown to cover every glyph taken whole and every picture
              block painted (always contains the mark)
  under       PDFium: a mark overlaps a character's TIGHT box (its outline's extent, FPDFText_GetCharBox; for
              turned text the turned rectangle, from FPDFText_GetCharAngle) by more than 0.1 pt and by at least
              15% of the box, along each of the box's own axes. Spaces and characters PDFium generates are not
              characters. (15%: a mark padded onto the ascenders of the line below hides a sliver of them, which
              is not hiding them; any real cover is far above it.)
              Own reading (pdfobjects, pikepdf, no PDFium): the mark covers at least 15% of the glyph's metric box
              (advance by descent..ascent) along each of the glyph's own axes, and at least 0.05 pt
              (pdfobjects.glyph_under). A glyph whose position cannot be read and that could reach a mark counts
              as under.
  target      a string that was marked everywhere it occurred in the base file's text (and any string the caller
              names as redacted, such as a rule's term). Compared after NFKC, lower case and removing white space,
              soft hyphens and zero-width characters (pdfobjects.normalise). Shorter than 3 characters: not
              scanned for (reported).

Checks:

  pages       page count equals the base's
  black       every drawn box, shrunk 1 pixel inward, renders with every channel <= 16 at 300 dpi (annotations drawn)
  pdfium      no PDFium character under a mark (the same rule as `own`, on PDFium's boxes)
  own         no glyph under a mark by our own reading of the content streams (forms included)
  pixels      outside the drawn boxes (dilated 3 px) the page renders as the base does at 150 dpi, grey: no pixel
              differs by more than 48 of 255 from every pixel within 1 px of it in the other render, both ways
              (PDFium snaps glyph runs to whole pixels, so splitting a TJ moves kept glyphs by up to 1 px).
              Page content only: annotations are checked by `annots`.
  annots      no annotation on a marked page has a rectangle overlapping a mark
  strings     no target, anywhere in the output: PDFium's text of every page; our own decoded text of every page
              and of every annotation appearance; every string and name object in the file, decoded (names under
              /BaseFont, /FontName, /FontFamily and strings in /CIDSystemInfo are font names and skipped); and the
              raw bytes of every decompressed stream (Latin-1 and UTF-16BE, targets of 4 characters or more) except
              pictures, font programs, CMaps and ICC profiles, which hold no page text
  revision    one revision only: one startxref, no /Prev, so nothing of an earlier save survives
  clean       no outline, names tree (named destinations, attachments, scripts), XMP or Info metadata, structure
              tree, page thumbnails, private application data, OPI or alternate pictures, embedded files

A target still visible elsewhere is not a failure here: redact_pdf lists it as a warning (section 5.4 item 4).
"""
from __future__ import annotations

import io
import math
import threading
from pathlib import Path

import numpy as np
import pikepdf
import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

from . import pdfobjects as po

try:                                    # the product shares one PDFium lock per process (copies.py)
    from .copies import _pdfium as _LOCK
except Exception:  # noqa: BLE001 - outside the product (a test that does not import it) a lock of our own
    _LOCK = threading.Lock()

BLACK_DPI = 300
RASTER_DPI = 150
PIXEL_DIFF = 48
DILATE_PX = 3
TIGHT_OVERLAP = 0.1
MIN_TARGET = 3
MIN_RAW_TARGET = 4

DROPPED_ROOT = ("/Outlines", "/Names", "/Dests", "/Metadata", "/StructTreeRoot", "/MarkInfo", "/PieceInfo",
                "/SpiderInfo", "/Threads", "/Collection", "/AF", "/OpenAction", "/AA", "/Perms", "/Legal", "/DPartRoot")
DROPPED_ANYWHERE = ("/Metadata", "/PieceInfo", "/Thumb", "/OPI", "/Alternates", "/AF")
FONT_NAME_KEYS = ("/BaseFont", "/FontName", "/FontFamily")


def _label(t: str, among) -> str:
    """How a failure names a redacted string: by its place in the list, never by its words. These messages are
    stored (verify_report.reason, job.error) and shown to staff who may not see through redactions (M11)."""
    try:
        k = list(among).index(t) + 1
    except ValueError:
        k = 0
    return f"redacted string {k}" if k else "a redacted string"


class NotVerified(Exception):
    def __init__(self, report: dict):
        super().__init__("; ".join(report.get("failures", [])[:5]) or "not verified")
        self.report = report


def require(report: dict) -> dict:
    """The report, if every check passed; otherwise NotVerified. Call before a rendition goes live."""
    if not report.get("ok"):
        raise NotVerified(report)
    return report


# ------------------------------------------------------------------------------------------------ PDFium
def page_chars(doc: pdfium.PdfDocument, i: int):
    """PDFium's characters on a page: (text, tight box, loose box). Spaces and generated characters are left out."""
    out = []
    pg = doc[i]
    tp = pg.get_textpage()
    try:
        for k in range(tp.count_chars()):
            u = pdfium_c.FPDFText_GetUnicode(tp.raw, k)
            ch = chr(u) if 0 < u < 0xD800 or 0xDFFF < u < 0x110000 else tp.get_text_range(k, 1)
            if not ch or ch.isspace() or ch in "\x00\ufffe\ufeff" or pdfium_c.FPDFText_IsGenerated(tp.raw, k) == 1:
                out.append((ch or " ", None, None))
                continue
            tight = tp.get_charbox(k)
            ang = pdfium_c.FPDFText_GetCharAngle(tp.raw, k)
            out.append((ch, _turned(tight, ang) if ang >= 0 else tight, tp.get_charbox(k, loose=True)))
    finally:
        tp.close()
        pg.close()
    return out


def _turned(box, ang):
    """An upright box that holds a w x h rectangle turned by `ang` (radians): the rectangle's corners. For
    quarter turns and near 45 degrees, where the rectangle cannot be worked out, the box itself (the larger,
    safer answer)."""
    c, s = abs(math.cos(ang)), abs(math.sin(ang))
    det = c * c - s * s
    if s < 1e-3 or c < 1e-3 or abs(det) < 0.2:
        return box
    W, H = box[2] - box[0], box[3] - box[1]
    w, h = (W * c - H * s) / det, (H * c - W * s) / det
    if w <= 0 or h <= 0:
        return box
    cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    ca, sa = math.cos(ang), math.sin(ang)
    return tuple((cx + dx * ca - dy * sa, cy + dx * sa + dy * ca)
                 for dx, dy in ((-w / 2, -h / 2), (w / 2, -h / 2), (w / 2, h / 2), (-w / 2, h / 2)))


def _enough(o, extent) -> bool:
    return o > TIGHT_OVERLAP and o >= po.COVER * extent


def under_tight(box, rects) -> bool:
    """The PDFium rule (module docstring): a mark overlaps the character's tight box by more than 0.1 pt and by
    at least 15% of it along both of its axes."""
    if box is None:
        return False
    if not isinstance(box[0], tuple):
        w, h = box[2] - box[0], box[3] - box[1]
        for r in rects:
            ox = min(box[2], r[2]) - max(box[0], r[0])
            oy = min(box[3], r[3]) - max(box[1], r[1])
            if _enough(ox, w) and _enough(oy, h):
                return True
        return False
    quad = list(box)
    ex, ey = math.dist(quad[0], quad[1]), math.dist(quad[1], quad[2])
    if ex <= 0 or ey <= 0:
        return False
    ux = ((quad[1][0] - quad[0][0]) / ex, (quad[1][1] - quad[0][1]) / ex)
    uy = ((quad[2][0] - quad[1][0]) / ey, (quad[2][1] - quad[1][1]) / ey)
    for r in rects:
        poly = po.clip(po.rect_quad(r), po.halfplanes(quad))
        if len(poly) < 3:
            continue
        px = [p[0] * ux[0] + p[1] * ux[1] for p in poly]
        py = [p[0] * uy[0] + p[1] * uy[1] for p in poly]
        if _enough(max(px) - min(px), ex) and _enough(max(py) - min(py), ey):
            return True
    return False


def under_tight_any(tights, rects) -> bool:
    return any(under_tight(t, rects) for t in tights)


def box_of(b):
    """An upright box for a tight box, turned or not."""
    return po.bbox(b) if b is not None and isinstance(b[0], tuple) else b


def _render(doc, i, dpi, grey=False, annots=False):
    pg = doc[i]
    try:
        bm = pg.render(scale=dpi / 72, grayscale=grey, draw_annots=annots, may_draw_forms=False)
        img = bm.to_numpy().copy()
        crop = pg.get_cropbox()
        rot = pg.get_rotation()
    finally:
        pg.close()
    if img.ndim == 3 and grey:
        img = img[..., 0]
    return img, crop, rot


def _to_px(r, crop, rot, shape, dpi):
    """A user-space box to pixel rows and columns of a render (the render follows the page's rotation)."""
    s = dpi / 72
    cl, cb, cr, ct = crop
    pts = [(x, y) for x in (r[0], r[2]) for y in (r[1], r[3])]
    px = []
    for x, y in pts:
        u, v = (x - cl) * s, (ct - y) * s                    # unrotated, origin top left
        W, H = (cr - cl) * s, (ct - cb) * s
        for _ in range((rot // 90) % 4):                     # a quarter turn clockwise
            u, v, W, H = H - v, u, H, W
        px.append((u, v))
    xs, ys = [p[0] for p in px], [p[1] for p in px]
    return min(ys), max(ys), min(xs), max(xs)


# ---------------------------------------------------------------------------------------------- the checks
def _black(out_doc, i, drawn):
    if not drawn:
        return True, 0
    pg = out_doc[i]
    try:
        crop, rot = pg.get_cropbox(), pg.get_rotation()
        if rot == 0:
            # only the part of the page that holds the boxes is drawn (the check looks nowhere else)
            u = (min(r[0] for r in drawn), min(r[1] for r in drawn), max(r[2] for r in drawn), max(r[3] for r in drawn))
            cut = (max(0.0, math.floor(u[0] - crop[0]) - 2), max(0.0, math.floor(u[1] - crop[1]) - 2),
                   max(0.0, math.floor(crop[2] - u[2]) - 2), max(0.0, math.floor(crop[3] - u[3]) - 2))
            if cut[0] + cut[2] >= crop[2] - crop[0] or cut[1] + cut[3] >= crop[3] - crop[1]:
                cut = (0.0, 0.0, 0.0, 0.0)
            bm = pg.render(scale=BLACK_DPI / 72, draw_annots=True, may_draw_forms=False, crop=cut)
            crop = (crop[0] + cut[0], crop[1] + cut[1], crop[2] - cut[2], crop[3] - cut[3])
        else:
            bm = pg.render(scale=BLACK_DPI / 72, draw_annots=True, may_draw_forms=False)
        img = bm.to_numpy().copy()
    finally:
        pg.close()
    worst = 0
    for r in drawn:
        y0, y1, x0, x1 = _to_px(r, crop, rot, img.shape, BLACK_DPI)
        y0, y1 = int(np.ceil(y0)) + 1, int(np.floor(y1)) - 1
        x0, x1 = int(np.ceil(x0)) + 1, int(np.floor(x1)) - 1
        y0, x0, y1, x1 = max(0, y0), max(0, x0), min(img.shape[0], y1), min(img.shape[1], x1)
        if y1 > y0 and x1 > x0:
            worst = max(worst, int(img[y0:y1, x0:x1, :3].max()))
    return worst <= 16, worst


def _pixels(base_doc, out_doc, i, drawn, dpi=RASTER_DPI):
    # Rendered in colour and then reduced to one channel here: PDFium's greyscale mode smooths text
    # differently from its colour mode, and a picture page holds a colour rendering of the page.
    a, crop, rot = _render(base_doc, i, dpi)
    b, _, _ = _render(out_doc, i, dpi)
    if a.shape != b.shape:
        return False, -1
    a = a[..., :3].sum(axis=2, dtype=np.int16) // 3
    b = b[..., :3].sum(axis=2, dtype=np.int16) // 3
    mask = np.zeros(a.shape, bool)
    for r in drawn:
        y0, y1, x0, x1 = _to_px(r, crop, rot, a.shape, dpi)
        mask[max(0, int(y0) - DILATE_PX):int(np.ceil(y1)) + DILATE_PX,
             max(0, int(x0) - DILATE_PX):int(np.ceil(x1)) + DILATE_PX] = True
    # A pixel passes when some pixel within 1 px in the other render is within PIXEL_DIFF of it, both ways. Only
    # pixels that differ from the same place in the other render can fail, so only those are looked at.
    ys, xs = np.nonzero((np.abs(a - b) > PIXEL_DIFF) & ~mask)
    if not len(ys):
        return True, 0
    worst = 0
    Hh, Ww = a.shape
    for p, q in ((a, b), (b, a)):
        pv = p[ys, xs]
        best = np.full(len(ys), 255, np.int16)
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                best = np.minimum(best, np.abs(pv - q[np.clip(ys + dy, 0, Hh - 1), np.clip(xs + dx, 0, Ww - 1)]))
        worst = max(worst, int((best > PIXEL_DIFF).sum()))
    return worst == 0, worst


def _font_programs_and_maps(pdf: pikepdf.Pdf) -> set:
    skip = set()
    for obj in pdf.objects:
        if not isinstance(obj, (pikepdf.Dictionary, pikepdf.Stream)):
            continue
        for k in ("/FontFile", "/FontFile2", "/FontFile3", "/ToUnicode", "/CIDToGIDMap", "/CIDSet"):
            v = obj.get(k)
            if isinstance(v, pikepdf.Stream) and v.is_indirect:
                skip.add(v.objgen)
        if str(obj.get("/Subtype", "")) == "/Type0" and isinstance(obj.get("/Encoding"), pikepdf.Stream):
            skip.add(obj.Encoding.objgen)
        if isinstance(obj, pikepdf.Array):
            continue
    return skip


def _is_icc(stream) -> bool:
    try:
        head = stream.read_bytes()[:40]
    except Exception:  # noqa: BLE001
        return False
    return len(head) >= 40 and head[36:40] == b"acsp"


def _scan_objects(pdf: pikepdf.Pdf, targets: list[str]) -> list[str]:
    """Targets found in string and name objects (decoded) and in decompressed streams (raw)."""
    found = []
    if not targets:
        return found
    raw_targets = [t for t in targets if len(t) >= MIN_RAW_TARGET]
    pats = [(t, [t.encode("latin-1", "ignore"), t.encode("utf-16-be")]) for t in raw_targets]
    skip = _font_programs_and_maps(pdf)

    def look(text: str, where: str):
        n = po.normalise(text)
        for t in targets:
            if t in n:
                found.append(f"{_label(t, targets)} in {where}")

    def walk(o, where, depth=0, key=""):
        if depth > 40:
            return
        if isinstance(o, pikepdf.String):
            if key not in FONT_NAME_KEYS:
                try:
                    look(str(o), where)
                except Exception:  # noqa: BLE001
                    look(bytes(o).decode("latin-1"), where)
        elif isinstance(o, pikepdf.Name):
            if key not in FONT_NAME_KEYS:
                look(str(o)[1:], where)
        elif isinstance(o, pikepdf.Array):
            for v in o:
                if not (isinstance(v, pikepdf.Object) and v.is_indirect):
                    walk(v, where, depth + 1, key)
        elif isinstance(o, pikepdf.Dictionary) or isinstance(o, pikepdf.Stream):
            for k, v in o.items():
                if k == "/CIDSystemInfo" or (isinstance(v, pikepdf.Object) and v.is_indirect):
                    continue
                walk(v, where, depth + 1, k)

    for obj in pdf.objects:
        if not isinstance(obj, pikepdf.Object):
            continue
        where = f"object {obj.objgen[0]}"
        if isinstance(obj, (pikepdf.Dictionary, pikepdf.Array, pikepdf.String, pikepdf.Name)) or isinstance(obj, pikepdf.Stream):
            walk(obj, where)
        if isinstance(obj, pikepdf.Stream) and pats:
            if obj.objgen in skip or str(obj.get("/Subtype", "")) == "/Image" or str(obj.get("/Type", "")) == "/CMap" \
                    or _is_icc(obj):
                continue
            try:
                data = obj.read_bytes().lower()
            except Exception:  # noqa: BLE001 - a stream we cannot decode is searched as it is stored
                data = obj.read_raw_bytes().lower()
            for t, forms in pats:
                if any(f and f in data for f in forms):
                    found.append(f"{_label(t, targets)} in the bytes of {where}")
    return sorted(set(found))


def check(base: bytes | Path, out: bytes | Path, marks: dict[int, list], drawn: dict[int, list] | None = None,
          targets=(), changed_pages=(), picture_pages=(), picture_dpi: int = 300) -> dict:
    """Section 5.4 on a redacted file. `marks` and `drawn` map 1-based page numbers to user-space boxes; `targets`
    are normalised strings (pdfobjects.normalise). `changed_pages` are pages without marks the engine still
    changed (hidden content removed): they get the pixel check too. `picture_pages` were drawn as a picture at
    300 dpi: their pixels are compared at 300 dpi, where the picture is drawn one to one (at 150 dpi PDFium's
    picture scaling and its anti-aliasing of the vector page differ by more than the tolerance on thin turned
    strokes). `picture_dpi` is that picture's resolution when another engine drew it (redact.py: 200 dpi)."""
    base_b = base if isinstance(base, (bytes, bytearray)) else Path(base).read_bytes()
    out_b = out if isinstance(out, (bytes, bytearray)) else Path(out).read_bytes()
    drawn = drawn if drawn is not None else marks
    targets = sorted({t for t in targets if t})
    scan = [t for t in targets if len(t) >= MIN_TARGET]
    rep: dict = {"ok": False, "pages": {}, "doc": {}, "failures": [], "targets_scanned": len(scan),
                 "targets_too_short": len(targets) - len(scan)}
    fail = rep["failures"]
    with _LOCK:
        bd, od = pdfium.PdfDocument(bytes(base_b)), pdfium.PdfDocument(bytes(out_b))
    pk = pikepdf.open(io.BytesIO(bytes(out_b)))
    try:
        with _LOCK:
            n_base, n_out = len(bd), len(od)
        rep["doc"]["pages"] = n_base == n_out
        if n_base != n_out:
            fail.append(f"page count {n_out}, base has {n_base}")
            return rep
        pdfium_text = []
        own_text = []
        for i in range(n_out):
            pno = i + 1
            m = [tuple(r) for r in marks.get(pno, [])]
            d = [tuple(r) for r in drawn.get(pno, m)]
            with _LOCK:
                chars = page_chars(od, i)
            pdfium_text.append("".join(c[0] for c in chars))
            try:
                w = po.read_page(pk, pk.pages[i])
                own_text.append(po.text_of(w.glyphs))
                read_ok = True
            except Exception as e:  # noqa: BLE001
                w, read_ok = None, False
                own_text.append("")
                if m:
                    fail.append(f"page {pno}: our reader cannot parse it ({type(e).__name__})")
            if not m and pno not in changed_pages:
                continue
            r: dict = {}
            if m:
                with _LOCK:
                    r["black"], r["black_max"] = _black(od, i, d)
                idx = po.BoxIndex(m)
                under = [c[0] for c in chars if c[1] is not None and under_tight(c[1], idx.near(box_of(c[1])))]
                r["pdfium_under"] = len(under)
                if w is not None:
                    own = [g for g in w.glyphs for qb in [po.bbox(g.quad)]
                           if po.glyph_under(g.trm, g.box, qb, idx.near(qb))]
                    blind = [u for u in w.unreadable if u[1] is None or any(po.overlaps(u[1], b) for b in m)]
                    r["own_under"] = len(own)
                    r["own_unreadable_near"] = len(blind)
                else:
                    r["own_under"], r["own_unreadable_near"] = -1, -1
                annots = pk.pages[i].obj.get("/Annots") or []
                over = 0
                for an in annots:
                    try:
                        q = [float(v) for v in an.get("/Rect", [0, 0, 0, 0])]
                    except Exception:  # noqa: BLE001
                        continue
                    ab = (min(q[0], q[2]), min(q[1], q[3]), max(q[0], q[2]), max(q[1], q[3]))
                    if any(po.overlaps(ab, b) for b in m):
                        over += 1
                r["annots_over"] = over
            with _LOCK:
                r["pixels"], r["pixels_diff"] = _pixels(bd, od, i, d, picture_dpi if pno in picture_pages else RASTER_DPI)
            ok = r["pixels"]
            if m:
                ok = ok and r["black"] and r["pdfium_under"] == 0 and r["own_under"] == 0 \
                    and r["own_unreadable_near"] == 0 and r["annots_over"] == 0
            r["ok"] = bool(ok)
            if not ok:
                bad = [k for k in ("black", "pixels") if not r.get(k, True)] + \
                      [k for k in ("pdfium_under", "own_under", "own_unreadable_near", "annots_over") if r.get(k, 0)]
                fail.append(f"page {pno}: " + ", ".join(bad))
            rep["pages"][pno] = r
        # strings, everywhere
        hits = []
        for i, t in enumerate(pdfium_text):
            n = po.normalise(t)
            hits += [(i + 1, f"{_label(x, scan)} in PDFium's text of page {i + 1}") for x in scan if x in n]
        for i, t in enumerate(own_text):
            n = po.normalise(t)
            hits += [(i + 1, f"{_label(x, scan)} in our reading of page {i + 1}") for x in scan if x in n]
        for i, page in enumerate(pk.pages):
            for an in page.obj.get("/Annots") or []:
                ap = an.get("/AP")
                streams = []
                if isinstance(ap, pikepdf.Dictionary):
                    for k in ("/N", "/R", "/D"):
                        v = ap.get(k)
                        if isinstance(v, pikepdf.Stream):
                            streams.append(v)
                        elif isinstance(v, pikepdf.Dictionary):
                            streams += [s for s in v.values() if isinstance(s, pikepdf.Stream)]
                for s in streams:
                    try:
                        n = po.normalise(po.text_of(po.read_stream(pk, s).glyphs))
                    except Exception:  # noqa: BLE001
                        continue
                    hits += [(i + 1, f"{_label(x, scan)} in an annotation's appearance on page {i + 1}") for x in scan if x in n]
        hits += [(None, h) for h in _scan_objects(pk, scan)]
        rep["doc"]["strings_found"] = [h for _, h in hits]
        rep["doc"]["string_pages"] = sorted({p for p, _ in hits if p})
        if hits:
            fail += [h for _, h in hits[:20]]
        # one revision
        revs = out_b.count(b"startxref")
        rep["doc"]["revision"] = revs == 1 and "/Prev" not in pk.trailer
        if not rep["doc"]["revision"]:
            fail.append(f"{revs} revisions in the file")
        # clean
        left = [k for k in DROPPED_ROOT if k in pk.Root]
        if "/Info" in pk.trailer:
            left.append("/Info")
        for obj in pk.objects:
            if isinstance(obj, (pikepdf.Dictionary, pikepdf.Stream)):
                for k in DROPPED_ANYWHERE:
                    if k in obj and not (k == "/Metadata" and False):
                        left.append(f"{k} in object {obj.objgen[0]}")
                if str(obj.get("/Type", "")) == "/EmbeddedFile":
                    left.append(f"embedded file {obj.objgen[0]}")
        rep["doc"]["clean"] = not left
        if left:
            fail.append("left in the file: " + ", ".join(sorted(set(left))[:10]))
        rep["ok"] = not fail
        return rep
    finally:
        pk.close()
        with _LOCK:
            bd.close()
            od.close()
