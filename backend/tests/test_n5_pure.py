"""N5 tests that need only the standard library + Jinja2 (runs without pytest, SQLAlchemy, FastAPI or aiogram)."""
import re
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from app.core.errors import ValidationFailure
from app.subscriptions import codes, money, months, rules
from app.subscriptions.months import add_calendar_months as add

UTC = timezone.utc
LAGOS = months.LAGOS
ROOT = Path(__file__).resolve().parents[2]


def raises(exc, fn, *a, **k):
    try:
        fn(*a, **k)
    except exc:
        return True
    raise AssertionError(f"expected {exc.__name__}")


def L(y, m, d, hh=12, mm=0):   # Lagos wall-clock -> aware datetime
    return datetime(y, m, d, hh, mm, tzinfo=LAGOS)


def lagos_date(dt):
    return months.to_lagos(dt).date()


# ================================================================ calendar months (the table the spec asks for)
def test_month_arithmetic_table():
    table = [((2026, 11, 30), 3, (2027, 2, 28)),    # 30 Nov  -> end of Feb (non-leap)
             ((2026, 8, 31), 3, (2026, 11, 30)),    # 31 Aug  -> 30 Nov
             ((2023, 11, 29), 3, (2024, 2, 29)),    # 29 Feb exists (leap year)
             ((2024, 2, 29), 12, (2025, 2, 28)),    # leap day + 1 year
             ((2026, 1, 31), 1, (2026, 2, 28)),
             ((2028, 1, 31), 1, (2028, 2, 29)),
             ((2026, 11, 15), 3, (2027, 2, 15)),    # ordinary day, year rollover
             ((2026, 12, 31), 3, (2027, 3, 31)),
             ((2026, 5, 31), 3, (2026, 8, 31))]
    for start, n, expected in table:
        assert lagos_date(add(L(*start), n)) == date(*expected), (start, n)


def test_same_local_time_of_day_and_result_is_utc():
    out = add(L(2026, 8, 31, 14, 35), 3)
    assert out.tzinfo == UTC and months.to_lagos(out).strftime("%H:%M") == "14:35"


def test_lagos_day_is_used_not_utc_day():
    late = datetime(2026, 8, 30, 23, 30, tzinfo=UTC)         # 00:30 on 31 Aug in Lagos
    assert lagos_date(late) == date(2026, 8, 31)
    assert lagos_date(add(late, 3)) == date(2026, 11, 30)


def test_not_ninety_days():
    start = L(2026, 11, 1)
    assert (add(start, 3) - start).days == 92          # Nov 1 -> Feb 1 is 92 days, not 90


def test_stacking_extends_from_current_expiry_without_drift():
    now = L(2026, 8, 31, 10)
    first = months.compute_period(now, 3)
    assert not first.stacked and lagos_date(first.expires_at) == date(2026, 11, 30) and first.anchor_day == 31
    second = months.compute_period(now + timedelta(days=10), 3, current_expires_at=first.expires_at,
                                   current_starts_at=first.starts_at, current_anchor_day=first.anchor_day)
    assert second.stacked and second.starts_at == first.starts_at and lagos_date(second.expires_at) == date(2027, 2, 28)
    third = months.compute_period(now + timedelta(days=20), 3, current_expires_at=second.expires_at,
                                  current_starts_at=second.starts_at, current_anchor_day=second.anchor_day)
    assert lagos_date(third.expires_at) == date(2027, 5, 31)          # anchor day 31 restored: no drift to the 28th


def test_expired_subscription_restarts_from_now():
    old_expiry = L(2026, 1, 10)
    now = L(2026, 3, 1)
    p = months.compute_period(now, 3, current_expires_at=old_expiry, current_starts_at=L(2025, 10, 10), current_anchor_day=10)
    assert not p.stacked and p.starts_at == now and lagos_date(p.expires_at) == date(2026, 6, 1) and p.anchor_day == 1


def test_expiry_exactly_now_is_not_active():
    now = L(2026, 3, 1)
    assert not months.compute_period(now, 3, current_expires_at=now).stacked


def test_expiry_formats_and_days_until():
    assert months.format_expiry(L(2027, 2, 2, 14, 35)) == "2 Feb 2027, 14:35"
    assert months.days_until(L(2026, 11, 10, 23), L(2026, 11, 3, 1)) == 7
    assert months.days_until(L(2026, 11, 3, 23), L(2026, 11, 3, 1)) == 0


