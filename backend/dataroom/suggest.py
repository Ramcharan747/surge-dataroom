"""Redaction suggestions: personal and deal-sensitive data found in a document's stored page text.

Nothing here opens a file. It reads what the worker already stored for every page of a version
(doc_chunk, migration 025: the page's text, and each word with its box), so it runs in the API in a
fraction of a second for a long document, and every suggested box is exactly a stored word box (or
several, joined along one line), in the same units the redaction tool burns in: fractions of the
page as shown, from the top left. Scanned pages count once OCR has read them.

Deterministic only. Patterns are checked before they are offered: card numbers by Luhn and their
issuer prefix, IBANs by their mod-97 check and country length, routing numbers by the ABA check,
Social Security numbers by the SSA's rules, phone numbers by country code and length. Numbers that
are only reliable with a label (passport, driver's licence, bank account, routing number, a date of
birth) are offered only next to that label, or in a table column headed by it. Names are the hard
part; see `names()`. No outside service is called: documents never leave the server.

A suggestion is never stored and never changes anything: staff accept or reject it in the viewer,
and only boxes they accept reach `redact.apply` through the existing Apply redaction.
"""
from __future__ import annotations

import bisect
import hashlib
import re
from dataclasses import dataclass, field
from datetime import date

from .textindex import norm_word

# The kinds, in the order the panel lists them: (kind, label, group). Change labels here only.
# "on": shown when Suggest runs. "review": names, addresses and salaries, which no pattern can check,
# are listed under Needs review, off until the person switches it on.
KINDS: list[tuple[str, str, str]] = [
    ("term", "Your terms", "on"),
    ("email", "Emails", "on"),
    ("phone", "Phone numbers", "on"),
    ("card", "Card numbers", "on"),
    ("iban", "IBANs", "on"),
    ("ssn", "Social Security numbers", "on"),
    ("routing", "Routing numbers", "on"),
    ("bank", "Bank account numbers", "on"),
    ("dob", "Dates of birth", "on"),
    ("id", "Passport and licence numbers", "on"),
    ("name", "Names", "review"),
    ("address", "Postal addresses", "review"),
    ("salary", "Salaries", "review"),
]
LABEL = {k: label for k, label, _ in KINDS}
GROUP = {k: g for k, _, g in KINDS}
# Kinds whose every suggestion passed a check (Luhn, mod 97, the SSA rules, the ABA check): "Accept all" takes these.
VALIDATED = ("card", "iban", "ssn", "routing")
# When two kinds cover exactly the same words, the more specific one is kept.
PRIORITY = ["term", "card", "iban", "ssn", "routing", "bank", "id", "email", "phone", "dob", "salary", "name", "address"]
MAX_SUGGESTIONS = 5000

_TOKEN_CH = "-.,/%$()'&:"          # the characters textindex.page_words keeps inside a word


# ------------------------------------------------------------------------------- page model
@dataclass
class Page:
    page: int
    body: str
    words: list[str]
    boxes: list[float]                              # x, y, w, h per word
    aspect: float = 1.0
    source: str = "file"                            # file | ocr | none (doc_chunk.source)
    # filled by prepare()
    tok_start: list[int] = field(default_factory=list)
    tok_end: list[int] = field(default_factory=list)
    tok_words: list[tuple[int, int] | None] = field(default_factory=list)
    word_tok: list[int] = field(default_factory=list)   # the body token each word came from, -1 if unknown


@dataclass
class Suggestion:
    kind: str
    page: int
    text: str
    first: int                                      # word indexes covered, inclusive
    last: int
    boxes: list[tuple[float, float, float, float]]
    rule: str = ""                                  # why it was suggested, in plain words
    ocr: bool = False                               # on a page whose text came from OCR: check it against the page

    @property
    def id(self) -> str:
        return hashlib.blake2s(f"{self.kind}:{self.page}:{self.first}:{self.last}".encode(), digest_size=6).hexdigest()

    @property
    def norm(self) -> str:
        """The matched text as it is remembered (hashed, never stored): its words, normalised."""
        return " ".join(w for w in (norm_word(x) for x in self.text.split()) if w)

    def as_json(self) -> dict:
        return {"id": self.id, "kind": self.kind, "page": self.page, "text": self.text[:200], "why": self.rule, "ocr": self.ocr,
                "boxes": [{"x": x, "y": y, "w": w, "h": h} for x, y, w, h in self.boxes]}


def _is_tok(ch: str) -> bool:
    return ch.isalnum() or ch in _TOKEN_CH


def prepare(p: Page) -> Page:
    """Split the page's text into the same tokens textindex.page_words made words from, and line each
    token up with its stored word or words. The stored words are normalised (no case, no punctuation)
    and a token can have been split in two where its letters had a gap on the page, so tokens are
    matched by their normalised text in reading order, with a short look-ahead to recover after a
    token the reader dropped."""
    body = p.body
    starts, ends = [], []
    i, n = 0, len(body)
    while i < n:
        if _is_tok(body[i]):
            j = i
            while j < n and _is_tok(body[j]):
                j += 1
            starts.append(i)
            ends.append(j)
            i = j
        else:
            i += 1
    words = p.words
    tw: list[tuple[int, int] | None] = [None] * len(starts)
    wt = [-1] * len(words)
    j = 0
    for t, (a, b) in enumerate(zip(starts, ends)):
        norm = norm_word(body[a:b])
        if not norm or j >= len(words):
            continue
        k, acc = j, ""
        while k < len(words) and len(acc) < len(norm) and norm.startswith(acc + words[k]):
            acc += words[k]
            k += 1
        if acc == norm:
            tw[t] = (j, k - 1)
        else:
            for q in range(j, min(len(words), j + 8)):
                if words[q] == norm:
                    tw[t] = (q, q)
                    k = q + 1
                    break
            else:
                if acc and len(acc) >= len(norm) * 0.6:      # a letter or two the reader skipped
                    tw[t] = (j, k - 1)
                else:
                    continue
        for w in range(tw[t][0], tw[t][1] + 1):
            wt[w] = t
        j = tw[t][1] + 1
    p.tok_start, p.tok_end, p.tok_words, p.word_tok = starts, ends, tw, wt
    return p


def _span_words(p: Page, a: int, b: int) -> tuple[int, int] | None:
    """The stored words a stretch of the page's text covers (every token it touches, whole)."""
    lo = bisect.bisect_right(p.tok_end, a)
    hi = bisect.bisect_left(p.tok_start, b)
    ws = [p.tok_words[t] for t in range(lo, hi) if p.tok_words[t] is not None]
    if not ws:
        return None
    return min(w[0] for w in ws), max(w[1] for w in ws)


def _box(p: Page, w: int) -> tuple[float, float, float, float]:
    return tuple(p.boxes[4 * w:4 * w + 4])            # type: ignore[return-value]


