"""Job kinds of the rendition builder (Package F), registered through the seam (worker.register_kind):

    build_rendition  payload {"rendition": id}: build that rendition's cache entry (queued by rendition_blob,
                     rendition_parts and rendition_ensure, at 10 when someone waits);
                     payload {"state": id}: a branch draft a person made (044's trigger, priority 20).
    rebase_branch    payload {"branch": id, "version": v}: follow main (044's triggers, priority 100, the
                     spare's, so a rebase never starves an open).
    rendition_copy   payload {"copy": id, "from": "main" | "source": id}: a marked copy of a rendition,
                     carried from main's spare or a person's copy, or marked from nothing. Marks pool.

The heavy module is imported only when a job runs.
"""
from __future__ import annotations

from . import worker
from .jobs import Pool


def _build(c, ctx, job):
    from . import renditions
    try:
        if job.payload.get("state"):
            renditions.build_state(c, ctx, str(job.payload["state"]))
        else:
            renditions.build(c, ctx, str(job.payload["rendition"]))
    except renditions.Fail as e:
        raise worker.Fail(str(e)) from e


def _rebase(c, ctx, job):
    from . import renditions
    try:
        v = job.payload.get("version")
        renditions.rebase(c, ctx, str(job.payload["branch"]), int(v) if v is not None else None)
    except renditions.Fail as e:
        raise worker.Fail(str(e)) from e


def _copy(c, ctx, job):
    from . import renditions
    try:
        renditions.copy(c, ctx, job)
    except renditions.Fail as e:
        raise worker.Fail(str(e)) from e


def _build_failed(c, job, message):
    rid = job.payload.get("rendition")
    if rid:
        c.execute("""update rendition set status = 'failed', verify_report = coalesce(verify_report, '{}'::jsonb) || jsonb_build_object('clean', false, 'reason', %s::text)
                     where id = %s and blob_key is null""", (message[:500], rid))


def _copy_failed(c, job, message):
    c.execute("update marked_copy set status = 'failed' where id = %s and status in ('queued', 'building')", (job.payload.get("copy"),))


# One permanent worker, so a reader who waits on a build never waits for a process to start; a second while
# the queue is long. 400 MB cap: measured peak in docs/DECISIONS.md ("Rendition builder and cache").
POOL = Pool((), 1, 2, 400, scale=True)
worker.register_kind("build_rendition", _build, pool="renditions", new_pool=POOL, lease="10 minutes", on_failed=_build_failed)
worker.register_kind("rebase_branch", _rebase, pool="renditions", lease="10 minutes")
worker.register_kind("rendition_copy", _copy, pool="marks", lease="10 minutes", on_failed=_copy_failed)
