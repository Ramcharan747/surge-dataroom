"""Where encrypted blobs are kept. One small interface so the local folder used on the dev
server can be swapped for an S3-compatible store on Surge's server without touching callers.
Everything handed to a store is already encrypted.

Two stores, one interface (put, put_path, open, get, exists, delete, delete_prefix, size):

- LocalStore: a folder on the server's own disk.
- S3Store: originals and other lasting blobs in an S3-compatible bucket (Backblaze B2, Wasabi,
  Cloudflare R2, Hetzner or Contabo object storage, MinIO), with the local disk as a hot cache
  in front of it. Caches that are rebuilt on demand (marked copies, cards, upload parts) never go
  to the bucket: they stay on the local disk only (LOCAL_ONLY). The bucket only ever holds
  ciphertext; the keys stay on the server.

from_env() picks the store from the environment (VDR_STORE=local, the default, or s3). See
docs/CAPACITY.md for the settings and how to move an existing store across (dataroom/storemove.py).
"""
from __future__ import annotations

import base64
import hashlib
import os
import shutil
import tempfile
import threading
import time
from pathlib import Path

# Kept on the local disk only, never sent to the bucket: rebuilt on demand (marked copies and their page
# rail pictures, grid cards), in flight (upload parts, removed once the upload is checked) or kept for
# pre-13 Nov visits only (served).
LOCAL_ONLY = ("copies/", "thumbs/", "uploads/", "served/", "compare/")


def _check_key(key: str) -> str:
    if not key or key.startswith("/") or "\\" in key or "\x00" in key or any(p in ("", ".", "..") for p in key.rstrip("/").split("/")):
        raise ValueError("key escapes the store")
    return key


class LocalStore:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        p = (self.root / key).resolve()
        if self.root.resolve() not in p.parents:
            raise ValueError("key escapes the store")
        return p

    def put(self, key: str, data: bytes) -> None:
        p = self._path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + f".{os.getpid()}.{threading.get_ident()}.part")
        tmp.write_bytes(data)
        os.replace(tmp, p)                      # never leave a half-written file behind

    def put_path(self, key: str, src: str | Path) -> None:
        """Move an already-encrypted file into the store (large blobs never pass through memory)."""
        p = self._path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + f".{os.getpid()}.{threading.get_ident()}.part")
        shutil.copyfile(src, tmp)
        os.replace(tmp, p)

    def open(self, key: str):
        return self._path(key).open("rb")

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)

    def delete_prefix(self, prefix: str) -> None:
        p = self._path(prefix)
        if p.is_dir():
            shutil.rmtree(p, ignore_errors=True)

    def get(self, key: str) -> bytes:
        return self._path(key).read_bytes()

    def exists(self, key: str) -> bool:
        return self._path(key).exists()

    def size(self, prefix: str) -> int:
        p = self._path(prefix)
        return sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) if p.exists() else 0

    def keys(self, prefix: str = ""):
        """Every key under `prefix` (files only, half-written ones left out)."""
        base = self._path(prefix) if prefix else self.root
        if not base.exists():
            return
        for f in base.rglob("*"):
            if f.is_file() and not f.name.endswith(".part"):
                k = str(f.relative_to(self.root))
                if not k.startswith(".s3cache/"):            # S3Store's hot cache, not blobs of this store
                    yield k


