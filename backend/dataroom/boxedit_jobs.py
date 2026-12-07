"""Job kind block_map (package S): a version's block map for the box editor, made once and kept.

Queued by block_map_queue (migration 052) when the box editor first opens a version whose map is not stored
yet; the editor computes the pages it needs meanwhile (boxedit.make_maps). The map is sealed in the store
(wrapped key in front, as drawings) and a pdf_block_map row says it exists for this engine. A job for an
engine other than the one this worker runs (code or font library changed since it was queued) is done
without work: the editor queues the current one.

Its own pool, "boxedit": 0 workers when idle, at most 1, grown with the queue. Measured on the dev server
(docs/DECISIONS.md, "Box edit engine"): a page's map is milliseconds; the font library loads once a process.
"""
from __future__ import annotations

import json
import time

from . import worker
from .jobs import Pool

POOL = "boxedit"


def run_block_map(c, ctx: worker.Context, job: worker.Job) -> None:
    from . import boxedit, pdfblocks, pdffonts       # heavy imports in the job, not in every worker's start
    from .crypto import decrypt_bytes
    version = int(job.payload["version"])
    want = str(job.payload.get("engine") or "")
    lib = pdffonts.library()
    engine = boxedit.engine_key(lib)
    if want != engine:
        return
    if c.execute("select 1 from pdf_block_map where file_id = %s and version = %s and engine = %s",
                 (job.file_id, version, engine)).fetchone():
        return
    row = c.execute("select storage_key, wrapped_key, aad from file_version where file_id = %s and version = %s",
                    (job.file_id, version)).fetchone()
    if row is None:
        raise worker.Fail("the version is gone")
    t0 = time.perf_counter()
    pdf = decrypt_bytes(ctx.store.get(row[0]), ctx.master, bytes(row[1]), row[2])
    maps = pdfblocks.document_map(pdf, None, lib)
    took = time.perf_counter() - t0
    blocks = sum(len(m["blocks"]) for m in maps)
    skipped: dict[str, int] = {}
    for m in maps:
        for k, n in m.get("skipped", {}).items():
            skipped[k] = skipped.get(k, 0) + n
    key = boxedit.map_key(job.file_id, version, engine)
    boxedit._seal(ctx.store, ctx.master, key, json.dumps({"engine": engine, "pages": maps}, separators=(",", ":")).encode())
    report = {"seconds": round(took, 3), "per_page_ms": round(1000 * took / max(1, len(maps)), 1), "skipped": skipped}
    c.execute("""insert into pdf_block_map (file_id, version, engine, storage_key, pages, blocks, report)
                 values (%s, %s, %s, %s, %s, %s, %s::jsonb) on conflict do nothing""",
              (job.file_id, version, engine, key, len(maps), blocks, json.dumps(report)))


worker.register_kind("block_map", run_block_map, POOL, new_pool=Pool((), 0, 1, 600, scale=True), lease="10 minutes")
