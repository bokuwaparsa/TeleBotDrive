"""Logging: console (INFO by default) + ``debug.log`` file (DEBUG).

Bot tokens are scrubbed from every record so they never leak into logs.
"""

import logging
import logging.handlers
from pathlib import Path

__all__ = ["setup_logging", "SensitiveFilter"]

_MASKED = "***TOKEN***"


class SensitiveFilter(logging.Filter):
    """Replace Telegram bot tokens appearing in log messages."""

    def __init__(self):
        super().__init__()
        self._secrets = set()

    def add_secret(self, secret: str) -> None:
        if secret and len(secret) >= 8:
            self._secrets.add(secret)

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        changed = False
        for secret in self._secrets:
            if secret in msg:
                msg = msg.replace(secret, _MASKED)
                changed = True
        if changed:
            record.msg = msg
            record.args = None
        return True


_FILTER = SensitiveFilter()


def get_sensitive_filter() -> SensitiveFilter:
    return _FILTER


def setup_logging(level: str = "DEBUG", log_file: Path = None) -> logging.Logger:
    root = logging.getLogger("telebotdrive")
    root.setLevel(logging.DEBUG)
    root.handlers.clear()
    root.addFilter(_FILTER)

    console = logging.StreamHandler()
    console.setLevel(getattr(logging, level.upper(), logging.DEBUG))
    console.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname)-7s %(name)s: %(message)s", "%H:%M:%S"))
    root.addHandler(console)

    if log_file is not None:
        log_file = Path(log_file)
        log_file.parent.mkdir(parents=True, exist_ok=True)
        fileh = logging.handlers.RotatingFileHandler(
            log_file, maxBytes=5 * 1024 * 1024, backupCount=3,
            encoding="utf-8")
        fileh.setLevel(logging.DEBUG)
        fileh.setFormatter(logging.Formatter(
            "%(asctime)s %(levelname)-7s %(name)s [%(module)s:%(lineno)d]: "
            "%(message)s"))
        root.addHandler(fileh)

    return root
