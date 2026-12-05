"""Signed internal routes. Used by the serverless queue/cron adapters (L9); already routed in N1."""
from __future__ import annotations

import asyncio
import time

from fastapi import APIRouter, Header, HTTPException, Request

from app.core.config import get_settings
from app.core.correlation import get_correlation_id
from app.core.queue import get_queue
from app.core.scheduler import get_schedule
from app.core.security import verify_signed_request
from app.core.tasks import get_task, run_task

router = APIRouter(prefix="/internal", tags=["internal"])


async def _verify(request: Request, x_timestamp: str | None, x_signature: str | None) -> bytes:
    body = await request.body()
    try:
        ts = int(x_timestamp or "")
    except ValueError:
        raise HTTPException(status_code=401, detail="unauthorized")
    if not x_signature or not verify_signed_request(get_settings().internal_signing_secret, ts, body, x_signature, now=int(time.time())):
        raise HTTPException(status_code=401, detail="unauthorized")
    return body


@router.post("/jobs/{name}")
async def run_job(name: str, request: Request, x_timestamp: str | None = Header(None), x_signature: str | None = Header(None),
                  x_idempotency_key: str | None = Header(None)):
    import app.tasks.system_tasks  # noqa: F401  (registers tasks)
    import json

    body = await _verify(request, x_timestamp, x_signature)
    if get_task(name) is None:
        raise HTTPException(status_code=404, detail="unknown job")
    payload = json.loads(body or b"{}")
    await asyncio.to_thread(run_task, name, payload, correlation_id=get_correlation_id(), idempotency_key=x_idempotency_key)
    return {"status": "done"}


@router.post("/cron/{name}")
async def run_cron(name: str, request: Request, x_timestamp: str | None = Header(None), x_signature: str | None = Header(None)):
    await _verify(request, x_timestamp, x_signature)
    schedule = get_schedule(name)
    if schedule is None:
        raise HTTPException(status_code=404, detail="unknown schedule")
    # Idempotent: duplicate cron fires within the same minute share one key -> one effective run.
    key = f"cron:{name}:{int(time.time() // 60)}"
    await asyncio.to_thread(get_queue().enqueue, schedule.task_name, {}, None, key)
    return {"status": "enqueued", "idempotency_key": key}
