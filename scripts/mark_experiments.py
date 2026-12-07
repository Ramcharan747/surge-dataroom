"""How the mark holds up when a leak is not pixel-exact. Prints rates; asserts nothing.
Run on the server: backend/.venv/bin/python scripts/mark_experiments.py"""
import io
import sys
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).parents[1] / "backend"))
sys.path.insert(0, str(Path(__file__).parents[1] / "backend" / "tests"))
from dataroom import mark  # noqa: E402
from test_mark import CODE, KEY, MARKED, PAGE  # noqa: E402

rng = np.random.default_rng(3)
crops = [(int(x), int(y), int(w), int(h)) for w, h in rng.integers(150, 500, (60, 2))
         for x, y in [(rng.integers(0, 1224 - w), rng.integers(0, 1584 - h))]]


def rate(alter, label):
    leak_page = alter(MARKED)
    ok = wrong = 0
    for x, y, w, h in crops:
        r = mark.read_aligned(leak_page[y:y + h, x:x + w], PAGE[y:y + h, x:x + w], KEY)
        ok += r.ok and r.code == CODE
        wrong += r.ok and r.code != CODE
    print(f"{label:46} named {ok:2d}/{len(crops)}   wrong name {wrong}")


def jpeg(q):
    def f(a):
        b = io.BytesIO()
        Image.fromarray(a).save(b, "JPEG", quality=q, subsampling=0 if q >= 95 else 2)
        return np.asarray(Image.open(b).convert("RGB"))
    return f


def rescale(s):
    def f(a):
        im = Image.fromarray(a)
        small = im.resize((round(im.width * s), round(im.height * s)), Image.LANCZOS)
        return np.asarray(small.resize(im.size, Image.LANCZOS))
    return f


rate(lambda a: a, "PNG screenshot, exact pixels")
rate(lambda a: np.clip(a.astype(int) + rng.integers(-2, 3, a.shape), 0, 255).astype(np.uint8), "plus light sensor-like noise (+/-2)")
rate(jpeg(95), "saved as JPEG quality 95, full colour")
rate(jpeg(90), "saved as JPEG quality 90")
rate(jpeg(75), "saved as JPEG quality 75")
rate(rescale(0.9), "shrunk to 90% and scaled back")
rate(rescale(0.5), "shrunk to 50% and scaled back")
