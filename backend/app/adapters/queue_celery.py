"""SERVER MODE queue: Celery + Redis."""
from __future__ import annotations

from typing import Any


class CeleryQueue:
    def enqueue(self, task_name: str, payload: dict[str, Any], run_at=None, idempotency_key: str | None = None) -> str:
        from app.core.correlation import get_correlation_id
        from app.tasks.celery_app import celery_app

        result = celery_app.send_task(
            "app.tasks.celery_app.execute", args=[task_name, payload],
            kwargs={"correlation_id": get_correlation_id(), "idempotency_key": idempotency_key},
            eta=run_at, task_id=idempotency_key,   # same key -> same task id (broker-level dedupe)
        )
        return result.id

    def ping(self) -> bool:
        from app.tasks.celery_app import celery_app

        try:
            with celery_app.connection_for_write() as conn:
                conn.ensure_connection(max_retries=1)
            return True
        except Exception:  # noqa: BLE001
            return False
