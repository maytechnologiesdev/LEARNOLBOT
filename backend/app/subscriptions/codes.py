"""Activation codes: 'OL' + 8 characters from a 32-character unambiguous alphabet. Stdlib only.

Stored ONLY as HMAC-SHA256(pepper, code). The plaintext exists in memory long enough to be shown once to the
issuing admin and is never logged or written to the database.
"""
from __future__ import annotations

import re
import secrets

from app.core.security import hmac_sha256

# 2-9 and A-Z without I and O  = 8 + 24 = 32 symbols (no 0/O, 1/I confusion).
ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
PREFIX = "OL"
BODY_LENGTH = 8
_PATTERN = re.compile(rf"^{PREFIX}[{ALPHABET}]{{{BODY_LENGTH}}}$")
_STRIP = re.compile(r"[\s\-_\u200b\u200c\u200d\ufeff]+")
MAX_INPUT_CHARS = 40


def generate_code() -> str:
    """Cryptographically secure (secrets module)."""
    return PREFIX + "".join(secrets.choice(ALPHABET) for _ in range(BODY_LENGTH))


def normalize_code(raw: str | None) -> str | None:
    """Upper-case, drop spaces/hyphens/zero-width characters. None when it cannot be a valid code."""
    if not raw or len(raw) > MAX_INPUT_CHARS:
        return None
    cleaned = _STRIP.sub("", raw).upper()
    return cleaned if _PATTERN.match(cleaned) else None


def hash_code(pepper: str, code: str) -> str:
    return hmac_sha256(pepper, "activation-code:" + code)


def display_code(code: str) -> str:
    """'OLABCD2345' -> 'OL-ABCD-2345' (normalize_code accepts it back)."""
    return f"{code[:2]}-{code[2:6]}-{code[6:]}"
