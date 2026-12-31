"""Tests for the fixes from real-world Windows testing:

- .env discovery (TELEBOTDRIVE_ENV_FILE → cwd → project root → home)
- channel id normalization (-100 prefix)
- zero-byte files (metadata-only nodes, storage + WebDAV)
- Content-Range PUT support (fresh write + sequential append, clear 400s)
- replace cleanup (old channel messages deleted on overwrite)
- proxy wiring (TELEBOTDRIVE_PROXY → TelegramClient)
- doctor checks
"""

import base64
import socket

import aiohttp
import pytest

from conftest import Env, run
from telebotdrive.utils.config import find_env_file, load_dotenv, \
    normalize_channel_id


# ---------------------------------------------------------------- env file
def test_find_env_file_explicit(monkeypatch, tmp_path):
    envfile = tmp_path / "custom.env"
    envfile.write_text("TELEGRAM_BOT_TOKEN=111:AAA\n", encoding="utf-8")
    monkeypatch.setenv("TELEBOTDRIVE_ENV_FILE", str(envfile))
    monkeypatch.chdir(tmp_path)
    assert find_env_file() == envfile


def test_find_env_file_cwd(monkeypatch, tmp_path):
    (tmp_path / ".env").write_text("TELEGRAM_BOT_TOKEN=222:BBB\n",
                                   encoding="utf-8")
    monkeypatch.delenv("TELEBOTDRIVE_ENV_FILE", raising=False)
    monkeypatch.chdir(tmp_path)
    assert find_env_file() == tmp_path / ".env"


def test_find_env_file_project_root(monkeypatch, tmp_path):
    # .env lives at the project root (pyproject.toml ancestor), cwd is a
    # subdirectory — simulates Windows auto-start from System32
    root = tmp_path / "project"
    sub = root / "deep" / "sub"
    sub.mkdir(parents=True)
    (root / "pyproject.toml").write_text("[project]\nname='x'\n",
                                         encoding="utf-8")
    (root / ".env").write_text("TELEGRAM_BOT_TOKEN=333:CCC\n",
                               encoding="utf-8")
    monkeypatch.delenv("TELEBOTDRIVE_ENV_FILE", raising=False)
    monkeypatch.chdir(sub)
    assert find_env_file() == root / ".env"


def test_find_env_file_home_fallback(monkeypatch, tmp_path):
    empty = tmp_path / "empty-cwd"
    empty.mkdir()
    monkeypatch.delenv("TELEBOTDRIVE_ENV_FILE", raising=False)
    fake_home = tmp_path / "home"
    (fake_home / ".telebotdrive").mkdir(parents=True)
    (fake_home / ".telebotdrive" / ".env").write_text("A=1\n")
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("USERPROFILE", str(fake_home))
    # isolate from the real repo: no cwd .env, no package-root .env
    from telebotdrive.utils.config import find_env_file
    found = find_env_file(cwd=empty, package_file=tmp_path / "pkg" / "x.py")
    assert found == fake_home / ".telebotdrive" / ".env"


def test_load_dotenv_does_not_override_real_env(monkeypatch, tmp_path):
    envfile = tmp_path / ".env"
    envfile.write_text("TELEBOTDRIVE_TEST_VAR=from-file\n", encoding="utf-8")
    monkeypatch.setenv("TELEBOTDRIVE_TEST_VAR", "from-env")
    loaded = load_dotenv(envfile)
    assert "TELEBOTDRIVE_TEST_VAR" not in loaded
    import os
    assert os.environ["TELEBOTDRIVE_TEST_VAR"] == "from-env"


def _load_config_isolated(**kw):
    """load_config that restores os.environ afterwards: load_dotenv writes
    the .env keys into the process environment, which would otherwise leak
    into later tests (e.g. TELEBOTDRIVE_PROXY breaking doctor checks)."""
    import os
    before = dict(os.environ)
    try:
        from telebotdrive.utils.config import load_config
        return load_config(**kw)
    finally:
        os.environ.clear()
        os.environ.update(before)


