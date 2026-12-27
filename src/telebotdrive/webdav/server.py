"""WebDAV server exposing the virtual filesystem for native mounting.

Bound to 127.0.0.1 by default, authenticated with a per-session token via
HTTP Basic auth (any username, token as password) — that's what ``net use``
(Windows), davfs2 (Linux) and rclone all speak. Implements PROPFIND, GET,
HEAD, PUT, MKCOL, DELETE, COPY, MOVE, LOCK/UNLOCK, PROPPATCH, OPTIONS.
"""

import asyncio
import hmac
import logging
import mimetypes
import re
import time
from datetime import datetime, timezone
from email.utils import formatdate
from urllib.parse import quote, unquote, urlsplit
from xml.sax.saxutils import escape

from aiohttp import web

from ..index.db import (IndexDB, NotFoundError, AlreadyExistsError,
                        NotDirectoryError, IsDirectoryError, BadPathError)
from ..storage.storage import TelegramStorage, StorageError

__all__ = ["WebDAVServer", "WebDAVAuthError"]

log = logging.getLogger("telebotdrive.webdav")


class WebDAVAuthError(Exception):
    pass


_STATUS_TEXT = {
    200: "OK", 201: "Created", 204: "No Content", 207: "Multi-Status",
    403: "Forbidden", 404: "Not Found", 405: "Method Not Allowed",
    409: "Conflict", 412: "Precondition Failed", 415: "Unsupported Media Type",
    423: "Locked", 500: "Internal Server Error", 507: "Insufficient Storage",
}

_DAV_HEADERS = {
    "DAV": "1, 2",
    "MS-Author-Via": "DAV",
    "Allow": ("OPTIONS, GET, HEAD, PUT, DELETE, PROPFIND, PROPPATCH, "
              "MKCOL, COPY, MOVE, LOCK, UNLOCK"),
}


def _http_date(ts: float) -> str:
    return formatdate(ts, usegmt=True)


def _iso_date(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(s: str) -> float:
    try:
        dt = datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc)
        return dt.timestamp()
    except (ValueError, TypeError):
        return time.time()