def line_boxes(p: Page, first: int, last: int) -> list[tuple[float, float, float, float]]:
    """One box per line for the words first..last: consecutive words on the same line are joined, so
    the box also covers what sits between them (an @, a dash, a space)."""
    out: list[list[float]] = []
    for w in range(first, last + 1):
        x, y, bw, bh = _box(p, w)
        if out:
            c = out[-1]
            ch, cy = c[3] - c[1], (c[1] + c[3]) / 2
            same_line = abs((y + bh / 2) - cy) < 0.5 * max(bh, ch) and x >= c[0] - 0.01 and x - c[2] < 6 * max(bh, ch)
            if same_line:
                c[0], c[1], c[2], c[3] = min(c[0], x), min(c[1], y), max(c[2], x + bw), max(c[3], y + bh)
                continue
        out.append([x, y, x + bw, y + bh])
    return [(round(a, 5), round(b, 5), round(c - a, 5), round(d - b, 5)) for a, b, c, d in out]


def _widen(p: Page, a: int, b: int, first: int, last: int, boxes: list) -> list:
    """Cover characters of the match that are not in any stored word (a leading + or #, a trailing
    sign), estimated from the width of the letters next to them."""
    if not boxes:
        return boxes
    t0 = p.word_tok[first]
    t1 = p.word_tok[last]
    out = [list(x) for x in boxes]
    if t0 >= 0 and a < p.tok_start[t0] and not any(c.isspace() for c in p.body[a:p.tok_start[t0]]):
        cw = out[0][2] / max(1, p.tok_end[t0] - p.tok_start[t0])
        grow = cw * (p.tok_start[t0] - a)
        out[0][0] = max(0.0, out[0][0] - grow)
        out[0][2] += grow
    if t1 >= 0 and b > p.tok_end[t1] and not any(c.isspace() for c in p.body[p.tok_end[t1]:b]):
        cw = out[-1][2] / max(1, p.tok_end[t1] - p.tok_start[t1])
        out[-1][2] = min(1.0 - out[-1][0], out[-1][2] + cw * (b - p.tok_end[t1]))
    return [tuple(round(v, 5) for v in x) for x in out]


def make(p: Page, kind: str, a: int, b: int, rule: str = "") -> Suggestion | None:
    """A suggestion for the text p.body[a:b], placed on the stored words it covers."""
    ws = _span_words(p, a, b)
    if ws is None:
        return None
    first, last = ws
    boxes = _widen(p, a, b, first, last, line_boxes(p, first, last))
    return Suggestion(kind, p.page, " ".join(p.body[a:b].split()), first, last, boxes, rule, p.source == "ocr")


def make_words(p: Page, kind: str, first: int, last: int, rule: str = "") -> Suggestion:
    """A suggestion for stored words first..last (from a table column, where the text order is not the layout)."""
    toks = sorted({p.word_tok[w] for w in range(first, last + 1) if p.word_tok[w] >= 0})
    text = " ".join(p.body[p.tok_start[t]:p.tok_end[t]] for t in toks) or " ".join(p.words[first:last + 1])
    return Suggestion(kind, p.page, text, first, last, line_boxes(p, first, last), rule, p.source == "ocr")


# ------------------------------------------------------------------------------- checks
def luhn(digits: str) -> bool:
    s, alt = 0, False
    for ch in reversed(digits):
        d = ord(ch) - 48
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        s += d
        alt = not alt
    return s % 10 == 0


def card_issuer(d: str) -> str | None:
    n = len(d)
    if d[0] == "4" and n in (13, 16, 19):
        return "Visa"
    if n == 16 and (51 <= int(d[:2]) <= 55 or 2221 <= int(d[:4]) <= 2720):
        return "Mastercard"
    if n == 15 and d[:2] in ("34", "37"):
        return "American Express"
    if n in (16, 19) and (d.startswith("6011") or d.startswith("65") or 644 <= int(d[:3]) <= 649 or 622126 <= int(d[:6]) <= 622925):
        return "Discover"
    if n in (16, 17, 18, 19) and 3528 <= int(d[:4]) <= 3589:
        return "JCB"
    if n == 14 and (d[:2] in ("36", "38", "39") or 300 <= int(d[:3]) <= 305):
        return "Diners Club"
    return None


IBAN_LEN = {
    "AD": 24, "AE": 23, "AL": 28, "AT": 20, "AZ": 28, "BA": 20, "BE": 16, "BG": 22, "BH": 22, "BR": 29, "BY": 28,
    "CH": 21, "CR": 22, "CY": 28, "CZ": 24, "DE": 22, "DK": 18, "DO": 28, "EE": 20, "EG": 29, "ES": 24, "FI": 18,
    "FO": 18, "FR": 27, "GB": 22, "GE": 22, "GI": 23, "GL": 18, "GR": 27, "GT": 28, "HR": 21, "HU": 28, "IE": 22,
    "IL": 23, "IQ": 23, "IS": 26, "IT": 27, "JO": 30, "KW": 30, "KZ": 20, "LB": 28, "LC": 32, "LI": 21, "LT": 20,
    "LU": 20, "LV": 21, "MC": 27, "MD": 24, "ME": 22, "MK": 19, "MR": 27, "MT": 31, "MU": 30, "NL": 18, "NO": 15,
    "PK": 24, "PL": 28, "PS": 29, "PT": 25, "QA": 29, "RO": 24, "RS": 22, "SA": 24, "SC": 31, "SE": 24, "SI": 19,
    "SK": 24, "SM": 27, "ST": 25, "SV": 28, "TL": 23, "TN": 24, "TR": 26, "UA": 29, "VA": 22, "VG": 24, "XK": 20,
}


def iban_ok(s: str) -> bool:
    s = s.replace(" ", "").upper()
    if not re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]{11,30}", s):
        return False
    want = IBAN_LEN.get(s[:2])
    if want is None or len(s) != want:
        return False
    moved = s[4:] + s[:4]
    return int("".join(str(int(c, 36)) for c in moved)) % 97 == 1


def aba_ok(d: str) -> bool:
    if len(d) != 9 or not d.isdigit():
        return False
    if not (0 <= int(d[:2]) <= 12 or 21 <= int(d[:2]) <= 32 or 61 <= int(d[:2]) <= 72 or d[:2] == "80"):
        return False
    w = [3, 7, 1] * 3
    return sum(int(c) * k for c, k in zip(d, w)) % 10 == 0


def ssn_ok(area: str, group: str, serial: str) -> bool:
    return area not in ("000", "666") and not area.startswith("9") and group != "00" and serial != "0000"


# ITU country calling codes (one, two or three digits).
_CC = {"1", "7", "20", "27", "30", "31", "32", "33", "34", "36", "39", "40", "41", "43", "44", "45", "46", "47", "48", "49",
       "51", "52", "53", "54", "55", "56", "57", "58", "60", "61", "62", "63", "64", "65", "66", "81", "82", "84", "86",
       "90", "91", "92", "93", "94", "95", "98"}
_CC3 = [(211, 212), (212, 219), (220, 259), (260, 270), (290, 300), (350, 360), (370, 390), (420, 424), (500, 510),
        (590, 600), (670, 693), (850, 857), (880, 887), (960, 969), (970, 978), (992, 999)]


def calling_code(digits: str) -> str | None:
    for k in (1, 2):
        if digits[:k] in _CC:
            return digits[:k]
    c = int(digits[:3]) if len(digits) >= 3 else -1
    return digits[:3] if any(a <= c < b for a, b in _CC3) else None


