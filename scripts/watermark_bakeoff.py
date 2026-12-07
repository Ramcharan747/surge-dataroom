"""Compare open-source invisible watermark libraries on our own document page.
Prints how much each changes the page and whether the payload survives common leak conditions.
Needs its own environment (torch is large): see docs/DECISIONS.md. Asserts nothing."""
import io
import sys
import time
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).parents[1] / "backend"))
sys.path.insert(0, str(Path(__file__).parents[1] / "backend" / "tests"))
from test_mark import PAGE  # noqa: E402  (H x W x 3 RGB, a CIM-like page)

H, W = PAGE.shape[:2]
rng = np.random.default_rng(5)
BITS = rng.integers(0, 2, 64).tolist()                     # 40-bit view code plus 24 check bits


def jpeg(a, q):
    b = io.BytesIO()
    Image.fromarray(a).save(b, "JPEG", quality=q)
    return np.asarray(Image.open(b).convert("RGB"))


def rescale(a, s):
    im = Image.fromarray(a)
    return np.asarray(im.resize((round(W * s), round(H * s)), Image.LANCZOS).resize((W, H), Image.LANCZOS))


def crop_back(a, x, y, w, h):
    """We hold the clean page, so a leaked crop is put back in place on it before reading."""
    out = PAGE.copy()
    out[y:y + h, x:x + w] = a[y:y + h, x:x + w]
    return out


def phone_like(a):
    """Rough stand-in for a photo of a screen: slight rotation and perspective, blur, noise, JPEG.
    Lined back up with a known transform, which is the best case for a real photo."""
    src = np.float32([[0, 0], [W, 0], [W, H], [0, H]])
    dst = np.float32([[18, 10], [W - 9, 24], [W - 22, H - 12], [11, H - 28]])
    m = cv2.getPerspectiveTransform(src, dst)
    shot = cv2.warpPerspective(a, m, (W, H), flags=cv2.INTER_LINEAR, borderValue=(255, 255, 255))
    shot = cv2.GaussianBlur(shot, (0, 0), 0.8)
    shot = np.clip(shot.astype(int) + rng.normal(0, 3, shot.shape), 0, 255).astype(np.uint8)
    shot = jpeg(shot, 85)
    return cv2.warpPerspective(shot, np.linalg.inv(m), (W, H), flags=cv2.INTER_LINEAR, borderValue=(255, 255, 255))