def test_load_config_normalizes_positive_channel_id(monkeypatch, tmp_path):
    envfile = tmp_path / ".env"
    envfile.write_text(
        "TELEGRAM_BOT_TOKEN=123:ABCDEF\n"
        "TELEBOTDRIVE_CHANNEL_ID=5748273097\n", encoding="utf-8")
    monkeypatch.setenv("TELEBOTDRIVE_ENV_FILE", str(envfile))
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEBOTDRIVE_CHANNEL_ID", raising=False)
    from telebotdrive.utils.config import load_config
    cfg = _load_config_isolated(cwd=tmp_path,
                                package_file=tmp_path / "pkg" / "x.py")
    assert cfg.channel_id == -1005748273097
    assert cfg.env_file == envfile


def test_normalize_channel_id():
    assert normalize_channel_id(5748273097) == -1005748273097
    assert normalize_channel_id(1234567890) == -1001234567890
    assert normalize_channel_id(-1005748273097) == -1005748273097
    assert normalize_channel_id(-99999) == -99999


def test_bind_accepts_positive_channel_id(env):
    msg = {"message_id": 1, "chat": {"id": 777, "type": "private"},
           "text": "/bind 5748273097"}
    run(env.router.handle_update({"update_id": 1, "message": msg}))
    assert env.storage.chat_id == -1005748273097


# ------------------------------------------------------------- zero bytes
def test_zero_byte_file_storage(env):
    node = run(env.storage.upload("/nothing.txt", b""))
    assert node["size"] == 0
    assert node["chunked"] == 0
    assert node["file_id"] is None
    assert len(env.client.docs) == 0          # nothing sent to Telegram
    out = bytearray()
    async def go():
        async for c in env.storage.download_stream("/nothing.txt"):
            out.extend(c)
    run(go())
    assert bytes(out) == b""


def test_zero_byte_copy_and_get(env):
    run(env.storage.upload("/e1.txt", b""))
    run(env.storage.copy_path("/e1.txt", "/e2.txt"))
    n2 = env.index.resolve("/e2.txt")
    assert n2["size"] == 0 and n2["chunked"] == 0
    # /get on an empty file must reply with a message, not crash
    msg = {"message_id": 1, "chat": {"id": 777, "type": "private"},
           "text": "/get /e2.txt"}
    run(env.router.handle_update({"update_id": 1, "message": msg}))
    assert any("empty (0 bytes)" in o for o in env.client.outbox)


# --------------------------------------------- replace + ranged operations
def test_replace_deletes_old_messages(env):
    data1 = b"version one" * 1000
    data2 = b"version two" * 500
    run(env.storage.upload("/doc.txt", data1))
    old_mids = set(env.client.messages.keys())
    assert len(old_mids) == 1
    run(env.storage.upload("/doc.txt", data2))
    assert set(env.client.messages.keys()).isdisjoint(old_mids)
    out = bytearray()
    async def go():
        async for c in env.storage.download_stream("/doc.txt"):
            out.extend(c)
    run(go())
    assert bytes(out) == data2


def test_append_sequential(env):
    run(env.storage.upload("/log.txt", b"line1\n"))
    run(env.storage.append("/log.txt", b"line2\n", 6))
    out = bytearray()
    async def go():
        async for c in env.storage.download_stream("/log.txt"):
            out.extend(c)
    run(go())
    assert bytes(out) == b"line1\nline2\n"


def test_append_rejects_non_sequential(env):
    run(env.storage.upload("/f.bin", b"0123456789"))
    try:
        run(env.storage.append("/f.bin", b"xx", 4))
        assert False, "expected StorageError"
    except Exception as exc:
        assert "non-sequential" in str(exc) or "offset" in str(exc)


# --------------------------------------------- delete best-effort + retries
def test_delete_best_effort_on_channel_error(env):
    from telebotdrive.bot.client import TelegramAPIError
    run(env.storage.upload("/doomed.txt", b"data"))
    # Telegram rejects the channel delete (old message / API hiccup) —
    # the index delete must still succeed and no exception may escape
    env.client.delete_raises = TelegramAPIError(
        "message to delete not found", code=400, method="deleteMessage")
    assert run(env.storage.delete_path("/doomed.txt")) == 1
    assert env.index.resolve("/doomed.txt") is None


def test_delete_dedupes_single_part_message(env):
    run(env.storage.upload("/single.txt", b"one part"))
    mid = next(iter(env.client.messages.keys()))
    run(env.storage.delete_path("/single.txt"))
    # the single part and the main message share the id: delete only once
    assert env.client.deleted.count(mid) == 1


