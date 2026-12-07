"""Job kind make_delta (package X): an Office edit stored whole becomes the changed parts against its
version's original, once a rebuild from them is proved to have identical parts (ozdelta.py).

Queued by office_delta_queue (migration 047), which ozdelta.stash calls at save, at backfill priority:
the person never waits for it, and until it has run the edit is read whole. Idempotent: a job that runs
again after a crash finds the row decided and only finishes deleting the whole file if a delta was kept.

Pool "deltas": no permanent worker, one at most. Memory per worker is the measured peak for the largest
upload (docs/DECISIONS.md, "Office deltas")."""
from __future__ import annotations

import json

from psycopg.types.json import Jsonb

from . import worker
from .jobs import Pool

MEM_MB = 900


def make_delta(c, ctx: worker.Context, job: worker.Job) -> None:
    from . import ozdelta
    from .crypto import decrypt_bytes
    layer = job.payload.get("layer")
    if not layer:
        raise worker.Fail("no layer named")
    cur = c.execute("""select d.status, d.kind, d.whole_key, d.whole_bytes, l.file_id, l.base_version,
                              o.storage_key as orig_key, o.wrapped_key as orig_wrapped, o.aad as orig_aad
                       from office_delta d join file_layer l on l.id = d.layer_id
                       left join file_original o on o.file_id = l.file_id and o.version = l.base_version
                       where d.layer_id = %s""", (layer,))
    r = ozdelta._row(cur)
    if r is None:
        return                                    # its version was removed meanwhile; nothing to keep
    store = ctx.store
    if r["status"] == "delta":
        store.delete(r["whole_key"])              # a run that stopped between keeping the delta and deleting
        return
    if r["status"] == "whole":
        return

    def whole(reason: str, stats: dict | None = None) -> None:
        c.execute("""update office_delta set status = 'whole', stored_bytes = whole_bytes, report = %s, done_at = now()
                     where layer_id = %s and status = 'pending'""", (Jsonb({"reason": reason, **(stats or {})}), layer))

    if r["whole_bytes"] < ozdelta.MIN_BYTES:
        whole(f"under {ozdelta.MIN_BYTES} bytes")
        return
    if r["orig_key"] is None:
        whole("the version has no original kept")
        return
    saved = ozdelta.unseal(store.get(r["whole_key"]), ctx.master, r["whole_key"])
    original = decrypt_bytes(store.get(r["orig_key"]), ctx.master, bytes(r["orig_wrapped"]), r["orig_aad"])
    out = ozdelta.decide([original], saved)
    del original
    if out.form != "delta":
        whole(out.reason or "kept whole", out.stats)
        return
    key = ozdelta.delta_key(str(r["file_id"]), str(layer))
    sealed = ozdelta.seal(ctx.master, key, out.delta)
    store.put(key, sealed)
    if store.get(key) != sealed:                  # what is on disk is what was proved, before the whole file goes
        store.delete(key)
        whole("the delta did not read back from the store")
        return
    kept = c.execute("""update office_delta set status = 'delta', delta_key = %s, stored_bytes = %s, report = %s, done_at = now()
                        where layer_id = %s and status = 'pending' returning 1""",
                     (key, len(sealed), Jsonb(json.loads(json.dumps(out.stats))), layer)).fetchone()
    if kept:
        store.delete(r["whole_key"])


worker.register_kind("make_delta", make_delta, pool="deltas", new_pool=Pool((), 0, 1, MEM_MB, scale=True), lease="10 minutes")