CASES = [
    ("exact PNG", lambda a: a),
    ("JPEG 90", lambda a: jpeg(a, 90)),
    ("JPEG 75", lambda a: jpeg(a, 75)),
    ("resized 90%", lambda a: rescale(a, 0.9)),
    ("resized 50%", lambda a: rescale(a, 0.5)),
    ("half page crop", lambda a: crop_back(a, 0, 0, W, H // 2)),
    ("quarter page crop", lambda a: crop_back(a, W // 2, H // 4, W // 2, H // 2)),
    ("300 x 300 crop", lambda a: crop_back(a, 400, 600, 300, 300)),
    ("200 x 200 crop", lambda a: crop_back(a, 400, 600, 200, 200)),
    ("120 x 120 crop", lambda a: crop_back(a, 400, 600, 120, 120)),
    ("300 x 300 crop + JPEG 75", lambda a: crop_back(jpeg(a, 75), 400, 600, 300, 300)),
    ("no watermark at all", lambda a: PAGE.copy()),
    ("photo-like", phone_like),
]


def report(name, marked, decode, secs):
    d = np.abs(marked.astype(int) - PAGE.astype(int))
    mse = ((marked.astype(float) - PAGE) ** 2).mean()
    print(f"\n{name}: embed {secs:.1f}s, mean change {d.mean():.2f} of 255, largest {d.max()}, PSNR {10 * np.log10(255 ** 2 / mse):.1f} dB")
    for label, f in CASES:
        try:
            got = decode(f(marked))
            wrong = sum(int(a != b) for a, b in zip(got, BITS)) if got is not None else None
            print(f"  {label:26} {'READ' if wrong == 0 else 'nothing found' if got is None else f'{wrong} of {len(got)} bits wrong'}")
        except Exception as e:  # noqa: BLE001
            print(f"  {label:26} error: {type(e).__name__}: {str(e)[:70]}")


def run_blind_watermark():
    from blind_watermark import WaterMark
    import blind_watermark
    blind_watermark.bw_notes.close()
    bgr = PAGE[..., ::-1].copy()
    for strength, tag in [((12, 7), "one third strength"), ((20, 12), "about half strength"), ((36, 20), "default strength")]:
        w = WaterMark(password_img=7, password_wm=7)
        w.bwm_core.d1, w.bwm_core.d2 = strength
        w.read_img(img=bgr)
        w.read_wm(BITS, mode="bit")
        t = time.time()
        marked = np.clip(w.embed(), 0, 255).astype(np.uint8)[..., ::-1].copy()

        def decode(a, strength=strength):
            r = WaterMark(password_img=7, password_wm=7)
            r.bwm_core.d1, r.bwm_core.d2 = strength
            out = r.extract(embed_img=a[..., ::-1].copy(), wm_shape=len(BITS), mode="bit")
            return [int(v > 0.5) for v in out]
        report(f"blind_watermark (MIT, classical DWT-DCT-SVD), {tag}", marked, decode, time.time() - t)


def run_trustmark():
    from trustmark import TrustMark
    for model in ("Q", "P"):
        tm = TrustMark(verbose=False, model_type=model, encoding_type=TrustMark.Encoding.BCH_5)
        n = tm.schemaCapacity()
        payload = "".join(map(str, BITS[:n]))
        t = time.time()
        marked = np.asarray(tm.encode(Image.fromarray(PAGE), payload, MODE="binary").convert("RGB"))

        def decode(a, tm=tm):
            secret, present, _ = tm.decode(Image.fromarray(a), MODE="binary")
            return [int(c) for c in secret] if present else None
        report(f"TrustMark model {model} (Adobe, MIT, neural; {n} payload bits)", marked, decode, time.time() - t)


def run_trustmark_tiled():
    """TrustMark applied to each tile of the page separately, so every tile carries the whole code."""
    from trustmark import TrustMark
    tm = TrustMark(verbose=False, model_type="P", encoding_type=TrustMark.Encoding.BCH_5)
    n = tm.schemaCapacity()
    payload = "".join(map(str, BITS[:n]))
    for cols, rows in [(2, 3), (3, 4), (4, 6)]:
        xs = [round(W * k / cols) for k in range(cols + 1)]
        ys = [round(H * k / rows) for k in range(rows + 1)]
        boxes = [(xs[i], ys[j], xs[i + 1], ys[j + 1]) for j in range(rows) for i in range(cols)]
        t, marked = time.time(), PAGE.copy()
        for x0, y0, x1, y1 in boxes:
            marked[y0:y1, x0:x1] = np.asarray(tm.encode(Image.fromarray(PAGE[y0:y1, x0:x1]), payload, MODE="binary").convert("RGB"))

        def decode(a, boxes=boxes):
            # read every tile and take the answer most tiles agree on
            votes = {}
            for x0, y0, x1, y1 in boxes:
                secret, present, _ = tm.decode(Image.fromarray(a[y0:y1, x0:x1]), MODE="binary")
                if present:
                    votes[secret] = votes.get(secret, 0) + 1
            return [int(c) for c in max(votes, key=votes.get)] if votes else None
        report(f"TrustMark P in {cols} x {rows} tiles of {xs[1]} x {ys[1]} px", marked, decode, time.time() - t)


if __name__ == "__main__":
    for fn in (run_trustmark_tiled,):
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            print(f"\n{fn.__name__} failed: {type(e).__name__}: {e}")
