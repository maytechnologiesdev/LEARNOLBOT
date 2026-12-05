"""Celery app (server mode). Imports here are allowed; core/ never imports this module at import time."""
from __future__ import annotations

from celery import Celery
from celery.schedules import crontab

from app.core.config import get_settings
from app.core.logging import configure_logging
from app.core.scheduler import SCHEDULES

settings = get_settings()
configure_logging(settings.log_level, persist_warnings=settings.persist_warning_logs)

celery_app = Celery("learnol", broker=settings.redis_url, backend=None)
celery_app.conf.update(
    task_acks_late=True, task_reject_on_worker_lost=True, worker_prefetch_multiplier=1,
    task_soft_time_limit=25, task_time_limit=30,   # tasks must be short; long work batches itself
    timezone="UTC", enable_utc=True,
)


@celery_app.task(name="app.tasks.celery_app.execute", bind=True, max_retries=2)
def execute(self, task_name: str, payload: dict, correlation_id: str | None = None, idempotency_key: str | None = None):
    import app.tasks.system_tasks  # noqa: F401  (registers tasks)
    from app.core.errors import RetryableError
    from app.core.tasks import run_task

    try:
        run_task(task_name, payload, correlation_id=correlation_id, attempt=self.request.retries + 1,
                 max_attempts=self.max_retries + 1, idempotency_key=idempotency_key)
    except RetryableError as exc:
        raise self.retry(exc=exc, countdown=2 ** (self.request.retries + 1))


# Scheduler adapter, server mode: Celery Beat reads the shared SCHEDULES list.
def _beat_schedule() -> dict:
    out = {}
    for s in SCHEDULES:
        m, h, dom, mon, dow = s.cron.split()
        out[s.name] = {"task": "app.tasks.celery_app.execute",
                       "schedule": crontab(minute=m, hour=h, day_of_month=dom, month_of_year=mon, day_of_week=dow),
                       "args": (s.task_name, {})}
    return out


if settings.scheduler_backend == "celery_beat":
    celery_app.conf.beat_schedule = _beat_schedule()
else:
    from app.adapters.scheduler_serverless import build_serverless_schedule

    build_serverless_schedule()
