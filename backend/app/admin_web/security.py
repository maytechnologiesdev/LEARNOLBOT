"""Admin website security primitives. Pure stdlib (scrypt, HMAC) so they are unit-tested without a framework.

* Passwords: scrypt with a random salt; constant-time compare.
* Sessions: stateless signed cookie {u: username, v: session_version, sid, exp}; bumping `session_version` signs
  the account out everywhere. HttpOnly + SameSite=Strict (+ Secure in production) are set by the router.
* CSRF: every POST form carries a token derived from the session id; verified in constant time.
* Login throttling: 5 wrong passwords lock the account for 15 minutes (counted in the database).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from datetime import datetime, timedelta

from app.core.errors import ValidationFailure

SCRYPT_N, SCRYPT_R, SCRYPT_P = 2 ** 14, 8, 1
MIN_PASSWORD_LENGTH = 12
MAX_FAILED_LOGINS = 5
LOCK_MINUTES = 15
COOKIE_NAME = "learnol_admin"
FLASH_COOKIE = "learnol_flash"


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def norm_username(username: str | None) -> str:
    return (username or "").strip().upper()[:60]


# ------------------------------------------------------------------ passwords
def validate_new_password(password: str) -> None:
    if len(password or "") < MIN_PASSWORD_LENGTH:
        raise ValidationFailure(f"Use a password of at least {MIN_PASSWORD_LENGTH} characters.")
    if len(set(password)) < 5:
        raise ValidationFailure("That password is too repetitive.")


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=32)
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${_b64(salt)}${_b64(digest)}"


def verify_password(stored: str | None, password: str) -> bool:
    """Always does the same work, even for an unknown account (pass stored=None), so timing does not reveal usernames."""
    try:
        _, n, r, p, salt, digest = (stored or DUMMY_HASH).split("$")
        expected = _unb64(digest)
        actual = hashlib.scrypt(password.encode(), salt=_unb64(salt), n=int(n), r=int(r), p=int(p), dklen=len(expected))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected) and stored is not None


DUMMY_HASH = "scrypt$16384$8$1$AAAAAAAAAAAAAAAAAAAAAA$" + _b64(b"\x00" * 32)


# ------------------------------------------------------------------ signed blobs (session + flash)
def _sign(secret: str, body: str) -> str:
    return _b64(hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest())


def sign_blob(secret: str, payload: dict) -> str:
    body = _b64(json.dumps(payload, separators=(",", ":")).encode())
    return f"{body}.{_sign(secret, body)}"


def read_blob(secret: str, token: str | None) -> dict | None:
    if not secret or not token or token.count(".") != 1:
        return None
    body, sig = token.split(".")
    if not hmac.compare_digest(_sign(secret, body), sig):
        return None
    try:
        data = json.loads(_unb64(body))
    except (ValueError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def make_session(secret: str, username: str, session_version: int, ttl_minutes: int, now: float | None = None) -> str:
    now = time.time() if now is None else now
    return sign_blob(secret, {"u": username, "v": session_version, "sid": secrets.token_hex(8), "exp": int(now + ttl_minutes * 60)})


def read_session(secret: str, token: str | None, now: float | None = None) -> dict | None:
    data = read_blob(secret, token)
    if not data or int(data.get("exp", 0)) <= (time.time() if now is None else now):
        return None
    return data if isinstance(data.get("u"), str) and isinstance(data.get("v"), int) and data.get("sid") else None


# ------------------------------------------------------------------ CSRF
def csrf_token(secret: str, session: dict) -> str:
    return _sign(secret, f"csrf:{session['sid']}:{session['u']}")


def csrf_ok(secret: str, session: dict | None, submitted: str | None) -> bool:
    return bool(session and submitted and hmac.compare_digest(csrf_token(secret, session), submitted))


# ------------------------------------------------------------------ login throttle
def login_locked(locked_until: datetime | None, now: datetime) -> bool:
    return locked_until is not None and locked_until > now


def after_failed_login(failed_logins: int, now: datetime) -> tuple[int, datetime | None]:
    """Returns (new failure count, locked_until). The counter restarts after a lock."""
    failed_logins += 1
    if failed_logins >= MAX_FAILED_LOGINS:
        return 0, now + timedelta(minutes=LOCK_MINUTES)
    return failed_logins, None