def test_upload_retries_transient_errors(env, monkeypatch):
    from telebotdrive.bot.client import TelegramAPIError
    import aiohttp
    import telebotdrive.storage.storage as storage_module

    async def _nosleep(_):
        return None

    monkeypatch.setattr(storage_module.asyncio, "sleep", _nosleep)
    # two transient API errors + one raw network error, then success
    env.client.send_failures = [
        TelegramAPIError("bad gateway", code=502, method="sendDocument"),
        TelegramAPIError("connection dropped", code=0, method="sendDocument"),
        aiohttp.ClientError("socket closed"),
    ]
    run(env.storage.upload("/resilient.txt", b"survives retries"))
    node = env.index.resolve("/resilient.txt")
    assert node is not None and node["size"] == len(b"survives retries")


def test_upload_gives_up_after_retries(env, monkeypatch):
    from telebotdrive.bot.client import TelegramAPIError
    from telebotdrive.storage.storage import StorageError
    import telebotdrive.storage.storage as storage_module

    async def _nosleep(_):
        return None

    monkeypatch.setattr(storage_module.asyncio, "sleep", _nosleep)
    env.client.send_failures = [TelegramAPIError("still down", code=503,
                                                 method="sendDocument")
                                for _ in range(4)]
    try:
        run(env.storage.upload("/dead.txt", b"x"))
        assert False, "expected StorageError"
    except StorageError:
        pass
    assert env.index.resolve("/dead.txt") is None
    env.client.send_failures = []


def test_upload_fatal_4xx_not_retried(env, monkeypatch):
    from telebotdrive.bot.client import TelegramAPIError
    from telebotdrive.storage.storage import StorageError
    import telebotdrive.storage.storage as storage_module

    sleeps = []

    async def _rec(_):
        sleeps.append(_)
        return None

    monkeypatch.setattr(storage_module.asyncio, "sleep", _rec)
    env.client.send_failures = [TelegramAPIError("chat not found", code=400,
                                                 method="sendDocument")]
    try:
        run(env.storage.upload("/fatal.txt", b"x"))
        assert False, "expected StorageError"
    except StorageError:
        pass
    assert sleeps == []  # 4xx must fail immediately, no backoff
    env.client.send_failures = []


# -------------------------------------------------------- proxy wiring
def test_proxy_config_wiring(monkeypatch, tmp_path):
    from telebotdrive.bot.client import TelegramClient
    c = TelegramClient("1:TOK", proxy="http://127.0.0.1:10810")
    assert c.proxy == "http://127.0.0.1:10810"
    c2 = TelegramClient("1:TOK", proxy="  ")
    assert c2.proxy is None
    c3 = TelegramClient("1:TOK")
    assert c3.proxy is None


def test_config_reads_proxy(monkeypatch, tmp_path):
    envfile = tmp_path / ".env"
    envfile.write_text(
        "TELEGRAM_BOT_TOKEN=123:ABCDEF\n"
        "TELEBOTDRIVE_PROXY=http://127.0.0.1:10810\n", encoding="utf-8")
    monkeypatch.setenv("TELEBOTDRIVE_ENV_FILE", str(envfile))
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEBOTDRIVE_PROXY", raising=False)
    from telebotdrive.utils.config import load_config
    cfg = _load_config_isolated(cwd=tmp_path,
                                package_file=tmp_path / "pkg" / "x.py")
    assert cfg.proxy == "http://127.0.0.1:10810"


# --------------------------------------------------------------- doctor
def test_doctor_offline_checks(monkeypatch, tmp_path):
    from telebotdrive import doctor
    from telebotdrive.utils.config import load_config
    envfile = tmp_path / ".env"
    envfile.write_text(
        "TELEGRAM_BOT_TOKEN=1234567890:ABCDEF0123456789abcdef0123456789\n",
        encoding="utf-8")
    monkeypatch.setenv("TELEBOTDRIVE_ENV_FILE", str(envfile))
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    cfg = _load_config_isolated(cwd=tmp_path,
                                package_file=tmp_path / "pkg" / "x.py")
    cfg.webdav_port = _free_port()
    results = run(doctor.run_checks(cfg, offline=True))
    by_name = {r.name: r for r in results}
    assert by_name["python"].status == "OK"
    assert by_name["dep:aiohttp"].status == "OK"
    assert by_name["bot token"].status == "OK"
    assert by_name["telegram api"].status == "WARN"  # skipped offline
    # mount tools are advisory: missing rclone/FUSE must NOT fail doctor
    assert by_name["rclone"].status == "WARN"
    assert by_name["rclone"].critical is False
    assert doctor.doctor_exit_code(results) == 0


