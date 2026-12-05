"""Stable incident fingerprints so identical errors group into one incident. Stdlib only."""
from __future__ import annotations

import hashlib
import re
import traceback

_NOISE = [
    (re.compile(r"0x[0-9a-fA-F]+"), "0x?"),
    (re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"), "<uuid>"),
    (re.compile(r"\b\d+\b"), "<n>"),
]


def normalise_message(message: str) -> str:
    for pattern, repl in _NOISE:
        message = pattern.sub(repl, message)
    return message.strip()[:300]


def fingerprint(exc: BaseException, service: str = "unknown") -> str:
    """Hash of service + exception type + normalised message + innermost frame (file:function)."""
    tb = traceback.extract_tb(exc.__traceback__)
    frame = f"{tb[-1].filename.rsplit('/', 1)[-1]}:{tb[-1].name}" if tb else "no-frame"
    raw = "|".join([service, type(exc).__qualname__, normalise_message(str(exc)), frame])
    return hashlib.sha256(raw.encode()).hexdigest()[:32]
