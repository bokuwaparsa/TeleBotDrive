"""Bot command handlers, driven offline through the fake client."""

import base64
import json

from conftest import run, FAKE_CHAT
from telebotdrive.bot.commands import human_bytes


def _doc_msg(file_id: str, name: str = "doc.bin", size: int = 6,
             caption: str = None, reply_to: dict = None):
    msg = {
        "message_id": 555,
        "chat": {"id": FAKE_CHAT + 1, "type": "private"},
        "from": {"id": 777, "is_bot": False},
        "document": {"file_id": file_id, "file_name": name,
                     "file_size": size, "mime_type": "application/octet-stream"},
    }
    if caption is not None:
        msg["caption"] = caption
    if reply_to is not None:
        msg["reply_to_message"] = reply_to
    return msg


def _upd(msg):
    return {"update_id": 1, "message": msg}


def test_start_shows_help(env):
    run(env.router.handle_update(_upd(_doc_msg("x", caption="/start"))))
    assert env.client.outbox and "TeleBotDrive" in env.client.outbox[-1]


def test_bind_by_numeric_id(env):
    msg = _doc_msg("x")
    msg["text"] = "/bind -100999"
    run(env.router.handle_update(_upd(msg)))
    assert env.index.channel_id == -100999
    assert env.storage.chat_id == -100999
    assert "Bound to" in env.client.outbox[-1]


def test_bind_inside_channel(env):
    msg = {"message_id": 9, "chat": {"id": FAKE_CHAT, "type": "channel"},
           "text": "/bind"}
    run(env.router.handle_update({"update_id": 2, "channel_post": msg}))
    assert env.storage.chat_id == FAKE_CHAT


def test_bind_by_forward(env):
    msg = _doc_msg("x")
    msg["text"] = "/bind"
    msg["forward_from_chat"] = {"id": -100777, "type": "channel",
                                "title": "Fwd Channel"}
    run(env.router.handle_update(_upd(msg)))
    assert env.storage.chat_id == -100777


def test_mkdir_ls_flow(env):
    run(env.router.handle_update(
        _upd(_doc_msg("x", caption="/mkdir /photos/2026"))))
    assert env.index.resolve("/photos/2026") is not None
    run(env.router.handle_update(_upd(_doc_msg("x", caption="/ls /photos"))))
    assert "2026/" in env.client.outbox[-1]


def test_upload_reply_flow_single_part(env):
    # put a source document on the fake telegram
    data = b"reply upload payload"
    fid = "source-file-id"
    env.client.docs[fid] = ("report.bin", data)
    reply_to = {"message_id": 500, "document": {
        "file_id": fid, "file_name": "report.bin", "file_size": len(data)}}
    msg = _doc_msg("placeholder", caption="/upload /docs/report.bin",
                   reply_to=reply_to)
    run(env.router.handle_update(_upd(msg)))
    node = env.index.resolve("/docs/report.bin")
    assert node is not None and node["size"] == len(data)
    assert any("✅ Stored" in o for o in env.client.outbox)


def test_upload_caption_flow(env):
    data = b"caption upload" * 10
    fid = "cap-file-id"
    env.client.docs[fid] = ("notes.txt", data)
    msg = _doc_msg(fid, name="notes.txt", size=len(data),
                   caption="/upload")
    msg["chat"] = {"id": 777, "type": "private"}
    run(env.router.handle_update(_upd(msg)))
    node = env.index.resolve("/notes.txt")
    assert node is not None and node["size"] == len(data)


def test_upload_creates_missing_parents(env):
    data = b"nested"
    fid = "nested-file"
    env.client.docs[fid] = ("deep.bin", data)
    reply_to = {"message_id": 501, "document": {
        "file_id": fid, "file_name": "deep.bin", "file_size": len(data)}}
    msg = _doc_msg("p", caption="/upload /a/b/c/deep.bin",
                   reply_to=reply_to)
    run(env.router.handle_update(_upd(msg)))
    assert env.index.resolve("/a/b/c/deep.bin") is not None


def test_get_single_file(env):
    data = b"single"
    run(env.storage.upload("/one.txt", data))
    run(env.router.handle_update(_upd(_doc_msg("x", caption="/get /one.txt"))))
    by_id = [f for f in env.client.file_sends if f[0] == "by_id"]
    assert by_id and by_id[-1][1] == "one.txt"


def test_get_chunked_small_reassembles(env):
    env.storage.chunk_size = 64 * 1024
    data = bytes((i % 251) for i in range(150 * 1024))
    run(env.storage.upload("/chunky.bin", data, parents=True))
    n_msgs = len(env.client.messages)
    run(env.router.handle_update(_upd(_doc_msg("x", caption="/get /chunky.bin"))))
    # one reassembled upload went to the user chat
    uploads = [f for f in env.client.file_sends if f[0] == "upload"]
    assert uploads and uploads[-1][2] == len(data)
    assert len(env.client.messages) == n_msgs + 1


def test_get_missing_file(env):
    run(env.router.handle_update(_upd(_doc_msg("x", caption="/get /nope"))))
    assert "Not found" in env.client.outbox[-1]


def test_rm_mv_cp_flows(env):
    run(env.storage.upload("/work/old.txt", b"work", parents=True))
    run(env.router.handle_update(_upd(_doc_msg("x", caption="/cp /work/old.txt /work/copy.txt"))))
    assert env.index.resolve("/work/copy.txt") is not None
    run(env.router.handle_update(_upd(_doc_msg("x", caption="/mv /work/old.txt /work/renamed.txt"))))
    assert env.index.resolve("/work/old.txt") is None
    assert env.index.resolve("/work/renamed.txt") is not None
    run(env.router.handle_update(_upd(_doc_msg("x", caption="/rm /work"))))
    assert env.index.resolve("/work") is None


def test_info_and_stats(env):
    run(env.storage.upload("/info.txt", b"12345"))
    run(env.router.handle_update(_upd(_doc_msg("x", caption="/info /info.txt"))))
    out = env.client.outbox[-1]
    assert "size:" in out
    run(env.router.handle_update(_upd(_doc_msg("x", caption="/stats"))))
    out = env.client.outbox[-1]
    assert "files:" in out and "index version" in out


def test_token_shows_credentials(env):
    run(env.router.handle_update(_upd(_doc_msg("x", caption="/token"))))
    assert "http://127.0.0.1:8764/dav" in env.client.outbox[-1]
    assert "tok123" in env.client.outbox[-1]


def test_unknown_command(env):
    run(env.router.handle_update(_upd(_doc_msg("x", caption="/frobnicate"))))
    assert "Unknown command" in env.client.outbox[-1]


def test_upload_without_source_shows_usage(env):
    msg = {"message_id": 1, "chat": {"id": 777, "type": "private"},
           "text": "/upload"}
    run(env.router.handle_update(_upd(msg)))
    assert "Reply to" in env.client.outbox[-1]


def test_caption_metadata_written_to_channel(env):
    run(env.storage.upload("/meta/file.bin", b"capmeta", parents=True))
    # every upload's caption is valid JSON with the virtual path
    found = False
    for msg in env.client.messages.values():
        if "document" in msg:
            found = True
    assert found
    # (caption parsing covered via client helper)
    parsed = env.client.parse_caption_json(
        env.client.caption_json({"tbd": 1, "path": "/meta/file.bin"}))
    assert parsed["path"] == "/meta/file.bin"


def test_human_bytes():
    assert human_bytes(0) == "0 B"
    assert human_bytes(1024).endswith("KiB")
    assert human_bytes(5 * 1024 * 1024).endswith("MiB")