class WebDAVServer:
    def __init__(self, index: IndexDB, storage: TelegramStorage,
                 host: str = "127.0.0.1", port: int = 8764,
                 token: str = "", mount_path: str = "/dav"):
        self.index = index
        self.storage = storage
        self.host = host
        self.port = port
        self.token = token
        self.mount_path = "/" + mount_path.strip("/")
        self._locks = {}  # path -> {"token","owner","expires","depth"}
        self._runner: web.AppRunner = None

    # ------------------------------------------------------------- lifecycle
    async def start(self) -> None:
        app = web.Application(client_max_size=1024 ** 4)
        app.router.add_route("*", "/{tail:.*}", self.handle)
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        site = web.TCPSite(self._runner, self.host, self.port)
        await site.start()
        log.info("WebDAV server listening on http://%s:%d%s",
                 self.host, self.port, self.mount_path)

    async def stop(self) -> None:
        if self._runner:
            await self._runner.cleanup()
            self._runner = None

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}{self.mount_path}"

    # ------------------------------------------------------------------ auth
    def _authorized(self, request: web.Request) -> bool:
        auth = request.headers.get("Authorization", "")
        if auth.startswith("Basic "):
            import base64
            try:
                decoded = base64.b64decode(auth[6:].strip()).decode(
                    "utf-8", "replace")
            except Exception:
                return False
            _user, _, password = decoded.partition(":")
            # compare_digest on str requires both operands to be ASCII;
            # encode to bytes so non-ASCII input degrades to a normal
            # 401 instead of crashing the request handler
            return hmac.compare_digest(password.encode("utf-8", "replace"),
                                      self.token.encode("utf-8", "replace"))
        if auth.startswith("Bearer "):
            return hmac.compare_digest(auth[7:].strip().encode("utf-8", "replace"),
                                      self.token.encode("utf-8", "replace"))
        return False

    # ------------------------------------------------------------------ paths
    def _virtual(self, request: web.Request) -> str:
        raw = unquote(request.path)
        if raw == self.mount_path or raw == self.mount_path + "/":
            return "/"
        if raw.startswith(self.mount_path + "/"):
            raw = raw[len(self.mount_path):]
        elif raw.startswith(self.mount_path):
            raw = raw[len(self.mount_path):]
        try:
            return self.index.normalize(raw)
        except BadPathError:
            raise _DavError(403, "illegal path")

    def _external(self, vpath: str) -> str:
        """URL-quoted href inside the mount (trailing / for collections)."""
        rel = "" if vpath == "/" else quote(vpath)
        suffix = "/" if vpath.endswith("/") or vpath == "/" else ""
        return f"{self.mount_path}{rel}{suffix}"

    def _dest_vpath(self, request: web.Request):
        dest = request.headers.get("Destination")
        if not dest:
            raise _DavError(400, "Destination header missing")
        target = urlsplit(dest).path
        target = unquote(target)
        if target == self.mount_path or target == self.mount_path + "/":
            return "/"
        if target.startswith(self.mount_path + "/"):
            target = target[len(self.mount_path):]
        elif target.startswith(self.mount_path):
            target = target[len(self.mount_path):]
        return self.index.normalize(target)

    # ---------------------------------------------------------------- handler
    async def handle(self, request: web.Request):
        method = request.method.upper()
        if method == "OPTIONS":
            return web.Response(status=200, headers=_DAV_HEADERS)
        if not self._authorized(request):
            return web.Response(status=401, headers={
                "WWW-Authenticate": 'Basic realm="TeleBotDrive"'})
        try:
            vpath = self._virtual(request)
            handler = getattr(self, f"do_{method.lower()}", None)
            if handler is None:
                return self._text(405, f"method {method} not supported")
            return await handler(request, vpath)
        except _DavError as exc:
            return self._text(exc.status, exc.reason)
        except NotFoundError as exc:
            return self._text(404, str(exc))
        except AlreadyExistsError as exc:
            return self._text(405, str(exc))
        except NotDirectoryError as exc:
            return self._text(409, str(exc))
        except IsDirectoryError as exc:
            return self._text(409, str(exc))
        except BadPathError as exc:
            return self._text(403, str(exc))
        except StorageError as exc:
            return self._text(507, str(exc))
        except Exception as exc:  # noqa: BLE001
            log.exception("webdav %s %s failed", method, request.path)
            return self._text(500, f"{type(exc).__name__}: {exc}")

    @staticmethod
    def _text(status: int, message: str) -> web.Response:
        return web.Response(status=status, text=message,
                            content_type="text/plain")

    # ------------------------------------------------------------------ verbs
    async def do_get(self, request, vpath):
        node = self.index.resolve(vpath)
        if node is None:
            return self._text(404, f"not found: {vpath}")
        if node["is_dir"]:
            body = self._dir_listing_html(vpath)
            return web.Response(status=200, body=body.encode("utf-8"),
                                content_type="text/html")
        total = node["size"]
        mime = node["mime"] or (
            mimetypes.guess_type(node["name"])[0] or "application/octet-stream")
        byte_range = _parse_range(request.headers.get("Range"), total)
        if byte_range is False:
            return web.Response(status=416, headers={
                "Content-Range": f"bytes */{total}",
                "Accept-Ranges": "bytes",
            })
        if byte_range is None:
            status, start, end = 200, 0, total - 1
        else:
            status = 206
            start, end = byte_range
        length = end - start + 1 if total > 0 else 0
        headers = {
            "Content-Type": mime,
            "Content-Length": str(length),
            "ETag": self._etag(node),
            "Last-Modified": _http_date(_parse_iso(node["modified_at"])),
            "Accept-Ranges": "bytes",
        }
        if status == 206:
            headers["Content-Range"] = f"bytes {start}-{end}/{total}"
        resp = web.StreamResponse(status=status, headers=headers)
        await resp.prepare(request)
        try:
            if total > 0:
                if status == 206:
                    stream = self.storage.download_range_by_node(
                        node, start, end)
                else:
                    stream = self.storage.download_stream_by_node(node)
                async for chunk in stream:
                    await resp.write(chunk)
        except (ConnectionResetError, asyncio.CancelledError):
            return resp
        except Exception as exc:
            log.exception("GET stream failed for %s", vpath)
            try:
                await resp.write(f"\n-- stream error: {exc}\n".encode())
            except Exception:
                pass
        await resp.write_eof()
        return resp

    async def do_head(self, request, vpath):
        node = self.index.resolve(vpath)
        if node is None:
            return self._text(404, f"not found: {vpath}")
        if node["is_dir"]:
            return web.Response(status=200, headers=_DAV_HEADERS)
        mime = node["mime"] or (
            mimetypes.guess_type(node["name"])[0] or "application/octet-stream")
        return web.Response(status=200, headers={
            "Content-Type": mime,
            "Content-Length": str(node["size"]),
            "ETag": self._etag(node),
            "Last-Modified": _http_date(_parse_iso(node["modified_at"])),
            "Accept-Ranges": "bytes",
        })

    def _etag(self, node) -> str:
        return f'"tbd-{node["id"]}-{node["size"]}-{node["modified_at"]}"'

    async def do_put(self, request, vpath):
        if vpath == "/":
            return self._text(405, "cannot PUT to the root")
        content_range = request.headers.get("Content-Range")
        existed = self.index.resolve(vpath)
        if existed is not None and existed["is_dir"]:
            return self._text(409, "a directory exists at that path")

        async def body_iter():
            while True:
                chunk = await request.content.readany()
                if not chunk:
                    break
                yield chunk

        mime = mimetypes.guess_type(vpath)[0]
        if content_range:
            # The Windows WebDAV redirector (net use) writes files as an
            # empty PUT followed by Content-Range PUTs. Support offset 0
            # (fresh write) and sequential appends; reject anything else
            # with a clear message instead of a 500.
            start, ok = _parse_content_range(content_range)
            if not ok:
                return self._text(400,
                                  "unsupported Content-Range header "
                                  f"({content_range!r}); only "
                                  "'bytes <start>-<end>/<total>' works")
            try:
                await self.storage.append(vpath, body_iter(), start)
            except StorageError as exc:
                return self._text(400, str(exc))
        else:
            await self.storage.upload(vpath, body_iter(), mime=mime,
                                      parents=True)
        if self.storage_index_changed_hook:
            self.storage_index_changed_hook()
        return web.Response(status=204 if existed is not None else 201)

    storage_index_changed_hook = None

    async def do_mkcol(self, request, vpath):
        body = await request.content.read()
        if body:
            return self._text(415, "MKCOL with a body is not supported")
        try:
            self.index.mkdir(vpath, parents=False)
        except AlreadyExistsError:
            return self._text(405, "already exists")
        except NotFoundError:
            return self._text(409, "parent directory does not exist")
        if self.storage_index_changed_hook:
            self.storage_index_changed_hook()
        return web.Response(status=201)

    async def do_delete(self, request, vpath):
        node = self.index.resolve(vpath)
        if node is None:
            return self._text(404, f"not found: {vpath}")
        if vpath == "/":
            return self._text(403, "cannot delete the root")
        await self.storage.delete_path(vpath)
        self._locks.pop(vpath, None)
        if self.storage_index_changed_hook:
            self.storage_index_changed_hook()
        return web.Response(status=204)

    async def do_propfind(self, request, vpath):
        node = self.index.resolve(vpath)
        if node is None:
            return self._text(404, f"not found: {vpath}")
        depth = request.headers.get("Depth", "1").strip().lower()
        rows = [node]
        if depth in ("1", "infinity") and node["is_dir"]:
            rows.extend(self._collect_children(node, infinity=(depth ==
                                                               "infinity")))
        # build explicitly to keep hrefs exact
        entries = []
        for row in rows:
            if row["id"] == node["id"]:
                p = vpath
            else:
                p = _join(vpath, row["name"])
            entries.append((p, row))
        xml = self._multistatus(entries)
        return web.Response(status=207, body=xml.encode("utf-8"),
                            content_type="application/xml")

    def _collect_children(self, node, infinity=False):
        rows = []
        try:
            children = self.index.list_dir(self.index.normalize(
                self._path_of(node)))
        except Exception:
            return rows
        for child in children:
            rows.append(child)
            if infinity and child["is_dir"]:
                rows.extend(self._collect_children(child, True))
        return rows

    def _path_of(self, node) -> str:
        parts = []
        cur = node
        while cur is not None and cur["id"] != self.index.ROOT_ID:
            parts.append(cur["name"])
            cur = self.index.get_node(cur["parent_id"])
        return "/".join(reversed(parts))

    async def do_proppatch(self, request, vpath):
        await request.content.read()
        node = self.index.resolve(vpath)
        if node is None:
            return self._text(404, f"not found: {vpath}")
        href = self._external(vpath)
        xml = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<D:multistatus xmlns:D="DAV:">'
            f'<D:response><D:href>{escape(href)}</D:href>'
            '<D:propstat><D:prop/>'
            '<D:status>HTTP/1.1 200 OK</D:status></D:propstat>'
            '</D:response></D:multistatus>')
        return web.Response(status=207, body=xml.encode("utf-8"),
                            content_type="application/xml")

    async def do_copy(self, request, vpath):
        return await self._copy_move(request, vpath, move=False)

    async def do_move(self, request, vpath):
        return await self._copy_move(request, vpath, move=True)

    async def _copy_move(self, request, vpath, move: bool):
        node = self.index.resolve(vpath)
        if node is None:
            return self._text(404, f"not found: {vpath}")
        if vpath == "/":
            return self._text(403, "cannot move/copy the root")
        dst = self._dest_vpath(request)
        overwrite = (request.headers.get("Overwrite", "T").strip().upper()
                     != "F")
        if dst == vpath:
            return self._text(403, "source and destination are the same")
        existing = self.index.resolve(dst)
        if existing is not None:
            if not overwrite:
                return self._text(412, "destination exists (Overwrite: F)")
            await self.storage.delete_path(dst)
        if move:
            await self.storage.move_path(vpath, dst)
        else:
            await self.storage.copy_path(vpath, dst)
        if self.storage_index_changed_hook:
            self.storage_index_changed_hook()
        return web.Response(status=201 if existing is None else 204)

    # ------------------------------------------------------------------ locks
    async def do_lock(self, request, vpath):
        body = (await request.content.read()).decode("utf-8", "replace")
        node = self.index.resolve(vpath)
        if node is None:
            # create empty resource on lock (RFC 4918 §7.3)
            await self.storage.upload(vpath, b"", parents=True)
            status = 201
        else:
            status = 200
        depth = request.headers.get("Depth", "infinity")
        timeout_hdr = request.headers.get("Timeout", "Second-3600")
        seconds = 3600
        for part in timeout_hdr.split(","):
            part = part.strip().lower()
            if part.startswith("second-"):
                try:
                    seconds = max(60, int(part[7:]))
                except ValueError:
                    pass
        token = f"opaquelocktoken:telebotdrive-{time.time_ns()}"
        self._locks[vpath] = {"token": token, "depth": depth,
                              "expires": time.time() + seconds,
                              "owner": ""}
        lock_scope = "<D:exclusive/>"
        xml = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<D:prop xmlns:D="DAV:"><D:lockdiscovery><D:activelock>'
            f'<D:locktype><D:write/></D:locktype>{lock_scope}'
            f'<D:depth>{escape(depth)}</D:depth>'
            f'<D:owner></D:owner>'
            f'<D:timeout>Second-{seconds}</D:timeout>'
            f'<D:locktoken><D:href>{escape(token)}</D:href></D:locktoken>'
            f'<D:lockroot><D:href>{escape(self._external(vpath))}'
            '</D:href></D:lockroot>'
            '</D:activelock></D:lockdiscovery></D:prop>')
        headers = {"Lock-Token": f"<{token}>"}
        return web.Response(status=status, body=xml.encode("utf-8"),
                            content_type="application/xml", headers=headers)

    async def do_unlock(self, request, vpath):
        header = request.headers.get("Lock-Token", "")
        token = header.strip().strip("<>")
        lock = self._locks.get(vpath)
        if lock and token and lock["token"] != token:
            return self._text(409, "lock token mismatch")
        self._locks.pop(vpath, None)
        return web.Response(status=204)

    # -------------------------------------------------------------------- xml
    def _multistatus(self, entries) -> str:
        parts = ['<?xml version="1.0" encoding="utf-8"?>',
                 '<D:multistatus xmlns:D="DAV:">']
        for vpath, row in entries:
            href = self._external(vpath)
            parts.append('<D:response>')
            parts.append(f'<D:href>{escape(href)}</D:href>')
            parts.append('<D:propstat><D:prop>')
            name = row["name"] or "TeleBotDrive"
            parts.append(f'<D:displayname>{escape(name)}</D:displayname>')
            mtime = _parse_iso(row["modified_at"])
            ctime = _parse_iso(row["created_at"])
            parts.append(f'<D:getlastmodified>{_http_date(mtime)}'
                         '</D:getlastmodified>')
            parts.append(f'<D:creationdate>{_iso_date(ctime)}'
                         '</D:creationdate>')
            parts.append(f'<D:getetag>{escape(self._etag(row))}</D:getetag>')
            if row["is_dir"]:
                parts.append('<D:resourcetype><D:collection/>'
                             '</D:resourcetype>')
            else:
                parts.append('<D:resourcetype/>')
                mime = row["mime"] or (
                    mimetypes.guess_type(row["name"])[0] or
                    "application/octet-stream")
                parts.append(f'<D:getcontenttype>{escape(mime)}'
                             '</D:getcontenttype>')
                parts.append(f'<D:getcontentlength>{row["size"]}'
                             '</D:getcontentlength>')
            parts.append(
                '<D:supportedlock>'
                '<D:lockentry><D:lockscope><D:exclusive/></D:lockscope>'
                '<D:locktype><D:write/></D:locktype></D:lockentry>'
                '<D:lockentry><D:lockscope><D:shared/></D:lockscope>'
                '<D:locktype><D:write/></D:locktype></D:lockentry>'
                '</D:supportedlock>')
            parts.append('</D:prop><D:status>HTTP/1.1 200 OK</D:status>'
                         '</D:propstat></D:response>')
        parts.append('</D:multistatus>')
        return "\n".join(parts)

    def _dir_listing_html(self, vpath: str) -> str:
        rows = []
        try:
            children = self.index.list_dir(vpath)
        except NotDirectoryError:
            children = []
        for c in children:
            href = self._external(_join(vpath, c["name"]))
            size = "" if c["is_dir"] else f"{c['size']} bytes"
            slash = "/" if c["is_dir"] else ""
            rows.append(f'<li><a href="{escape(href)}">{escape(c["name"])}'
                        f'{slash}</a> <small>{size}</small></li>')
        title = escape(vpath)
        return ("<!doctype html><html><head><meta charset='utf-8'>"
                f"<title>TeleBotDrive {title}</title></head><body>"
                f"<h2>TeleBotDrive {title}</h2><ul>"
                + ("" if vpath == "/" else
                   f'<li><a href="../">../</a></li>')
                + "".join(rows) + "</ul></body></html>")


