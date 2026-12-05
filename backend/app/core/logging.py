"""Structured JSON logging with redaction and correlation ID. Stdlib only."""
from __future__ import annotations

import json
import logging as _logging
import sys
import threading
import time
from datetime import datetime, timezone

from app.core.correlation import get_correlation_id
from app.core.redaction import redact, redact_text

_RESERVED = set(_logging.LogRecord("", 0, "", 0, "", (), None).__dict__) | {"message", "asctime"}


class RedactionFilter(_logging.Filter):
    """Redacts the message, args and any extra fields before any handler sees them."""

    def filter(self, record: _logging.LogRecord) -> bool:
        try:
            record.msg = redact_text(record.getMessage())
            record.args = ()
        except Exception:  # never let logging crash the app
            record.msg = "[unformattable log message]"
            record.args = ()
        for key in list(record.__dict__):
            if key not in _RESERVED:
                record.__dict__[key] = redact({key: record.__dict__[key]})[key]
        if record.exc_text:
            record.exc_text = redact_text(record.exc_text)
        return True


class JsonFormatter(_logging.Formatter):
    def format(self, record: _logging.LogRecord) -> str:
        payload = {
            "ts": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "correlation_id": get_correlation_id(),
        }
        for key, val in record.__dict__.items():
            if key not in _RESERVED and key != "correlation_id":
                payload[key] = val
        if record.exc_info:
            payload["exception"] = redact_text(self.formatException(record.exc_info))
        return json.dumps(payload, default=str, ensure_ascii=False)


_NEVER_PERSIST = ("sqlalchemy", "asyncpg", "psycopg", "alembic", "celery", "kombu", "redis", "urllib3", "httpx", "httpcore", "uvicorn.access")


class DbLogHandler(_logging.Handler):
    """Persists WARNING+ lines to system_logs so /logs can show them (N6). Best effort, never raises, never recurses.

    The RedactionFilter runs before emit(), so only redacted text reaches the table. If the database is unreachable the
    handler switches itself off for `cooldown` seconds instead of slowing every log call down.
    """

    def __init__(self, level: int = _logging.WARNING, cooldown: float = 60.0, clock=time.monotonic):
        super().__init__(level)
        self._busy = threading.local()
        self._off_until = 0.0
        self._cooldown = cooldown
        self._clock = clock

    def emit(self, record: _logging.LogRecord) -> None:
        if record.name.startswith(_NEVER_PERSIST) or getattr(self._busy, "on", False) or self._clock() < self._off_until:
            return
        self._busy.on = True
        try:
            self._write(record)
        except Exception:  # noqa: BLE001 - logging must never break the app
            self._off_until = self._clock() + self._cooldown
        finally:
            self._busy.on = False

    def _write(self, record: _logging.LogRecord) -> None:
        from app.database.models import SystemLog
        from app.database.session import sync_session_factory

        with sync_session_factory()() as session:
            session.add(SystemLog(level=record.levelname[:12], logger=record.name[:120],
                                  message=str(record.getMessage())[:2000], correlation_id=get_correlation_id()))
            session.commit()


def configure_logging(level: str = "INFO", stream=None, persist_warnings: bool = False) -> None:
    handler = _logging.StreamHandler(stream or sys.stdout)
    handler.setFormatter(JsonFormatter())
    handler.addFilter(RedactionFilter())
    handlers: list[_logging.Handler] = [handler]
    if persist_warnings:
        db_handler = DbLogHandler()
        db_handler.addFilter(RedactionFilter())
        handlers.append(db_handler)
    root = _logging.getLogger()
    root.handlers[:] = handlers
    root.setLevel(level.upper())


def get_logger(name: str) -> _logging.Logger:
    return _logging.getLogger(name)