# ------------------------------------------------------------------------------- patterns
_SP = r"[ \t]"
EMAIL = re.compile(r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9][A-Za-z0-9._%+-]*@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,24}(?![A-Za-z0-9])")
PHONE_CONTEXT = re.compile(r"(?i)\b(?:tel|telephone|phone|ph|mobile|mob|cell|fax|direct|office|home|work|call|contact|whatsapp)\b\.?|\b[TMFPDO]\s*:")
NANP = re.compile(r"(?<![\w+/.,-])(?:\+?1[ .-]?)?(?:\(\s*([2-9]\d\d)\s*\)[ .-]?|([2-9]\d\d)([ ./-]))([2-9]\d\d)([ .-])(\d{4})(?:\s*(?:x|ext\.?|extension)\s*\d{1,6})?(?![\w-]|[.,]\d)")
NANP_BARE = re.compile(r"(?<![\w+/.,-])(?:\+?1)?([2-9]\d\d)([2-9]\d\d)(\d{4})(?![\w-]|[.,]\d)")
INTL = re.compile(r"(?<![\w+])(?:\+|00)(\d{1,3})(?:[ .-]?\(0\))?(?:[ .-]?\(?\d{1,5}\)?){1,6}(?![\w-]|[.,]\d)")
NATIONAL = re.compile(r"(?<![\w+/.,-])0\d{1,4}(?:[ .-]?\d{2,5}){1,4}(?![\w-]|[.,]\d)")
CARD = re.compile(r"(?<![\d-])\d(?:[ -]?\d){12,18}(?![\d-]|[.,]\d)")
SSN = re.compile(r"(?<![\d-])(\d{3})([- ])(\d{2})\2(\d{4})(?![\d-]|[.,]\d)")
SSN_LABEL = re.compile(r"(?i)\b(?:ssn|ss\s?#|social\s+security(?:\s+(?:no\.?|number|#))?)\s*[:#]?\s*(\d{3}[- ]?\d{2}[- ]?\d{4})(?!\d)")
IBAN = re.compile(r"(?<![A-Z0-9])[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,4})?(?![A-Z0-9])")
ROUTING = re.compile(r"(?i)\b(?:routing|aba|rtn|transit)(?:\s+(?:no\.?|number|num|#))?\s*[:#.]?\s*(\d{9})(?!\d)")
ACCOUNT = re.compile(r"(?i)\b(?:(?:bank|checking|savings|deposit)\s+)?(?:account|acct|a/c)\.?(?:\s*(?:no\.?|number|num|#))\s*[:#.]?\s*(\d[\d -]{4,22}\d)(?![\d,.]\d)"
                     r"|\b(?:account|acct)\s*:\s*(\d{6,17})(?![\d,.]\d)")
ABA_BARE = re.compile(r"(?<![\w.,/-])\d{9}(?![\w-]|[.,]\d)")
BANK_WORDS = re.compile(r"(?i)\b(?:routing|aba|rtn|transit|fedwire)\b")
PASSPORT = re.compile(r"(?i)\bpassport(?:\s+(?:no\.?|number|num|#))?\s*[:#.]?\s*([A-Z]{0,2}\d{6,9})(?![A-Za-z0-9])")
LICENCE = re.compile(r"(?i)\b(?:driver'?s?\s+licen[cs]e|driving\s+licen[cs]e|DL)(?:\s+(?:no\.?|number|num|#))?\s*[:#.]?\s*([A-Z0-9](?:[A-Z0-9-]{4,17})[A-Z0-9])(?![A-Za-z0-9])")

_MON = r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
DATE = re.compile(rf"(?<![\d/.-])(?:\d{{1,2}}[/.-]\d{{1,2}}[/.-](?:\d{{4}}|\d{{2}})|\d{{4}}-\d{{2}}-\d{{2}}|{_MON}\.?\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+\d{{4}}|\d{{1,2}}(?:st|nd|rd|th)?\s+{_MON}\.?,?\s+\d{{4}})(?![\d/-])", re.I)
DOB_LABEL = re.compile(r"(?i)\b(?:date\s+of\s+birth|birth\s*date|birthday|d\.\s?o\.\s?b\.?|dob|born(?:\s+on)?)\b")
MONEY = re.compile(r"(?<![\w.])(?:US)?\$\s?\d{1,3}(?:,\d{3})+(?:\.\d{2})?(?:\s?(?:k|K|thousand))?|(?<![\w.])(?:US)?\$\s?\d+(?:\.\d+)?\s?(?:k|K|thousand)\b|(?<![\w.])(?:US)?\$\s?\d{4,7}(?:\.\d{2})?(?![\d,])"
                   r"|(?<![\w.$])\d{1,3}(?:,\d{3})+(?:\.\d{2})?\s?(?:USD|dollars)\b")
SALARY_WORD = re.compile(r"(?i)\b(?:salary|salaries|base\s+pay|annual\s+pay|compensation|comp|wage|wages|paid|earns|earning|bonus|pay\s+rate|remuneration|package)\b")

_STATES = ("AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD "
           "TN TX UT VT VA WA WV WI WY DC PR").split()
_STATE_NAMES = ("Alabama Alaska Arizona Arkansas California Colorado Connecticut Delaware Florida Georgia Hawaii Idaho Illinois Indiana "
                "Iowa Kansas Kentucky Louisiana Maine Maryland Massachusetts Michigan Minnesota Mississippi Missouri Montana Nebraska "
                "Nevada Ohio Oklahoma Oregon Pennsylvania Tennessee Texas Utah Vermont Virginia Washington Wisconsin Wyoming").split()
_STATE_RE = "(?:" + "|".join(_STATES) + "|" + "|".join(_STATE_NAMES) + r"|New\s+(?:Hampshire|Jersey|Mexico|York)|North\s+(?:Carolina|Dakota)|South\s+(?:Carolina|Dakota)|West\s+Virginia|Rhode\s+Island)"
_STREET_TYPE = (r"(?:Street|St|Avenue|Ave|Av|Road|Rd|Boulevard|Blvd|Drive|Dr|Lane|Ln|Way|Court|Ct|Place|Pl|Parkway|Pkwy|Circle|Cir|"
                r"Highway|Hwy|Terrace|Ter|Trail|Trl|Square|Sq|Freeway|Fwy|Expressway|Expy|Pike|Loop|Row|Alley|Plaza|Crossing|Close|Crescent|Cres|Mews|Gardens|Grove|Hill)")
