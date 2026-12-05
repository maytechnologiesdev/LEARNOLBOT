"""Callback-data scheme. Every value is a short static action code (<= 64 bytes, A3/A10).

Nothing sensitive or variable-length travels in a button: placement answers carry only the question
number and an option letter, which the server validates against the session stored in Redis.

    pl:go                    start / resume placement
    pq:<n>:<0-3|x>           placement answer for question n ("x" = not sure)
    m:menu | m:level | m:settings | m:help | m:soon
    s:home
    s:t | s:t:<HHMM>         delivery time picker / choose
    s:z | s:z:<index>        timezone picker / choose (index into TIMEZONE_CHOICES)
    s:n | s:n:<count>        daily word count picker / choose
    s:r:<1|0>                reminders on / off
    up:go                    Go Pro (same as /upgrade)
"""
from __future__ import annotations

from app.core.messaging import callback_fits

SEP = ":"


def build(*parts: object) -> str:
    data = SEP.join(str(p) for p in parts)
    if not callback_fits(data):
        raise ValueError(f"callback data too long: {data!r}")
    return data


def parse(data: str | None) -> tuple[str, ...]:
    """Split callback data into parts. Returns () for anything empty."""
    if not data:
        return ()
    return tuple(data.split(SEP))


def parse_int(value: str, low: int, high: int) -> int | None:
    """Strict small-integer parse; None when malformed or out of range (never raises)."""
    if not value.isascii() or not value.isdigit():
        return None
    number = int(value)
    return number if low <= number <= high else None
