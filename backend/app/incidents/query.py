"""Read side of the error audit: plain ErrorRow data for the admin bot and the future dashboard (L5/L6).

Sync Session (call through `session.run_sync` from async code). Everything returned is already redacted at write time.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import String, case, cast, func, select
from sqlalchemy.orm import Session

from app.database.models import Incident, IncidentAffectedUser, IncidentEvent
from app.incidents.format import ErrorRow, IncidentRow

MAX_LIMIT = 50


def _row(ev: IncidentEvent, inc: Incident, *, with_tb: bool = False) -> ErrorRow:
    return ErrorRow(
        event_id=str(ev.id), incident_id=str(inc.id), occurred_at=ev.occurred_at, severity=inc.severity, service=inc.service,
        issue=inc.title, exception_type=ev.exception_type, activity=ev.activity, telegram_id=ev.telegram_id,
        user_message=ev.user_message, correlation_id=ev.correlation_id, occurrences=inc.occurrence_count, status=inc.status,
        update_kind=ev.update_kind, traceback=ev.traceback if with_tb else "")


def recent_errors(session: Session, *, limit: int = 10, since: datetime | None = None, severity: str | None = None,
                  telegram_id: int | None = None, service: str | None = None) -> list[ErrorRow]:
    q = select(IncidentEvent, Incident).join(Incident, Incident.id == IncidentEvent.incident_id)
    if since:
        q = q.where(IncidentEvent.occurred_at >= since)
    if severity:
        q = q.where(Incident.severity == severity)
    if telegram_id is not None:
        q = q.where(IncidentEvent.telegram_id == telegram_id)
    if service:
        q = q.where(Incident.service == service)
    q = q.order_by(IncidentEvent.occurred_at.desc()).limit(max(1, min(limit, MAX_LIMIT)))
    return [_row(ev, inc) for ev, inc in session.execute(q)]


def find_error(session: Session, ref: str) -> ErrorRow | None:
    """Look up one event by a full UUID or the 8-character prefix shown in lists."""
    ref = ref.strip().lower()
    try:
        row = session.execute(select(IncidentEvent, Incident).join(Incident, Incident.id == IncidentEvent.incident_id)
                              .where(IncidentEvent.id == uuid.UUID(ref))).first()
    except ValueError:
        if not (4 <= len(ref) <= 12 and all(c in "0123456789abcdef-" for c in ref)):
            return None
        rows = session.execute(select(IncidentEvent, Incident).join(Incident, Incident.id == IncidentEvent.incident_id)
                               .where(cast(IncidentEvent.id, String).like(f"{ref}%"))
                               .order_by(IncidentEvent.occurred_at.desc()).limit(1)).all()
        row = rows[0] if rows else None
    return _row(row[0], row[1], with_tb=True) if row else None


def today_summary(session: Session, now: datetime | None = None) -> tuple[int, int, int, list[tuple[str, int]]]:
    now = now or datetime.now(timezone.utc)
    since = now - timedelta(hours=24)
    total = session.scalar(select(func.count()).select_from(IncidentEvent).where(IncidentEvent.occurred_at >= since)) or 0
    users = session.scalar(select(func.count(func.distinct(IncidentEvent.telegram_id))).where(
        IncidentEvent.occurred_at >= since, IncidentEvent.telegram_id.is_not(None))) or 0
    open_n = session.scalar(select(func.count()).select_from(Incident).where(Incident.status != "resolved")) or 0
    top = session.execute(select(Incident.title, func.count(IncidentEvent.id)).join(IncidentEvent, IncidentEvent.incident_id == Incident.id)
                          .where(IncidentEvent.occurred_at >= since).group_by(Incident.title)
                          .order_by(func.count(IncidentEvent.id).desc()).limit(5)).all()
    return total, users, open_n, [(t, n) for t, n in top]


# ---------------------------------------------------------------- N6: incident-level queries for /incidents
_SEVERITY_ORDER = case((Incident.severity == "critical", 3), (Incident.severity == "high", 2), (Incident.severity == "medium", 1), else_=0)


def _incident_rows(session: Session, incidents: list[Incident]) -> list[IncidentRow]:
    if not incidents:
        return []
    ids = [i.id for i in incidents]
    counts = dict(session.execute(select(IncidentAffectedUser.incident_id, func.count()).where(
        IncidentAffectedUser.incident_id.in_(ids)).group_by(IncidentAffectedUser.incident_id)).all())
    firsts: dict = {}
    for inc_id, tg, activity in session.execute(select(IncidentAffectedUser.incident_id, IncidentAffectedUser.telegram_id,
                                                       IncidentAffectedUser.activity)
                                                .where(IncidentAffectedUser.incident_id.in_(ids))
                                                .order_by(IncidentAffectedUser.first_affected_at, IncidentAffectedUser.telegram_id)):
        firsts.setdefault(inc_id, []).append((tg, activity))
    out = []
    for inc in incidents:
        who = firsts.get(inc.id, [])
        out.append(IncidentRow(
            incident_id=str(inc.id), severity=inc.severity, status=inc.status, service=inc.service, category=inc.category,
            title=inc.title, occurrences=inc.occurrence_count, affected_users=int(counts.get(inc.id, 0)),
            first_affected=tuple(tg for tg, _ in who[:5]), first_seen_at=inc.first_seen_at, last_seen_at=inc.last_seen_at,
            activities=tuple(dict.fromkeys(a for _, a in who if a))[:3]))
    return out


def open_incidents(session: Session, limit: int = 8) -> list[IncidentRow]:
    """Unresolved incidents, worst first, then most recent."""
    rows = session.scalars(select(Incident).where(Incident.status != "resolved")
                           .order_by(_SEVERITY_ORDER.desc(), Incident.last_seen_at.desc()).limit(max(1, min(limit, 20)))).all()
    return _incident_rows(session, list(rows))


def find_incident(session: Session, ref: str) -> IncidentRow | None:
    """By 'INC-1A2B3C4D', the 8 hex characters, or a full UUID."""
    ref = ref.strip().lower().removeprefix("inc-")
    inc = None
    try:
        inc = session.get(Incident, uuid.UUID(ref))
    except ValueError:
        if 4 <= len(ref) <= 12 and all(c in "0123456789abcdef-" for c in ref):
            inc = session.scalars(select(Incident).where(cast(Incident.id, String).like(f"{ref}%"))
                                  .order_by(Incident.last_seen_at.desc()).limit(1)).first()
    return _incident_rows(session, [inc])[0] if inc else None