_UNIT = r"(?:,?[ \t]*(?:Suite|Ste|Apt|Apartment|Unit|Floor|Fl|Room|Rm|Bldg|Building|#)\.?[ \t]*#?[A-Za-z0-9-]+)"
_CITY_LINE = rf"[A-Z][A-Za-z.'-]+(?:[ \t]+[A-Z][A-Za-z.'-]+){{0,3}},?[ \t]+{_STATE_RE}\.?[ \t]+\d{{5}}(?:-\d{{4}})?(?!\d)"
STREET = re.compile(rf"(?<![\w$.,])\d{{1,6}}(?:-\d{{1,4}})?[A-Za-z]?[ \t]+(?:(?:[NSEW]|North|South|East|West|N\.E\.|N\.W\.|S\.E\.|S\.W\.|NE|NW|SE|SW)\.?[ \t]+)?"
                    rf"(?:(?:[A-Z][A-Za-z'-]*|\d{{1,3}}(?:st|nd|rd|th))[ \t]+){{0,4}}{_STREET_TYPE}\b\.?(?:[ \t]+(?:[NSEW]|NE|NW|SE|SW)\b\.?)?{_UNIT}?"
                    rf"(?:(?:,[ \t]*|[ \t]*\n[ \t]*)(?:{_CITY_LINE}))?")
POBOX = re.compile(rf"(?i)\bP\.?[ \t]?O\.?[ \t]+Box[ \t]+\d{{1,6}}(?:(?:,[ \t]*|[ \t]*\n[ \t]*)(?-i:{_CITY_LINE}))?")
CITY_LINE = re.compile(rf"(?<![\w,])(?-i:{_CITY_LINE})")
TOWN_GAP = re.compile(r"[ \t]*,?[ \t\n]*[A-Z][A-Za-z'-]+(?:[ \t]+[A-Z][A-Za-z'-]+)?,?[ \t]*")   # "77 Wharf Road, London N1 7GR"
UK_POSTCODE = re.compile(r"(?<![A-Za-z0-9])(?:[A-PR-UWYZ][A-HK-Y]?\d[A-Z\d]?[ \t]+\d[ABD-HJLNP-UW-Z]{2})(?![A-Za-z0-9])")


# ------------------------------------------------------------------------------- names
FIRST_NAMES = set("""
aaron abby abdul abigail ada adam adrian adriana agnes ahmed aidan aiden aisha alan alana albert alberto alejandro alex alexa alexander
alexandra alexis alfred alfredo ali alice alicia alison allen allison alma alvin amanda amber amelia amir amit amy ana anand andre andrea
andres andrew andy angel angela angelica angelina angie anil anita ann anna anne annette annie anthony antonio anya april archie arjun arlene
armando arnold arthur arturo ashley ashok audrey aurora ava barbara barry beatrice becky ben benjamin bernard bernice bert beth bethany betty
beverly bianca bill billy blake bobby bonnie brad bradley brandon brenda brendan brent brett brian briana bridget brittany brooke bruce bryan
byron caitlin caleb calvin camila cameron candace cara carl carla carlos carmen carol carole caroline carolyn carrie casey cassandra catherine
cathy cecilia cedric chad charlene charles charlie charlotte chelsea cheryl chloe chris christian christina christine christopher cindy claire
clara clarence claudia clayton clifford clinton clyde cody colin colleen connie connor constance corey cory courtney craig cristina crystal
curtis cynthia daisy dale damian dan dana daniel daniela danielle danny darius darlene darren darryl daryl dave david dawn dean deanna debbie
deborah debra deepak denise dennis derek derrick desmond devin diana diane dianne diego dimitri dolores dominic don donald donna doris dorothy
doug douglas duane dustin dwayne dylan earl ed eddie edgar edith edna eduardo edward edwin eileen elaine eleanor elena eli elijah elisa
elizabeth ella ellen ellie elsa emily emma enrique eric erica erik erin ernest esther ethan eugene eva evan evelyn fatima felicia felix
fernando florence francis francisco frank franklin fred freda frederick gabriel gabriela gabrielle gail gary gavin gene geoffrey george gerald
geraldine gerardo gina giovanni gladys glen glenda glenn gloria gordon grace gregory greg guadalupe gustavo gwen hailey haley hannah harold
harriet harry harvey hassan heather hector heidi helen henry herbert herman hilary holly howard hugh hugo ian ibrahim igor ingrid irene iris
isaac isabel isabella isaiah ivan jack jackie jacob jacqueline jade jaime jake james jamie jan jane janet janice jared jasmine jason javier
jay jean jeanette jeanne jeff jeffery jeffrey jenna jennifer jenny jeremiah jeremy jerome jerry jesse jessica jesus jill jim jimmy jo joan
joann joanna joanne joaquin jodi joe joel johanna john johnny jon jonathan jordan jorge jose joseph josephine josh joshua joy joyce juan
juanita judith judy julia julian juliana julie julio justin kai kaitlyn kamal karen kari karina karl kate katherine kathleen kathryn kathy
katie katrina kay kayla keith kelly kelvin ken kendra kenneth kenny kerry kevin kim kimberly kirk kristen kristin kristina krystal kumar kurt
kyle lakshmi lana lance larry laura lauren laurie lawrence leah lee leila lena leo leon leonard leroy leslie lester liam lillian lily linda
lindsay lindsey lisa liz lloyd logan lois lonnie lorena lorenzo loretta lori lorraine louis louise lucas lucia lucy luis luke lydia lynn mabel
mackenzie madeline madison maggie manuel marc marcia marco marcus margaret margarita maria marian marianne marie marilyn mario marion marisa
marjorie mark marlene marsha marshall martha martin marvin mary mason matthew maureen maurice max maxine maya megan meghan melanie melinda
melissa melvin mercedes meredith mia micah michael michele michelle miguel mike mildred milton mindy miranda miriam mitchell mohamed mohammed
molly monica monique morris muhammad mya nadia nancy naomi natalia natalie natasha nathan nathaniel neha neil nelson nicholas nichole nick
nicole nikhil nina noah noel nora norma norman olga oliver olivia omar oscar owen pablo paige pamela patricia patrick patsy patty paul paula
pauline pedro peggy penny percy perry pete peter philip phillip phyllis pierre pooja preeti priscilla priya rachel rafael rahul raj rajesh
ralph ramon ramona randall randy raquel raul ravi ray raymond rebecca regina reginald renee rhonda ricardo richard rick ricky riley rita rob
robert roberta roberto robin rodney roger rohan roland ron ronald ronnie rosa rosalie rose rosemary ross roy ruben ruby rudy russell ruth ryan
sabrina sadie sally salvador sam samantha samir samuel sandra sandy sanjay santiago sara sarah saul scott sean sergio seth shane shannon
sharon shawn sheila shelby shelly sherry shirley sidney simon sofia sonia sophia sophie stacey stacy stanley stella stephanie stephen steve
steven stuart sue sunil susan suzanne sylvia tamara tammy tanya tara ted teresa terrence terri terry thelma theodore theresa thomas tiffany
tim timothy tina toby todd tom tommy toni tony tracey tracy travis trevor tricia troy tyler valerie vanessa vera veronica vicki vickie
victor victoria vijay vincent violet virginia vivian wade walter wanda warren wayne wendy wesley whitney william willie wilma xavier yolanda
yvonne zachary zoe
""".split())
# Capitalised words that follow a first name in business text but are not surnames.
NOT_SURNAME = set("""
the and of for in on at to by with from a an inc llc llp lp ltd plc corp corporation co company companies group partners partnership capital
holdings holding bank banks fund funds trust university college school county city center centre hospital foundation associates systems
services solutions technologies technology industries international global management advisors advisers advisory securities financial
insurance energy electric motors airlines hotel hotels park square plaza building tower lake river valley hills beach island mountain street
avenue road drive lane boulevard way court place parkway highway suite floor january february march april may june july august september
october november december monday tuesday wednesday thursday friday saturday sunday texas california florida york london total revenue ebitda
fy q1 q2 q3 q4 llc. inc. corp. ltd. agreement schedule exhibit section article appendix memorandum report plan project north south east west
consulting construction manufacturing logistics health healthcare medical dental labs laboratories properties realty media entertainment
communications network networks software foods products brands retail stores store restaurant restaurants club church county state federal
national american american's mechanical hvac plumbing roofing landscaping lawn period rate ratio date day year month week time
price cost value amount fee fees account accounts payment payments terms term note notes loan credit debt equity cash tax sale sales
market markets share shares stock unit units team board office area region garden gardens station mutual general hall day days
industrial industries private public common preferred senior junior subordinated revolving facility facilities agent closing purchase price
""".split())
NAME_LABEL = re.compile(r"(?i)(?:\b(?:name|full\s+name|employee|employee\s+name|signed\s+by|signature|attn|attention|contact|contact\s+person|prepared\s+by|"
                        r"witness|guarantor|borrower|beneficiary|spouse|dependent|signatory|present|attendees|absent|in\s+attendance)\s*[:,]?"
                        r"|\b(?:by|from|to|cc|director|officer)\s*:)[ \t]*$")
