"""TeleBotDrive command line interface.

    telebotdrive serve          run the bot + WebDAV server
    telebotdrive token          show/create the per-session WebDAV token
    telebotdrive ls <path>      list the index from the shell
    telebotdrive put [--force] <local> <vpath>    upload a local file
    telebotdrive get <vpath> <local>    download a file
    telebotdrive stats          index statistics
    telebotdrive sync           rebuild index from the pinned mirror
    telebotdrive check          verify bot token / channel / admin rights
    telebotdrive mount-info     print mount instructions for this OS
"""

import argparse
import asyncio
import sys
from pathlib import Path

from .utils.config import load_config
from .app import ensure_session_token


def _common_config(args) -> "object":
    cfg = load_config()
    data_dir = getattr(args, "data_dir", None)
    if data_dir:
        cfg.data_dir = Path(data_dir)
    if getattr(args, "port", None):
        cfg.webdav_port = args.port
    if getattr(args, "webdav_token", None):
        cfg.webdav_token = args.webdav_token
    if getattr(args, "host", None):
        cfg.webdav_host = args.host
    if getattr(args, "no_mirror", False):
        cfg.index_mirror = False
    return cfg


def cmd_serve(args) -> int:
    cfg = _common_config(args)
    problems = cfg.validate()
    for p in problems:
        print(f"CONFIG ERROR: {p}", file=sys.stderr)
    if problems:
        return 2
    from .app import serve
    try:
        asyncio.run(serve(cfg))
    except KeyboardInterrupt:
        pass
    return 0


def cmd_token(args) -> int:
    cfg = _common_config(args)
    cfg.ensure_dirs()
    token = ensure_session_token(cfg)
    url = f"http://{cfg.webdav_host}:{cfg.webdav_port}/dav"
    print(f"WebDAV URL : {url}")
    print(f"Username   : telebotdrive")
    print(f"Password   : {token}")
    print(f"Stored at  : {cfg.session_token_path}")
    return 0


def _open_index(cfg):
    from .index.db import IndexDB
    return IndexDB(cfg.db_path, cfg.channel_id)


def cmd_ls(args) -> int:
    cfg = _common_config(args)
    idx = _open_index(cfg)
    try:
        path = args.path or "/"
        node = idx.resolve(path)
        if node is None:
            print(f"not found: {path}", file=sys.stderr)
            return 1
        if not node["is_dir"]:
            print(f"{node['size']:>12}  {path}")
            return 0
        for r in idx.list_dir(path):
            kind = "d" if r["is_dir"] else "-"
            mark = f" [{r['part_count']} parts]" if r["chunked"] else ""
            enc = " (enc)" if r["encrypted"] else ""
            print(f"{kind} {r['size']:>12}  {r['name']}{mark}{enc}")
    finally:
        idx.close()
    return 0


def cmd_put(args) -> int:
    cfg = _common_config(args)
    if not cfg.channel_id:
        print("TELEBOTDRIVE_CHANNEL_ID is not set (bind first with /bind)",
              file=sys.stderr)
        return 2
    src = Path(args.local)
    if not src.is_file():
        print(f"no such file: {src}", file=sys.stderr)
        return 1
    from .index.db import IndexDB, BadPathError
    from .bot.client import TelegramClient
    from .storage.storage import TelegramStorage
    from .utils.crypto import CryptoBox
    idx = IndexDB(cfg.db_path, cfg.channel_id)
    try:
        try:
            vpath = idx.normalize(args.vpath)
            existing = idx.resolve(vpath)
        except BadPathError as exc:
            print(f"bad path: {exc}", file=sys.stderr)
            return 1
        if existing is not None:
            if existing["is_dir"]:
                print(f"directory exists at {vpath}", file=sys.stderr)
                return 1
            if not args.force:
                print(f"already exists: {vpath} (use --force to replace)",
                      file=sys.stderr)
                return 1
        client = TelegramClient(cfg.bot_token, cfg.api_base,
                                cfg.download_base, proxy=cfg.proxy)
        crypto = CryptoBox(cfg.encryption_key if cfg.encrypt else "")
        storage = TelegramStorage(client, idx, cfg.channel_id, cfg.chunk_size,
                                  crypto)

        async def run():
            try:
                def reader():
                    with open(src, "rb") as f:
                        while True:
                            chunk = f.read(1024 * 1024)
                            if not chunk:
                                break
                            yield chunk
                node = await storage.upload(vpath, reader(), parents=True)
                print(f"stored {vpath} ({node['size']} bytes, "
                      f"{node['part_count'] or 1} part(s))")
            finally:
                await client.close()

        asyncio.run(run())
        return 0
    finally:
        idx.close()


