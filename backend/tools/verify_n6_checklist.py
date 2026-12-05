"""Phase N6 build checklist. Run from the repository root or backend/:  python backend/tools/verify_n6_checklist.py

Every item names the files and the exact code that must exist; the script FAILS if any is missing and rewrites docs/N6_CHECKLIST.md.
  TESTED  = covered by tests/test_n6_pure.py (standard library only; run when this phase was built)
  PG-SQL  = the migration SQL was executed on PostgreSQL 16 during the build
  DB-TEST = tests/test_n6_db.py (written, NOT run: SQLAlchemy was not installable in the build sandbox)
  BUILT   = code present; aiogram / FastAPI / Celery / SQLAlchemy behaviour is unverified until first real run
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
B, BOT = "backend/app/", "bots/admin_bot/"

ITEMS = [
    ("N6 scope (from the build plan)", None, None, None),
    ("S1", "One bot (admin commands live inside the learner bot's webhook); the owner's numeric ID is checked on EVERY update and callback",
     [(B + "api/routes/telegram.py", '"/student/webhook"'), ("bots/student_bot/admin_access.py", "load_actor(s, user.id, owner_id, enforce_config=True)"),
      (B + "administration/permissions.py", "def super_admin_allowed"), ("backend/tests/test_n6_pure.py", "def test_super_admin_must_match_the_configured_id")], "TESTED + DB-TEST"),
    ("S2", "Others are ignored silently and the attempt is logged (throttled, without what they typed)",
     [(BOT + "security.py", "admin_bot_access_denied"), ("backend/tests/test_n6_pure.py", "def test_strangers_get_no_reply_in_the_one_bot_access_layer"),
      ("backend/tests/test_n6_pure.py", "def test_denied_strangers_are_logged_but_throttled")], "TESTED"),
    ("S3", "Commands: /admin /stats /users /pending /subscriptions /codes /vocab /broadcast /system /logs /incidents",
     [(BOT + "ops_handlers.py", 'Command("stats")'), (BOT + "ops_handlers.py", 'Command("users")'), (BOT + "ops_handlers.py", 'Command("broadcast")'),
      (BOT + "ops_handlers.py", 'Command("system")'), (BOT + "ops_handlers.py", 'Command("logs")'), (BOT + "ops_handlers.py", 'Command("incidents")'),
      (BOT + "ops_handlers.py", 'Command("vocab")'), (BOT + "ops_handlers.py", 'Command("admin"'), (BOT + "billing_handlers.py", 'Command("subscriptions")'),
      (BOT + "billing_handlers.py", 'Command("codes")'), (BOT + "billing_handlers.py", 'Command("pending")')], "BUILT"),
    ("S4", "/stats: users, active users, Free/Pro, revenue, pending approvals, words delivered, quiz volume",
     [(B + "administration/stats.py", "def collect"), (BOT + "ops_templates.py", "def stats_text"), ("backend/tests/test_n6_pure.py", "def test_stats_text_covers_the_plan_items"),
      ("backend/tests/test_n6_db.py", "def test_stats_counts_free_pro_suspended")], "TESTED (text) + DB-TEST (queries)"),
    ("S5", "/users: search by ID or username, profile, level, history summary, subscription, suspend / reactivate, grant Pro",
     [(B + "administration/user_admin.py", "def find"), (B + "administration/user_admin.py", "def card"), (B + "administration/user_admin.py", "def suspend"),
      (B + "administration/user_admin.py", "def reactivate"), (BOT + "ops_actions.py", "async def _grant"), ("backend/tests/test_n6_db.py", "def test_suspend_reactivate_and_grant_are_audited_and_permissioned")], "DB-TEST + BUILT"),
    ("S6", "/broadcast: all / Free / Pro / a level, preview and confirmation, queued and throttled, results in notification_logs",
     [(B + "administration/broadcast.py", "def recipient_filter"), (BOT + "flows.py", "broadcast_preview"), (B + "administration/tasks.py", '@task("broadcast.run")'),
      (B + "database/models/admin_models.py", "class NotificationLog"), (B + "database/models/admin_models.py", "uq_notification_logs_recipient"),
      ("backend/tests/test_n6_pure.py", "def test_segment_parsing"), ("backend/tests/test_n6_db.py", "def test_a_retried_batch_never_messages_anyone_twice"),
      ("backend/tests/test_n6_db.py", "def test_segments_select_the_right_learners_and_skip_suspended_and_unreachable")], "TESTED + PG-SQL + DB-TEST"),
    ("S7", "/incidents: open incidents with severity, count, affected users and the first few affected IDs; technical details stay out of Telegram",
     [(B + "incidents/query.py", "def open_incidents"), (B + "incidents/format.py", "def incident_list_text"), ("backend/tests/test_n6_pure.py", "def test_incident_views_show_counts_and_first_ids_but_no_technical_details"),
      ("backend/tests/test_n6_pure.py", "def test_error_detail_hides_the_traceback_unless_allowed")], "TESTED + DB-TEST"),
    ("S8", "Critical incident alert: reference, severity, title, affected count, service, time, status; no stack trace or secret; de-duplicated and rate-limited",
     [(B + "incidents/alert_text.py", "def format_alert"), (B + "incidents/alerts.py", "def claim_alert"), (B + "incidents/severity.py", "def escalate"),
      (B + "incidents/service.py", "_escalate_and_alert"), ("backend/tests/test_n6_pure.py", "def test_alert_text_has_no_stack_trace_path_sql_or_secret"),
      ("backend/tests/test_n6_pure.py", "def test_alert_only_for_critical_once_per_cooldown"), ("backend/tests/test_n6_db.py", "def test_many_affected_learners_escalate_to_critical_and_alert_once")], "TESTED + DB-TEST"),
    ("S9", "Confirmation step for every sensitive action; every action audited",
     [(B + "administration/confirm.py", "async def take_confirmation"), (BOT + "ops_common.py", "async def ask_confirm"), (BOT + "ops_actions.py", "ACTION_PERMISSIONS"),
      ("backend/tests/test_n6_pure.py", "def test_confirmation_is_one_time_and_bound_to_the_admin"), ("backend/tests/test_n6_pure.py", "def test_confirmed_actions_cover_every_sensitive_command")], "TESTED"),
    ("S10", "Data: announcements, notification_logs (migration 0006, run on PostgreSQL 16)",
     [("backend/alembic/versions/0006_minimal_administration.py", "UPGRADE_SQL"), ("backend/tests/test_n6_pure.py", "def test_migration_0006_matches_the_models")], "TESTED + PG-SQL"),
    ("Exit criterion: the owner can run v1 from the admin bot alone", None, None, None),
    ("E1", "Approve words (N3: /review, /publish) from the bot", [(BOT + "handlers.py", 'Command("review")'), (BOT + "handlers.py", 'Command("publish")')], "BUILT (N3 code)"),
    ("E2", "Verify payments from the bot (/verify, /pending buttons) with confirmation, same service and rules as the website",
     [(BOT + "ops_handlers.py", 'Command("verify")'), (BOT + "ops_actions.py", "async def _verify"), ("backend/tests/test_n6_pure.py", "def test_verify_parsing")], "TESTED (parsing) + BUILT"),
    ("E3", "Issue codes from the bot: committed before shown, shown once, message deletes itself",
     [(BOT + "ops_actions.py", "async def _issue"), (B + "administration/tasks.py", '@task("admin.delete_message")'), (BOT + "ops_templates.py", "def code_message")], "BUILT"),
    ("E4", "Broadcast and review incidents from the bot", [(BOT + "ops_handlers.py", "async def on_broadcast_audience"), (BOT + "ops_handlers.py", "async def send_incidents")], "BUILT"),
    ("Audit fixes made to N1-N5 while building N6 (see docs/AUDIT_N1_N6.md)", None, None, None),
    ("A1", "Redis client and async engine are no longer reused across Celery's per-task event loops",
     [(B + "core/kv.py", "_instance_loop"), (B + "database/session.py", "_async_engines")], "BUILT (needs a real worker run)"),
    ("A2", "system_logs is actually written (WARNING+), so /logs system works", [(B + "core/logging.py", "class DbLogHandler")], "BUILT"),
    ("A3", "/errors and /error use incidents.read (they were blocked for roles without content.review)", [(BOT + "permissions.py", '"errors": "incidents.read"')], "TESTED"),
]


def main() -> int:
    lines = ["# Phase N6 checklist (generated by backend/tools/verify_n6_checklist.py; do not edit by hand)\n"]
    missing = 0
    for item in ITEMS:
        ident, title, needles, how = item
        if title is None:
            lines.append(f"\n## {ident}\n")
            continue
        problems = []
        for file, needle in needles:
            path = ROOT / file
            if not path.exists():
                problems.append(f"missing file {file}")
            elif needle not in path.read_text():
                problems.append(f"{file}: missing `{needle}`")
        missing += len(problems)
        lines.append(f"- [{'x' if not problems else ' '}] **{ident}** {title}  \n  _verified by: {how}_" + ("".join(f"\n  - PROBLEM: {p}" for p in problems)))
    (ROOT / "docs" / "N6_CHECKLIST.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines[-3:]))
    print("FAILED: %d problem(s)" % missing if missing else "N6 checklist: every item present")
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
