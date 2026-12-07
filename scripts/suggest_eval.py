"""Precision and recall of redaction suggestions on the synthetic documents (tests/redaction_corpus.py).

Each document is written as a PDF, read exactly as the worker reads it (textindex.read_pdf), and
the suggestions are compared with the planted items, per kind:

  precision  suggestions of a kind that overlap a planted item of that kind, over all suggestions of it
  recall     planted items whose every word is covered by suggestions of their kind

Also times a 100-page document. Prints a table and, with -v, every miss and every false alarm.

    cd backend && python ../scripts/suggest_eval.py [-v] [--json OUT]
"""
from __future__ import annotations

import json
import re
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend" / "tests"))

from dataroom import suggest, textindex  # noqa: E402
import redaction_corpus as rc  # noqa: E402


def pages_of(pdf: Path) -> list[suggest.Page]:
    return [suggest.Page(p.page, p.body, p.words, p.boxes, p.aspect, p.source) for p in textindex.read_pdf(pdf, check=False)]


def locate(page: suggest.Page, text: str) -> list[tuple[int, int]]:
    seq = [w for w in (textindex.norm_word(x) for x in re.findall(r"[A-Za-z0-9\-.,/%$()'&:]+", text)) if w]
    out, n = [], len(seq)
    for i in range(len(page.words) - n + 1):
        if page.words[i:i + n] == seq:
            out.append((i, i + n - 1))
    return out


def evaluate(docs, ner=None, verbose=False, name_rules=True):
    stats: dict[str, dict] = {k: {"suggested": 0, "right": 0, "planted": 0, "found": 0, "covered_any": 0} for k, _, _ in suggest.KINDS}
    misses, alarms = [], []
    with tempfile.TemporaryDirectory() as tmp:
        for d in docs:
            pdf = rc.build(d, Path(tmp) / f"{d.name}.pdf")
            pages = pages_of(pdf)
            found = suggest.suggest(pages, d.terms, d.people, ner=ner, name_rules=name_rules)
            truth: dict[str, set] = {}
            for n, kind, text in rc.truth(d):
                spots = locate(pages[n - 1], text)
                if not spots:
                    misses.append((d.name, n, kind, text, "NOT LOCATED IN PAGE WORDS"))
                for a, b in spots:
                    truth.setdefault(kind, set()).add((n, a, b))
            for s in found:
                st = stats[s.kind]
                st["suggested"] += 1
                if any(n == s.page and a <= s.last and s.first <= b for n, a, b in truth.get(s.kind, ())):
                    st["right"] += 1
                else:
                    other = [k for k, spots in truth.items() if any(n == s.page and a <= s.last and s.first <= b for n, a, b in spots)]
                    alarms.append((d.name, s.page, s.kind, s.text, s.rule, "overlaps " + ",".join(other) if other else ""))
            for kind, spots in truth.items():
                for n, a, b in spots:
                    stats[kind]["planted"] += 1
                    mine = {w for s in found if s.kind == kind and s.page == n for w in range(s.first, s.last + 1)}
                    anyk = {w for s in found if s.page == n for w in range(s.first, s.last + 1)}
                    if all(w in mine for w in range(a, b + 1)):
                        stats[kind]["found"] += 1
                    else:
                        misses.append((d.name, n, kind, " ".join(pages[n - 1].words[a:b + 1]),
                                       "partly" if any(w in mine for w in range(a, b + 1)) else "missed"))
                    if all(w in anyk for w in range(a, b + 1)):
                        stats[kind]["covered_any"] += 1
    if verbose:
        for m in misses:
            print("MISS ", *m)
        for a in alarms:
            print("FALSE", *a)
    return stats, misses, alarms


def table(stats):
    rows = []
    tot = {"suggested": 0, "right": 0, "planted": 0, "found": 0}
    print(f"{'kind':<10}{'group':<8}{'planted':>8}{'found':>7}{'recall':>8}{'suggested':>10}{'right':>7}{'precision':>10}")
    for k, _, group in suggest.KINDS:
        st = stats[k]
        if not st["planted"] and not st["suggested"]:
            continue
        r = st["found"] / st["planted"] if st["planted"] else float("nan")
        p = st["right"] / st["suggested"] if st["suggested"] else float("nan")
        print(f"{k:<10}{group:<8}{st['planted']:>8}{st['found']:>7}{r:>8.1%}{st['suggested']:>10}{st['right']:>7}{p:>10.1%}")
        rows.append({"kind": k, "group": group, **st, "recall": r, "precision": p})
        for x in tot:
            tot[x] += st[x]
    return rows


def timing():
    d = rc.long_doc(100)
    with tempfile.TemporaryDirectory() as tmp:
        pdf = rc.build(d, Path(tmp) / "long.pdf")
        t0 = time.perf_counter()
        pages = pages_of(pdf)
        t1 = time.perf_counter()
        words = sum(len(p.words) for p in pages)
        best = []
        for _ in range(3):
            fresh = [suggest.Page(p.page, p.body, p.words, p.boxes, p.aspect, p.source) for p in pages]
            t2 = time.perf_counter()
            found = suggest.suggest(fresh, d.terms)
            best.append(time.perf_counter() - t2)
        return {"pages": len(pages), "words": words, "read_seconds": round(t1 - t0, 2), "suggest_seconds": round(min(best), 3),
                "suggestions": len(found)}


if __name__ == "__main__":
    verbose = "-v" in sys.argv
    docs = rc.holdout() if "--holdout" in sys.argv else rc.corpus()
    stats, misses, alarms = evaluate(docs, verbose=verbose)
    rows = table(stats)
    t = timing()
    print("100 pages:", t)
    if "--json" in sys.argv:
        Path(sys.argv[sys.argv.index("--json") + 1]).write_text(json.dumps({"kinds": rows, "timing": t}, indent=1))
