"""Telegram bot command handlers (/start /bind /ls /upload /get /mkdir /rm
/mv /cp /info /stats /sync /token /help /unbind).

The router is transport-agnostic: updates come from the long-poll loop in
``app.py``, file transfer goes through :class:`TelegramStorage`, metadata
through :class:`IndexDB`. A fake client + fake update objects let tests
drive every command offline.
"""

import html
import shlex
from typing import Optional

from ..bot.client import TelegramClient
from ..index.db import IndexDB, NotFoundError, AlreadyExistsError
from ..storage.storage import TelegramStorage
from ..storage.mirror import IndexMirror
from ..utils.config import normalize_channel_id

__all__ = ["CommandRouter", "human_bytes"]

SEND_SAFE_TOTAL = 45 * 1024 * 1024  # reassemble limit for /get


def human_bytes(n: float) -> str:
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(n) < 1024 or unit == "TiB":
            return (f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B")
        n /= 1024.0
    return f"{n:.1f} TiB"


HELP_TEXT = """🤖 <b>TeleBotDrive</b> — your Telegram-backed virtual drive

<b>Setup</b>
1. Create a <b>private channel</b> (e.g. "My Drive").
2. Add this bot as an <b>administrator</b> with permissions: post messages, edit messages, delete messages, pin messages.
3. Send <code>/bind</code> here, or forward any message from the channel to this chat, or post <code>/bind</code> inside the channel.

<b>Commands</b>
/bind — connect this bot to your storage channel
/unbind — disconnect
/ls [path] — list a folder
/mkdir &lt;path&gt; — create folder (parents auto-created)
/upload [path] — reply to a file/photo/video to store it
/get &lt;path&gt; — retrieve a file
/info &lt;path&gt; — storage details for a path
/rm &lt;path&gt; — delete a file or folder (recursive)
/mv &lt;src&gt; &lt;dst&gt; — move or rename
/cp &lt;src&gt; &lt;dst&gt; — copy
/stats — index statistics
/sync — rebuild index from pinned mirror
/token — show WebDAV mount credentials

<b>Mounting</b> — this drive also mounts as a native folder:
• Windows: <code>scripts\\mount_windows.ps1</code> (net use / rclone+WinFsp)
• Linux: <code>scripts/mount_linux.sh</code> (davfs2 / rclone+FUSE)
Files >50 MB are chunked transparently; AES-256 encryption is optional.
"""


class CommandRouter:
    def __init__(self, client: TelegramClient, index: IndexDB,
                 storage: TelegramStorage, mirror: IndexMirror,
                 owner_id: Optional[int] = None,
                 webdav_url: str = "", webdav_token: str = "",
                 chunk_size: int = 16 * 1024 * 1024):
        self.client = client
        self.index = index
        self.storage = storage
        self.mirror = mirror
        self.owner_id = owner_id or index.get_meta("owner_id", "") or None
        if isinstance(self.owner_id, str) and self.owner_id.isdigit():
            self.owner_id = int(self.owner_id)
        self.webdav_url = webdav_url
        self.webdav_token = webdav_token
        self.chunk_size = chunk_size

    # ------------------------------------------------------------- utilities
    def _changed(self) -> None:
        self.mirror.mark_dirty()

    @staticmethod
    def _chat_id(msg: dict) -> Optional[int]:
        chat = msg.get("chat") or {}
        return chat.get("id")

    def _allowed(self, msg: dict, chat_id: int) -> bool:
        """Owner / channel gating (used by external callers)."""
        if self.owner_id is None:
            return True
        return chat_id == self.owner_id or chat_id == self.storage.chat_id

    # ---------------------------------------------------------------- updates
    async def handle_update(self, update: dict) -> None:
        msg = update.get("message") or update.get("channel_post")
        if not msg:
            return
        chat_id = self._chat_id(msg)
        if chat_id is None:
            return

        # auto-bind: forwarded from a channel, or command inside the channel
        fwd = msg.get("forward_from_chat") or {}
        text = msg.get("text") or msg.get("caption") or ""

        # document with caption "/upload ..." → direct store
        doc = msg.get("document")
        if doc is not None and text.strip().lower().startswith("/upload"):
            await self.cmd_upload(msg, chat_id, text)
            return

        if not text.strip():
            # forwarded file without caption and not a command → hint
            if fwd or any(k in msg for k in
                          ("document", "photo", "video", "audio", "voice")):
                await self.client.send_message(
                    chat_id, "Tip: reply to this message with "
                    "<code>/upload [path]</code> to store it in your drive.",
                    parse_mode="HTML")
            return

        parts = text.strip().split()
        first = parts[0].split("@", 1)[0].lower()
        if not first.startswith("/"):
            return
        cmd = first[1:]
        handler = getattr(self, f"cmd_{cmd}", None)
        if handler is None:
            await self.client.send_message(
                chat_id, f"Unknown command /{cmd} — try /help")
            return
        try:
            await handler(msg, chat_id, text)
        except Exception as exc:  # noqa: BLE001
            await self.client.send_message(
                chat_id, f"⚠️ Error: {html.escape(str(exc))}")

    # ------------------------------------------------------------------ bind
    async def cmd_start(self, msg, chat_id, text):
        await self.client.send_message(chat_id, HELP_TEXT, parse_mode="HTML")

    async def cmd_help(self, msg, chat_id, text):
        await self.client.send_message(chat_id, HELP_TEXT, parse_mode="HTML")

    async def cmd_bind(self, msg, chat_id, text):
        args = text.strip().split(maxsplit=1)
        arg = args[1].strip() if len(args) > 1 else ""
        chat_type = (msg.get("chat") or {}).get("type")

        if chat_type == "channel":
            # /bind posted inside the channel itself
            await self._try_bind(chat_id, chat_id)
            return

        if arg:
            candidate = arg
            if candidate.startswith("https://t.me/") or \
                    candidate.startswith("t.me/"):
                if "/+" in candidate or "joinchat" in candidate:
                    await self.client.send_message(
                        chat_id,
                        "Invite links can't be resolved by bots.\n"
                        "1. Add the bot as <b>admin</b> to the channel.\n"
                        "2. Then forward any message from the channel here, "
                        "or send <code>/bind -100XXXXXXXXXX</code>.",
                        parse_mode="HTML")
                    return
                candidate = "@" + candidate.split("t.me/")[-1].lstrip("@")
            if candidate.startswith("@"):
                await self._try_bind(chat_id, candidate)
                return
            try:
                cid = normalize_channel_id(int(candidate))
            except ValueError:
                await self.client.send_message(
                    chat_id, "Usage: <code>/bind -1001234567890</code> "
                    "(numeric channel id) or <code>/bind @channelname</code>",
                    parse_mode="HTML")
                return
            await self._try_bind(chat_id, cid)
            return

        fwd = msg.get("forward_from_chat") or {}
        if fwd.get("id") and fwd.get("type") in ("channel", "supergroup"):
            await self._try_bind(chat_id, fwd["id"])
            return

        await self.client.send_message(
            chat_id,
            "<b>Binding your storage channel</b>\n\n"
            "1. Create a <b>private channel</b> in Telegram.\n"
            "2. Add this bot as an <b>administrator</b> with: post, edit, "
            "delete and pin message permissions.\n"
            "3. Do one of:\n"
            "   • forward any message from that channel to this chat\n"
            "   • send <code>/bind -100XXXXXXXXXX</code>\n"
            "   • post <code>/bind</code> inside the channel itself",
            parse_mode="HTML")

    async def _try_bind(self, chat_id, target) -> None:
        try:
            info = await self.client.get_chat(target)
        except Exception as exc:
            await self.client.send_message(
                chat_id, f"❌ Can't access that chat ({html.escape(str(exc))}). "
                "Make sure the bot was added as an <b>administrator</b>.",
                parse_mode="HTML")
            return
        ctype = info.get("type")
        title = html.escape(info.get("title") or str(target))
        if ctype not in ("channel", "supergroup"):
            await self.client.send_message(
                chat_id, "❌ Please bind a <b>channel</b> (or supergroup), "
                f"not a {ctype} chat.", parse_mode="HTML")
            return
        try:
            member = await self.client.get_chat_member(info["id"],
                                                       self.client.bot_id)
            status = member.get("status")
        except Exception:
            status = "unknown"
        real_id = info["id"]
        self.index.set_channel_id(real_id)
        self.index.set_meta("channel_title", info.get("title") or "")
        self.storage.chat_id = real_id
        self.mirror.chat_id = real_id
        if self.owner_id is None:
            self.owner_id = chat_id
            self.index.set_meta("owner_id", str(chat_id))
        rights = ""
        if status not in ("administrator", "creator", "unknown"):
            rights = ("\n⚠️ Bot is not an administrator there yet — add it "
                      "with post/edit/delete/pin permissions.")
        await self.client.send_message(
            chat_id,
            f"✅ Bound to <b>{title}</b> (<code>{real_id}</code>).{rights}\n"
            "Upload something with <code>/upload</code>, or mount the drive "
            "via WebDAV (see /token).",
            parse_mode="HTML")

    async def cmd_unbind(self, msg, chat_id, text):
        self.index.set_channel_id(0)
        self.storage.chat_id = None
        self.mirror.chat_id = None
        self.index.set_meta("mirror_message_id", "")
        await self.client.send_message(chat_id, "Unbound. Use /bind again.")

    # ------------------------------------------------------------------- ls
    async def cmd_ls(self, msg, chat_id, text):
        if not self._require_bind(chat_id):
            return
        path = self._arg(text, "/ls") or "/"
        node = self.index.resolve(path)
        if node is None:
            await self.client.send_message(chat_id, f"Not found: {path}")
            return
        if not node["is_dir"]:
            size = human_bytes(node["size"])
            await self.client.send_message(
                chat_id, f"📄 {html.escape(path)} — {size}")
            return
        rows = self.index.list_dir(path)
        if not rows:
            await self.client.send_message(
                chat_id, f"📁 {html.escape(path)} — empty folder")
            return
        lines = []
        for r in rows[:100]:
            if r["is_dir"]:
                lines.append(f"📁 {html.escape(r['name'])}/")
            else:
                mark = " 🧩" if r["chunked"] else ""
                lines.append(f"📄 {html.escape(r['name'])} "
                             f"({human_bytes(r['size'])}){mark}")
        if len(rows) > 100:
            lines.append(f"… and {len(rows) - 100} more")
        await self.client.send_message(
            chat_id, f"📁 <b>{html.escape(path)}</b>\n" + "\n".join(lines),
            parse_mode="HTML")

    # ---------------------------------------------------------------- mkdir
    async def cmd_mkdir(self, msg, chat_id, text):
        if not self._require_bind(chat_id):
            return
        path = self._arg(text, "/mkdir")
        if not path:
            await self.client.send_message(
                chat_id, "Usage: <code>/mkdir /photos/2026</code>",
                parse_mode="HTML")
            return
        self.index.mkdir(path, parents=True)
        self._changed()
        await self.client.send_message(chat_id,
                                       f"📁 Created {html.escape(path)}",
                                       parse_mode="HTML")

    # --------------------------------------------------------------- upload
    async def cmd_upload(self, msg, chat_id, text):
        if not self._require_bind(chat_id):
            return
        target_src = msg.get("reply_to_message") or msg
        source = self._extract_file(target_src)
        if source is None:
            await self.client.send_message(
                chat_id, "Reply to a file/photo/video with "
                "<code>/upload [path]</code>, or send a document with "
                "caption <code>/upload [path]</code>.", parse_mode="HTML")
            return
        arg = self._arg(text, "/upload")
        if not arg:
            arg = "/" + (source["name"] or "file.bin")
        await self.client.send_message(
            chat_id, f"⏳ Uploading <b>{html.escape(arg)}</b> "
            f"({human_bytes(source['size'])})…", parse_mode="HTML")
        stream = self.client.download_file(source["file_id"])
        node = await self.storage.upload(arg, stream, mime=source["mime"],
                                         parents=True)
        self._changed()
        parts = f", {node['part_count']} parts" if node["chunked"] else ""
        await self.client.send_message(
            chat_id,
            f"✅ Stored <b>{html.escape(arg)}</b> "
            f"({human_bytes(node['size'])}{parts})",
            parse_mode="HTML")

    @staticmethod
    def _extract_file(msg) -> Optional[dict]:
        if not msg:
            return None
        doc = msg.get("document")
        if doc:
            return {"file_id": doc["file_id"],
                    "name": doc.get("file_name") or "file.bin",
                    "size": doc.get("file_size") or 0,
                    "mime": doc.get("mime_type")}
        for key, name_field, kind in (("photo", None, "photo.jpg"),
                                      ("video", "file_name", "video.mp4"),
                                      ("audio", "file_name", "audio.mp3"),
                                      ("voice", None, "voice.ogg")):
            media = msg.get(key)
            if media:
                if isinstance(media, list):  # photo sizes → largest
                    media = media[-1]
                return {"file_id": media["file_id"],
                        "name": media.get(name_field) or kind,
                        "size": media.get("file_size") or 0,
                        "mime": media.get("mime_type")}
        return None

    # ------------------------------------------------------------------ get
    async def cmd_get(self, msg, chat_id, text):
        if not self._require_bind(chat_id):
            return
        path = self._arg(text, "/get")
        if not path:
            await self.client.send_message(
                chat_id, "Usage: <code>/get /docs/report.pdf</code>",
                parse_mode="HTML")
            return
        node = self.index.resolve(path)
        if node is None or node["is_dir"]:
            await self.client.send_message(chat_id, f"Not found: {path}")
            return
        name = node["name"]
        if not node["chunked"]:
            if not node["file_id"]:
                # zero-byte file: metadata-only node, nothing to re-send
                await self.client.send_message(
                    chat_id, f"📄 {html.escape(name)} is empty (0 bytes)")
                return
            await self.client.send_document_by_id(chat_id, node["file_id"],
                                                  name)
            return
        if node["size"] <= SEND_SAFE_TOTAL:
            await self.client.send_message(
                chat_id, f"⏳ Reassembling {html.escape(name)} "
                f"({node['part_count']} parts)…", parse_mode="HTML")
            await self.client.send_document(
                chat_id, self.storage.download_stream(path), name)
            return
        # too big to re-send as one document: deliver parts
        await self.client.send_message(
            chat_id,
            f"📦 {html.escape(name)} is {human_bytes(node['size'])} "
            f"({node['part_count']} parts). Sending parts — recombine with:\n"
            "Windows: <code>copy /b part1+part2 file</code>\n"
            "Linux/macOS: <code>cat part1 part2 > file</code>",
            parse_mode="HTML")
        for ref in self.index.message_refs(node):
            await self.client.send_document_by_id(chat_id, ref["file_id"])
        await self.client.send_message(chat_id, "✅ All parts sent.")

    # ------------------------------------------------------------ rm/mv/cp
    async def cmd_rm(self, msg, chat_id, text):
        if not self._require_bind(chat_id):
            return
        path = self._arg(text, "/rm")
        if not path:
            await self.client.send_message(
                chat_id, "Usage: <code>/rm /docs/old.txt</code>",
                parse_mode="HTML")
            return
        n = await self.storage.delete_path(path)
        self._changed()
        await self.client.send_message(
            chat_id, f"🗑 Deleted {html.escape(path)} ({n} file(s))",
            parse_mode="HTML")

    async def cmd_mv(self, msg, chat_id, text):
        if not self._require_bind(chat_id):
            return
        try:
            src, dst = self._two_args(text, "/mv")
        except ValueError:
            await self.client.send_message(
                chat_id, "Usage: <code>/mv /old.txt /docs/new.txt</code>",
                parse_mode="HTML")
            return
        await self.storage.move_path(src, dst)
        self._changed()
        await self.client.send_message(
            chat_id, f"↔️ Moved {html.escape(src)} → {html.escape(dst)}",
            parse_mode="HTML")

    async def cmd_cp(self, msg, chat_id, text):
        if not self._require_bind(chat_id):
            return
        try:
            src, dst = self._two_args(text, "/cp")
        except ValueError:
            await self.client.send_message(
                chat_id, "Usage: <code>/cp /a.txt /docs/b.txt</code>",
                parse_mode="HTML")
            return
        await self.storage.copy_path(src, dst)
        self._changed()
        await self.client.send_message(
            chat_id, f"📋 Copied {html.escape(src)} → {html.escape(dst)}",
            parse_mode="HTML")

    # ------------------------------------------------------------ info/stats
    async def cmd_info(self, msg, chat_id, text):
        if not self._require_bind(chat_id):
            return
        path = self._arg(text, "/info") or "/"
        node = self.index.resolve(path)
        if node is None:
            await self.client.send_message(chat_id, f"Not found: {path}")
            return
        lines = [f"<b>{html.escape(path)}</b>",
                 f"type: {'folder' if node['is_dir'] else 'file'}"]
        if not node["is_dir"]:
            lines.append(f"size: {human_bytes(node['size'])} "
                         f"({node['size']} bytes)")
            lines.append(f"mime: {node['mime'] or '—'}")
            lines.append(f"modified: {node['modified_at']}")
            if node["sha256"]:
                lines.append(f"sha256: {node['sha256'][:16]}…")
            if node["chunked"]:
                lines.append(f"chunked: yes — {node['part_count']} parts × "
                             f"{human_bytes(node['part_size'] or 0)}")
            if node["encrypted"]:
                lines.append("encrypted: AES-256-GCM 🔐")
            refs = self.index.message_refs(node)
            for ref in refs[:5]:
                lines.append(f"  part {ref['part']}: message "
                             f"{ref['message_id']}")
            if len(refs) > 5:
                lines.append(f"  … {len(refs) - 5} more parts")
        else:
            rows = self.index.list_dir(path)
            lines.append(f"children: {len(rows)}")
        await self.client.send_message(chat_id, "\n".join(lines),
                                       parse_mode="HTML")

    async def cmd_stats(self, msg, chat_id, text):
        if not self._require_bind(chat_id):
            return
        s = self.index.stats()
        largest = s.get("largest_file")
        lines = [
            "<b>TeleBotDrive stats</b>",
            f"channel: {s['channel_id'] or 'not bound'}",
            f"files: {s['files']}  folders: {s['directories']}",
            f"total size: {human_bytes(s['total_bytes'])}",
            f"chunked files: {s['chunked_files']} "
            f"({s['stored_parts']} parts, "
            f"{human_bytes(s['parts_bytes'])} on channel)",
            f"largest: {html.escape(largest['name']) if largest else '—'} "
            f"({human_bytes(largest['size']) if largest else 0})",
            f"index version: {s['index_version']}",
        ]
        await self.client.send_message(chat_id, "\n".join(lines),
                                       parse_mode="HTML")

    # ------------------------------------------------------------- sync/token
    async def cmd_sync(self, msg, chat_id, text):
        if not self._require_bind(chat_id):
            return
        count = await self.mirror.restore()
        await self.client.send_message(
            chat_id, f"🔄 Index rebuilt from pinned mirror: {count} file(s)")

    async def cmd_token(self, msg, chat_id, text):
        if not self._require_bind(chat_id):
            return
        url = self.webdav_url or "http://127.0.0.1:8764/dav"
        await self.client.send_message(
            chat_id,
            "<b>WebDAV mount</b>\n"
            f"URL: <code>{html.escape(url)}</code>\n"
            f"Username: <code>telebotdrive</code> (any)\n"
            f"Password: <code>{html.escape(self.webdav_token)}</code>\n\n"
            "Windows: <code>net use T: "
            f"{html.escape(url)} /user:telebotdrive "
            f"{html.escape(self.webdav_token)}</code>\n"
            "Linux: <code>mount -t davfs "
            f"{html.escape(url)} /mnt/telebotdrive</code>",
            parse_mode="HTML")

    # --------------------------------------------------------------- helpers
    def _require_bind(self, chat_id: int) -> bool:
        # Read-only commands work pre-bind; uploads raise a clear
        # StorageError ("no channel bound yet — use /bind first").
        return True

    @staticmethod
    def _arg(text: str, cmd: str) -> str:
        try:
            rest = text.strip()[len(cmd):].strip()
            parts = shlex.split(rest.replace("\\", "/"))
        except ValueError:
            parts = rest.split()
        return parts[0] if parts else ""

    @staticmethod
    def _two_args(text: str, cmd: str):
        rest = text.strip()[len(cmd):].strip()
        try:
            parts = shlex.split(rest.replace("\\", "/"))
        except ValueError:
            parts = rest.split()
        if len(parts) != 2:
            raise ValueError(f"{cmd} needs exactly two paths")
        return parts[0], parts[1]
