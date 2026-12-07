"""Choosing a library font for a font in a PDF (plan section 14.6), and the font library's index.

Package S, the box editor's engine. Rewritten from the Phase 0 M4 spike (spike/m4/pdffonts.py, not merged).

Step 1, name. The embedded font's name without its subset prefix (`ABCDEF+Calibri-Bold` is Calibri, bold).
If the library has that family, it is used; otherwise the metric stand-ins in fontmap.json (Calibri ->
Carlito, Arial -> Liberation Sans or Arimo, ...), first one the library has.

Step 2, shape. When the name gives nothing, the glyphs the PDF's own font draws are compared with every
library font: per character of CHARS, the advance width (per 1000 em) and the outline drawn at 64 px and
reduced to 16 x 16. Median width distance first (it cuts thousands of fonts to about fifty, widened to
every font tied with them), then score = width / 5 + shape / 0.01, half each (M4's final matcher: 87.9%
top-1 on body text, 82.8% on headings, 6 to 40 ms a font).

Step 3, class. Too few glyphs, or none (a font not embedded, a Type 3 font): the font's serif, sans or
mono class (from its flags and name) picks the library's default for that class.

Families, not files: the regular, bold and italic of a PDF family map to the real regular, bold and italic
files of the matched family; bold is never faked. When a family lacks the style, the next family in the
same order that has it is used.

The PDF side is read through PDFium (FPDFFont_GetGlyphPath / GetGlyphWidth), never fontTools: a font
program inside an untrusted PDF is not parsed by fontTools in any process (plan 14.6). fontTools reads only
library files, which are public files we chose.

Library. Font files under VDR_FONT_DIRS (colon-separated; default /srv/dataroom/fonts, then the system's
/usr/share/fonts). A file is indexed only when its licence is one we have read (OFL, Apache 2.0, UFL, the
Bitstream Vera / DejaVu terms), told by the folder it sits in (Google Fonts' ofl/, apache/, ufl/) or the
licence text in its own name table. Everything else (GPL, AGPL, unknown) is left out, so it can never be
embedded. The index (VDR_FONT_INDEX, default /srv/dataroom/var/fontindex) is built by
`python -m dataroom.pdffonts index` and re-built only for files whose hash changed.
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import re
import sys
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np

CHARS = ("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
         ".,:;!?-()&%$/'\"@#*+=")
G = 64                      # raster size of the em box
D = 16                      # descriptor grid
SILENT = 1.0                # a shape match scoring under this is used without a notice (provisional, see DECISIONS)
MIN_GLYPHS = 4              # fewer glyphs in common than this: the class decides
FORMAT = 1                  # index format

DEFAULT_DIRS = "/srv/dataroom/fonts:/usr/share/fonts"
DEFAULT_INDEX = "/srv/dataroom/var/fontindex"

_MAP_FILE = Path(__file__).with_name("fontmap.json")
_ALLOWED_DIRS = {"ofl", "apache", "ufl"}
_ALLOWED_TEXT = ("SIL Open Font License", "Open Font License", "OFL", "Apache License", "Ubuntu Font Licence",
                 "Bitstream Vera", "DejaVu", "Arev Fonts")
_REFUSED_TEXT = ("GNU General Public", "GPL", "Affero")
STYLE_WORDS = re.compile(r"(?i)(bold|italic|oblique|regular|semibold|demibold|medium|light|black|heavy|"
                         r"condensed|narrow|book|roman|psmt|mt|ps)$")


# ------------------------------------------------------------------------------------------------ names
def strip_subset(name: str) -> str:
    """'ABCDEF+Calibri-Bold' -> 'Calibri-Bold'."""
    return name.split("+", 1)[1] if len(name) > 7 and name[6] == "+" and name[:6].isalpha() else name


def norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def split_name(pdf_name: str) -> tuple[str, bool, bool]:
    """'ABCDEF+Calibri-BoldItalic' -> ('Calibri', bold, italic); 'Arial,Bold' and 'TimesNewRomanPSMT' too."""
    n = strip_subset(pdf_name)
    low = n.lower()
    bold = any(w in low for w in ("bold", "black", "heavy", "semibold", "demi"))
    italic = "italic" in low or "oblique" in low
    fam = re.split(r"[-,]", n)[0]
    for _ in range(3):
        fam2 = STYLE_WORDS.sub("", fam)
        if fam2 == fam or not fam2:
            break
        fam = fam2
    return fam, bold, italic


def _name_map() -> dict[str, list[str]]:
    data = json.loads(_MAP_FILE.read_text())
    return {norm(k): v for k, v in data["map"].items()}


def font_class(name: str, flags: int = 0) -> str:
    """serif, sans or mono, from the PDF font descriptor's flags (bit 1 fixed pitch, bit 2 serif) and name."""
    low = name.lower()
    if flags & 1 or any(w in low for w in ("courier", "mono", "consol", "typewriter")):
        return "mono"
    if flags & 2 or any(w in low for w in ("times", "serif", "roman", "georgia", "cambria", "garamond", "book")):
        if "sans" not in low:
            return "serif"
    return "sans"