def cmd_get(args) -> int:
    cfg = _common_config(args)
    from .index.db import IndexDB
    from .bot.client import TelegramClient
    from .storage.storage import TelegramStorage
    from .utils.crypto import CryptoBox
    idx = IndexDB(cfg.db_path, cfg.channel_id)
    client = TelegramClient(cfg.bot_token, cfg.api_base, cfg.download_base,
                            proxy=cfg.proxy)
    crypto = CryptoBox(cfg.encryption_key if cfg.encrypt else "")
    storage = TelegramStorage(client, idx, cfg.channel_id, cfg.chunk_size,
                              crypto)

    async def run():
        try:
            import hashlib
            sha = hashlib.sha256()
            total = 0
            with open(args.local, "wb") as f:
                async for chunk in storage.download_stream(args.vpath):
                    sha.update(chunk)
                    total += len(chunk)
                    f.write(chunk)
            print(f"saved {args.local} ({total} bytes, "
                  f"sha256 {sha.hexdigest()[:16]}…)")
        finally:
            await client.close()
            idx.close()

    asyncio.run(run())
    return 0


def cmd_stats(args) -> int:
    cfg = _common_config(args)
    idx = _open_index(cfg)
    try:
        for k, v in idx.stats().items():
            print(f"{k}: {v}")
    finally:
        idx.close()
    return 0


def cmd_sync(args) -> int:
    cfg = _common_config(args)
    if not cfg.channel_id:
        print("TELEBOTDRIVE_CHANNEL_ID is not set", file=sys.stderr)
        return 2
    from .index.db import IndexDB
    from .bot.client import TelegramClient
    from .storage.mirror import IndexMirror

    async def run():
        idx = IndexDB(cfg.db_path, cfg.channel_id)
        client = TelegramClient(cfg.bot_token, cfg.api_base,
                                cfg.download_base, proxy=cfg.proxy)
        try:
            mirror = IndexMirror(client, idx, cfg.channel_id)
            count = await mirror.restore()
            print(f"index rebuilt from pinned mirror: {count} file(s)")
        finally:
            await client.close()
            idx.close()

    asyncio.run(run())
    return 0


def cmd_check(args) -> int:
    cfg = _common_config(args)
    problems = cfg.validate()
    for p in problems:
        print(f"CONFIG ERROR: {p}", file=sys.stderr)
    if problems:
        return 2

    async def run():
        from .bot.client import TelegramClient
        client = TelegramClient(cfg.bot_token, cfg.api_base,
                                cfg.download_base, proxy=cfg.proxy)
        try:
            me = await client.get_me()
            print(f"bot: @{me.get('username')} (id {me['id']}) — OK")
            if cfg.channel_id:
                chat = await client.get_chat(cfg.channel_id)
                print(f"channel: {chat.get('title')} "
                      f"({chat.get('type')}) — OK")
                member = await client.get_chat_member(cfg.channel_id,
                                                      client.bot_id)
                status = member.get("status")
                print(f"bot status in channel: {status}")
                if status not in ("administrator", "creator"):
                    print("WARNING: bot must be an administrator with "
                          "post/edit/delete/pin rights", file=sys.stderr)
                    return 1
            else:
                print("channel: not set (send /bind to the bot, then add "
                      "TELEBOTDRIVE_CHANNEL_ID to .env)")
            return 0
        finally:
            await client.close()

    return asyncio.run(run())


