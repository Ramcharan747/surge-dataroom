"""Reading the numbers and words in a leaked picture, with Tesseract. Runs only in the document service.

A leaked screenshot is a picture a stranger chose, so it is opened and read in the sandboxed
document service (convert.py, job kind "numbers"), never in the API: the image is decoded here by
Pillow in a child process with its own memory cap, turned into plain sRGB pixels, and Tesseract
reads a clean greyscale picture we wrote ourselves. The API gets back the pixels as a plain array
and the numbers as JSON.

What is read: every number of MIN_DIGITS digits or more, as (digits, x of the right edge of its ink,
y of its middle), in pixels of the picture. The vote in sheet.py uses only those. A misread number
can only lose a vote, never name anyone. The same reading also gives every word with its box
(parse_words), which textindex.find_pages matches to the pages of a room: one Tesseract run serves
both a spreadsheet and a page.

Tuned on crops of our own served tiles (scripts/ocr_bench.py, numbers in docs/DECISIONS.md): we
draw the digits ourselves in a few known fonts, at a few known sizes, between gridlines. What read
best: the picture in grey, enlarged until a character is about 32 px tall, read by Tesseract's
LSTM engine as sparse text (page mode 11) with no character list. Thresholding, taking the
gridlines out, a digits-only character list, other page modes and sharpening all read fewer.
"""
from __future__ import annotations

import io
import json
import re
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np

MIN_DIGITS = 4               # the same as sheet.MIN_DIGITS: shorter numbers are not indexed
MAX_PIXELS = 40_000_000      # a picture larger than this is refused (a 6K screen is 20 MP)
MAX_SIDE = 12_000
TIMEOUT = 45                 # seconds Tesseract may take on one picture (the child that runs it gets 15 more)
TESSDATA_LANG = "eng"


@dataclass(frozen=True)
class Cfg:
    """How a picture is prepared for Tesseract. The defaults are what scripts/ocr_bench.py chose on
    crops of our own tiles (13 Nov 2026); the other values are kept so the bench can compare them."""
    psm: int = 11                 # 11: sparse text, no order assumed. Cells are islands of text. 6 and 12 read fewer
    target: float = 32.0          # enlarge until a character is about this tall (px); 0 means a fixed `scale`
    scale: float = 3.0            # fixed enlargement when target is 0
    max_scale: float = 6.0
    threshold: str = "none"       # "none" (grey), "otsu", "adaptive". Grey reads best: Tesseract thresholds itself
    lines: bool = False           # take gridlines and borders out first. Measured worse: it nicks digits next to a line
    whitelist: str = ""           # limit to the characters of numbers. Measured worse and twice as slow with the LSTM engine
    invert_dark: bool = False     # white text on a dark fill made dark on white. Measured worse
    interp: str = "cubic"         # how the picture is enlarged: "cubic" or "lanczos" (no better)
    sharpen: float = 0.0          # unsharp mask after enlarging (0: none; no better on small text)


DEFAULT = Cfg()


def available() -> bool:
    """Tesseract and its English model are here and run."""
    exe = shutil.which("tesseract", path="/usr/bin:/bin:/usr/local/bin")
    if not exe:
        return False
    try:
        r = subprocess.run([exe, "--list-langs"], capture_output=True, timeout=20, env=_env())
    except (OSError, subprocess.TimeoutExpired):
        return False
    return TESSDATA_LANG in r.stdout.decode("utf-8", "replace").split()


def _env() -> dict:
    return {"PATH": "/usr/bin:/bin:/usr/local/bin", "LANG": "C.UTF-8", "OMP_THREAD_LIMIT": "1"}


def digits(t: str) -> str:
    return re.sub(r"\D", "", t)


