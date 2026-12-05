"""N6 tests that need only the standard library (run without pytest, SQLAlchemy, FastAPI, aiogram or Postgres)."""
import ast
import asyncio
import re
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from app.administration import commands, confirm, segments
from app.administration.permissions import DEFAULT_ROLES, SUPER_ADMIN_ROLE, super_admin_allowed
from app.core.errors import ValidationFailure
from app.core.kv import InMemoryKV
from app.core.messaging import callback_fits
from app.incidents import alert_text, format as fmt
from app.incidents.severity import escalate, should_alert
from bots.admin_bot import ops_templates as ot
from bots.admin_bot import security
from bots.admin_bot.permissions import COMMAND_PERMISSIONS, required_permission

ROOT = Path(__file__).resolve().parents[2]
UTC = timezone.utc


def raises(exc, fn, *a, **k):
    try:
        fn(*a, **k)
    except exc:
        return True
    raise AssertionError(f"expected {exc.__name__}")


def run(coro):
    return asyncio.run(coro)


# ================================================================ audiences and announcement text
def test_segment_parsing():
    assert segments.parse_segment("all").key == "all" and segments.parse_segment(" PRO ").kind == "pro"
    assert segments.parse_segment("level:3").level == 3 and segments.parse_segment("l5").key == "level:5"
    for bad in ("", "6", "level:0", "everyone", "level:x", None):
        raises(ValidationFailure, segments.parse_segment, bad)


def test_announcement_text_limits_and_escaping():
    assert segments.validate_text("  Hello learners  ", 100) == "Hello learners"
    raises(ValidationFailure, segments.validate_text, "  ", 100)
    raises(ValidationFailure, segments.validate_text, "x" * 101, 100)
    html = segments.announcement_html("<b>Free</b> & <script>")
    assert "&lt;b&gt;Free&lt;/b&gt; &amp; &lt;script&gt;" in html and "<script>" not in html     # admin text is never trusted as HTML
    assert len(segments.announcement_html("x" * 1500)) < 4096                                      # one Telegram message


# ================================================================ confirmation cards and flows (KV)
def test_confirmation_is_one_time_and_bound_to_the_admin():
    async def go():
        kv = InMemoryKV()
        t = await confirm.create_confirmation(kv, 111, "suspend", {"tg": 5})
        assert callback_fits(f"cf:y:{t}")
        assert await confirm.take_confirmation(kv, 222, t) is None            # another admin cannot use it
        assert await confirm.take_confirmation(kv, 111, t) == ("suspend", {"tg": 5})
        assert await confirm.take_confirmation(kv, 111, t) is None            # a second tap does nothing
        t2 = await confirm.create_confirmation(kv, 111, "grant", {})
        await confirm.drop_confirmation(kv, 111, t2)
        assert await confirm.take_confirmation(kv, 111, t2) is None            # cancelled
    run(go())


def test_confirmation_expires():
    now = [0.0]

    async def go():
        kv = InMemoryKV(clock=lambda: now[0])
        t = await confirm.create_confirmation(kv, 1, "set", {"k": 1}, ttl=300)
        now[0] = 301.0
        assert await confirm.take_confirmation(kv, 1, t) is None
    run(go())


def test_flow_state_roundtrip_and_clear():
    async def go():
        kv = InMemoryKV()
        assert await confirm.get_flow(kv, 1) is None
        await confirm.start_flow(kv, 1, "reason", {"for": "suspend", "tg": 9})
        assert await confirm.get_flow(kv, 1) == ("reason", {"for": "suspend", "tg": 9})
        assert await confirm.get_flow(kv, 2) is None                           # per admin
        await confirm.clear_flow(kv, 1)
        assert await confirm.get_flow(kv, 1) is None
    run(go())


# ================================================================ command parsing
def test_verify_parsing():
    today = date(2026, 11, 3)
    assert commands.parse_verify("/verify ml-2026-000001 ft26-307abc ₦500", today) == ("ML-2026-000001", "FT26-307ABC", 50000, today)
    assert commands.parse_verify("/verify ML-2026-000001 FT26307ABC 1,250.50 2026-11-01", today)[2:] == (125050, date(2026, 11, 1))
    for bad in ("/verify", "/verify ML-2026-000001 AB1 500", "/verify ML-1-1 FT26307ABC 500", "/verify ML-2026-000001 FT26307ABC abc",
                "/verify ML-2026-000001 FT26307ABC 500 yesterday", "/verify ML-2026-000001 FT26307ABC 500 2026-01-01 extra"):
        raises(ValidationFailure, commands.parse_verify, bad, today)


