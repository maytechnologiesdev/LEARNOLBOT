"""N7 pure tests: security headers middleware, legal text, launch scripts. Stdlib only (no FastAPI/aiogram needed)."""
import asyncio
import pathlib
import re

from app.api.middleware import SecurityHeadersMiddleware, security_headers
from bots.student_bot import legal_templates as lt
from bots.student_bot import templates as t

ROOT = pathlib.Path(__file__).resolve().parents[2]


async def _call(production: bool, route_headers):
    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": route_headers})
        await send({"type": "http.response.body", "body": b"ok"})

    sent = []

    async def send(message):
        sent.append(message)

    await SecurityHeadersMiddleware(app, production)({"type": "http"}, None, send)
    return dict(sent[0]["headers"]), sent


def test_headers_added_and_hsts_only_in_production():
    dev, _ = asyncio.run(_call(False, []))
    prod, sent = asyncio.run(_call(True, []))
    assert dev[b"x-content-type-options"] == b"nosniff" and dev[b"x-frame-options"] == b"DENY"
    assert b"strict-transport-security" not in dev
    assert prod[b"strict-transport-security"].startswith(b"max-age=31536000")
    assert sent[1]["body"] == b"ok"                                   # body untouched


def test_route_headers_are_never_overridden_or_duplicated():
    got, sent = asyncio.run(_call(True, [(b"X-Frame-Options", b"SAMEORIGIN"), (b"content-type", b"text/plain")]))
    assert got[b"X-Frame-Options"] == b"SAMEORIGIN"
    names = [h[0].lower() for h in sent[0]["headers"]]
    assert names.count(b"x-frame-options") == 1


def test_non_http_scopes_pass_through():
    seen = []

    async def app(scope, receive, send):
        seen.append(scope["type"])

    asyncio.run(SecurityHeadersMiddleware(app, True)({"type": "lifespan"}, None, None))
    assert seen == ["lifespan"] and len(security_headers(True)) == len(security_headers(False)) + 1


def test_legal_text_fits_telegram_and_escapes_contact():
    for text in (lt.privacy_text("<b>x</b> & co"), lt.terms_text("")):
        assert len(text) < 4000
        assert "<b>x</b>" not in text or "&lt;b&gt;" in text
    assert "&lt;b&gt;x&lt;/b&gt; &amp; co" in lt.privacy_text("<b>x</b> & co")
    assert "Nigeria Data Protection" in lt.privacy_text("") and lt.NOTICE_VERSION in lt.terms_text("")
    # every tag that is opened is closed (Telegram rejects broken HTML)
    for text in (lt.privacy_text("a"), lt.terms_text("a")):
        for tag in ("b", "i"):
            assert text.count(f"<{tag}>") == text.count(f"</{tag}>")


def test_privacy_text_tells_the_truth_about_the_payment_administrator():
    text = lt.privacy_text("")
    assert "payment administrator" in text and "Gemini" in text and "do not sell" in text


def test_help_and_command_menu_list_the_legal_commands():
    assert "/privacy" in t.help_text() and "/terms" in t.help_text()
    src = (ROOT / "bots/student_bot/dispatcher.py").read_text()
    assert '("privacy"' in src and '("terms"' in src and "include_router(legal_router)" in src
    assert re.search(r"legal_router\)\s*\n\s*dispatcher\.include_router\(upgrade_router\)", src)   # before the catch-all router


def test_ai_cost_model_arithmetic():
    import sys
    sys.path.insert(0, str(ROOT / "backend" / "tools"))
    import ai_cost_model as m
    # 1M input tokens at $1 and 1M output tokens at $2, $1 = N1000 -> one call of 1M+1M tokens costs N3000
    assert abs(m.cost_per_call_ngn(1_000_000, 1_000_000, 1.0, 2.0, 1000) - 3000) < 1e-6
    r = m.model(1000, 500, 1.0, 2.0, 1000, daily_cap=10, usage_share=0.5, share_of_revenue=0.3)
    assert abs(r["revenue_per_month_ngn"] - 500 / 3) < 1e-9
    assert abs(r["worst_case_per_month_ngn"] - r["cost_per_call_ngn"] * 300) < 1e-9
    assert abs(r["expected_per_month_ngn"] - r["worst_case_per_month_ngn"] / 2) < 1e-9
    assert r["max_daily_cap_in_budget"] * r["cost_per_call_ngn"] * 30 <= r["budget_per_month_ngn"] + 1e-9
    assert m.model(1, 1, 0, 0, 1000, 20)["max_daily_cap_in_budget"] > 1000          # free model: no practical limit


def test_heartbeat_ping_is_https_only_and_never_raises():
    from contextlib import contextmanager

    from app.core.heartbeat import ping_url
    calls = []

    @contextmanager
    def ok(url, timeout):
        calls.append((url, timeout))
        yield type("R", (), {"status": 200})()

    def boom(url, timeout):
        raise OSError("network down")

    assert ping_url("https://hc-ping.com/abc", ok) is True and calls == [("https://hc-ping.com/abc", 5)]
    assert ping_url("http://insecure.example/x", ok) is False and len(calls) == 1      # never sends over plain http
    assert ping_url("", ok) is False
    assert ping_url("https://hc-ping.com/abc", boom) is False                          # failure is swallowed


def test_database_urls_from_hosting_providers_are_normalised():
    from app.core.dburl import async_url, sync_url
    for given in ("postgres://u:p@h:5432/d", "postgresql://u:p@h:5432/d", "postgresql+psycopg2://u:p@h:5432/d",
                  "postgresql+asyncpg://u:p@h:5432/d", "postgresql+psycopg://u:p@h:5432/d"):
        assert async_url(given) == "postgresql+asyncpg://u:p@h:5432/d", given
        assert sync_url(given) == "postgresql+psycopg://u:p@h:5432/d", given
    assert async_url("sqlite:///x.db") == "sqlite:///x.db"                 # not Postgres: untouched
    assert async_url("postgresql://u:p@h/d?sslmode=require") == "postgresql+asyncpg://u:p@h/d?sslmode=require"
