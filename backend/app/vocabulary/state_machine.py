"""Publication state machine. Stdlib only.

    draft -> pending_approval -> approved -> published
                  |   |             |           |
               rejected  archived   archived    archived / back to pending (unpublish to edit)

GENERATING and VALIDATING are RESERVED for L2 (trust pipeline); no transition reaches them in v1.
"""
from __future__ import annotations

from app.core.errors import ValidationFailure

DRAFT = "draft"
PENDING = "pending_approval"
APPROVED = "approved"
PUBLISHED = "published"
REJECTED = "rejected"
ARCHIVED = "archived"
RESERVED_L2 = ("generating", "validating")

STATES = (DRAFT, PENDING, APPROVED, PUBLISHED, REJECTED, ARCHIVED)
LIVE_STATES = (DRAFT, PENDING, APPROVED, PUBLISHED)       # occupy their headword (duplicate detection)
LEARNER_VISIBLE_STATES = (PUBLISHED,)

TRANSITIONS: dict[str, frozenset[str]] = {
    DRAFT: frozenset({PENDING, ARCHIVED}),
    PENDING: frozenset({APPROVED, REJECTED, DRAFT, ARCHIVED}),
    APPROVED: frozenset({PUBLISHED, PENDING, ARCHIVED}),
    PUBLISHED: frozenset({PENDING, ARCHIVED}),             # PENDING = unpublish so it can be edited
    REJECTED: frozenset({DRAFT, ARCHIVED}),
    ARCHIVED: frozenset({DRAFT}),
}
REASON_REQUIRED = frozenset({REJECTED, ARCHIVED})
EDITABLE_STATES = frozenset({DRAFT, PENDING, REJECTED})


def can_transition(current: str, target: str) -> bool:
    return target in TRANSITIONS.get(current, frozenset())


def check_transition(current: str, target: str, reason: str | None = None) -> str:
    """Return the cleaned reason, or raise ValidationFailure (safe to show an admin)."""
    if current not in TRANSITIONS or target not in STATES:
        raise ValidationFailure(f"Unknown status: {current} -> {target}.")
    if not can_transition(current, target):
        raise ValidationFailure(f"A {current.replace('_', ' ')} word cannot become {target.replace('_', ' ')}.")
    reason = (reason or "").strip()
    if target in REASON_REQUIRED and len(reason) < 3:
        raise ValidationFailure(f"A reason is required to move a word to {target}.")
    return reason[:300]