LIST_NEXT = re.compile(r"(?:,[ \t]*(?:and[ \t]+)?|[ \t]+and[ \t]+)")
HONORIFIC = re.compile(r"\b(?:Mr|Mrs|Ms|Miss|Mx|Dr|Prof|Sir|Dame|Rev|Hon)\.?[ \t]+((?:[A-Z][a-zA-Z'-]+|[A-Z]\.)(?:[ \t]+(?:[A-Z][a-zA-Z'-]+|[A-Z]\.)){0,3})")
_PARTICLE = r"(?:van|von|de|del|della|da|di|du|la|le|bin|al|ter|den|der|st\.?)"
_CAP = r"(?:[A-Z][a-z]+(?:[-'][A-Z]?[a-z]+)*|O'[A-Z][a-z]+|Ma?c[A-Z][a-z]+)"
_UP = r"[A-Z]{2,}(?:[-'][A-Z]{2,})?"
# First [Middle | M.] Last, in Title case or all capitals; the first name must be a known first name.
FIRST_LAST = re.compile(rf"(?<![\w&'@.-])({_CAP})(?:[ \t]+({_CAP}|[A-Z]\.?))??[ \t]+(?:{_PARTICLE}[ \t]+)?({_CAP})(?![\w&@-]|\.\w)")
FIRST_LAST_UP = re.compile(rf"(?<![\w&'@.-])({_UP})(?:[ \t]+({_UP}|[A-Z]\.?))??[ \t]+({_UP})(?![\w&@-]|\.\w)")
LAST_FIRST = re.compile(rf"(?<![\w&'@.-])({_CAP}|{_UP}),[ \t]*({_CAP}|{_UP})(?:[ \t]+[A-Z]\.?)?(?![\w&@-]|\.\w)")
LABELLED_NAME = re.compile(rf"({_CAP}|{_UP})(?:[ \t]+(?:{_CAP}|{_UP}|[A-Z]\.|{_PARTICLE})){{1,3}}")
COMPANY_TAIL = re.compile(r"(?i)^[ \t]*(?:&|and\b|,?[ \t]*(?:inc|llc|llp|lp|ltd|plc|corp|co|company|group|partners|capital|holdings|bank|"
                          r"fund|trust|associates|foundation|university|systems|services|solutions)\b)")


def _good_surname(w: str) -> bool:
    return w.lower() not in NOT_SURNAME and w.lower() not in FIRST_NAMES_ONLY and len(w) >= 2


FIRST_NAMES_ONLY = {"will", "may", "june", "april", "august"}  # also months and a verb: never a surname here


def names_from_text(p: Page, extra: list[re.Pattern]) -> list[tuple[int, int, str]]:
    """Places on a page that look like a person's name. Returns (start, end, rule)."""
    body, out = p.body, []
    for m in HONORIFIC.finditer(body):
        out.append((m.start(), m.end(), "After a title such as Mr. or Dr."))
    for rx, rule in ((FIRST_LAST, "Starts with a common first name"), (FIRST_LAST_UP, "Starts with a common first name")):
        for m in rx.finditer(body):
            first, middle, last = m.group(1), m.group(2), m.group(3)
            if first.lower() not in FIRST_NAMES or first.lower() in FIRST_NAMES_ONLY or not _good_surname(last):
                continue
            if middle and len(middle.rstrip(".")) > 1 and middle.lower() not in FIRST_NAMES:
                # "Robert Halvorsen Plant": a word after the surname, not a middle name (the middle of a name is
                # an initial or itself a first name); keep the first two words only
                if not _good_surname(middle):
                    continue
                out.append((m.start(), m.start(2) + len(middle), rule))
                continue
            if COMPANY_TAIL.match(body[m.end():m.end() + 14]):
                continue
            out.append((m.start(), m.end(), rule))
    for m in LAST_FIRST.finditer(body):
        last, first = m.group(1), m.group(2)
        if first.lower() in FIRST_NAMES and first.lower() not in FIRST_NAMES_ONLY and _good_surname(last) and last.lower() not in FIRST_NAMES:
            out.append((m.start(), m.end(), "A surname and a common first name"))
    # after a label ("Name:", "By:", "Attn:"), any two to four capitalised words on the same line
    for m in LABELLED_NAME.finditer(body):
        line_start = body.rfind("\n", 0, m.start()) + 1
        if not NAME_LABEL.search(body[max(line_start, m.start() - 40):m.start()]):
            continue
        words = m.group(0).split()
        if any(w.lower().strip(".") in NOT_SURNAME for w in words) or COMPANY_TAIL.match(body[m.end():m.end() + 14]):
            continue
        out.append((m.start(), m.end(), "After a label such as Name: or By:"))
        end = m.end()
        while (sep := LIST_NEXT.match(body, end)) and (nxt := LABELLED_NAME.match(body, sep.end())):
            if any(w.lower().strip(".") in NOT_SURNAME for w in nxt.group(0).split()):
                break
            out.append((nxt.start(), nxt.end(), "In a list after a label such as Present:"))
            end = nxt.end()
    for rx in extra:
        for m in rx.finditer(body):
            out.append((m.start(), m.end(), "A person in this room"))
    return out


def phrase_rx(phrases, case: bool = False) -> re.Pattern | None:
    """Terms or names as one pattern: any case (unless `case`), any spacing or line break between
    words, whole words only, also with a possessive ('s) or a plural s after. Longest first, so
    "Brightline Logistics" wins over "Brightline"."""
    if isinstance(phrases, str):
        phrases = [phrases]
    alts = sorted({r"\s+".join(re.escape(x) for x in ph.split()) for ph in phrases if len(ph.strip()) >= 2}, key=len, reverse=True)
    if not alts:
        return None
    return re.compile(r"(?<![A-Za-z0-9])(?:" + "|".join(alts) + r")(?:'s|’s|s)?(?![A-Za-z0-9])", 0 if case else re.I)


