"""Redaction of secrets from log records and incident context. Stdlib only."""
from __future__ import annotations

import re
from typing import Any

REDACTED = "[REDACTED]"

_SENSITIVE_KEYS = (
    "password", "passwd", "secret", "token", "api_key", "apikey", "authorization",
    "cookie", "set-cookie", "activation_code", "code", "pepper", "master_key",
    "private_key", "access_key", "session",
)

# Free-text patterns
_PATTERNS = [
    # Telegram bot token: 123456789:AA... (35 chars)
    (re.compile(r"(?<![0-9])\d{6,}:[A-Za-z0-9_-]{30,}"), REDACTED),
    # Bearer / Basic auth values
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"), r"\1 " + REDACTED),
    # key=value or key: value for sensitive key names
    (re.compile(
        r"(?i)\b(password|passwd|secret|token|api[_-]?key|authorization|cookie|activation[_-]?code|pepper|master[_-]?key)"
        r"(\"?\s*[:=]\s*\"?)([^\s\"',;&}]+)"), r"\1\2" + REDACTED),
    # Activation codes: OL + 8 characters (hyphens/spaces tolerated)
    (re.compile(r"(?i)\bOL[\s-]?[2-9A-HJ-NP-Z]{4}[\s-]?[2-9A-HJ-NP-Z]{4}\b"), REDACTED),
    # Google API keys
    (re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"), REDACTED),
    # Postgres/redis URLs with passwords
    (re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://[^:/\s@]+:)([^@\s]+)(@)"), r"\1" + REDACTED + r"\3"),
]


def _is_sensitive_key(key: str) -> bool:
    k = key.lower().replace("-", "_")
    return any(s in k for s in _SENSITIVE_KEYS)


def redact_text(text: str) -> str:
    for pattern, repl in _PATTERNS:
        text = pattern.sub(repl, text)
    return text


def redact(value: Any, _depth: int = 0) -> Any:
    """Recursively redact dict keys that look sensitive and secret patterns in strings."""
    if _depth > 8:
        return REDACTED
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return {k: (REDACTED if isinstance(k, str) and _is_sensitive_key(k) else redact(v, _depth + 1))
                for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [redact(v, _depth + 1) for v in value]
    return value
