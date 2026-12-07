"""Glyph, image and path removal inside a PDF's content streams (pikepdf), and an independent reading of them.

Shared by the redaction engine (redact_pdf.py) and, later, the box editor (package S). Nothing here uses PDFium:
this module is the second reader that verify.py sets against PDFium.

One interpreter (`Walker`) runs a content stream with its graphics and text state. In "read" mode it lists every
glyph shown (its code, its Unicode text and its box on the page). In "rewrite" mode it is given boxes on the page
and rewrites what lies under them:

  text      a glyph under a box is dropped and replaced by a TJ position move of its full advance, so the glyphs
            kept stay text at exactly the same place; a glyph is taken whole, and its box is reported so the black
            box can be grown to cover it
  images    painted inside the box and re-encoded in their own format (DCT stays DCT with its own quantisation
            tables, Flate stays Flate at the same bit depth); fully covered ones are removed. A JPEG is painted in
            whole 8 or 16 pixel blocks and the block area is reported, so the black box grows to cover it.
  paths     cut at the box edge: fills and clips become the region outside the box, strokes the runs outside it.
            Curves are flattened (0.05 pt) only in subpaths that meet a box; the rest keep their exact segments.
  forms     descended; a form that changes is copied for this page only (other pages keep theirs)

What it cannot do safely raises `Refuse`, and the caller draws that page as a picture instead.

Coordinates: points, PDF user space of the page (origin bottom left). A box is (x0, y0, x1, y1).
"""
from __future__ import annotations

import io
import math
import re
import unicodedata
import zlib
from dataclasses import dataclass, field

import numpy as np
import pikepdf
from pikepdf import Name, Operator

CSI = pikepdf.ContentStreamInstruction


class Refuse(Exception):
    """This page cannot be done natively; the message names why (it goes into the report)."""


# The rule for "a glyph is under a box", used by the engine to remove and by verify.py's own reading to check:
# the box covers at least COVER of the glyph's metric box along each of the glyph's own axes, and at least MIN_PT
# points. The metric box is the advance width by the font's descent to ascent. 15% keeps a box that only grazes
# the descender zone of the line above from taking that line's letters (verify.py also checks PDFium's tight
# glyph boxes, which catch any real overlap the metric rule misses). The second try (`wide`) removes a glyph on
# any overlap of WIDE_MIN_PT along both of its axes: a superset of PDFium's rule (its tight box lies inside the
# metric box), used when the first try leaves a glyph PDFium sees under a box, such as the corner of an upright
# box drawn round a turned word.
COVER = 0.15
MIN_PT = 0.05
WIDE_MIN_PT = 0.1
FLAT_TOL = 0.05            # curve flattening tolerance, points on the page


# ------------------------------------------------------------------------------------------------ geometry
def mul(a, b):
    """a then b, PDF row-vector convention (a x b)."""
    return (a[0] * b[0] + a[1] * b[2], a[0] * b[1] + a[1] * b[3],
            a[2] * b[0] + a[3] * b[2], a[2] * b[1] + a[3] * b[3],
            a[4] * b[0] + a[5] * b[2] + b[4], a[4] * b[1] + a[5] * b[3] + b[5])


def tf(m, x, y):
    return (m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5])


def inv(m):
    det = m[0] * m[3] - m[1] * m[2]
    if abs(det) < 1e-12:
        raise Refuse("singular matrix")
    a, b, c, d = m[3] / det, -m[1] / det, -m[2] / det, m[0] / det
    return (a, b, c, d, -(m[4] * a + m[5] * c), -(m[4] * b + m[5] * d))


def bbox(pts):
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return (min(xs), min(ys), max(xs), max(ys))


def overlaps(a, b, tol=0.0) -> bool:
    return min(a[2], b[2]) - max(a[0], b[0]) > tol and min(a[3], b[3]) - max(a[1], b[1]) > tol


class BoxIndex:
    """Page boxes banded by height, so a lookup tests only the boxes in the bands it spans."""
    BAND = 24.0

    def __init__(self, boxes):
        self.boxes = [tuple(b) for b in boxes]
        self.bands: dict[int, list[int]] = {}
        for k, b in enumerate(self.boxes):
            for j in range(int(math.floor(b[1] / self.BAND)), int(math.floor(b[3] / self.BAND)) + 1):
                self.bands.setdefault(j, []).append(k)

    def near_idx(self, bb):
        """(index, box) for each box that overlaps `bb` at all, in index order."""
        if not self.boxes:
            return []
        lo, hi = int(math.floor(bb[1] / self.BAND)), int(math.floor(bb[3] / self.BAND))
        if hi - lo > 64:
            ks = range(len(self.boxes))
        else:
            ks = sorted({k for j in range(lo, hi + 1) for k in self.bands.get(j, ())})
        return [(k, self.boxes[k]) for k in ks if overlaps(bb, self.boxes[k])]

    def near(self, bb):
        return [b for _, b in self.near_idx(bb)]


def inside(a, b, eps=0.01) -> bool:
    return a[0] >= b[0] - eps and a[1] >= b[1] - eps and a[2] <= b[2] + eps and a[3] <= b[3] + eps


def union(a, b):
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def rect_quad(r):
    return [(r[0], r[1]), (r[2], r[1]), (r[2], r[3]), (r[0], r[3])]


def area(poly) -> float:
    return 0.5 * sum(poly[i - 1][0] * poly[i][1] - poly[i][0] * poly[i - 1][1] for i in range(len(poly)))


def halfplanes(poly):
    """Inside half-planes (A, B, C: A x + B y <= C) of a convex polygon, in either winding."""
    if area(poly) < 0:
        poly = poly[::-1]
    out = []
    for i in range(len(poly)):
        ax, ay = poly[i]
        bx, by = poly[(i + 1) % len(poly)]
        A, B = by - ay, -(bx - ax)
        out.append((A, B, A * ax + B * ay))
    return out


def clip(poly, planes):
    """Sutherland-Hodgman: the part of polygon `poly` inside every half-plane."""
    for A, B, C in planes:
        if not poly:
            break
        res = []
        for i in range(len(poly)):
            p, q = poly[i - 1], poly[i]
            dp, dq = A * p[0] + B * p[1] - C, A * q[0] + B * q[1] - C
            if dq <= 0:
                if dp > 0:
                    t = dp / (dp - dq)
                    res.append((p[0] + t * (q[0] - p[0]), p[1] + t * (q[1] - p[1])))
                res.append(q)
            elif dp <= 0:
                t = dp / (dp - dq)
                res.append((p[0] + t * (q[0] - p[0]), p[1] + t * (q[1] - p[1])))
        poly = res
    return poly


def outside_pieces(planes):
    """The plane outside a convex polygon as disjoint convex pieces: piece i is outside edge i and inside edges
    0..i-1. Their union is the complement, and where two pieces meet their edges run in opposite directions, so
    a fill made of the pieces has no seams."""
    return [[(-A, -B, -C)] + planes[:i] for i, (A, B, C) in enumerate(planes)]


def segment_inside(p, q, planes):
    """Cyrus-Beck: the parameter interval (t0, t1) of segment p-q inside a convex polygon, or None."""
    t0, t1 = 0.0, 1.0
    dx, dy = q[0] - p[0], q[1] - p[1]
    for A, B, C in planes:
        num = C - (A * p[0] + B * p[1])
        den = A * dx + B * dy
        if abs(den) < 1e-12:
            if num < 0:
                return None
            continue
        t = num / den
        if den > 0:
            t1 = min(t1, t)
        else:
            t0 = max(t0, t)
        if t0 >= t1:
            return None
    return (t0, t1)


def flatten_cubic(p0, p1, p2, p3, tol):
    """Points after p0 along a cubic, with the chord error under tol."""
    dd = max(math.hypot(p0[0] - 2 * p1[0] + p2[0], p0[1] - 2 * p1[1] + p2[1]),
             math.hypot(p1[0] - 2 * p2[0] + p3[0], p1[1] - 2 * p2[1] + p3[1]))
    n = max(1, min(256, int(math.ceil(math.sqrt(0.75 * dd / max(tol, 1e-9))))))
    out = []
    for i in range(1, n + 1):
        t = i / n
        u = 1 - t
        out.append((u * u * u * p0[0] + 3 * u * u * t * p1[0] + 3 * u * t * t * p2[0] + t * t * t * p3[0],
                    u * u * u * p0[1] + 3 * u * u * t * p1[1] + 3 * u * t * t * p2[1] + t * t * t * p3[1]))
    return out


def _r(v: float) -> float:
    """Numbers written into content streams: 4 decimals, the same bytes every time."""
    v = round(float(v), 4)
    return 0.0 if v == 0 else v


def axis_aligned(m, eps=1e-9) -> bool:
    return abs(m[1]) < eps and abs(m[2]) < eps


# --------------------------------------------------------------------------------------- standard 14 fonts
# Widths and ascent/descent of the standard 14 fonts (Adobe Core14 AFM metrics, as shipped in pdfminer.six) and
# the standard, Mac Roman and WinAnsi encodings as glyph names. PDF writers such as ReportLab use Helvetica with
# no /Widths array, so without these a page could not be read. Oblique faces share their upright widths.
_GLYPHS = ('A AE Aacute Acircumflex Adieresis Agrave Aring Atilde B C Ccedilla D E Eacute Ecircumflex Edieresis Egrave Eth'
            ' Euro F G H I Iacute Icircumflex Idieresis Igrave J K L Lslash M N Ntilde O OE Oacute Ocircumflex Odieresis Og'
            'rave Oslash Otilde P Q R S Scaron T Thorn U Uacute Ucircumflex Udieresis Ugrave V W X Y Yacute Ydieresis Z Zca'
            'ron a aacute acircumflex acute adieresis ae agrave ampersand aring asciicircum asciitilde asterisk at atilde b'
            ' backslash bar braceleft braceright bracketleft bracketright breve brokenbar bullet c caron ccedilla cedilla c'
            'ent circumflex colon comma copyright currency d dagger daggerdbl degree dieresis divide dollar dotaccent dotle'
            'ssi e eacute ecircumflex edieresis egrave eight ellipsis emdash endash equal eth exclam exclamdown f fi five f'
            'l florin four fraction g germandbls grave greater guillemotleft guillemotright guilsinglleft guilsinglright h '
            'hungarumlaut hyphen i iacute icircumflex idieresis igrave j k l less logicalnot lslash m macron minus mu multi'
            'ply n nbspace nine ntilde numbersign o oacute ocircumflex odieresis oe ogonek ograve one onehalf onequarter on'
            'esuperior ordfeminine ordmasculine oslash otilde p paragraph parenleft parenright percent period periodcentere'
            'd perthousand plus plusminus q question questiondown quotedbl quotedblbase quotedblleft quotedblright quotelef'
            't quoteright quotesinglbase quotesingle r registered ring s scaron section semicolon seven six slash space spa'
            'ce space sterling t thorn three threequarters threesuperior tilde trademark two twosuperior u uacute ucircumfl'
            'ex udieresis ugrave underscore v w x y yacute ydieresis yen z zcaron zero').split()
_ENC_STD = [int(v) for v in ('-1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 203 116 185 15'
    '6 102 176 69 190 174 175 73 180 93 135 177 202 231 164 214 209 123 120 201 200 110 154 92 199 144 114 128 183 '
    '74 0 8 9 11 12 19 20 21 22 27 28 29 31 32 34 42 43 44 45 47 49 54 55 56 57 60 81 77 82 71 221 189 62 76 86 96 '
    '105 118 125 133 136 141 142 143 147 152 157 172 182 193 196 207 216 222 223 224 225 229 79 78 80 72 -1 -1 -1 -'
    '1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 117 90 206 124 228'
    ' 122 198 95 192 187 129 131 132 119 121 -1 113 97 98 178 -1 173 85 191 186 188 130 111 179 -1 184 -1 127 65 91'
    ' 212 148 83 103 100 -1 195 89 -1 134 162 87 112 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 1 -1 168 -1 -1'
    ' -1 -1 30 40 35 169 -1 -1 -1 -1 -1 67 -1 -1 -1 104 -1 -1 146 170 161 126 -1 -1 -1 -1').split()]
