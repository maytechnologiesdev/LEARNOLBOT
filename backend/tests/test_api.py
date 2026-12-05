"""API-level tests (need fastapi + httpx installed; DB-backed ones need TEST_DATABASE_URL_SYNC)."""
import time

import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.core.security import sign_request


def _client():
    from app.main import create_app

    return TestClient(create_app(), raise_server_exceptions=False)


def test_health_ok():
    r = _client().get("/health")
    assert r.status_code == 200 and r.json() == {"status": "ok"}
    assert r.headers["x-correlation-id"]


def test_inbound_correlation_id_is_echoed():
    r = _client().get("/health", headers={"X-Correlation-ID": "abc123"})
    assert r.headers["x-correlation-id"] == "abc123"


@pytest.mark.db
def test_unhandled_exception_returns_friendly_message_and_same_correlation_id(factory, monkeypatch):
    import app.api.errors as api_errors
    from app.incidents import service

    orig = service.IncidentService.record_async

    async def patched(exc, ctx=None, session_factory=None):
        from app.database.session import async_session_factory  # noqa: F401
        return service.IncidentService.record(exc, ctx, session_factory=factory)

    monkeypatch.setattr(api_errors.IncidentService, "record_async", staticmethod(patched))
    r = _client().get("/debug/raise", headers={"X-Correlation-ID": "cid999"})
    body = r.json()
    assert r.status_code == 500 and body["correlation_id"] == "cid999" == r.headers["x-correlation-id"]
    assert "hunter2" not in r.text and "RuntimeError" not in r.text and "forced" not in r.text


def _signed(path, body=b"{}", ts=None, secret=None):
    ts = ts or int(time.time())
    secret = secret or get_settings().internal_signing_secret
    return {"content": body, "headers": {"X-Timestamp": str(ts), "X-Signature": sign_request(secret, ts, body)}}


def test_internal_routes_reject_unsigned_and_bad_signature():
    c = _client()
    assert c.post("/internal/jobs/system.heartbeat", content=b"{}").status_code == 401
    bad = _signed("/x", secret="wrong")
    assert c.post("/internal/jobs/system.heartbeat", **bad).status_code == 401
    stale = _signed("/x", ts=int(time.time()) - 3600)
    assert c.post("/internal/cron/heartbeat", **stale).status_code == 401


def test_internal_unknown_names_404_when_signed():
    c = _client()
    assert c.post("/internal/jobs/nope", **_signed("/x")).status_code == 404
    assert c.post("/internal/cron/nope", **_signed("/x")).status_code == 404