def test_naive_datetime_rejected():
    raises(ValueError, add, datetime(2026, 1, 1), 1)


# ================================================================ activation codes
def test_alphabet_is_32_unambiguous_symbols():
    assert len(codes.ALPHABET) == 32 and len(set(codes.ALPHABET)) == 32
    assert not set("01IO") & set(codes.ALPHABET)


def test_generated_code_shape_and_randomness():
    seen = {codes.generate_code() for _ in range(2000)}
    assert len(seen) == 2000
    for c in list(seen)[:200]:
        assert re.fullmatch(r"OL[2-9A-HJ-NP-Z]{8}", c) and len(c) == 10


def test_normalize_accepts_human_formats_and_rejects_junk():
    c = codes.generate_code()
    for variant in (c, c.lower(), codes.display_code(c), f"  {c[:4]} {c[4:]}  ", c[:2] + "-" + c[2:6] + "_" + c[6:], c + "\u200b"):
        assert codes.normalize_code(variant) == c, variant
    for bad in (None, "", "OL", "OLABCD234", "OLABCD23456", "XXABCD2345", "OL0BCD2345", "OLABCD234I", "OL" + "A" * 50, "'; DROP TABLE"):
        assert codes.normalize_code(bad) is None, bad


def test_hash_is_keyed_deterministic_and_not_the_code():
    c = "OLABCD2345"
    h = codes.hash_code("pepper-1", c)
    assert h == codes.hash_code("pepper-1", c) and h != codes.hash_code("pepper-2", c) and c not in h and len(h) == 64
    assert codes.hash_code("pepper-1", "OLABCD2346") != h


# ================================================================ money
def test_money_parsing_and_format():
    assert money.naira_to_kobo("500") == 50000 and money.naira_to_kobo("\u20a6500") == 50000
    assert money.naira_to_kobo("1,250.50") == 125050 and money.naira_to_kobo("N500") == 50000
    assert money.format_naira(50000) == "\u20a6500" and money.format_naira(125050) == "\u20a61,250.50"
    assert money.naira_plain(50000) == "500" and money.naira_plain(125050) == "1250.50"
    for bad in ("abc", "-5", "1.234", "NaN", "inf", ""):
        raises(ValidationFailure, money.naira_to_kobo, bad)


def test_price_limits():
    assert money.validate_price_kobo(50000) == 50000
    raises(ValidationFailure, money.validate_price_kobo, 0)
    raises(ValidationFailure, money.validate_price_kobo, 10 ** 9)


# ================================================================ references and bank references
def test_reference_format_and_bounds():
    assert rules.format_reference(2026, 12) == "ML-2026-000012" and rules.REFERENCE_RE.match(rules.format_reference(2027, 999999))
    raises(ValueError, rules.format_reference, 2026, 0)
    raises(ValueError, rules.format_reference, 2026, 1_000_000)


def test_bank_reference_normalised_so_case_and_spaces_cannot_dodge_uniqueness():
    assert rules.normalize_bank_reference(" 12ab 34cd 56 ") == "12AB34CD56"
    for bad in ("", "abc", "bad ref!!", "x" * 80, None):
        raises(ValidationFailure, rules.normalize_bank_reference, bad)


# ================================================================ verification / issuance / separation
TODAY = date(2026, 11, 3)


def _verify(**over):
    kw = dict(request_status="pending", expected_kobo=50000, amount_kobo=50000, paid_on=TODAY, today=TODAY, bank_reference="TRX123456")
    kw.update(over)
    return rules.check_verification(**kw)


def test_verification_rules():
    assert _verify() == "TRX123456" and _verify(amount_kobo=60000)
    raises(ValidationFailure, _verify, amount_kobo=49999)
    raises(ValidationFailure, _verify, paid_on=TODAY + timedelta(days=1))
    raises(ValidationFailure, _verify, paid_on=TODAY - timedelta(days=400))
    raises(ValidationFailure, _verify, request_status="verified")
    raises(ValidationFailure, _verify, request_status="cancelled")
    raises(ValidationFailure, _verify, bank_reference="  ")


