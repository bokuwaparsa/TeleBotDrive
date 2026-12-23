"""Shared offline test harness: a fake Telegram client so the full storage /
mirror / WebDAV / command stack runs without network access."""

import asyncio
import json
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from telebotdrive.bot.commands import CommandRouter  # noqa: E402
from telebotdrive.index.db import IndexDB  # noqa: E402
from telebotdrive.storage.mirror import IndexMirror  # noqa: E402
from telebotdrive.storage.storage import TelegramStorage  # noqa: E402
from telebotdrive.utils.crypto import CryptoBox  # noqa: E402

FAKE_CHAT = -1001234567890


class FakeTelegramClient:
    """Implements the surface used by TelegramStorage / IndexMirror /
    CommandRouter entirely in memory."""

    def __init__(self):
        self.docs = {}          # file_id -> (filename, bytes)
        self.messages = {}      # message_id -> dict
        self.next_mid = 100
        self.next_fid = 1000
        self.pinned = None
        self.outbox = []        # send_message texts
        self.file_sends = []    # send_document / by_id calls
        self.deleted = []       # deleted message ids
        self.fail_deletes = False
        self.delete_raises = None   # exception to raise on delete_message
        self.send_failures = []     # exceptions popped by send_document

    bot_id = 42

    # -- documents -------------------------------------------------------
    async def send_document(self, chat_id, data, filename, caption=None):
        if self.send_failures:
            raise self.send_failures.pop(0)
        blob = b"".join([c async for c in data])
        fid = f"file-{self.next_fid}"
        self.next_fid += 1
        mid = self.next_mid
        self.next_mid += 1
        self.docs[fid] = (filename, blob)
        msg = {"message_id": mid, "chat": {"id": chat_id},
               "document": {"file_id": fid, "file_name": filename,
                            "file_size": len(blob)}}
        self.messages[mid] = msg
        self.file_sends.append(("upload", filename, len(blob)))
        return dict(msg)

    async def send_document_by_id(self, chat_id, file_id, filename=None,
                                  caption=None):
        if file_id not in self.docs:
            raise KeyError(f"unknown file_id {file_id}")
        old_name, blob = self.docs[file_id]
        fid = f"file-{self.next_fid}"
        self.next_fid += 1
        mid = self.next_mid
        self.next_mid += 1
        self.docs[fid] = (filename or old_name, blob)
        msg = {"message_id": mid, "chat": {"id": chat_id},
               "document": {"file_id": fid, "file_name": filename or old_name,
                            "file_size": len(blob)}}
        self.messages[mid] = msg
        self.file_sends.append(("by_id", filename or old_name, len(blob)))
        return dict(msg)

    async def delete_message(self, chat_id, message_id):
        if self.delete_raises is not None:
            raise self.delete_raises
        if self.fail_deletes:
            return False
        if message_id in self.messages:
            del self.messages[message_id]
            self.deleted.append(message_id)
            return True
        return False

    async def send_message(self, chat_id, text, reply_to=None,
                           parse_mode=None):
        mid = self.next_mid
        self.next_mid += 1
        self.outbox.append(text)
        return {"message_id": mid, "text": text}

    # -- pin / chat ------------------------------------------------------
    async def pin_chat_message(self, chat_id, message_id):
        self.pinned = message_id

    async def unpin_chat_message(self, chat_id, message_id=None):
        if message_id is None or self.pinned == message_id:
            self.pinned = None

    async def get_chat(self, chat_id):
        pinned = self.messages.get(self.pinned) if self.pinned else None
        return {"id": chat_id, "type": "channel", "title": "Test Channel",
                "pinned_message": pinned}

    async def get_chat_member(self, chat_id, user_id):
        return {"status": "administrator"}

    async def get_me(self):
        return {"id": self.bot_id, "username": "fake_bot"}

    async def set_my_commands(self, commands):
        return True

    # -- download ----------------------------------------------------------
    async def get_file(self, file_id):
        return {"file_path": f"store/{file_id}"}

    async def download_file(self, file_id, chunk_size=1024 * 1024):
        if file_id not in self.docs:
            raise KeyError(f"unknown file_id {file_id}")
        blob = self.docs[file_id][1]
        for i in range(0, len(blob), chunk_size):
            yield blob[i:i + chunk_size]

    async def close(self):
        pass

    # -- caption helpers (mirror TelegramClient's static API) -------------
    @staticmethod
    def caption_json(meta):
        return json.dumps(meta, ensure_ascii=False, separators=(",", ":"))

    @staticmethod
    def parse_caption_json(text):
        if not text:
            return None
        try:
            data = json.loads(text)
            return data if isinstance(data, dict) else None
        except (ValueError, TypeError):
            return None


class Env:
    """Bundle of index + fake client + storage + mirror + router."""

    def __init__(self, tmp_path, chunk_size=1024 * 1024, encrypt=False,
                 key="test-passphrase"):
        self.dir = tmp_path
        self.index = IndexDB(tmp_path / "index.db", FAKE_CHAT)
        self.client = FakeTelegramClient()
        self.crypto = CryptoBox(key if encrypt else "")
        self.storage = TelegramStorage(self.client, self.index, FAKE_CHAT,
                                       chunk_size, self.crypto)
        self.mirror = IndexMirror(self.client, self.index, FAKE_CHAT,
                                  debounce_s=0.0)
        self.router = CommandRouter(
            self.client, self.index, self.storage, self.mirror,
            owner_id=777, webdav_url="http://127.0.0.1:8764/dav",
            webdav_token="tok123", chunk_size=chunk_size)

    def close(self):
        self.index.close()


@pytest.fixture()
def env(tmp_path):
    e = Env(tmp_path)
    yield e
    e.close()


def run(coro):
    return asyncio.run(coro)
