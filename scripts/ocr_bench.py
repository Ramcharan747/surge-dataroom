"""How well Tesseract reads the numbers on our own sheet tiles, and what that does to a room-wide trace.

Crops of served tiles (visible line and dot code included) of two look-alike model workbooks, one
in Arial 10 and one in Calibri 11, at every zoom the viewer offers, on 1x and 2x screens, then
saved as PNG, JPEG 75, shrunk to 70% and JPEG 75, or enlarged to 150% and JPEG 90.

For each crop: how many of the numbers fully in it (MIN_DIGITS digits or more) were read with the
right digits at the right place, how many words were read that are not such a number, and the
time. With `full`, every crop is also traced the way sheet_api.trace_sheets does it against a
room of look-alike workbooks: vote, refine, measure, name among 40 people who opened the file.

Run on the server from the repository root, e.g.
    backend/.venv/bin/python scripts/ocr_bench.py sweep  out.json
    backend/.venv/bin/python scripts/ocr_bench.py full   out.json '{"psm": 11, "target": 32}'
Prints tables; asserts nothing.
"""
from __future__ import annotations

import io
import json
import os
import sys
import time
from multiprocessing import Pool
from pathlib import Path

os.environ.setdefault("OMP_THREAD_LIMIT", "1")
import cv2  # noqa: E402
import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402

sys.path.insert(0, str(Path(__file__).parents[1] / "backend"))
sys.path.insert(0, str(Path(__file__).parents[1] / "backend" / "tests"))
from dataroom import mark, ocr, sheet  # noqa: E402
from sheet_model import model_layout  # noqa: E402

KEY = bytes(range(32))
LABEL = "jane.okafor@northgate.example  ·  7KQ2-M9XA  ·  13 Nov 2026 10:42 UTC"
CSS_W, CSS_H = 400, 300                 # the piece of the screen that leaks, in CSS px
ROOM = 24                               # look-alike workbooks in the room, half Arial, half Calibri
PEOPLE = 40


def code_no(i: int) -> str:
    v = (i * 2654435761 + 97) % (32 ** 8)
    return "".join(mark.B32[(v >> (5 * k)) & 31] for k in range(8))


CODES = [code_no(i) for i in range(PEOPLE)]


def workbook(i: int) -> dict:
    """Workbook i of the room. Even: Arial 10 (the model as made). Odd: the same model in Calibri 11."""
    lay = model_layout(seed=100 + i)
    if i % 2:
        for st in lay["sheets"][0]["styles"]:
            if st["font"] == "Arial":
                st["font"], st["size"] = "Calibri", 11.0
    return sheet.fit_columns(sheet.load(json.dumps(lay).encode()))


_wb: dict = {}
_g: dict = {}


def wb(i):
    if i not in _wb:
        _wb[i] = workbook(i)
    return _wb[i]


def geom(i, scale):
    k = (i, scale)
    if k not in _g:
        g = sheet.Geom(wb(i)["sheets"][0], scale)
        _g[k] = (g, sheet.Pad(KEY, f"wb{i}/1", 1, round(scale * 100), g.ncols))
    return _g[k]


