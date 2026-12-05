"""Pure-ASGI correlation-ID middleware: reuse an inbound ID or create one; echo it in the response."""
from __future__ import annotations

import re

from app.core.correlation import HEADER_NAME, clear_correlation_id, new_correlation_id, set_correlation_id

_HEADER = HEADER_NAME.lower().encode()
_SAFE_ID = re.compile(r"^[A-Za-z0-9-]{1,64}$")


class CorrelationIdMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        inbound = dict(scope.get("headers") or []).get(_HEADER, b"").decode()[:64]
        # Only accept simple IDs from outside so logs can't be poisoned.
        cid = inbound if _SAFE_ID.match(inbound) else new_correlation_id()
        set_correlation_id(cid)
        scope["correlation_id"] = cid

        async def send_with_header(message):
            if message["type"] == "http.response.start":
                headers = [h for h in message.get("headers", []) if h[0].lower() != _HEADER]
                headers.append((_HEADER, cid.encode()))
                message["headers"] = headers
            await send(message)

        try:
            await self.app(scope, receive, send_with_header)
        finally:
            clear_correlation_id()


def security_headers(production: bool) -> list[tuple[bytes, bytes]]:
    """Baseline response headers for every route (spec N7: HTTPS and HSTS). HSTS only in production, where HTTPS is certain."""
    headers = [(b"x-content-type-options", b"nosniff"), (b"x-frame-options", b"DENY"),
               (b"referrer-policy", b"no-referrer"), (b"permissions-policy", b"camera=(), microphone=(), geolocation=()")]
    if production:
        headers.append((b"strict-transport-security", b"max-age=31536000; includeSubDomains"))
    return headers


class SecurityHeadersMiddleware:
    """Pure ASGI. Adds the baseline headers unless a route already set the same one (the admin site sets stricter ones)."""

    def __init__(self, app, production: bool = False):
        self.app = app
        self.extra = security_headers(production)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                present = {h[0].lower() for h in message.get("headers", [])}
                message["headers"] = [*message.get("headers", []), *[h for h in self.extra if h[0] not in present]]
            await send(message)

        await self.app(scope, receive, send_with_headers)