def cmd_doctor(args) -> int:
    from .doctor import run_checks, format_results, doctor_exit_code
    cfg = _common_config(args)
    results = asyncio.run(run_checks(cfg, offline=args.offline))
    print(format_results(results))
    return doctor_exit_code(results)


def cmd_mount_info(args) -> int:
    cfg = _common_config(args)
    from .mount.helpers import (mount_instructions_windows,
                                mount_instructions_linux,
                                mount_instructions_rclone)
    token = ensure_session_token(cfg)
    url = f"http://{cfg.webdav_host}:{cfg.webdav_port}/dav"
    if sys.platform.startswith("win"):
        print(mount_instructions_windows(url, token))
    elif sys.platform.startswith("linux") or sys.platform == "darwin":
        print(mount_instructions_linux(url, token))
    print(mount_instructions_rclone(url, token))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="telebotdrive",
        description="Telegram-backed virtual drive (Bot API + WebDAV)")
    p.add_argument("--data-dir", help="state directory (default ~/.telebotdrive)")
    sub = p.add_subparsers(dest="cmd")

    sp = sub.add_parser("serve", help="run bot + WebDAV server")
    sp.add_argument("--host", default=None)
    sp.add_argument("--port", type=int, default=None)
    sp.add_argument("--token", dest="webdav_token", default=None,
                    help="fixed WebDAV session token")
    sp.add_argument("--no-mirror", action="store_true",
                    help="disable pinned-index mirroring")
    sp.set_defaults(func=cmd_serve)

    sp = sub.add_parser("token", help="show/create WebDAV session token")
    sp.add_argument("--port", type=int, default=None)
    sp.set_defaults(func=cmd_token)

    sp = sub.add_parser("ls", help="list index contents")
    sp.add_argument("path", nargs="?", default="/")
    sp.set_defaults(func=cmd_ls)

    sp = sub.add_parser("put", help="upload a local file")
    sp.add_argument("local")
    sp.add_argument("vpath")
    sp.add_argument("--force", action="store_true",
                    help="replace the file if it already exists")
    sp.set_defaults(func=cmd_put)

    sp = sub.add_parser("get", help="download a file")
    sp.add_argument("vpath")
    sp.add_argument("local")
    sp.set_defaults(func=cmd_get)

    sp = sub.add_parser("stats", help="index statistics")
    sp.set_defaults(func=cmd_stats)

    sp = sub.add_parser("sync", aliases=["rebuild"],
                        help="rebuild index from the pinned mirror")
    sp.set_defaults(func=cmd_sync)

    sp = sub.add_parser("check", help="verify bot token / channel / rights")
    sp.set_defaults(func=cmd_check)

    sp = sub.add_parser("doctor",
                        help="diagnose the installation (env, proxy, "
                             "telegram, mounts)")
    sp.add_argument("--offline", action="store_true",
                    help="skip checks that need network access")
    sp.set_defaults(func=cmd_doctor)

    sp = sub.add_parser("mount-info", help="print mount instructions")
    sp.add_argument("--port", type=int, default=None)
    sp.set_defaults(func=cmd_mount_info)

    return p


def _make_stdio_tolerant() -> None:
    """Never crash on console encoding.

    CLI output contains a few non-ASCII decorations (em dash, ellipsis,
    check mark, hint arrow). When stdout/stderr is a pipe with a legacy
    Windows code page (e.g. cp1252), print() would raise
    UnicodeEncodeError mid-run. Reconfigure with errors="replace" so
    unsupported glyphs become '?' instead of aborting the command.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(errors="replace")
        except (ValueError, OSError):  # pragma: no cover - exotic streams
            pass


def main(argv=None) -> int:
    _make_stdio_tolerant()
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "cmd", None):
        parser.print_help()
        return 0
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