# ------------------------------------------------------------------------------- tables
# Column headings that say what the cells under them are: (normalised words, kind).
HEADINGS: list[tuple[tuple[str, ...], str]] = [
    (("date", "of", "birth"), "dob"), (("birth", "date"), "dob"), (("birthdate",), "dob"), (("dob",), "dob"),
    (("social", "security"), "ssn"), (("ssn",), "ssn"), (("ss",), "ssn"),
    (("base", "salary"), "salary"), (("annual", "salary"), "salary"), (("salary",), "salary"), (("compensation",), "salary"),
    (("base", "pay"), "salary"), (("wage",), "salary"), (("wages",), "salary"), (("pay", "rate"), "salary"), (("bonus",), "salary"),
    (("employee", "name"), "name"), (("full", "name"), "name"), (("name",), "name"), (("employee",), "name"),
    (("first", "name"), "name"), (("last", "name"), "name"), (("surname",), "name"), (("contact", "name"), "name"),
    (("home", "address"), "address"), (("address",), "address"),
    (("routing", "number"), "routing"), (("routing",), "routing"), (("aba",), "routing"),
    (("account", "number"), "bank"), (("account", "no"), "bank"), (("acct", "no"), "bank"),
]
HEADINGS.sort(key=lambda h: -len(h[0]))
NOT_PERSON_HEADING = {"customer", "company", "vendor", "supplier", "product", "file", "project", "entity", "legal", "trade", "business",
                      "bank", "account", "brand", "property", "fund", "plan", "document", "site", "facility", "location", "store", "tenant",
                      "landlord", "lender", "insurer", "carrier", "client", "partner", "firm", "program", "item", "street", "email", "e"}


def _row_of(p: Page, w: int) -> tuple[float, float]:
    x, y, bw, bh = _box(p, w)
    return y, y + bh


def table_cells(p: Page) -> list[tuple[str, int, int, str]]:
    """Cells of table columns whose heading says what they hold (Name, Date of birth, SSN, Salary,
    Address): (kind, first word, last word, why). Columns are found from the word positions, so the
    order the text was written in does not matter. Each row's cell is the words of that row inside
    the column, between the midpoints to the headings either side."""
    words, n = p.words, len(p.words)
    if n < 6:
        return []
    out = []
    centers = [(p.boxes[4 * k + 1] + p.boxes[4 * k + 3] / 2) for k in range(n)]
    heights = [p.boxes[4 * k + 3] for k in range(n)]
    used: set[int] = set()
    for k in range(n):
        for heading, kind in HEADINGS:                  # longest first within each kind, so "Employee Name" wins over "Name"
            L = len(heading)
            if k in used or tuple(words[k:k + L]) != heading:
                continue
            if kind == "name" and k > 0 and words[k - 1] in NOT_PERSON_HEADING and abs(centers[k - 1] - centers[k]) < heights[k] * 0.5:
                continue
            h0, h1 = k, k + L - 1
            if h1 + 1 < n and p.word_tok[h1 + 1] >= 0 and p.body[p.tok_start[p.word_tok[h1 + 1]]] == "(":
                q = h1 + 1                              # "Name (Last, First)": the note in brackets belongs to the heading
                while q < n - 1 and p.word_tok[q] >= 0 and ")" not in p.body[p.tok_start[p.word_tok[q]]:p.tok_end[p.word_tok[q]]] and q - h1 < 5:
                    q += 1
                h1 = q
            t1 = p.word_tok[h1]
            if t1 >= 0 and p.body[p.tok_start[t1]:p.tok_end[t1]].endswith(":"):
                continue                                # "Full name: Jane Doe" is a form field, not a column
            hx0 = p.boxes[4 * h0]
            hx1 = p.boxes[4 * h1] + p.boxes[4 * h1 + 2]
            hy1 = max(p.boxes[4 * q + 1] + p.boxes[4 * q + 3] for q in range(h0, h1 + 1))
            hc, hh = centers[h0], heights[h0]
            # the heading row: the words beside the heading on its line set the column's edges, halfway to them
            row = [q for q in range(n) if abs(centers[q] - hc) < hh * 0.5 and not h0 <= q <= h1]
            if not row:
                continue                            # a heading alone on its line is a paragraph, not a table
            lefts = [p.boxes[4 * q] + p.boxes[4 * q + 2] for q in row if p.boxes[4 * q] + p.boxes[4 * q + 2] <= hx0 + 1e-4]
            rights = [p.boxes[4 * q] for q in row if p.boxes[4 * q] >= hx1 - 1e-4]
            left = (max(lefts) + hx0) / 2 if lefts else 0.0
            right = (hx1 + min(rights)) / 2 if rights else 1.0
            used.update(range(h0, h1 + 1))
            # words below, inside the column, until a gap of more than three rows
            below = sorted((q for q in range(n) if centers[q] > hy1 and left <= p.boxes[4 * q] + p.boxes[4 * q + 2] / 2 <= right),
                           key=lambda q: (centers[q], p.boxes[4 * q]))
            last_c = hy1
            rows: list[list[int]] = []
            for q in below:
                if centers[q] - last_c > max(hh * 4, 0.04):
                    break
                if rows and abs(centers[q] - centers[rows[-1][0]]) < heights[q] * 0.5:
                    rows[-1].append(q)
                else:
                    rows.append([q])
                last_c = centers[q]
            for r in rows:
                r.sort()
                if r == list(range(r[0], r[-1] + 1)):
                    out.append((kind, r[0], r[-1], "In a column headed “" + " ".join(heading).capitalize() + "”"))
                else:                                   # cell words not consecutive in reading order: one per word
                    for q in r:
                        out.append((kind, q, q, "In a column headed “" + " ".join(heading).capitalize() + "”"))
    return out


def _token_text(p: Page, first: int, last: int) -> str:
    toks = sorted({p.word_tok[w] for w in range(first, last + 1) if p.word_tok[w] >= 0})
    return " ".join(p.body[p.tok_start[t]:p.tok_end[t]] for t in toks)


def _cell_ok(kind: str, text: str) -> bool:
    t = text.strip()
    if kind == "name":
        ws = t.replace(",", " ").split()
        return (2 <= len(ws) <= 5 and not any(c.isdigit() for c in t)
                and sum(1 for w in ws if w[:1].isupper()) >= 2 and not any(w.lower().strip(".") in NOT_SURNAME for w in ws))
    if kind == "dob":
        m = DATE.fullmatch(t)
        return bool(m) and _birth_year(t)
    if kind == "salary":
        return bool(re.fullmatch(r"(?:US)?\$?\s?\d{1,3}(?:,\d{3})+(?:\.\d{2})?|(?:US)?\$?\s?\d{4,7}(?:\.\d{2})?|\$?\s?\d+(?:\.\d+)?\s?[kK]", t))
    if kind == "ssn":
        m = re.fullmatch(r"(\d{3})-?(\d{2})-?(\d{4})", t.replace(" ", "-"))
        return bool(m) and ssn_ok(*m.groups())
    if kind == "routing":
        return aba_ok(t.replace(" ", ""))
    if kind == "bank":
        return bool(re.fullmatch(r"\d[\d -]{2,20}\d", t)) and 4 <= sum(c.isdigit() for c in t) <= 17
    if kind == "address":
        return bool(re.match(r"\d{1,6}\s+\S", t)) and len(t.split()) >= 3
    return False


