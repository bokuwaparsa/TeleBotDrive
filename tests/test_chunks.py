"""Chunked upload/download through the fake Telegram transport: split,
reassembly, sha256 integrity, empty files, encryption, copy, delete,
mirror push/restore."""

import hashlib

from conftest import Env, run
from telebotdrive.utils.crypto import CryptoBox, ENCRYPTION_MAGIC

MiB = 1024 * 1024


async def _download_all(storage, vpath):
    buf = bytearray()
    async for chunk in storage.download_stream(vpath):
        buf.extend(chunk)
    return bytes(buf)


def test_small_file_single_message(env):
    data = b"hello telegram drive"
    node = run(env.storage.upload("/hello.txt", data, mime="text/plain"))
    assert node["chunked"] == 0
    assert node["size"] == len(data)
    assert len(env.client.docs) == 1
    # filename in channel keeps the original name
    fname, blob = next(iter(env.client.docs.values()))
    assert fname == "hello.txt"
    assert blob == data


def test_chunked_upload_download_reassembly(env):
    # 5 MiB with 1 MiB chunks -> 5 parts, order preserved
    data = bytes((i * 37 + 11) % 256 for i in range(5 * MiB))
    node = run(env.storage.upload("/big/blob.bin", data, parents=True))
    assert node["chunked"] == 1
    assert node["part_count"] == 5
    assert node["part_size"] == MiB
    assert node["size"] == len(data)
    assert node["sha256"] == hashlib.sha256(data).hexdigest()
    # 5 distinct channel messages, part names 0000..0004
    assert len(env.client.docs) == 5
    names = sorted(v[0] for v in env.client.docs.values())
    assert names[0] == "blob.bin"  # part 0 keeps the base name
    assert names[1:] == [f"blob.bin.tbdpart{i:04d}" for i in range(1, 5)]
    out = run(_download_all(env.storage, "/big/blob.bin"))
    assert out == data


def test_exact_multiple_of_chunk_size(env):
    data = b"z" * (2 * MiB)
    node = run(env.storage.upload("/exact.bin", data))
    assert node["part_count"] == 2
    out = run(_download_all(env.storage, "/exact.bin"))
    assert out == data


def test_empty_file(env):
    node = run(env.storage.upload("/empty.dat", b""))
    assert node["size"] == 0
    out = run(_download_all(env.storage, "/empty.dat"))
    assert out == b""


def test_upload_streaming_from_chunks(env):
    async def gen():
        for i in range(10):
            yield bytes([i]) * (300 * 1024)  # ~2.9 MiB total
    node = run(env.storage.upload("/stream.bin", gen()))
    assert node["size"] == 10 * 300 * 1024
    assert node["part_count"] == 3
    out = run(_download_all(env.storage, "/stream.bin"))
    assert len(out) == node["size"]
    assert out[:300 * 1024] == b"\x00" * 300 * 1024
    assert out[-300 * 1024:] == b"\x09" * 300 * 1024


def test_sha256_roundtrip(tmp_path):
    e = Env(tmp_path, chunk_size=256 * 1024)
    try:
        data = b"integrity matters" * 40000
        node = run(e.storage.upload("/check.bin", data))
        assert node["sha256"] == hashlib.sha256(data).hexdigest()
        out = run(_download_all(e.storage, "/check.bin"))
        assert hashlib.sha256(out).hexdigest() == node["sha256"]
    finally:
        e.close()


def test_encrypted_chunked_roundtrip(tmp_path):
    e = Env(tmp_path, chunk_size=512 * 1024, encrypt=True)
    try:
        data = bytes((i * 91) % 256 for i in range(2 * MiB))
        node = run(e.storage.upload("/sec/hidden.bin", data, parents=True))
        assert node["encrypted"] == 1
        # every stored part is individually encrypted (magic header)
        assert len(e.client.docs) == 4
        for _, blob in e.client.docs.values():
            assert blob[:len(ENCRYPTION_MAGIC)] == ENCRYPTION_MAGIC
            assert blob != data[:len(blob)]
        out = run(_download_all(e.storage, "/sec/hidden.bin"))
        assert out == data
    finally:
        e.close()


def test_encrypted_single_file_roundtrip(tmp_path):
    e = Env(tmp_path, encrypt=True)
    try:
        data = b"top secret payload" * 100
        run(e.storage.upload("/secret.txt", data))
        fname, blob = next(iter(e.client.docs.values()))
        assert blob != data
        out = run(_download_all(e.storage, "/secret.txt"))
        assert out == data
    finally:
        e.close()


def test_decrypt_without_key_fails(tmp_path):
    e = Env(tmp_path, encrypt=True)
    try:
        data = b"secret"
        run(e.storage.upload("/s.txt", data))
        e.storage.crypto = CryptoBox("")  # "lost" the key
        try:
            run(_download_all(e.storage, "/s.txt"))
            assert False, "expected ValueError"
        except ValueError as exc:
            assert "encrypted" in str(exc)
    finally:
        e.close()


