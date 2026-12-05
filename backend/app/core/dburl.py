"""Normalise database URLs from hosting providers (Railway, Render, Heroku...) that hand out plain
`postgres://` or `postgresql://` URLs. The app needs an explicit driver: asyncpg for the API and bots, psycopg for workers."""
from __future__ import annotations


def _rest(url: str) -> str:
    for prefix in ("postgresql+asyncpg://", "postgresql+psycopg://", "postgresql+psycopg2://", "postgresql://", "postgres://"):
        if url.startswith(prefix):
            return url[len(prefix):]
    return ""


def async_url(url: str) -> str:
    """-> postgresql+asyncpg://... (anything that is not a Postgres URL is returned unchanged)."""
    rest = _rest(url)
    return f"postgresql+asyncpg://{rest}" if rest else url


def sync_url(url: str) -> str:
    """-> postgresql+psycopg://... (psycopg 3, which is what requirements.txt installs)."""
    rest = _rest(url)
    return f"postgresql+psycopg://{rest}" if rest else url