def _birth_year(t: str) -> bool:
    m = re.search(r"(\d{4})", t)
    if m:
        y = int(m.group(1))
    else:
        m = re.search(r"[/.-](\d{2})$", t)
        if not m:
            return False
        y = 1900 + int(m.group(1)) if int(m.group(1)) > date.today().year % 100 else 2000 + int(m.group(1))
    return 1900 <= y <= date.today().year - 14


# ------------------------------------------------------------------------------- detectors
def _context(body: str, a: int, chars: int = 32) -> str:
    """Up to `chars` characters before position a, on the same line or the line before."""
    line_start = body.rfind("\n", 0, a) + 1
    if a - line_start < chars and line_start > 0:
        line_start = body.rfind("\n", 0, line_start - 1) + 1
    return body[max(line_start, a - chars):a]


def detect_page(p: Page, term_rx: list[re.Pattern], name_rx: list[re.Pattern], ner=None, name_rules: bool = True) -> list[Suggestion]:
    body = p.body
    found: list[Suggestion] = []

    def add(kind, a, b, rule=""):
        s = make(p, kind, a, b, rule)
        if s is not None:
            found.append(s)

    for rx in term_rx:
        for m in rx.finditer(body):
            add("term", m.start(), m.end(), "One of your terms")
    for m in EMAIL.finditer(body):
        add("email", m.start(), m.end(), "An email address")

    taken: list[tuple[int, int]] = []                 # spans already claimed by a number kind, so a card is not also a phone

    def free(a, b):
        return not any(a < y and x < b for x, y in taken)

    for m in CARD.finditer(body):
        d = re.sub(r"\D", "", m.group(0))
        if 13 <= len(d) <= 19 and luhn(d) and card_issuer(d) and len(set(d)) > 2:
            add("card", m.start(), m.end(), f"Passes the card number check ({card_issuer(d)})")
            taken.append((m.start(), m.end()))
    for m in IBAN.finditer(body):
        if iban_ok(m.group(0)) and free(m.start(), m.end()):
            add("iban", m.start(), m.end(), "Passes the IBAN check")
            taken.append((m.start(), m.end()))
    for m in SSN_LABEL.finditer(body):
        d = re.sub(r"\D", "", m.group(1))
        if ssn_ok(d[:3], d[3:5], d[5:]) and free(m.start(1), m.end(1)):
            add("ssn", m.start(1), m.end(1), "Fits the Social Security number rules, next to its label")
            taken.append((m.start(1), m.end(1)))
    for m in SSN.finditer(body):
        if not free(m.start(), m.end()):
            continue
        if m.group(2) == " " and not re.search(r"(?i)\b(?:ssn|social|ss#)", _context(body, m.start(), 40)):
            continue                                  # space-separated: three numbers in a table unless labelled
        if ssn_ok(m.group(1), m.group(3), m.group(4)):
            add("ssn", m.start(), m.end(), "Fits the Social Security number rules")
            taken.append((m.start(), m.end()))
    for m in ROUTING.finditer(body):
        if aba_ok(m.group(1)) and free(m.start(1), m.end(1)):
            add("routing", m.start(1), m.end(1), "Passes the routing number check, next to its label")
            taken.append((m.start(1), m.end(1)))
    for m in ABA_BARE.finditer(body):                 # unlabelled: only on a page about banks or wires
        if aba_ok(m.group(0)) and free(m.start(), m.end()) and BANK_WORDS.search(_context(body, m.start(), 160)):
            add("routing", m.start(), m.end(), "Passes the routing number check, near the word routing or ABA")
            taken.append((m.start(), m.end()))
    for m in ACCOUNT.finditer(body):
        g = 1 if m.group(1) else 2
        d = re.sub(r"\D", "", m.group(g))
        if 4 <= len(d) <= 17 and free(m.start(g), m.end(g)):
            add("bank", m.start(g), m.end(g), "Next to an account number label")
            taken.append((m.start(g), m.end(g)))
    for rx, why in ((PASSPORT, "Next to “passport”"), (LICENCE, "Next to “driver's licence”")):
        for m in rx.finditer(body):
            if sum(c.isdigit() for c in m.group(1)) >= 4 and free(m.start(1), m.end(1)):
                add("id", m.start(1), m.end(1), why)
                taken.append((m.start(1), m.end(1)))

    # dates of birth: a date after a birth label on the same line or the line before, with no other date between
    for m in DATE.finditer(body):
        ctx = _context(body, m.start(), 60)
        lab = None
        for lab in DOB_LABEL.finditer(ctx):
            pass
        if lab is None or DATE.search(ctx[lab.end():]) or not _birth_year(m.group(0)) or not free(m.start(), m.end()):
            continue
        add("dob", m.start(), m.end(), f"Next to “{' '.join(lab.group(0).split())}”")
        taken.append((m.start(), m.end()))

    # phone numbers
    for m in NANP.finditer(body):
        if not free(m.start(), m.end()):
            continue
        spaced = (m.group(3) or "") == " " and m.group(5) == " " and not m.group(1) and not m.group(0).lstrip().startswith(("+", "1"))
        if spaced and not PHONE_CONTEXT.search(_context(body, m.start())):
            continue                                  # "214 555 0147" with only spaces is three numbers unless labelled
        add("phone", m.start(), m.end(), "A US phone number")
        taken.append((m.start(), m.end()))
    for m in NANP_BARE.finditer(body):
        if free(m.start(), m.end()) and PHONE_CONTEXT.search(_context(body, m.start())):
            add("phone", m.start(), m.end(), "A US phone number, next to its label")
            taken.append((m.start(), m.end()))
    for m in INTL.finditer(body):
        d = re.sub(r"\D", "", m.group(0))
        if m.group(0).startswith("00"):
            d = d[2:]
            if not PHONE_CONTEXT.search(_context(body, m.start())):
                continue
        if 8 <= len(d) <= 15 and calling_code(d) and free(m.start(), m.end()):
            add("phone", m.start(), m.end(), "An international phone number with a valid country code")
            taken.append((m.start(), m.end()))
    for m in NATIONAL.finditer(body):
        d = re.sub(r"\D", "", m.group(0))
        if 9 <= len(d) <= 11 and free(m.start(), m.end()) and PHONE_CONTEXT.search(_context(body, m.start())):
            add("phone", m.start(), m.end(), "A phone number, next to its label")
            taken.append((m.start(), m.end()))

    # postal addresses
    addr: list[tuple[int, int]] = []
    for rx in (STREET, POBOX):
        for m in rx.finditer(body):
            addr.append((m.start(), m.end()))
    for rx in (CITY_LINE, UK_POSTCODE):
        for m in rx.finditer(body):
            if not any(a <= m.start() and m.end() <= b for a, b in addr):
                addr.append((m.start(), m.end()))
    addr.sort()
    merged: list[list[int]] = []
    for a, b in addr:                                  # a street line and the city line under it are one address
        gap = body[merged[-1][1]:a] if merged else ""
        if merged and (a - merged[-1][1] <= 3 and not gap.strip(" ,\t\n") or len(gap) <= 30 and TOWN_GAP.fullmatch(gap)):
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    for a, b in merged:
        if free(a, b):
            add("address", a, b, "Looks like a street address or a city, state and ZIP")

    # names
    name_spans = names_from_text(p, name_rx) if name_rules else []
    if ner is not None:
        name_spans += [(a, b, "Recognised as a person by the language model") for a, b in ner(body)]
    for a, b, rule in name_spans:
        if free(a, b):
            add("name", a, b, rule)

    # salaries next to a name: an amount after a pay word, on a line or sentence that names someone
    names_at = [(a, b) for a, b, _ in name_spans]
    for m in MONEY.finditer(body):
        lo = max(body.rfind("\n", 0, m.start()), body.rfind(". ", 0, m.start())) + 1
        hi_n, hi_d = body.find("\n", m.end()), body.find(". ", m.end())
        hi = min(x for x in (hi_n, hi_d, len(body)) if x >= 0)
        if not SALARY_WORD.search(body[max(lo, m.start() - 80):m.start()]) and not SALARY_WORD.search(body[m.end():min(hi, m.end() + 30)]):
            continue
        if any(lo - 120 <= a and b <= hi + 1 for a, b in names_at) and free(m.start(), m.end()):
            add("salary", m.start(), m.end(), "An amount next to a pay word and a name")

    # table columns headed Name, Date of birth, SSN, Salary, Address
    for kind, first, last, rule in table_cells(p):
        text = _token_text(p, first, last)
        if _cell_ok(kind, text):
            found.append(make_words(p, kind, first, last, rule))
    return found


