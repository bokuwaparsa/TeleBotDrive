"""Index operations: paths, folders, files, move/copy/delete, persistence,
serialize/restore. IndexDB is synchronous; storage methods are async."""

import pytest

from telebotdrive.index.db import (
    IndexDB, AlreadyExistsError, BadPathError, IsDirectoryError,
    NotFoundError, NotDirectoryError,
)


def test_normalize():
    assert IndexDB.normalize("/a/b") == "/a/b"
    assert IndexDB.normalize("a/b") == "/a/b"
    assert IndexDB.normalize("/a//b/.") == "/a/b"
    assert IndexDB.normalize("/") == "/"
    assert IndexDB.normalize("") == "/"
    with pytest.raises(BadPathError):
        IndexDB.normalize("/a/../b")


def test_mkdir_and_list(env):
    env.index.mkdir("/docs", parents=True)
    env.index.mkdir("/docs/sub", parents=True)
    env.index.mkdir("/zzz", parents=True)
    rows = env.index.list_dir("/")
    names = [r["name"] for r in rows]
    assert names == ["docs", "zzz"]  # NOCASE order
    rows = env.index.list_dir("/docs")
    assert [r["name"] for r in rows] == ["sub"]


def test_mkdir_conflicts(env):
    env.index.mkdir("/a")
    with pytest.raises(AlreadyExistsError):
        env.index.mkdir("/a")
    env.index.create_file("/a/file.txt", size=10)
    with pytest.raises(IsDirectoryError):
        env.index.mkdir("/a/file.txt")  # a file exists there


def test_create_and_resolve_file(env):
    env.index.mkdir("/docs")
    node = env.index.create_file("/docs/report.pdf", size=1234,
                                 mime="application/pdf")
    assert node["size"] == 1234
    resolved = env.index.resolve("/docs/report.pdf")
    assert resolved["id"] == node["id"]
    assert resolved["is_dir"] == 0


def test_create_file_replaces_existing(env):
    env.index.create_file("/f.txt", size=1, message_id=11, file_id="fid1")
    env.index.create_file("/f.txt", size=2, message_id=22, file_id="fid2")
    node = env.index.resolve("/f.txt")
    assert node["size"] == 2 and node["message_id"] == 22
    assert node["file_id"] == "fid2"


def test_create_file_over_dir_fails(env):
    env.index.mkdir("/d")
    with pytest.raises(IsDirectoryError):
        env.index.create_file("/d", size=1)


def test_delete_recursive(env):
    env.index.mkdir("/a/b", parents=True)
    env.index.create_file("/a/b/x.txt", size=1, message_id=101)
    env.index.create_file("/a/y.txt", size=2, message_id=102)
    removed = env.index.delete("/a")
    assert sorted(f["name"] for f in removed) == ["x.txt", "y.txt"]
    assert env.index.resolve("/a") is None
    assert env.index.resolve("/a/b/x.txt") is None
    with pytest.raises(BadPathError):
        env.index.delete("/")


def test_move_rename_and_into_dir(env):
    env.index.create_file("/old.txt", size=5, message_id=7, file_id="fid")
    node = env.index.move("/old.txt", "/new.txt")
    assert env.index.resolve("/old.txt") is None
    assert env.index.resolve("/new.txt")["id"] == node["id"]
    env.index.mkdir("/dir")
    env.index.move("/new.txt", "/dir")
    assert env.index.resolve("/dir/new.txt")["id"] == node["id"]


def test_move_dir_into_descendant_blocked(env):
    env.index.mkdir("/outer/inner", parents=True)
    with pytest.raises(BadPathError):
        env.index.move("/outer", "/outer/inner/x")
    # moving onto itself conflicts with the existing entry
    with pytest.raises((BadPathError, AlreadyExistsError)):
        env.index.move("/outer", "/outer")


def test_move_conflict(env):
    env.index.create_file("/a.txt", size=1, message_id=1)
    env.index.create_file("/b.txt", size=1, message_id=2)
    with pytest.raises(AlreadyExistsError):
        env.index.move("/a.txt", "/b.txt")


