"""Move the store between the local disk and an S3-compatible bucket, and back, with checksums.

    python -m dataroom.storemove to-s3   [--dry-run] [--verify] [--drop-local]
    python -m dataroom.storemove to-local [--dry-run]
    python -m dataroom.storemove verify

Run as the dataroom user with the app's .env loaded and the VDR_S3_* settings filled in (VDR_STORE may
still say local: the tool talks to both sides itself). Nothing is decrypted: blobs are copied as the
ciphertext they are.

to-s3     every blob under VDR_STORE_DIR that belongs in the bucket (not storage.LOCAL_ONLY: marked copies,
          cards and upload parts stay local) is uploaded with its SHA-256, unless the bucket already has
          the same size and SHA-256. Each upload is checked back with a HEAD (size and SHA-256), and with
          --verify by downloading it again and hashing it. --drop-local then removes the local file;
          without it the local copy stays and becomes the hot cache's first fill (moved under .s3cache).
to-local  every object in the bucket (under VDR_S3_PREFIX) is downloaded into VDR_STORE_DIR, checked
          against its SHA-256, unless an identical file is already there. The bucket is left as it is.
verify    both sides are listed and compared by size and SHA-256; prints what is missing or differs.

Safe to stop and run again: a blob already moved and checked is skipped. A log of every blob, its size
and SHA-256 is written to VDR_STORE_DIR/../storemove-<time>.jsonl.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from pathlib import Path

from . import storage


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _bucket(env=None) -> storage.S3Store:
    e = dict(os.environ if env is None else env)
    e["VDR_STORE"] = "s3"
    st = storage.from_env(env=e)
    assert isinstance(st, storage.S3Store)
    return st


class Log:
    def __init__(self, root: Path, what: str):
        self.path = root.parent / f"storemove-{what}-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"
        self.f = self.path.open("a")

    def __call__(self, **row) -> None:
        self.f.write(json.dumps(row) + "\n")
        self.f.flush()


def to_s3(s3: storage.S3Store, dry: bool = False, verify: bool = False, drop_local: bool = False, out=print) -> dict:
    root = s3.local.root
    log = Log(root, "to-s3") if not dry else None
    n = {"uploaded": 0, "skipped": 0, "local_only": 0, "bytes": 0, "failed": 0}
    for key in list(s3.local.keys()):
        if s3.local_only(key):
            n["local_only"] += 1
            continue
        p = root / key
        size, sha = p.stat().st_size, sha256_file(p)
        have = s3.head(key)
        if have and have["size"] == size and have["sha256"] == sha:
            n["skipped"] += 1
            status = "same"
        elif dry:
            n["uploaded"] += 1
            n["bytes"] += size
            status = "would upload"
        else:
            s3._upload_file(key, p)
            got = s3.head(key)
            ok = bool(got) and got["size"] == size and got["sha256"] == sha
            if ok and verify:
                body = s3.s3.get_object(Bucket=s3.bucket, Key=s3._obj(key))["Body"].read()
                ok = hashlib.sha256(body).hexdigest() == sha
            if not ok:
                n["failed"] += 1
                status = "FAILED"
            else:
                n["uploaded"] += 1
                n["bytes"] += size
                status = "uploaded"
        if log:
            log(key=key, size=size, sha256=sha, status=status)
        if status in ("uploaded", "same") and not dry:
            if drop_local:
                p.unlink()
            else:
                s3.cache.add_file(key, p, move=True)          # the local copy becomes the hot cache's first fill
    if log:
        out(f"log: {log.path}")
    return n


def to_local(s3: storage.S3Store, dry: bool = False, out=print) -> dict:
    root = s3.local.root
    log = Log(root, "to-local") if not dry else None
    n = {"downloaded": 0, "skipped": 0, "bytes": 0, "failed": 0}
    for key in list(s3.keys()):
        if s3.local_only(key):
            continue
        head = s3.head(key)
        if head is None:
            continue
        dst = root / storage._check_key(key)
        if dst.exists() and dst.stat().st_size == head["size"] and (head["sha256"] is None or sha256_file(dst) == head["sha256"]):
            n["skipped"] += 1
            status = "same"
        elif dry:
            n["downloaded"] += 1
            n["bytes"] += head["size"]
            status = "would download"
        else:
            body = s3.s3.get_object(Bucket=s3.bucket, Key=s3._obj(key))["Body"].read()
            if len(body) != head["size"] or (head["sha256"] and hashlib.sha256(body).hexdigest() != head["sha256"]):
                n["failed"] += 1
                status = "FAILED"
            else:
                s3.local.put(key, body)
                n["downloaded"] += 1
                n["bytes"] += len(body)
                status = "downloaded"
        if log:
            log(key=key, size=head["size"], sha256=head["sha256"], status=status)
    if log:
        out(f"log: {log.path}")
    return n


def verify(s3: storage.S3Store, out=print) -> dict:
    """Every lasting blob on either side, compared by size and SHA-256 (the local side counts the hot cache too)."""
    root = s3.local.root
    local = {k: root / k for k in s3.local.keys() if not s3.local_only(k)}
    cache_root = s3.cache.root
    for f in cache_root.rglob("*"):
        if f.is_file() and not f.name.endswith(".part"):
            local.setdefault(str(f.relative_to(cache_root)), f)
    remote = {k for k in s3.keys() if not s3.local_only(k)}
    n = {"same": 0, "only_local": 0, "only_bucket": 0, "differ": 0}
    for k, p in sorted(local.items()):
        if k not in remote:
            n["only_local"] += 1
            out(f"only local: {k}")
            continue
        h = s3.head(k)
        if h["size"] == p.stat().st_size and h["sha256"] == sha256_file(p):
            n["same"] += 1
        else:
            n["differ"] += 1
            out(f"DIFFERS: {k}")
    for k in sorted(remote - set(local)):
        n["only_bucket"] += 1
    return n


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m dataroom.storemove", description=__doc__.split("\n\n")[0])
    ap.add_argument("what", choices=("to-s3", "to-local", "verify"))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--verify", action="store_true", help="to-s3: download every upload again and hash it")
    ap.add_argument("--drop-local", action="store_true", help="to-s3: remove each local file once the bucket has it")
    a = ap.parse_args(argv)
    for need in ("VDR_S3_BUCKET", "VDR_S3_KEY_ID", "VDR_S3_SECRET"):
        if not os.environ.get(need):
            print(f"{need} is not set. Load the app's .env first.", file=sys.stderr)
            return 2
    s3 = _bucket()
    t = time.perf_counter()
    if a.what == "to-s3":
        r = to_s3(s3, a.dry_run, a.verify, a.drop_local)
    elif a.what == "to-local":
        r = to_local(s3, a.dry_run)
    else:
        r = verify(s3)
    print(json.dumps({**r, "seconds": round(time.perf_counter() - t, 1)}))
    return 1 if r.get("failed") or r.get("differ") else 0


if __name__ == "__main__":
    sys.exit(main())
