"""Office edits stored as the changed zip parts against an immutable base (plan section 3.1, package X).

An Office file (docx, xlsx, pptx, the ODF kinds) is a zip of parts. Collabora sends back a whole file on
every save, and LibreOffice rewrites most parts on save, but pictures and embedded objects come back with
the same bytes (often under a new name). So an edit is kept as:

    the parts of the saved file, in its order, each taken either from the base (by name, or by content
    when LibreOffice renamed it) or from the delta, which carries only the parts the base does not have.

    make(base, saved)   -> a delta (bytes), or None with the reason to keep the whole file
    apply(base, delta)  -> the rebuilt file
    prove(saved, rebuilt) -> raises NotProved unless every part is identical (names, order, bytes) and
                             every part the saved file stored uncompressed is stored uncompressed again

Rebuilding never inflates or deflates anything: every part's compressed bytes are copied as they are,
from the base or from the delta (Phase 0 M3: 19 to 36 ms at 5 MB and 0.65 s at 100 MB this way, against
189 ms and 3.86 s for a rezip). So the rebuilt file is not byte-identical to the saved one (zip headers,
times of no meaning), but every part is, which is what an Office reader reads.

make, apply, prove and decide are pure (no database, no store, no keys). The last section stores an edit
(`stash`, at save) and reads it back (`layer_file`, when the editor opens); ozdelta_jobs.py runs the
make_delta job that turns a stored whole file into a proved delta (docs/DECISIONS.md, "Office deltas").

Anything this module does not understand is kept whole, never guessed at: not a zip (the old binary
formats .doc, .xls, .ppt are compound files, not zips; also RTF, CSV, text), an encrypted part, zip64,
duplicate or NUL-carrying names, more parts or more inflated bytes than the limits below, a part
whose stored CRC is wrong, or a rebuilt file that fails the proof.
"""
from __future__ import annotations

import hashlib
import json
import struct
import time
import zipfile
import zlib
from dataclasses import dataclass, field
from io import BytesIO

FORMAT = 1
MANIFEST = "ozdelta.json"

# Kept whole below this size: the saving is at most this much per edit, and a whole file needs no rebuild
# when the editor opens. Measured and argued in docs/DECISIONS.md ("Office deltas").
MIN_BYTES = 1 << 20
# Kept whole when the delta is more than this share of the saved file (plan section 3.1's 70%).
KEEP_RATIO = 0.7
# What a zip may claim before it is kept whole instead of read (a zip bomb, or a broken file).
MAX_PARTS = 20000
MAX_INFLATED = 2 << 30

_LOCAL = struct.Struct("<IHHHHHIIIHH")           # local file header, 30 bytes
_CENTRAL = struct.Struct("<IHHHHHHIIIHHHHHII")   # central directory header, 46 bytes
_END = struct.Struct("<IHHHHIIH")                # end of central directory, 22 bytes
_LOCAL_SIG, _CENTRAL_SIG, _END_SIG = 0x04034B50, 0x02014B50, 0x06054B50
_U32 = 0xFFFFFFFF
_KEEP_FLAGS = 0x0806                             # utf-8 names (bit 11) and the deflate level bits; no data descriptor
STORED = zipfile.ZIP_STORED


class NotZip(Exception):
    """The file cannot be stored as parts; keep it whole. The message says why."""


class NotProved(Exception):
    """The rebuilt file's parts are not the saved file's parts."""


@dataclass(frozen=True)
class Part:
    name: bytes          # the raw name bytes, as in the central directory
    flags: int
    method: int
    time: int
    date: int
    crc: int
    csize: int
    usize: int
    offset: int          # of the local header, from the start of the file
    create: int          # "version made by" (system << 8 | version)
    extract: int
    iattr: int
    eattr: int


