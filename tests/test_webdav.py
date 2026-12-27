"""WebDAV server tests over real HTTP: auth, PROPFIND, GET/PUT/HEAD, MKCOL,
COPY/MOVE, DELETE, LOCK, chunked uploads through the mounted drive.

The server and its clients must share ONE asyncio event loop (an aiohttp
site started on loop A keeps its listening socket open after loop A closes,
so clients on loop B would hang forever) — hence every test drives the full
lifecycle inside a single ``run(go())``.
"""

import base64
import hashlib
import socket
import xml.etree.ElementTree as ET

import aiohttp
import pytest

from conftest import Env, run
from telebotdrive.webdav.server import WebDAVServer

MiB = 1024 * 1024
NS = {"D": "DAV:"}
TOKEN = "secretsessiontoken"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture()
def dav_env(tmp_path):
    env = Env(tmp_path)
    env.index.mkdir("/docs")
    server = WebDAVServer(env.index, env.storage, "127.0.0.1", _free_port(),
                          token=TOKEN)
    yield env, server
    env.close()


def _auth():
    raw = base64.b64encode(f"telebotdrive:{TOKEN}".encode()).decode()
    return {"Authorization": f"Basic {raw}"}


def _base(server):
    return f"http://127.0.0.1:{server.port}{server.mount_path}"


def _dav_href_names(xml_bytes):
    root = ET.fromstring(xml_bytes)
    names = []
    for resp in root.findall("D:response", NS):
        href = resp.find("D:href", NS).text
        names.append(href.rstrip("/").rsplit("/", 1)[-1] or "/")
    return names


def test_auth_required(dav_env):
    env, server = dav_env

    async def go():
        await server.start()
        try:
            async with aiohttp.ClientSession() as s:
                async with s.get(_base(server) + "/") as r:
                    assert r.status == 401
                    assert "WWW-Authenticate" in r.headers
                async with s.get(_base(server) + "/",
                                 headers=_auth_token("wrong")) as r:
                    assert r.status == 401
                async with s.get(_base(server) + "/",
                                 headers=_auth()) as r:
                    assert r.status == 200
        finally:
            await server.stop()

    def _auth_token(t):
        raw = base64.b64encode(f"telebotdrive:{t}".encode()).decode()
        return {"Authorization": f"Basic {raw}"}

    run(go())


def test_propfind_root_depth1(dav_env):
    env, server = dav_env

    async def go():
        await server.start()
        try:
            headers = _auth()
            headers["Depth"] = "1"
            async with aiohttp.ClientSession() as s:
                async with s.request("PROPFIND", _base(server) + "/",
                                     headers=headers) as r:
                    assert r.status == 207
                    assert r.headers["Content-Type"].startswith(
                        "application/xml")
                    names = _dav_href_names(await r.read())
            assert "docs" in names
        finally:
            await server.stop()

    run(go())


def test_propfind_depth0_has_properties(dav_env):
    env, server = dav_env
    env.index.create_file("/docs/file.txt", size=1234, mime="text/plain")

    async def go():
        await server.start()
        try:
            headers = _auth()
            headers["Depth"] = "0"
            async with aiohttp.ClientSession() as s:
                async with s.request("PROPFIND",
                                     _base(server) + "/docs/file.txt",
                                     headers=headers) as r:
                    assert r.status == 207
                    root = ET.fromstring(await r.read())
                    resp = root.find("D:response", NS)
                    prop = resp.find("D:propstat/D:prop", NS)
                    assert prop.find("D:getcontentlength", NS).text == "1234"
                    assert prop.find("D:getcontenttype", NS).text == \
                        "text/plain"
                    assert prop.find("D:getlastmodified", NS) is not None
        finally:
            await server.stop()

    run(go())


def test_propfind_missing_404(dav_env):
    env, server = dav_env

    async def go():
        await server.start()
        try:
            headers = _auth()
            headers["Depth"] = "0"
            async with aiohttp.ClientSession() as s:
                async with s.request("PROPFIND", _base(server) + "/nope",
                                     headers=headers) as r:
                    assert r.status == 404
        finally:
            await server.stop()

    run(go())


