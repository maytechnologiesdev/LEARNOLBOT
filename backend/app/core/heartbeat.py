"""Dead-man's-switch ping used by the 5-minute heartbeat task. Stdlib only, so it is trivially testable."""
from __future__ import annotations

import logging

log = logging.getLogger("heartbeat")


def ping_url(url: str, opener=None) -> bool:
    """GET `url` (https only, 5 s). Never raises: a monitoring hiccup must not become an incident. True on a 2xx answer."""
    if not url.startswith("https://"):
        return False
    try:
        if opener is None:
            from urllib.request import urlopen as opener
        with opener(url, timeout=5) as response:
            return 200 <= getattr(response, "status", 200) < 300
    except Exception as exc:  # noqa: BLE001
        log.warning("heartbeat_ping_failed", extra={"error_type": type(exc).__name__})
        return False
