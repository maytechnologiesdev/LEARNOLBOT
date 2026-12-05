"""Signed read-only API over the error audit. The L5 dashboard (and L6 incident pages) consume this; until then it is
callable only with the internal signing secret. Returns redacted data only - never tracebacks in list views."""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Header, HTTPException, Query, Request

from app.core.config import get_settings
from app.core.security import verify_signed_request

router = APIRouter(prefix="/internal/admin", tags=["admin-audit"])


async def _verify_get(request: Request, x_timestamp: str | None, x_signature: str | None) -> None:
    try:
        ts = int(x_timestamp or "")
    except ValueError:
        raise HTTPException(status_code=401, detail="unauthorized")
    body = request.url.query.encode()           # GET: the signature covers the query string
    if not x_signature or not verify_signed_request(get_settings().internal_signing_secret, ts, body, x_signature, now=int(time.time())):
        raise HTTPException(status_code=401, detail="unauthorized")


@router.get("/errors")
async def list_errors(request: Request, limit: int = Query(20, ge=1, le=50), hours: int = Query(24, ge=1, le=24 * 30),
                      severity: str | None = None, telegram_id: int | None = None,
                      x_timestamp: str | None = Header(None), x_signature: str | None = Header(None)):
    await _verify_get(request, x_timestamp, x_signature)
    from app.database.session import async_session_factory
    from app.incidents import query as q

    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    async with async_session_factory()() as session:
        rows = await session.run_sync(lambda s: q.recent_errors(s, limit=limit, since=since, severity=severity, telegram_id=telegram_id))
    return {"errors": [{"event_id": r.event_id, "incident_id": r.incident_id, "occurred_at": r.occurred_at.isoformat(),
                        "severity": r.severity, "service": r.service, "issue": r.issue, "exception_type": r.exception_type,
                        "activity": r.activity, "telegram_id": r.telegram_id, "user_message": r.user_message,
                        "correlation_id": r.correlation_id, "occurrences": r.occurrences, "status": r.status} for r in rows]}