def test_mkcol_put_get_roundtrip(dav_env):
    env, server = dav_env

    async def go():
        await server.start()
        try:
            headers = _auth()
            base = _base(server)
            async with aiohttp.ClientSession() as s:
                async with s.request("MKCOL", base + "/photos",
                                     headers=headers) as r:
                    assert r.status == 201
                async with s.request("MKCOL", base + "/photos",
                                     headers=headers) as r:
                    assert r.status == 405  # already exists
                async with s.request("MKCOL", base + "/a/b/c",
                                     headers=headers) as r:
                    assert r.status == 409  # parent missing (strict MKCOL)
                payload = b"photo bytes here" * 100
                async with s.put(base + "/photos/cat.jpg", headers=headers,
                                 data=payload) as r:
                    assert r.status == 201
                async with s.get(base + "/photos/cat.jpg",
                                 headers=headers) as r:
                    assert r.status == 200
                    assert await r.read() == payload
                async with s.head(base + "/photos/cat.jpg",
                                  headers=headers) as r:
                    assert r.status == 200
                    assert r.headers["Content-Length"] == str(len(payload))
        finally:
            await server.stop()

    run(go())
    node = env.index.resolve("/photos/cat.jpg")
    assert node["size"] == 1600


def test_put_chunked_file_via_webdav(dav_env):
    env, server = dav_env
    env.storage.chunk_size = 256 * 1024
    data = bytes((i * 13) % 256 for i in range(600 * 1024))

    async def go():
        await server.start()
        try:
            headers = _auth()
            async with aiohttp.ClientSession() as s:
                async with s.put(_base(server) + "/docs/big.bin",
                                 headers=headers, data=data) as r:
                    assert r.status == 201
                # download via HTTP reassembles all parts
                async with s.get(_base(server) + "/docs/big.bin",
                                 headers=headers) as r:
                    assert r.status == 200
                    body = await r.read()
                    assert len(body) == len(data)
                    assert hashlib.sha256(body).hexdigest() == \
                        hashlib.sha256(data).hexdigest()
        finally:
            await server.stop()

    run(go())
    node = env.index.resolve("/docs/big.bin")
    assert node["chunked"] == 1
    assert node["part_count"] == 3
    assert node["size"] == len(data)


def test_get_dir_listing_html(dav_env):
    env, server = dav_env

    async def go():
        await server.start()
        try:
            headers = _auth()
            async with aiohttp.ClientSession() as s:
                async with s.get(_base(server) + "/", headers=headers) as r:
                    assert r.status == 200
                    body = (await r.read()).decode()
                    assert "docs" in body
        finally:
            await server.stop()

    run(go())


def test_copy_move_delete_via_http(dav_env):
    env, server = dav_env

    async def go():
        await server.start()
        try:
            headers = _auth()
            base = _base(server)
            payload = b"copy me around"
            async with aiohttp.ClientSession() as s:
                async with s.put(base + "/src.txt", headers=headers,
                                 data=payload) as r:
                    assert r.status == 201
                # COPY
                h = dict(headers)
                h["Destination"] = base + "/dst.txt"
                async with s.request("COPY", base + "/src.txt",
                                     headers=h) as r:
                    assert r.status in (201, 204)
                async with s.get(base + "/dst.txt", headers=headers) as r:
                    assert await r.read() == payload
                # COPY without overwrite onto existing -> 412
                h["Overwrite"] = "F"
                async with s.request("COPY", base + "/src.txt",
                                     headers=h) as r:
                    assert r.status == 412
                h["Overwrite"] = "T"
                async with s.request("COPY", base + "/src.txt",
                                     headers=h) as r:
                    assert r.status == 204
                # MOVE (rename)
                h["Destination"] = base + "/renamed.txt"
                async with s.request("MOVE", base + "/dst.txt",
                                     headers=h) as r:
                    assert r.status in (201, 204)
                async with s.get(base + "/dst.txt", headers=headers) as r:
                    assert r.status == 404
                async with s.get(base + "/renamed.txt", headers=headers) as r:
                    assert await r.read() == payload
                # DELETE
                async with s.delete(base + "/renamed.txt",
                                    headers=headers) as r:
                    assert r.status == 204
                async with s.get(base + "/renamed.txt", headers=headers) as r:
                    assert r.status == 404
                async with s.delete(base + "/docs", headers=headers) as r:
                    assert r.status == 204
                async with s.request("PROPFIND", base + "/docs",
                                     headers=headers) as r:
                    assert r.status == 404
        finally:
            await server.stop()

    run(go())


