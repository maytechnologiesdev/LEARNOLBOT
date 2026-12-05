"""Telegram text helpers. Stdlib only, no framework imports.

Limits (A10): 4096 characters per message, 64 bytes per callback data.
Parse mode is HTML everywhere, so every dynamic value must pass through escape_html().
"""
from __future__ import annotations

import html
from collections.abc import Callable

TELEGRAM_MAX_MESSAGE = 4096
TELEGRAM_MAX_CALLBACK_BYTES = 64


def escape_html(value: object) -> str:
    """Escape text for parse_mode=HTML (&, <, >). Quotes are escaped too, which is always safe."""
    return html.escape(str(value), quote=True)


def callback_fits(data: str) -> bool:
    return 0 < len(data.encode("utf-8")) <= TELEGRAM_MAX_CALLBACK_BYTES


def _hard_cut(word: str, limit: int, measure: Callable[[str], int]) -> list[str]:
    """Cut one over-long token into pieces whose measured size is <= limit."""
    pieces: list[str] = []
    current = ""
    for ch in word:
        if current and measure(current + ch) > limit:
            pieces.append(current)
            current = ""
        current += ch
    if current:
        pieces.append(current)
    return pieces


def split_message(text: str, limit: int = TELEGRAM_MAX_MESSAGE, *, escape: bool = True) -> list[str]:
    """Split PLAIN text into chunks that each fit under `limit` characters AFTER escaping.

    Splits at line breaks first, then spaces, then (only if a single word is longer than the limit)
    mid-word. Chunks are returned already HTML-escaped when escape=True (the default), so the caller
    can send them with parse_mode=HTML. With escape=False the chunks are returned as-is and measured
    as-is; use that only for trusted HTML whose tags never span a line break.
    """
    if limit < 1:
        raise ValueError("limit must be positive")
    esc: Callable[[str], str] = escape_html if escape else (lambda s: s)

    def measure(s: str) -> int:
        return len(esc(s))

    # Break into atoms that can be joined back with their original separators.
    atoms: list[str] = []
    for line in text.split("\n"):
        if measure(line) <= limit:
            atoms.append(line)
            continue
        current = ""
        for word in line.split(" "):
            candidate = word if not current else current + " " + word
            if measure(candidate) <= limit:
                current = candidate
                continue
            if current:
                atoms.append(current)
                current = ""
            if measure(word) <= limit:
                current = word
            else:
                *full, last = _hard_cut(word, limit, measure)
                atoms.extend(full)
                current = last
        if current:
            atoms.append(current)

    chunks: list[str] = []
    buf = ""
    for atom in atoms:
        candidate = atom if not buf else buf + "\n" + atom
        if measure(candidate) <= limit:
            buf = candidate
        else:
            chunks.append(buf)
            buf = atom
    chunks.append(buf)
    # Whitespace-only chunks cannot be sent; drop them but never return an empty list.
    cleaned = [esc(c.strip("\n")) if escape else c.strip("\n") for c in chunks]
    cleaned = [c for c in cleaned if c.strip()]
    return cleaned or [""]
