"""Phase N5 build checklist. Run from backend/:  python tools/verify_n5_checklist.py

Every item names the files and the exact code that must exist. The script FAILS if any item is missing, so the checklist
cannot be ticked by hand. It also rewrites docs/N5_CHECKLIST.md with the result and with HOW each item was verified:
  TESTED   = covered by a test that runs with the standard library only (and was run when this phase was built)
  DB-TEST  = covered by tests/test_n5_db.py, which needs PostgreSQL (written, not run in the build sandbox)
  BUILT    = code present; framework behaviour (FastAPI/aiogram/Celery) is unverified until first real run
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
B = "backend/app/"

# (id, title, [(file, needle)...], verified-by)
ITEMS = [
    ("Your requirements", None, None, None),
    ("U1", "Admin website is a DYNAMIC website (login, server-rendered pages, live polling, auto-refreshing panels, bell alerts)",
     [(B + "admin_web/router.py", "def api_summary"), (B + "admin_web/router.py", '"/fragments/{name}"'), (B + "admin_web/static/admin.js", "setInterval(poll"),
      (B + "admin_web/templates/base.html", 'id="bell"'), (B + "main.py", "mount_admin_web(app)")], "TESTED (templates, security) + BUILT (routes)"),
    ("U2", "Admin username is MAYTECHNOLOGIES (case-insensitive), password set once from env, scrypt-hashed",
     [(B + "core/config.py", 'admin_web_username: str = "MAYTECHNOLOGIES"'), (B + "admin_web/accounts.py", "def seed_web_admin"),
      ("backend/tests/test_n5_pure.py", "def test_admin_username_default_is_maytechnologies"), (".env.example", "ADMIN_WEB_USERNAME=MAYTECHNOLOGIES")], "TESTED"),
    ("U3", "Learners are told only what is necessary (no internals, one generic failure message, no Telegram-ID/sharing notice)",
     [("bots/student_bot/upgrade_templates.py", "ACTIVATE_FAILED"), ("backend/tests/test_n5_pure.py", "def test_learner_messages_are_minimal_and_leak_nothing"),
      ("backend/tests/test_n5_pure.py", "def test_failed_activation_reply_is_identical_for_every_cause")], "TESTED"),
    ("U4", "Amount is in naira: Pro = ₦500 (50,000 kobo) for 3 months, shown to learners as ₦500",
     [(B + "subscriptions/service.py", "price_kobo=50_000"), (B + "subscriptions/money.py", "def format_naira"),
      ("backend/tests/test_n5_pure.py", "def test_default_price_is_500_naira_in_kobo")], "TESTED"),
    ("U5", "Admin can change the price later from the dashboard (applies to new requests; old requests keep their price)",
     [(B + "admin_web/router.py", '"/settings/price"'), (B + "admin_web/templates/settings.html", "Pro price"), (B + "subscriptions/service.py", "def set_price"),
      ("backend/tests/test_n5_db.py", "def test_upgrade_is_idempotent_and_price_is_snapshotted")], "DB-TEST + BUILT"),
    ("U6", "Admin is notified when a learner hits the code limit (dashboard bell + Telegram alert, one alert per lock)",
     [(B + "activation/service.py", '"code_limit"'), (B + "subscriptions/tasks.py", "def push_notifications"), ("bots/admin_bot/billing_handlers.py", "def lockout_keyboard"),
      (B + "core/scheduler.py", "push_admin_notifications"), ("backend/tests/test_n5_db.py", "def test_brute_force_locks_alerts_admin_and_is_logged_without_the_code")], "DB-TEST + BUILT"),
    ("U7", "Admin can reset the limit to help the learner (website button and Telegram button; learner told they can retry)",
     [(B + "activation/service.py", "def reset_lockout"), (B + "admin_web/router.py", '"/locked/{lockout_id}/reset"'), ("bots/admin_bot/billing_handlers.py", "async def on_reset"),
      (B + "admin_web/templates/_locked.html", "Reset limit"), ("bots/student_bot/upgrade_templates.py", "RESET_DONE"),
      ("backend/tests/test_n5_db.py", "def test_admin_reset_lets_the_learner_try_again")], "DB-TEST + BUILT"),
    ("U8", "This checklist exists and is enforced by a script", [("backend/tools/verify_n5_checklist.py", "ITEMS")], "TESTED (this script)"),

    ("N5 scope (from the build plan)", None, None, None),
    ("S1", "Plans and entitlements in tables; Free/Pro limits are settings",
     [(B + "database/models/billing_models.py", "class SubscriptionPlan"), (B + "database/models/billing_models.py", "class PlanEntitlement"),
      (B + "subscriptions/service.py", "def seed_billing")], "BUILT"),
    ("S2", "Calendar-month function in one place (Lagos time, end-of-month clamp, leap years, stacking)",
     [(B + "subscriptions/months.py", "def add_calendar_months"), ("backend/tests/test_n5_pure.py", "def test_month_arithmetic_table"),
      ("backend/tests/test_n5_pure.py", "def test_stacking_extends_from_current_expiry_without_drift")], "TESTED"),
    ("S3", "/upgrade creates a request with a DB-sequence reference ML-YYYY-NNNNNN, idempotent, contact link https://t.me/MAYTECHNOLOGIES",
     [(B + "payments/service.py", "payment_reference_seq"), (B + "subscriptions/rules.py", "def format_reference"), ("bots/student_bot/upgrade_handlers.py", 'Command("upgrade")'),
      (B + "core/config.py", "https://t.me/MAYTECHNOLOGIES"), ("backend/tests/test_n5_pure.py", "def test_reference_format_and_bounds")], "TESTED (format) + DB-TEST"),
    ("S4", "Super Admin is notified privately in Telegram of each new request",
     [(B + "payments/service.py", '"payment_request"'), (B + "subscriptions/tasks.py", "admin.push_notifications")], "DB-TEST + BUILT"),
    ("S5", "Verification: bank reference + amount in kobo + date; unique bank reference; screenshots never evidence",
     [(B + "payments/service.py", "def verify"), (B + "database/models/billing_models.py", "uq_payments_bank_reference"),
      ("backend/tests/test_n5_pure.py", "def test_verification_rules"), ("backend/tests/test_n5_pure.py", "def test_bank_reference_normalised_so_case_and_spaces_cannot_dodge_uniqueness")], "TESTED + DB-TEST"),
    ("S6", "Code issuance after verification only: OL + 8 of a 32-char alphabet, secure random, HMAC-SHA256 with pepper, bound to Telegram ID, 48 h, shown once, reissue revokes",
     [(B + "subscriptions/codes.py", "secrets.choice"), (B + "activation/service.py", "def issue"), (B + "admin_web/router.py", "ONLY place a plaintext code"),
      ("backend/tests/test_n5_pure.py", "def test_alphabet_is_32_unambiguous_symbols"), ("backend/tests/test_n5_pure.py", "def test_code_cannot_be_issued_before_verification"),
      ("backend/tests/test_n5_pure.py", "def test_hash_is_keyed_deterministic_and_not_the_code")], "TESTED + DB-TEST"),
    ("S7", "/activate: failed-attempt rate limit, ONE transaction (validate, consume, create/extend, events, audit), nothing consumed on failure, Lagos expiry shown, learner's message deleted",
     [(B + "activation/service.py", "def activate"), ("bots/student_bot/upgrade_handlers.py", "await message.delete()"),
      ("bots/student_bot/upgrade_templates.py", "def activated"), ("backend/tests/test_n5_db.py", "def test_failed_activation_does_not_consume_the_code_when_a_step_blows_up")], "TESTED (rules) + DB-TEST"),
    ("S8", "Expiry processing: reminders at 7, 3, 1 days; on expiry only Pro ends; history kept",
     [(B + "subscriptions/tasks.py", "def send_expiry_notices"), (B + "subscriptions/service.py", "def expire_due"), (B + "learning_engine/entitlements.py", "Subscription.expires_at > now"),
      ("backend/tests/test_n5_pure.py", "def test_expiry_notice_marks"), ("backend/tests/test_n5_db.py", "def test_stacking_extends_and_expiry_keeps_history")], "TESTED (rules) + DB-TEST"),
    ("S9", "Manual grant/extension by the Super Admin with a mandatory reason and an audit entry",
     [(B + "subscriptions/service.py", "def manual_grant"), (B + "admin_web/router.py", '"/subscriptions/grant"'), ("backend/tests/test_n5_db.py", "def test_manual_grant_needs_super_admin_and_a_reason")], "DB-TEST + BUILT"),
    ("S10", "Separation of duties (configurable; Super Admin exempt)",
     [(B + "subscriptions/rules.py", "def separation_violation"), ("backend/tests/test_n5_pure.py", "def test_separation_of_duties"),
      (B + "admin_web/templates/_requests.html", "another administrator")], "TESTED + DB-TEST"),
    ("I1", "Commands /upgrade /activate; admin bot /pending /subscriptions /codes (+ /locked); jobs check_expiries, send_expiry_notices",
     [("bots/student_bot/dispatcher.py", '("upgrade", "Get Pro")'), ("bots/admin_bot/billing_handlers.py", 'Command("pending")'), ("bots/admin_bot/billing_handlers.py", 'Command("codes")'),
      ("bots/admin_bot/billing_handlers.py", 'Command("subscriptions")'), (B + "subscriptions/tasks.py", '"subscriptions.check_expiries"'),
      ("backend/tests/test_n5_pure.py", "def test_n5_tasks_and_schedules_are_registered_once")], "TESTED (registration) + BUILT"),
    ("I2", "PaymentProvider interface with a manual implementation (gateway hook)", [(B + "payments/provider.py", "class ManualProvider")], "BUILT"),
    ("D1", "Migration 0005 with sequence, partial-unique indexes and constraints; downgrade",
     [("backend/alembic/versions/0005_subscriptions_payments_admin_web.py", "def downgrade"), ("backend/tests/test_n5_pure.py", "def test_migration_defines_the_integrity_constraints")], "TESTED (static) - not run on Postgres"),
    ("D2", "resolve_tier replaced: Pro = active unexpired subscription (the temporary pro_telegram_ids stand-in is gone)",
     [(B + "learning_engine/entitlements.py", "Subscription.status == \"active\""), ("backend/tests/test_n5_pure.py", "def test_settings_defaults_for_n5")], "BUILT"),
    ("N5 tests listed in the plan", None, None, None),
    ("T1", "Brute-force attempts hit the rate limit and are logged without the code",
     [("backend/tests/test_n5_pure.py", "def test_limit_locks_on_the_fifth_failure_not_before"), ("backend/tests/test_n5_pure.py", "def test_handler_and_services_never_log_or_persist_the_typed_code")], "TESTED + DB-TEST"),
    ("T2", "Code works once, for the right user, within 48 hours",
     [("backend/tests/test_n5_pure.py", "def test_code_usable_only_once_for_the_right_learner_before_expiry"), ("backend/tests/test_n5_db.py", "def test_code_only_for_the_right_learner_and_within_48_hours")], "TESTED + DB-TEST"),
    ("T3", "Concurrent activations of the same code succeed only once", [("backend/tests/test_n5_db.py", "def test_concurrent_activations_of_one_code_succeed_once")], "DB-TEST"),
    ("T4", "Month arithmetic table: 30 Nov, 31 Aug, 29 Feb, stacking, expired restart",
     [("backend/tests/test_n5_pure.py", "def test_month_arithmetic_table"), ("backend/tests/test_n5_pure.py", "def test_expired_subscription_restarts_from_now")], "TESTED"),
    ("T5", "Duplicate bank reference refused", [("backend/tests/test_n5_db.py", "def test_duplicate_bank_reference_refused")], "DB-TEST"),
    ("T6", "Plaintext codes never appear in logs or the database",
     [("backend/tests/test_n5_db.py", "def test_plaintext_codes_never_in_the_database"), ("backend/tests/test_n5_pure.py", "def test_codes_are_redacted_from_logs_and_audit_payloads")], "TESTED (logs) + DB-TEST"),
    ("T7", "Full /upgrade -> verify -> issue -> /activate end to end test, plus failure paths",
     [("backend/tests/test_n5_db.py", "def test_end_to_end_upgrade_to_pro"), ("backend/tests/test_n5_db.py", "def test_reissue_revokes_the_old_code")], "DB-TEST"),
    ("Admin website security", None, None, None),
    ("W1", "Login throttling, signed HttpOnly SameSite=Strict cookie, CSRF on every POST, login required on every page, strict CSP, no-store",
     [(B + "admin_web/security.py", "def csrf_ok"), (B + "admin_web/router.py", "Content-Security-Policy"), (B + "admin_web/router.py", 'samesite="strict"'),
      ("backend/tests/test_n5_pure.py", "def test_every_admin_post_route_is_csrf_protected_and_every_page_needs_login"), ("backend/tests/test_n5_pure.py", "def test_login_throttle_locks_after_five")], "TESTED"),
    ("W2", "Templates escape learner-supplied text; every page renders", [("backend/tests/test_n5_pure.py", "def test_templates_render_and_escape_learner_text"),
                                                                          ("backend/tests/test_n5_pure.py", "def test_every_page_renders")], "TESTED"),
    ("W3", "Admin bot enforces the permission each update needs (finance/issuer roles can use billing, not vocabulary)",
     [("bots/admin_bot/permissions.py", "def required_permission"), ("bots/student_bot/admin_access.py", "actor.can(need)"),
      ("backend/tests/test_n5_pure.py", "def test_admin_bot_permission_mapping_is_checked_per_update")], "TESTED"),
    ("Docs", None, None, None),
    ("X1", "Phase notes with deviations and unverified areas; known gaps updated; README and .env.example updated",
     [("docs/PHASE_N5_NOTES.md", "Deviations"), ("docs/KNOWN_GAPS.md", "Phase N5"), ("README.md", "Phase N5"), (".env.example", "ADMIN_WEB_SESSION_SECRET")], "BUILT"),
]


def main() -> int:
    lines, missing, count = ["# Phase N5 checklist (generated by `backend/tools/verify_n5_checklist.py`)", "",
                             "Every item below is checked against the actual files. `[x]` means the named code exists in this drop; "
                             "the right-hand column says how it was verified.", "",
                             "| Done | ID | Item | Verified by |", "|---|---|---|---|"], [], 0
    for item_id, title, evidence, how in ITEMS:
        if title is None:
            lines.append(f"| | | **{item_id}** | |")
            continue
        problems = []
        for path, needle in evidence:
            f = ROOT / path
            if not f.exists():
                problems.append(f"missing file {path}")
            elif needle not in f.read_text(encoding="utf-8"):
                problems.append(f"{path}: expected `{needle}`")
        count += 1
        ok = not problems
        missing += problems
        lines.append(f"| {'[x]' if ok else '[ ]'} | {item_id} | {title} | {how if ok else 'MISSING: ' + '; '.join(problems)} |")
    lines += ["", f"{count} items checked; {len(missing)} problems."]
    (ROOT / "docs" / "N5_CHECKLIST.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines[-3:]))
    for p in missing:
        print("PROBLEM:", p)
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
