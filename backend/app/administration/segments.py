"""Broadcast audiences. Pure (no database): parsing, labels and the string stored on the announcement."""
from __future__ import annotations

from dataclasses import dataclass

from app.core.errors import ValidationFailure
from app.core.messaging import escape_html

LEVELS = (1, 2, 3, 4, 5)


@dataclass(frozen=True)
class Segment:
    kind: str                  # all | free | pro | level
    level: int | None = None

    @property
    def key(self) -> str:
        return f"level:{self.level}" if self.kind == "level" else self.kind

    @property
    def label(self) -> str:
        return {"all": "everyone", "free": "Free learners", "pro": "Pro learners"}.get(self.kind, f"Level {self.level} learners")


def parse_segment(raw: str | None) -> Segment:
    """'all' | 'free' | 'pro' | 'level:3' (also 'l3' or '3')."""
    value = (raw or "").strip().lower()
    if value in ("all", "free", "pro"):
        return Segment(value)
    digits = value.removeprefix("level:").removeprefix("level").removeprefix("l").strip(": ")
    if digits.isdigit() and int(digits) in LEVELS:
        return Segment("level", int(digits))
    raise ValidationFailure("Choose an audience: all, free, pro or a level from 1 to 5.")


def validate_text(text: str | None, max_chars: int) -> str:
    cleaned = (text or "").strip()
    if len(cleaned) < 3:
        raise ValidationFailure("The announcement is empty. Send the text you want learners to receive.")
    if len(cleaned) > max_chars:
        raise ValidationFailure(f"That announcement is {len(cleaned)} characters. The limit is {max_chars}.")
    return cleaned


def announcement_html(text: str) -> str:
    """Exactly what a learner receives (and what the admin previews). The admin's text is escaped, never trusted as HTML."""
    return "📢 <b>MAY LEARNOL</b>\n\n" + escape_html(text)