def test_doctor_macfuse_check(monkeypatch, tmp_path):
    from telebotdrive import doctor
    monkeypatch.setattr(doctor.sys, "platform", "darwin")
    cfg = type("Cfg", (), {"session_token_path": tmp_path / "missing"})()
    results = doctor._check_mount_tools(cfg)
    mac = next(r for r in results if r.name == "macFUSE")
    assert mac.status == "WARN"
    assert mac.critical is False
    assert "macFUSE" in mac.hint


def test_doctor_flags_missing_token(monkeypatch, tmp_path):
    from telebotdrive import doctor
    from telebotdrive.utils.config import load_config
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEBOTDRIVE_ENV_FILE", raising=False)
    monkeypatch.delenv("TELEBOTDRIVE_WEBDAV_TOKEN", raising=False)
    # isolated search paths so no real repo .env leaks in
    cfg = _load_config_isolated(cwd=tmp_path,
                                package_file=tmp_path / "pkg" / "x.py")
    results = run(doctor.run_checks(cfg, offline=True))
    tok = next(r for r in results if r.name == "bot token")
    assert tok.status == "FIX"
    assert doctor.doctor_exit_code(results) == 1


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ------------------------------------------- WebDAV zero-byte + ranges
TOKEN = "rangetest"
AUTH = {"Authorization": "Basic " + base64.b64encode(
    f"telebotdrive:{TOKEN}".encode()).decode()}


@pytest.fixture()
def dav_env(tmp_path):
    from telebotdrive.webdav.server import WebDAVServer
    env = Env(tmp_path)
    server = WebDAVServer(env.index, env.storage, "127.0.0.1", _free_port(),
                          token=TOKEN)
    yield env, server
    env.close()


def _base(server):
    return f"http://127.0.0.1:{server.port}{server.mount_path}"


def test_webdav_zero_byte_put_get(dav_env):
    env, server = dav_env

    async def go():
        await server.start()
        try:
            async with aiohttp.ClientSession() as s:
                async with s.put(_base(server) + "/empty.bin", headers=AUTH,
                                 data=b"") as r:
                    assert r.status == 201
                async with s.get(_base(server) + "/empty.bin",
                                 headers=AUTH) as r:
                    assert r.status == 200
                    assert await r.read() == b""
                # the redirector pattern: empty PUT then a ranged full write
                h = dict(AUTH)
                h["Content-Range"] = "bytes 0-4/5"
                async with s.put(_base(server) + "/empty.bin", headers=h,
                                 data=b"hello") as r:
                    assert r.status == 204
                async with s.get(_base(server) + "/empty.bin",
                                 headers=AUTH) as r:
                    assert await r.read() == b"hello"
        finally:
            await server.stop()

    run(go())


def test_webdav_content_range_append_flow(dav_env):
    """Simulates the Windows redirector: empty PUT → ranged chunks."""
    env, server = dav_env

    async def go():
        await server.start()
        try:
            base = _base(server)
            async with aiohttp.ClientSession() as s:
                h = dict(AUTH)
                h["Content-Range"] = "bytes 0-3/10"
                async with s.put(base + "/r.bin", headers=h,
                                 data=b"AAAA") as r:
                    assert r.status == 201
                h["Content-Range"] = "bytes 4-7/10"
                async with s.put(base + "/r.bin", headers=h,
                                 data=b"BBBB") as r:
                    assert r.status == 204
                h["Content-Range"] = "bytes 8-9/10"
                async with s.put(base + "/r.bin", headers=h,
                                 data=b"CC") as r:
                    assert r.status == 204
                async with s.get(base + "/r.bin", headers=AUTH) as r:
                    assert await r.read() == b"AAAABBBBCC"
        finally:
            await server.stop()

    run(go())


