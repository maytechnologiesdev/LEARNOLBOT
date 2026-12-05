"""Exception hierarchy and friendly-message mapper. Stdlib only (no framework imports)."""
from __future__ import annotations

GENERIC_MESSAGE = "Something went wrong on our side. We've been notified and are looking into it. Please try again in a moment."


class LearnolError(Exception):
    """Base for all application errors."""

    #: Safe text that may be shown to a learner. Never put internals here.
    user_message: str = GENERIC_MESSAGE
    #: Whether this should create an incident (user mistakes should not).
    record_incident: bool = True

    def __init__(self, message: str | None = None, *, user_message: str | None = None, context: dict | None = None):
        super().__init__(message or self.__class__.__name__)
        if user_message is not None:
            self.user_message = user_message
        self.context = context or {}


class UserFacingError(LearnolError):
    """An expected condition whose message is safe and useful to show the learner."""

    record_incident = False

    def __init__(self, user_message: str, *, context: dict | None = None):
        super().__init__(user_message, user_message=user_message, context=context)


class ValidationFailure(UserFacingError):
    """Learner input was invalid."""


class RetryableError(LearnolError):
    """Transient failure; the caller or queue should retry."""

    user_message = "We hit a temporary problem. Please try again in a moment."


class FatalError(LearnolError):
    """Unrecoverable failure; do not retry."""


def to_user_message(exc: BaseException) -> str:
    """Map ANY exception to a friendly message. Never returns exception text, paths or SQL."""
    if isinstance(exc, LearnolError):
        return exc.user_message
    return GENERIC_MESSAGE
