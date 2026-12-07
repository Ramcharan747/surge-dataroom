"""Search inside documents: the query that finds pages, and the short snippet shown for each.

Which pages a person can find is decided by the database (doc_chunk's row-level security, migration
025), the same way it decides which files they can list. The query here is written so the work it
does depends only on files the person can see:

- it starts from the files the person can see (the file table, under its own rules), then reads each
  one's pages through the key (file, version, page, rendition): for a file with branches (file.lined,
  042) the version and rendition are the person's own line (my_line), and someone held finds nothing
  in it; for any other file, main's current version, as before;
- full table scans, bitmap scans, and hash and merge joins (which read the page table whole and
  match afterwards) are switched off for the statement (PLAN), so the only plan left is a loop over
  the visible files that reads each one's pages by key; no plan reads a page row of a file outside
  that set, however many pages the room holds;
- counts are taken over those pages only.

So an outside person gets no hit, snippet, count or difference in time from a file they cannot see
(tests/test_search.py checks the plan and the answers).
"""
from __future__ import annotations

import difflib
import re

MARK, END = "\x02", "\x03"     # control characters are removed from stored text, so these never occur in it
HEADLINE = f'StartSel="{MARK}", StopSel="{END}", MaxWords=26, MinWords=12, ShortWord=2, MaxFragments=2, FragmentDelimiter=" … "'
PER_FILE = 3                   # pages listed per file; the rest are counted
LIMIT = 40                     # pages listed in all
CLOSE = 0.5                    # pg_trgm word similarity for a close match, tried only when nothing matches exactly (one wrong letter in a 7-letter word scores 0.55)

SQL = """
with seen as materialized (
  select f.id, f.version, f.name, f.kind, f.room_id, f.folder_id, f.lined
  from file f join room r on r.id = f.room_id
  where f.status not in ('removed', 'blocked', 'checking') and r.closed_at is null
    and (is_staff() or (f.status = 'published' and not file_scan_held(f.id)))   -- 020: waiting for its scan, found by no one outside
    and (%(room)s::uuid is null or f.room_id = %(room)s::uuid)),
vis as materialized (
  select s.id, coalesce(l.version, s.version) as version, s.name, s.kind, s.room_id, s.folder_id,
         nullif(l.rendition_id, main_rendition()) as rendition
  from seen s left join lateral (select * from my_line(s.id) where s.lined) l on true
  where not s.lined or l.rendition_id is not null),           -- held or being prepared: nothing found
q as (select websearch_to_tsquery('english', %(q)s) as tq),
hits as (
  select v.id, v.name, v.kind, v.room_id, v.folder_id, d.page, d.source, d.body,
         {match} as words, {rank} as rank
  from vis v cross join q
  join doc_chunk d on d.file_id = v.id and d.version = v.version
                  and (d.rendition_id = v.rendition or (v.rendition is null and d.rendition_id is null))
  where {where}),
ranked as (
  select h.*, count(*) over (partition by h.id) as file_pages,
         row_number() over (partition by h.id order by h.words desc, h.rank desc, h.page) as nth
  from hits h)
select id, name, kind, room_id, folder_id, page, source, file_pages, words, rank,
       case when words then ts_headline('english', body, (select tq from q), %(opts)s) end as headline,
       case when not words then left(body, 200000) end as body
from ranked where nth <= %(per_file)s
order by words desc, rank desc, name, page
limit %(limit)s
"""
PLAN = ("set local enable_seqscan = off", "set local enable_bitmapscan = off",
        "set local enable_hashjoin = off", "set local enable_mergejoin = off")
EXACT = SQL.format(match="(d.tsv @@ q.tq)", rank="ts_rank_cd(d.tsv, q.tq)",
                   where="d.tsv @@ q.tq or d.body ilike %(like)s")
WORDS = SQL.format(match="(d.tsv @@ q.tq)", rank="ts_rank_cd(d.tsv, q.tq)", where="d.tsv @@ q.tq")
FUZZY = SQL.format(match="false", rank="word_similarity(%(q)s, d.body)",
                   where="word_similarity(%(q)s, d.body) >= %(close)s")


def exact(q: str) -> str:
    """The statement for a query. Words are matched through the search vector in any form; reading the
    text itself for the query as typed (ilike, which costs a pass over every page's text) is needed
    only when it holds digits or signs: "4,250" inside "4,250,000", a clause number, a code."""
    return EXACT if re.search(r"[^\w\s\"-]|\d", q) else WORDS


def like(q: str) -> str:
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def terms(q: str) -> list[str]:
    """The words and quoted phrases of a query, as they would be marked on a page: "net revenue" 2024
    gives ["net revenue", "2024"]. Words after a minus, and OR, are not marked."""
    out = []
    for m in re.finditer(r'(-?)"([^"]+)"|(-?)(\S+)', q):
        neg, text = (m.group(1), m.group(2)) if m.group(2) is not None else (m.group(3), m.group(4))
        text = text.strip().strip("\"'")
        if neg or text.lower() == "or" or len(text) < 2:
            continue
        if text.lower() not in (t.lower() for t in out):
            out.append(text)
    return out[:12]


def segments(headline: str) -> list[list]:
    """ts_headline's text, split into [text, marked] pieces. The browser shows them as text, never as HTML."""
    out: list[list] = []
    for k, part in enumerate(re.split(f"[{MARK}{END}]", headline)):
        if part:
            out.append([re.sub(r"\s+", " ", part), k % 2 == 1])
    return out


def snippet(body: str, q: str, fuzzy: bool = False, width: int = 90) -> list[list]:
    """A short piece of a page around the first place the query appears, with every term marked.
    Used where the database's headline cannot mark it: a match inside a word or number (ilike), or a
    close match (OCR misreads)."""
    text = re.sub(r"\s+", " ", body)
    ts = terms(q) or [q.strip()]
    spans: list[tuple[int, int]] = []
    low = text.lower()
    for t in ts:
        for m in re.finditer(re.escape(t.lower()), low):
            spans.append((m.start(), m.end()))
    if not spans and fuzzy:
        for m in re.finditer(r"\S+", text):
            w = m.group(0).strip(".,;:()[]\"'").lower()
            if any(difflib.SequenceMatcher(None, w, t.lower()).ratio() >= 0.75 for t in ts if " " not in t):
                spans.append((m.start(), m.start() + len(m.group(0))))
    if not spans:
        return [[text[:2 * width], False]]
    spans.sort()
    first = spans[0][0]
    a = max(0, first - width)
    b = min(len(text), first + width)
    a = text.rfind(" ", 0, a) + 1 if a else 0
    sp = text.find(" ", b)
    b = len(text) if sp < 0 else sp
    out: list[list] = [["… ", False]] if a else []
    at = a
    for s, e in spans:
        if s < at or e > b:
            continue
        if s > at:
            out.append([text[at:s], False])
        out.append([text[s:e], True])
        at = e
    if at < b:
        out.append([text[at:b], False])
    if b < len(text):
        out.append([" …", False])
    return out
