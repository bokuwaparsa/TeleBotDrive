"""Configuration loading: environment variables + optional .env file.

Precedence (highest wins):
    1. real process environment
    2. discovered ``.env`` file (see :func:`find_env_file`)
    3. built-in defaults

The ``.env`` search order (first existing file wins):
    1. ``TELEBOTDRIVE_ENV_FILE`` — explicit path from the environment
    2. ``.env`` in the current working directory
    3. ``.env`` next to the project root — the first ancestor of the cwd
       (and of the installed package) that contains ``pyproject.toml``;
       this makes ``telebotdrive serve`` work from any working directory,
       including Windows auto-start where cwd is ``C:\\Windows\\System32``
    4. ``~/.telebotdrive/.env``
"""

import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

__all__ = ["Config", "load_config", "load_dotenv", "find_env_file",
           "normalize_channel_id"]

log = logging.getLogger("telebotdrive.config")


def find_env_file(cwd: Optional[Path] = None,
                  package_file: Optional[Path] = None) -> Optional[Path]:
    """Locate the .env file to load (see module docstring for the order).

    ``cwd``/``package_file`` are overridable for tests; production callers
    use the defaults (current directory / this module's location).
    """
    explicit = os.environ.get("TELEBOTDRIVE_ENV_FILE", "").strip()
    if explicit:
        p = Path(explicit).expanduser()
        if p.is_file():
            return p
        log.warning("TELEBOTDRIVE_ENV_FILE=%s does not exist; falling back "
                    "to the standard search", explicit)
    base_cwd = cwd or Path.cwd()
    base_pkg = package_file or Path(__file__).resolve()
    candidates = [base_cwd / ".env"]
    # project root: nearest ancestor with pyproject.toml, for the cwd and
    # for the installed package location
    for base in (base_cwd, base_pkg):
        for parent in [base, *base.parents]:
            if (parent / "pyproject.toml").is_file():
                candidates.append(parent / ".env")
                break
    candidates.append(Path.home() / ".telebotdrive" / ".env")
    seen = set()
    for cand in candidates:
        key = str(cand)
        if key in seen:
            continue
        seen.add(key)
        if cand.is_file():
            return cand
    return None


def load_dotenv(path: Optional[Path] = None) -> dict:
    """Tiny .env parser (no external dependency).

    Supports ``KEY=value`` lines, ``export`` prefixes, comments and both
    quote styles. Values already present in the environment are NOT
    overwritten. Returns the dict of keys that were loaded. When ``path``
    is None the file is located with :func:`find_env_file`.
    """
    if path is None:
        path = find_env_file()
    loaded = {}
    if path is None or not path.is_file():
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


def normalize_channel_id(value: int) -> int:
    """Channels and supergroups need the ``-100`` prefix.

    A positive id like ``5748273097`` (what users often copy) becomes
    ``-1005748273097``. Negative ids (already prefixed channels, or plain
    basic-group ids) pass through unchanged.
    """
    if value > 0:
        return int(f"-100{value}")
    return value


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
    env_file: Optional[Path] = None  # which .env file was discovered/loaded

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
            if self.env_file:
                where = f" (loaded {self.env_file})"
            else:
                where = (" (no .env file found — searched TELEBOTDRIVE_"
                         "ENV_FILE, the current directory, the project root "
                         "and ~/.telebotdrive/.env)")
            problems.append(
                "TELEGRAM_BOT_TOKEN is missing or malformed "
                "(get one from @BotFather)" + where
            )
        if self.chunk_size < 64 * 1024:
            problems.append("TELEBOTDRIVE_CHUNK_SIZE must be at least 64 KiB")
        if self.encrypt and not self.encryption_key:
            problems.append(
                "TELEBOTDRIVE_ENCRYPT=1 requires TELEBOTDRIVE_ENCRYPTION_KEY"
            )
        return problems


def load_config(load_env: bool = True, cwd: Optional[Path] = None,
                package_file: Optional[Path] = None) -> Config:
    """Build a :class:`Config` from the environment (plus discovered .env).

    ``cwd``/``package_file`` are passed through to :func:`find_env_file`
    (test overloads).
    """
    env_file = (find_env_file(cwd=cwd, package_file=package_file)
                if load_env else None)
    loaded = load_dotenv(env_file) if env_file else {}
    if env_file:
        log.debug("loaded .env file: %s (%d keys)", env_file, len(loaded))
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
        env_file=env_file,
    )
    if cfg.channel_id is not None and cfg.channel_id > 0:
        fixed = normalize_channel_id(cfg.channel_id)
        log.info("TELEBOTDRIVE_CHANNEL_ID %d is missing the -100 prefix; "
                 "using %d", cfg.channel_id, fixed)
        cfg.channel_id = fixed
    return cfg