def test_lock_unlock(dav_env):
    env, server = dav_env

    async def go():
        await server.start()
        try:
            headers = _auth()
            async with aiohttp.ClientSession() as s:
                async with s.request("LOCK",
                                     _base(server) + "/lockfile.txt",
                                     headers=headers) as r:
                    assert r.status == 201  # lock creates an empty resource
                    assert "Lock-Token" in r.headers
                    assert "lockdiscovery" in (await r.text())
                async with s.request("UNLOCK",
                                     _base(server) + "/lockfile.txt",
                                     headers=headers) as r:
                    assert r.status == 204
        finally:
            await server.stop()

    run(go())


def test_options_dav_header(dav_env):
    env, server = dav_env

    async def go():
        await server.start()
        try:
            async with aiohttp.ClientSession() as s:
                async with s.options(_base(server) + "/") as r:
                    assert r.status == 200
                    assert "1" in r.headers.get("DAV", "")
                    assert "PROPFIND" in r.headers.get("Allow", "")
        finally:
            await server.stop()

    run(go())


def test_webdav_listing_includes_bot_uploaded_file(dav_env):
    """Acceptance: a file uploaded through the bot appears in WebDAV and
    downloads correctly from the mounted drive."""
    env, server = dav_env
    data = b"uploaded via bot"
    run(env.storage.upload("/docs/from-bot.txt", data))

    async def go():
        await server.start()
        try:
            headers = _auth()
            headers["Depth"] = "1"
            async with aiohttp.ClientSession() as s:
                async with s.request("PROPFIND", _base(server) + "/docs",
                                     headers=headers) as r:
                    assert r.status == 207
                    names = _dav_href_names(await r.read())
                assert "from-bot.txt" in names
                async with s.get(_base(server) + "/docs/from-bot.txt",
                                 headers=headers) as r:
                    assert await r.read() == data
        finally:
            await server.stop()

    run(go())


def test_get_range_requests(dav_env):
    """rclone needs HTTP Range (206) support to read large files."""
    env, server = dav_env
    env.storage.chunk_size = 256 * 1024
    data = bytes((i * 7) % 256 for i in range(600 * 1024))
    run(env.storage.upload("/docs/range.bin", data))

    async def go():
        await server.start()
        try:
            headers = _auth()
            url = _base(server) + "/docs/range.bin"
            async with aiohttp.ClientSession() as s:
                # mid-file range crossing a part boundary
                start, end = 256 * 1024 - 10, 256 * 1024 + 9
                h = dict(headers, Range=f"bytes={start}-{end}")
                async with s.get(url, headers=h) as r:
                    assert r.status == 206
                    assert r.headers["Content-Range"] == \
                        f"bytes {start}-{end}/{len(data)}"
                    assert r.headers["Content-Length"] == "20"
                    assert await r.read() == data[start:end + 1]
                # open-ended range
                h = dict(headers, Range="bytes=512000-")
                async with s.get(url, headers=h) as r:
                    assert r.status == 206
                    assert await r.read() == data[512000:]
                # suffix range
                h = dict(headers, Range="bytes=-100")
                async with s.get(url, headers=h) as r:
                    assert r.status == 206
                    assert await r.read() == data[-100:]
                # unsatisfiable range -> 416
                h = dict(headers, Range=f"bytes={len(data)}-")
                async with s.get(url, headers=h) as r:
                    assert r.status == 416
                    assert r.headers["Content-Range"] == \
                        f"bytes */{len(data)}"
                # plain GET stays a full 200 and advertises ranges
                async with s.get(url, headers=headers) as r:
                    assert r.status == 200
                    assert r.headers["Accept-Ranges"] == "bytes"
                    assert await r.read() == data
                async with s.head(url, headers=headers) as r:
                    assert r.status == 200
                    assert r.headers["Accept-Ranges"] == "bytes"
        finally:
            await server.stop()

    run(go())