# --------------------------------------------------------------------------------------- the rasteriser
def raster(contours, units_per_em: float) -> np.ndarray:
    """Even-odd fill of polygons in font units (y up), in an em box from -0.25 em to 1.0 em high and 1.25 em
    wide, at G px, reduced to D x D. Both sides (library and PDF) go through this one function."""
    from PIL import Image, ImageDraw
    s = G / (1.25 * units_per_em)
    acc = np.zeros((G, G), dtype=bool)
    for c in contours:
        if len(c) < 3:
            continue
        img = Image.new("1", (G, G), 0)
        ImageDraw.Draw(img).polygon([(x * s, G - (y + 0.25 * units_per_em) * s) for x, y in c], fill=1)
        acc ^= np.asarray(img, dtype=bool)
    a = acc.astype(np.float32).reshape(D, G // D, D, G // D).mean(axis=(1, 3))
    cols = a.sum(axis=0)          # centred horizontally: side bearings differ between same-design fonts
    if cols.sum() > 0:
        cx = (cols * np.arange(D)).sum() / cols.sum()
        a = np.roll(a, int(round(D / 2 - 0.5 - cx)), axis=1)
    return a


def _bezier(p0, ctrl, n=6):
    out = []
    for i in range(1, n + 1):
        t = i / n
        q = [p0, *ctrl]
        while len(q) > 1:
            q = [((1 - t) * a[0] + t * b[0], (1 - t) * a[1] + t * b[1]) for a, b in zip(q, q[1:])]
        out.append(q[0])
    return out


class _FlatPen:
    """fontTools pen that flattens curves into polygons."""

    def __init__(self, glyphset):
        self.contours, self.cur, self.glyphSet = [], [], glyphset

    def moveTo(self, p):
        self.cur = [p]

    def lineTo(self, p):
        self.cur.append(p)

    def curveTo(self, *pts):
        self.cur += _bezier(self.cur[-1] if self.cur else pts[-1], list(pts))

    def qCurveTo(self, *pts):
        if pts[-1] is None:
            pts = pts[:-1]
            if not self.cur:
                self.cur = [pts[-1]]
        offs, end = list(pts[:-1]), pts[-1]
        if not offs:
            self.cur.append(end)
            return
        for i, c in enumerate(offs):
            nxt = end if i == len(offs) - 1 else ((c[0] + offs[i + 1][0]) / 2, (c[1] + offs[i + 1][1]) / 2)
            self.cur += _bezier(self.cur[-1] if self.cur else c, [c, nxt])

    def closePath(self):
        if self.cur:
            self.contours.append(self.cur)
        self.cur = []

    endPath = closePath

    def addComponent(self, name, tr):
        from fontTools.pens.transformPen import TransformPen
        self.glyphSet[name].draw(TransformPen(self, tr))


def open_static(path: str | Path, axes: dict | None = None):
    """A fontTools TTFont of a library file, a variable font pinned at `axes` (defaults otherwise)."""
    from fontTools.ttLib import TTFont
    f = TTFont(str(path), fontNumber=0)
    if "fvar" in f:
        from fontTools.varLib import instancer
        tags = {a.axisTag: a.defaultValue for a in f["fvar"].axes}
        loc = {k: (axes or {}).get(k, v) for k, v in tags.items()}
        f = instancer.instantiateVariableFont(f, loc)
    return f


def lib_fingerprint(f) -> tuple[np.ndarray, np.ndarray]:
    """(widths per 1000 em, nan where missing; shapes [len(CHARS), D, D]) of an open library font."""
    upem = f["head"].unitsPerEm
    cmap = f.getBestCmap() or {}
    gs = f.getGlyphSet()
    hmtx = f["hmtx"]
    W = np.full(len(CHARS), np.nan, np.float32)
    S = np.zeros((len(CHARS), D, D), np.float32)
    for i, ch in enumerate(CHARS):
        g = cmap.get(ord(ch))
        if g is None or g not in gs:
            continue
        W[i] = hmtx[g][0] * 1000.0 / upem
        pen = _FlatPen(gs)
        try:
            gs[g].draw(pen)
        except Exception:  # noqa: BLE001 - a broken glyph only loses its shape
            continue
        S[i] = raster(pen.contours, upem)
    return W, S


def pdf_fingerprint(fonthandle, chars: str) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """The same descriptor from a PDF font through PDFium, for the characters given (those the page shows).
    (W, S, have)."""
    import pypdfium2.raw as R
    W = np.full(len(CHARS), np.nan, np.float32)
    S = np.zeros((len(CHARS), D, D), np.float32)
    have = np.zeros(len(CHARS), bool)
    for i, ch in enumerate(CHARS):
        if ch not in chars:
            continue
        w = ctypes.c_float()
        if not R.FPDFFont_GetGlyphWidth(fonthandle, ord(ch), ctypes.c_float(1000.0), w):
            continue
        path = R.FPDFFont_GetGlyphPath(fonthandle, ord(ch), ctypes.c_float(1000.0))
        if not path:
            continue
        contours, cur, pend = [], [], []
        for k in range(min(R.FPDFGlyphPath_CountGlyphSegments(path), 5000)):
            seg = R.FPDFGlyphPath_GetGlyphPathSegment(path, k)
            x, y = ctypes.c_float(), ctypes.c_float()
            R.FPDFPathSegment_GetPoint(seg, x, y)
            t = R.FPDFPathSegment_GetType(seg)
            p = (x.value, y.value)
            if t == R.FPDF_SEGMENT_MOVETO:
                if cur:
                    contours.append(cur)
                cur, pend = [p], []
            elif t == R.FPDF_SEGMENT_BEZIERTO:
                pend.append(p)
                if len(pend) == 3:
                    cur += _bezier(cur[-1] if cur else p, pend)
                    pend = []
            else:
                cur.append(p)
            if R.FPDFPathSegment_GetClose(seg) and cur:
                contours.append(cur)
                cur = []
        if cur:
            contours.append(cur)
        if not contours or not (0 < w.value < 5000):
            continue
        W[i] = w.value
        S[i] = raster(contours, 1.0)          # PDFium gives glyph paths in em units
        have[i] = True
    return W, S, have


# ------------------------------------------------------------------------------------------- the library
@dataclass
class LibFont:
    id: str                 # "lib:<family>:<file>[@wght700]"
    path: str
    family: str
    style: str              # "Regular", "Bold", "Italic", "Bold Italic", or the font's own subfamily name
    weight: int
    italic: bool
    cls: str                # serif, sans, mono
    sha: str                # sha256 of the file, first 16 hex: pins a saved edit to these exact bytes
    axes: dict = field(default_factory=dict)

    @property
    def bold(self) -> bool:
        return self.weight >= 600


def _licence_ok(path: Path, f) -> tuple[bool, str]:
    parts = {p.lower() for p in path.parts}
    if parts & _ALLOWED_DIRS:
        return True, "folder " + "/".join(sorted(parts & _ALLOWED_DIRS))
    text = " ".join(str(f["name"].getDebugName(i) or "") for i in (0, 13, 14)) if "name" in f else ""
    if any(w in text for w in _REFUSED_TEXT):
        return False, "GPL or AGPL"
    for w in _ALLOWED_TEXT:
        if w in text:
            return True, w
    return False, "licence not stated"


def _style(f) -> tuple[int, bool, str]:
    os2 = f["OS/2"] if "OS/2" in f else None
    weight = int(getattr(os2, "usWeightClass", 400) or 400)
    italic = bool(os2 and os2.fsSelection & 1) or bool(f["head"].macStyle & 2)
    sub = f["name"].getDebugName(17) or f["name"].getDebugName(2) or "Regular"
    return weight, italic, str(sub)


def _family(f) -> str:
    return str(f["name"].getDebugName(16) or f["name"].getDebugName(1) or "Unknown")


def _cls(f, family: str) -> str:
    post = f["post"] if "post" in f else None
    if post is not None and post.isFixedPitch:
        return "mono"
    panose = getattr(f["OS/2"], "panose", None) if "OS/2" in f else None
    if panose is not None and panose.bFamilyType == 2:
        if panose.bSerifStyle in range(11, 14):
            return "sans"
        if panose.bSerifStyle in range(2, 11):
            return "serif"
    return font_class(family)


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def _files(dirs: list[Path]):
    for d in dirs:
        if d.is_dir():
            for p in sorted(d.rglob("*")):
                if p.suffix.lower() in (".ttf", ".otf") and p.is_file():
                    yield p


def _one_file(p: Path, sha: str):
    """[(LibFont, W, S)] for one file: a static font once, a variable font at its named instances (regular and
    bold at least), so bold matches bold (M4: bold failed without them). [] when not Latin or not allowed."""
    from fontTools.ttLib import TTFont
    try:
        f = TTFont(str(p), fontNumber=0, lazy=True)
        ok, _why = _licence_ok(p, f)
        if not ok or "glyf" not in f:           # TrueType outlines only: what pdfwrite embeds (CFF would be refused there)
            return []
        family = _family(f)
        insts = [{}]
        if "fvar" in f:
            wght = [a for a in f["fvar"].axes if a.axisTag == "wght"]
            insts = [{"wght": w} for w in sorted({400, 700} | {int(i.coordinates.get("wght", 400)) for i in f["fvar"].instances})
                     if wght and wght[0].minValue <= w <= wght[0].maxValue] or [{}]
        out = []
        for ax in insts:
            ff = open_static(p, ax) if ax else TTFont(str(p), fontNumber=0)
            W, S = lib_fingerprint(ff)
            if np.isnan(W[:52]).sum() > 10:            # not a Latin font
                return []
            weight, italic, style = _style(ff)
            if ax.get("wght"):
                weight = int(ax["wght"])
                style = ("Bold" if weight >= 600 else "Regular") + (" Italic" if italic else "") if weight in (400, 700) else f"wght {weight}" + (" Italic" if italic else "")
            fid = f"lib:{family}:{p.name}" + (f"@wght{int(ax['wght'])}" if ax.get("wght") else "")
            out.append((LibFont(fid, str(p), family, style, weight, italic, _cls(ff, family), sha, dict(ax)), W, S))
        return out
    except Exception:  # noqa: BLE001 - a broken library file is left out of the index
        return []


class Library:
    """The indexed font library: metadata, width and shape arrays, by family."""

    def __init__(self, fonts: list[LibFont], W: np.ndarray, S: np.ndarray):
        self.fonts = fonts
        self.W = W.astype(np.float32) if len(fonts) else np.zeros((0, len(CHARS)), np.float32)
        self.S = S.astype(np.float32) / 255.0 if len(fonts) else np.zeros((0, len(CHARS), D, D), np.float32)
        self.by_id = {f.id: f for f in fonts}
        self.by_family: dict[str, list[LibFont]] = {}
        for f in fonts:
            self.by_family.setdefault(norm(f.family), []).append(f)
        self.fam = np.array([norm(f.family) for f in fonts]) if fonts else np.array([], dtype=str)
        self.hash = hashlib.sha256(json.dumps(sorted((f.id, f.sha) for f in fonts)).encode()).hexdigest()[:16]
        self.names = _name_map()
        self._defaults = json.loads(_MAP_FILE.read_text())["class_default"]

    # ---- building and loading
    @classmethod
    def build(cls, dirs: list[Path], out: Path | None = None, old: "Library | None" = None, workers: int = 1) -> "Library":
        """Index every allowed file under `dirs`. Files whose hash is unchanged since `old` are not read again."""
        rows = []
        reuse: dict[str, list[int]] = {}
        if old is not None:
            for i, f in enumerate(old.fonts):
                reuse.setdefault(f"{f.path}|{f.sha}", []).append(i)
        todo = []
        for p in _files(dirs):
            sha = _sha(p)
            got = reuse.get(f"{p}|{sha}")
            if got:
                rows += [(old.fonts[i], old.W[i], (old.S[i] * 255).round().astype(np.uint8)) for i in got]
            else:
                todo.append((p, sha))
        if workers > 1 and len(todo) > 8:
            from multiprocessing import Pool
            with Pool(workers) as pool:
                for res in pool.starmap(_one_file, todo, chunksize=8):
                    rows += [(lf, W, (S * 255).round().astype(np.uint8)) for lf, W, S in res]
        else:
            for p, sha in todo:
                rows += [(lf, W, (S * 255).round().astype(np.uint8)) for lf, W, S in _one_file(p, sha)]
        seen, uniq = set(), []
        for r in rows:
            if r[0].id not in seen:          # the same file reached through two folders
                seen.add(r[0].id)
                uniq.append(r)
        uniq.sort(key=lambda r: r[0].id)
        fonts = [r[0] for r in uniq]
        W = np.stack([r[1] for r in uniq]) if uniq else np.zeros((0, len(CHARS)), np.float32)
        S = np.stack([r[2] for r in uniq]) if uniq else np.zeros((0, len(CHARS), D, D), np.uint8)
        lib = cls(fonts, W, S)
        if out is not None:
            out.mkdir(parents=True, exist_ok=True)
            tmp = out / "index.npz.tmp.npz"
            np.savez(tmp, W=W, S=S)
            os.replace(tmp, out / "index.npz")
            (out / "index.json.tmp").write_text(json.dumps({"format": FORMAT, "hash": lib.hash,
                                                             "fonts": [asdict(f) for f in fonts]}))
            os.replace(out / "index.json.tmp", out / "index.json")
        return lib

    @classmethod
    def load(cls, d: Path) -> "Library":
        meta = json.loads((d / "index.json").read_text())
        if meta.get("format") != FORMAT:
            raise ValueError("font index of another format; build it again")
        z = np.load(d / "index.npz")
        return cls([LibFont(**f) for f in meta["fonts"]], z["W"], z["S"])

    # ---- lookups
    def get(self, font_id: str) -> LibFont | None:
        return self.by_id.get(font_id)

    def families(self) -> list[str]:
        return sorted({f.family for f in self.fonts}, key=str.lower)

    def pick(self, family: str, bold: bool, italic: bool, strict: bool = False) -> LibFont | None:
        """The file of a family for a style: exact weight side and slant first. With `strict`, None when the
        family has no file of that style (bold is never faked)."""
        files = self.by_family.get(norm(family), [])
        if not files:
            return None
        exact = [f for f in files if f.bold == bold and f.italic == italic]
        if exact:
            target = 700 if bold else 400
            return min(exact, key=lambda f: (abs(f.weight - target), f.id))
        if strict:
            return None
        return min(files, key=lambda f: ((f.bold != bold) * 2 + (f.italic != italic), abs(f.weight - (700 if bold else 400)), f.id))

    def default(self, cls_: str, bold: bool, italic: bool) -> LibFont | None:
        for fam in self._defaults.get(cls_, []) + self._defaults.get("sans", []):
            got = self.pick(fam, bold, italic, strict=True) or None
            if got:
                return got
        return min(self.fonts, key=lambda f: (f.cls != cls_, f.bold != bold, f.italic != italic, f.id)) if self.fonts else None

    def by_name(self, pdf_name: str) -> tuple[LibFont | None, str]:
        """Step 1: the family by name, then the metric stand-ins. (font, 'name' or 'map') or (None, '')."""
        fam, bold, italic = split_name(pdf_name)
        whole = strip_subset(pdf_name)
        for key in (fam, whole.split(",")[0]):
            got = self.pick(key, bold, italic, strict=True)
            if got:
                return got, "name"
        keys = [norm(fam), norm(whole)]
        keys += [re.sub(r"(psmt|mt|ps)$", "", k) for k in keys]      # Monotype's PostScript suffixes: TimesNewRomanPSMT
        for k in keys:
            for alt in self.names.get(k, []):
                got = self.pick(alt, bold, italic, strict=True)
                if got:
                    return got, "map"
        return None, ""

    def by_shape(self, W: np.ndarray, S: np.ndarray, have: np.ndarray, bold: bool | None = None,
                 italic: bool | None = None, k: int = 50) -> list[tuple[LibFont, float]]:
        """Step 2: library fonts ranked by width and shape on the characters both have. [] when too few."""
        m = have & ~np.isnan(W)
        if m.sum() < MIN_GLYPHS or not len(self.fonts):
            return []
        LW = self.W[:, m]
        wd = np.median(np.where(np.isnan(LW), 300.0, np.abs(LW - W[m])), axis=1)
        srt = np.sort(wd)
        lim = max(srt[min(k, len(srt)) - 1], srt[0] + 3.0)
        cand = np.where(wd <= lim)[0]
        sd = np.abs(self.S[cand][:, m] - S[m][None]).mean(axis=(1, 2, 3))
        score = 0.5 * wd[cand] / 5.0 + 0.5 * sd / 0.01
        order = np.argsort(score, kind="stable")
        return [(self.fonts[cand[i]], float(score[i])) for i in order]

    def match(self, pdf_name: str, flags: int = 0, fingerprint=None) -> dict:
        """The library font to write a PDF font with: {font, family, style, how, score, notice}.
        `fingerprint` is (W, S, have) from pdf_fingerprint, or None."""
        fam, bold, italic = split_name(pdf_name)
        bold = bold or bool(flags & (1 << 18))          # ForceBold
        italic = italic or bool(flags & (1 << 6))       # Italic
        got, how = self.by_name(pdf_name)
        score = 0.0
        if got is None and fingerprint is not None:
            ranked = self.by_shape(*fingerprint)
            if ranked:
                # the best family that has the style in use; never a faked bold or italic
                for lf, sc in ranked[:200]:
                    real = self.pick(lf.family, bold, italic, strict=True)
                    if real is not None:
                        got, how, score = real, "shape", sc
                        break
        if got is None:
            got, how, score = self.default(font_class(pdf_name, flags), bold, italic), "class", 99.0
        if got is None:
            return {"font": None, "family": None, "style": None, "how": "none", "score": None,
                    "notice": "No font in the library"}
        notice = None
        if how == "class" or (how == "shape" and score > SILENT):
            notice = f"Closest font: {got.family}"
        return {"font": got.id, "family": got.family, "style": got.style, "how": how,
                "score": round(score, 3), "notice": notice}


_LIB: Library | None = None
_LIB_LOCK = threading.Lock()


def font_dirs() -> list[Path]:
    return [Path(p) for p in os.environ.get("VDR_FONT_DIRS", DEFAULT_DIRS).split(":") if p]


def index_dir() -> Path:
    return Path(os.environ.get("VDR_FONT_INDEX", DEFAULT_INDEX))


def library(reload: bool = False) -> Library:
    """The process's library: loaded from the index, or built in memory from the folders when there is no index
    (a few seconds for the system fonts; the CLI below writes a real index)."""
    global _LIB
    with _LIB_LOCK:
        if _LIB is None or reload:
            d = index_dir()
            try:
                _LIB = Library.load(d)
            except (OSError, ValueError, KeyError):
                _LIB = Library.build(font_dirs())
        return _LIB


def set_library(lib: Library | None) -> None:
    """Tests: use this library."""
    global _LIB
    with _LIB_LOCK:
        _LIB = lib


def main(argv: list[str]) -> int:
    if argv[:1] == ["index"]:
        d = index_dir()
        old = None
        try:
            old = Library.load(d)
        except (OSError, ValueError, KeyError):
            pass
        workers = int(argv[1]) if len(argv) > 1 else 1
        lib = Library.build(font_dirs(), d, old, workers)
        print(f"{len(lib.fonts)} fonts in {len(lib.families())} families, hash {lib.hash}, index {d}")
        return 0
    print("usage: python -m dataroom.pdffonts index [workers]", file=sys.stderr)
    return 2


if __name__ == "__main__":     # pragma: no cover
    sys.exit(main(sys.argv[1:]))
