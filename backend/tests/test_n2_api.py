"""Webhook + error-pipeline tests (need fastapi/httpx; the incident assertions need PostgreSQL)."""
import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.core.errors import GENERIC_MESSAGE
from app.core.kv import InMemoryKV, set_kv_for_tests

SECRET = "test-secret_123"
URL = "/telegram/student/webhook"


@pytest.fixture
def client(monkeypatch):
    from app.api.routes import telegram
    from app.main import create_app

    monkeypatch.setattr(get_settings(), "telegram_student_webhook_secret", SECRET)
    set_kv_for_tests(InMemoryKV())
    calls = []

    async def fake_process(update):
        calls.append(update)

    monkeypatch.setattr(telegram, "process_student_update", fake_process)
    c = TestClient(create_app(), raise_server_exceptions=False)
    c.calls = calls
    yield c
    set_kv_for_tests(None)


def _post(c, body, secret=SECRET):
    headers = {"X-Telegram-Bot-Api-Secret-Token": secret} if secret is not None else {}
    return c.post(URL, json=body, headers=headers)


def test_wrong_or_missing_secret_is_rejected_and_nothing_processed(client):
    assert _post(client, {"update_id": 1}, "wrong").status_code == 403
    assert _post(client, {"update_id": 1}, None).status_code == 403
    assert client.calls == []


def test_unset_server_secret_rejects_everything(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "telegram_student_webhook_secret", "")
    assert _post(client, {"update_id": 1}, "").status_code == 403


def test_duplicate_update_id_is_processed_once(client):
    assert _post(client, {"update_id": 77}).json() == {"status": "ok"}
    assert _post(client, {"update_id": 77}).json() == {"status": "duplicate"}
    assert len(client.calls) == 1


def test_malformed_update_is_400(client):
    assert _post(client, {"no_id": 1}).status_code == 400


def test_failed_processing_releases_the_claim_so_the_retry_runs(client, monkeypatch):
    from app.api.routes import telegram

    attempts = []

    async def flaky(update):
        attempts.append(update)
        if len(attempts) == 1:
            raise RuntimeError("fail once")

    monkeypatch.setattr(telegram, "process_student_update", flaky)
    assert _post(client, {"update_id": 5}).status_code == 500
    assert _post(client, {"update_id": 5}).status_code == 200      # Telegram's retry is processed
    assert len(attempts) == 2


async def test_forced_handler_failure_sends_only_the_friendly_message(monkeypatch):
    """Exit criterion: no raw exception ever reaches the chat."""
    import bots.error_handler as eh

    recorded, sent = [], []

    async def fake_record(exc, ctx=None, session_factory=None):
        recorded.append(exc)

    monkeypatch.setattr(eh.IncidentService, "record_async", staticmethod(fake_record))

    class Msg:
        from_user = type("U", (), {"id": 9})()

        async def answer(self, text):
            sent.append(text)

    class Update:
        message, callback_query = Msg(), None

    event = type("E", (), {"exception": RuntimeError("SELECT * FROM users password=hunter2 /srv/app/x.py"),
                           "update": Update()})()
    assert await eh.on_error(event) is True
    assert sent == [GENERIC_MESSAGE] and len(recorded) == 1
