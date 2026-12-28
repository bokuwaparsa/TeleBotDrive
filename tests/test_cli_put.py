"""CLI ``put`` must not replace an existing file by accident.

- existing file -> exit 1 + "already exists" (no upload starts)
- --force -> replace the file (old channel messages removed)
- existing directory -> exit 1 + "directory exists"
- bad virtual path (e.g. a Windows path) -> exit 1 + "bad path"
- new file -> normal upload
"""

import asyncio

import pytest

from conftest import FAKE_CHAT, FakeTelegramClient
from telebotdrive import cli
from telebotdrive.index.db import IndexDB
from telebotdrive.storage.storage import TelegramStorage
from telebotdrive.utils.crypto import CryptoBox


class _FakeClient(FakeTelegramClient):
    """Accepts the constructor arguments TelegramClient gets from cmd_put.

    All instances share one document store, like the real channel.
    """

    docs = {}

    def __init__(self, *args, **kwargs):
        super().__init__()
        self.docs = _FakeClient.docs


@pytest.fixture()
def cli_env(monkeypatch, tmp_path):
    envfile = tmp_path / ".env"
    envfile.write_text("TELEGRAM_BOT_TOKEN=123:ABCDEF\n", encoding="utf-8")
    monkeypatch.setenv("TELEBOTDRIVE_ENV_FILE", str(envfile))
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:ABCDEF")
    monkeypatch.setenv("TELEBOTDRIVE_CHANNEL_ID", str(FAKE_CHAT))
    monkeypatch.setenv("TELEBOTDRIVE_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("TELEBOTDRIVE_INDEX_MIRROR", "0")
    monkeypatch.setenv("TELEBOTDRIVE_ENCRYPT", "0")
    monkeypatch.delenv("TELEBOTDRIVE_PROXY", raising=False)
    monkeypatch.setattr("telebotdrive.bot.client.TelegramClient", _FakeClient)
    _FakeClient.docs.clear()


def _seed(tmp_path, vpath, data):
    idx = IndexDB(tmp_path / "index.db", FAKE_CHAT)
    try:
        client = _FakeClient()
        storage = TelegramStorage(client, idx, FAKE_CHAT, 1024 * 1024,
                                  CryptoBox(""))
        asyncio.run(storage.upload(vpath, data, parents=True))
    finally:
        idx.close()


def _read(tmp_path, vpath):
    idx = IndexDB(tmp_path / "index.db", FAKE_CHAT)
    try:
        client = _FakeClient()
        storage = TelegramStorage(client, idx, FAKE_CHAT, 1024 * 1024,
                                  CryptoBox(""))
        out = bytearray()

        async def go():
            async for piece in storage.download_stream(vpath):
                out.extend(piece)

        asyncio.run(go())
        return bytes(out)
    finally:
        idx.close()


def test_put_refuses_existing_file(cli_env, tmp_path, capsys):
    _seed(tmp_path, "/.Archive/doc.bin", b"old data")
    local = tmp_path / "local.bin"
    local.write_bytes(b"new data")
    assert cli.main(["put", str(local), "/.Archive/doc.bin"]) == 1
    err = capsys.readouterr().err
    assert "already exists: /.Archive/doc.bin" in err
    assert "--force" in err
    assert _read(tmp_path, "/.Archive/doc.bin") == b"old data"


def test_put_force_replaces_file(cli_env, tmp_path, capsys):
    _seed(tmp_path, "/.Archive/doc.bin", b"old data")
    local = tmp_path / "local.bin"
    local.write_bytes(b"new data")
    assert cli.main(["put", "--force", str(local),
                     "/.Archive/doc.bin"]) == 0
    assert "stored /.Archive/doc.bin (8 bytes" in capsys.readouterr().out
    assert _read(tmp_path, "/.Archive/doc.bin") == b"new data"


def test_put_new_file(cli_env, tmp_path, capsys):
    local = tmp_path / "local.bin"
    local.write_bytes(b"fresh")
    assert cli.main(["put", str(local), "/.Archive/new.bin"]) == 0
    assert "stored /.Archive/new.bin (5 bytes" in capsys.readouterr().out
    assert _read(tmp_path, "/.Archive/new.bin") == b"fresh"


def test_put_refuses_directory(cli_env, tmp_path, capsys):
    _seed(tmp_path, "/.Archive/Movie/inside.bin", b"x")
    local = tmp_path / "local.bin"
    local.write_bytes(b"x")
    assert cli.main(["put", str(local), "/.Archive/Movie"]) == 1
    assert "directory exists at /.Archive/Movie" in capsys.readouterr().err


def test_put_bad_path(cli_env, tmp_path, capsys):
    local = tmp_path / "local.bin"
    local.write_bytes(b"x")
    assert cli.main(["put", str(local), "T:\\.Archive\\Movie"]) == 1
    assert "bad path" in capsys.readouterr().err
