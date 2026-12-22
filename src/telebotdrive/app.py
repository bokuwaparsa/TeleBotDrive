"""Application assembly: long-poll bot + WebDAV server + index mirror."""

import asyncio
import logging
import secrets
import sys
from pathlib import Path

from .bot.client import TelegramClient
from .bot.commands import CommandRouter, HELP_TEXT
from .index.db import IndexDB
from .storage.storage import TelegramStorage
from .storage.mirror import IndexMirror
from .utils.config import Config
from .utils.crypto import CryptoBox
from .utils.logging import setup_logging, get_sensitive_filter
from .webdav.server import WebDAVServer

__all__ = ["TeleBotDriveApp"]

log = logging.getLogger("telebotdrive.app")

BOT_COMMANDS = [
    {"command": "start", "description": "welcome & help"},
    {"command": "bind", "description": "connect your storage channel"},
    {"command": "ls", "description": "list a folder"},
    {"command": "mkdir", "description": "create folder"},
    {"command": "upload", "description": "store a replied-to file"},
    {"command": "get", "description": "retrieve a file"},
    {"command": "info", "description": "details about a path"},
    {"command": "rm", "description": "delete file or folder"},
    {"command": "mv", "description": "move / rename"},
    {"command": "cp", "description": "copy"},
    {"command": "stats", "description": "index statistics"},
    {"command": "sync", "description": "rebuild index from pinned mirror"},
    {"command": "token", "description": "show WebDAV mount credentials"},
]


def ensure_session_token(cfg: Config) -> str:
    """Use configured token, else load/create <data_dir>/session-token."""
    if cfg.webdav_token:
        return cfg.webdav_token
    path = cfg.session_token_path
    cfg.ensure_dirs()
    if path.exists():
        token = path.read_text(encoding="utf-8").strip()
        if token:
            return token
    token = secrets.token_urlsafe(24)
    path.write_text(token, encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return token


class TeleBotDriveApp:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.index = None
        self.client = None
        self.storage = None
        self.mirror = None
        self.server = None
        self.router = None
        self._stop = asyncio.Event()
        self._offset = 0

    # -------------------------------------------------------------- assembly
    async def setup(self) -> None:
        cfg = self.cfg
        cfg.ensure_dirs()
        setup_logging(cfg.log_level, cfg.log_path)
        get_sensitive_filter().add_secret(cfg.bot_token)
        log.debug("data dir: %s", cfg.data_dir)

        self.index = IndexDB(cfg.db_path, cfg.channel_id)
        self.client = TelegramClient(cfg.bot_token, cfg.api_base,
                                     cfg.download_base)
        crypto = CryptoBox(cfg.encryption_key if cfg.encrypt else "")
        self.storage = TelegramStorage(self.client, self.index,
                                       cfg.channel_id, cfg.chunk_size, crypto)
        self.mirror = IndexMirror(self.client, self.index, cfg.channel_id)

        token = ensure_session_token(cfg)
        url = f"http://{cfg.webdav_host}:{cfg.webdav_port}/dav"
        self.router = CommandRouter(
            self.client, self.index, self.storage, self.mirror,
            owner_id=cfg.owner_id, webdav_url=url, webdav_token=token,
            chunk_size=cfg.chunk_size)
        self.server = WebDAVServer(self.index, self.storage, cfg.webdav_host,
                                   cfg.webdav_port, token)
        self.server.storage_index_changed_hook = self.mirror.mark_dirty

        me = await self.client.get_me()
        log.info("connected as @%s", me.get("username"))
        return me

    # ------------------------------------------------------------------ serve
    async def run(self) -> None:
        cfg = self.cfg
        me = await self.setup()
        username = me.get("username", "bot")

        await self.server.start()
        self.mirror.start()
        try:
            await self.client.set_my_commands(BOT_COMMANDS)
        except Exception as exc:
            log.warning("setMyCommands failed: %s", exc)

        await self._maybe_restore_from_mirror()

        self._print_banner(username)

        self._poller_task = asyncio.ensure_future(self._poll_loop())
        self._register_signals()
        try:
            await self._stop.wait()
        finally:
            await self.shutdown()

    def _print_banner(self, username: str) -> None:
        cfg = self.cfg
        print()
        print("=" * 62)
        print(f"  TeleBotDrive  •  bot: @{username}")
        print(f"  channel : {cfg.channel_id or 'NOT BOUND (send /bind to the bot)'}")
        print(f"  data dir: {cfg.data_dir}")
        print(f"  WebDAV  : {self.server.url}")
        print(f"            user: telebotdrive  password: {self.server.token}")
        print(f"  chunks  : {cfg.chunk_size} bytes/part"
              + ("  | AES-256-GCM ON" if cfg.encrypt else ""))
        print(f"  log     : {cfg.log_path}")
        print("=" * 62)
        print("Press Ctrl+C to stop.")

    def _register_signals(self) -> None:
        import signal
        loop = asyncio.get_event_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, self._stop.set)
            except (NotImplementedError, RuntimeError):
                pass

    async def shutdown(self) -> None:
        log.info("shutting down…")
        if getattr(self, "_poller_task", None):
            self._poller_task.cancel()
            try:
                await self._poller_task
            except (asyncio.CancelledError, Exception):
                pass
        try:
            await self.mirror.close()
        except Exception:
            pass
        try:
            await self.server.stop()
        except Exception:
            pass
        try:
            await self.client.close()
        except Exception:
            pass
        try:
            self.index.close()
        except Exception:
            pass

    # ---------------------------------------------------------------- polling
    async def _poll_loop(self) -> None:
        while not self._stop.is_set():
            try:
                updates = await self.client.get_updates(self._offset)
            except Exception as exc:
                log.warning("poll error: %s", exc)
                await asyncio.sleep(3)
                continue
            for upd in updates:
                self._offset = max(self._offset, upd.get("update_id", 0)) + 1
                try:
                    await self.router.handle_update(upd)
                except Exception:
                    log.exception("update handler failed")

    # ---------------------------------------------------------- boot restore
    async def _maybe_restore_from_mirror(self) -> None:
        """If this machine has an empty index but the channel carries a
        pinned dump, adopt it (multi-machine sync / recovery)."""
        if not self.cfg.channel_id:
            return
        stats = self.index.stats()
        if stats["files"] or stats["directories"]:
            return
        try:
            count = await self.mirror.restore(backup=True)
            print(f"  ↺ restored index from pinned mirror ({count} files)")
        except Exception as exc:
            log.debug("no mirror to restore: %s", exc)


async def serve(cfg: Config) -> None:
    app = TeleBotDriveApp(cfg)
    try:
        await app.run()
    except KeyboardInterrupt:
        pass
