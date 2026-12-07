"""Package L1: what the store holds, by category, with bytes and file counts. Read-only.

Walks the store directory (stat only, nothing is opened) and asks the database, inside a read-only
transaction, which key belongs to what. Prints a table and, with --json, the numbers.

  sudo -u dataroom env $(sudo cat /srv/dataroom/.env | xargs) python scripts/measure_store.py --dsn "$VDR_OWNER_DSN"

Categories:
  originals        the clean PDF of every version uploaded (file_version source 'upload')
  redactions       versions written by a redaction on main (file_version source 'redaction')
  office           Office/Markdown originals kept beside the PDF (file_original) and outside copies (file_gate.outside_key)
  copies_base      watermark base pages, per person (copies/<copy>/NNNN.bin): split shown / spare / retired
  copies_thumbs    page-rail pictures per copy (copies/<copy>/thumbs/...)
  cards            grid-view cards (thumbs/<file>/...)
  renditions       branch renditions (rendition.blob_key) and drawings, text layers
  text             OCR text sources (file_text.ocr_storage_key) and analysis records
  served           pre-017 per-visit page images (served/<session>/...)
  drafts           editing drafts, guest drafts, box edits, office deltas
  other            anything the database does not name
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import defaultdict
from pathlib import Path

import psycopg

SQL = {
    "originals": "select storage_key from vdr.file_version where source = 'upload'",
    "redactions": "select storage_key from vdr.file_version where source = 'redaction'",
    "office_original": "select storage_key from vdr.file_original",
    "office_outside": "select outside_key from vdr.file_gate where outside_key is not null",
    "renditions": "select blob_key from vdr.rendition where blob_key is not null",
    "text_ocr": "select ocr_storage_key from vdr.file_text where ocr_storage_key is not null",
    "text_analysis": "select storage_key from vdr.analysis_record union all select storage_key from vdr.analysis_font",
    "sheets": "select storage_key from vdr.sheet_layout",
    "drafts": "select storage_key from vdr.edit_draft union all select storage_key from vdr.guest_draft "
              "union all select storage_key from vdr.pdf_block_map",
    "office_delta": "select whole_key from vdr.office_delta union all select delta_key from vdr.office_delta where delta_key is not null",
}
COPY = re.compile(r"^copies/([0-9a-f-]{36})/(thumbs/)?")


def measure(dsn: str, root: Path) -> dict:
    with psycopg.connect(dsn) as c:
        c.execute("set transaction read only")
        named: dict[str, str] = {}
        for cat, q in SQL.items():
            try:
                for (k,) in c.execute(q):
                    named.setdefault(k, cat)
            except psycopg.Error as e:          # a table that does not exist on this tree
                c.rollback()
                c.execute("set transaction read only")
                print(f"skip {cat}: {e}".splitlines()[0], file=sys.stderr)
        copies = {str(i): (s, a is not None, shown) for i, s, a, shown in c.execute(
            "select m.id, m.status, m.account_id, exists (select 1 from vdr.view_session v where v.copy_id = m.id) "
            "from vdr.marked_copy m")}
        db = c.execute("select pg_database_size(current_database())").fetchone()[0]
        tables = c.execute(
            "select c.relname, pg_total_relation_size(c.oid) from pg_class c join pg_namespace n on n.oid = c.relnamespace "
            "where n.nspname = 'vdr' and c.relkind = 'r' order by 2 desc limit 12").fetchall()
        counts = dict(c.execute(
            "select 'files', count(*) from vdr.file union all select 'versions', count(*) from vdr.file_version "
            "union all select 'versions_upload', count(*) from vdr.file_version where source = 'upload' "
            "union all select 'copies', count(*) from vdr.marked_copy "
            "union all select 'copies_assigned', count(*) from vdr.marked_copy where account_id is not null "
            "union all select 'people_with_copies', count(distinct account_id) from vdr.marked_copy "
            "union all select 'page_sent', count(*) from vdr.page_sent "
            "union all select 'view_sessions', count(*) from vdr.view_session "
            "union all select 'pages_total', coalesce(sum(pages), 0) from vdr.file_version").fetchall())
        orig_bytes = c.execute("select coalesce(sum(bytes),0) from vdr.file_version where source = 'upload'").fetchone()[0]
    out: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    per_person: dict[str, int] = defaultdict(int)
    for p in root.rglob("*"):
        if not p.is_file():
            continue
        key, size = str(p.relative_to(root)), p.stat().st_size
        cat = named.get(key)
        if cat is None:
            m = COPY.match(key)
            if m:
                status, assigned, shown = copies.get(m.group(1), ("unknown", False, False))
                if m.group(2):
                    cat = "copies_thumbs"
                else:
                    cat = ("copies_base_retired" if status == "retired" else
                           "copies_base_shown" if shown else
                           "copies_base_assigned_unshown" if assigned else "copies_base_spare")
                    if assigned:
                        per_person[m.group(1)] += size
            elif key.startswith("thumbs/"):
                cat = "cards"
            elif key.startswith("served/"):
                cat = "served"
            elif key.startswith("uploads/"):
                cat = "uploads_in_flight"
            elif "/drawing/" in key or "/text/" in key:
                cat = "renditions_drawing_text"
            elif key.startswith("compare/"):
                cat = "compare"
            else:
                cat = "other"
        out[cat][0] += size
        out[cat][1] += 1
    return {"store": dict(out), "db_bytes": db, "tables": tables, "counts": counts, "orig_bytes_db": orig_bytes,
            "store_total": sum(v[0] for v in out.values()),
            "copy_bytes_per_assigned_copy": (sum(per_person.values()) / len(per_person)) if per_person else 0}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dsn", default=os.environ.get("VDR_OWNER_DSN"))
    ap.add_argument("--store", default=os.environ.get("VDR_STORE_DIR", "/srv/dataroom/var/store"))
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    r = measure(a.dsn, Path(a.store))
    if a.json:
        print(json.dumps(r, default=str, indent=1))
        return
    mb = lambda b: f"{b / 1e6:9.1f} MB"
    print(f"{'category':32}{'bytes':>13}{'files':>8}")
    for cat, (b, n) in sorted(r["store"].items(), key=lambda kv: -kv[1][0]):
        print(f"{cat:32}{mb(b)}{n:8}")
    print(f"{'store total':32}{mb(r['store_total'])}")
    print(f"{'database':32}{mb(r['db_bytes'])}")
    print("counts", r["counts"])
    print("largest tables", [(t, round(s / 1e6, 1)) for t, s in r["tables"]])


if __name__ == "__main__":
    main()