_ENC_MAC = [int(v) for v in ('-1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 203 116 185 15'
    '6 102 176 69 192 174 175 73 180 93 135 177 202 231 164 214 209 123 120 201 200 110 154 92 199 144 114 128 183 '
    '74 0 8 9 11 12 19 20 21 22 27 28 29 31 32 34 42 43 44 45 47 49 54 55 56 57 60 81 77 82 71 221 127 62 76 86 96 '
    '105 118 125 133 136 141 142 143 147 152 157 172 182 193 196 207 216 222 223 224 225 229 79 78 80 72 -1 4 6 10 '
    '13 33 38 52 63 68 64 66 75 70 88 106 109 107 108 137 140 138 139 155 158 163 159 160 171 217 220 218 219 97 99'
    ' 90 206 198 85 173 126 194 94 213 65 100 -1 1 40 -1 181 -1 -1 228 150 -1 -1 -1 -1 -1 168 169 -1 67 170 184 117'
    ' 145 -1 122 -1 -1 129 130 111 203 5 7 41 35 161 113 112 187 188 189 190 101 -1 227 59 124 95 131 132 119 121 9'
    '8 178 191 186 179 3 14 2 15 16 23 24 25 26 36 37 -1 39 50 51 53 104 91 212 148 83 103 195 89 134 162 87').split()]
_ENC_WIN = [int(v) for v in ('-1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 203 116 185 15'
    '6 102 176 69 192 174 175 73 180 93 135 177 202 231 164 214 209 123 120 201 200 110 154 92 199 144 114 128 183 '
    '74 0 8 9 11 12 19 20 21 22 27 28 29 31 32 34 42 43 44 45 47 49 54 55 56 57 60 81 77 82 71 221 127 62 76 86 96 '
    '105 118 125 133 136 141 142 143 147 152 157 172 182 193 196 207 216 222 223 224 225 229 79 78 80 72 -1 18 -1 1'
    '91 122 186 111 97 98 91 179 46 131 35 -1 61 -1 -1 189 190 187 188 85 113 112 212 213 197 132 161 -1 230 59 203'
    ' 117 90 206 95 228 84 198 100 94 168 129 145 203 194 148 99 181 215 211 65 150 173 178 89 167 169 130 166 165 '
    '210 184 5 2 3 7 4 6 1 10 16 13 14 15 26 23 24 25 17 33 39 36 37 41 38 151 40 53 50 51 52 58 48 126 68 63 64 75'
    ' 66 70 67 88 109 106 107 108 140 137 138 139 115 155 163 158 159 171 160 101 170 220 217 218 219 226 208 227').split()]
_STD14 = {   # font: (ascent, descent, widths by _GLYPHS index, or by code for Symbol and ZapfDingbats)
    'Courier': (627, -194, ('C600')),
    'Helvetica': (718, -207, ('667 1000 667 667 667 667 667 667 667 722 722 722 667 667 667 667 667 722 -1 611 778 722 278 278 278 '
        '278 278 500 667 556 556 833 722 722 778 1000 778 778 778 778 778 778 667 778 722 667 667 611 667 722'
        ' 722 722 722 722 667 944 667 667 667 667 611 611 556 556 556 333 556 889 556 667 556 469 584 389 101'
        '5 556 556 278 260 334 334 278 278 333 260 350 500 333 500 333 556 333 278 278 737 556 556 556 556 40'
        '0 333 584 556 333 278 556 556 556 556 556 556 1000 1000 556 584 556 278 333 278 500 556 500 556 556 '
        '167 556 611 333 584 556 556 333 333 556 333 333 222 278 278 278 278 222 500 222 584 584 222 833 333 '
        '584 556 584 556 -1 556 556 556 556 556 556 556 944 333 556 556 834 834 333 370 365 611 556 556 537 3'
        '33 333 889 278 278 1000 584 584 556 556 611 355 333 333 333 222 222 222 191 333 737 333 500 500 556 '
        '278 556 556 278 278 278 278 556 278 556 556 834 333 333 1000 556 333 556 556 556 556 556 556 500 722'
        ' 500 500 500 500 556 500 500 556')),
    'Helvetica-Bold': (718, -207, ('722 1000 722 722 722 722 722 722 722 722 722 722 667 667 667 667 667 722 -1 611 778 722 278 278 278 '
        '278 278 556 722 611 611 833 722 722 778 1000 778 778 778 778 778 778 667 778 722 667 667 611 667 722'
        ' 722 722 722 722 667 944 667 667 667 667 611 611 556 556 556 333 556 889 556 722 556 584 584 389 975'
        ' 556 611 278 280 389 389 333 333 333 280 350 556 333 556 333 556 333 333 278 737 556 611 556 556 400'
        ' 333 584 556 333 278 556 556 556 556 556 556 1000 1000 556 584 611 333 333 333 611 556 611 556 556 1'
        '67 611 611 333 584 556 556 333 333 611 333 333 278 278 278 278 278 278 556 278 584 584 278 889 333 5'
        '84 611 584 611 -1 556 611 556 611 611 611 611 944 333 611 556 834 834 333 370 365 611 611 611 556 33'
        '3 333 889 278 278 1000 584 584 611 611 611 474 500 500 500 278 278 278 238 389 737 333 556 556 556 3'
        '33 556 556 278 278 278 278 556 333 611 556 834 333 333 1000 556 333 611 611 611 611 611 556 556 778 '
        '556 556 556 556 556 500 500 556')),
    'Times-Roman': (683, -217, ('722 889 722 722 722 722 722 722 667 667 667 722 611 611 611 611 611 722 -1 556 722 722 333 333 333 3'
        '33 333 389 722 611 611 889 722 722 722 889 722 722 722 722 722 722 556 722 667 556 556 611 556 722 7'
        '22 722 722 722 722 944 722 722 722 722 611 611 444 444 444 333 444 667 444 778 444 469 541 500 921 4'
        '44 500 278 200 480 480 333 333 333 200 350 444 333 444 333 500 333 278 250 760 500 500 500 500 400 3'
        '33 564 500 333 278 444 444 444 444 444 500 1000 1000 500 564 500 333 333 333 556 500 556 500 500 167'
        ' 500 500 333 564 500 500 333 333 500 333 333 278 278 278 278 278 278 500 278 564 564 278 778 333 564'
        ' 500 564 500 -1 500 500 500 500 500 500 500 722 333 500 500 750 750 300 276 310 500 500 500 453 333 '
        '333 833 250 250 1000 564 564 500 444 444 408 444 444 444 333 333 333 180 333 760 333 389 389 500 278'
        ' 500 500 278 250 250 250 500 278 500 500 750 300 333 980 500 300 500 500 500 500 500 500 500 722 500'
        ' 500 500 500 500 444 444 500')),
    'Times-Bold': (683, -217, ('722 1000 722 722 722 722 722 722 667 722 722 722 667 667 667 667 667 722 -1 611 778 778 389 389 389 '
        '389 389 500 778 667 667 944 722 722 778 1000 778 778 778 778 778 778 611 778 722 556 556 667 611 722'
        ' 722 722 722 722 722 1000 722 722 722 722 667 667 500 500 500 333 500 722 500 833 500 581 520 500 93'
        '0 500 556 278 220 394 394 333 333 333 220 350 444 333 444 333 500 333 333 250 747 500 556 500 500 40'
        '0 333 570 500 333 278 444 444 444 444 444 500 1000 1000 500 570 500 333 333 333 556 500 556 500 500 '
        '167 500 556 333 570 500 500 333 333 556 333 333 278 278 278 278 278 333 556 278 570 570 278 833 333 '
        '570 556 570 556 -1 500 556 500 500 500 500 500 722 333 500 500 750 750 300 300 330 500 500 556 540 3'
        '33 333 1000 250 250 1000 570 570 556 500 500 555 500 500 500 333 333 333 278 444 747 333 389 389 500'
        ' 333 500 500 278 250 250 250 500 333 556 500 750 300 333 1000 500 300 556 556 556 556 556 500 500 72'
        '2 500 500 500 500 500 444 444 500')),
    'Times-Italic': (683, -217, ('611 889 611 611 611 611 611 611 611 667 667 722 611 611 611 611 611 722 -1 611 722 722 333 333 333 3'
        '33 333 444 667 556 556 833 667 667 722 944 722 722 722 722 722 722 611 722 611 500 500 556 611 722 7'
        '22 722 722 722 611 833 611 556 556 556 556 556 500 500 500 333 500 667 500 778 500 422 541 500 920 5'
        '00 500 278 275 400 400 389 389 333 275 350 444 333 444 333 500 333 333 250 760 500 500 500 500 400 3'
        '33 675 500 333 278 444 444 444 444 444 500 889 889 500 675 500 333 389 278 500 500 500 500 500 167 5'
        '00 500 333 675 500 500 333 333 500 333 333 278 278 278 278 278 278 444 278 675 675 278 722 333 675 5'
        '00 675 500 -1 500 500 500 500 500 500 500 667 333 500 500 750 750 300 276 310 500 500 500 523 333 33'
        '3 833 250 250 1000 675 675 500 500 500 420 556 556 556 333 333 333 214 389 760 333 389 389 500 333 5'
        '00 500 278 250 250 250 500 278 500 500 750 300 333 980 500 300 500 500 500 500 500 500 444 667 444 4'
        '44 444 444 500 389 389 500')),
    'Times-BoldItalic': (683, -217, ('667 944 667 667 667 667 667 667 667 667 667 722 667 667 667 667 667 722 -1 667 722 778 389 389 389 3'
        '89 389 500 667 611 611 889 722 722 722 944 722 722 722 722 722 722 611 722 667 556 556 611 611 722 7'
        '22 722 722 722 667 889 667 611 611 611 611 611 500 500 500 333 500 722 500 778 500 570 570 500 832 5'
        '00 500 278 220 348 348 333 333 333 220 350 444 333 444 333 500 333 333 250 747 500 500 500 500 400 3'
        '33 570 500 333 278 444 444 444 444 444 500 1000 1000 500 570 500 389 389 333 556 500 556 500 500 167'
        ' 500 500 333 570 500 500 333 333 556 333 333 278 278 278 278 278 278 500 278 570 606 278 778 333 606'
        ' 576 570 556 -1 500 556 500 500 500 500 500 722 333 500 500 750 750 300 266 300 500 500 500 500 333 '
        '333 833 250 250 1000 570 570 500 500 500 555 500 500 500 333 333 333 278 389 747 333 389 389 500 333'
        ' 500 500 278 250 250 250 500 278 500 500 750 300 333 1000 500 300 556 556 556 556 556 500 444 667 50'
        '0 444 444 444 500 389 389 500')),
    'Symbol': (1000, -200, ('-1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 250 '
        '333 -1 500 -1 833 778 -1 333 333 -1 549 250 -1 250 278 500 500 500 500 500 500 500 500 500 500 278 2'
        '78 549 549 549 444 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 '
        '333 -1 333 -1 500 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 4'
        '80 200 480 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1'
        ' -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 713 -1 -1 -1 400 549 -1 -1 -1 576 -1 -1 -1 -1 -1 -1'
        ' -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 549 -1 -1 -1 -1 -1'
        ' -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 549 -1 -1 -1 -1 -1 -1'
        ' -1 -1')),
    'ZapfDingbats': (1000, -200, ('-1 974 961 980 719 789 494 552 537 577 692 960 939 549 855 911 933 945 974 755 846 762 761 571 677 7'
        '63 760 759 754 786 788 788 790 793 794 816 823 789 841 823 833 816 831 923 744 723 749 790 792 695 7'
        '76 768 792 759 707 708 682 701 826 815 789 789 707 687 696 689 786 787 713 791 785 791 873 761 762 7'
        '59 892 892 788 784 -1 438 138 277 415 509 410 234 234 390 390 276 276 317 317 334 334 392 392 668 66'
        '8 732 544 544 910 911 667 760 760 626 694 595 776 -1 -1 -1 -1 690 791 790 788 788 788 788 788 788 78'
        '8 788 788 788 788 788 788 788 788 788 788 788 788 788 788 788 788 788 788 788 788 788 788 788 788 78'
        '8 788 788 788 788 788 788 788 788 894 838 924 1016 458 924 918 927 928 928 834 873 828 924 917 930 9'
        '31 463 883 836 867 696 874 760 946 865 967 831 873 927 970 918 748 836 771 888 748 771 888 867 696 8'
        '74 974 762 759 509 410 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1'
        ' -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1')),
}