def test_setting_parsing_is_typed():
    assert commands.parse_setting_value("bool", "ON") is True and commands.parse_setting_value("bool", "off") is False
    assert commands.parse_setting_value("int", " 7 ") == 7 and commands.parse_setting_value("float", "0.25") == 0.25
    for t, v in (("int", "x"), ("bool", "maybe"), ("json", "{}")):
        raises(ValidationFailure, commands.parse_setting_value, t, v)
    assert commands.parse_set("/set quiz_length 8") == ("quiz_length", "8")
    raises(ValidationFailure, commands.parse_set, "/set quiz_length")


def test_logs_and_months_parsing():
    assert commands.parse_logs_args("/logs") == ("audit", None) and commands.parse_logs_args("/logs system") == ("system", None)
    assert commands.parse_logs_args("/logs payment") == ("audit", "payment") and commands.parse_logs_args("/logs audit user")[1] == "user"
    assert commands.parse_months("12") == 12
    for bad in ("0", "25", "x", ""):
        raises(ValidationFailure, commands.parse_months, bad)


# ================================================================ who may do what (the admin bot's front door)
def test_unknown_commands_and_buttons_need_the_super_admin():
    assert required_permission("/rm-everything", None) == "admin.manage" and required_permission(None, "zz:1:2") == "admin.manage"
    assert required_permission("/stats", None) == "analytics.read" and required_permission("/stats@MayBot", None) == "analytics.read"
    assert required_permission("/broadcast", None) == "notifications.send" and required_permission("/logs", None) == "audit.read"
    assert required_permission("/verify x", None) == "payments.verify" and required_permission("/set a b", None) == "settings.write"
    assert required_permission("/errors", None) == "incidents.read"                # was blocked for non-content roles before N6


def test_button_permissions_are_per_action():
    u = str(uuid.uuid4())
    assert required_permission(None, "us:v:5") == "users.read" and required_permission(None, "us:s:5") == "users.manage"
    assert required_permission(None, "us:g:5") == "users.manage" and required_permission(None, "us:m:5:3") == "users.manage"
    assert required_permission(None, f"ci:i:{u}") == "codes.issue" and required_permission(None, f"pv:h:{u}") == "payments.verify"
    assert required_permission(None, f"in:o:{u}") == "incidents.read" and required_permission(None, f"in:s:{u}:resolved") == "incidents.manage"
    assert required_permission(None, "sy:m") == "settings.write" and required_permission(None, "bc:a:all") == "notifications.send"
    assert required_permission(None, "cf:y:abc") == "" and required_permission("just some text", None) == ""


def test_every_command_in_the_table_names_a_real_permission():
    from app.administration.permissions import PERMISSIONS
    for cmd, perm in COMMAND_PERMISSIONS.items():
        assert perm == "" or perm in PERMISSIONS, (cmd, perm)


def test_every_callback_fits_telegrams_64_bytes():
    u = str(uuid.uuid4())
    for data in (f"ci:i:{u}", f"pv:h:{u}", f"pc:c:{u}", f"bx:c:{u}", f"in:o:{u}", f"in:s:{u}:investigating", "cf:y:" + "x" * 11,
                 "us:m:123456789012:12", "bc:a:level:5", f"lk:r:{u}"):
        assert callback_fits(data), data


def test_super_admin_must_match_the_configured_id():
    assert super_admin_allowed(SUPER_ADMIN_ROLE, 42, 42)
    assert not super_admin_allowed(SUPER_ADMIN_ROLE, 41, 42)                       # an old owner row after the ID was rotated
    assert not super_admin_allowed(SUPER_ADMIN_ROLE, 42, None)                     # unset config: fail closed
    assert super_admin_allowed("finance_verifier", 41, 42)                         # other roles are not tied to the setting


def test_default_roles_keep_separation_of_duties():
    for name, perms in DEFAULT_ROLES.items():
        if name != SUPER_ADMIN_ROLE:
            assert not ({"payments.verify", "codes.issue"} <= set(perms)), name


def test_denied_strangers_are_logged_but_throttled():
    async def go():
        kv = InMemoryKV()
        wrote = [await security.note_denied(kv, 999, "message") for _ in range(120)]
        assert wrote[0] and sum(wrote) == 3                                        # 1st, 50th and 100th attempt only
        assert await security.note_denied(kv, 1000, "callback")                    # a different stranger is logged separately
    run(go())