SUPER = rules.Actor("web:MAYTECHNOLOGIES", frozenset(), True)
ISSUER = rules.Actor("admin:2", frozenset({"codes.issue"}))
VERIFIER = rules.Actor("admin:1", frozenset({"payments.verify", "codes.issue"}))


def test_code_cannot_be_issued_before_verification():
    for status in ("pending", "cancelled", "activated"):
        raises(ValidationFailure, rules.check_issuance, request_status=status, has_payment=False, verifier=None, issuer=SUPER, enforce_separation=True)
    raises(ValidationFailure, rules.check_issuance, request_status="verified", has_payment=False, verifier=None, issuer=SUPER, enforce_separation=True)
    assert rules.check_issuance(request_status="verified", has_payment=True, verifier="admin:1", issuer=ISSUER, enforce_separation=True) is False
    assert rules.check_issuance(request_status="code_issued", has_payment=True, verifier="admin:1", issuer=ISSUER, enforce_separation=True) is True   # reissue


def test_separation_of_duties():
    args = dict(request_status="verified", has_payment=True, verifier="admin:1")
    raises(ValidationFailure, rules.check_issuance, issuer=VERIFIER, enforce_separation=True, **args)       # same person: refused
    assert rules.check_issuance(issuer=ISSUER, enforce_separation=True, **args) is False                     # different person: ok
    assert rules.check_issuance(issuer=VERIFIER, enforce_separation=False, **args) is False                  # policy switched off
    assert rules.check_issuance(request_status="verified", has_payment=True, verifier=SUPER.id, issuer=SUPER, enforce_separation=True) is False   # Super Admin exempt


def test_permissions_enforced():
    raises(ValidationFailure, rules.require, rules.Actor("x", frozenset()), "payments.verify")
    raises(ValidationFailure, rules.check_issuance, request_status="verified", has_payment=True, verifier=None,
           issuer=rules.Actor("admin:9", frozenset({"payments.verify"})), enforce_separation=False)


# ================================================================ one-time, bound, expiring codes
NOW = datetime(2026, 11, 3, 10, tzinfo=UTC)


def test_code_usable_only_once_for_the_right_learner_before_expiry():
    good = rules.CodeSnapshot("issued", 111, NOW + timedelta(hours=47))
    assert rules.code_usable(good, 111, NOW)
    assert not rules.code_usable(good, 222, NOW)                                              # someone else's code
    assert not rules.code_usable(rules.CodeSnapshot("used", 111, NOW + timedelta(hours=1)), 111, NOW)
    assert not rules.code_usable(rules.CodeSnapshot("revoked", 111, NOW + timedelta(hours=1)), 111, NOW)
    assert not rules.code_usable(rules.CodeSnapshot("issued", 111, NOW - timedelta(seconds=1)), 111, NOW)   # past 48 h
    assert not rules.code_usable(rules.CodeSnapshot("issued", 111, NOW), 111, NOW)           # exactly at expiry
    assert not rules.code_usable(None, 111, NOW)


# ================================================================ attempt limiting + lock + reset
def test_limit_locks_on_the_fifth_failure_not_before():
    fails = [NOW - timedelta(minutes=m) for m in (50, 40, 30, 20)]
    s = rules.attempt_state(fails, NOW, limit=5, window_minutes=60, lock_until=None, boundary=None)
    assert not s.locked and s.failures == 4
    s = rules.attempt_state(fails + [NOW], NOW + timedelta(seconds=1), limit=5, window_minutes=60, lock_until=None, boundary=None)
    assert s.locked and s.failures == 5


def test_old_failures_leave_the_window():
    fails = [NOW - timedelta(minutes=m) for m in (130, 100, 90, 80, 70)]
    assert not rules.attempt_state(fails, NOW, limit=5, window_minutes=60, lock_until=None, boundary=None).locked


def test_lock_holds_until_lock_until_even_with_no_counted_failures():
    until = NOW + timedelta(minutes=30)
    assert rules.attempt_state([], NOW, limit=5, window_minutes=60, lock_until=until, boundary=NOW).locked
    assert not rules.attempt_state([], until + timedelta(seconds=1), limit=5, window_minutes=60, lock_until=until, boundary=NOW).locked