# ---------------------------------------------------------------------------------- decoding
def decode(data: bytes) -> np.ndarray:
    """An uploaded picture as plain sRGB pixels (H x W x 3, uint8). The same conversion as
    copies.as_srgb: a Mac screenshot tagged with the screen's colour space is turned back into sRGB
    so it compares with the tiles we sent. Only the first frame is read."""
    from PIL import Image, ImageCms
    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    im = Image.open(io.BytesIO(data))
    if im.format not in ("PNG", "JPEG", "WEBP", "BMP", "TIFF", "GIF", "MPO"):
        raise ValueError("not a picture format we read")
    w, h = im.size
    if w * h > MAX_PIXELS or max(w, h) > MAX_SIDE or min(w, h) < 8:
        raise ValueError("too large or too small")
    im.load()
    icc = im.info.get("icc_profile")
    if icc:
        try:
            im = ImageCms.profileToProfile(im.convert("RGB"), ImageCms.ImageCmsProfile(io.BytesIO(icc)),
                                           ImageCms.createProfile("sRGB"), outputMode="RGB")
        except (ImageCms.PyCMSError, OSError):
            pass
    return np.ascontiguousarray(np.asarray(im.convert("RGB")))


# ---------------------------------------------------------------------------------- preparing
def _gray(rgb: np.ndarray) -> np.ndarray:
    import cv2
    return cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)


def text_height(gray: np.ndarray) -> float:
    """The usual height in px of a tall character (a digit or capital) in the picture: the upper
    quartile of the heights of the dark blobs shaped like characters. 0 when there is nothing to measure."""
    import cv2
    _, bw = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    n, _, st, _ = cv2.connectedComponentsWithStats(bw, connectivity=8)
    if n < 2:
        return 0.0
    w, h, a = st[1:, cv2.CC_STAT_WIDTH], st[1:, cv2.CC_STAT_HEIGHT], st[1:, cv2.CC_STAT_AREA]
    ok = (h >= 3) & (h <= 120) & (w <= 2 * h) & (w >= 1) & (a >= 3) & (h >= 1.2 * w * 0.5)
    hs = h[ok]
    if len(hs) < 5:
        return 0.0
    # digits and capitals are the tall ones; lower case and punctuation pull the middle down
    return float(np.percentile(hs, 75))


def _without_lines(gray: np.ndarray) -> np.ndarray:
    """Gridlines and borders painted out: runs of dark or tinted pixels much longer than any character."""
    import cv2
    _, bw = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    edge = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 15, 4)
    marks = cv2.bitwise_or(bw, edge)
    h, w = gray.shape
    lx = max(25, w // 25)
    ly = max(25, h // 25)
    hor = cv2.morphologyEx(marks, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (lx, 1)))
    ver = cv2.morphologyEx(marks, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, ly)))
    lines = cv2.bitwise_or(hor, ver)
    out = gray.copy()
    # each line pixel takes the brightness of its surroundings, so a filled cell stays filled
    bg = cv2.medianBlur(gray, 5)
    out[lines > 0] = bg[lines > 0]
    out[lines > 0] = np.maximum(out[lines > 0], 200)
    return out