def test_strangers_get_no_reply_in_the_one_bot_access_layer():
    """One bot: a learner who types an admin command is logged (throttled) and falls through to the learner fallback, exactly as for any unknown command."""
    mw = (ROOT / "bots/student_bot/middleware.py").read_text()
    stranger = mw.split("elif access.is_admin_command_text(text)")[1].split("svc = StudentServices")[0]
    assert "note_probe" in stranger and "send_text" not in stranger and "answer(" not in stranger
    access = (ROOT / "bots/student_bot/admin_access.py").read_text()
    assert "load_actor(s, user.id, owner_id, enforce_config=True)" in access            # the owner ID is checked on every update
    perm = access.split("class AdminPermissionMiddleware")[1]
    assert "actor.can(need)" in perm and "NOT_PERMITTED" in perm                         # a real admin without the permission gets a refusal


# ================================================================ incidents: severity, alert text, Telegram views
def test_severity_escalates_from_impact_and_never_downgrades():
    kw = dict(users_threshold=5, occurrences_threshold=20)
    assert escalate("medium", affected_users=4, occurrences=19, **kw) == "medium"
    assert escalate("medium", affected_users=5, occurrences=1, **kw) == "critical"
    assert escalate("low", affected_users=0, occurrences=20, **kw) == "critical"
    assert escalate("critical", affected_users=0, occurrences=0, **kw) == "critical"
    assert escalate("high", affected_users=100, occurrences=100, users_threshold=0, occurrences_threshold=0) == "high"   # 0 = off


def test_alert_only_for_critical_once_per_cooldown():
    now = datetime(2026, 11, 3, 12, tzinfo=UTC)
    assert not should_alert("high", None, now, 60) and not should_alert("medium", None, now, 60)
    assert should_alert("critical", None, now, 60)
    assert not should_alert("critical", now - timedelta(minutes=59), now, 60)
    assert should_alert("critical", now - timedelta(minutes=60), now, 60)


NASTY = ('KeyError: boom in /srv/learnol/backend/app/payments/service.py line 9 token=abc123 api_key: AIza' + "x" * 30 +
         ' SELECT * FROM users WHERE telegram_id = 5; Traceback (most recent call last): File "/x/y.py", line 3, in f')


def test_alert_text_has_no_stack_trace_path_sql_or_secret():
    title, body = alert_text.format_alert(incident_id=uuid.uuid4(), severity="critical", title=NASTY, affected_users=7, service="bot",
                                          occurred_at=datetime(2026, 11, 3, 6, 10, tzinfo=UTC), status="open", occurrences=12)
    text = title + "\n" + body
    for forbidden in ("Traceback", "/srv", "service.py", "SELECT", "FROM users", "abc123", "AIza", ".py"):
        assert forbidden not in text, forbidden
    for required in ("INC-", "CRITICAL", "Affected learners: 7", "Service: bot", "Status: open", "WAT", "Seen: 12"):
        assert required in text, required
    assert len(title) < 200 and "\n" not in title


def test_alert_reference_is_stable_and_short():
    i = uuid.UUID("1a2b3c4d-0000-4000-8000-000000000000")
    assert alert_text.alert_reference(i) == "INC-1A2B3C4D" == fmt.incident_ref(str(i))


def _incident(**kw):
    base = dict(incident_id="1b9d2f0a-7c5e-4a31-9e8d-2f0b7a3c5d1e", severity="critical", status="open", service="bot", category="handler", title=NASTY,
                occurrences=30, affected_users=9, first_affected=(11, 22, 33, 44, 55, 66), first_seen_at=datetime(2026, 11, 3, 5, tzinfo=UTC),
                last_seen_at=datetime(2026, 11, 3, 6, tzinfo=UTC), activities=("quiz: answering <b>q3</b>",))
    base.update(kw)
    return fmt.IncidentRow(**base)


def test_incident_views_show_counts_and_first_ids_but_no_technical_details():
    row = _incident()
    line, detail = fmt.incident_line(row), fmt.incident_detail_text(row)
    assert "9 learner(s) affected" in line and "11, 22, 33" in line and "44" not in line          # first few only
    assert "11, 22, 33, 44, 55" in detail and "66" not in detail
    for text in (line, detail, fmt.incident_list_text([row])):
        for forbidden in ("Traceback", "/srv", "SELECT", "abc123", "<pre>", ".py"):
            assert forbidden not in text, forbidden
    assert "&lt;b&gt;q3&lt;/b&gt;" in detail                                                         # learner activity is escaped
    assert fmt.incident_list_text([]).startswith("No open incidents")


