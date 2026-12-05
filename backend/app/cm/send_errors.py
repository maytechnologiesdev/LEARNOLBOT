"""How a failed Telegram call is understood. Pure, standard library only (aiogram is never imported: errors are told apart by class name).

Moved here from channel_flow in Phase 9 so the send pacer (pacing.py), the job engine (jobs.py) and every flow share ONE reading of an error.
`channel_flow.classify` is still importable from its old place.

  rejected     Telegram refused it, or never received it: certainly NOT sent, so it is safe to try again later (or to give up).
  retry_after  Telegram, or our own pacer, said "slow down": NOT sent. The wait is in `retry_after_of`.
  ambiguous    a timeout or a dropped connection after the request left: it MAY have arrived, so it is never sent a second time.
"""
from __future__ import annotations

import math

_NOT_SENT = {"ClientConnectorError", "ClientConnectorDNSError", "ClientConnectorCertificateError", "ClientProxyConnectionError",
             "ConnectionRefusedError", "gaierror", "TelegramUnauthorizedError"}


class SendDeferred(Exception):
    """The pacer holds a send back instead of making a worker wait a long time. Nothing was sent. The job engine puts the job back for
    `retry_after` seconds WITHOUT counting a failed attempt (a busy minute is not a fault)."""

    def __init__(self, retry_after: float, reason: str):
        self.retry_after = max(0.0, float(retry_after))
        self.reason = reason
        super().__init__(f"{reason} (a send is held back for {math.ceil(self.retry_after)} s)")


def _chain(exc: BaseException) -> list[BaseException]:
    chain, e = [], exc
    while e is not None and len(chain) < 5:
        chain.append(e)
        e = e.__cause__ or e.__context__
    return chain


def classify(exc: BaseException) -> str:
    """'rejected', 'retry_after' or 'ambiguous' (see the module text). A network error whose cause is 'could not connect' is certainly
    not sent, so the server being down never leaves a message in doubt."""
    names = {c.__name__ for x in _chain(exc) for c in type(x).__mro__}
    if names & {"TelegramRetryAfter", "SendDeferred"}:
        return "retry_after"
    if names & {"TelegramForbiddenError", "TelegramBadRequest", "TelegramNotFound"} or names & _NOT_SENT:
        return "rejected"
    return "ambiguous"


def retry_after_of(exc: BaseException) -> float | None:
    """Seconds Telegram or the pacer asked us to wait, or None when this error is not a 'slow down'."""
    if classify(exc) != "retry_after":
        return None
    for x in _chain(exc):
        value = getattr(x, "retry_after", None)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return max(1.0, float(value))
    return 5.0
