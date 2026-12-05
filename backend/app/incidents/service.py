"""IncidentService.record(): fingerprint -> upsert incident -> insert incident_event (-> affected user)."""
from __future__ import annotations

import traceback
from datetime import datetime, timedelta, timezone

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core.correlation import get_correlation_id
from app.core.errors import FatalError, LearnolError, RetryableError
from app.core.logging import get_logger
from app.core.redaction import redact, redact_text
from app.database.models import Incident, IncidentAffectedUser, IncidentEvent
from app.incidents.alerts import alert_incident
from app.incidents.severity import escalate
from app.incidents.fingerprint import fingerprint

log = get_logger("incidents")


def _severity(exc: BaseException) -> str:
    if isinstance(exc, FatalError):
        return "high"
    if isinstance(exc, RetryableError):
        return "low"
    return "medium"


def should_record(exc: BaseException) -> bool:
    return not (isinstance(exc, LearnolError) and not exc.record_incident)


class IncidentService:
    @staticmethod
    def record_in_session(session: Session, exc: BaseException, context: dict | None = None) -> Incident | None:
        """Core implementation on a sync Session. Caller owns the transaction."""
        if not should_record(exc):
            return None
        context = dict(context or {})
        service = str(context.get("service", "unknown"))
        fp = fingerprint(exc, service)
        now = datetime.now(timezone.utc)
        title = redact_text(f"{type(exc).__name__}: {exc}")[:300]

        stmt = pg_insert(Incident).values(
            fingerprint=fp, title=title, service=service, category=str(context.get("category", "error")),
            severity=_severity(exc), status="open", occurrence_count=1, first_seen_at=now, last_seen_at=now,
        ).on_conflict_do_update(
            index_elements=[Incident.fingerprint],
            set_={"occurrence_count": Incident.occurrence_count + 1, "last_seen_at": now,
                  # a resolved incident that recurs is reopened
                  "status": _reopen_expr()},
        ).returning(Incident.id)
        incident_id = session.execute(stmt).scalar_one()

        tb = redact_text("".join(traceback.format_exception(type(exc), exc, exc.__traceback__)))
        session.add(IncidentEvent(
            incident_id=incident_id, occurred_at=now, correlation_id=get_correlation_id(),
            exception_type=f"{type(exc).__module__}.{type(exc).__qualname__}",
            message=redact_text(str(exc)), traceback=tb, context=redact(context),
            # Error audit: who was affected, what they were doing, and the friendly text they were shown.
            telegram_id=int(context["telegram_id"]) if context.get("telegram_id") is not None else None,
            activity=redact_text(str(context.get("activity", "")))[:200],
            update_kind=str(context.get("update_kind", ""))[:30],
            user_message=str(context.get("user_message", ""))[:500],
        ))
        tg_id = context.get("telegram_id")
        if tg_id is not None:
            session.execute(pg_insert(IncidentAffectedUser).values(
                incident_id=incident_id, telegram_id=int(tg_id), activity=redact_text(str(context.get("activity", "")))[:200],
            ).on_conflict_do_nothing(constraint="uq_incident_affected_user"))
        session.flush()
        incident = session.get(Incident, incident_id)
        IncidentService._escalate_and_alert(session, incident, now)
        return incident

    @staticmethod
    def _escalate_and_alert(session: Session, incident: Incident, now: datetime) -> None:
        """N6: raise severity to CRITICAL from real impact, then queue at most one Super Admin alert per cooldown.
        Runs in a savepoint: a failure here must never lose the incident that was just recorded."""
        from sqlalchemy import func, select

        from app.core.settings_service import SettingsService
        from app.database.models import IncidentAffectedUser

        try:
            with session.begin_nested():
                session.refresh(incident)          # the upsert above bypassed the ORM: reload counts, status, last_alerted_at
                cfg = SettingsService(session)
                since = now - timedelta(minutes=int(cfg.get("incident_critical_window_minutes")))
                users_window = session.scalar(select(func.count(func.distinct(IncidentEvent.telegram_id))).where(
                    IncidentEvent.incident_id == incident.id, IncidentEvent.occurred_at >= since,
                    IncidentEvent.telegram_id.is_not(None))) or 0
                occ_window = session.scalar(select(func.count()).select_from(IncidentEvent).where(
                    IncidentEvent.incident_id == incident.id, IncidentEvent.occurred_at >= since)) or 0
                new = escalate(incident.severity, affected_users=users_window, occurrences=occ_window,
                               users_threshold=int(cfg.get("incident_critical_affected_users")),
                               occurrences_threshold=int(cfg.get("incident_critical_occurrences")))
                if new != incident.severity:
                    incident.severity = new
                    session.flush()
                total_users = session.scalar(select(func.count()).select_from(IncidentAffectedUser).where(
                    IncidentAffectedUser.incident_id == incident.id)) or 0
                alert_incident(session, incident, affected_users=total_users, occurrences=incident.occurrence_count,
                               cooldown_minutes=int(cfg.get("incident_alert_cooldown_minutes")), now=now)
        except Exception:  # noqa: BLE001 - the incident pipeline must never take the app down
            log.exception("incident_escalation_failed")

    @staticmethod
    def record(exc: BaseException, context: dict | None = None, session_factory=None) -> Incident | None:
        """Own-transaction variant (sync): survives a rolled-back request/task. NEVER raises."""
        try:
            from app.database.session import sync_session_factory

            factory = session_factory or sync_session_factory()
            with factory() as session:
                incident = IncidentService.record_in_session(session, exc, context)
                session.commit()
                return incident
        except Exception:  # the incident pipeline must never take the app down
            log.exception("incident_recording_failed")
            return None

    @staticmethod
    async def record_async(exc: BaseException, context: dict | None = None, session_factory=None) -> None:
        """Own-transaction variant for API/bot code. NEVER raises."""
        try:
            from app.database.session import async_session_factory

            factory = session_factory or async_session_factory()
            async with factory() as session:
                await session.run_sync(lambda s: IncidentService.record_in_session(s, exc, context))
                await session.commit()
        except Exception:
            log.exception("incident_recording_failed")


def _reopen_expr():
    from sqlalchemy import case

    return case((Incident.status == "resolved", "open"), else_=Incident.status)