class HotCache:
    """The local disk in front of the bucket: whole blobs, newest kept, at most `cap` bytes.

    A read touches the file's time (at most once every TOUCH seconds), and a sweep drops the least
    recently read files until the folder is under the cap. Several processes share the folder: files
    are written under a temporary name and renamed into place, and a file deleted while another
    process reads it stays readable to that process (POSIX)."""
    TOUCH = 600
    SWEEP_EVERY = 60
    FRESH = 30                                  # a blob added this recently is never swept: its reader is about to open it

    def __init__(self, root: Path, cap: int):
        self.root, self.cap = root, cap
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._last_sweep = 0.0
        self._added = 0

    def path(self, key: str) -> Path:
        return self.root / _check_key(key)

    def hit(self, key: str) -> Path | None:
        p = self.path(key)
        try:
            st = p.stat()
        except OSError:
            return None
        if time.time() - st.st_mtime > self.TOUCH:
            try:
                os.utime(p)
            except OSError:
                pass
        return p

    def add_bytes(self, key: str, data: bytes) -> Path:
        p = self.path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=p.parent, suffix=".part")
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, p)
        self._grew(len(data))
        return p

    def add_file(self, key: str, src: str | Path, move: bool = False) -> Path:
        p = self.path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=p.parent, suffix=".part")
        os.close(fd)
        if move:
            shutil.move(str(src), tmp)
        else:
            shutil.copyfile(src, tmp)
        os.replace(tmp, p)
        self._grew(p.stat().st_size)
        return p

    def drop(self, key: str) -> None:
        self.path(key).unlink(missing_ok=True)

    def drop_prefix(self, prefix: str) -> None:
        p = self.path(prefix)
        if p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
        else:
            p.unlink(missing_ok=True)

    def _grew(self, n: int) -> None:
        with self._lock:
            self._added += n
            due = self._added > self.cap // 20 or time.time() - self._last_sweep > self.SWEEP_EVERY
        if due:
            self.sweep()

    def usage(self) -> int:
        return sum(f.stat().st_size for f in self.root.rglob("*") if f.is_file())

    def sweep(self) -> int:
        """Drop the least recently read blobs until under the cap. Returns bytes dropped."""
        with self._lock:
            self._last_sweep, self._added = time.time(), 0
        files = []
        for f in self.root.rglob("*"):
            try:
                if f.is_file():
                    st = f.stat()
                    if f.name.endswith(".part"):
                        if time.time() - st.st_mtime > 3600:          # left by a process that stopped mid-write
                            f.unlink(missing_ok=True)
                        continue
                    files.append((st.st_mtime, st.st_size, f))
                    if time.time() - st.st_mtime < self.FRESH:
                        files[-1] = (float("inf"), st.st_size, f)        # counted, never dropped
            except OSError:
                continue
        total, dropped = sum(s for _, s, _ in files), 0
        for when, size, f in sorted(files):
            if total <= self.cap or when == float("inf"):
                break
            f.unlink(missing_ok=True)
            total -= size
            dropped += size
        return dropped


