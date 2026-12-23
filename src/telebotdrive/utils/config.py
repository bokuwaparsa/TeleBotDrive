"""Configuration loading: environment variables + optional .env file.

Precedence (highest wins):
    1. real process environment
    2. ``.env`` in the current working directory
    3. built-in defaults
"""

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

__all__ = ["Config", "load_config", "load_dotenv"]


def load_dotenv(path: Optional[Path] = None) -> dict:
    """Tiny .env parser (no external dependency).

    Supports ``KEY=value`` lines, ``export`` prefixes, comments and both
    quote styles. Values already present in the environment are NOT
    overwritten. Returns the dict of keys that were loaded.
    """
    if path is None:
        path = Path.cwd() / ".env"
    loaded = {}
    if not path.is_file():
        return loaded
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return loaded
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):]
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if not key:
            continue
        if key in os.environ:
            continue
        os.environ[key] = value
        loaded[key] = value
    return loaded


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


@dataclass
class Config:
    bot_token: str = ""
    channel_id: Optional[int] = None
    owner_id: Optional[int] = None

    chunk_size: int = 16 * 1024 * 1024  # 16 MiB; < 20 MB Bot API download cap
    api_base: str = "https://api.telegram.org"
    file_base: str = ""  # computed from api_base when empty
    proxy: str = ""  # optional HTTP proxy for Bot API traffic

    webdav_host: str = "127.0.0.1"
    webdav_port: int = 8764
    webdav_token: str = ""  # generated per session when empty

    encrypt: bool = False
    encryption_key: str = ""

    index_mirror: bool = True

    data_dir: Path = field(default_factory=lambda: Path.home() / ".telebotdrive")
    log_level: str = "DEBUG"

    # -- derived ---------------------------------------------------------
    @property
    def download_base(self) -> str:
        if self.file_base:
            return self.file_base.rstrip("/")
        return f"{self.api_base.rstrip('/')}/file/bot{self.bot_token}"

    @property
    def db_path(self) -> Path:
        return Path(self.data_dir) / "index.db"

    @property
    def log_path(self) -> Path:
        return Path(self.data_dir) / "debug.log"

    @property
    def session_token_path(self) -> Path:
        return Path(self.data_dir) / "session-token"

    def ensure_dirs(self) -> None:
        Path(self.data_dir).mkdir(parents=True, exist_ok=True)

    def validate(self) -> list:
        """Return a list of human-readable configuration problems."""
        problems = []
        if not self.bot_token or ":" not in self.bot_token:
            problems.append(
                "TELEGRAM_BOT_TOKEN is missing or malformed "
                "(get one from @BotFather)"
            )
        if self.chunk_size < 64 * 1024:
            problems.append("TELEBOTDRIVE_CHUNK_SIZE must be at least 64 KiB")
        if self.encrypt and not self.encryption_key:
            problems.append(
                "TELEBOTDRIVE_ENCRYPT=1 requires TELEBOTDRIVE_ENCRYPTION_KEY"
            )
        return problems


def load_config(load_env: bool = True) -> Config:
    """Build a :class:`Config` from the environment (plus ``.env``)."""
    if load_env:
        load_dotenv()
    cfg = Config(
        bot_token=_env("TELEGRAM_BOT_TOKEN").strip(),
        channel_id=(int(_env("TELEBOTDRIVE_CHANNEL_ID"))
                    if _env("TELEBOTDRIVE_CHANNEL_ID").strip() else None),
        owner_id=(int(_env("TELEBOTDRIVE_OWNER_ID"))
                  if _env("TELEBOTDRIVE_OWNER_ID").strip() else None),
        chunk_size=_env_int("TELEBOTDRIVE_CHUNK_SIZE", 16 * 1024 * 1024),
        api_base=_env("TELEBOTDRIVE_API_BASE",
                      "https://api.telegram.org").strip().rstrip("/"),
        file_base=_env("TELEBOTDRIVE_FILE_BASE").strip().rstrip("/"),
        proxy=_env("TELEBOTDRIVE_PROXY").strip(),
        webdav_host=_env("TELEBOTDRIVE_WEBDAV_HOST", "127.0.0.1").strip(),
        webdav_port=_env_int("TELEBOTDRIVE_WEBDAV_PORT", 8764),
        webdav_token=_env("TELEBOTDRIVE_WEBDAV_TOKEN").strip(),
        encrypt=_env_bool("TELEBOTDRIVE_ENCRYPT", False),
        encryption_key=_env("TELEBOTDRIVE_ENCRYPTION_KEY"),
        index_mirror=_env_bool("TELEBOTDRIVE_INDEX_MIRROR", True),
        data_dir=Path(_env("TELEBOTDRIVE_DATA_DIR").strip() or
                      (Path.home() / ".telebotdrive")),
        log_level=_env("TELEBOTDRIVE_LOG_LEVEL", "DEBUG").strip().upper(),
    )
    return cfg