def prepare(rgb: np.ndarray, cfg: Cfg = DEFAULT) -> tuple[np.ndarray, float]:
    """The greyscale picture handed to Tesseract, and how many times larger it is than the leak."""
    import cv2
    g = _gray(rgb)
    if cfg.invert_dark:
        # white-on-dark text: flip the dark regions so every number is dark on light
        blur = cv2.blur(g, (25, 25))
        dark = blur < 110
        g = np.where(dark, 255 - g, g).astype(np.uint8)
    if cfg.lines:
        g = _without_lines(g)
    if cfg.target > 0:
        th = text_height(g)
        k = cfg.target / th if th > 0 else cfg.scale
    else:
        k = cfg.scale
    k = float(min(max(k, 1.0), cfg.max_scale))
    h, w = g.shape
    if w * k * h * k > 60_000_000:                       # keep Tesseract's work bounded
        k = max(1.0, (60_000_000 / (w * h)) ** 0.5)
    if abs(k - 1) > 1e-3:
        g = cv2.resize(g, (round(w * k), round(h * k)), interpolation=cv2.INTER_LANCZOS4 if cfg.interp == "lanczos" else cv2.INTER_CUBIC)
    if cfg.sharpen > 0:
        soft = cv2.GaussianBlur(g, (0, 0), max(1.0, k / 2))
        g = cv2.addWeighted(g, 1 + cfg.sharpen, soft, -cfg.sharpen, 0)
    if cfg.threshold == "otsu":
        _, g = cv2.threshold(g, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    elif cfg.threshold == "adaptive":
        g = cv2.adaptiveThreshold(g, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 12)
    return g, k


# ---------------------------------------------------------------------------------- reading
def read(rgb: np.ndarray, cfg: Cfg = DEFAULT, workdir: Path | None = None, timeout: float = TIMEOUT) -> list[tuple[str, float, float]]:
    """(digits, x of the right edge, y of the middle) of every number of MIN_DIGITS or more digits
    Tesseract finds, in pixels of `rgb`."""
    return parse_tsv(*read_tsv(rgb, cfg, workdir, timeout))


def read_tsv(rgb: np.ndarray, cfg: Cfg = DEFAULT, workdir: Path | None = None, timeout: float = TIMEOUT) -> tuple[str, float]:
    """Tesseract's TSV for the prepared picture, and how many times larger that picture is than `rgb`.
    One reading gives both the numbers (parse_tsv) and the words with their boxes (parse_words)."""
    import tempfile

    import cv2
    img, k = prepare(rgb, cfg)
    with tempfile.TemporaryDirectory(dir=workdir) as tmp:
        src = Path(tmp) / "leak.png"
        cv2.imwrite(str(src), img)
        cmd = ["tesseract", str(src), "stdout", "-l", TESSDATA_LANG, "--oem", "1", "--psm", str(cfg.psm)]
        if cfg.whitelist:
            cmd += ["-c", f"tessedit_char_whitelist={cfg.whitelist}"]
        cmd += ["tsv"]
        r = subprocess.run(cmd, capture_output=True, timeout=timeout, env={**_env(), "TMPDIR": tmp, "HOME": tmp})
    return r.stdout.decode("utf-8", "replace"), k


def parse_tsv(tsv: str, k: float) -> list[tuple[str, float, float]]:
    out = []
    for line in tsv.splitlines()[1:]:
        p = line.split("\t")
        if len(p) < 12 or p[0] != "5" or not p[11].strip():
            continue
        t = p[11].strip()
        d = digits(t)
        if len(d) < MIN_DIGITS or len(d) > 30:
            continue
        left, top, w, h = (float(v) for v in p[6:10])
        out.append((d, (left + w - 1) / k, (top + h / 2) / k))
    return out


MAX_WORDS = 5000             # words with boxes returned per picture; a full screen of small type is about 1,500


def parse_words(tsv: str, k: float) -> list[tuple[str, float, float, float, float]]:
    """(text, x, y, w, h) of every word Tesseract read, in pixels of the picture, for matching a leak
    to the pages of a room (textindex.find_pages)."""
    out = []
    for line in tsv.splitlines()[1:]:
        p = line.split("\t")
        if len(p) < 12 or p[0] != "5" or not p[11].strip():
            continue
        left, top, w, h = (float(v) / k for v in p[6:10])
        out.append((p[11].strip()[:100], left, top, w, h))
        if len(out) >= MAX_WORDS:
            break
    return out


# ---------------------------------------------------------------------------------- the job
def job(src: str, out_dir: str, cfg: str = "") -> None:
    """Run in the document service's child process: decode `src`, write pixels.npy and words.json
    (the numbers as "words", and every word with its box as "text")."""
    data = Path(src).read_bytes()
    try:
        rgb = decode(data)
    except Exception:  # noqa: BLE001 - any failure to decode is the same answer
        print("dataroom.convert.ConvertError: That file is not a picture this server can read.", file=sys.stderr)   # convert.NOT_A_PICTURE
        sys.exit(2)
    out = Path(out_dir)
    np.save(out / "pixels.npy", rgb, allow_pickle=False)
    c = Cfg(**json.loads(cfg)) if cfg else DEFAULT
    tsv, k = read_tsv(rgb, c, workdir=out)
    words = parse_tsv(tsv, k)
    text = parse_words(tsv, k)
    (out / "words.json").write_text(json.dumps({"h": int(rgb.shape[0]), "w": int(rgb.shape[1]), "cfg": asdict(c),
                                                "words": [[d, round(x, 2), round(y, 2)] for d, x, y in words],
                                                "text": [[t, round(x, 2), round(y, 2), round(w, 2), round(h, 2)] for t, x, y, w, h in text]}))


if __name__ == "__main__":     # pragma: no cover
    job(*sys.argv[1:])
