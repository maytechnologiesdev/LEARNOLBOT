"""Queue INTERFACE. core/ never imports Celery or any cloud SDK; adapters do, loaded lazily by name."""
from __future__ import annotations

import importlib
from typing import Any, Protocol

from app.core.config import get_settings


class Queue(Protocol):
    def enqueue(self, task_name: str, payload: dict[str, Any], run_at=None, idempotency_key: str | None = None) -> str:
        """Schedule a task. Returns a job id. `run_at` is an aware datetime or None for 'now'."""
        ...

    def ping(self) -> bool:
        """True if the queue backend is reachable (used by /health/deep)."""
        ...


_BACKENDS = {
    "celery": "app.adapters.queue_celery:CeleryQueue",
    "serverless": "app.adapters.queue_serverless:ServerlessQueue",
}


def get_queue() -> Queue:
    path = _BACKENDS[get_settings().queue_backend]
    module, cls = path.split(":")
    return getattr(importlib.import_module(module), cls)()
