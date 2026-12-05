"""Vocabulary background tasks (server: Celery; serverless: /internal/jobs/<name>). Both run the same functions.

generate_vocabulary(job_id, batch): ONE bounded batch, then enqueues the next batch itself (A4), so each
invocation stays under the platform time limit in either deployment mode.
"""
from __future__ import annotations

import uuid

from app.core.logging import get_logger
from app.core.queue import get_queue
from app.core.tasks import task

log = get_logger("vocabulary_tasks")


@task("generate_vocabulary")
def generate_vocabulary(payload: dict) -> None:
    from app.database.session import sync_session_factory
    from app.gemini.provider import get_generator
    from app.incidents.service import IncidentService
    from app.vocabulary.service import VocabularyService

    job_id, batch = uuid.UUID(payload["job_id"]), int(payload.get("batch", 0))
    try:
        with sync_session_factory()() as session:
            outcome = VocabularyService(session).run_generation_step(job_id, batch, get_generator)
            session.commit()
    except Exception:
        # A crash must never leave the job 'running' forever: fail it in a fresh transaction, then let
        # run_task record the incident and dead-letter the payload.
        with sync_session_factory()() as session:
            VocabularyService(session).mark_job_failed(job_id, "The generation task crashed; see incidents.")
            session.commit()
        raise
    if outcome.failed is not None:
        IncidentService.record(outcome.failed, {"service": "vocabulary", "category": "generation", "job_id": str(job_id)})
        log.error("vocabulary_generation_failed", extra={"job_id": str(job_id)})
        return
    if outcome.more:
        get_queue().enqueue("generate_vocabulary", {"job_id": str(job_id), "batch": outcome.batch},
                            idempotency_key=f"vocabgen:{job_id}:{outcome.batch}")


@task("vocabulary.reap_stuck_jobs")
def reap_stuck_jobs(payload: dict) -> None:
    from app.database.session import sync_session_factory
    from app.vocabulary.service import VocabularyService

    with sync_session_factory()() as session:
        reaped = VocabularyService(session).reap_stuck_jobs()
        session.commit()
    if reaped:
        log.warning("vocabulary_jobs_reaped", extra={"count": len(reaped)})