_STD14_ALIAS = {
    "Helvetica-Oblique": "Helvetica", "Helvetica-BoldOblique": "Helvetica-Bold", "Arial": "Helvetica",
    "ArialMT": "Helvetica", "Arial,Italic": "Helvetica", "Arial-ItalicMT": "Helvetica", "Arial,Bold": "Helvetica-Bold",
    "Arial-BoldMT": "Helvetica-Bold", "Arial,BoldItalic": "Helvetica-Bold", "Arial-BoldItalicMT": "Helvetica-Bold",
    "TimesNewRoman": "Times-Roman", "TimesNewRomanPSMT": "Times-Roman", "TimesNewRoman,Bold": "Times-Bold",
    "TimesNewRomanPS-BoldMT": "Times-Bold", "TimesNewRoman,Italic": "Times-Italic",
    "TimesNewRomanPS-ItalicMT": "Times-Italic", "TimesNewRoman,BoldItalic": "Times-BoldItalic",
    "TimesNewRomanPS-BoldItalicMT": "Times-BoldItalic", "Courier-Bold": "Courier", "Courier-Oblique": "Courier",
    "Courier-BoldOblique": "Courier", "CourierNew": "Courier", "CourierNewPSMT": "Courier",
    "CourierNew,Bold": "Courier", "CourierNew,Italic": "Courier", "CourierNew,BoldItalic": "Courier",
}
_GLYPH_INDEX = {n: i for i, n in enumerate(_GLYPHS)}
_ENCODINGS = {
    "/StandardEncoding": [(_GLYPHS[i] if i >= 0 else "") for i in _ENC_STD],
    "/MacRomanEncoding": [(_GLYPHS[i] if i >= 0 else "") for i in _ENC_MAC],
    "/WinAnsiEncoding": [(_GLYPHS[i] if i >= 0 else "") for i in _ENC_WIN],
}
_NAME_TEXT: dict[str, str] = {}
for _c, _n in enumerate(_ENCODINGS["/WinAnsiEncoding"]):
    if _n and _n not in _NAME_TEXT:
        _NAME_TEXT[_n] = bytes([_c]).decode("cp1252", "replace")
_NAME_TEXT.update({"fi": "fi", "fl": "fl", "ff": "ff", "ffi": "ffi", "ffl": "ffl", "minus": "-", "nbspace": " ",
                   "sfthyphen": "-", "Lslash": "\u0141", "lslash": "\u0142", "fraction": "/", "dotlessi": "\u0131"})
_STD14_W: dict[str, list[float]] = {}


def std14(base: str):
    """(ascent, descent, widths) of a standard 14 font by its BaseFont name, or None."""
    base = base.split("+", 1)[-1]
    name = base if base in _STD14 else _STD14_ALIAS.get(base) or _STD14_ALIAS.get(base.replace(" ", ""))
    if name is None:
        return None
    if name not in _STD14_W:
        a, d, w = _STD14[name]
        _STD14_W[name] = [600.0] * len(_GLYPHS) if w == "C600" else [float(v) for v in w.split()]
        e = _GLYPH_INDEX["Euro"]
        if name not in ("Symbol", "ZapfDingbats") and _STD14_W[name][e] < 0:      # the Core14 AFMs predate it
            _STD14_W[name][e] = 500.0 if name.startswith("Times") else 556.0
    return _STD14[name][0], _STD14[name][1], _STD14_W[name], name in ("Symbol", "ZapfDingbats")


def glyph_text(name: str) -> str:
    """Unicode for a glyph name: the common Latin names, uniXXXX, uXXXX[XX], f_i ligature names, a.sc variants."""
    if not name:
        return ""
    if name in _NAME_TEXT:
        return _NAME_TEXT[name]
    base = name.split(".", 1)[0]
    if "_" in base:
        return "".join(glyph_text(p) for p in base.split("_"))
    if base in _NAME_TEXT:
        return _NAME_TEXT[base]
    if len(base) == 1:
        return base
    m = re.fullmatch(r"uni((?:[0-9A-Fa-f]{4})+)", base)
    if m:
        h = m.group(1)
        try:
            return "".join(chr(int(h[i:i + 4], 16)) for i in range(0, len(h), 4))
        except ValueError:
            return ""
    m = re.fullmatch(r"u([0-9A-Fa-f]{4,6})", base)
    if m:
        try:
            return chr(int(m.group(1), 16))
        except ValueError:
            return ""
    return ""


# -------------------------------------------------------------------------------------------------- CMaps
_HEX = re.compile(rb"<([0-9A-Fa-f\s]*)>")


# ------------------------------------------------------------------------------------------- memory caps
# A crafted file can hold a small stream that inflates to gigabytes, or a picture whose declared size needs as
# much, and parsing a content stream makes Python objects many times its size. Both are refused before they are
# read (security review L17): redaction then falls back to its picture of the page (drawn by PDFium, which has its
# own limits), and the box editor refuses the edit.
MAX_CONTENT = 16 << 20          # decoded bytes of a page's (or a form's) content streams
MAX_IMAGE = 200_000_000         # samples (width x height x components) of a picture taken apart for redaction


def decoded_size(stream, limit: int) -> int:
    """The decoded length of a stream, counted without holding it (FlateDecode, or no filter), stopping past
    `limit`. Other filters are decoded only when their stored bytes are small; else limit + 1."""
    f = stream.get("/Filter")
    filters = [str(x) for x in f] if isinstance(f, pikepdf.Array) else ([str(f)] if f is not None else [])
    raw = stream.read_raw_bytes()
    if not filters:
        return len(raw)
    if filters == ["/FlateDecode"] and stream.get("/DecodeParms") is None:
        d, total, data = zlib.decompressobj(), 0, raw
        try:
            while data:
                total += len(d.decompress(data, 1 << 20))
                if total > limit:
                    return total
                data = d.unconsumed_tail
                if d.eof:
                    break
        except zlib.error:
            return len(raw)              # damaged: what pikepdf can read of it is no larger than this
        return total
    if len(raw) > limit // 16:
        return limit + 1
    return len(stream.read_bytes())


def parse_content(obj, limit: int = MAX_CONTENT):
    """pikepdf.parse_content_stream of a page or a form, refused (Refuse) when its content decodes past `limit`."""
    o = obj.obj if isinstance(obj, pikepdf.Page) else obj
    if isinstance(o, pikepdf.Stream):
        streams = [o]
    else:
        c = o.get("/Contents")
        streams = list(c) if isinstance(c, pikepdf.Array) else ([c] if c is not None else [])
    total = 0
    for st in streams:
        if isinstance(st, pikepdf.Stream):
            total += decoded_size(st, limit - total)
            if total > limit:
                raise Refuse(f"the content is larger than {limit >> 20} MB")
    return pikepdf.parse_content_stream(obj)


def _hexbytes(tok: bytes) -> bytes:
    return bytes.fromhex(re.sub(rb"\s", b"", tok).decode() + ("0" if len(re.sub(rb"\s", b"", tok)) % 2 else ""))


def _cmap_sections(data: bytes, name: bytes):
    for m in re.finditer(rb"begin" + name + rb"(.*?)end" + name, data, re.S):
        yield m.group(1)


def parse_tounicode(stream) -> dict[bytes, str]:
    """A ToUnicode CMap: code bytes to text."""
    out: dict[bytes, str] = {}
    try:
        data = stream.read_bytes()
    except Exception:  # noqa: BLE001 - a broken map reads as no map
        return out
    for sec in _cmap_sections(data, b"bfchar"):
        toks = _HEX.findall(sec)
        for i in range(0, len(toks) - 1, 2):
            out[_hexbytes(toks[i])] = _utf16(_hexbytes(toks[i + 1]))
    for sec in _cmap_sections(data, b"bfrange"):
        for m in re.finditer(rb"<([0-9A-Fa-f\s]+)>\s*<([0-9A-Fa-f\s]+)>\s*(<[0-9A-Fa-f\s]*>|\[[^\]]*\])", sec):
            lo, hi = _hexbytes(m.group(1)), _hexbytes(m.group(2))
            a, b = int.from_bytes(lo, "big"), int.from_bytes(hi, "big")
            if b < a or b - a > 65535:
                continue
            dst = m.group(3)
            if dst.startswith(b"["):
                items = [_hexbytes(t) for t in _HEX.findall(dst)]
                for k, it in enumerate(items[: b - a + 1]):
                    out[(a + k).to_bytes(len(lo), "big")] = _utf16(it)
            else:
                d = _hexbytes(dst[1:-1])
                for k in range(b - a + 1):
                    v = int.from_bytes(d, "big") + k if d else 0
                    out[(a + k).to_bytes(len(lo), "big")] = _utf16(v.to_bytes(max(len(d), 2), "big"))
    return out


def _utf16(b: bytes) -> str:
    try:
        return b.decode("utf-16-be")
    except UnicodeDecodeError:
        return ""


def parse_cmap(stream):
    """An embedded /Encoding CMap of a Type 0 font: (codespace ranges, code -> CID function)."""
    data = stream.read_bytes()
    if b"usecmap" in data:
        raise ValueError("usecmap")
    space = []
    for sec in _cmap_sections(data, b"codespacerange"):
        toks = _HEX.findall(sec)
        for i in range(0, len(toks) - 1, 2):
            space.append((_hexbytes(toks[i]), _hexbytes(toks[i + 1])))
    single: dict[bytes, int] = {}
    ranges = []
    for sec in _cmap_sections(data, b"cidchar"):
        for m in re.finditer(rb"<([0-9A-Fa-f\s]+)>\s*(\d+)", sec):
            single[_hexbytes(m.group(1))] = int(m.group(2))
    for sec in _cmap_sections(data, b"cidrange"):
        for m in re.finditer(rb"<([0-9A-Fa-f\s]+)>\s*<([0-9A-Fa-f\s]+)>\s*(\d+)", sec):
            lo, hi = _hexbytes(m.group(1)), _hexbytes(m.group(2))
            ranges.append((len(lo), int.from_bytes(lo, "big"), int.from_bytes(hi, "big"), int(m.group(3))))
    if not space:
        raise ValueError("no codespace")

    def cid(code: bytes) -> int:
        if code in single:
            return single[code]
        v = int.from_bytes(code, "big")
        for n, a, b, c in ranges:
            if n == len(code) and a <= v <= b:
                return c + v - a
        return 0
    return space, cid


