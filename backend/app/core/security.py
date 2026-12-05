"""HMAC and encryption helpers. Uses `cryptography` (Fernet) for symmetric encryption."""
from __future__ import annotations

import base64
import hashlib
import hmac


def hmac_sha256(pepper: str | bytes, message: str | bytes) -> str:
    """Hex HMAC-SHA256. Used for activation codes and signed internal requests."""
    key = pepper.encode() if isinstance(pepper, str) else pepper
    msg = message.encode() if isinstance(message, str) else message
    return hmac.new(key, msg, hashlib.sha256).hexdigest()


def constant_time_equal(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


def secret_matches(expected: str, provided: str | None) -> bool:
    """Webhook secret check. Fails closed: an unset secret rejects everything, even an empty header."""
    return bool(expected) and provided is not None and constant_time_equal(expected, provided)


def sign_request(secret: str, timestamp: int, body: bytes) -> str:
    return hmac_sha256(secret, f"{timestamp}.".encode() + body)


def verify_signed_request(secret: str, timestamp: int, body: bytes, signature: str,
                          now: int, tolerance_seconds: int = 300) -> bool:
    if abs(now - timestamp) > tolerance_seconds:
        return False
    return constant_time_equal(sign_request(secret, timestamp, body), signature)


def _fernet(master_key: str):
    from cryptography.fernet import Fernet  # lazy import keeps cold start small

    derived = base64.urlsafe_b64encode(hashlib.sha256(master_key.encode()).digest())
    return Fernet(derived)


def encrypt(master_key: str, plaintext: str) -> str:
    return _fernet(master_key).encrypt(plaintext.encode()).decode()


def decrypt(master_key: str, token: str) -> str:
    return _fernet(master_key).decrypt(token.encode()).decode()