def test_webdav_content_range_rejects_bad_headers(dav_env):
    env, server = dav_env

    async def go():
        await server.start()
        try:
            base = _base(server)
            async with aiohttp.ClientSession() as s:
                async with s.put(base + "/x.bin", headers=AUTH, data=b"abc") as r:
                    assert r.status == 201
                # non-sequential offset
                h = dict(AUTH)
                h["Content-Range"] = "bytes 99-100/200"
                async with s.put(base + "/x.bin", headers=h,
                                 data=b"zz") as r:
                    assert r.status == 400
                    assert "non-sequential" in await r.text()
                # malformed header
                h["Content-Range"] = "wibble 1-2/3"
                async with s.put(base + "/x.bin", headers=h,
                                 data=b"zz") as r:
                    assert r.status == 400
                    assert "unsupported Content-Range" in await r.text()
        finally:
            await server.stop()

    run(go())


# --------------------------------------------------------- script hygiene
def _usable_bash():
    """Return a bash path that really runs, or None.

    On many Windows machines `bash` in PATH is the WSL stub
    (C:\\Windows\\System32\\bash.exe); without WSL installed it fails with
    'wsl: ... execvpe(/bin/bash) failed', which must not fail the suite -
    the scripts pass bash -n in Git Bash / on Linux CI.
    """
    import shutil
    import subprocess
    exe = shutil.which("bash")
    if not exe:
        return None
    try:
        r = subprocess.run([exe, "-c", "echo ok"], capture_output=True,
                           text=True, timeout=10)
    except Exception:
        return None
    return exe if r.returncode == 0 and "ok" in r.stdout else None


def test_shell_scripts_syntax_and_no_hardcoded_paths():
    import subprocess
    from pathlib import Path
    scripts = Path(__file__).resolve().parents[1] / "scripts"
    sh_files = sorted(scripts.glob("*.sh"))
    assert {"quickstart_linux.sh", "start-teledrive.sh", "stop-teledrive.sh",
            "mount_linux.sh", "install-systemd.sh"} <= \
        {p.name for p in sh_files}
    bash = _usable_bash()
    if bash:  # skipped when bash is only the non-functional WSL stub
        for p in sh_files:
            r = subprocess.run([bash, "-n", str(p)],
                               capture_output=True, text=True)
            assert r.returncode == 0, f"{p.name}: {r.stderr}"
    forbidden = ("D:\\TeleBotDrive", "LEGION", "10810",
                 "C:\\Users\\LEGION")
    for p in scripts.iterdir():
        if p.is_file() and p.suffix in (".sh", ".bat", ".ps1", ".py"):
            text = p.read_text(encoding="utf-8", errors="replace")
            for bad in forbidden:
                assert bad not in text, f"{p.name} hardcodes {bad}"
    import sys as _sys
    if _sys.platform != "win32":
        for p in sh_files:
            assert p.stat().st_mode & 0o111, f"{p.name} is not executable"


def test_scripts_ascii_and_line_endings():
    """Guide v2 rule 0 + bug 1.4/1.5: .bat/.ps1 must be ASCII-only with
    CRLF (PowerShell 5.1 reads BOM-less files as ANSI and the em dash's
    0x94 byte acts as a smart closing quote, breaking the parser); .sh
    must be ASCII-only with LF."""
    from pathlib import Path
    scripts = Path(__file__).resolve().parents[1] / "scripts"
    for p in sorted(scripts.iterdir()):
        if not p.is_file() or p.suffix not in (".bat", ".ps1", ".sh"):
            continue
        data = p.read_bytes()
        bad_bytes = [b for b in data if b > 127]
        assert not bad_bytes, f"{p.name} contains non-ASCII bytes"
        crlf = data.count(b"\r\n")
        bare_lf = data.count(b"\n") - crlf
        if p.suffix in (".bat", ".ps1"):
            assert crlf > 0 and bare_lf == 0, \
                f"{p.name} must use CRLF line endings"
        else:
            assert data.count(b"\r") == 0, f"{p.name} must use LF endings"


def test_windows_batch_regression_guards():
    """Static guards for the Windows-tested fixes (guide v2 P2-6): catch
    regressions without needing cmd.exe."""
    from pathlib import Path
    scripts = Path(__file__).resolve().parents[1] / "scripts"
    start = (scripts / "start-teledrive.bat").read_text(
        encoding="utf-8", errors="replace").replace("\r\n", "\n")
    # bug 1.1: doubled quotes so cmd /f does not strip them (empty
    # rclone password -> 401 on every request)
    assert 'in (\'""%RCLONE%" obscure "%TBDTOKEN%""\')' in start
    # bug 1.2: idempotent second run - reuse last-drive.txt when mounted
    assert "last-drive.txt" in start
    assert "is already mounted" in start
    stop = (scripts / "stop-teledrive.bat").read_text(
        encoding="utf-8", errors="replace").replace("\r\n", "\n")
    # bug 1.3: stop ALL mounts of the remote, no drive-letter filter
    assert "'*mount telebotdrive*'" in stop
    assert "-like '*%DRIVE%*'" not in stop
    win = (scripts / "quickstart_windows.bat").read_text(
        encoding="utf-8", errors="replace")
    # bug 2.1: detect the not-set case, not just the word 'channel'
    assert 'findstr /i /c:"channel: not set"' in win