def test_unencrypted_download_with_key_enabled(tmp_path):
    """Files uploaded before encryption was enabled still download."""
    e = Env(tmp_path)
    try:
        data = b"legacy plain data"
        run(e.storage.upload("/plain.txt", data))
        e.storage.crypto = CryptoBox("new-passphrase")  # key set later
        out = run(_download_all(e.storage, "/plain.txt"))
        assert out == data
    finally:
        e.close()


def test_copy_chunked_file(env):
    data = bytes(range(256)) * 4 * 1024 + b"tail"  # 1 MiB + 4 -> 2 parts
    run(env.storage.upload("/orig.bin", data))
    node = run(env.storage.copy_path("/orig.bin", "/copy.bin"))
    assert node["part_count"] == 2
    out = run(_download_all(env.storage, "/copy.bin"))
    assert out == data
    # a second message set exists (re-sent by file_id)
    assert len(env.client.docs) == 4


def test_copy_directory(env):
    data1 = b"alpha" * 100
    data2 = bytes(300 * 1024)
    run(env.storage.upload("/p/a.txt", data1, parents=True))
    run(env.storage.upload("/p/b.bin", data2))
    run(env.storage.copy_path("/p", "/p2"))
    out1 = run(_download_all(env.storage, "/p2/a.txt"))
    out2 = run(_download_all(env.storage, "/p2/b.bin"))
    assert out1 == data1 and out2 == data2


def test_delete_removes_channel_messages(env):
    data = b"x" * (2 * MiB)
    run(env.storage.upload("/gone.bin", data))
    mids = set(env.client.messages.keys())
    assert len(mids) == 2
    n = run(env.storage.delete_path("/gone.bin"))
    assert n == 1
    assert set(env.client.messages.keys()).isdisjoint(mids)


def test_upload_conflict_cleanup_on_error(tmp_path):
    e = Env(tmp_path, chunk_size=256 * 1024)
    try:
        # make send fail after first part by poisoning the fake client
        e.index.mkdir("/d")
        calls = {"n": 0}
        orig = e.client.send_document

        async def flaky(chat_id, data, filename, caption=None):
            calls["n"] += 1
            if calls["n"] > 1:
                raise RuntimeError("simulated API outage")
            return await orig(chat_id, data, filename, caption)

        e.client.send_document = flaky
        try:
            run(e.storage.upload("/d/f.bin", b"A" * MiB))
            assert False, "expected failure"
        except RuntimeError:
            pass
        # nothing left behind on the channel
        assert len(e.client.messages) == 0
        # index has no node
        assert e.index.resolve("/d/f.bin") is None
    finally:
        e.close()


def test_move_is_index_only(env):
    data = b"move me" * 10
    run(env.storage.upload("/mv.txt", data))
    mids_before = set(env.client.messages.keys())
    run(env.storage.move_path("/mv.txt", "/renamed.txt"))
    assert env.index.resolve("/mv.txt") is None
    out = run(_download_all(env.storage, "/renamed.txt"))
    assert out == data
    assert set(env.client.messages.keys()) == mids_before  # no re-upload


def test_mirror_push_and_restore(tmp_path):
    e = Env(tmp_path)
    e2 = Env(tmp_path / "second-machine")
    # both "machines" talk to the same fake Telegram backend
    e2.client = e.client
    e2.storage.client = e.client
    e2.mirror.client = e.client
    try:
        data = b"shared through the pinned mirror" * 200
        run(e.storage.upload("/sync/file.txt", data, parents=True))
        run(e.storage.upload("/sync/data.bin", bytes(int(1.5 * MiB))))
        run(e.mirror.push())
        assert e.client.pinned is not None
        # second "machine" pulls the pinned dump and restores it
        count = run(e2.mirror.restore())
        assert count == 2
        out = run(_download_all(e2.storage, "/sync/file.txt"))
        assert out == data
        node = e2.index.resolve("/sync/data.bin")
        assert node["part_count"] == 2
    finally:
        e.close()
        e2.close()


def test_restore_creates_backup(tmp_path):
    e = Env(tmp_path)
    try:
        run(e.storage.upload("/f.txt", b"v1"))
        run(e.mirror.push())
        # mutate local index, then restore
        run(e.storage.upload("/g.txt", b"v2"))
        assert e.index.resolve("/g.txt") is not None
        run(e.mirror.restore())
        assert e.index.resolve("/g.txt") is None
        assert e.index.resolve("/f.txt") is not None
        bak = e.dir / "index.db.pre-restore.bak"
        assert bak.exists() and bak.stat().st_size > 0
    finally:
        e.close()
