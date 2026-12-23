#!/usr/bin/env python3
"""TeleBotDrive live smoke test against the real Telegram Bot API.

Prerequisites (all from environment, no hardcoded secrets):
    TELEGRAM_BOT_TOKEN          bot token from @BotFather   (required)
    TELEBOTDRIVE_CHANNEL_ID     private channel id where the bot is admin
                                (required for stages 2-4; run /bind first)
    TELEBOTDRIVE_RUN_BIG=1      also upload a ~55 MB file (>50 MB chunk test)

Stages:
    1. connectivity   - getMe, webhook check
    2. channel        - getChat + admin rights of the bot
    3. small files    - upload / download / copy / move / delete via the
                        same storage layer the bot and WebDAV use
    4. big file       - chunked upload >50 MB, reassembly, sha256 check
    5. mirror         - pinned index dump push + restore

Usage:
    python scripts/smoke_test.py            # stages 1 (+2-5 if channel set)
    TELEBOTDRIVE_RUN_BIG=1 python scripts/smoke_test.py
"""

import asyncio
import hashlib
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from telebotdrive.bot.client import TelegramClient  # noqa: E402
from telebotdrive.index.db import IndexDB  # noqa: E402
from telebotdrive.storage.mirror import IndexMirror  # noqa: E402
from telebotdrive.storage.storage import TelegramStorage  # noqa: E402
from telebotdrive.utils.config import load_config  # noqa: E402
from telebotdrive.utils.crypto import CryptoBox  # noqa: E402

PASS, FAIL = [], []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}"
          + (f" - {detail}" if detail else ""))
    return ok


def random_bytes(n: int, seed: int = 42) -> bytes:
    import random
    rng = random.Random(seed)
    return rng.randbytes(n)


def reader(data: bytes):
    for i in range(0, len(data), 1024 * 1024):
        yield data[i:i + 1024 * 1024]


async def main() -> int:
    cfg = load_config()
    if not cfg.bot_token:
        print("TELEGRAM_BOT_TOKEN is required")
        return 2

    client = TelegramClient(cfg.bot_token, cfg.api_base, cfg.download_base,
                            proxy=cfg.proxy)
    tmp = Path(os.environ.get("TELEBOTDRIVE_SMOKE_DIR", "/tmp/tbd-smoke"))
    tmp.mkdir(parents=True, exist_ok=True)
    index = IndexDB(tmp / "smoke-index.db", cfg.channel_id)
    storage = TelegramStorage(client, index, cfg.channel_id, cfg.chunk_size,
                              CryptoBox(""))
    mirror = IndexMirror(client, index, cfg.channel_id)

    try:
        # ---- stage 1: connectivity -------------------------------------
        print("\n[1] connectivity")
        try:
            me = await client.get_me()
            check("getMe", True, f"@{me.get('username')}")
        except Exception as exc:
            check("getMe", False, str(exc))
            return 1
        try:
            wh = await client.api("getWebhookInfo")
            check("no webhook conflict", not wh.get("url"),
                  wh.get("url") or "polling OK")
        except Exception as exc:
            check("webhook info", False, str(exc))

        if not cfg.channel_id:
            print("\nNo TELEBOTDRIVE_CHANNEL_ID set - bind a channel with "
                  "/bind first, then re-run for stages 2-5.")
            return 0 if not FAIL else 1

        # ---- stage 2: channel & rights ---------------------------------
        print("\n[2] storage channel")
        try:
            chat = await client.get_chat(cfg.channel_id)
            check("getChat", True,
                  f"{chat.get('title')} ({chat.get('type')})")
        except Exception as exc:
            check("getChat", False, str(exc))
            return 1
        try:
            member = await client.get_chat_member(cfg.channel_id,
                                                  client.bot_id)
            status = member.get("status")
            check("bot is admin in channel",
                  status in ("administrator", "creator"), status)
        except Exception as exc:
            check("bot is admin in channel", False, str(exc))

        # ---- stage 3: small file lifecycle ------------------------------
        print("\n[3] small-file lifecycle")
        data = random_bytes(1024 * 333)
        sha = hashlib.sha256(data).hexdigest()
        await storage.delete_path("/smoke") if index.resolve("/smoke") \
            else None
        node = await storage.upload("/smoke/small.bin", reader(data),
                                    parents=True)
        check("upload small file", node["size"] == len(data))
        buf = bytearray()
        async for chunk in storage.download_stream("/smoke/small.bin"):
            buf.extend(chunk)
        check("download roundtrip", bytes(buf) == data)
        check("sha256 matches", node["sha256"] == sha)

        await storage.copy_path("/smoke/small.bin", "/smoke/copy.bin")
        cp = index.resolve("/smoke/copy.bin")
        check("copy creates new messages",
              cp is not None and cp["message_id"] != node["message_id"])

        await storage.move_path("/smoke/copy.bin", "/smoke/moved.bin")
        check("move (index-level)",
              index.resolve("/smoke/moved.bin") is not None
              and index.resolve("/smoke/copy.bin") is None)

        n = await storage.delete_path("/smoke/moved.bin")
        check("delete removes index + messages", n == 1)

        # ---- stage 4: big file (>50 MB chunked) --------------------------
        print("\n[4] big file chunking")
        big_mb = 55
        if os.environ.get("TELEBOTDRIVE_RUN_BIG") == "1":
            big = random_bytes(big_mb * 1024 * 1024, seed=7)
            t0 = time.time()
            bnode = await storage.upload("/smoke/big.bin", reader(big),
                                         parents=True)
            dt = time.time() - t0
            parts = bnode["part_count"]
            check(f"upload {big_mb} MB in {parts} chunks ({dt:.1f}s)",
                  bnode["chunked"] == 1 and bnode["size"] == len(big))
            buf = bytearray()
            async for chunk in storage.download_stream("/smoke/big.bin"):
                buf.extend(chunk)
            check("chunk reassembly matches",
                  hashlib.sha256(bytes(buf)).hexdigest() ==
                  hashlib.sha256(big).hexdigest())
            await storage.delete_path("/smoke/big.bin")
        else:
            # small chunk size -> simulate chunking quickly (4 x 2 MB)
            cfg_chunk = storage.chunk_size
            storage.chunk_size = 2 * 1024 * 1024
            data4 = random_bytes(4 * 2 * 1024 * 1024 + 1024, seed=7)
            n4 = await storage.upload("/smoke/multi.bin", reader(data4),
                                      parents=True)
            check("multi-part upload (simulated)",
                  n4["chunked"] == 1 and n4["part_count"] >= 3)
            buf = bytearray()
            async for chunk in storage.download_stream("/smoke/multi.bin"):
                buf.extend(chunk)
            check("multi-part reassembly",
                  hashlib.sha256(bytes(buf)).hexdigest() ==
                  hashlib.sha256(data4).hexdigest())
            storage.chunk_size = cfg_chunk
            await storage.delete_path("/smoke/multi.bin")

        # ---- stage 5: index mirror ---------------------------------------
        print("\n[5] index mirror (pinned message)")
        try:
            mid = await mirror.push()
            check("push pinned index dump", mid is not None,
                  f"message {mid}")
            count = await mirror.restore()
            check("restore from pinned dump", count >= 1,
                  f"{count} files")
        except Exception as exc:
            check("mirror roundtrip", False, str(exc))

        # cleanup smoke folder
        try:
            await storage.delete_path("/smoke")
        except Exception:
            pass
    finally:
        await client.close()
        index.close()

    print(f"\n===== {len(PASS)} passed, {len(FAIL)} failed =====")
    if FAIL:
        print("failed:", ", ".join(FAIL))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