def test_admin_reset_clears_the_count_and_the_lock():
    fails = [NOW - timedelta(minutes=m) for m in (9, 8, 7, 6, 5)]
    reset_at = NOW - timedelta(minutes=1)
    # lock_until is None after a reset (status no longer 'open'); boundary = reset time ignores the 5 old failures
    s = rules.attempt_state(fails, NOW, limit=5, window_minutes=60, lock_until=None, boundary=reset_at)
    assert not s.locked and s.failures == 0
    s2 = rules.attempt_state(fails + [NOW], NOW + timedelta(seconds=1), limit=5, window_minutes=60, lock_until=None, boundary=reset_at)
    assert s2.failures == 1


def test_limit_and_window_are_settings_driven():
    fails = [NOW - timedelta(minutes=m) for m in (4, 3, 2)]
    assert rules.attempt_state(fails, NOW, limit=3, window_minutes=10, lock_until=None, boundary=None).locked
    assert not rules.attempt_state(fails, NOW, limit=4, window_minutes=10, lock_until=None, boundary=None).locked


def test_expiry_notice_marks():
    exp = L(2026, 11, 10, 15)
    assert rules.notice_due(exp, L(2026, 11, 3, 10)) == 7 and rules.notice_due(exp, L(2026, 11, 7, 10)) == 3
    assert rules.notice_due(exp, L(2026, 11, 9, 10)) == 1
    for d in (4, 5, 6, 8, 10):
        assert rules.notice_due(exp, L(2026, 11, d, 10)) is None, d


# ================================================================ admin website security
from app.admin_web import security as sec


def test_password_hashing():
    h = sec.hash_password("correct horse battery")
    assert h.startswith("scrypt$") and "correct" not in h
    assert sec.verify_password(h, "correct horse battery") and not sec.verify_password(h, "wrong horse battery")
    assert not sec.verify_password(None, "anything") and not sec.verify_password("garbage", "x")
    assert sec.hash_password("same-password-xx") != sec.hash_password("same-password-xx")      # salted


def test_password_policy():
    for bad in ("short", "aaaaaaaaaaaaaaaa", ""):
        raises(ValidationFailure, sec.validate_new_password, bad)
    sec.validate_new_password("a-decent-passphrase-1")


def test_session_cookie_signing_expiry_and_tamper():
    tok = sec.make_session("s3cret", "MAYTECHNOLOGIES", 1, 120, now=1000)
    data = sec.read_session("s3cret", tok, now=1001)
    assert data["u"] == "MAYTECHNOLOGIES" and data["v"] == 1
    assert sec.read_session("s3cret", tok, now=1000 + 120 * 60 + 1) is None          # expired
    assert sec.read_session("other", tok, now=1001) is None                           # wrong key
    body, sig = tok.split(".")
    forged = sec.sign_blob("attacker", {"u": "MAYTECHNOLOGIES", "v": 1, "sid": "x", "exp": 10 ** 12})
    assert sec.read_session("s3cret", forged) is None and sec.read_session("s3cret", body + ".AAAA") is None
    assert sec.read_session("", tok, now=1001) is None and sec.read_session("s3cret", None) is None   # unset secret fails closed


def test_csrf_binding():
    a = sec.read_session("k", sec.make_session("k", "U", 1, 10))
    b = sec.read_session("k", sec.make_session("k", "U", 1, 10))
    t = sec.csrf_token("k", a)
    assert sec.csrf_ok("k", a, t) and not sec.csrf_ok("k", b, t) and not sec.csrf_ok("k", a, "") and not sec.csrf_ok("k", None, t)


def test_login_throttle_locks_after_five():
    n, until, now = 0, None, datetime(2026, 11, 3, tzinfo=UTC)
    for i in range(4):
        n, until = sec.after_failed_login(n, now)
        assert until is None
    n, until = sec.after_failed_login(n, now)
    assert until == now + timedelta(minutes=15) and n == 0 and sec.login_locked(until, now) and not sec.login_locked(until, until)


# ================================================================ templates render, escape, and hide nothing they should show
from jinja2 import Environment, FileSystemLoader, select_autoescape


def _env():
    env = Environment(loader=FileSystemLoader(str(ROOT / "backend/app/admin_web/templates")), autoescape=select_autoescape(["html"]))
    env.filters.update(naira=money.format_naira, naira_plain=money.naira_plain,
                       lagos=lambda d: months.format_expiry(d) if d else "-", lagos_date=lambda d: months.format_date(d) if d else "-")
    return env


