import io
import os

import pytest

from dataroom.crypto import CHUNK, Master, Tampered, decrypt_bytes, decrypt_stream, encrypt_bytes

M = Master(os.urandom(32))


@pytest.mark.parametrize("n", [0, 1, CHUNK - 1, CHUNK, CHUNK + 1, 3 * CHUNK + 17])
def test_round_trip(n):
    data = os.urandom(n)
    wrapped, blob = encrypt_bytes(data, M, "file-1")
    assert decrypt_bytes(blob, M, wrapped, "file-1") == data
    assert data[:64] not in blob or n < 8


def test_same_file_never_encrypts_the_same_way_twice():
    a, b = encrypt_bytes(b"x" * 1000, M, "f"), encrypt_bytes(b"x" * 1000, M, "f")
    assert a[0] != b[0] and a[1] != b[1]


def test_wrong_master_key_or_wrong_file_id_fails():
    wrapped, blob = encrypt_bytes(b"secret", M, "file-1")
    with pytest.raises(Tampered):
        decrypt_bytes(blob, Master(os.urandom(32)), wrapped, "file-1")
    with pytest.raises(Tampered):
        decrypt_bytes(blob, M, wrapped, "file-2")          # a key moved onto another file's row


def chunks(blob):
    out, pos = [], 11
    while pos < len(blob):
        n = int.from_bytes(blob[pos:pos + 4], "big")
        out.append(blob[pos:pos + 4 + n])
        pos += 4 + n
    return blob[:11], out


def test_any_change_to_the_stored_bytes_is_caught():
    data = os.urandom(3 * CHUNK + 5)
    wrapped, blob = encrypt_bytes(data, M, "f")
    head, cs = chunks(blob)
    assert len(cs) == 4
    flipped = bytearray(blob)
    flipped[len(blob) // 2] ^= 1
    cases = {
        "one bit flipped": bytes(flipped),
        "chunks swapped": head + cs[1] + cs[0] + cs[2] + cs[3],
        "last chunk dropped": head + cs[0] + cs[1] + cs[2],
        "middle chunk dropped": head + cs[0] + cs[2] + cs[3],
        "chunk repeated": head + cs[0] + cs[0] + cs[1] + cs[2] + cs[3],
        "extra chunk appended": blob + cs[3],
        "cut mid chunk": blob[:-100],
        "header only": head,
        "not ours": b"hello world, definitely not a blob",
    }
    for what, bad in cases.items():
        with pytest.raises(Tampered):
            decrypt_bytes(bad, M, wrapped, "f")
            pytest.fail(what)


def test_nothing_is_yielded_from_a_chunk_that_fails():
    wrapped, blob = encrypt_bytes(os.urandom(2 * CHUNK), M, "f")
    bad = bytearray(blob)
    bad[20] ^= 1                                           # first chunk
    got = []
    with pytest.raises(Tampered):
        for part in decrypt_stream(io.BytesIO(bytes(bad)), M, wrapped, "f"):
            got.append(part)
    assert got == []