# --------------------------------------------------------------------------------------------------- fonts
class Font:
    """What the engine needs from a font dictionary: how to split a string into codes, each code's advance and
    box in text space (per unit of font size), whether word spacing applies, and its Unicode text.
    `problem` is set when codes, widths or positions cannot be read reliably; such text is never edited."""

    def __init__(self, fd):
        self.problem = ""
        self.vertical = False
        sub = str(fd.get("/Subtype", ""))
        self.kind = "type0" if sub == "/Type0" else "type3" if sub == "/Type3" else "simple"
        self.base = str(fd.get("/BaseFont", "/")).lstrip("/")
        self.to_unicode = parse_tounicode(fd["/ToUnicode"]) if isinstance(fd.get("/ToUnicode"), pikepdf.Stream) else {}
        self.space: list[tuple[bytes, bytes]] = [(b"\x00", b"\xff")]
        self.cid = None
        self.names: list[str] = [""] * 256
        self.widths: dict[int, float] = {}
        self.dw = 0.0
        self.scale = 0.001             # glyph units to text space
        desc = None
        asc = dsc = None
        try:
            if self.kind == "type0":
                desc = self._type0(fd)
            else:
                desc = fd.get("/FontDescriptor")
                self._simple(fd)
                if self.kind == "type3":
                    fm = [float(v) for v in fd.get("/FontMatrix", [0.001, 0, 0, 0.001, 0, 0])]
                    if abs(fm[1]) > 1e-9 or abs(fm[2]) > 1e-9 or fm[0] <= 0 or fm[3] == 0:
                        self.problem = "Type 3 font with a turned matrix"
                    self.scale = fm[0]
                    bb = [float(v) for v in fd.get("/FontBBox", [0, 0, 0, 0])]
                    if bb[3] - bb[1] > 0:
                        y0, y1 = sorted((bb[1] * fm[3], bb[3] * fm[3]))
                        asc, dsc = y1, y0
        except (KeyError, ValueError, TypeError, IndexError, AttributeError) as e:
            self.problem = f"unreadable font ({type(e).__name__})"
        if asc is None:
            a = float(desc.get("/Ascent", 0)) / 1000.0 if desc is not None else 0.0
            d = float(desc.get("/Descent", 0)) / 1000.0 if desc is not None else 0.0
            s = std14(self.base) if self.kind == "simple" else None
            if s is not None and (a <= 0 or d >= 0):
                a, d = s[0] / 1000.0, s[1] / 1000.0
            asc = min(max(a if a > 0 else 0.9, 0.5), 1.3)
            dsc = max(min(d if d < 0 else -0.22, -0.05), -0.6)
        self.asc, self.dsc = asc, dsc

    def _simple(self, fd):
        enc = fd.get("/Encoding")
        s14 = std14(self.base) if self.kind == "simple" else None
        base = "/StandardEncoding"
        diffs = None
        if isinstance(enc, pikepdf.Name):
            base = str(enc)
        elif isinstance(enc, pikepdf.Dictionary):
            base = str(enc.get("/BaseEncoding", base))
            diffs = enc.get("/Differences")
        if base in _ENCODINGS:
            self.names = list(_ENCODINGS[base])
        if diffs is not None:
            code = 0
            for v in diffs:
                if isinstance(v, pikepdf.Name):
                    if 0 <= code < 256:
                        self.names[code] = str(v)[1:]
                    code += 1
                else:
                    code = int(v)
        if "/Widths" in fd:
            first = int(fd.get("/FirstChar", 0))
            for k, v in enumerate(fd["/Widths"]):
                self.widths[first + k] = float(v)
            d = fd.get("/FontDescriptor")
            self.dw = float(d.get("/MissingWidth", 0)) if d is not None else 0.0
        elif s14 is not None:
            _, _, w, by_code = s14
            if by_code:
                for c in range(256):
                    if w[c] >= 0:
                        self.widths[c] = w[c]
            else:
                if enc is None or (isinstance(enc, pikepdf.Name) and base not in _ENCODINGS):
                    self.names = list(_ENCODINGS["/StandardEncoding"])
                for c in range(256):
                    i = _GLYPH_INDEX.get(self.names[c])
                    if i is not None and w[i] >= 0:
                        self.widths[c] = w[i]
        elif self.kind == "type3":
            self.problem = "Type 3 font without widths"
        else:
            self.problem = f"no widths for {self.base}"

    def _type0(self, fd):
        enc = fd.get("/Encoding")
        if isinstance(enc, pikepdf.Name):
            e = str(enc)
            if e in ("/Identity-H", "/Identity-V"):
                self.space = [(b"\x00\x00", b"\xff\xff")]
                self.vertical = e.endswith("V")
            else:
                self.problem = f"CMap {e[1:]}"
        elif isinstance(enc, pikepdf.Stream):
            self.space, self.cid = parse_cmap(enc)
            self.vertical = int(enc.get("/WMode", 0)) == 1
        else:
            self.problem = "Type 0 font without an encoding"
        if self.vertical:
            self.problem = "vertical writing"
        df = fd["/DescendantFonts"][0]
        self.dw = float(df.get("/DW", 1000))
        W = list(df.get("/W", []))
        i = 0
        while i < len(W) - 1:
            a = int(W[i])
            if isinstance(W[i + 1], pikepdf.Array):
                for k, v in enumerate(W[i + 1]):
                    self.widths[a + k] = float(v)
                i += 2
            else:
                b, v = int(W[i + 1]), float(W[i + 2])
                if b - a > 70000:
                    raise ValueError("width range too long")
                for k in range(a, b + 1):
                    self.widths[k] = v
                i += 3
        return df.get("/FontDescriptor")

    def split(self, s: bytes) -> list[bytes]:
        if self.kind != "type0":
            return [s[i:i + 1] for i in range(len(s))]
        out, i = [], 0
        while i < len(s):
            for n in (1, 2, 3, 4):
                c = s[i:i + n]
                if len(c) == n and any(len(lo) == n and all(lo[k] <= c[k] <= hi[k] for k in range(n))
                                       for lo, hi in self.space):
                    break
            else:
                n = min(2 if all(len(lo) == 2 for lo, _ in self.space) else 1, len(s) - i)
            out.append(s[i:i + n])
            i += n
        return out

    def width(self, code: bytes) -> float:
        """Advance of one code in text space per unit of font size."""
        if self.kind == "type0":
            k = self.cid(code) if self.cid else int.from_bytes(code, "big")
        else:
            k = code[0]
        return self.widths.get(k, self.dw) * self.scale

    def box(self, code: bytes, w: float):
        """The code's metric box in text space per unit of font size: (x0, y0, x1, y1)."""
        return (0.0, self.dsc, max(w, 0.01 if w >= 0 else w), self.asc)

    def is_space(self, code: bytes) -> bool:
        return code == b" "

    def text(self, code: bytes) -> str:
        t = self.to_unicode.get(code)
        if t is not None:
            return t
        if self.kind != "type0":
            return glyph_text(self.names[code[0]])
        return ""


# ------------------------------------------------------------------------------------------------- walking
@dataclass
class Glyph:
    """One glyph shown, as our own reading sees it."""
    code: bytes
    text: str
    trm: tuple                 # text space (per unit font size, glyph box coordinates) to page
    box: tuple                 # the glyph's metric box in that space
    quad: list                 # its corners on the page
    render: int                # text rendering mode
    depth: int                 # 0 on the page, 1+ inside forms


def glyph_cover(trm, gbox, rect):
    """How much of a glyph's metric box `rect` (a page box) covers: (share along the glyph's x axis, share along
    its y axis, the same two in points). Works for any rotation or skew."""
    try:
        im = inv(trm)
    except Refuse:
        return 0.0, 0.0, 0.0, 0.0
    poly = clip([tf(im, x, y) for x, y in rect_quad(rect)], halfplanes(rect_quad(gbox)))
    if len(poly) < 3 or abs(area(poly)) < 1e-12:
        return 0.0, 0.0, 0.0, 0.0
    b = bbox(poly)
    gw, gh = gbox[2] - gbox[0], gbox[3] - gbox[1]
    sx, sy = math.hypot(trm[0], trm[1]), math.hypot(trm[2], trm[3])
    ox, oy = b[2] - b[0], b[3] - b[1]
    return ox / gw if gw > 0 else 0.0, oy / gh if gh > 0 else 0.0, ox * sx, oy * sy


def glyph_under(trm, gbox, quad_bb, rects, wide=False) -> bool:
    """The rule above (COVER and MIN_PT on both axes). With `wide`, any overlap of WIDE_MIN_PT along both
    glyph axes: the metric box holds PDFium's tight box, so this takes every glyph PDFium's rule would see."""
    for r in rects:
        if not overlaps(quad_bb, r):
            continue
        fx, fy, px, py = glyph_cover(trm, gbox, r)
        if fy >= COVER and py >= MIN_PT and fx >= COVER and px >= MIN_PT:
            return True
        if wide and px >= WIDE_MIN_PT and py >= WIDE_MIN_PT:
            return True
    return False


PAINT = {"S", "s", "f", "F", "f*", "B", "B*", "b", "b*", "n"}
CONSTRUCT = {"m", "l", "c", "v", "y", "h", "re"}
SHOW = {"Tj", "TJ", "'", '"'}
_MAX_DEPTH = 12


def _res_copy(d):
    """A shallow copy of a resource dictionary: values stay shared, so only what we replace is new."""
    return pikepdf.Dictionary({k: v for k, v in d.items()}) if d is not None else pikepdf.Dictionary()


@dataclass
class _GS:
    ctm: tuple = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    font: Font | None = None
    size: float = 0.0
    Tc: float = 0.0
    Tw: float = 0.0
    Tz: float = 1.0
    TL: float = 0.0
    Ts: float = 0.0
    Tr: int = 0
    lw: float = 1.0
    dash: bool = False
    clipbox: tuple | None = None

    def copy(self):
        return _GS(**self.__dict__)


@dataclass
class Stats:
    glyphs_removed: int = 0
    text_ops_split: int = 0
    images_painted: int = 0
    images_removed: int = 0
    inline_images_painted: int = 0
    inline_images_removed: int = 0
    paths_cut: int = 0
    paths_removed: int = 0
    forms_rewritten: int = 0
    forms_removed: int = 0
    hidden_removed: int = 0
    marked_content_cleaned: int = 0

    def add(self, other: "Stats"):
        for k, v in other.__dict__.items():
            setattr(self, k, getattr(self, k) + v)