def _ctx(**kw):
    auth = SimpleNamespace(username="MAYTECHNOLOGIES", actor=SUPER, session={})
    base = dict(auth=auth, csrf="TOK", flash=None, path="/admin/payments", contact_url="https://t.me/MAYTECHNOLOGIES")
    base.update(kw)
    return base


def _req(status="pending", name="<script>alert(1)</script>"):
    return SimpleNamespace(id=uuid.uuid4(), reference="ML-2026-000001", amount_kobo=50000, months=3, status=status,
                           created_at=NOW, username_snapshot=name, telegram_id=123456)


def test_templates_render_and_escape_learner_text():
    env = _env()
    pay = SimpleNamespace(bank_reference="TRX123456", amount_kobo=50000, paid_on=TODAY, verified_by="web:X")
    html = env.get_template("payments.html").render(**_ctx(rows=[(_req("pending"), None), (_req("verified", "bob"), pay), (_req("code_issued", "amy"), pay)],
                                                          recent=[], today="2026-11-03", sep=True))
    assert "<script>alert(1)</script>" not in html and "&lt;script&gt;" in html
    assert "Verify payment" in html and "Issue code" in html and "Reissue code" in html and "₦500" in html and 'name="csrf" value="TOK"' in html


def test_separation_hides_issue_button_for_the_verifier():
    env = _env()
    verifier = SimpleNamespace(username="F", actor=rules.Actor("admin:1", frozenset({"codes.issue", "payments.verify"})), session={})
    pay = SimpleNamespace(bank_reference="TRX123456", amount_kobo=50000, paid_on=TODAY, verified_by="admin:1")
    html = env.get_template("_requests.html").render(**_ctx(auth=verifier, rows=[(_req("verified", "bob"), pay)], today="2026-11-03", sep=True))
    assert "disabled" in html and "another administrator" in html


def test_every_page_renders():
    env = _env()
    lock = SimpleNamespace(id=uuid.uuid4(), telegram_id=5, username_snapshot="amy", failed_count=5, locked_at=NOW, locked_until=NOW,
                           status="open", reset_at=None, reset_by=None)
    code = SimpleNamespace(id=uuid.uuid4(), telegram_id=5, status="issued", issued_by="web:X", issued_at=NOW, expires_at=NOW + timedelta(days=1))
    sub = SimpleNamespace(starts_at=NOW, expires_at=NOW, source="code")
    audit = SimpleNamespace(occurred_at=NOW, actor="web:X", action="a", target="t", after={"k": "v"})
    stats = dict(awaiting_verification=1, awaiting_code=2, code_out=3, active_pro=4, locked=1, learners=9, revenue_month_kobo=150000, unread=2)
    note = SimpleNamespace(title="t", body="b", read_at=None)
    pages = {"dashboard.html": dict(stats=stats, notes=[note]), "login.html": dict(auth=None, ltoken="x", configured=True),
             "codes.html": dict(rows=[(code, "ML-2026-000001")], now=NOW), "subscriptions.html": dict(rows=[(sub, 5, "amy")], q=""),
             "locked.html": dict(active=[lock], history=[lock]), "_locked.html": dict(active=[lock]),
             "settings.html": dict(price=50000, values={"activation_max_failed_attempts": 5, "activation_attempt_window_minutes": 60,
                                                        "activation_code_expiry_hours": 48},
                                   fields=(("activation_max_failed_attempts", "Wrong", 1, 20), ("activation_attempt_window_minutes", "Win", 5, 1440),
                                           ("activation_code_expiry_hours", "Hours", 1, 168)), instructions="Bank <b>x</b>", sep=True),
             "audit.html": dict(rows=[audit]), "account.html": dict(),
             "code_issued.html": dict(code="OL-ABCD-2345", expires=NOW, reissued=False, info={"username": "amy", "telegram_id": 5, "reference": "ML-2026-000001"})}
    for name, extra in pages.items():
        out = env.get_template(name).render(**_ctx(**extra))
        assert len(out) > 100, name
    assert "OL-ABCD-2345" in env.get_template("code_issued.html").render(**_ctx(**pages["code_issued.html"]))
    s = env.get_template("settings.html").render(**_ctx(**pages["settings.html"]))
    assert "Bank &lt;b&gt;x&lt;/b&gt;" in s and 'value="500"' in s


