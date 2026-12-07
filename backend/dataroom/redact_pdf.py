"""True redaction of a PDF: boxes in, a PDF out in which what lay under the boxes no longer exists (plan 5.2).

    result = redact_pdf.apply(pdf_bytes, marks, strings=())
    result.pdf       the redacted file (bytes); every page is kept, text stays text
    result.report    what was done per page and why, and the verification report (verify.py)

It raises NotRedacted when even the picture fallback cannot be verified; nothing is produced then, so nothing
can be served (fail closed).

Per page with marks, three ways, tried in order until verify.check passes for that page:
  native    content-level removal (pdfobjects): glyphs, picture pixels, path geometry under the box are taken
            out; text elsewhere stays text, pictures keep their format, nothing else on the page moves
  wide      the same with the wider glyph rule (any horizontal overlap), for a page where PDFium and our width
            reading disagree by a fraction of a point at a box edge (M2 saw this on LibreOffice and Collabora files)
  fallback  the page drawn at 300 dpi with the boxes burned in, stored as the smallest exact picture (grey, a
            palette, or colour, PNG-predicted Flate), with an invisible text layer of the page's words minus
            every word a box touches: sharp enough, searchable, never a leak

Then a black box is drawn over each mark, grown to cover every glyph taken whole and every JPEG block painted.
Annotations under a mark go. Annotations and form fields anywhere whose text holds a redacted string go. The
whole file loses its outline, named destinations, attachments, scripts, XMP and Info metadata, structure tree,
page thumbnails, private application data, alternate pictures, XFA, and content in optional-content groups that
are off. The output is written fresh (one revision) and the same input always gives the same bytes.

Marks are boxes as the viewer has them (redact.Box: page, x, y, w, h as fractions of the shown page, rotation
applied), padded by PAD as redact.Box.clamp pads them; or `PageRect(page, x0, y0, x1, y1)` in user space points.
"""
from __future__ import annotations

import io
import math
import re
import struct
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pikepdf
import pypdfium2 as pdfium
from pikepdf import Name

from . import pdfobjects as po
from . import verify

try:
    from .copies import _pdfium as _LOCK
except Exception:  # noqa: BLE001
    _LOCK = threading.Lock()

ENGINE = "redact_pdf/1"
PAD = 0.002                 # as redact.PAD: a little margin round each box, fractions of the shown page
FALLBACK_DPI = 300
MODES = ("native", "wide", "fallback")


@dataclass
class PageRect:
    page: int               # 1-based
    x0: float
    y0: float
    x1: float
    y1: float


@dataclass
class Result:
    pdf: bytes
    report: dict = field(default_factory=dict)


class NotRedacted(Exception):
    def __init__(self, message: str, report: dict):
        super().__init__(message)
        self.report = report


