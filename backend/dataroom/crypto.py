"""Encryption for everything written to storage.

Each file gets its own random 256-bit data key. The file is encrypted with that key
(AES-256-GCM, in 1 MB chunks so large files stream), and the data key is itself encrypted
("wrapped") by a master key that never touches the database or the storage bucket.

So: someone who steals the bucket gets ciphertext, someone who steals the database gets
wrapped keys they cannot open, and deleting one wrapped key destroys one file for good.

Each chunk's nonce carries its position and whether it is the last one, and every chunk is
bound to the file's id. Swapping, reordering, dropping or truncating chunks fails to decrypt.
"""
from __future__ import annotations

import os
import struct
from typing import BinaryIO, Iterator

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

CHUNK = 1 << 20
MAGIC = b"VDR1"


class Tampered(Exception):
    """The stored bytes are not what we wrote."""


class Master:
    """Wraps and unwraps per-file keys. Today the master key comes from the environment;
    on Surge's server this class is the one place to swap in a cloud key service."""

    def __init__(self, key: bytes):
        if len(key) != 32:
            raise ValueError("master key must be 32 bytes")
        self._aes = AESGCM(key)

    @classmethod
    def from_env(cls, name: str = "VDR_MASTER_KEY") -> "Master":
        return cls(bytes.fromhex(os.environ[name]))

    def wrap(self, data_key: bytes, file_id: str) -> bytes:
        nonce = os.urandom(12)
        return nonce + self._aes.encrypt(nonce, data_key, file_id.encode())

    def unwrap(self, wrapped: bytes, file_id: str) -> bytes:
        try:
            return self._aes.decrypt(wrapped[:12], wrapped[12:], file_id.encode())
        except InvalidTag as e:
            raise Tampered("file key does not belong to this file or was altered") from e


def _nonce(prefix: bytes, index: int, last: bool) -> bytes:
    return prefix + struct.pack(">IB", index, 1 if last else 0)


def encrypt_stream(src: BinaryIO, dst: BinaryIO, master: Master, file_id: str) -> bytes:
    """Encrypt src into dst. Returns the wrapped data key to store in the database."""
    data_key, prefix = AESGCM.generate_key(256), os.urandom(7)
    aes, aad = AESGCM(data_key), file_id.encode()
    dst.write(MAGIC + prefix)
    index, chunk = 0, src.read(CHUNK)
    while True:
        nxt = src.read(CHUNK)
        last = not nxt
        ct = aes.encrypt(_nonce(prefix, index, last), chunk, aad)
        dst.write(struct.pack(">I", len(ct)) + ct)
        if last:
            break
        index, chunk = index + 1, nxt
    return master.wrap(data_key, file_id)


def decrypt_stream(src: BinaryIO, master: Master, wrapped_key: bytes, file_id: str) -> Iterator[bytes]:
    """Yield the plaintext chunk by chunk. Raises Tampered before yielding a chunk that fails."""
    aes, aad = AESGCM(master.unwrap(wrapped_key, file_id)), file_id.encode()
    head = src.read(11)
    if head[:4] != MAGIC or len(head) != 11:
        raise Tampered("not a data room blob")
    prefix, index = head[4:], 0
    size = src.read(4)
    if len(size) != 4:
        raise Tampered("file is cut short")
    while True:
        n = struct.unpack(">I", size)[0]
        ct = src.read(n)
        nxt = src.read(4)                      # look ahead: nothing after this chunk means it must be the last
        if len(ct) != n or len(nxt) not in (0, 4):
            raise Tampered("file is cut short")
        try:
            plain = aes.decrypt(_nonce(prefix, index, not nxt), ct, aad)
        except InvalidTag as e:
            raise Tampered(f"chunk {index} was altered, moved, cut off or belongs to another file") from e
        yield plain
        if not nxt:
            return
        size, index = nxt, index + 1


def encrypt_bytes(data: bytes, master: Master, file_id: str) -> tuple[bytes, bytes]:
    import io
    out = io.BytesIO()
    wrapped = encrypt_stream(io.BytesIO(data), out, master, file_id)
    return wrapped, out.getvalue()


def decrypt_bytes(blob: bytes, master: Master, wrapped_key: bytes, file_id: str) -> bytes:
    import io
    return b"".join(decrypt_stream(io.BytesIO(blob), master, wrapped_key, file_id))


def encrypt_again(data: bytes, master: Master, wrapped_key: bytes, file_id: str) -> bytes:
    """Encrypt `data` under a data key that already exists (its wrapped form, as stored in the database), so a
    blob dropped from the store and made again (dataroom/derive.py) opens with the row's own key. A fresh
    random nonce prefix, as for any new blob."""
    import io
    data_key, prefix = master.unwrap(wrapped_key, file_id), os.urandom(7)
    aes, aad, src, out = AESGCM(data_key), file_id.encode(), io.BytesIO(data), io.BytesIO()
    out.write(MAGIC + prefix)
    index, chunk = 0, src.read(CHUNK)
    while True:
        nxt = src.read(CHUNK)
        last = not nxt
        ct = aes.encrypt(_nonce(prefix, index, last), chunk, aad)
        out.write(struct.pack(">I", len(ct)) + ct)
        if last:
            return out.getvalue()
        index, chunk = index + 1, nxt