def test_admin_pages_never_contain_inline_script_or_style_for_the_strict_csp():
    for f in (ROOT / "backend/app/admin_web/templates").glob("*.html"):
        text = f.read_text()
        assert "<script>" not in text and "style=" not in text.replace('style="width', "") or f.name in ("code_issued.html",), f.name
        assert "onclick=" not in text


# ================================================================ learner messages: only what is necessary
from bots.student_bot import upgrade_templates as ut

FORBIDDEN = ("hmac", "hash", "pepper", "telegram id", "shared", "administrator sees", "48 hours", "locked until", "audit", "kobo", "expired code",
             "already used", "wrong user", "not yours", "attempt limit", "5 attempts")


def test_learner_messages_are_minimal_and_leak_nothing():
    texts = [ut.upgrade_text("ML-2026-000001", 50000, 3, "", "https://t.me/MAYTECHNOLOGIES", None), ut.ACTIVATE_FAILED, ut.ACTIVATE_USAGE,
             ut.locked("https://t.me/MAYTECHNOLOGIES"), ut.RESET_DONE, ut.activated(NOW), ut.granted(NOW), ut.expiry_notice(3, NOW), ut.expired()]
    for text in texts:
        low = text.lower()
        assert not any(w in low for w in FORBIDDEN), (text, [w for w in FORBIDDEN if w in low])
        assert len(text) < 450
    assert "https://t.me/MAYTECHNOLOGIES" in texts[0] and "₦500" in texts[0] and "ML-2026-000001" in texts[0]


def test_failed_activation_reply_is_identical_for_every_cause():
    assert ut.ACTIVATE_FAILED == "That code didn't work. Please check it and try again."   # one message: wrong, used, expired, not yours


def test_upgrade_text_escapes_admin_instructions_and_mentions_extension_for_pro():
    t = ut.upgrade_text("ML-2026-000001", 50000, 3, "Pay to <b>0123</b> & co", "https://t.me/MAYTECHNOLOGIES", NOW)
    assert "&lt;b&gt;0123&lt;/b&gt; &amp; co" in t and "adds 3 more months" in t


def test_activation_confirmation_shows_lagos_expiry():
    assert "2 Feb 2027, 14:35" in ut.activated(L(2027, 2, 2, 14, 35))


# ================================================================ bots: buttons, permissions, alerts
from bots.admin_bot import billing_templates as bt
from bots.admin_bot.permissions import required_permission
from bots.student_bot import keyboards as kb
from app.core.messaging import callback_fits


def test_admin_bot_permission_mapping_is_checked_per_update():
    assert required_permission("/pending", None) == "users.read" and required_permission("/locked@bot", None) == "users.read"
    assert required_permission("/review", None) == "content.review" and required_permission("/import", None) == "content.review"
    assert required_permission(None, f"lk:r:{uuid.uuid4()}") == "codes.issue" and required_permission(None, "rv:a:1") == "content.review"
    assert required_permission(None, None) == ""            # N6: plain text = any admin; flows re-check their own permission
    assert callback_fits(f"lk:r:{uuid.uuid4()}")


def test_admin_alert_text_has_no_secret_and_escapes():
    t = bt.notification_text("code_limit", "Code limit reached: @<x>", "ID 5 entered 5 wrong codes", "https://bot.example.com/")
    assert "&lt;x&gt;" in t and t.endswith("https://bot.example.com/admin/locked")
    assert "Traceback" not in t
    assert bt.notification_text("payment_request", "t", "b", "").count("http") == 0


def test_main_menu_has_go_pro_in_every_build_and_buttons_fit():
    for flag in (True, False):
        data = kb.all_data(kb.main_menu(flag))
        assert "up:go" in data and all(callback_fits(d) for d in data)
        assert "coming soon" not in " ".join(b.text for row in kb.main_menu(flag) for b in row)