def _dedupe(found: list[Suggestion]) -> list[Suggestion]:
    """One suggestion per kind per run of words; where two kinds cover exactly the same words, the
    more specific kind. Overlapping names and columns are joined."""
    rank = {k: i for i, k in enumerate(PRIORITY)}
    best: dict[tuple[int, int, int], Suggestion] = {}
    for s in found:
        k = (s.page, s.first, s.last)
        if k not in best or rank[s.kind] < rank[best[k].kind]:
            best[k] = s
    out = sorted(best.values(), key=lambda s: (s.page, s.first, -s.last))
    # inside one kind, a suggestion inside another of the same kind is dropped
    keep: list[Suggestion] = []
    for s in out:
        if any(o.kind == s.kind and o.page == s.page and o.first <= s.first and s.last <= o.last for o in keep):
            continue
        keep = [o for o in keep if not (o.kind == s.kind and o.page == s.page and s.first <= o.first and o.last <= s.last)]
        keep.append(s)
    # same words under a less specific kind as well (an SSN found by its column and by its pattern) count once
    return keep


def suggest(pages: list[Page], terms: list[str] = (), people: list[str] = (), ner=None, name_rules: bool = True) -> list[Suggestion]:
    """Every suggestion in a document, page by page.

    terms   the staff's own words for this room (a target's real name, a customer, a codename): every
            occurrence in the file, as words, ignoring case and line breaks, plus possessives
    people  full names known to belong to people (the room's outside people): every occurrence
    ner     optional: a function from a page's text to (start, end) spans of person names

    A name found anywhere in the file by a rule (a title, a label, a known first name, a table
    column, an email address like jane.doe@) is then looked for on every page, so a name is
    suggested everywhere it appears once it is recognised anywhere."""
    term_rx = [r for r in [phrase_rx(list(terms))] if r]
    name_rx = [r for r in [phrase_rx([n for n in people if len(n.split()) >= 2])] if r]
    for p in pages:
        prepare(p)
    first = [s for p in pages for s in detect_page(p, term_rx, name_rx, ner, name_rules)]
    # spread names: every full name found once, its surname standing alone (as written, capitalised),
    # and names spelled out in email addresses (jane.doe@)
    known: set[str] = set()
    surnames: set[str] = set()
    firsts: set[str] = set()
    for s in first:
        if s.kind == "name":
            t = re.sub(r"^(?:Mr|Mrs|Ms|Miss|Mx|Dr|Prof|Sir|Dame|Rev|Hon)\.?\s+", "", s.text)
            if "," in t:
                last, _, rest = t.partition(",")
                t = f"{rest.strip()} {last.strip()}"
            ws = [w for w in t.split() if len(w.strip(".")) > 1]
            if len(ws) >= 2:
                known.add(" ".join(ws))
                known.add(f"{ws[0]} {ws[-1]}")
                sur = ws[-1]
                if len(sur) >= 4 and sur[0].isupper() and sur.lower() not in FIRST_NAMES and sur.lower() not in NOT_SURNAME:
                    surnames.add(sur[0] + sur[1:].lower() if sur.isupper() else sur)
                fst = ws[0]
                if len(fst) >= 4 and fst[0].isupper() and fst.lower() not in NOT_SURNAME and fst.lower() not in FIRST_NAMES_ONLY:
                    firsts.add(fst[0] + fst[1:].lower() if fst.isupper() else fst)
        elif s.kind == "email":
            local = s.text.split("@")[0]
            parts = [x for x in re.split(r"[._]", local) if x.isalpha()]
            if len(parts) == 2 and all(len(x) >= 2 for x in parts) and parts[0].lower() in FIRST_NAMES:
                known.add(f"{parts[0].title()} {parts[1].title()}")
    more: list[Suggestion] = []
    alone = None
    if firsts:     # a first name on its own ("Pilar can be reached"), not the start of another capitalised name ("Victor Capital")
        alone = re.compile(r"(?<![A-Za-z0-9])(?<![A-Z][a-z] )(?:" + "|".join(sorted(map(re.escape, firsts), key=len, reverse=True))
                           + r")(?:'s|’s)?(?![A-Za-z0-9])(?![ \t]+[A-Z&])")
    for rx, why in ((phrase_rx(sorted(known)), "Found as a name elsewhere in this file"),
                    (phrase_rx(sorted(surnames | {x.upper() for x in surnames}), case=True), "The surname of a name found in this file"),
                    (alone, "The first name of a name found in this file")):
        if rx is None:
            continue
        for p in pages:
            for m in rx.finditer(p.body):
                s = make(p, "name", m.start(), m.end(), why)
                if s:
                    more.append(s)
    out = _dedupe(first + more)
    return out[:MAX_SUGGESTIONS]


def summary(found: list[Suggestion]) -> list[dict]:
    """Counts by kind, in panel order, only kinds with something found."""
    counts: dict[str, int] = {}
    for s in found:
        counts[s.kind] = counts.get(s.kind, 0) + 1
    return [{"kind": k, "label": label, "group": group, "validated": k in VALIDATED, "count": counts[k]}
            for k, label, group in KINDS if counts.get(k)]