def test_copy_file(env):
    node = env.index.create_file("/src.bin", size=42, message_id=9,
                                 file_id="fid9")
    env.index.set_file_meta(node["id"], sha256="abc")
    env.index.copy("/src.bin", "/dst.bin")
    dst = env.index.resolve("/dst.bin")
    assert dst["size"] == 42 and dst["sha256"] == "abc"


def test_copy_directory_tree(env):
    env.index.mkdir("/proj/src", parents=True)
    env.index.create_file("/proj/src/main.py", size=10, message_id=1,
                          file_id="f1")
    main_id = env.index.resolve("/proj/src/main.py")["id"]
    env.index.add_chunk(main_id, 0, 11, "p0", 8)
    env.index.add_chunk(main_id, 1, 12, "p1", 2)
    env.index.finalize_file(main_id, 10, 2, 8)
    env.index.copy("/proj", "/backup")
    cp = env.index.resolve("/backup/src/main.py")
    assert cp["chunked"] == 1 and cp["part_count"] == 2
    chunks = env.index.chunks(cp["id"])
    assert [c["message_id"] for c in chunks] == [11, 12]
    orig = env.index.resolve("/proj/src/main.py")
    assert orig["id"] != cp["id"]


def test_list_dir_requires_dir(env):
    env.index.create_file("/file", size=1)
    with pytest.raises(NotDirectoryError):
        env.index.list_dir("/file")
    with pytest.raises(NotFoundError):
        env.index.list_dir("/nope")


def test_persistence_across_reopen(tmp_path):
    db_path = tmp_path / "index.db"
    db = IndexDB(db_path, -100555)
    db.mkdir("/data", parents=True)
    db.create_file("/data/blob.bin", size=999, message_id=55,
                   file_id="fid55")
    node_id = db.resolve("/data/blob.bin")["id"]
    db.add_chunk(node_id, 0, 61, "c0", 500)
    db.add_chunk(node_id, 1, 62, "c1", 500)
    db.add_chunk(node_id, 2, 63, "c2", 499)
    db.finalize_file(node_id, 999, 3, 500, "deadbeef")
    db.close()

    reopened = IndexDB(db_path)
    node = reopened.resolve("/data/blob.bin")
    assert node is not None
    assert node["size"] == 999 and node["part_count"] == 3
    assert node["sha256"] == "deadbeef"
    assert reopened.channel_id == -100555
    chunks = reopened.chunks(node["id"])
    assert [c["file_id"] for c in chunks] == ["c0", "c1", "c2"]
    reopened.close()


def test_serialize_restore_roundtrip(tmp_path):
    db = IndexDB(tmp_path / "one.db", -100999)
    db.mkdir("/d", parents=True)
    db.create_file("/d/f.txt", size=3, message_id=1, file_id="x")
    fid = db.resolve("/d/f.txt")["id"]
    db.add_chunk(fid, 0, 2, "y", 3)
    db.finalize_file(fid, 3, 1, 3)
    dump = db.serialize()
    assert dump["format"] == "telebotdrive-index"
    db.close()

    db2 = IndexDB(tmp_path / "two.db", -100111)
    n = db2.restore(dump)
    assert n == 1
    node = db2.resolve("/d/f.txt")
    assert node["size"] == 3
    chunks = db2.chunks(node["id"])
    assert chunks[0]["message_id"] == 2 and chunks[0]["file_id"] == "y"
    dump2 = db2.serialize()
    assert dump2["tree"]["k"][0]["n"] == "d"
    db2.close()


def test_restore_rejects_garbage(env):
    with pytest.raises(BadPathError):
        env.index.restore({"format": "something-else", "tree": {}})


def test_stats(env):
    env.index.mkdir("/d")
    env.index.create_file("/d/a", size=100)
    env.index.create_file("/b", size=250)
    s = env.index.stats()
    assert s["files"] == 2
    assert s["directories"] == 1
    assert s["total_bytes"] == 350
    assert s["largest_file"]["name"] == "b"
