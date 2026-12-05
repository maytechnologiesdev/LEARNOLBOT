"""Phase 9: giving learners back the time the server was down. Pure.

The test sweep runs every minute and leaves a heartbeat (`repo.beat`). If the next sweep finds the last heartbeat much older than a minute, the server
was down. A learner who was answering an examination meanwhile could not be heard: Telegram holds their answers and delivers them after the restart, when
the timer would already have run out. So every attempt still open when the server stopped (and every test window still open) is moved later by the time
that was lost. A short gap (a slow minute, a deploy) gives nothing.
"""
from __future__ import annotations

from datetime import datetime

OUTAGE_GAP_SECONDS = 180          # three missed sweeps before it counts as an outage
NORMAL_GAP_SECONDS = 60
MAX_CREDIT_SECONDS = 6 * 3600     # a longer silence than this is NOT given back by itself (0): an admin decides, and a warning alert says so


def credit_seconds(previous: datetime | None, now: datetime) -> int:
    if previous is None:
        return 0
    gap = (now - previous).total_seconds()
    if gap < OUTAGE_GAP_SECONDS:
        return 0
    if gap > MAX_CREDIT_SECONDS:
        return 0
    return int(gap - NORMAL_GAP_SECONDS)


def too_long(previous: datetime | None, now: datetime) -> bool:
    return previous is not None and (now - previous).total_seconds() > MAX_CREDIT_SECONDS