class Walker:
    """Runs a content stream. Read mode (`boxes` empty, rewrite False) records glyphs; rewrite mode rewrites what
    lies under `boxes` and returns the new instructions.

    pdf      the pikepdf document (new images and forms are made in it)
    boxes    page boxes to clear
    wide     the second-try glyph rule
    hidden   objgens of optional-content groups that are off: what they draw is dropped (rewrite) or not read
    """

    # The box editor (package S, pdfwrite.py) rewrites text only: it keeps a form that lies wholly under a box and
    # keeps replacement text (ActualText, Alt) on the content it does not touch. Redaction keeps both True.
    remove_covered_forms = True
    clean_replacement_text = True

    def __init__(self, pdf: pikepdf.Pdf, boxes=(), rewrite=False, wide=False, hidden=frozenset(), read_forms=True):
        self.pdf, self.boxes, self.rewrite, self.wide = pdf, [tuple(b) for b in boxes], rewrite, wide
        self.index = BoxIndex(self.boxes)
        self.hidden = hidden
        self.read_forms = read_forms
        self.fonts: dict = {}
        self.glyphs: list[Glyph] = []
        self.unreadable: list = []              # (why, page box it could reach or None): text we could not place
        self.removed: list[tuple] = []          # page boxes of glyphs taken whole and of painted image blocks
        self.stats = Stats()
        self._names = 0
        self._stack: list = []                  # objgens of forms being walked (cycles)

    # -- helpers
    def font(self, res, name) -> Font:
        fd = res.get("/Font", {}).get(str(name)) if res is not None else None
        if fd is None or not isinstance(fd, pikepdf.Dictionary):
            f = Font(pikepdf.Dictionary(Subtype=Name.Type1, BaseFont=Name.Helvetica))
            f.problem = f"font {name} not found"
            return f
        key = fd.objgen if fd.is_indirect else id(fd)
        if key not in self.fonts:
            self.fonts[key] = Font(fd)
        return self.fonts[key]

    def new_name(self, res, prefix: str, kind: str = "/XObject") -> Name:
        d = res.get(kind)
        taken = set(d.keys()) if d is not None else set()
        while True:
            self._names += 1
            n = f"/{prefix}{self._names}"
            if n not in taken:
                return Name(n)

    def add_xobject(self, res, prefix, obj) -> Name:
        """Register `obj` under a new name in `res` (whose /XObject dictionary is copied first, so other pages
        or forms that shared it are not changed)."""
        nm = self.new_name(res, prefix)
        res[Name.XObject] = _res_copy(res.get("/XObject"))
        res.XObject[nm] = self.pdf.make_indirect(obj)
        return nm

    def _hit_boxes(self, bb):
        return self.index.near(bb)

    # -- the walk
    def run(self, instrs, res, ctm=(1.0, 0.0, 0.0, 1.0, 0.0, 0.0), depth=0, top=True, gs0: "_GS | None" = None):
        """Returns (instructions, changed). A form is run with the graphics state of its Do (`gs0`)."""
        out: list = []
        changed = False
        gs = gs0.copy() if gs0 is not None else _GS()
        gs.ctm = ctm
        stack: list[_GS] = []
        tm = tlm = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
        path: list = []
        in_text = False
        self._lost = False                        # text position unknown (after text in an unreadable font)
        mc: list[bool] = []                       # marked-content stack: True where content is hidden
        hide = 0
        gone: set[str] = set()                    # XObject names replaced or removed at some Do
        for ins in instrs:
            if isinstance(ins, pikepdf.ContentStreamInlineImage):
                if hide:
                    changed = True
                    self.stats.hidden_removed += 1
                    continue
                new = self.inline_image(ins, res, gs) if self.rewrite else None
                if new is None:
                    out.append(ins)
                else:
                    out += new
                    changed = True
                continue
            op = str(ins.operator)
            a = list(ins.operands)
            if op in CONSTRUCT:
                path.append((op, a))
                out.append(ins)
                continue
            if op in ("W", "W*"):
                path.append((op, a))
                out.append(ins)
                continue
            if op in PAINT:
                n_path = len([p for p in path if p[0] in CONSTRUCT])
                start = len(out) - len(path)
                if hide and op != "n":
                    # hidden: nothing is painted; a clip it sets is kept, so what follows is clipped as before
                    out[start:] = (out[start:] + [CSI([], Operator("n"))]
                                   if any(p[0] in ("W", "W*") for p in path) else [])
                    changed = True
                    self.stats.hidden_removed += 1
                elif self.rewrite and n_path:
                    new = self.paint(path, op, gs)
                    if new is not None:
                        out[start:] = new
                        changed = True
                    else:
                        out.append(ins)
                else:
                    out.append(ins)
                if any(p[0] in ("W", "W*") for p in path):
                    pts = _path_points(path)
                    if pts:
                        cb = bbox([tf(gs.ctm, *p) for p in pts])
                        gs.clipbox = cb if gs.clipbox is None else (
                            max(gs.clipbox[0], cb[0]), max(gs.clipbox[1], cb[1]),
                            min(gs.clipbox[2], cb[2]), min(gs.clipbox[3], cb[3]))
                path = []
                continue
            if op == "q":
                stack.append(gs.copy())
            elif op == "Q":
                if not stack:
                    if top and self.rewrite:
                        changed = True          # a Q with nothing to restore: readers ignore it, and it would
                        continue                # pop the q our black boxes are drawn after
                    out.append(ins)
                    continue
                gs = stack.pop()
            elif op == "cm":
                gs.ctm = mul(tuple(float(v) for v in a), gs.ctm)
            elif op == "w":
                gs.lw = float(a[0])
            elif op == "d":
                gs.dash = len(a[0]) > 0 and any(float(v) > 0 for v in a[0])
            elif op == "BT":
                tm = tlm = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
                in_text = True
                self._lost = False
            elif op == "ET":
                in_text = False
            elif op == "Tf":
                gs.font = self.font(res, a[0])
                gs.size = float(a[1])
            elif op == "Tc":
                gs.Tc = float(a[0])
            elif op == "Tw":
                gs.Tw = float(a[0])
            elif op == "TL":
                gs.TL = float(a[0])
            elif op == "Ts":
                gs.Ts = float(a[0])
            elif op == "Tz":
                gs.Tz = float(a[0]) / 100.0
            elif op == "Tr":
                gs.Tr = int(a[0])
            elif op == "Td":
                tlm = mul((1, 0, 0, 1, float(a[0]), float(a[1])), tlm)
                tm = tlm
            elif op == "TD":
                gs.TL = -float(a[1])
                tlm = mul((1, 0, 0, 1, float(a[0]), float(a[1])), tlm)
                tm = tlm
            elif op == "Tm":
                tlm = tm = tuple(float(v) for v in a)
                self._lost = False
            elif op == "T*":
                tlm = mul((1, 0, 0, 1, 0, -gs.TL), tlm)
                tm = tlm
            elif op in SHOW:
                pre = []
                if op in ("'", '"'):
                    if op == '"':
                        gs.Tw, gs.Tc = float(a[0]), float(a[1])
                        pre += [CSI([a[0]], Operator("Tw")), CSI([a[1]], Operator("Tc"))]
                        a = [a[2]]
                    tlm = mul((1, 0, 0, 1, 0, -gs.TL), tlm)
                    tm = tlm
                    pre.append(CSI([], Operator("T*")))
                    items = [a[0]]
                elif op == "Tj":
                    items = [a[0]]
                else:
                    items = list(a[0])
                new_items, tm, op_changed = self.show(items, gs, tm, depth, hide=bool(hide))
                if op_changed:
                    out += pre + [CSI([pikepdf.Array(new_items)], Operator("TJ"))]
                    changed = True
                else:
                    out.append(ins)
                continue
            elif op == "Do":
                new = self.do(a[0], res, gs, depth, hide=bool(hide))
                if new is None:
                    out.append(ins)
                else:
                    out += new
                    gone.add(str(a[0]))
                    changed = True
                continue
            elif op == "sh":
                if hide:
                    changed = True
                    self.stats.hidden_removed += 1
                    continue
                if self.rewrite:
                    self.shading(a[0], res, gs)
            elif op == "gs":
                if self.rewrite:
                    self.extgstate(a[0], res, gs)
            elif op in ("BMC", "BDC"):
                is_hidden = False
                if op == "BDC":
                    props = a[1]
                    if isinstance(props, pikepdf.Name):
                        props = (res.get("/Properties", {}) if res is not None else {}).get(str(props))
                    if str(a[0]) == "/OC" and props is not None and self._oc_hidden(props):
                        is_hidden = True
                    elif self.rewrite and self.clean_replacement_text and isinstance(props, pikepdf.Dictionary) and any(
                            k in props for k in ("/ActualText", "/Alt", "/E", "/T")):
                        # replacement text for what is drawn can repeat it: kept out of every rewritten stream
                        clean = pikepdf.Dictionary({k: v for k, v in props.items()
                                                    if k not in ("/ActualText", "/Alt", "/E", "/T")})
                        out.append(CSI([a[0], clean], Operator("BDC")))
                        changed = True
                        self.stats.marked_content_cleaned += 1
                        mc.append(False)
                        continue
                mc.append(is_hidden)
                hide += is_hidden
            elif op == "EMC":
                if mc:
                    hide -= mc.pop()
            out.append(ins)
        if top and self.rewrite:
            if in_text:
                out.append(CSI([], Operator("ET")))
                changed = True
            if stack:
                out += [CSI([], Operator("Q")) for _ in stack]
                changed = True
        if self.rewrite and gone and res is not None and "/XObject" in res:
            # the original of a replaced or removed XObject must not stay reachable from the resources
            used = {str(i.operands[0]) for i in out
                    if not isinstance(i, pikepdf.ContentStreamInlineImage) and str(i.operator) == "Do"}
            drop = [n for n in gone if n not in used]
            if drop:
                xd = _res_copy(res.XObject)
                for n in drop:
                    if n in xd:
                        del xd[n]
                res[Name.XObject] = xd
        return out, changed

    def _oc_hidden(self, props) -> bool:
        if not self.hidden:
            return False
        try:
            if str(props.get("/Type", "")) == "/OCMD":
                ocgs = props.get("/OCGs")
                ocgs = [ocgs] if isinstance(ocgs, pikepdf.Dictionary) else list(ocgs or [])
                ids = [o.objgen for o in ocgs if o.is_indirect]
                pol = str(props.get("/P", "/AnyOn"))
                if not ids:
                    return False
                if pol in ("/AnyOn", "/AllOn"):
                    hid = [i in self.hidden for i in ids]
                    return all(hid) if pol == "/AnyOn" else any(hid)
                return False
            return props.is_indirect and props.objgen in self.hidden
        except Exception:  # noqa: BLE001 - an odd membership dictionary is treated as visible
            return False

    # -- text
    def show(self, items, gs: _GS, tm, depth, hide=False):
        f = gs.font
        if f is None:
            if self.rewrite and self.boxes:
                raise Refuse("text with no font")
            self.unreadable.append(("text with no font", None))
            return items, tm, False
        size, th = gs.size, gs.Tz
        new: list = []
        changed = False
        buf = b""
        removed_adv = 0.0

        def flush():
            nonlocal buf, removed_adv
            if removed_adv:
                num = _r(-removed_adv * 1000.0 / (size * th))
                if new and not isinstance(new[-1], pikepdf.String):
                    new[-1] = _r(float(new[-1]) + num)
                else:
                    new.append(num)
                removed_adv = 0.0
            if buf:
                new.append(pikepdf.String(buf))
                buf = b""

        base = mul(tm, gs.ctm)
        if self.rewrite and not hide and not f.problem and not self._lost:
            near, total = self._near(f, items, gs, base)
            if not near:
                # nothing in this show meets a box: kept as it is, the pen moved past it in one step
                return items, mul((1, 0, 0, 1, total, 0), tm), False
        for it in items:
            if not isinstance(it, pikepdf.String):
                num = float(it)
                flush()
                if new and not isinstance(new[-1], pikepdf.String):
                    new[-1] = _r(float(new[-1]) + num)
                else:
                    new.append(it)
                dx = -num / 1000.0 * size * th
                tm = mul((1, 0, 0, 1, dx, 0), tm)
                base = mul(tm, gs.ctm)
                continue
            s = bytes(it)
            if f.problem or self._lost:
                if self.rewrite and (self.boxes or hide):
                    if hide or self._lost or self._text_maybe_under(f, s, gs, base):
                        raise Refuse(f.problem or "text placed after text in an unreadable font")
                elif not self.rewrite:
                    self.unreadable.append((f.problem or "text placed after text in an unreadable font",
                                            None if self._lost else self._text_reach(s, gs, base)))
                # the advance is unknown: text after it, until the next BT or Tm, cannot be placed either
                self._lost = True
                buf += s
                continue
            codes = f.split(s)
            near = []
            if self.rewrite and not hide:
                near, total = self._near(f, [it], gs, base)
                if not near:
                    # no box anywhere near this string: kept whole, the pen moved past it in one step
                    if removed_adv:
                        flush()
                    buf += s
                    tm = mul((1, 0, 0, 1, total, 0), tm)
                    base = mul(tm, gs.ctm)
                    continue
            for code in codes:
                w0 = f.width(code)
                adv = (w0 * size + gs.Tc + (gs.Tw if f.is_space(code) else 0.0)) * th
                trm = mul((size * th, 0, 0, size, 0, gs.Ts), base)
                gb = f.box(code, w0)
                quad = [tf(trm, x, y) for x, y in rect_quad(gb)]
                qb = bbox(quad)
                if not self.rewrite:
                    if depth == 0 or self.read_forms:
                        self.glyphs.append(Glyph(code, f.text(code), trm, gb, quad, gs.Tr, depth))
                    buf += code
                else:
                    drop = hide
                    if not drop and near and glyph_under(trm, gb, qb, near, self.wide):
                        if gs.Tr >= 4:
                            raise Refuse("clipping text under a box")
                        if abs(size * th) < 1e-9:
                            raise Refuse("zero font size")
                        drop = True
                        self.removed.append(qb)
                        self.stats.glyphs_removed += 1
                    if drop:
                        if hide:
                            self.stats.hidden_removed += 1
                        if buf:
                            new.append(pikepdf.String(buf))
                            buf = b""
                        removed_adv += adv
                        changed = True
                    else:
                        if removed_adv:
                            flush()
                        buf += code
                tm = mul((1, 0, 0, 1, adv, 0), tm)
                base = mul(tm, gs.ctm)
        flush()
        if changed:
            self.stats.text_ops_split += 1
        return new, tm, changed

    def _near(self, f: Font, items, gs, base):
        """The boxes a run of text could meet (its glyph boxes laid end to end, as one box on the page, so each
        glyph is tested against a few boxes, not all of them), and the run's whole advance. `items` are a TJ
        array's strings and numbers. A glyph's box is its advance by the font's descent to ascent (Font.box)."""
        size, th = gs.size, gs.Tz
        k = size * th
        tc, tw = gs.Tc * th, gs.Tw * th
        x = 0.0
        lo, hi = math.inf, -math.inf
        simple = f.kind != "type0"
        ws, dw, sc = (f.widths, f.dw, f.scale) if simple else (None, 0.0, 1.0)
        for it in items:
            if not isinstance(it, pikepdf.String):
                x -= float(it) / 1000.0 * k
                continue
            b = bytes(it)
            if simple:
                seq = [(ws.get(c, dw) * sc, c == 32) for c in b]
            else:
                seq = [(f.width(code), f.is_space(code)) for code in f.split(b)]
            for w0, sp in seq:
                e = x + (w0 if w0 < 0 else max(w0, 0.01)) * k
                if x < lo:
                    lo = x
                if x > hi:
                    hi = x
                if e < lo:
                    lo = e
                if e > hi:
                    hi = e
                x += w0 * k + tc + (tw if sp else 0.0)
        if lo == math.inf or not self.boxes:
            return [], x
        ya, yb = gs.Ts + f.dsc * size, gs.Ts + f.asc * size
        pb = bbox([tf(base, px, py) for px, py in rect_quad((lo, min(ya, yb), hi, max(ya, yb)))])
        pb = (pb[0] - 1, pb[1] - 1, pb[2] + 1, pb[3] + 1)
        return self.index.near(pb), x

    def _text_reach(self, s: bytes, gs, base):
        """For text whose widths are unknown, the page box it could reach: each byte is allowed 2 em."""
        reach = len(s) * (2.0 * abs(gs.size) + abs(gs.Tc) + abs(gs.Tw)) * abs(gs.Tz) + abs(gs.size)
        trm = mul((1, 0, 0, 1, 0, gs.Ts), base)
        return bbox([tf(trm, x, y) for x, y in rect_quad((-abs(gs.size), -abs(gs.size), reach, 2 * abs(gs.size)))])

    def _text_maybe_under(self, f: Font, s: bytes, gs, base) -> bool:
        return bool(self._hit_boxes(self._text_reach(s, gs, base)))

    # -- paths
    def paint(self, path, op, gs: _GS):
        """New instructions for one painted path, or None when it does not meet a box."""
        pts = _path_points(path)
        if not pts:
            return None
        page_pts = [tf(gs.ctm, *p) for p in pts]
        pb = bbox(page_pts)
        # a stroke reaches half its width past the path, and a straight line has no area of its own
        scale = math.sqrt(abs(gs.ctm[0] * gs.ctm[3] - gs.ctm[1] * gs.ctm[2])) or 1.0
        grow = max(gs.lw * scale / 2 if op in ("S", "s", "B", "B*", "b", "b*") else 0.0, 0.01)
        pb = (pb[0] - grow, pb[1] - grow, pb[2] + grow, pb[3] + grow)
        hits = self._hit_boxes(pb)
        if not hits:
            return None
        clipping = [o for o in path if o[0] in ("W", "W*")]
        cons = [o for o in path if o[0] in CONSTRUCT]
        if op == "n" and not clipping:
            return None
        if any(inside(pb, b) for b in hits):
            # everything this path draws or lets through lies under one box
            self.stats.paths_removed += 1
            if clipping:
                b = hits[0]
                im = inv(gs.ctm)
                x, y = tf(im, (b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
                return [CSI([_r(x), _r(y), 0, 0], Operator("re")), CSI([], Operator(clipping[0][0])),
                        CSI([], Operator("n"))]
            return []
        stroke = op in ("S", "s", "B", "B*", "b", "b*")
        fill = op in ("f", "F", "f*", "B", "B*", "b", "b*")
        close = op in ("s", "b", "b*")
        if stroke and gs.dash:
            raise Refuse("dashed line under a box")
        try:
            im = inv(gs.ctm)
        except Refuse:
            raise Refuse("path drawn with a singular matrix under a box")
        cuts = [halfplanes([tf(im, x, y) for x, y in rect_quad(b)]) for b in hits]
        scale = math.sqrt(abs(gs.ctm[0] * gs.ctm[3] - gs.ctm[1] * gs.ctm[2])) or 1.0
        tol = FLAT_TOL / scale
        subs = _subpaths(cons)
        region = None
        if fill or clipping:
            region = _cut_region(subs, cuts, tol)
        runs = _cut_runs(subs, cuts, tol, close, gs.lw) if stroke else None
        self.stats.paths_cut += 1
        # A painting operator paints with the clip in force before it, and its own W takes effect after it:
        # so fill, then stroke, then set the clip.
        out = []
        if fill:
            fop = {"B": "f", "b": "f", "B*": "f*", "b*": "f*"}.get(op, op)
            body = _emit_region(region)
            if body:
                out += body + [CSI([], Operator(fop))]
        if stroke:
            body = _emit_runs(runs)
            if body:
                out += body + [CSI([], Operator("S"))]
        if clipping:
            body = _emit_region(region)
            if not body:              # nothing of the clip is left outside the boxes: clip to nothing
                b = hits[0]
                x, y = tf(im, (b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
                body = [CSI([_r(x), _r(y), 0, 0], Operator("re"))]
            out += body + [CSI([], Operator(clipping[0][0])), CSI([], Operator("n"))]
        return out

    # -- images and forms
    def do(self, name, res, gs: _GS, depth, hide=False):
        xo = res.get("/XObject", {}).get(str(name)) if res is not None else None
        if xo is None or not isinstance(xo, pikepdf.Stream):
            return None
        if "/OC" in xo and self._oc_hidden(xo["/OC"]):
            if self.rewrite:
                self.stats.hidden_removed += 1
                return []
            return None
        if hide:
            if self.rewrite:
                self.stats.hidden_removed += 1
                return []
            return None
        st = str(xo.get("/Subtype", ""))
        if st == "/Form":
            return self.form(name, xo, res, gs, depth)
        if st != "/Image" or not self.rewrite or not self.boxes:
            return None
        quad = [tf(gs.ctm, x, y) for x, y in rect_quad((0, 0, 1, 1))]
        qb = bbox(quad)
        hits = [b for b in self._hit_boxes(qb) if len(clip(quad, halfplanes(rect_quad(b)))) >= 3]
        if not hits:
            return None
        if any(inside(qb, b) for b in hits):
            self.stats.images_removed += 1
            return []
        new, footprint = paint_image(self.pdf, xo, gs.ctm, hits)
        self.removed += footprint
        nm = self.add_xobject(res, "RdIm", new)
        self.stats.images_painted += 1
        return [CSI([nm], Operator("Do"))]

    def form(self, name, xo, res, gs: _GS, depth):
        if depth >= _MAX_DEPTH or (xo.is_indirect and xo.objgen in self._stack):
            if self.rewrite and self.boxes:
                raise Refuse("forms nested too deep")
            self.unreadable.append(("forms nested too deep", None))
            return None
        fm = tuple(float(v) for v in xo.get("/Matrix", [1, 0, 0, 1, 0, 0]))
        m = mul(fm, gs.ctm)
        bb = [float(v) for v in xo.get("/BBox", [0, 0, 0, 0])]
        qb = bbox([tf(m, x, y) for x, y in rect_quad((min(bb[0], bb[2]), min(bb[1], bb[3]), max(bb[0], bb[2]), max(bb[1], bb[3])))])
        if self.rewrite:
            hits = self._hit_boxes(qb)
            if not hits and not self.hidden:
                return None
            if hits and self.remove_covered_forms and any(inside(qb, b) for b in hits):
                self.stats.forms_removed += 1
                return []
        elif not self.read_forms:
            return None
        fres = xo.get("/Resources")
        fres = res if fres is None else fres
        if self.rewrite:
            fres = _res_copy(fres)
        # parsed before the form goes on the stack: a form that fails to parse is never left on it, where it made
        # later forms look like a cycle
        try:
            ins = parse_content(xo)
        except Exception as e:  # noqa: BLE001
            if self.rewrite:
                raise Refuse(f"form cannot be parsed ({type(e).__name__})")
            self.unreadable.append(("form cannot be parsed", None))
            return None
        if xo.is_indirect:
            self._stack.append(xo.objgen)
        try:
            # a form starts with the graphics state of the Do, so text and paths inside see that CTM
            lost = self._lost
            new, changed = self.run(ins, fres, m, depth + 1, top=False, gs0=gs)
        finally:
            self._lost = lost if "lost" in locals() else self._lost
            if xo.is_indirect:
                self._stack.pop()
        if not self.rewrite or not changed:
            return None
        body = pikepdf.unparse_content_stream(new)
        copy = pikepdf.Stream(self.pdf, body)
        for k, v in xo.items():
            if k not in ("/Length", "/Filter", "/DecodeParms", "/Resources", "/Metadata", "/PieceInfo"):
                copy[k] = v
        copy.Resources = fres
        nm = self.add_xobject(res, "RdFm", copy)
        self.stats.forms_rewritten += 1
        return [CSI([nm], Operator("Do"))]

    def inline_image(self, ins, res, gs: _GS):
        if not self.boxes:
            return None
        quad = [tf(gs.ctm, x, y) for x, y in rect_quad((0, 0, 1, 1))]
        qb = bbox(quad)
        hits = [b for b in self._hit_boxes(qb) if len(clip(quad, halfplanes(rect_quad(b)))) >= 3]
        if not hits:
            return None
        if any(inside(qb, b) for b in hits):
            self.stats.inline_images_removed += 1
            return []
        ii = ins.iimage
        try:
            if bool(ii.obj.get("/ImageMask", ii.obj.get("/IM", False))):
                raise Refuse("inline stencil mask under a box")
            img = ii.as_pil_image()
        except Refuse:
            raise
        except Exception as e:  # noqa: BLE001
            raise Refuse(f"inline image cannot be decoded ({type(e).__name__})")
        if img.mode not in ("L", "RGB", "CMYK"):
            img = img.convert("RGB")
        arr = np.array(img)
        W, H = img.size
        mask, foot = _image_mask(gs.ctm, W, H, hits, block=1)
        arr[mask] = 0
        ncomp = {"L": 1, "RGB": 3, "CMYK": 4}[img.mode]
        stream = _flate_image(self.pdf, arr.reshape(H, W * ncomp), W, H, ncomp, 8)
        stream.ColorSpace = {1: Name.DeviceGray, 3: Name.DeviceRGB, 4: Name.DeviceCMYK}[ncomp]
        self.removed += foot
        nm = self.add_xobject(res, "RdIi", stream)
        self.stats.inline_images_painted += 1
        return [CSI([nm], Operator("Do"))]

    def shading(self, name, res, gs: _GS):
        sh = (res.get("/Shading", {}) if res is not None else {}).get(str(name))
        if sh is None:
            return
        region = gs.clipbox or (-1e9, -1e9, 1e9, 1e9)
        if "/BBox" in sh:
            b = [float(v) for v in sh.BBox]
            region2 = bbox([tf(gs.ctm, x, y) for x, y in rect_quad((b[0], b[1], b[2], b[3]))])
            region = (max(region[0], region2[0]), max(region[1], region2[1]),
                      min(region[2], region2[2]), min(region[3], region2[3]))
        if self._hit_boxes(region) and int(sh.get("/ShadingType", 0)) not in (2, 3):
            raise Refuse("mesh or function shading under a box")

    def extgstate(self, name, res, gs: _GS):
        g = (res.get("/ExtGState", {}) if res is not None else {}).get(str(name))
        if g is None:
            return
        sm = g.get("/SMask")
        if isinstance(sm, pikepdf.Dictionary) and "/G" in sm:
            grp = sm.G
            bb = [float(v) for v in grp.get("/BBox", [0, 0, 0, 0])]
            fm = tuple(float(v) for v in grp.get("/Matrix", [1, 0, 0, 1, 0, 0]))
            qb = bbox([tf(mul(fm, gs.ctm), x, y) for x, y in rect_quad(bb)])
            if self._hit_boxes(qb):
                raise Refuse("soft mask under a box")


# ------------------------------------------------------------------------------------------- path helpers
def _path_points(path):
    pts = []
    for op, a in path:
        if op == "re":
            x, y, w, h = (float(v) for v in a)
            pts += [(x, y), (x + w, y), (x, y + h), (x + w, y + h)]
        elif op in ("m", "l"):
            pts.append((float(a[0]), float(a[1])))
        elif op == "c":
            pts += [(float(a[i]), float(a[i + 1])) for i in (0, 2, 4)]
        elif op in ("v", "y"):
            pts += [(float(a[i]), float(a[i + 1])) for i in (0, 2)]
    return pts


@dataclass
class _Sub:
    start: tuple
    segs: list = field(default_factory=list)      # ('l', p) or ('c', c1, c2, p)
    closed: bool = False
    rect: tuple | None = None                      # (x0, y0, x1, y1) when made by 're'


def _subpaths(cons):
    subs: list[_Sub] = []
    cur = None
    pt = None
    for op, a in cons:
        f = [float(v) for v in a]
        if op == "m":
            cur = _Sub((f[0], f[1]))
            subs.append(cur)
            pt = (f[0], f[1])
        elif op == "re":
            x, y, w, h = f
            s = _Sub((x, y), [("l", (x + w, y)), ("l", (x + w, y + h)), ("l", (x, y + h))], True,
                     (min(x, x + w), min(y, y + h), max(x, x + w), max(y, y + h)))
            subs.append(s)
            cur, pt = None, (x, y)
        elif op == "h":
            if cur is not None:
                cur.closed = True
                pt = cur.start
                cur = None
        else:
            if cur is None:
                cur = _Sub(pt or (0.0, 0.0))
                subs.append(cur)
            if op == "l":
                q = (f[0], f[1])
                cur.segs.append(("l", q))
            elif op == "c":
                q = (f[4], f[5])
                cur.segs.append(("c", (f[0], f[1]), (f[2], f[3]), q))
            elif op == "v":
                q = (f[2], f[3])
                cur.segs.append(("c", pt, (f[0], f[1]), q))
            elif op == "y":
                q = (f[2], f[3])
                cur.segs.append(("c", (f[0], f[1]), q, q))
            pt = q
    return subs


def _sub_points(s: _Sub):
    pts = [s.start]
    for sg in s.segs:
        pts += list(sg[1:])
    return pts


def _flat(s: _Sub, tol):
    pts = [s.start]
    for sg in s.segs:
        if sg[0] == "l":
            pts.append(sg[1])
        else:
            pts += flatten_cubic(pts[-1], sg[1], sg[2], sg[3], tol)
    return pts


def _meets(s: _Sub, planes) -> bool:
    poly = _sub_points(s)
    b = bbox(poly)
    cut = clip(rect_quad(b), planes) if b[2] > b[0] and b[3] > b[1] else None
    if cut is not None:
        return len(cut) >= 3
    # a zero-width subpath (a vertical or horizontal line): test its segments
    return any(segment_inside(poly[i], poly[i + 1], planes) for i in range(len(poly) - 1))


def _cut_region(subs, cuts, tol):
    """Fill or clip region of the subpaths minus every cut: a list of items, each a _Sub kept whole or a polygon."""
    out: list = []
    for s in subs:
        if len(s.segs) == 0:
            continue
        if not any(_meets(s, c) for c in cuts):
            out.append(s)
            continue
        polys = [_flat(s, tol)]
        for planes in cuts:
            nxt = []
            for p in polys:
                if len(clip(p, planes)) < 3:
                    nxt.append(p)
                    continue
                for piece in outside_pieces(planes):
                    q = clip(p, piece)
                    if len(q) >= 3 and abs(area(q)) > 1e-9:
                        nxt.append(q)
            polys = nxt
        out += polys
    return out


def _cut_runs(subs, cuts, tol, close_all, lw):
    """Stroke runs (polylines) of the subpaths outside every cut. A closed subpath that is cut becomes open runs,
    rotated so a run never breaks at its old start point."""
    out: list = []
    for s in subs:
        if not s.segs:
            continue
        if not any(_meets(s, c) for c in cuts):
            out.append(s if not close_all or s.closed else _Sub(s.start, s.segs, True, s.rect))
            continue
        pts = _flat(s, tol)
        closed = s.closed or close_all
        if closed and pts[-1] != pts[0]:
            pts.append(pts[0])
        runs = [pts]
        for planes in cuts:
            nxt = []
            for run in runs:
                cur: list = []
                for i in range(len(run) - 1):
                    p, q = run[i], run[i + 1]
                    iv = segment_inside(p, q, planes)
                    if iv is None:
                        if not cur:
                            cur = [p]
                        cur.append(q)
                        continue
                    t0, t1 = iv
                    if t0 > 1e-9:
                        if not cur:
                            cur = [p]
                        cur.append((p[0] + t0 * (q[0] - p[0]), p[1] + t0 * (q[1] - p[1])))
                    if len(cur) >= 2:
                        nxt.append(cur)
                    cur = []
                    if t1 < 1 - 1e-9:
                        cur = [(p[0] + t1 * (q[0] - p[0]), p[1] + t1 * (q[1] - p[1])), q]
                if len(cur) >= 2:
                    nxt.append(cur)
            runs = nxt
        if closed and len(runs) >= 2 and runs[0][0] == pts[0] and runs[-1][-1] == pts[-1]:
            runs = [runs[-1] + runs[0][1:]] + runs[1:-1]
        out += runs
    return out


def _emit_sub(s: _Sub):
    if s.rect is not None:
        x0, y0, x1, y1 = s.rect
        return [CSI([_r(x0), _r(y0), _r(x1 - x0), _r(y1 - y0)], Operator("re"))]
    out = [CSI([_r(s.start[0]), _r(s.start[1])], Operator("m"))]
    for sg in s.segs:
        if sg[0] == "l":
            out.append(CSI([_r(sg[1][0]), _r(sg[1][1])], Operator("l")))
        else:
            out.append(CSI([_r(v) for p in sg[1:] for v in p], Operator("c")))
    if s.closed:
        out.append(CSI([], Operator("h")))
    return out


def _emit_region(items):
    out = []
    for it in items:
        if isinstance(it, _Sub):
            out += _emit_sub(it)
        else:
            out.append(CSI([_r(it[0][0]), _r(it[0][1])], Operator("m")))
            out += [CSI([_r(p[0]), _r(p[1])], Operator("l")) for p in it[1:]]
            out.append(CSI([], Operator("h")))
    return out


def _emit_runs(items):
    out = []
    for it in items:
        if isinstance(it, _Sub):
            out += _emit_sub(it)
        else:
            out.append(CSI([_r(it[0][0]), _r(it[0][1])], Operator("m")))
            out += [CSI([_r(p[0]), _r(p[1])], Operator("l")) for p in it[1:]]
    return out


# ------------------------------------------------------------------------------------------------- images
_GENERAL = {"/FlateDecode", "/Fl", "/LZWDecode", "/LZW", "/RunLengthDecode", "/RL", "/ASCIIHexDecode", "/AHx",
            "/ASCII85Decode", "/A85"}


def _filters(xo) -> list[str]:
    f = xo.get("/Filter")
    if f is None:
        return []
    return [str(x) for x in f] if isinstance(f, pikepdf.Array) else [str(f)]


def _ncomp(pdf, xo) -> int:
    if bool(xo.get("/ImageMask", False)):
        return 1
    cs = xo.get("/ColorSpace")
    if cs is None:
        raise Refuse("image without a colour space")
    if isinstance(cs, pikepdf.Name):
        n = {"/DeviceGray": 1, "/G": 1, "/DeviceRGB": 3, "/RGB": 3, "/DeviceCMYK": 4, "/CMYK": 4}.get(str(cs))
        if n is None:
            raise Refuse(f"image colour space {cs}")
        return n
    kind = str(cs[0])
    if kind in ("/Indexed", "/I", "/Separation", "/CalGray"):
        return 1
    if kind in ("/CalRGB", "/Lab"):
        return 3
    if kind == "/ICCBased":
        return int(cs[1].get("/N"))
    if kind == "/DeviceN":
        return len(cs[1])
    raise Refuse(f"image colour space {kind}")


def _image_mask(ctm, W, H, rects, block=1):
    """Pixels of a W x H image (drawn in the unit square under `ctm`) that lie under the rects, grown outward to
    whole `block` x `block` cells, and the page boxes those painted cells cover."""
    im = inv(ctm)
    mask = np.zeros((H, W), bool)
    foot = []
    aligned = axis_aligned(ctm) or (abs(ctm[0]) < 1e-9 and abs(ctm[3]) < 1e-9)
    for r in rects:
        uv = [tf(im, x, y) for x, y in rect_quad(r)]
        px = [(u * W, (1 - v) * H) for u, v in uv]
        b = bbox(px)
        x0, y0 = max(0, int(math.floor(b[0])) - (0 if aligned else 1)), max(0, int(math.floor(b[1])) - (0 if aligned else 1))
        x1, y1 = min(W, int(math.ceil(b[2])) + (0 if aligned else 1)), min(H, int(math.ceil(b[3])) + (0 if aligned else 1))
        if block > 1:
            x0, y0 = (x0 // block) * block, (y0 // block) * block
            x1, y1 = min(W, -(-x1 // block) * block), min(H, -(-y1 // block) * block)
        if x1 <= x0 or y1 <= y0:
            continue
        if aligned or block > 1:
            mask[y0:y1, x0:x1] = True
            cell = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
        else:
            from PIL import Image, ImageDraw
            m = Image.new("L", (W, H), 0)
            ImageDraw.Draw(m).polygon(px, fill=1, outline=1)
            sub = np.array(m, bool)
            grown = sub.copy()
            grown[1:, :] |= sub[:-1, :]
            grown[:-1, :] |= sub[1:, :]
            grown[:, 1:] |= sub[:, :-1]
            grown[:, :-1] |= sub[:, 1:]
            mask |= grown
            cell = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
        foot.append(bbox([tf(ctm, cx / W, 1 - cy / H) for cx, cy in cell]))
    return mask, foot


def _png_up(rows: np.ndarray) -> bytes:
    """PNG 'Up' prediction (filter type 2 on every row) then zlib, as /DecodeParms Predictor 12 reads it."""
    up = rows.copy()
    up[1:] = rows[1:] - rows[:-1]
    framed = np.concatenate([np.full((rows.shape[0], 1), 2, np.uint8), up], axis=1)
    return zlib.compress(framed.tobytes(), 6)


def _flate_image(pdf, rows: np.ndarray, W, H, ncomp, bpc) -> pikepdf.Stream:
    rows = np.ascontiguousarray(rows, dtype=np.uint8)
    s = pikepdf.Stream(pdf, _png_up(rows))
    s.Type, s.Subtype, s.Width, s.Height, s.BitsPerComponent = Name.XObject, Name.Image, W, H, bpc
    s.Filter = Name.FlateDecode
    s.DecodeParms = pikepdf.Dictionary(Predictor=12, Colors=ncomp, BitsPerComponent=bpc, Columns=W)
    return s


def _paint_samples(raw: bytes, W, H, ncomp, bpc, mask, value):
    """Rows of samples with the masked pixels set to `value` (0 or the all-ones sample)."""
    rowbytes = (W * ncomp * bpc + 7) // 8
    if len(raw) < rowbytes * H:
        raise Refuse("image data shorter than its size")
    rows = np.frombuffer(raw[:rowbytes * H], np.uint8).reshape(H, rowbytes).copy()
    if bpc == 8:
        v = rows[:, :W * ncomp].reshape(H, W, ncomp)
        v[mask] = 0 if not value else 255
        rows[:, :W * ncomp] = v.reshape(H, W * ncomp)
    elif bpc == 16:
        v = rows[:, :W * ncomp * 2].reshape(H, W, ncomp * 2)
        v[mask] = 0 if not value else 255
        rows[:, :W * ncomp * 2] = v.reshape(H, W * ncomp * 2)
    elif bpc in (1, 2, 4):
        per = 8 // bpc
        bits = np.unpackbits(rows, axis=1).reshape(H, rowbytes * per, bpc)
        samples = bits[:, :W * ncomp].reshape(H, W, ncomp, bpc)
        samples[mask] = 0 if not value else 1
        bits[:, :W * ncomp] = samples.reshape(H, W * ncomp, bpc)
        rows = np.packbits(bits.reshape(H, rowbytes * 8), axis=1)
    else:
        raise Refuse(f"image with {bpc} bits per component")
    return rows


def _undo_prefix(pdf, xo, n):
    """The stream's bytes with only its first `n` filters undone (the general ones in front of an image codec)."""
    raw = xo.read_raw_bytes()
    if n == 0:
        return raw
    tmp = pikepdf.Stream(pdf, raw)
    f = xo.Filter
    tmp.Filter = pikepdf.Array(list(f)[:n]) if isinstance(f, pikepdf.Array) else f
    dp = xo.get("/DecodeParms")
    if isinstance(dp, pikepdf.Array):
        tmp.DecodeParms = pikepdf.Array(list(dp)[:n])
    try:
        return tmp.read_bytes()
    except Exception as e:  # noqa: BLE001
        raise Refuse(f"image filters cannot be undone ({type(e).__name__})")


def paint_image(pdf: pikepdf.Pdf, xo: pikepdf.Stream, ctm, rects):
    """A copy of image XObject `xo` with the pixels under `rects` destroyed, in the image's own format, and the
    page boxes of what was painted (a JPEG is painted in whole blocks). Soft masks and explicit masks are
    painted the same way. Raises Refuse for a format it cannot write back."""
    W, H = int(xo.Width), int(xo.Height)
    if W <= 0 or H <= 0 or W * H * 4 > MAX_IMAGE:             # 4: the most components a picture here carries (L17)
        raise Refuse(f"a picture of {W} x {H} is too large to take apart")
    filters = _filters(xo)
    is_mask = bool(xo.get("/ImageMask", False))
    keep = {k: v for k, v in xo.items() if k not in ("/Length", "/Filter", "/DecodeParms", "/Metadata", "/OPI",
                                                     "/SMask", "/Mask", "/Width", "/Height", "/BitsPerComponent",
                                                     "/Alternates", "/PieceInfo", "/Measure", "/PtData")}
    foot: list = []
    if filters and filters[-1] in ("/DCTDecode", "/DCT") and all(f in _GENERAL for f in filters[:-1]):
        from PIL import Image
        data = _undo_prefix(pdf, xo, len(filters) - 1)
        im = Image.open(io.BytesIO(data))
        if im.format != "JPEG":
            raise Refuse("DCT image Pillow does not read as JPEG")
        try:
            from PIL import JpegImagePlugin
            sampling = JpegImagePlugin.get_sampling(im)
        except Exception:  # noqa: BLE001
            sampling = -1
        block = 8 if im.mode == "L" or sampling == 0 else 16
        mask, foot = _image_mask(ctm, W, H, rects, block=block)
        im.load()
        if im.size != (W, H):
            raise Refuse("DCT image size differs from its dictionary")
        from PIL import Image as _I
        fill = 0 if im.mode in ("L", "1", "P", "I") else tuple([0] * len(im.getbands()))
        im.paste(fill, mask=_I.fromarray(mask.astype(np.uint8) * 255))
        buf = io.BytesIO()
        try:
            im.save(buf, "JPEG", quality="keep", subsampling="keep")
        except Exception:  # noqa: BLE001 - tables Pillow cannot keep: a fixed high quality
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=90)
        new = pikepdf.Stream(pdf, buf.getvalue())
        new.Filter = Name.DCTDecode
        dp = xo.get("/DecodeParms")
        if isinstance(dp, pikepdf.Array):
            dp = dp[-1]
        if isinstance(dp, pikepdf.Dictionary) and "/ColorTransform" in dp:
            new.DecodeParms = pikepdf.Dictionary(ColorTransform=dp.ColorTransform)
        new.Width, new.Height, new.BitsPerComponent = W, H, 8
    elif filters and filters[-1] in ("/JPXDecode",):
        from PIL import Image
        data = xo.read_raw_bytes()
        im = Image.open(io.BytesIO(data))
        im.load()
        mask, foot = _image_mask(ctm, im.size[0], im.size[1], rects, block=1)
        fill = 0 if len(im.getbands()) == 1 else tuple([0] * len(im.getbands()))
        im.paste(fill, mask=Image.fromarray(mask.astype(np.uint8) * 255))
        ratio = max(1.0, im.size[0] * im.size[1] * len(im.getbands()) / max(len(data), 1))
        buf = io.BytesIO()
        im.save(buf, "JPEG2000", irreversible=ratio > 2, quality_mode="rates", quality_layers=[ratio] if ratio > 2 else [0])
        new = pikepdf.Stream(pdf, buf.getvalue())
        new.Filter = Name.JPXDecode
        new.Width, new.Height = im.size
        if "/BitsPerComponent" in xo:
            new.BitsPerComponent = xo.BitsPerComponent
    elif all(f in _GENERAL for f in filters):
        bpc = int(xo.get("/BitsPerComponent", 1 if is_mask else 8))
        ncomp = _ncomp(pdf, xo)
        mask, foot = _image_mask(ctm, W, H, rects, block=1)
        raw = xo.read_bytes()
        value = 0
        if is_mask:
            dec = [float(v) for v in xo.get("/Decode", [0, 1])]
            value = 1 if dec[0] == 0 else 0          # the sample that paints nothing
        rows = _paint_samples(raw, W, H, ncomp, bpc, mask, value)
        new = _flate_image(pdf, rows, W, H, ncomp, bpc)
    elif filters in (["/CCITTFaxDecode"], ["/CCF"]):
        try:
            img = pikepdf.PdfImage(xo).as_pil_image()
        except Exception as e:  # noqa: BLE001
            raise Refuse(f"fax image cannot be decoded ({type(e).__name__})")
        if img.mode != "1" or img.size != (W, H):
            raise Refuse("fax image decoded unexpectedly")
        mask, foot = _image_mask(ctm, W, H, rects, block=1)
        # pikepdf hands the fax to Pillow with BlackIs1 already applied: True is a 1 sample (white in
        # DeviceGray before any /Decode), whichever way the fax data was coded (measured against PDFium)
        samples = np.array(img, bool).copy()
        if is_mask:
            dec = [float(v) for v in xo.get("/Decode", [0, 1])]
            samples[mask] = dec[0] == 0
        else:
            samples[mask] = False
        rows = np.packbits(samples, axis=1)
        new = _flate_image(pdf, rows, W, H, 1, 1)
    else:
        raise Refuse("image format " + "+".join(filters) + " cannot be written back")
    for k, v in keep.items():
        if k not in new:
            new[k] = v
    if is_mask:
        new.ImageMask = True
        if "/BitsPerComponent" in new:
            del new["/BitsPerComponent"]
        new.BitsPerComponent = 1
    for key in ("/SMask", "/Mask"):
        m = xo.get(key)
        if isinstance(m, pikepdf.Stream):
            sub, f2 = paint_image(pdf, m, ctm, rects)
            foot += f2
            new[key] = pdf.make_indirect(sub)
        elif m is not None:
            new[key] = m
    return new, foot


# ------------------------------------------------------------------------------------------------- reading
def page_resources(page_obj):
    """The page's resources, following inheritance from the page tree."""
    o = page_obj
    for _ in range(64):
        if o is None:
            return None
        r = o.get("/Resources")
        if r is not None:
            return r
        o = o.get("/Parent")
    return None


def hidden_groups(pdf: pikepdf.Pdf) -> frozenset:
    """Objgens of the optional-content groups that are off in the default view."""
    oc = pdf.Root.get("/OCProperties")
    if oc is None:
        return frozenset()
    try:
        d = oc.get("/D", {})
        ocgs = [g for g in oc.get("/OCGs", []) if g.is_indirect]
        base = str(d.get("/BaseState", "/ON"))
        on = {g.objgen for g in d.get("/ON", []) if g.is_indirect}
        off = {g.objgen for g in d.get("/OFF", []) if g.is_indirect}
        if base == "/OFF":
            return frozenset(g.objgen for g in ocgs if g.objgen not in on)
        return frozenset(off)
    except Exception:  # noqa: BLE001
        return frozenset()


def read_page(pdf: pikepdf.Pdf, page: pikepdf.Page, forms=True) -> Walker:
    """Our own reading of one page: every glyph shown on it (inside forms too), with its text and box."""
    w = Walker(pdf, hidden=hidden_groups(pdf), read_forms=forms)
    w.run(parse_content(page), page_resources(page.obj))
    return w


def read_stream(pdf: pikepdf.Pdf, stream: pikepdf.Stream, res=None) -> Walker:
    """Our reading of any content stream (an annotation's appearance, for instance)."""
    w = Walker(pdf)
    r = stream.get("/Resources", res)
    w.run(parse_content(stream), r)
    return w


def text_of(glyphs) -> str:
    return "".join(g.text for g in glyphs)


def normalise(s: str) -> str:
    """For comparing redacted strings: compatibility forms (ligatures to letters), lower case, no white space,
    no soft hyphens or zero-width characters."""
    s = unicodedata.normalize("NFKC", s).lower()
    return re.sub("[\\s\u00ad\u200b-\u200d\u2060\ufeff]+", "", s)