# ================================================================ secrets never logged or stored
def test_codes_are_redacted_from_logs_and_audit_payloads():
    from app.core.redaction import redact, redact_text
    for text in ("user sent OLABCD2345 now", "code OL-ABCD-2345 failed", "ol abcd 2345"):
        assert "ABCD" not in redact_text(text).upper().replace("[REDACTED]", ""), text
    assert redact({"activation_code": "OLABCD2345", "x": "ok OLABCD2345"}) == {"activation_code": "[REDACTED]", "x": "ok [REDACTED]"}


def test_handler_and_services_never_log_or_persist_the_typed_code():
    src = (ROOT / "bots/student_bot/upgrade_handlers.py").read_text()
    assert "log." not in src and "print(" not in src and "logging" not in src
    svc = (ROOT / "backend/app/activation/service.py").read_text()
    assert "raw_code" in svc and not re.search(r"extra=\{[^}]*raw_code", svc) and not re.search(r"audit\([^)]*raw_code", svc)
    models = (ROOT / "backend/app/database/models/billing_models.py").read_text()
    block = models.split("class ActivationCode")[1].split("class Subscription(")[0]
    assert "code_hash" in block and not re.search(r"^\s+(plaintext|code|raw_code)\s*:\s*Mapped", block, re.M)


# ================================================================ wiring: schema, schedules, tasks
def test_migration_defines_the_integrity_constraints():
    m = (ROOT / "backend/alembic/versions/0005_subscriptions_payments_admin_web.py").read_text()
    for needle in ("payment_reference_seq", "uq_payments_bank_reference", "uq_payments_request_id", "uq_activation_codes_code_hash",
                   "uq_activation_codes_one_issued_per_request", "uq_subscriptions_one_active_per_user", "uq_payment_requests_one_open_per_user",
                   "uq_activation_lockouts_one_open", "uq_admin_web_accounts_username", "down_revision = \"0004\""):
        assert needle in m, needle


def test_n5_tasks_and_schedules_are_registered_once():
    import app.subscriptions.tasks  # noqa: F401
    from app.core.scheduler import SCHEDULES
    from app.core.tasks import registered_tasks
    for name in ("subscriptions.check_expiries", "subscriptions.send_expiry_notices", "admin.push_notifications", "billing.notify_learner"):
        assert name in registered_tasks(), name
    names = [s.name for s in SCHEDULES]
    assert len(names) == len(set(names))
    for s in SCHEDULES:
        assert len(s.cron.split()) == 5
    assert {"check_expiries", "send_expiry_notices", "push_admin_notifications"} <= set(names)


def test_settings_defaults_for_n5():
    src = (ROOT / "backend/app/core/settings_service.py").read_text()      # source scan: the module needs SQLAlchemy to import
    for needle in ('"activation_code_expiry_hours": ("int", 48,', '"activation_max_failed_attempts": ("int", 5,', '"activation_attempt_window_minutes": ("int", 60,',
                   '"separation_of_duties": ("bool", True,', '"expiry_notice_days": ("json", [7, 3, 1],', '"payment_instructions": ("str", "",'):
        assert needle in src, needle
    assert '"pro_telegram_ids"' not in src


def test_default_price_is_500_naira_in_kobo():
    src = (ROOT / "backend/app/subscriptions/service.py").read_text()
    assert "price_kobo=50_000" in src and "duration_months=3" in src and "never overwrites" in src.lower() or "NEVER overwrites" in src


def test_every_admin_post_route_is_csrf_protected_and_every_page_needs_login():
    src = (ROOT / "backend/app/admin_web/router.py").read_text()
    posts = re.findall(r'@router\.post\("([^"]+)".*?\ndef (\w+)\((.*?)\):\n', src, re.S)
    assert len(posts) >= 10
    for path, fn, args in posts:
        if path == "/login":
            continue
        assert "csrf_protect" in args or fn == "api_read", (path, fn)
    gets = re.findall(r'@router\.get\("([^"]+)".*?\ndef (\w+)\((.*?)\):\n', src, re.S)
    assert len(gets) >= 9
    for path, fn, args in gets:
        if path != "/login":
            assert "Depends(current)" in args or "Depends(api_current)" in args, (path, fn)


def test_admin_username_default_is_maytechnologies():
    norm = sec.norm_username
    assert 'admin_web_username: str = "MAYTECHNOLOGIES"' in (ROOT / "backend/app/core/config.py").read_text()
    assert norm(" maytechnologies ") == "MAYTECHNOLOGIES"