def test_error_detail_hides_the_traceback_unless_allowed():
    row = fmt.ErrorRow(event_id="e" * 36, incident_id="i" * 36, occurred_at=datetime(2026, 11, 3, 6, tzinfo=UTC), severity="medium",
                       service="bot", issue="x", exception_type="ValueError", activity="quiz", telegram_id=5, user_message="Try again",
                       correlation_id="cid", traceback="Traceback SECRET-FRAME")
    assert "SECRET-FRAME" not in fmt.detail_text(row, show_traceback=False)
    assert "SECRET-FRAME" in fmt.detail_text(row, show_traceback=True)


# ================================================================ admin-bot messages
def test_stats_text_covers_the_plan_items():
    s = SimpleNamespace(learners=1234, new_7d=56, active_today=12, active_7d=480, suspended=2, unreachable=31, pro=40, free=1194,
                        revenue_month_kobo=2_000_000, revenue_total_kobo=12_000_000, payments_awaiting_check=3, payments_awaiting_code=2,
                        words_pending_approval=12, words_published=1050, words_delivered_today=600, words_delivered_total=40000,
                        quizzes_today=130, quizzes_7d=800, answers_7d=100, correct_7d=78, open_incidents=4, critical_incidents=1,
                        accuracy_7d=0.78)
    t = ot.stats_text(s)
    for needle in ("1,234", "Pro: 40", "Free: 1,194", "₦20,000 this month", "₦120,000", "12,", "pending approval", "600 today", "accuracy 78%", "4 open (1 critical)"):
        assert needle in t or needle.rstrip(",") in t, needle


def test_learner_card_and_lists_escape_names():
    hit = SimpleNamespace(telegram_id=5, username="<b>x</b>", status="suspended")
    assert "&lt;b&gt;x&lt;/b&gt;" in ot.learner_list([hit], "Matches") and "suspended" in ot.learner_list([hit], "Matches")
    card = SimpleNamespace(telegram_id=5, username="a&b", status="active", reachable=False, joined_at=datetime(2026, 1, 2, tzinfo=UTC), level=3,
                           level_provisional=True, level_changes=1, words_learned=10, words_mastered=2, quizzes_done=4, streak=3,
                           longest_streak=5, last_active=None, pro_until=datetime(2027, 2, 2, 13, 35, tzinfo=UTC), open_request="ML-2026-000001 (pending)",
                           locked=True, recent_events=("2026-11-01 granted",))
    t = ot.learner_card(card)
    assert "a&amp;b" in t and "Level 3 (provisional)" in t and "2 Feb 2027, 14:35" in t and "blocked the bot" in t and "Locked" in t


def test_code_message_is_the_only_place_a_code_appears_and_says_so():
    msg = ot.code_message("ML-2026-000001", 5, "OL7K-3M9Q-X", datetime(2026, 11, 5, 12, tzinfo=UTC), False, 15)
    assert "OL7K-3M9Q-X" in msg and "NOT stored" in msg and "15 minutes" in msg
    assert "reissue" in ot.code_message("R", 5, "C", datetime(2026, 11, 5, tzinfo=UTC), True, 15).lower()
    assert "REVOKES" in ot.issue_confirm("ML-2026-000001", 5, "u", True)


def test_broadcast_preview_and_history_text():
    p = ot.broadcast_preview("Pro learners", 1500, "<b>hi</b>")
    assert "1,500 learner(s)" in p and "Pro learners" in p
    a = SimpleNamespace(created_at=datetime(2026, 11, 3, 6, tzinfo=UTC), segment="level:3", status="done", sent_count=90, recipients_total=100,
                        unreachable_count=8, failed_count=2)
    assert "sent 90/100" in ot.broadcast_history([a]) and "unreachable 8" in ot.broadcast_history([a])


def test_log_views_escape_and_truncate():
    row = SimpleNamespace(occurred_at=datetime(2026, 11, 3, tzinfo=UTC), actor="admin:1", action="user.suspend", target="5<")
    assert "&lt;" in ot.audit_lines([row])
    sysrow = SimpleNamespace(logged_at=datetime(2026, 11, 3, tzinfo=UTC), level="WARNING", logger="x", message="y" * 500)
    assert len(ot.system_log_lines([sysrow])) < 400


# ================================================================ schema, wiring and settings (static checks)
def _model_columns(file, class_name):
    tree = ast.parse((ROOT / "backend/app/database/models" / file).read_text())
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            return {t.target.id for t in node.body if isinstance(t, ast.AnnAssign) and isinstance(t.target, ast.Name)
                    and t.target.id != "__table_args__"}
    raise AssertionError(class_name)


