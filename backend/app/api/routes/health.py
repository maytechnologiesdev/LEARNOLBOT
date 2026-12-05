from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.core.config import get_settings
from app.core.logging import get_logger
from app.core.queue import get_queue

router = APIRouter(tags=["health"])
log = get_logger("health")


@router.get("/health")
async def health() -> dict:
    return {"status": "ok"}


async def _check_db() -> bool:
    from app.database.session import get_async_engine

    async with get_async_engine().connect() as conn:
        await conn.execute(text("SELECT 1"))
    return True


async def _check_redis() -> bool:
    import redis.asyncio as aioredis

    client = aioredis.from_url(get_settings().redis_url)
    try:
        return bool(await client.ping())
    finally:
        await client.aclose()


async def _check_queue() -> bool:
    import asyncio

    return bool(await asyncio.to_thread(get_queue().ping))


@router.get("/health/deep")
async def health_deep():
    results: dict[str, str] = {}
    for name, check in (("database", _check_db), ("redis", _check_redis), ("queue", _check_queue)):
        try:
            results[name] = "ok" if await check() else "down"
        except Exception as exc:  # noqa: BLE001  never expose the error text publicly
            log.warning("health_check_failed", extra={"component": name, "error_type": type(exc).__name__})
            results[name] = "down"
    healthy = all(v == "ok" for v in results.values())
    return JSONResponse({"status": "ok" if healthy else "degraded", "components": results},
                        status_code=200 if healthy else 503)