def served(g, pad, code, x0, y0, w, h, ratio):
    T = sheet.TILE
    ch = sheet.Choices(KEY, code, 1, g.ncols)
    rows = [np.hstack([sheet.tile(g, tx, ty, pad, ch, code, KEY, LABEL, ratio) for tx in range(x0 // T, (x0 + w - 1) // T + 1)])
            for ty in range(y0 // T, (y0 + h - 1) // T + 1)]
    big = np.vstack(rows)
    oy, ox = y0 - (y0 // T) * T, x0 - (x0 // T) * T
    return big[oy:oy + h, ox:ox + w]


def jpeg(a, q):
    b = io.BytesIO()
    Image.fromarray(a).save(b, "JPEG", quality=q, subsampling=2)
    return np.asarray(Image.open(b).convert("RGB"))


VARIANTS = {
    "png": (1.0, None),
    "jpeg 75": (1.0, 75),
    "70%, jpeg 75": (0.7, 75),
    "150%, jpeg 90": (1.5, 90),
}


def damage(a, variant):
    f, q = VARIANTS[variant]
    if f != 1.0:
        h, w = a.shape[:2]
        a = cv2.resize(a, (round(w * f), round(h * f)), interpolation=cv2.INTER_AREA if f < 1 else cv2.INTER_CUBIC)
    return (jpeg(a, q) if q else a), f


def truth(g, x0, y0, w, h, f):
    """Numbers whose text lies wholly inside the crop: (digits, right edge, middle) in leak px, and text height."""
    out = []
    for r in g.rows_in(y0, y0 + h):
        for c, st, t in g.by_row.get(r, ()):
            d = sheet.digits(t)
            if len(d) < sheet.MIN_DIGITS:
                continue
            placed, _ = g.text_place(r, c, g.styles[st], t)
            if not placed:
                continue
            m, x, y = placed[0]
            if x >= x0 and y >= y0 and x + m.shape[1] <= x0 + w and y + m.shape[0] <= y0 + h:
                out.append((d, (x + m.shape[1] - 1 - x0) * f, (y + m.shape[0] / 2 - y0) * f, m.shape[0] * f))
    return out


def score_words(words, tr):
    used, right = set(), 0
    for d, x, y in words:
        hit = next((k for k, (td, tx, ty, th) in enumerate(tr) if k not in used and td == d
                    and abs(tx - x) < 0.8 * th + 4 and abs(ty - y) < 0.6 * th + 3), None)
        if hit is not None:
            used.add(hit)
            right += 1
    return right, len(words) - right


# ------------------------------------------------------------------------------- the room index
_index = None


def index():
    """digits -> [(workbook, row, col)] for every number in the room, and each workbook's geometry at scale 1."""
    global _index
    if _index is None:
        idx: dict = {}
        for i in range(ROOM):
            for _, r, c, d in sheet.numbers(wb(i)):
                idx.setdefault(d, []).append((i, r, c))
        _index = idx
    return _index


def trace(leak, words, target, who, full, sent=(1.0,)):
    """What sheet_api.trace_sheets does, without the database. Returns (sheet found, named, z, seconds)."""
    t0 = time.perf_counter()
    groups: dict = {}
    want = {w[0] for w in words}
    for d in want:
        for i, r, c in index().get(d, ()):
            groups.setdefault(i, []).append((d, r, c))
    hits = {}
    for i, rows in sorted(groups.items(), key=lambda kv: -len(kv[1]))[:10]:
        g1, _ = geom(i, 1.0)
        pts = [(d, *p) for d, r, c in rows if (p := sheet.cell_point(g1, r, c))]
        if pts:
            hits[i] = pts
    v = sheet.vote(words, hits)
    t_vote = time.perf_counter() - t0
    if v is None:
        return "none", "none", 0.0, t_vote, 0.0
    found = "right" if v.sheet == target else "wrong"
    if not full:
        return found, "-", 0.0, t_vote, 0.0
    t1 = time.perf_counter()
    named, best = "none", 0.0
    shown = 1 / v.scale
    # as sheet_api.trace_sheets: the three nearest scales and every scale the file's tiles were sent at
    every = set(sorted(sheet.scales(), key=lambda s: abs(s - shown))[:3]) | set(sent)
    for s in sorted(every, key=lambda s: abs(np.log(s / shown)))[:6]:
        g, pad = geom(v.sheet, s)
        r_ = sheet.refine(leak, g, pad, v.scale * s, v.dx * s, v.dy * s)
        if not r_ or r_[2] < 0.3:
            continue
        ev = sheet.measure(r_[3], g, pad, (r_[0], r_[1]))
        code, z, _ = sheet.name(ev, KEY, CODES, 1, g.ncols)
        best = max(best, z)
        if code:
            named = "right" if (code == CODES[who] and v.sheet == target) else "wrong"
            break
    return found, named, best, t_vote, time.perf_counter() - t1


def crops(n_per, zooms, ratios, variants, seed=5):
    rng = np.random.default_rng(seed)
    out = []
    for z in zooms:
        for r in ratios:
            for k in range(n_per):
                target = int(rng.integers(0, 4))           # 0, 2: Arial; 1, 3: Calibri
                out.append(dict(zoom=z, ratio=r, target=target, who=k % 2, fx=float(rng.random()), fy=float(rng.random()), variants=variants))
    return out


def one(job):
    cfg, full, c = job
    s = c["zoom"] * c["ratio"] / 100
    g, pad = geom(c["target"], s)
    w, h = CSS_W * c["ratio"], CSS_H * c["ratio"]
    x0 = int(c["fx"] * max(1, g.W - w))
    y0 = int(c["fy"] * max(1, g.H - h))
    piece = served(g, pad, CODES[c["who"]], x0, y0, w, h, c["ratio"])
    rows = []
    for var in c["variants"]:
        leak, f = damage(piece, var)
        tr = truth(g, x0, y0, w, h, f)
        t0 = time.perf_counter()
        words = ocr.read(leak, cfg)
        t_ocr = time.perf_counter() - t0
        right, other = score_words(words, tr)
        # the scales "sent" for the file: this reader's, and 100% on a 1x screen (another reader)
        found, named, z, t_vote, t_name = trace(leak, words, c["target"], c["who"], full, sent=(s, 1.0))
        rows.append(dict(zoom=c["zoom"], ratio=c["ratio"], font="Calibri 11" if c["target"] % 2 else "Arial 10", variant=var,
                         truth=len(tr), right=right, other=other, found=found, named=named, z=round(z, 2),
                         t_ocr=round(t_ocr, 3), t_vote=round(t_vote, 3), t_name=round(t_name, 3), w=leak.shape[1], h=leak.shape[0]))
    return rows


def run(cfg: ocr.Cfg, cs, full, procs=3):
    index()                                  # built once, before the workers fork
    for i in range(ROOM):
        geom(i, 1.0)
    with Pool(procs) as p:
        out = [row for rows in p.map(one, [(cfg, full, c) for c in cs], chunksize=1) for row in rows]
    return out


def summary(rows, by=("variant",)):
    groups: dict = {}
    for r in rows:
        groups.setdefault(tuple(r[k] for k in by), []).append(r)
    lines = []
    for key, rs in sorted(groups.items(), key=lambda kv: [str(v) for v in kv[0]]):
        tr, ok, oth = sum(r["truth"] for r in rs), sum(r["right"] for r in rs), sum(r["other"] for r in rs)
        lines.append(dict(key=" / ".join(str(k) for k in key), crops=len(rs), read=f"{ok}/{tr}", rate=round(ok / max(1, tr), 3), other=oth,
                          found=sum(r["found"] == "right" for r in rs), wrong_sheet=sum(r["found"] == "wrong" for r in rs),
                          named=sum(r["named"] == "right" for r in rs), wrong_person=sum(r["named"] == "wrong" for r in rs),
                          ocr_s=round(float(np.median([r["t_ocr"] for r in rs])), 2),
                          trace_s=round(float(np.median([r["t_ocr"] + r["t_vote"] + r["t_name"] for r in rs])), 2)))
    return lines


def show(lines):
    for d in lines:
        print(f"  {d['key']:34} crops {d['crops']:3}  read {d['read']:>10} ({d['rate']:.0%})  other {d['other']:4}  "
              f"sheet {d['found']:3} wrong {d['wrong_sheet']}  named {d['named']:3} wrong {d['wrong_person']}  ocr {d['ocr_s']}s  trace {d['trace_s']}s",
              flush=True)


SWEEP = [
    ("today: psm 11, x3, grey", ocr.Cfg(psm=11, scale=3.0)),
    ("psm 6, x3, grey", ocr.Cfg(psm=6, scale=3.0)),
    ("psm 11, x3, no whitelist", ocr.Cfg(psm=11, scale=3.0, whitelist="")),
    ("psm 11, x3, otsu", ocr.Cfg(psm=11, scale=3.0, threshold="otsu")),
    ("psm 11, x3, lines out", ocr.Cfg(psm=11, scale=3.0, lines=True)),
    ("psm 11, to 24 px", ocr.Cfg(psm=11, target=24)),
    ("psm 11, to 32 px", ocr.Cfg(psm=11, target=32)),
    ("psm 11, to 40 px", ocr.Cfg(psm=11, target=40)),
    ("psm 11, to 32 px, lines out", ocr.Cfg(psm=11, target=32, lines=True)),
    ("psm 11, to 32 px, lines out, otsu", ocr.Cfg(psm=11, target=32, lines=True, threshold="otsu")),
    ("psm 6, to 32 px, lines out", ocr.Cfg(psm=6, target=32, lines=True)),
    ("psm 12, to 32 px, lines out", ocr.Cfg(psm=12, target=32, lines=True)),
]

# second round, after the first showed the whitelist costs reads and time, and taking lines out hurts
SWEEP2 = [
    ("no whitelist, x3", ocr.Cfg(psm=11, scale=3.0, whitelist="")),
    ("no whitelist, x4", ocr.Cfg(psm=11, scale=4.0, whitelist="")),
    ("no whitelist, x2", ocr.Cfg(psm=11, scale=2.0, whitelist="")),
    ("no whitelist, to 32 px", ocr.Cfg(psm=11, target=32, whitelist="")),
    ("no whitelist, to 40 px", ocr.Cfg(psm=11, target=40, whitelist="")),
    ("no whitelist, to 48 px", ocr.Cfg(psm=11, target=48, max_scale=8, whitelist="")),
    ("no whitelist, to 40 px, dark inverted", ocr.Cfg(psm=11, target=40, whitelist="", invert_dark=True)),
    ("psm 12, no whitelist, x3", ocr.Cfg(psm=12, scale=3.0, whitelist="")),
]

# third round: small text (50% and 75% zoom on a 1x screen) is where reading fails
SWEEP3 = [
    ("no whitelist, to 32 px", ocr.Cfg(psm=11, target=32, whitelist="")),
    ("no whitelist, to 32 px, lanczos", ocr.Cfg(psm=11, target=32, whitelist="", interp="lanczos")),
    ("no whitelist, to 32 px, sharpen 0.5", ocr.Cfg(psm=11, target=32, whitelist="", sharpen=0.5)),
    ("no whitelist, to 32 px, sharpen 1", ocr.Cfg(psm=11, target=32, whitelist="", sharpen=1.0)),
    ("no whitelist, to 32 px, max x8", ocr.Cfg(psm=11, target=32, whitelist="", max_scale=8)),
    ("no whitelist, to 24 px, sharpen 0.5", ocr.Cfg(psm=11, target=24, whitelist="", sharpen=0.5)),
]


if __name__ == "__main__":
    mode, out = sys.argv[1], Path(sys.argv[2])
    procs = int(os.environ.get("BENCH_PROCS", "3"))
    results = json.loads(out.read_text()) if out.exists() else {}
    if mode == "sweep":
        cs = crops(4, sheet.ZOOMS, (1, 2), ["png", "jpeg 75", "70%, jpeg 75"], seed=5)
        if os.environ.get("SWEEP_SET") == "3":
            cs = crops(8, (50, 75), (1,), ["png", "jpeg 75", "70%, jpeg 75"], seed=6)
        only = os.environ.get("SWEEP_ONLY")
        for name, cfg in {"2": SWEEP2, "3": SWEEP3}.get(os.environ.get("SWEEP_SET", ""), SWEEP):
            if only and name not in only.split(";"):
                continue
            t = time.time()
            rows = run(cfg, cs, False, procs)
            results[name] = {"cfg": cfg.__dict__, "rows": rows}
            out.write_text(json.dumps(results))
            tot = summary(rows, by=())
            print(f"{name}  ({time.time() - t:.0f}s)", flush=True)
            show(summary(rows))
            show(tot)
    elif mode == "full":
        cfg = ocr.Cfg(**json.loads(sys.argv[3])) if len(sys.argv) > 3 else ocr.DEFAULT
        n = int(os.environ.get("BENCH_N", "6"))
        cs = crops(n, sheet.ZOOMS, (1, 2), list(VARIANTS), seed=9)
        t = time.time()
        rows = run(cfg, cs, True, procs)
        results["full"] = {"cfg": cfg.__dict__, "rows": rows}
        out.write_text(json.dumps(results))
        print(f"full run with {cfg}  ({time.time() - t:.0f}s, {len(rows)} leaks)", flush=True)
        for by in (("variant",), ("zoom", "ratio"), ("font",), ("zoom", "ratio", "variant"), ()):
            print("by " + ", ".join(by) if by else "all", flush=True)
            show(summary(rows, by))
    elif mode == "show":
        for name, v in results.items():
            print(name)
            show(summary(v["rows"], tuple(sys.argv[3].split(",")) if len(sys.argv) > 3 else ("variant",)))