def _migration_lists():
    tree = ast.parse((ROOT / "backend/alembic/versions/0006_minimal_administration.py").read_text())
    out = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name) and node.targets[0].id in ("UPGRADE_SQL", "DOWNGRADE_SQL"):
            out[node.targets[0].id] = ast.literal_eval(node.value)
    return out


def _sql_columns(ddl):
    body = ddl[ddl.index("(") + 1: ddl.rindex(")")]
    return {line.split()[0] for line in body.splitlines() if line.strip() and not line.strip().startswith(("CONSTRAINT", "REFERENCES"))
            and line.split()[0].islower()}


def test_migration_0006_matches_the_models():
    lists = _migration_lists()
    ddl = {re.match(r"CREATE TABLE (\w+)", s).group(1): s for s in lists["UPGRADE_SQL"] if s.startswith("CREATE TABLE")}
    assert _sql_columns(ddl["announcements"]) == _model_columns("admin_models.py", "Announcement") | {"id", "created_at", "updated_at"}
    assert _sql_columns(ddl["notification_logs"]) == _model_columns("admin_models.py", "NotificationLog") | {"id"}
    assert "ALTER TABLE incidents ADD COLUMN last_alerted_at" in " ".join(lists["UPGRADE_SQL"])
    assert "last_alerted_at" in _model_columns("core_models.py", "Incident")
    assert "DROP TABLE announcements" in lists["DOWNGRADE_SQL"] and lists["DOWNGRADE_SQL"].index("DROP TABLE notification_logs") < lists["DOWNGRADE_SQL"].index("DROP TABLE announcements")
    src = (ROOT / "backend/alembic/versions/0006_minimal_administration.py").read_text()
    assert 'revision = "0006"' in src and 'down_revision = "0005"' in src


def test_new_settings_exist_with_safe_defaults():
    src = (ROOT / "backend/app/core/settings_service.py").read_text()
    for key in ("broadcast_batch_size", "broadcast_max_chars", "incident_alert_cooldown_minutes", "incident_critical_affected_users",
                "incident_critical_occurrences", "incident_critical_window_minutes", "incident_telegram_show_traceback", "admin_code_message_ttl_minutes"):
        assert f'"{key}"' in src, key
    assert '"incident_telegram_show_traceback": ("bool", False' in src


def test_schedules_and_tasks_are_registered():
    from app.core.scheduler import SCHEDULES
    names = {s.task_name for s in SCHEDULES}
    assert {"broadcast.reap_stuck", "admin.push_notifications"} <= names
    tasks = (ROOT / "backend/app/administration/tasks.py").read_text()
    for t in ('@task("broadcast.run")', '@task("broadcast.reap_stuck")', '@task("admin.delete_message")'):
        assert t in tasks
    assert "import app.administration.tasks" in (ROOT / "backend/app/tasks/system_tasks.py").read_text()


def test_there_is_one_webhook_route_and_no_admin_bot():
    src = (ROOT / "backend/app/api/routes/telegram.py").read_text()
    assert '"/student/webhook"' in src and "telegram_student_webhook_secret" in src
    assert "/admin/webhook" not in src and "telegram_admin_webhook_secret" not in src and "process_admin_update" not in src
    assert not (ROOT / "bots/admin_bot/dispatcher.py").exists() and not (ROOT / "bots/admin_bot/middleware.py").exists()


def test_confirmed_actions_cover_every_sensitive_command():
    src = (ROOT / "bots/admin_bot/ops_actions.py").read_text()
    for action in ("verify", "cancel_req", "issue", "suspend", "reactivate", "grant", "broadcast", "broadcast_cancel", "maintenance", "set", "incident_status"):
        assert f'"{action}"' in src, action
    handlers = (ROOT / "bots/admin_bot/ops_handlers.py").read_text()
    flows = (ROOT / "bots/admin_bot/flows.py").read_text()
    assert handlers.count("ask_confirm(") + flows.count("ask_confirm(") >= 10                # each sensitive path asks first
    assert "execute(Ctx(" in handlers and "take_confirmation" in handlers
    assert "await ctx.session.commit()                      # the code must exist in the database BEFORE anyone sees it" in src


def test_no_plaintext_code_is_logged_or_stored_by_the_bot_layer():
    for f in ("ops_actions.py", "ops_handlers.py", "flows.py", "ops_templates.py"):
        src = (ROOT / "bots/admin_bot" / f).read_text()
        for m in re.finditer(r"log\w*\.(info|warning|error|exception)\(.*", src):
            assert "plaintext" not in m.group(0) and "code" not in m.group(0).lower(), (f, m.group(0))
