"""Alert text for critical incidents. Pure (stdlib only): no database, so it is unit-tested directly.

Alert text carries: reference, severity, title, affected-learner count, service, time, status. Never a stack trace,
file path, SQL, secret or message text from a learner: `safe_text` removes those before anything is written.
"""
from __future__ import annotations

import re
import uuid
from datetime import datetime

from app.core.redaction import redact_text
from app.incidents.format import fmt_time

_TRACEBACK = re.compile(r"Traceback \(most recent call last\):.*", re.S)
_FILE_LINE = re.compile(r'File "[^"]*"(, line \d+)?(, in \S+)?')
_PATH = re.compile(r"(?:[A-Za-z]:)?(?:[\\/][\w.\-]+){2,}[\\/]?")
_PYFILE = re.compile(r"\b[\w\-]+\.py\b")
_SQL = re.compile(r"(?is)\b(select|insert|update|delete)\b.{0,400}?\b(from|into|set|where)\b.*")
_SPACE = re.compile(r"\s+")


def safe_text(value: object, limit: int = 120) -> str:
    """Make free text safe for an alert: no traceback, paths, SQL or secrets; one line; shortened."""
    text = redact_text(str(value or ""))
    text = _TRACEBACK.sub("", text)
    text = _FILE_LINE.sub("", text)
    text = _SQL.sub("[query]", text)
    text = _PATH.sub("[path]", text)
    text = _PYFILE.sub("[file]", text)
    text = _SPACE.sub(" ", text).strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def alert_reference(incident_id: uuid.UUID | str) -> str:
    return "INC-" + str(incident_id).replace("-", "")[:8].upper()


def format_alert(*, incident_id, severity: str, title: str, affected_users: int, service: str, occurred_at: datetime,
                 status: str, occurrences: int = 1) -> tuple[str, str]:
    """(notification title, notification body). Plain text; the Telegram template escapes it."""
    ref = alert_reference(incident_id)
    heading = f"{severity.upper()} incident {ref}: {safe_text(title, 90)}"
    body = "\n".join([f"Reference: {ref}", f"Severity: {severity.upper()}", f"Issue: {safe_text(title, 160)}",
                      f"Service: {safe_text(service, 40)}", f"Affected learners: {affected_users}", f"Seen: {occurrences} times",
                      f"Time: {fmt_time(occurred_at)}", f"Status: {safe_text(status, 20)}"])
    return heading, body
