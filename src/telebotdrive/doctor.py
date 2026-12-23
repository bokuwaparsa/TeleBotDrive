"""``telebotdrive doctor`` — diagnose a TeleBotDrive installation.

Prints [ OK ] / [ WARN ] / [ FIX ] lines for the things that commonly break
on real machines: Python version, dependencies, .env discovery and token
format, proxy reachability, Telegram connectivity, channel binding and bot
rights, WebDAV port state, session token, rclone and WinFsp/FUSE presence.

Exit code is 0 when no critical check fails, 1 otherwise. The quick-start
scripts run this before starting anything.
"""

import logging
import shutil
import socket
import sys
from dataclasses import dataclass, field
from urllib.parse import urlsplit

__all__ = ["CheckResult", "run_checks", "format_results", "doctor_exit_code"]

log = logging.getLogger("telebotdrive.doctor")

_OK, _WARN, _FIX = "OK", "WARN", "FIX"


@dataclass
class CheckResult:
    name: str
    status: str            # OK / WARN / FIX
    detail: str = ""
    hint: str = ""
    critical: bool = True

    @property
    def marker(self) -> str:
        return {"OK": "[ OK ]", "WARN": "[WARN]", "FIX": "[FIX]"}[self.status]


def _tcp_connect(host: str, port: int, timeout: float = 3.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _port_in_use(host: str, port: int, timeout: float = 1.0) -> bool:
    return _tcp_connect(host, port, timeout)


def _check_python() -> CheckResult:
    v = sys.version_info
    if v >= (3, 9):
        return CheckResult("python", _OK,
                           f"{sys.version.split()[0]} at {sys.executable}")
    return CheckResult(
        "python", _FIX, f"{sys.version.split()[0]} (3.9+ required)",
        hint="install Python 3.9+ (winget install Python.Python.3.12 "
             "or your distro's python3)")


def _check_deps() -> list:
    results = []
    for mod, pkg in (("aiohttp", "aiohttp"), ("cryptography", "cryptography")):
        try:
            m = __import__(mod)
            ver = getattr(m, "__version__", "?")
            results.append(CheckResult(f"dep:{mod}", _OK, ver))
        except ImportError:
            results.append(CheckResult(
                f"dep:{mod}", _FIX, "not installed",
                hint=f"pip install {pkg} (or pip install -r "
                     "requirements.txt)"))
    return results


def _check_env(cfg) -> list:
    results = []
    if cfg.env_file:
        results.append(CheckResult("env file", _OK, str(cfg.env_file)))
    else:
        results.append(CheckResult(
            "env file", _WARN, "no .env file found",
            hint="create one: cp .env.example .env (searched TELEBOTDRIVE_"
                 "ENV_FILE, cwd, project root, ~/.telebotdrive/.env)",
            critical=False))
    token = cfg.bot_token
    if token and ":" in token and len(token) >= 30 and \
            token != "123456789:AAxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx":
        results.append(CheckResult("bot token", _OK,
                                   f"{token.split(':')[0]}:*** (masked)"))
    elif not token:
        results.append(CheckResult(
            "bot token", _FIX, "missing",
            hint="put TELEGRAM_BOT_TOKEN=<token from @BotFather> into .env"))
    else:
        results.append(CheckResult(
            "bot token", _FIX, "malformed (must look like 123:ABC…)",
            hint="re-copy the token from @BotFather"))
    if cfg.proxy:
        parts = urlsplit(cfg.proxy if "://" in cfg.proxy
                         else "http://" + cfg.proxy)
        host, port = parts.hostname or "127.0.0.1", parts.port or 80
        if _tcp_connect(host, port):
            results.append(CheckResult("proxy", _OK, cfg.proxy))
        else:
            results.append(CheckResult(
                "proxy", _FIX, f"{cfg.proxy} unreachable",
                hint="start the VPN/proxy first, or unset "
                     "TELEBOTDRIVE_PROXY for direct connections"))
    return results


async def _check_channel(cfg, client) -> list:
    out = []
    if not cfg.channel_id:
        out.append(CheckResult(
            "channel", _WARN, "not bound yet",
            hint="create a private channel, add the bot as admin, then "
                 "send /bind (or forward a channel message to the bot)",
            critical=False))
        return out
    out.append(CheckResult("channel", _OK, str(cfg.channel_id)))
    try:
        chat = await client.get_chat(cfg.channel_id)
        member = await client.get_chat_member(cfg.channel_id, client.bot_id)
        status = member.get("status")
        if status in ("administrator", "creator"):
            out.append(CheckResult(
                "bot rights", _OK,
                f"administrator in {chat.get('title') or cfg.channel_id}"))
        else:
            out.append(CheckResult(
                "bot rights", _FIX, f"bot status: {status}",
                hint="add the bot as channel administrator with post/edit/"
                     "delete/pin permissions"))
    except Exception as exc:  # noqa: BLE001
        out.append(CheckResult(
            "channel", _FIX, f"not accessible: {exc}",
            hint="check the channel id (needs the -100… prefix) and that "
                 "the bot was added as admin"))
    return out


def _check_webdav(cfg) -> CheckResult:
    host, port = cfg.webdav_host, cfg.webdav_port
    if _port_in_use(host, port):
        return CheckResult(
            "webdav port", _WARN, f"{host}:{port} already in use",
            hint="either the server is already running (fine) or another "
                 "program owns the port — change it with: telebotdrive "
                 "serve --port <port>", critical=False)
    return CheckResult("webdav port", _OK, f"{host}:{port} free")


def _check_mount_tools(cfg) -> list:
    """Mount tools are advisory only: someone can run the bot without
    mounting (bot commands only), or mount via netuse/davfs2 instead -
    so missing tools are WARN, never a critical FIX."""
    out = []
    if shutil.which("rclone"):
        out.append(CheckResult("rclone", _OK, shutil.which("rclone")))
    else:
        out.append(CheckResult(
            "rclone", _WARN, "not found (needed for mounting)",
            hint="winget install Rclone.Rclone (Windows) / "
                 "https://rclone.org/install/ (Linux); the start scripts "
                 "install it on demand", critical=False))
    if sys.platform.startswith("win"):
        for var in ("ProgramFiles", "ProgramFiles(x86)"):
            base = __import__("os").environ.get(var, "")
            if base and __import__("os").path.isdir(
                    __import__("os").path.join(base, "WinFsp")):
                out.append(CheckResult("WinFsp", _OK, base + "\\WinFsp"))
                break
        else:
            out.append(CheckResult(
                "WinFsp", _WARN, "not found (needed for rclone drives)",
                hint="winget install WinFsp.WinFsp (needs one UAC prompt); "
                     "the start script installs it on demand",
                critical=False))
    elif sys.platform == "darwin":
        macfuse_ok = (__import__("os").path.exists(
                          "/Library/Filesystems/macfuse.fs")
                      or shutil.which("fsck_macfuse"))
        if macfuse_ok:
            out.append(CheckResult("macFUSE", _OK,
                                   "/Library/Filesystems/macfuse.fs"))
        else:
            out.append(CheckResult(
                "macFUSE", _WARN, "not found (needed for rclone drives)",
                hint="install macFUSE (https://osxfuse.github.io/); "
                     "rclone + macFUSE is the macOS mount path",
                critical=False))
    else:
        fuse_ok = (__import__("os").path.exists("/dev/fuse")
                   or shutil.which("fusermount")
                   or shutil.which("fusermount3"))
        if fuse_ok:
            out.append(CheckResult("FUSE", _OK, "/dev/fuse + fusermount"))
        else:
            out.append(CheckResult(
                "FUSE", _WARN, "not available (needed for rclone drives)",
                hint="install fuse3 (apt/dnf/pacman); davfs2 is the "
                     "fallback", critical=False))
    tok = cfg.session_token_path
    if tok.exists() and tok.read_text(encoding="utf-8").strip():
        out.append(CheckResult("session token", _OK, str(tok)))
    else:
        out.append(CheckResult(
            "session token", _WARN, "not created yet",
            hint="run 'telebotdrive token' or just start the server — it "
                 "is generated automatically", critical=False))
    return out


async def run_checks(cfg, offline: bool = False) -> list:
    results = [_check_python()]
    results.extend(_check_deps())
    results.extend(_check_env(cfg))

    client = None
    if not offline:
        from .bot.client import TelegramClient
        client = TelegramClient(cfg.bot_token, cfg.api_base,
                                cfg.download_base, proxy=cfg.proxy)
        try:
            try:
                me = await client.get_me()
                results.append(CheckResult(
                    "telegram api", _OK,
                    f"reachable, token valid (@{me.get('username')})"))
            except Exception as exc:
                results.append(CheckResult(
                    "telegram api", _FIX, f"unreachable/invalid: {exc}",
                    hint="check the token, your internet, and "
                         "TELEBOTDRIVE_PROXY when a VPN is required"))
            results.extend(await _check_channel(cfg, client))
        finally:
            await client.close()
    else:
        results.append(CheckResult(
            "telegram api", _WARN, "skipped (--offline)", critical=False))

    results.append(_check_webdav(cfg))
    results.extend(_check_mount_tools(cfg))
    return results


def format_results(results: list) -> str:
    lines = ["TeleBotDrive doctor", "-" * 60]
    for r in results:
        lines.append(f"{r.marker} {r.name:<14} {r.detail}")
        if r.hint:
            lines.append(f"        ↳ {r.hint}")
    n_fix = sum(1 for r in results if r.status == _FIX and r.critical)
    lines.append("-" * 60)
    if n_fix:
        lines.append(f"{n_fix} critical problem(s) — see the [FIX] lines "
                     "above")
    else:
        lines.append("all critical checks passed")
    return "\n".join(lines)


def doctor_exit_code(results: list) -> int:
    return 1 if any(r.status == _FIX and r.critical for r in results) else 0