def shutil_which(name):  # kept for backward compatibility
    import shutil
    return shutil.which(name)


def test_windows_scripts_exist_and_structured():
    from pathlib import Path
    scripts = Path(__file__).resolve().parents[1] / "scripts"
    bat = (scripts / "quickstart_windows.bat").read_text(encoding="utf-8",
                                                        errors="replace")
    for marker in ("quickstart", ".venv", "TELEGRAM_BOT_TOKEN",
                   "start-teledrive.bat", "telebotdrive"):
        assert marker.lower() in bat.lower()
    start = (scripts / "start-teledrive.bat").read_text(encoding="utf-8",
                                                        errors="replace")
    # reads .env, waits for proxy, waits for port, mounts via rclone
    for marker in (".env", "TELEBOTDRIVE_PROXY", "Get-NetTCPConnection",
                   "rclone", "obscure", "session-token"):
        assert marker in start
    stop = (scripts / "stop-teledrive.bat").read_text(encoding="utf-8",
                                                      errors="replace")
    assert "mount telebotdrive" in stop  # targeted kill, not all rclone
    ps1 = (scripts / "mount_windows.ps1").read_text(encoding="utf-8",
                                                    errors="replace")
    assert "& $rclone obscure $token" in ps1      # fixed call operator
    assert "Get-EnvValue" in ps1                  # .env aware
    assert '"*mount telebotdrive*"' in ps1        # targeted unmount kill


def test_mirror_sync_keeps_newer_remote_file(tmp_path):
    """A machine restarting with an old local index must adopt the newer
    pinned dump instead of pushing its stale state over it (the first
    version of the periodic sync did exactly that, losing new files from
    the mirror and then rolling the other machine back too)."""
    from types import SimpleNamespace

    from conftest import FAKE_CHAT
    from telebotdrive.app import TeleBotDriveApp
    from telebotdrive.storage.mirror import IndexMirror

    a = Env(tmp_path / "a")
    b = Env(tmp_path / "b")
    # both "machines" share one fake Telegram channel
    b.client = a.client
    b.mirror.client = a.client
    b.storage.client = a.client
    try:
        run(a.storage.upload("/from_a.txt", b"one", parents=True))
        run(a.mirror.push())
        # machine B boots and restores the pinned dump
        data = run(b.mirror.pull())
        b.index.restore(data, backup=False)
        b.mirror.mark_adopted(data)
        app_a = SimpleNamespace(cfg=SimpleNamespace(channel_id=FAKE_CHAT),
                                mirror=a.mirror, index=a.index)
        app_b = SimpleNamespace(cfg=SimpleNamespace(channel_id=FAKE_CHAT),
                                mirror=b.mirror, index=b.index)
        # A uploads a second file and its sync tick pushes it
        run(a.storage.upload("/from_a2.txt", b"two", parents=True))
        run(TeleBotDriveApp._sync_from_mirror(app_a))
        # B restarts (new process: fresh mirror object, same local db)
        b.mirror = IndexMirror(b.client, b.index, FAKE_CHAT, debounce_s=0.0)
        app_b.mirror = b.mirror
        run(TeleBotDriveApp._sync_from_mirror(app_b))
        assert b.index.resolve("/from_a2.txt") is not None
        # A's next tick must not roll back to B's old dump
        run(TeleBotDriveApp._sync_from_mirror(app_a))
        assert a.index.resolve("/from_a2.txt") is not None
        assert a.index.resolve("/from_a.txt") is not None
        dump = run(b.mirror.pull())
        names = set()

        def walk(n):
            if n.get("d"):
                for k in n.get("k") or []:
                    walk(k)
            else:
                names.add(n["n"])

        walk(dump["tree"])
        assert names == {"from_a.txt", "from_a2.txt"}
    finally:
        a.close()
        b.close()
