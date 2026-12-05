"""Short-lived confirmation tokens and multi-step flow state for the admin bot (A3: state lives in the KV store).

Callback data may hold at most 64 bytes, so a button carries only an opaque token; the real action sits in the KV
store, bound to the admin who created it, and can be taken exactly once (a double tap cannot run an action twice).
"""
from __future__ import annotations

import json
import secrets

CONFIRM_TTL = 300
FLOW_TTL = 600


def _confirm_key(admin_id: int, token: str) -> str:
    return f"adm:cf:{admin_id}:{token}"


def _flow_key(admin_id: int) -> str:
    return f"adm:flow:{admin_id}"


async def create_confirmation(kv, admin_id: int, action: str, data: dict, ttl: int = CONFIRM_TTL) -> str:
    token = secrets.token_urlsafe(8)                               # 11 chars: 'cf:y:' + token is far below 64 bytes
    await kv.set(_confirm_key(admin_id, token), json.dumps({"a": action, "d": data}, default=str), ex=ttl)
    return token


async def take_confirmation(kv, admin_id: int, token: str) -> tuple[str, dict] | None:
    """Returns (action, data) ONCE. Wrong admin, expired, already used or cancelled -> None."""
    key = _confirm_key(admin_id, token)
    raw = await kv.get(key)
    if raw is None or not await kv.delete_if_equals(key, raw):    # atomic: only one caller wins
        return None
    try:
        blob = json.loads(raw)
        return str(blob["a"]), dict(blob["d"])
    except (ValueError, KeyError, TypeError):
        return None


async def drop_confirmation(kv, admin_id: int, token: str) -> None:
    await kv.delete(_confirm_key(admin_id, token))


async def start_flow(kv, admin_id: int, kind: str, data: dict | None = None, ttl: int = FLOW_TTL) -> None:
    await kv.set(_flow_key(admin_id), json.dumps({"k": kind, "d": data or {}}, default=str), ex=ttl)


async def get_flow(kv, admin_id: int) -> tuple[str, dict] | None:
    raw = await kv.get(_flow_key(admin_id))
    if raw is None:
        return None
    try:
        blob = json.loads(raw)
        return str(blob["k"]), dict(blob["d"])
    except (ValueError, KeyError, TypeError):
        return None


async def clear_flow(kv, admin_id: int) -> None:
    await kv.delete(_flow_key(admin_id))