def _join(base: str, name: str) -> str:
    if base == "/":
        return "/" + name
    return base.rstrip("/") + "/" + name


_RANGE_RE = re.compile(
    r"^bytes\s*=\s*(?P<start>\d*)-(?P<end>\d*)$", re.IGNORECASE)


def _parse_range(header: str, total: int):
    """Parse a single HTTP Range header against a file of ``total`` bytes.

    Returns (start, end) inclusive, None when the header is absent or must
    be ignored (multi-range, garbage), and False when it is unsatisfiable
    (the caller answers 416).
    """
    if not header:
        return None
    m = _RANGE_RE.match(header.strip())
    if not m:
        return None
    raw_start, raw_end = m.group("start"), m.group("end")
    if not raw_start and not raw_end:
        return None
    if not raw_start:
        suffix = int(raw_end)
        if suffix <= 0 or total == 0:
            return False
        start = max(0, total - suffix)
        end = total - 1
    else:
        start = int(raw_start)
        end = int(raw_end) if raw_end else total - 1
    if start >= total:
        return False
    if end >= total:
        end = total - 1
    if end < start:
        return None
    return start, end


_CONTENT_RANGE_RE = re.compile(
    r"^bytes\s+(?P<start>\d+)-(?P<end>\d+)/(?P<total>\d+|\*)$", re.IGNORECASE)


def _parse_content_range(header: str):
    """Parse 'bytes <start>-<end>/<total>'; returns (start, ok)."""
    m = _CONTENT_RANGE_RE.match(header.strip())
    if not m:
        return None, False
    start = int(m.group("start"))
    end = int(m.group("end"))
    if end < start:
        return None, False
    return start, True


class _DavError(Exception):
    def __init__(self, status: int, reason: str):
        self.status = status
        self.reason = reason
