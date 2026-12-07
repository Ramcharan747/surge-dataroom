import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFont

from dataroom import mark

KEY = b"k" * 32
W, H = 1224, 1584                      # US Letter at 144 dpi
LABEL = "jane.okafor@northgate.example  ·  7F3K-92QD  ·  11 Nov 2026 14:32 UTC"


def make_page(seed=1):
    """A page like a CIM: white paper, body text, a table, a dark band and a mid-blue block."""
    im = Image.new("RGB", (W, H), "white")
    d, font = ImageDraw.Draw(im), ImageFont.load_default(size=20)
    rng = np.random.default_rng(seed)
    d.rectangle([0, 0, W, 150], fill=(14, 39, 72))
    d.text((110, 60), "Financial summary", fill="white", font=ImageFont.load_default(size=38))
    words = "revenue margin customers maintenance agreements EBITDA growth Dallas technicians backlog".split()
    for y in range(200, 1400, 34):
        d.text((110, y), " ".join(rng.choice(words, 9)), fill=(27, 31, 42), font=font)
    d.rectangle([110, 1420, 500, 1520], fill=(47, 91, 234))
    return np.asarray(im).copy()


PAGE = make_page()
CODE = "7F3K92QD"
MARKED = mark.mark_page(PAGE, CODE, KEY, LABEL)


def test_tile_has_exactly_one_solid_row_and_column():
    for _ in range(200):
        t = mark.tile(mark.new_code(), KEY)
        assert t.all(axis=1).sum() == 1 and t.all(axis=0).sum() == 1


def test_mark_is_light():
    diff = np.abs(MARKED.astype(int) - PAGE.astype(int))
    body = diff[200:1400]                                  # away from the fine edge lines
    assert body.mean() < 0.6                               # under one grey level on average, of 255
    assert body.max() <= 24                                # a dot under a stroke of the line, at most
    assert np.abs(MARKED.astype(int) - PAGE.astype(int)).mean() < 0.8


def test_any_crop_names_the_view_when_lined_up():
    rng = np.random.default_rng(7)
    for _ in range(400):
        w, h = rng.integers(74, 420, 2)
        x, y = rng.integers(0, W - w), rng.integers(0, H - h)
        r = mark.read_aligned(MARKED[y:y + h, x:x + w], PAGE[y:y + h, x:x + w], KEY)
        assert r.ok and r.code == CODE, (x, y, w, h, r.reason)


def test_smallest_piece_is_one_tile_at_every_offset():
    for dy in range(0, 14):
        for dx in range(0, 14):
            x, y = 300 + dx, 500 + dy
            r = mark.read_aligned(MARKED[y:y + 77, x:x + 77], PAGE[y:y + 77, x:x + 77], KEY)
            assert r.ok and r.code == CODE, (dx, dy, r.reason)


def test_finds_the_page_and_position_itself():
    other = make_page(seed=2)
    rng = np.random.default_rng(11)
    for _ in range(40):
        w, h = rng.integers(180, 520, 2)
        x, y = rng.integers(60, 560 - w // 2), rng.integers(170, 1380 - h)   # crops that contain some text
        r = mark.trace(MARKED[y:y + h, x:x + w], [other, PAGE], KEY)
        assert r.ok and r.code == CODE and r.page == 2 and r.at == (x, y), (x, y, w, h, r)
    blank = mark.trace(MARKED[1100:1300, 1000:1200], [other, PAGE], KEY)       # right margin: no text at all
    assert blank.ok and blank.code == CODE and blank.page is None             # names the view, not the page


def test_crop_running_past_the_page_edge():
    desk = np.full((H + 400, W + 400, 3), 255, np.uint8)
    desk[200:200 + H, 200:200 + W] = MARKED
    for x, y, w, h in [(60, 300, 420, 300), (W + 60, 700, 300, 260), (500, 80, 400, 330), (700, H + 20, 380, 300)]:
        r = mark.trace(desk[y:y + h, x:x + w], [PAGE], KEY)
        assert r.ok and r.code == CODE, (x, y, w, h, r)


def test_coloured_and_dark_areas_read_as_well_as_white_paper():
    for name, (x, y, w, h) in {"dark band": (300, 20, 300, 110), "blue block": (130, 1425, 300, 90),
                               "band edge": (500, 100, 200, 100), "block edge": (420, 1400, 160, 140)}.items():
        r = mark.read_aligned(MARKED[y:y + h, x:x + w], PAGE[y:y + h, x:x + w], KEY)
        assert r.ok and r.code == CODE, (name, r.reason, r.agreement)


def test_wrong_secret_clean_page_and_tiny_crop_never_name_anyone():
    crop, clean = MARKED[400:700, 300:700], PAGE[400:700, 300:700]
    assert not mark.read_aligned(crop, clean, b"other-secret" * 3).ok
    assert mark.read_aligned(clean, clean, KEY).reason == "no dots found"
    assert "smaller" in mark.read_aligned(MARKED[400:460, 300:360], PAGE[400:460, 300:360], KEY).reason


def test_two_people_get_different_marks_and_each_is_read_back():
    seen = set()
    for _ in range(25):
        code = mark.new_code()
        m = mark.mark_page(PAGE, code, KEY, LABEL.replace("7F3K-92QD", code))
        r = mark.read_aligned(m[900:1100, 200:520], PAGE[900:1100, 200:520], KEY)
        assert r.ok and r.code == code
        seen.add(code)
    assert len(seen) == 25
