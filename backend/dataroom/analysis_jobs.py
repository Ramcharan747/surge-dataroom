"""Job kind `analyse` (Package Y): one version's one-time analysis (dataroom/analysis.py).

Queued by migration 046 when a version's scan passes (normal priority, 100) and when the product's OCR adds
pages to its text source; by analysis.request(); and by `python -m dataroom.analysis backfill` (backfill
priority, 200) after ANALYSER changes. Its own pool, so it never waits behind marked copies or holds up a
page someone is waiting for: no permanent worker (one starts when there is work and the memory budget has
room, and leaves after a minute idle), at most one, capped at MEM_MB.

MEM_MB is the measured peak of one worker analysing the largest demo file, plus headroom (docs/DECISIONS.md,
"One-time document analysis"). It is kept small on purpose: with VDR_RAM_BUDGET 3072 MB the permanent
pools and two marks workers leave 432 MB, and an analysis worker must fit in what is left.
"""
from __future__ import annotations

from . import worker
from .jobs import Pool

MEM_MB = 384


def run(c, ctx, job):
    from . import analysis          # loaded only when a job runs
    analysis.analyse_version(c, ctx.store, ctx.master, job.file_id, int(job.payload["version"]),
                             renew=lambda: c.execute("update job set locked_at = now() where id = %s", (job.id,)))


worker.register_kind("analyse", run, pool="analysis", new_pool=Pool((), 0, 1, MEM_MB, scale=True), lease="10 minutes")
