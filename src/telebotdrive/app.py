"""Application assembly: long-poll bot + WebDAV server + index mirror."""

import asyncio
import logging
import os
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
        self._sync_task = None

    # -------------------------------------------------------------- assembly
    async def setup(self) -> None:
        cfg = self.cfg
        cfg.ensure_dirs()
        setup_logging(cfg.log_level, cfg.log_path)
        get_sensitive_filter().add_secret(cfg.bot_token)
        log.debug("data dir: %s", cfg.data_dir)

        self.index = IndexDB(cfg.db_path, cfg.channel_id)
        self.client = TelegramClient(cfg.bot_token, cfg.api_base,
                                     cfg.download_base, proxy=cfg.proxy)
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
        return None

    # ------------------------------------------------------------------ serve
    async def run(self) -> None:
        """Local assembly first, WebDAV server second, Telegram last.

        The drive must mount even when Telegram is unreachable (VPN off,
        no internet, boot before network): WebDAV starts immediately from
        the local index, and Telegram connects with retry/backoff in the
        background. Temporary Telegram errors never kill the process.
        """
        cfg = self.cfg
        await self.setup()

        try:
            await self.server.start()
        except OSError as exc:
            print(f"ERROR: cannot bind WebDAV to {cfg.webdav_host}:"
                  f"{cfg.webdav_port} — {exc}", file=sys.stderr)
            print("Is the port already in use? Start on another port with: "
                  "telebotdrive serve --port <port>", file=sys.stderr)
            raise SystemExit(2)
        self.mirror.start()

        await self._print_banner()
        self._register_signals()

        self._poller_task = asyncio.ensure_future(self._poll_loop())
        self._sync_task = asyncio.ensure_future(self._mirror_sync_loop())
        try:
            await self._stop.wait()
        finally:
            await self.shutdown()

    async def _print_banner(self) -> None:
        cfg = self.cfg
        proxy_note = f"\n            via proxy: {cfg.proxy}" if cfg.proxy else ""
        print()
        print("=" * 62)
        print("  TeleBotDrive  •  Telegram: connecting"
              " (retrying in background)…")
        print(f"  channel : {cfg.channel_id or 'NOT BOUND (send /bind to the bot)'}")
        print(f"  data dir: {cfg.data_dir}")
        print(f"  WebDAV  : {self.server.url}{proxy_note}")
        print(f"            user: telebotdrive  password: {self.server.token}")
        print(f"  chunks  : {cfg.chunk_size} bytes/part"
              + ("  | AES-256-GCM ON" if cfg.encrypt else ""))
        print(f"  log     : {cfg.log_path}")
        print("=" * 62)
        print("Press Ctrl+C to stop.", flush=True)

    async def _sleep_or_stop(self, seconds: float) -> bool:
        """Sleep ``seconds``; return False if a stop was requested."""
        try:
            await asyncio.wait_for(self._stop.wait(), timeout=seconds)
            return False
        except asyncio.TimeoutError:
            return True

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
        if getattr(self, "_sync_task", None):
            self._sync_task.cancel()
            try:
                await self._sync_task
            except (asyncio.CancelledError, Exception):
                pass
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
        # Phase 1: connect to Telegram with retry/backoff (server + WebDAV
        # are already running — see run()). Never exits on temporary errors.
        backoff = 5
        while not self._stop.is_set():
            try:
                me = await self.client.get_me()
                break
            except Exception as exc:
                log.warning("Telegram not reachable yet (%s); retrying in "
                            "%ds", exc, backoff)
                if not await self._sleep_or_stop(backoff):
                    return
                backoff = min(backoff * 2, 60)

        bot_username = (me or {}).get("username", "bot")
        log.info("connected as @%s", bot_username)
        print(f"\n  ✓ Telegram ready: @{bot_username} — bot commands active.",
              flush=True)

        try:
            await self.client.set_my_commands(BOT_COMMANDS)
        except Exception as exc:
            log.warning("setMyCommands failed: %s", exc)

        await self._maybe_restore_from_mirror()

        # Phase 2: long polling. getUpdates swallows network errors
        # internally and reconnects on its own.
        while not self._stop.is_set():
            try:
                updates = await self.client.get_updates(self._offset)
            except Exception as exc:
                log.warning("poll error: %s", exc)
                if not await self._sleep_or_stop(3):
                    return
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
            data = await self.mirror.pull()
            if not data:
                return
            count = self.index.restore(data, backup=True)
            # the restored dump is our new baseline: never re-push it
            self.mirror.mark_adopted(data)
            print(f"  ↺ restored index from pinned mirror ({count} files)",
              flush=True)
        except Exception as exc:
            log.debug("no mirror to restore: %s", exc)

    # ---------------------------------------------------------- mirror sync
    async def _mirror_sync_loop(self) -> None:
        """Periodically adopt changes other machines pinned to the channel
        mirror (multi-machine sync). TELEBOTDRIVE_SYNC_INTERVAL=0 disables.
        """
        try:
            interval = int(os.environ.get("TELEBOTDRIVE_SYNC_INTERVAL",
                                          "60").strip() or "60")
        except ValueError:
            interval = 60
        if interval <= 0:
            return
        while not self._stop.is_set():
            if not await self._sleep_or_stop(interval):
                return
            try:
                await self._sync_from_mirror()
            except Exception as exc:
                log.debug("mirror sync failed: %s", exc)

    async def _sync_from_mirror(self) -> None:
        """Pull the pinned index dump and adopt it when another machine
        changed it.

        Pushes happen only when the local index changed since the last
        push/adopt (tracked through the ``mirror_local_version`` meta key),
        so a machine restarting with an old local index adopts the newer
        pinned dump instead of pushing its stale state over it. When both
        sides changed, the local change is pushed first (last writer wins).
        Dumps carry a unique ``saved_at`` stamp, so version numbers from
        different machines can not collide; an unchanged channel costs one
        getChat + one small download per tick and no re-restore.
        """
        if not self.cfg.channel_id:
            return
        data = await self.mirror.pull()
        local_dirty = self.mirror.has_local_changes()
        seen = self.index.get_meta("mirror_saved_at")
        if not seen and data and not local_dirty:
            # upgraded db without a baseline: adopt the remote dump only
            # when its version is newer than the local index
            try:
                remote_ver = int(data.get("index_version", 0))
            except (TypeError, ValueError):
                remote_ver = 0
            local_dirty = remote_ver <= self.index.index_version
        stats = self.index.stats()
        has_local = bool(stats["files"] or stats["directories"])
        if local_dirty or (data is None and has_local):
            try:
                await self.mirror.push()
            except Exception as exc:
                log.debug("mirror push before sync failed: %s", exc)
            return
        if not data:
            return
        remote_at = self.mirror._dump_stamp(data)
        if remote_at == seen:
            return  # channel unchanged since the last sync
        count = self.index.restore(data, backup=False)
        # restored state == what is pinned: baseline it, never re-push
        self.mirror.mark_adopted(data)
        print(f"  ⟳ synced index from channel mirror ({count} files, "
              f"{remote_at})", flush=True)


async def serve(cfg: Config) -> None:
    app = TeleBotDriveApp(cfg)
    try:
        await app.run()
    except KeyboardInterrupt:
        pass
