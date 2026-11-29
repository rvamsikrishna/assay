"""Logging with secret redaction as a backstop: tokens must never reach a log file."""

from __future__ import annotations

import logging
import logging.handlers
import re
from pathlib import Path

from assay.analysis.secret_scan import mask_secrets
from assay.git.runner import redact

_TOKEN_PARAM = re.compile(r"([?&]token=)[^&\s\"']+")


def _redact(text: str) -> str:
    return _TOKEN_PARAM.sub(r"\1[redacted]", redact(mask_secrets(text)))


class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = _redact(record.exc_text)
        record.msg = _redact(message)
        record.args = None
        return True


def configure_logging(logs_dir: Path, level: int = logging.INFO) -> None:
    logs_dir.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    handlers: list[logging.Handler] = [
        logging.StreamHandler(),
        logging.handlers.RotatingFileHandler(
            logs_dir / "assay.log", maxBytes=5_000_000, backupCount=3, encoding="utf-8"
        ),
    ]
    root = logging.getLogger()
    root.setLevel(level)
    for handler in list(root.handlers):
        root.removeHandler(handler)
    for handler in handlers:
        handler.setFormatter(formatter)
        handler.addFilter(RedactingFilter())
        root.addHandler(handler)
    # One line per request (the page polls and streams) was 93% of the log; failed requests
    # still log through uvicorn.error.
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
