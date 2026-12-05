"""Tests for stdlib-only modules: redaction, logging, errors, fingerprint, security."""
import io
import json
import logging

from app.core import correlation
from app.core.errors import (FatalError, RetryableError, UserFacingError, ValidationFailure,
                             GENERIC_MESSAGE, to_user_message)
from app.core.logging import configure_logging, get_logger
from app.core.redaction import REDACTED, redact, redact_text
from app.core.security import (decrypt, encrypt, hmac_sha256, sign_request, verify_signed_request)
from app.incidents.fingerprint import fingerprint

BOT_TOKEN = "123456789:AAH_abcdefghijklmnopqrstuvwxyz012345"


def test_redacts_bot_token_and_key_values():
    out = redact_text(f"calling https://api.telegram.org/bot{BOT_TOKEN}/send password=hunter2 api_key: abc123")
    assert BOT_TOKEN not in out and "hunter2" not in out and "abc123" not in out


def test_redacts_db_url_password_and_bearer():
    out = redact_text("postgresql://user:s3cretpw@db:5432/x Authorization: Bearer abcdefghijkl")
    assert "s3cretpw" not in out and "abcdefghijkl" not in out


def test_redacts_nested_sensitive_keys():
    out = redact({"user": 1, "activation_code": "ABCD1234", "nested": {"Cookie": "sid=1", "ok": "fine"}})
    assert out["activation_code"] == REDACTED and out["nested"]["Cookie"] == REDACTED
    assert out["user"] == 1 and out["nested"]["ok"] == "fine"


def test_log_line_is_redacted_json_with_correlation_id():
    buf = io.StringIO()
    configure_logging("INFO", stream=buf)
    cid = correlation.set_correlation_id("cid-123")
    get_logger("t").error("boom token=%s", "supersecretvalue", extra={"password": "pw", "user_id": 5})
    line = json.loads(buf.getvalue().strip())
    assert line["correlation_id"] == cid == "cid-123"
    assert "supersecretvalue" not in buf.getvalue() and "pw" != line["password"]
    assert line["password"] == REDACTED and line["user_id"] == 5
    correlation.clear_correlation_id()
    logging.getLogger().handlers.clear()


def test_mapper_never_leaks_internals():
    leaks = [Exception("SELECT * FROM users WHERE id=1"), RuntimeError("/srv/app/secret.py line 3"),
             KeyError("password")]
    for e in leaks:
        msg = to_user_message(e)
        assert msg == GENERIC_MESSAGE and "SELECT" not in msg and "/srv" not in msg


def test_mapper_uses_safe_messages_for_known_errors():
    assert to_user_message(ValidationFailure("Please send a number.")) == "Please send a number."
    assert "temporary" in to_user_message(RetryableError("db down: host=10.0.0.1"))
    assert "10.0.0.1" not in to_user_message(FatalError("x at /etc/passwd"))
    assert UserFacingError("x").record_incident is False and FatalError().record_incident is True


def _raise_at_same_place(n):
    raise ValueError(f"bad value {n} for user 4411")


def test_fingerprint_groups_identical_errors():
    fps = []
    for n in (1, 2):
        try:
            _raise_at_same_place(n)
        except ValueError as e:
            fps.append(fingerprint(e, "api"))
    assert fps[0] == fps[1]
    try:
        raise KeyError("different")
    except KeyError as e:
        assert fingerprint(e, "api") != fps[0]


def test_hmac_and_signed_requests():
    assert hmac_sha256("pepper", "ABCD1234") == hmac_sha256("pepper", "ABCD1234")
    assert hmac_sha256("pepper", "ABCD1234") != hmac_sha256("other", "ABCD1234")
    sig = sign_request("s", 1000, b"{}")
    assert verify_signed_request("s", 1000, b"{}", sig, now=1100)
    assert not verify_signed_request("s", 1000, b"{}", sig, now=2000)  # stale
    assert not verify_signed_request("s", 1000, b"{x}", sig, now=1100)  # tampered
    assert not verify_signed_request("wrong", 1000, b"{}", sig, now=1100)


def test_encrypt_roundtrip():
    token = encrypt("master", "hello")
    assert token != "hello" and decrypt("master", token) == "hello"
