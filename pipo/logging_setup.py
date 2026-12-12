"""Logging with secret redaction. Logs go to data/pipo.log (rotating) and stderr."""

from __future__ import annotations

import logging
import re
from logging.handlers import RotatingFileHandler

from .config import data_dir

_SECRET_PATTERNS = [
    re.compile(r"(gsk_|sk-|sk_|hf_|or-|AIza)[A-Za-z0-9_\-]{8,}"),  # common API key prefixes
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]{8,}"),
    re.compile(r"(?i)((?:api[_-]?key|token|authorization)[\"']?\s*[:=]\s*[\"']?)[^\s\"',}]{6,}"),
]


def redact(text: str) -> str:
    for pat in _SECRET_PATTERNS:
        text = pat.sub(lambda m: (m.group(1) if m.groups() else "") + "***REDACTED***", text)
    return text


class RedactingFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


def setup_logging(level: str = "INFO", to_file: bool = True) -> None:
    root = logging.getLogger()
    if getattr(root, "_pipo_configured", False):
        return
    root.setLevel(level)
    fmt = RedactingFormatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s", "%H:%M:%S")
    console = logging.StreamHandler()
    console.setFormatter(fmt)
    root.addHandler(console)
    if to_file:
        fh = RotatingFileHandler(data_dir() / "pipo.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8")
        fh.setFormatter(fmt)
        root.addHandler(fh)
    for noisy in ("httpx", "httpcore", "faster_whisper", "urllib3", "asyncio", "primp", "httpx2"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    root._pipo_configured = True  # type: ignore[attr-defined]
