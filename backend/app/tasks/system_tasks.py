"""System tasks. The debug task exists only outside production, to prove the error pipeline."""
from __future__ import annotations

from app.core.config import get_settings
from app.core.heartbeat import ping_url
from app.core.logging import get_logger
from app.core.tasks import task

log = get_logger("system_tasks")


@task("system.heartbeat")
def heartbeat(payload: dict) -> None:
    log.info("heartbeat")
    url = get_settings().heartbeat_ping_url
    if url:                                    # an external monitor alerts you when these pings STOP (worker or beat is dead)
        ping_url(url)


if not get_settings().is_production:
    @task("debug.raise")
    def debug_raise(payload: dict) -> None:
        raise RuntimeError(f"forced failure token={payload.get('token', 'x')}")


import app.vocabulary.tasks  # noqa: E402,F401  (registers vocabulary tasks for Celery and /internal/jobs)
import app.learning_engine.tasks  # noqa: E402,F401  (registers N4 delivery + reminder tasks)
import app.subscriptions.tasks  # noqa: E402,F401  (registers N5 expiry, notice and admin-push tasks)
import app.administration.tasks  # noqa: E402,F401  (registers N6 broadcast and message-cleanup tasks)
import app.cm.tasks  # noqa: E402,F401  (registers channel-module job runner and cleanup)