class S3Store:
    """Lasting blobs in an S3-compatible bucket, read through a local hot cache.

    - put / put_path write the bucket first (with Content-MD5, so the provider checks what arrived, and
      the blob's SHA-256 in its metadata), then the cache. A put returns only once the bucket has it,
      so a database row naming the key is never committed ahead of the blob.
    - get / open serve the cache; a miss downloads the whole blob once, checks its SHA-256 against
      the metadata, and keeps it in the cache.
    - Keys under LOCAL_ONLY never reach the bucket: they live in `local` (a LocalStore) only.
    """

    def __init__(self, bucket: str, local: LocalStore, cache: HotCache, *, endpoint: str | None = None,
                 region: str | None = None, key_id: str | None = None, secret: str | None = None,
                 prefix: str = "", client=None):
        self.bucket, self.local, self.cache = bucket, local, cache
        self.prefix = prefix.strip("/") + "/" if prefix.strip("/") else ""
        self._transfer = None                   # boto3's multipart settings (a real client only)
        if client is None:
            import boto3
            from botocore.config import Config
            cfg = Config(region_name=region or "us-east-1", signature_version="s3v4",
                         retries={"max_attempts": 5, "mode": "standard"}, connect_timeout=5, read_timeout=60,
                         max_pool_connections=32, s3={"addressing_style": "path"},
                         # B2, R2, Wasabi and MinIO differ on the newer flexible checksums; Content-MD5 and our own
                         # SHA-256 are checked instead, which every S3-compatible provider supports.
                         request_checksum_calculation="when_required", response_checksum_validation="when_required")
            client = boto3.client("s3", endpoint_url=endpoint, aws_access_key_id=key_id, aws_secret_access_key=secret, config=cfg)
            from boto3.s3.transfer import TransferConfig
            self._transfer = TransferConfig(multipart_threshold=64 * 1024 * 1024, multipart_chunksize=64 * 1024 * 1024, max_concurrency=4)
        self.s3 = client

    # ---- which side a key lives on
    @staticmethod
    def local_only(key: str) -> bool:
        return key.startswith(LOCAL_ONLY)

    def _obj(self, key: str) -> str:
        return self.prefix + _check_key(key)

    # ---- writes
    def put(self, key: str, data: bytes) -> None:
        if self.local_only(key):
            return self.local.put(key, data)
        self._upload_bytes(key, data)
        self.cache.add_bytes(key, data)

    def put_path(self, key: str, src: str | Path) -> None:
        if self.local_only(key):
            return self.local.put_path(key, src)
        self._upload_file(key, Path(src))
        self.cache.add_file(key, src)

    def _upload_bytes(self, key: str, data: bytes) -> None:
        md5 = base64.b64encode(hashlib.md5(data, usedforsecurity=False).digest()).decode()
        self.s3.put_object(Bucket=self.bucket, Key=self._obj(key), Body=data, ContentMD5=md5,
                           ContentType="application/octet-stream", Metadata={"sha256": hashlib.sha256(data).hexdigest()})

    def _upload_file(self, key: str, src: Path) -> None:
        sha, md5 = hashlib.sha256(), hashlib.md5(usedforsecurity=False)
        with src.open("rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                sha.update(chunk)
                md5.update(chunk)
        size = src.stat().st_size
        if size <= 64 * 1024 * 1024:
            with src.open("rb") as f:
                self.s3.put_object(Bucket=self.bucket, Key=self._obj(key), Body=f, ContentLength=size,
                                   ContentMD5=base64.b64encode(md5.digest()).decode(), ContentType="application/octet-stream",
                                   Metadata={"sha256": sha.hexdigest()})
            return
        # Large blobs go up in parts (each part's MD5 checked by the provider); the whole is checked by size
        # and by our SHA-256 on the way back down.
        self.s3.upload_file(str(src), self.bucket, self._obj(key),
                            ExtraArgs={"ContentType": "application/octet-stream", "Metadata": {"sha256": sha.hexdigest()}},
                            Config=self._transfer)

    # ---- reads
    def _fetch(self, key: str) -> Path:
        """The blob in the cache, downloaded on a miss and checked against its SHA-256."""
        hit = self.cache.hit(key)
        if hit is not None:
            return hit
        try:
            r = self.s3.get_object(Bucket=self.bucket, Key=self._obj(key))
        except self.s3.exceptions.NoSuchKey:
            raise FileNotFoundError(key) from None
        except Exception as e:  # noqa: BLE001 - a 404 from a provider that does not raise NoSuchKey
            if _status(e) == 404:
                raise FileNotFoundError(key) from None
            raise
        want = (r.get("Metadata") or {}).get("sha256")
        sha = hashlib.sha256()
        fd, tmp = tempfile.mkstemp(dir=self.cache.root, suffix=".part")
        try:
            with os.fdopen(fd, "wb") as out:
                for chunk in r["Body"].iter_chunks(1 << 20):
                    sha.update(chunk)
                    out.write(chunk)
            if want and sha.hexdigest() != want:
                raise IOError(f"{key}: the bucket returned bytes that do not match their SHA-256")
            return self.cache.add_file(key, tmp, move=True)
        finally:
            Path(tmp).unlink(missing_ok=True)

    def get(self, key: str) -> bytes:
        if self.local_only(key):
            return self.local.get(key)
        with self.open(key) as f:
            return f.read()

    def open(self, key: str):
        if self.local_only(key):
            return self.local.open(key)
        for _ in range(3):
            try:
                return self._fetch(key).open("rb")       # once open, a sweep in another process cannot take it from us
            except FileNotFoundError:
                if not self.exists(key):
                    raise
        return self._fetch(key).open("rb")

    def exists(self, key: str) -> bool:
        if self.local_only(key):
            return self.local.exists(key)
        if self.cache.hit(key) is not None:
            return True
        try:
            self.s3.head_object(Bucket=self.bucket, Key=self._obj(key))
            return True
        except Exception as e:  # noqa: BLE001
            if _status(e) == 404:
                return False
            raise

    def head(self, key: str) -> dict | None:
        """Size and SHA-256 the bucket holds for a key (the migration tool's check), or None."""
        try:
            r = self.s3.head_object(Bucket=self.bucket, Key=self._obj(key))
        except Exception as e:  # noqa: BLE001
            if _status(e) == 404:
                return None
            raise
        return {"size": r["ContentLength"], "sha256": (r.get("Metadata") or {}).get("sha256")}

    # ---- deletes and listing
    def delete(self, key: str) -> None:
        if self.local_only(key):
            return self.local.delete(key)
        self.s3.delete_object(Bucket=self.bucket, Key=self._obj(key))
        self.cache.drop(key)

    def delete_prefix(self, prefix: str) -> None:
        if self.local_only(prefix):
            return self.local.delete_prefix(prefix)
        p = prefix.rstrip("/") + "/"
        batch = [{"Key": self._obj(k)} for k in self.keys(p)]
        for i in range(0, len(batch), 1000):
            self.s3.delete_objects(Bucket=self.bucket, Delete={"Objects": batch[i:i + 1000], "Quiet": True})
        self.cache.drop_prefix(prefix.rstrip("/"))

    def keys(self, prefix: str = ""):
        if prefix and self.local_only(prefix):
            yield from self.local.keys(prefix)
            return
        token = None
        while True:
            kw = {"Bucket": self.bucket, "Prefix": self.prefix + prefix}
            if token:
                kw["ContinuationToken"] = token
            r = self.s3.list_objects_v2(**kw)
            for o in r.get("Contents", []):
                yield o["Key"][len(self.prefix):]
            if not r.get("IsTruncated"):
                break
            token = r.get("NextContinuationToken")
        if not prefix:
            yield from self.local.keys()

    def size(self, prefix: str) -> int:
        if self.local_only(prefix):
            return self.local.size(prefix)
        total, token = 0, None
        while True:
            kw = {"Bucket": self.bucket, "Prefix": self.prefix + prefix.rstrip("/") + "/"}
            if token:
                kw["ContinuationToken"] = token
            r = self.s3.list_objects_v2(**kw)
            total += sum(o["Size"] for o in r.get("Contents", []))
            if not r.get("IsTruncated"):
                return total
            token = r.get("NextContinuationToken")


def _status(e: Exception) -> int | None:
    try:
        return int(e.response["ResponseMetadata"]["HTTPStatusCode"])      # botocore ClientError
    except (AttributeError, KeyError, TypeError, ValueError):
        return None


def from_env(store_dir: str | None = None, env=None):
    """The store this server is set up for.

    VDR_STORE=local (default): LocalStore(VDR_STORE_DIR).
    VDR_STORE=s3: S3Store with VDR_S3_BUCKET, VDR_S3_ENDPOINT (the provider's S3 address), VDR_S3_REGION,
    VDR_S3_KEY_ID, VDR_S3_SECRET, optional VDR_S3_PREFIX; the hot cache in VDR_STORE_DIR/.s3cache capped at
    VDR_S3_CACHE_GB (default 20), and the local-only caches in VDR_STORE_DIR as before."""
    e = os.environ if env is None else env
    root = store_dir or e.get("VDR_STORE_DIR", "/srv/dataroom/var/store")
    local = LocalStore(root)
    if e.get("VDR_STORE", "local") != "s3":
        return local
    cache = HotCache(Path(root) / ".s3cache", int(float(e.get("VDR_S3_CACHE_GB", "20")) * 1024 ** 3))
    return S3Store(e["VDR_S3_BUCKET"], local, cache, endpoint=e.get("VDR_S3_ENDPOINT") or None, region=e.get("VDR_S3_REGION") or None,
                   key_id=e.get("VDR_S3_KEY_ID"), secret=e.get("VDR_S3_SECRET"), prefix=e.get("VDR_S3_PREFIX", ""))
