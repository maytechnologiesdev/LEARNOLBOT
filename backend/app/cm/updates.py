"""Duplicate-update decision. Pure. The SQL that applies it is in app/cm/store.py.

claim  -> the first delivery of an update_id, OR a re-delivery of one whose earlier processing never finished
          (the process died) and is older than PROCESSING_SECONDS
complete -> processing finished; every later delivery is ignored
"""
from __future__ import annotations

from datetime import datetime, timedelta

PROCESSING_SECONDS = 60
RETENTION_DAYS = 7


def decide(existing_received_at: datetime | None, existing_completed_at: datetime | None, now: datetime) -> str:
    """'new' | 'reclaim' | 'duplicate'."""
    if existing_received_at is None:
        return "new"
    if existing_completed_at is not None:
        return "duplicate"
    if now - existing_received_at >= timedelta(seconds=PROCESSING_SECONDS):
        return "reclaim"
    return "duplicate"          # another delivery is processing it right now
