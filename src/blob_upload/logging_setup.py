"""JSON-lines logging with credential redaction (Constitution Principle IV).

Record format: specs/001-cross-env-blob-upload/contracts/cli-contract.md
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone
from typing import Any, TextIO

from . import redact as _redact

# Attributes every LogRecord has; anything else came from `extra=`.
_STANDARD_ATTRS = frozenset(
    vars(logging.LogRecord("", 0, "", 0, "", None, None)).keys()
) | {"message", "asctime", "taskName"}

_HANDLER_MARK = "_blob_upload_handler"


def _extras(record: logging.LogRecord) -> dict[str, Any]:
    return {k: v for k, v in record.__dict__.items() if k not in _STANDARD_ATTRS}


def _redact_value(redactor: _redact.Redactor, value: Any) -> Any:
    if isinstance(value, str):
        return redactor.redact(value)
    if isinstance(value, dict):
        return {k: _redact_value(redactor, v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact_value(redactor, v) for v in value]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return redactor.redact(str(value))


class RedactionFilter(logging.Filter):
    """Rewrites the message, extra fields and exception text of every record."""

    def __init__(self, redactor: _redact.Redactor | None = None) -> None:
        super().__init__()
        self._redactor = redactor

    @property
    def redactor(self) -> _redact.Redactor:
        return self._redactor or _redact.default

    def filter(self, record: logging.LogRecord) -> bool:
        r = self.redactor
        record.msg = r.redact(record.getMessage())
        record.args = None
        if record.exc_info:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
            record.exc_info = None
        if record.exc_text:
            record.exc_text = r.redact(record.exc_text)
        if record.stack_info:
            record.stack_info = r.redact(record.stack_info)
        for key, value in _extras(record).items():
            record.__dict__[key] = _redact_value(r, value)
        return True


class JsonFormatter(logging.Formatter):
    """One JSON object per line: ts, level, event, msg, then any extra fields."""

    def __init__(self, redactor: _redact.Redactor | None = None) -> None:
        super().__init__()
        self._redactor = redactor

    def format(self, record: logging.LogRecord) -> str:
        created = datetime.fromtimestamp(record.created, tz=timezone.utc)
        out: dict[str, Any] = {
            "ts": created.strftime("%Y-%m-%dT%H:%M:%S.") + f"{int(record.msecs):03d}Z",
            "level": record.levelname,
            "event": getattr(record, "event", "log"),
            "msg": record.getMessage(),
        }
        for key, value in _extras(record).items():
            if key != "event":
                out[key] = value
        if record.exc_info:
            out["exc"] = self.formatException(record.exc_info)
        elif record.exc_text:
            out["exc"] = record.exc_text
        line = json.dumps(out, default=str, ensure_ascii=False)
        # Last line of defence: catches anything that bypassed the filter.
        return (self._redactor or _redact.default).redact(line)


def configure(level: str = "INFO", stream: TextIO | None = None) -> None:
    """Install a single JSON handler on the root logger. Safe to call more than once."""
    root = logging.getLogger()
    for handler in list(root.handlers):
        if getattr(handler, _HANDLER_MARK, False):
            root.removeHandler(handler)
    handler = logging.StreamHandler(stream or sys.stdout)
    setattr(handler, _HANDLER_MARK, True)
    handler.setFormatter(JsonFormatter())
    handler.addFilter(RedactionFilter())
    root.addHandler(handler)
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
