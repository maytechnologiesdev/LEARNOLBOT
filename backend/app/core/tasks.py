"""Task registry and the single execution wrapper shared by Celery and /internal/jobs/*.

Tasks are plain, idempotent, short functions: fn(payload: dict) -> None. No Celery import here.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from app.core.correlation import clear_correlation_id, set_correlation_id
from app.core.errors import FatalError, RetryableError
from app.core.logging import get_logger
from app.core.redaction import redact, redact_text

log = get_logger("tasks")

_REGISTRY: dict[str, Callable[[dict], Any]] = {}


def task(name: str):
    def deco(fn: Callable[[dict], Any]):
        _REGISTRY[name] = fn
        return fn
    return deco


def get_task(name: str) -> Callable[[dict], Any] | None:
    return _REGISTRY.get(name)


def registered_tasks() -> list[str]:
    return sorted(_REGISTRY)


def run_task(name: str, payload: dict, *, correlation_id: str | None = None,
             attempt: int = 1, max_attempts: int = 3, idempotency_key: str | None = None) -> None:
    """Run a task with correlation ID, incident recording and dead-lettering.

    RetryableError propagates (so the queue can retry) until attempts are exhausted, then the job is
    dead-lettered. Any other exception is recorded as an incident and dead-lettered immediately.
    """
    from app.incidents.service import IncidentService

    set_correlation_id(correlation_id)
    try:
        fn = get_task(name)
        if fn is None:
            raise FatalError(f"unknown task {name}")
        fn(payload)
    except RetryableError as exc:
        if attempt < max_attempts:
            log.warning("task_retry", extra={"task": name, "attempt": attempt})
            raise
        _fail(name, payload, exc, attempt, idempotency_key, IncidentService)
    except Exception as exc:  # noqa: BLE001 - this is the task boundary
        _fail(name, payload, exc, attempt, idempotency_key, IncidentService)
    finally:
        clear_correlation_id()


def _fail(name, payload, exc, attempt, idempotency_key, incident_service) -> None:
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    from app.core.correlation import get_correlation_id
    from app.database.models import DeadLetterJob
    from app.database.session import sync_session_factory

    log.error("task_failed", extra={"task": name, "attempt": attempt, "error_type": type(exc).__name__})
    incident_service.record(exc, {"service": "worker", "category": "task", "task": name, "update_kind": "task",
                                  "activity": f"background job: {name}",
                                  "telegram_id": payload.get("telegram_id") if isinstance(payload, dict) else None})
    try:
        with sync_session_factory()() as s:
            stmt = pg_insert(DeadLetterJob).values(
                task_name=name, payload=redact(payload), idempotency_key=idempotency_key,
                error=redact_text(f"{type(exc).__name__}: {exc}"), attempts=attempt,
                correlation_id=get_correlation_id(),
            ).on_conflict_do_nothing(index_elements=[DeadLetterJob.idempotency_key])
            s.execute(stmt)
            s.commit()
    except Exception:  # noqa: BLE001
        log.exception("dead_letter_write_failed")
