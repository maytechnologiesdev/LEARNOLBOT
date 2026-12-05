"""Critical-incident alerts to the Super Admin (N6).

An alert is a row in admin_notifications (the same outbox the N5 payment alerts use); the one-minute sweep task pushes
it to Telegram. The row is written in the SAME transaction as the incident, so an alert can never describe an
incident that was rolled back. De-duplication is one atomic UPDATE on incidents.last_alerted_at, so two workers
recording the same incident at the same moment still produce exactly one alert per cooldown.

Alert text carries: reference, severity, title, affected-learner count, service, time, status. Never a stack trace,
file path, SQL, secret or message text from a learner: `safe_text` removes those before anything is written.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import or_, update
from sqlalchemy.orm import Session

from app.administration.notifications import AdminNotificationService
from app.core.logging import get_logger
from app.database.models import Incident
from app.incidents.alert_text import alert_reference, format_alert, safe_text  # noqa: F401  (re-exported)
from app.incidents.severity import should_alert

log = get_logger("alerts")

def claim_alert(session: Session, incident_id, now: datetime, cooldown_minutes: int) -> bool:
    """Atomically take the right to alert. True for exactly one caller per cooldown."""
    cutoff = now - timedelta(minutes=cooldown_minutes)
    result = session.execute(update(Incident).where(
        Incident.id == incident_id, or_(Incident.last_alerted_at.is_(None), Incident.last_alerted_at <= cutoff))
        .values(last_alerted_at=now))
    return result.rowcount == 1


def alert_incident(session: Session, incident: Incident, *, affected_users: int, occurrences: int, cooldown_minutes: int,
                   now: datetime | None = None) -> bool:
    """Queue one Super Admin alert for a critical incident. Returns True if an alert was queued."""
    now = now or datetime.now(timezone.utc)
    if not should_alert(incident.severity, incident.last_alerted_at, now, cooldown_minutes):
        return False
    if not claim_alert(session, incident.id, now, cooldown_minutes):
        return False
    title, body = format_alert(incident_id=incident.id, severity=incident.severity, title=incident.title,
                               affected_users=affected_users, service=incident.service, occurred_at=now,
                               status=incident.status, occurrences=incident.occurrence_count)
    AdminNotificationService(session).create("incident_alert", title, body, "incident", str(incident.id))
    log.warning("incident_alert", extra={"incident_id": str(incident.id), "severity": incident.severity,
                                         "service": incident.service, "occurrences": incident.occurrence_count})
    return True