# ------------------------------------------------------------------------------------------------ marks
def _from_view(box, crop, rot):
    """Fractions of the shown page (origin top left, rotation applied) to a user-space rectangle."""
    x0, y0 = max(0.0, box.x - PAD), max(0.0, box.y - PAD)
    x1, y1 = min(1.0, box.x + box.w + PAD), min(1.0, box.y + box.h + PAD)
    for _ in range((rot // 90) % 4):          # undo one quarter turn clockwise
        x0, y0, x1, y1 = y0, 1 - x1, y1, 1 - x0
    cl, cb, cr, ct = crop
    w, h = cr - cl, ct - cb
    return (cl + x0 * w, ct - y1 * h, cl + x1 * w, ct - y0 * h)


def _user_rects(doc: pdfium.PdfDocument, marks) -> dict[int, list[tuple]]:
    out: dict[int, list[tuple]] = {}
    n = len(doc)
    for m in marks:
        p = int(m.page)
        if not 1 <= p <= n:
            raise ValueError("a box is on a page the document does not have")
        if hasattr(m, "x0"):
            r = (min(m.x0, m.x1), min(m.y0, m.y1), max(m.x0, m.x1), max(m.y0, m.y1))
        else:
            if m.w <= 0 or m.h <= 0:
                continue
            pg = doc[p - 1]
            try:
                r = _from_view(m, pg.get_cropbox(), pg.get_rotation())
            finally:
                pg.close()
        if r[2] - r[0] > 0 and r[3] - r[1] > 0:
            out.setdefault(p, []).append(tuple(float(v) for v in r))
    return out


# ---------------------------------------------------------------------------------------------- targets
def _targets(doc: pdfium.PdfDocument, rects: dict[int, list], strings):
    """Which strings must be gone from the output, and which marked strings still show elsewhere.

    The base file's characters (PDFium) are read in order with a flag: under a mark by the tight rule. A
    candidate is each mark's whole text, each of its words of 4 or more letters, and each string the caller
    names. A candidate whose every occurrence is fully under marks is a target; one with unmarked occurrences
    is listed as still visible elsewhere (for whole marks and named strings only)."""
    seq, flags = [], []
    per_box: list[list[str]] = []
    for i in range(len(doc)):
        chars = verify.page_chars(doc, i)
        boxes = rects.get(i + 1, [])
        box_text = [[] for _ in boxes]
        idx = po.BoxIndex(boxes)
        for ch, tight, _loose in chars:
            marked = False
            if tight is not None:
                for k, b in idx.near_idx(verify.box_of(tight)):
                    if verify.under_tight(tight, [b]):
                        box_text[k].append(ch)
                        marked = True
            for c in po.normalise(ch):
                seq.append(c)
                flags.append(marked)
        per_box += [["".join(t)] for t in box_text]
        seq.append(" ")                                   # pages do not run into each other
        flags.append(False)
    text = "".join(seq)
    marked = np.array(flags, bool)
    cands: dict[str, str] = {}
    whole: set[str] = set()
    for (t,) in per_box:
        n = po.normalise(t)
        if n:
            cands.setdefault(n, t.strip())
            whole.add(n)
        for w in re.findall(r"\w[\w&'.-]*\w", t):
            nw = po.normalise(w)
            if len(nw) >= 4:
                cands.setdefault(nw, w)
    for s in strings:
        n = po.normalise(s)
        if n:
            cands.setdefault(n, s)
            whole.add(n)
    targets, elsewhere = [], []
    for n, shown in sorted(cands.items()):
        total = unmarked = 0
        start = text.find(n)
        while start >= 0:
            total += 1
            if not marked[start:start + len(n)].all():
                unmarked += 1
            start = text.find(n, start + 1)
        if unmarked == 0:
            targets.append(n)
        elif n in whole:
            elsewhere.append({"text": shown, "unmarked": unmarked, "occurrences": total})
    return targets, elsewhere


# ------------------------------------------------------------------------------------------------ pages
def _grow(boxes, removed):
    """Each box grown to cover what was taken whole under it (glyph boxes, painted picture blocks)."""
    grown = [list(b) for b in boxes]
    changed = True
    while changed:
        changed = False
        for r in removed:
            for g in grown:
                if po.overlaps(r, g) and not po.inside(r, g, 0.0):
                    g[:] = po.union(g, r)
                    changed = True
    return [tuple(g) for g in grown]


def _black(boxes) -> bytes:
    rects = b"".join(f"{po._r(b[0])} {po._r(b[1])} {po._r(b[2] - b[0])} {po._r(b[3] - b[1])} re\n".encode()
                     for b in boxes)
    return b"q 0 g 0 G\n" + rects + b"f\nQ\n"


def _native(pdf: pikepdf.Pdf, page: pikepdf.Page, boxes, wide: bool, hidden) -> dict:
    res = po._res_copy(po.page_resources(page.obj))
    page.obj.Resources = res
    w = po.Walker(pdf, boxes, rewrite=True, wide=wide, hidden=hidden)
    try:
        instrs = po.parse_content(page)
    except Exception as e:  # noqa: BLE001
        raise po.Refuse(f"content cannot be parsed ({type(e).__name__})")
    new, _ = w.run(instrs, res)
    drawn = _grow(boxes, w.removed)
    body = pikepdf.unparse_content_stream(new)
    page.obj.Contents = pdf.make_stream(b"q\n" + body + b"\nQ\n" + _black(drawn))
    return {"stats": {k: v for k, v in w.stats.__dict__.items() if v}, "drawn": drawn}


def _hidden_only(pdf: pikepdf.Pdf, page: pikepdf.Page, hidden) -> int:
    """A page without marks in a file with hidden layers: what the hidden layers draw is taken out."""
    res = po._res_copy(po.page_resources(page.obj))
    w = po.Walker(pdf, (), rewrite=True, hidden=hidden)
    new, changed = w.run(po.parse_content(page), res)
    if changed:
        page.obj.Resources = res
        page.obj.Contents = pdf.make_stream(pikepdf.unparse_content_stream(new))
    return w.stats.hidden_removed if changed else 0


def _picture_stream(pdf: pikepdf.Pdf, img) -> pikepdf.Stream:
    """The smallest exact form of a page picture: grey when it has no colour, a palette when it has 256 colours
    or fewer, otherwise RGB; always PNG-predicted Flate, written by Pillow's PNG encoder (adaptive row filters)."""
    from PIL import Image
    arr = np.asarray(img)
    mode = "RGB"
    if (arr[..., 0] == arr[..., 1]).all() and (arr[..., 1] == arr[..., 2]).all():
        img = Image.fromarray(np.ascontiguousarray(arr[..., 0]), "L")
        mode = "L"
    else:
        colours = img.getcolors(256)
        if colours:
            pal = sorted(c for _, c in colours)
            packed = (arr[..., 0].astype(np.uint32) << 16) | (arr[..., 1].astype(np.uint32) << 8) | arr[..., 2]
            keys = np.array([(r << 16) | (g << 8) | b for r, g, b in pal], np.uint32)
            idx = np.searchsorted(keys, packed).astype(np.uint8)
            img = Image.fromarray(idx, "P")
            img.putpalette([v for c in pal for v in c])
            mode = "P"
    buf = io.BytesIO()
    img.save(buf, "PNG", compress_level=9)
    png = buf.getvalue()
    pos, idat, palette, depth = 8, [], b"", 8
    while pos < len(png):
        n, typ = struct.unpack(">I4s", png[pos:pos + 8])
        data = png[pos + 8:pos + 8 + n]
        if typ == b"IHDR":
            depth = data[8]
        elif typ == b"PLTE":
            palette = data
        elif typ == b"IDAT":
            idat.append(data)
        pos += 12 + n
    W, H = img.size
    ncomp = {"L": 1, "P": 1, "RGB": 3}[mode]
    s = pikepdf.Stream(pdf, b"".join(idat))
    s.Type, s.Subtype, s.Width, s.Height, s.BitsPerComponent = Name.XObject, Name.Image, W, H, depth
    s.Filter = Name.FlateDecode
    s.DecodeParms = pikepdf.Dictionary(Predictor=15, Colors=ncomp, BitsPerComponent=depth, Columns=W)
    if mode == "P":
        s.ColorSpace = pikepdf.Array([Name.Indexed, Name.DeviceRGB, len(palette) // 3 - 1, pikepdf.String(palette)])
    else:
        s.ColorSpace = Name.DeviceGray if mode == "L" else Name.DeviceRGB
    return s


def _words(chars):
    """PDFium characters grouped into words: (loose box, text, tight boxes)."""
    words, cur = [], None
    for ch, tight, loose in chars:
        if tight is None:
            if cur:
                words.append(cur)
            cur = None
            continue
        if cur:
            cur = [po.union(cur[0], loose), cur[1] + ch, cur[2] + [tight]]
        else:
            cur = [loose, ch, [tight]]
    if cur:
        words.append(cur)
    return words


def _fallback(pdf: pikepdf.Pdf, i: int, src_doc: pdfium.PdfDocument, boxes, helv) -> dict:
    with _LOCK:
        pg = src_doc[i]
        try:
            crop = pg.get_cropbox()
            rot = pg.get_rotation()
            # rendered upright (the page's own turn undone), so the picture lies on the crop box in user space
            bm = pg.render(scale=FALLBACK_DPI / 72, rotation=(360 - rot) % 360, draw_annots=False,
                           may_draw_forms=False)
            img = bm.to_pil().convert("RGB")
        finally:
            pg.close()
        chars = verify.page_chars(src_doc, i)
    cl, cb, cr, ct = crop
    W, H = img.size
    sx, sy = W / (cr - cl), H / (ct - cb)
    arr = np.array(img)
    drawn = []
    for b in boxes:
        x0, x1 = max(0, int(math.floor((b[0] - cl) * sx))), min(W, int(math.ceil((b[2] - cl) * sx)))
        y0, y1 = max(0, int(math.floor((ct - b[3]) * sy))), min(H, int(math.ceil((ct - b[1]) * sy)))
        if x1 > x0 and y1 > y0:
            arr[y0:y1, x0:x1] = 0
            drawn.append((cl + x0 / sx, ct - y1 / sy, cl + x1 / sx, ct - y0 / sy))
    from PIL import Image
    pic = _picture_stream(pdf, Image.fromarray(arr, "RGB"))
    text = []
    kept = dropped = 0
    hw = po.Font(helv)
    for loose, s, tights in _words(chars):
        if any(po.overlaps(loose, b) for b in boxes) or verify.under_tight_any(tights, boxes):
            dropped += 1
            continue
        enc = s.encode("cp1252", "replace")
        wl, wb, wr, wt = loose
        h = max(wt - wb, 1.0) / (hw.asc - hw.dsc)          # the font's metric box fills the word's box
        nat = sum(hw.width(bytes([c])) for c in enc) * h or 1.0
        tz = max(1.0, (wr - wl) / nat * 100)                 # and is exactly as wide as the word on the page
        base = wb - hw.dsc * h
        text.append(f"BT 3 Tr /RdF {po._r(h)} Tf {po._r(tz)} Tz 1 0 0 1 {po._r(wl)} {po._r(base)} Tm ".encode()
                    + pikepdf.String(enc).unparse() + b" Tj ET\n")
        kept += 1
    page = pdf.pages[i]
    page.obj.Resources = pikepdf.Dictionary(XObject=pikepdf.Dictionary(RdPage=pdf.make_indirect(pic)),
                                            Font=pikepdf.Dictionary(RdF=helv))
    head = f"q {po._r(cr - cl)} 0 0 {po._r(ct - cb)} {po._r(cl)} {po._r(cb)} cm /RdPage Do Q\n".encode()
    page.obj.Contents = pdf.make_stream(head + b"".join(text))
    for k in ("/Group",):
        if k in page.obj:
            del page.obj[k]
    return {"drawn": drawn, "words_kept": kept, "words_dropped": dropped, "picture_bytes": len(pic.read_raw_bytes())}


# ------------------------------------------------------------------------------------------- annotations
def _rect(an):
    try:
        q = [float(v) for v in an.get("/Rect", [0, 0, 0, 0])]
    except Exception:  # noqa: BLE001
        return (0.0, 0.0, 0.0, 0.0)
    return (min(q[0], q[2]), min(q[1], q[3]), max(q[0], q[2]), max(q[1], q[3]))


def _annot_text(pdf, an) -> str:
    parts = []
    for k in ("/Contents", "/T", "/TU", "/TM", "/V", "/DV", "/RC", "/Subj", "/CA"):
        v = an.get(k)
        if isinstance(v, pikepdf.String):
            parts.append(str(v))
        elif isinstance(v, pikepdf.Stream):
            try:
                parts.append(v.read_bytes().decode("latin-1"))
            except Exception:  # noqa: BLE001
                pass
    mk = an.get("/MK")
    if isinstance(mk, pikepdf.Dictionary):
        parts += [str(v) for v in mk.values() if isinstance(v, pikepdf.String)]
    ap = an.get("/AP")
    if isinstance(ap, pikepdf.Dictionary):
        for v in ap.values():
            streams = [v] if isinstance(v, pikepdf.Stream) else \
                [s for s in v.values() if isinstance(s, pikepdf.Stream)] if isinstance(v, pikepdf.Dictionary) else []
            for s in streams:
                try:
                    parts.append(po.text_of(po.read_stream(pdf, s).glyphs))
                except Exception:  # noqa: BLE001
                    pass
    parent = an.get("/Parent")
    depth = 0
    while isinstance(parent, pikepdf.Dictionary) and depth < 20:
        for k in ("/T", "/V", "/DV", "/TU"):
            v = parent.get(k)
            if isinstance(v, pikepdf.String):
                parts.append(str(v))
        parent = parent.get("/Parent")
        depth += 1
    return po.normalise(" ".join(parts))


def _remove_annotations(pdf: pikepdf.Pdf, page_boxes: dict[int, list], targets) -> dict:
    """Annotations under a mark, attachments, and annotations or fields whose text holds a target. Returns counts,
    and removes the widgets' fields from the form."""
    removed: set = set()
    counts = {"under_box": 0, "holding_text": 0, "attachments": 0}
    scan = [t for t in targets if len(t) >= verify.MIN_TARGET]
    for i, page in enumerate(pdf.pages):
        annots = page.obj.get("/Annots")
        if annots is None:
            continue
        keep = pikepdf.Array()
        boxes = page_boxes.get(i + 1, [])
        for an in annots:
            if not isinstance(an, pikepdf.Dictionary):
                continue
            why = None
            if str(an.get("/Subtype", "")) == "/FileAttachment":
                why = "attachments"
            elif boxes and any(po.overlaps(_rect(an), b) for b in boxes):
                why = "under_box"
            elif scan:
                t = _annot_text(pdf, an)
                if any(x in t for x in scan):
                    why = "holding_text"
            if why:
                counts[why] += 1
                if an.is_indirect:
                    removed.add(an.objgen)
                popup = an.get("/Popup")
                if isinstance(popup, pikepdf.Dictionary) and popup.is_indirect:
                    removed.add(popup.objgen)
            else:
                keep.append(an)
        page.obj.Annots = pikepdf.Array([a for a in keep if not (a.is_indirect and a.objgen in removed)])
        if not len(page.obj.Annots):
            del page.obj["/Annots"]
    form = pdf.Root.get("/AcroForm")
    counts["fields"] = 0
    if isinstance(form, pikepdf.Dictionary):
        if "/XFA" in form:
            del form["/XFA"]

        def prune(arr, depth=0):
            out = pikepdf.Array()
            for f in arr:
                if not isinstance(f, pikepdf.Dictionary) or depth > 30:
                    continue
                if f.is_indirect and f.objgen in removed:
                    counts["fields"] += 1
                    continue
                if scan and any(isinstance(f.get(k), pikepdf.String) and any(x in po.normalise(str(f.get(k))) for x in scan)
                                for k in ("/V", "/DV")):
                    counts["fields"] += 1
                    _drop_widgets(pdf, f)
                    continue
                kids = f.get("/Kids")
                if isinstance(kids, pikepdf.Array):
                    nk = prune(kids, depth + 1)
                    if not len(nk) and len(kids):
                        counts["fields"] += 1
                        continue
                    f.Kids = nk
                out.append(f)
            return out
        if isinstance(form.get("/Fields"), pikepdf.Array):
            form.Fields = prune(form.Fields)
    return counts


def _drop_widgets(pdf, field):
    """Take a field's widgets (itself, if merged, and its kids) off every page."""
    ids = set()
    stack = [field]
    while stack:
        f = stack.pop()
        if f.is_indirect:
            ids.add(f.objgen)
        kids = f.get("/Kids")
        if isinstance(kids, pikepdf.Array):
            stack += [k for k in kids if isinstance(k, pikepdf.Dictionary)]
    for page in pdf.pages:
        an = page.obj.get("/Annots")
        if an is not None:
            page.obj.Annots = pikepdf.Array([a for a in an if not (a.is_indirect and a.objgen in ids)])


_ROOT_KEEP = ("/Type", "/Pages", "/AcroForm", "/OCProperties", "/Version", "/Extensions", "/Lang",
              "/ViewerPreferences", "/PageLayout", "/PageMode", "/OutputIntents")
_NO_FOLLOW = ("/Parent",)


def _holds(obj, targets) -> bool:
    """Whether a string or name anywhere in the object's tree (not back up into pages) holds a target."""
    if not targets:
        return False
    seen, stack, parts = set(), [obj], []
    while stack and len(seen) < 20000:
        o = stack.pop()
        if isinstance(o, (pikepdf.Dictionary, pikepdf.Stream, pikepdf.Array)):
            if o.is_indirect:
                if o.objgen in seen:
                    continue
                seen.add(o.objgen)
            if isinstance(o, pikepdf.Array):
                stack.extend(o)
            elif str(o.get("/Type", "")) in ("/Page", "/Pages"):
                continue                                  # the pages are checked on their own
            else:
                for k, v in o.items():
                    parts.append(k)
                    if k not in _NO_FOLLOW:
                        stack.append(v)
        elif isinstance(o, (pikepdf.String, pikepdf.Name)):
            parts.append(str(o))
    text = po.normalise(" ".join(parts))
    return any(t in text for t in targets)


def _scrub(pdf: pikepdf.Pdf, targets=()) -> list[str]:
    dropped = []
    for k in verify.DROPPED_ROOT:
        if k in pdf.Root:
            del pdf.Root[k]
            dropped.append(k[1:])
    for k in list(pdf.Root.keys()):
        # anything else at the root that names a target (page labels, viewer extensions) goes too
        if k not in _ROOT_KEEP and _holds(pdf.Root[k], targets):
            del pdf.Root[k]
            dropped.append(k[1:])
    if "/Info" in pdf.trailer:
        del pdf.trailer["/Info"]
        dropped.append("Info")
    for obj in pdf.objects:
        if isinstance(obj, (pikepdf.Dictionary, pikepdf.Stream)):
            for k in verify.DROPPED_ANYWHERE + ("/StructParents", "/StructParent"):
                if k in obj:
                    del obj[k]
                    if k[1:] not in dropped:
                        dropped.append(k[1:])
    for page in pdf.pages:
        for k in verify.DROPPED_ANYWHERE + ("/B", "/StructParents"):
            if k in page.obj:
                del page.obj[k]
    return dropped


# -------------------------------------------------------------------------------------------------- build
def _build(src: bytes, rects: dict[int, list], plan: dict[int, str], targets) -> tuple[bytes, dict]:
    info: dict = {"pages": {}, "doc": {}}
    with pikepdf.open(io.BytesIO(src)) as pdf:
        hidden = po.hidden_groups(pdf)
        info["doc"]["annotations"] = _remove_annotations(pdf, rects, targets)
        need_fallback = [p for p, m in plan.items() if m == "fallback"]
        changed_pages = []
        hidden_removed = 0
        for i, page in enumerate(pdf.pages):
            p = i + 1
            if p in rects and plan[p] != "fallback":
                t = time.perf_counter()
                try:
                    r = _native(pdf, page, rects[p], plan[p] == "wide", hidden)
                    info["pages"][p] = {"mode": plan[p], **r, "ms": round((time.perf_counter() - t) * 1000, 1)}
                except po.Refuse as e:
                    info["pages"][p] = {"mode": "fallback", "refused": str(e)}
                    need_fallback.append(p)
            elif p not in rects and hidden:
                try:
                    n = _hidden_only(pdf, page, hidden)
                except po.Refuse as e:
                    raise NotRedacted(f"page {p}: hidden content cannot be removed ({e})", info)
                if n:
                    changed_pages.append(p)
                    hidden_removed += n
        info["doc"]["hidden_removed"] = hidden_removed
        info["doc"]["changed_pages"] = changed_pages
        if need_fallback:
            helv = pdf.make_indirect(pikepdf.Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica,
                                                        Encoding=Name.WinAnsiEncoding))
            with _LOCK:
                src_doc = pdfium.PdfDocument(src)
            try:
                for p in sorted(set(need_fallback)):
                    t = time.perf_counter()
                    r = _fallback(pdf, p - 1, src_doc, rects[p], helv)
                    prev = info["pages"].get(p, {})
                    info["pages"][p] = {**prev, "mode": "fallback", **r, "ms": round((time.perf_counter() - t) * 1000, 1)}
            finally:
                with _LOCK:
                    src_doc.close()
        info["doc"]["dropped"] = _scrub(pdf, targets)
        buf = io.BytesIO()
        pdf.save(buf, deterministic_id=True, object_stream_mode=pikepdf.ObjectStreamMode.generate,
                 compress_streams=True, linearize=False, fix_metadata_version=False)
    return buf.getvalue(), info


def apply(pdf: bytes | Path, marks, strings=(), *, check: bool = True) -> Result:
    """Redact. `marks`: redact.Box-like (page, x, y, w, h fractions of the shown page) or PageRect. `strings`:
    strings the caller knows are redacted (a rule's term), checked for anywhere in the output too."""
    t0 = time.perf_counter()
    src = pdf if isinstance(pdf, (bytes, bytearray)) else Path(pdf).read_bytes()
    src = bytes(src)
    with _LOCK:
        doc = pdfium.PdfDocument(src)
        try:
            rects = _user_rects(doc, marks)
            targets, elsewhere = _targets(doc, rects, strings)
        finally:
            doc.close()
    t_prep = time.perf_counter() - t0
    plan = {p: "native" for p in rects}
    report: dict = {"engine": ENGINE, "attempts": []}
    out, info, ver = b"", {}, {}
    for attempt in range(len(MODES)):
        t = time.perf_counter()
        out, info = _build(src, rects, plan, targets)
        t_build = time.perf_counter() - t
        t = time.perf_counter()
        ver = verify.check(src, out, rects, {p: info["pages"][p]["drawn"] for p in rects}, targets,
                           changed_pages=info["doc"]["changed_pages"],
                           picture_pages=[p for p in rects if info["pages"][p]["mode"] == "fallback"]) if check else {"ok": True, "pages": {}, "doc": {}, "failures": []}
        t_verify = time.perf_counter() - t
        report["attempts"].append({"plan": dict(plan), "build_ms": round(t_build * 1000, 1),
                                   "verify_ms": round(t_verify * 1000, 1), "failures": ver.get("failures", [])})
        if ver["ok"]:
            break
        string_pages = set(ver["doc"].get("string_pages", []))
        failing = {p for p in rects if not ver["pages"].get(p, {}).get("ok", True) or p in string_pages}
        if not failing and ver["doc"].get("strings_found"):
            failing = set(rects)          # found in an object we cannot tie to a page: no native page is trusted
        bump = {}
        for p in failing:
            mode = info["pages"][p]["mode"]
            r = ver["pages"].get(p, {})
            only_pdfium = (r.get("pdfium_under") and r.get("black") and r.get("pixels") and not r.get("own_under")
                           and not r.get("annots_over") and not r.get("own_unreadable_near") and p not in string_pages)
            bump[p] = ("wide" if mode == "native" and only_pdfium else "fallback") if mode != "fallback" else None
        if not bump or any(m is None for m in bump.values()):
            report.update(info)
            report["verify"] = ver
            raise NotRedacted("the redaction could not be verified: " + "; ".join(ver["failures"][:5]), report)
        plan.update(bump)
    else:
        report.update(info)
        report["verify"] = ver
        raise NotRedacted("the redaction could not be verified: " + "; ".join(ver["failures"][:5]), report)
    pages = info["pages"]
    report.update(info)
    report["verify"] = ver
    report["targets"] = len(targets)
    report["still_visible_elsewhere"] = elsewhere
    report["marked_pages"] = len(rects)
    report["native_pages"] = sum(1 for p in rects if pages[p]["mode"] in ("native", "wide"))
    report["fallback_pages"] = sum(1 for p in rects if pages[p]["mode"] == "fallback")
    report["ms"] = {"prepare": round(t_prep * 1000, 1), "total": round((time.perf_counter() - t0) * 1000, 1)}
    report["bytes"] = {"in": len(src), "out": len(out)}
    return Result(out, report)