@dataclass
class Zip:
    data: memoryview
    parts: list[Part]
    comment: bytes
    by_name: dict[bytes, int] = field(default_factory=dict)

    def raw(self, i: int) -> memoryview:
        """Part i's compressed bytes, as stored."""
        p = self.parts[i]
        head = bytes(self.data[p.offset:p.offset + 30])
        if len(head) < 30:
            raise NotZip("a part's header is cut off")
        sig, _, _, _, _, _, _, _, _, n, m = _LOCAL.unpack(head)
        if sig != _LOCAL_SIG or bytes(self.data[p.offset + 30:p.offset + 30 + n]) != p.name:
            raise NotZip("a part's local header does not match the directory")
        start = p.offset + 30 + n + m
        if start + p.csize > len(self.data):
            raise NotZip("a part runs past the end of the file")
        return self.data[start:start + p.csize]


def _dos(dt: tuple) -> tuple[int, int]:
    y, mo, d, h, mi, s = dt
    return (h << 11) | (mi << 5) | (s // 2), ((y - 1980) << 9) | (mo << 5) | d


def read(data: bytes | memoryview) -> Zip:
    """The parts of a zip, from its central directory, checked against the limits. Raises NotZip.
    Read here rather than by zipfile so a 100 MB file is not copied to be read (zipfile is the second,
    independent reader in prove())."""
    mv = memoryview(data)
    size = len(mv)
    if bytes(mv[:4]) != b"PK\x03\x04":
        raise NotZip("not a zip (an old binary format such as .doc, .xls or .ppt, or not an Office file)")
    tail = bytes(mv[max(0, size - 65557):])
    e = tail.rfind(b"PK\x05\x06")
    if e < 0 or len(tail) - e < 22:
        raise NotZip("the zip has no end record")
    sig, disk, cd_disk, n_here, n, cd_size, cd_off, clen = _END.unpack(tail[e:e + 22])
    end_at = size - len(tail) + e
    if e + 22 + clen != len(tail):
        raise NotZip("data after the zip's end record")
    if disk or cd_disk or n_here != n or n == 0xFFFF or cd_off == _U32 or cd_size == _U32 \
            or (e >= 20 and tail[e - 20:e - 16] == b"PK\x06\x07"):
        raise NotZip("zip64 or a split zip")
    if cd_off + cd_size != end_at:
        raise NotZip("the central directory is not where the end record says")
    if n > MAX_PARTS:
        raise NotZip(f"more than {MAX_PARTS} parts")
    parts, total, pos = [], 0, cd_off
    for _ in range(n):
        head = bytes(mv[pos:pos + 46])
        if len(head) < 46:
            raise NotZip("the central directory is cut off")
        (sig, create, extract, flags, method, t, d, crc, csize, usize, ln, lx, lc, dsk, iattr, eattr, off) = _CENTRAL.unpack(head)
        if sig != _CENTRAL_SIG or dsk:
            raise NotZip("a bad central directory entry")
        name = bytes(mv[pos + 46:pos + 46 + ln])
        extra = bytes(mv[pos + 46 + ln:pos + 46 + ln + lx])
        pos += 46 + ln + lx + lc
        if pos > end_at:
            raise NotZip("the central directory runs past its end")
        if flags & 0x1:
            raise NotZip("an encrypted part")
        if b"\0" in name:
            raise NotZip("a part name with a NUL in it")
        if flags & 0x800:
            try:
                name.decode("utf-8")
            except UnicodeDecodeError:
                raise NotZip("a part name that is not UTF-8") from None
        if _U32 in (csize, usize, off) or _has_zip64(extra):
            raise NotZip("zip64")
        if method not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise NotZip(f"compression method {method}")
        if off + 30 + csize > cd_off:
            raise NotZip("a part overlaps the central directory")
        total += usize
        parts.append(Part(name, flags, method, t, d, crc, csize, usize, off, create, extract, iattr, eattr))
    if pos != end_at:
        raise NotZip("the central directory has bytes left over")
    if total > MAX_INFLATED:
        raise NotZip("too many bytes once inflated")
    out = Zip(mv, parts, tail[e + 22:])
    for k, p in enumerate(parts):
        if p.name in out.by_name:
            raise NotZip("two parts with the same name")
        out.by_name[p.name] = k
    return out


def _has_zip64(extra: bytes) -> bool:
    k = 0
    while k + 4 <= len(extra):
        tag, size = struct.unpack("<HH", extra[k:k + 4])
        if tag == 0x0001:
            return True
        k += 4 + size
    return False


def digests(z: Zip) -> list[bytes]:
    """SHA-256 of each part's inflated bytes, streamed in bounded pieces. The size and CRC in the directory
    are checked on the way (a wrong one raises NotZip)."""
    out = []
    for i, p in enumerate(z.parts):
        raw = z.raw(i)
        h, crc, n = hashlib.sha256(), 0, 0
        if p.method == STORED:
            h.update(raw); crc = zlib.crc32(raw); n = len(raw)
        else:
            d = zlib.decompressobj(-15)
            for k in range(0, len(raw), 1 << 20):
                buf = raw[k:k + (1 << 20)]
                while buf:
                    chunk = d.decompress(buf, 1 << 24)
                    h.update(chunk); crc = zlib.crc32(chunk, crc); n += len(chunk)
                    if n > p.usize:
                        raise NotZip("a part inflates past its stated size")
                    buf = d.unconsumed_tail
            chunk = d.flush()
            h.update(chunk); crc = zlib.crc32(chunk, crc); n += len(chunk)
            if not d.eof:
                raise NotZip("a part's compressed data is cut off")
        if n != p.usize or (crc & _U32) != p.crc:
            raise NotZip("a part's size or CRC is wrong")
        out.append(h.digest())
    return out


# ------------------------------------------------------------------------------------------- writing
def _write(items: list[tuple[Part, memoryview | bytes, int, int]], comment: bytes) -> bytes:
    """A zip of (part as it should be named and dated, its compressed bytes, method, compressed size)."""
    out, central, pos = [], [], 0
    for p, data, method, csize in items:
        flags = p.flags & _KEEP_FLAGS
        out.append(_LOCAL.pack(_LOCAL_SIG, p.extract, flags, method, p.time, p.date, p.crc, csize, p.usize, len(p.name), 0))
        out.append(p.name)
        out.append(data)
        central.append(_CENTRAL.pack(_CENTRAL_SIG, p.create, p.extract, flags, method, p.time, p.date, p.crc, csize, p.usize,
                                     len(p.name), 0, 0, 0, p.iattr, p.eattr, pos) + p.name)
        pos += 30 + len(p.name) + csize
    if pos >= _U32 or len(items) >= 0xFFFF:
        raise NotZip("the rebuilt file would need zip64")
    cd = b"".join(central)
    out.append(cd)
    out.append(_END.pack(_END_SIG, 0, 0, len(items), len(items), len(cd), pos, len(comment)) + comment)
    return b"".join(out)


def _part_json(p: Part) -> list:
    return [p.name.hex(), p.flags, p.method, p.time, p.date, p.crc, p.usize, p.create, p.extract, p.iattr, p.eattr]


def _part_from(j: list) -> Part:
    name, flags, method, t, d, crc, usize, create, extract, iattr, eattr = j
    return Part(bytes.fromhex(name), flags, method, t, d, crc, 0, usize, 0, create, extract, iattr, eattr)


# ------------------------------------------------------------------------------------------- make, apply, prove
@dataclass
class Made:
    delta: bytes
    parts: int
    from_base: int        # same name, same bytes
    renamed: int          # same bytes as a base part under another name
    changed: int          # carried in the delta
    removed: int          # base parts the saved file does not have
    saved_digests: list[bytes]


def make(base: bytes | Zip, saved: bytes | Zip, base_digests: list[bytes] | None = None,
         saved_digests: list[bytes] | None = None) -> Made:
    """The delta that rebuilds `saved` from `base`. Raises NotZip when either cannot be read as parts."""
    bz = base if isinstance(base, Zip) else read(base)
    sz = saved if isinstance(saved, Zip) else read(saved)
    bd = base_digests if base_digests is not None else digests(bz)
    sd = saved_digests if saved_digests is not None else digests(sz)
    by_digest: dict[tuple[bytes, bool], int] = {}
    for k, (p, h) in enumerate(zip(bz.parts, bd)):
        by_digest.setdefault((h, p.method == STORED), k)
        by_digest.setdefault((h, None), k)
    order, carried, used = [], [], set()
    same = renamed = 0
    for k, (p, h) in enumerate(zip(sz.parts, sd)):
        b = bz.by_name.get(p.name)
        # A part the saved file keeps uncompressed (an ODF "mimetype", some media) must come from a base part
        # that is uncompressed too, so the rebuilt file stores it the same way. Otherwise any base part with
        # the same bytes will do: its compression changes no byte of the part.
        need = True if p.method == STORED else None
        if b is not None and bd[b] == h and (need is None or bz.parts[b].method == STORED):
            order.append(["b", b, _part_json(p)]); same += 1; used.add(b)
        elif (h, need) in by_digest:
            b = by_digest[(h, need)]
            order.append(["b", b, _part_json(p)]); renamed += 1; used.add(b)
        else:
            order.append(["d", len(carried), _part_json(p)])
            carried.append(k)
    manifest = {"format": FORMAT, "comment": sz.comment.hex(), "parts": order,
                "base": [[p.name.hex(), p.crc, p.usize, p.method] for p in bz.parts]}
    # The delta is itself a zip: the manifest first, then the carried parts' compressed bytes as they were.
    mj = json.dumps(manifest, separators=(",", ":")).encode()
    c = zlib.compressobj(6, zlib.DEFLATED, -15)
    mz = c.compress(mj) + c.flush()
    t, d = _dos((1980, 1, 1, 0, 0, 0))
    items = [(Part(MANIFEST.encode(), 0, zipfile.ZIP_DEFLATED, t, d, zlib.crc32(mj), len(mz), len(mj), 0, 20, 20, 0, 0),
              mz, zipfile.ZIP_DEFLATED, len(mz))]
    for n, k in enumerate(carried):
        p = sz.parts[k]
        items.append((Part(f"p/{n}".encode(), p.flags, p.method, p.time, p.date, p.crc, p.csize, p.usize, 0, 20, 20, 0, 0),
                      sz.raw(k), p.method, p.csize))
    removed = sum(1 for k, p in enumerate(bz.parts) if k not in used and p.name not in sz.by_name)
    return Made(_write(items, b""), len(sz.parts), same, renamed, len(carried), removed, sd)


def apply(base: bytes | Zip, delta: bytes | Zip) -> bytes:
    """The saved file rebuilt from its base and its delta: every part's compressed bytes copied as they are."""
    bz = base if isinstance(base, Zip) else read(base)
    dz = delta if isinstance(delta, Zip) else read(delta)
    if not dz.parts or dz.parts[0].name != MANIFEST.encode():
        raise NotZip("not a delta")
    m = json.loads(zlib.decompress(bytes(dz.raw(0)), -15))
    if m.get("format") != FORMAT:
        raise NotZip(f"delta format {m.get('format')}")
    # The base must be the one the delta was made against: same parts, same CRCs (cheap, from the directory).
    if [[p.name.hex(), p.crc, p.usize, p.method] for p in bz.parts] != m["base"]:
        raise NotZip("the delta was made against another base")
    items = []
    for src, k, pj in m["parts"]:
        p = _part_from(pj)
        if src == "b":
            q = bz.parts[k]
            items.append((p, bz.raw(k), q.method, q.csize))
        else:
            q = dz.parts[k + 1]
            items.append((p, dz.raw(k + 1), q.method, q.csize))
    return _write(items, bytes.fromhex(m["comment"]))


def prove(saved: bytes | Zip, rebuilt: bytes | Zip, saved_digests: list[bytes] | None = None) -> None:
    """Raises NotProved unless the rebuilt file has the saved file's parts: same names in the same order, same
    inflated bytes (SHA-256, and each CRC checked while inflating), and every part the saved file stores
    uncompressed stored uncompressed again."""
    try:
        sz = saved if isinstance(saved, Zip) else read(saved)
        rz = rebuilt if isinstance(rebuilt, Zip) else read(rebuilt)
        sd = saved_digests if saved_digests is not None else digests(sz)
        rd = digests(rz)
        # zipfile itself must read it the same way (what LibreOffice, Word and our own readers go through)
        buf = rz.data.obj if isinstance(rz.data.obj, bytes) and len(rz.data.obj) == len(rz.data) else bytes(rz.data)
        with zipfile.ZipFile(BytesIO(buf)) as zf:       # BytesIO over bytes shares them, no copy
            names = [i.orig_filename for i in zf.infolist()]
    except NotZip as e:
        raise NotProved(str(e)) from None
    except (zipfile.BadZipFile, ValueError, EOFError, UnicodeDecodeError) as e:
        raise NotProved(f"zipfile cannot read it: {type(e).__name__}") from None
    if [p.name for p in rz.parts] != [p.name for p in sz.parts]:
        raise NotProved("part names or order differ")
    if names != [p.name.decode("utf-8" if p.flags & 0x800 else "cp437") for p in sz.parts]:
        raise NotProved("zipfile reads other names")
    if rd != sd:
        raise NotProved("a part's bytes differ")
    if any(s.method == STORED and r.method != STORED for s, r in zip(sz.parts, rz.parts)):
        raise NotProved("a part stored uncompressed came back compressed")


# ------------------------------------------------------------------------------------------- the decision
@dataclass
class Outcome:
    form: str                      # "delta" or "whole"
    delta: bytes | None = None
    base: int | None = None        # index into the bases given to decide()
    reason: str | None = None      # why whole
    whole_bytes: int = 0
    stats: dict = field(default_factory=dict)


def decide(bases: list[bytes], saved: bytes, min_bytes: int = MIN_BYTES, keep_ratio: float = KEEP_RATIO) -> Outcome:
    """Make a delta of `saved` against each base, keep the smallest, rebuild it and prove it. Whole when
    the file is small, cannot be read as parts, saves too little, or the proof fails."""
    out = Outcome("whole", whole_bytes=len(saved))
    if len(saved) < min_bytes:
        out.reason = f"under {min_bytes} bytes"
        return out
    t0 = time.perf_counter()
    try:
        sz = read(saved)
        sd = digests(sz)
    except NotZip as e:
        out.reason = str(e)
        return out
    best: tuple[int, Made] | None = None
    tried = []
    for k, b in enumerate(bases):
        try:
            made = make(read(b), sz, saved_digests=sd)
        except NotZip as e:
            tried.append(f"base {k}: {e}")
            continue
        if best is None or len(made.delta) < len(best[1].delta):
            best = (k, made)
    t1 = time.perf_counter()
    out.stats["make_ms"] = round((t1 - t0) * 1000, 1)
    if best is None:
        out.reason = "; ".join(tried) or "no base"
        return out
    k, made = best
    out.stats.update(parts=made.parts, from_base=made.from_base, renamed=made.renamed, changed=made.changed,
                     removed=made.removed, delta_bytes=len(made.delta))
    if len(made.delta) > keep_ratio * len(saved):
        out.reason = f"the delta is {len(made.delta) / len(saved):.0%} of the file"
        return out
    try:
        t2 = time.perf_counter()
        rebuilt = apply(bases[k], made.delta)
        out.stats["apply_ms"] = round((time.perf_counter() - t2) * 1000, 1)
        prove(sz, rebuilt, saved_digests=sd)
    except (NotZip, NotProved) as e:
        out.reason = f"proof failed: {e}"
        return out
    out.stats["prove_ms"] = round((time.perf_counter() - t1) * 1000, 1)
    out.form, out.delta, out.base = "delta", made.delta, k
    return out


# ------------------------------------------------------------------------------------------- stored edits
# The saved file of an edit and its delta are stored sealed (the wrapped key in front of the encrypted
# bytes, as editable drawings are), under keys that name the layer, so a row can never point at another
# layer's bytes (office_delta_queue checks the key).

def whole_key(file_id: str, layer_id: str, kind: str) -> str:
    return f"files/{file_id}/layers/{layer_id}.{kind.lower()}"


def delta_key(file_id: str, layer_id: str) -> str:
    return f"files/{file_id}/layers/{layer_id}.ozd"


def seal(master, key: str, data: bytes) -> bytes:
    from .crypto import encrypt_bytes
    wrapped, blob = encrypt_bytes(data, master, key)
    return len(wrapped).to_bytes(2, "big") + wrapped + blob


def unseal(raw: bytes, master, key: str) -> bytes:
    from .crypto import decrypt_bytes
    k = int.from_bytes(raw[:2], "big")
    return decrypt_bytes(raw[2 + k:], master, raw[2:2 + k], key)


def _row(cur) -> dict | None:
    r = cur.fetchone()
    if r is None or isinstance(r, dict):
        return r
    return dict(zip([d.name for d in cur.description], r))


def _warm_key(layer_id: str) -> tuple:
    # A layer's content never changes (038) and its id is never reused, so the id alone names the file.
    return ("ozdelta", str(layer_id))


def stash(c, store, master, layer_id: str, kind: str, data: bytes) -> str:
    """At save: store the edited file whole under its layer's key and queue make_delta. `c` is the request's
    transaction as the person (office_delta_queue checks they may edit files in the room). The layer row
    (kind 'office_delta') must already exist in the same transaction. Returns the storage key."""
    from . import warm
    f = _row(c.execute("select file_id from file_layer where id = %s and kind = 'office_delta'", (layer_id,)))
    if f is None:
        raise LookupError("no such Office edit")
    key = whole_key(str(f["file_id"]), str(layer_id), kind)
    store.put(key, seal(master, key, data))
    c.execute("select office_delta_queue(%s, %s, %s, %s)", (layer_id, kind.lower(), key, len(data)))
    warm.cache.put(_warm_key(layer_id), data)        # the next open of this edit needs no read at all
    return key


def layer_file(c, store, master, layer_id: str) -> bytes:
    """When the editor opens an edit: the saved file, or a file with identical parts rebuilt from the original
    of the layer's own base version and the delta. `c` is the request's transaction as the person (staff who
    work in the room read the row; nobody else does). Kept warm per layer, so a repeat open costs nothing."""
    from . import warm

    def make() -> bytes:
        for _ in range(2):
            r = _row(c.execute("""select d.status, d.whole_key, d.delta_key, o.storage_key, o.wrapped_key, o.aad
                                  from office_delta d join file_layer l on l.id = d.layer_id
                                  left join file_original o on o.file_id = l.file_id and o.version = l.base_version
                                  where d.layer_id = %s""", (layer_id,)))
            if r is None:
                raise LookupError("no such Office edit")
            if r["status"] == "delta":
                original = warm.plain(store, master, r["storage_key"], r["wrapped_key"], r["aad"])
                return apply(original, warm.sealed(store, master, r["delta_key"]))
            try:
                return warm.sealed(store, master, r["whole_key"])
            except FileNotFoundError:
                continue        # the job kept a delta and deleted the whole file since the row was read: read the row again
        raise LookupError("the edit's stored form moved twice while being read")
    return warm.cache.get(_warm_key(layer_id), make)
