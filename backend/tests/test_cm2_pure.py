"""Phase 2 tests: group onboarding, welcome-once, preflight, the job gate, disconnect. Stdlib only.
Run: python tests/_mini_runner.py tests.test_cm2_pure   (from backend/, PYTHONPATH=.:..)

The flow runs against an in-memory repo and a fake Telegram, and the job gate runs through the REAL job engine
(app.cm.jobs.run_due). The SQL in group_store.py is covered by tests/test_cm2_db.py (needs Postgres)."""
import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from app.cm import constants as C
from app.cm import group_flow as flow
from app.cm import group_rules as rules
from app.cm import health, jobs
from app.cm import roles
from app.cm import settings_layers as layers
from app.cm.group_flow import GroupInfo
from app.cm.group_rules import GroupRights, MembershipEvent
from tests.test_cm0_pure import Alerts, MemJobStore

UTC = timezone.utc
NOW = datetime(2026, 11, 7, 8, 0, tzinfo=UTC)
G = C.GROUP_ID
ADMIN_ID, STRANGER_ID = 111, 999
OK = GroupRights("administrator", True, True, True)


def run(c):
    return asyncio.run(c)


class TelegramForbiddenError(Exception):
    pass


class TelegramNetworkError(Exception):
    pass


class FakeGw:
    def __init__(self):
        self.sent = []
        self.rights = OK
        self.rights_error = None
        self.send_error = None
        self.webhook = {"url": "https://x/hook", "allowed_updates": ["message", "callback_query", "my_chat_member", "poll_answer"]}

    async def send_text(self, chat_id, text):
        if self.send_error:
            raise self.send_error
        self.sent.append((chat_id, text))
        return 500 + len(self.sent)

    async def group_rights(self, chat_id):
        if self.rights_error:
            raise self.rights_error
        return self.rights

    async def webhook_info(self):
        return self.webhook


class MemRepo:
    def __init__(self):
        self.groups: dict[int, GroupInfo] = {}
        self.cfg = dict(C.DEFAULT_SETTINGS)
        self.admins = {ADMIN_ID}
        self.jobs = MemJobStore()
        self.logs, self.audits = [], []
        self.alerts: dict[tuple, dict] = {}

    def group(self, chat_id):
        return self.groups.get(chat_id)

    def connected_groups(self):
        return [g for g in self.groups.values() if g.status == "active" and g.active]

    def register(self, ev, active, now):
        self.groups[ev.chat_id] = GroupInfo(ev.chat_id, ev.chat_type, ev.title, ev.username, "active", None, active, True, None, False, True, False, "unknown")
        return self.groups[ev.chat_id]

    def _set(self, chat_id, **kw):
        self.groups[chat_id] = replace(self.groups[chat_id], **kw)

    def refresh_identity(self, chat_id, title, username):
        self._set(chat_id, title=title, username=username)

    def set_chat_status(self, chat_id, status):
        self._set(chat_id, status=status)

    def set_state(self, chat_id, *, ready, state, missing, bot_status, now):
        self._set(chat_id, ready=ready, state=state, missing=tuple(missing))

    def set_request_key(self, chat_id, key):
        self._set(chat_id, request_key=key)

    def claim_welcome(self, chat_id, force):
        if self.groups[chat_id].welcome_sent and not force:
            return False
        self._set(chat_id, welcome_sent=True)
        return True

    def release_welcome(self, chat_id):
        self._set(chat_id, welcome_sent=False)

    def is_admin_user(self, telegram_id):
        return telegram_id in self.admins

    def settings(self, chat_id, now):
        return dict(self.cfg)

    def enqueue(self, key, job_kind, payload, chat_id, run_at):
        return self.jobs.enqueue(key, job_kind, payload, chat_id, run_at)[1]

    def log(self, chat_id, event, detail=None):
        self.logs.append((chat_id, event, detail))

    def audit(self, actor, action, target, before, after):
        self.audits.append((actor, action))

    def alert(self, severity, type_, chat_id, message):
        k = (type_, chat_id)
        if k in self.alerts and self.alerts[k]["status"] != "resolved":
            self.alerts[k]["n"] += 1
        else:
            self.alerts[k] = {"severity": severity, "status": "open", "n": 1, "message": message}

    def resolve_alerts(self, types, chat_id, note):
        for t in types:
            a = self.alerts.get((t, chat_id))
            if a and a["status"] != "resolved":
                a["status"] = "resolved"

    def open_alerts(self):
        return sorted(t for (t, _), a in self.alerts.items() if a["status"] != "resolved")

    def events(self):
        return [e for _, e, _ in self.logs]


def join(old="left", new="administrator", by=ADMIN_ID, chat=G, kind="supergroup"):
    return MembershipEvent(chat, kind, "MAY LEARNOL", "maylearnol", old, new, by)


def welcomes(gw):
    return [t for _, t in gw.sent if t.startswith("<b>Welcome")]


# ---------------------------------------------------------------- Done when 1: new group registers and gets exactly one welcome
def test_adding_the_bot_registers_the_group_and_sends_exactly_one_welcome():
    repo, gw = MemRepo(), FakeGw()
    assert run(flow.on_membership(repo, gw, join(), NOW)) == "registered"
    g = repo.group(G)
    assert g.active and g.status == "active" and g.ready and g.state == "ok" and g.welcome_sent
    assert len(welcomes(gw)) == 1
    assert "group.registered" in repo.events() and "group.welcome_sent" in repo.events()
    assert ("tg:111", "cm.group.register") in repo.audits


def test_a_repeated_membership_update_does_not_send_a_second_welcome():
    repo, gw = MemRepo(), FakeGw()
    run(flow.on_membership(repo, gw, join(), NOW))
    run(flow.on_membership(repo, gw, join(), NOW))                             # the same update delivered again
    run(flow.on_membership(repo, gw, join("left", "member"), NOW))             # the bot removed and re-added: still not a second welcome
    run(flow.on_membership(repo, gw, join("administrator", "left"), NOW))
    run(flow.on_membership(repo, gw, join("left", "administrator"), NOW))
    assert len(welcomes(gw)) == 1


def test_the_welcome_states_that_messages_are_analysed():
    assert "analysed" in rules.DEFAULT_WELCOME_HTML
    assert rules.validate_welcome(rules.DEFAULT_WELCOME_HTML)


def test_a_welcome_that_may_have_arrived_is_not_sent_again_but_one_certainly_refused_can_be():
    repo, gw = MemRepo(), FakeGw()
    gw.send_error = TelegramNetworkError("timed out")                          # may have arrived
    run(flow.on_membership(repo, gw, join(), NOW))
    assert repo.group(G).welcome_sent and "group_welcome_unconfirmed" in repo.open_alerts()
    gw.send_error = None
    run(flow.on_membership(repo, gw, join("left", "member"), NOW))
    assert welcomes(gw) == []                                                  # never resent automatically
    repo2, gw2 = MemRepo(), FakeGw()
    gw2.send_error = TelegramForbiddenError("bot was blocked")                 # certainly not sent
    run(flow.on_membership(repo2, gw2, join(), NOW))
    assert not repo2.group(G).welcome_sent and "group_welcome_failed" in repo2.open_alerts()
    gw2.send_error = None
    g = repo2.group(G)
    assert run(flow.send_welcome(repo2, gw2, g, NOW, force=False, actor="system")) == "sent"
    assert "group_welcome_failed" not in repo2.open_alerts()


def test_welcomes_switched_off_send_nothing():
    repo, gw = MemRepo(), FakeGw()
    run(flow.on_membership(repo, gw, join(), NOW))
    repo2, gw2 = MemRepo(), FakeGw()
    run(flow.on_membership(repo2, gw2, join(chat=-1009), NOW))                 # register first with defaults
    g = repo2.group(-1009)
    repo2._set(-1009, welcome_enabled=False, welcome_sent=False)
    assert run(flow.send_welcome(repo2, gw2, repo2.group(-1009), NOW, force=False, actor="system")) == "disabled"
    assert run(flow.send_welcome(repo2, gw2, repo2.group(-1009), NOW, force=True, actor="tg:1")) == "sent"      # an admin may still send it


# ---------------------------------------------------------------- someone who is not an admin adds the bot
def test_a_group_added_by_a_stranger_is_registered_but_switched_off_and_gets_no_welcome():
    repo, gw = MemRepo(), FakeGw()
    run(flow.on_membership(repo, gw, join(by=STRANGER_ID, chat=-1007), NOW))
    g = repo.group(-1007)
    assert g is not None and not g.active and welcomes(gw) == []
    assert "group_awaiting_activation" in repo.open_alerts()
    assert flow.job_gate(repo.group)(jobs.Job(1, "k", "class.start", {}, -1007)) == "group management is switched off for this group"
    repo.cfg["group.activate_any_adder"] = True
    run(flow.on_membership(repo, gw, join(by=STRANGER_ID, chat=-1008), NOW))
    assert repo.group(-1008).active and len(welcomes(gw)) == 1


# ---------------------------------------------------------------- Done when 2: a missing permission raises an alert
def test_a_missing_permission_raises_an_alert_and_asks_the_admins_once():
    repo, gw = MemRepo(), FakeGw()
    gw.rights = GroupRights("administrator", can_restrict_members=False, can_delete_messages=True, can_pin_messages=True)
    run(flow.on_membership(repo, gw, join(), NOW))
    g = repo.group(G)
    assert not g.ready and g.state == "missing_permissions" and g.missing == ("restrict members",)
    assert repo.open_alerts() == ["group_missing_permissions"] and repo.alerts[("group_missing_permissions", G)]["severity"] == "critical"
    asks = [t for _, t in gw.sent if "permission" in t]
    assert len(asks) == 1 and "restrict members" in asks[0]
    for h in range(3):                                                         # three hourly checks: the group is not asked again
        run(flow.preflight(repo, gw, G, NOW + timedelta(hours=h + 1), announce=True))
    assert len([t for _, t in gw.sent if "permission" in t]) == 1
    gw.rights = OK                                                             # an admin grants it
    run(flow.on_membership(repo, gw, join("administrator", "administrator"), NOW))
    g = repo.group(G)
    assert g.ready and repo.open_alerts() == [] and g.request_key is None


def test_a_bot_that_is_only_a_member_is_asked_to_be_made_an_admin():
    repo, gw = MemRepo(), FakeGw()
    gw.rights = GroupRights("member")
    run(flow.on_membership(repo, gw, join("left", "member"), NOW))
    assert repo.group(G).state == "not_admin" and "group_not_admin" in repo.open_alerts()
    assert any("administrator" in t for _, t in gw.sent)


def test_a_problem_that_changes_is_asked_again_and_the_old_alert_is_superseded():
    repo, gw = MemRepo(), FakeGw()
    gw.rights = GroupRights("member")
    run(flow.on_membership(repo, gw, join("left", "member"), NOW))
    gw.rights = GroupRights("administrator", True, False, True)
    run(flow.on_membership(repo, gw, join("member", "administrator"), NOW))
    assert repo.open_alerts() == ["group_missing_permissions"]
    assert len([t for _, t in gw.sent if "permission" in t]) == 2


def test_with_the_lock_switched_off_restrict_members_is_not_required():
    assert rules.evaluate(GroupRights("administrator", False, True, True), restriction_enabled=False).ready
    assert not rules.evaluate(GroupRights("administrator", False, True, True), restriction_enabled=True).ready


def test_telegram_unreachable_leaves_the_gate_as_it_was():
    repo, gw = MemRepo(), FakeGw()
    run(flow.on_membership(repo, gw, join(), NOW))
    gw.rights_error = TelegramNetworkError("down")
    assert run(flow.preflight(repo, gw, G, NOW, announce=True)) is None
    assert repo.group(G).ready and "group_check_failed" in repo.open_alerts()
    gw.rights_error = None
    run(flow.preflight(repo, gw, G, NOW, announce=True))
    assert "group_check_failed" not in repo.open_alerts()


# ---------------------------------------------------------------- removal and loss of admin rights stop automation
def test_removal_raises_an_alert_and_closes_the_gate_until_the_preflight_passes():
    repo, gw = MemRepo(), FakeGw()
    run(flow.on_membership(repo, gw, join(), NOW))
    run(flow.on_membership(repo, gw, join("administrator", "kicked", by=STRANGER_ID), NOW))
    g = repo.group(G)
    assert g.status == "removed" and not g.ready and "group_removed" in repo.open_alerts()
    assert flow.job_gate(repo.group)(jobs.Job(1, "k", "class.start", {}, G)) == "the bot is no longer in the group"
    assert "group.removed" in repo.events()
    run(flow.on_membership(repo, gw, join("kicked", "administrator"), NOW))   # added back
    g = repo.group(G)
    assert g.status == "active" and g.ready and repo.open_alerts() == []
    assert flow.job_gate(repo.group)(jobs.Job(1, "k", "class.start", {}, G)) is None


def test_losing_admin_rights_closes_the_gate():
    repo, gw = MemRepo(), FakeGw()
    run(flow.on_membership(repo, gw, join(), NOW))
    gw.rights = GroupRights("member")
    run(flow.on_membership(repo, gw, join("administrator", "member"), NOW))
    assert not repo.group(G).ready
    assert flow.job_gate(repo.group)(jobs.Job(1, "k", "class.start", {}, G)) is not None


def test_a_removal_the_update_missed_is_found_by_the_hourly_check():
    repo, gw = MemRepo(), FakeGw()
    run(flow.on_membership(repo, gw, join(), NOW))
    gw.rights = GroupRights("kicked", detail="bot was kicked")
    run(flow.preflight(repo, gw, G, NOW + timedelta(hours=1), announce=True))
    assert repo.group(G).status == "removed" and "group_removed" in repo.open_alerts()


def test_a_removal_of_an_unknown_group_and_a_private_chat_are_ignored():
    repo, gw = MemRepo(), FakeGw()
    assert run(flow.on_membership(repo, gw, join("administrator", "left", chat=-1055), NOW)) == "ignored"
    assert run(flow.on_membership(repo, gw, join(chat=555, kind="private"), NOW)) == "ignored"
    assert repo.groups == {} and gw.sent == []


# ---------------------------------------------------------------- the webhook must deliver membership updates
def test_a_webhook_registered_before_phase_2_raises_a_critical_alert_with_the_fix():
    repo, gw = MemRepo(), FakeGw()
    gw.webhook = {"url": "https://x/hook", "allowed_updates": ["message", "callback_query"]}
    run(flow.on_membership(repo, gw, join(), NOW))
    assert "webhook_missing_updates" in repo.open_alerts()
    assert repo.alerts[("webhook_missing_updates", None)]["severity"] == "critical"
    assert "set_webhook" in repo.alerts[("webhook_missing_updates", None)]["message"]
    gw.webhook = {"url": "https://x/hook", "allowed_updates": ["message", "callback_query", "my_chat_member", "poll_answer"]}
    run(flow.preflight(repo, gw, G, NOW, announce=False))
    assert "webhook_missing_updates" not in repo.open_alerts()
    assert rules.missing_updates([]) == [] and rules.missing_updates(None) == []      # Telegram's default set includes both


def test_the_student_bot_asks_telegram_for_membership_updates():
    from pathlib import Path
    src = (Path(__file__).resolve().parent.parent.parent / "bots/student_bot/dispatcher.py").read_text()
    assert '"my_chat_member"' in src.split("ALLOWED_UPDATES =")[1].split("\n")[0]
    assert "group_router" in src


# ---------------------------------------------------------------- the hourly planner
def test_the_planner_queues_one_preflight_per_group_per_hour_and_only_for_connected_groups():
    repo, gw = MemRepo(), FakeGw()
    run(flow.on_membership(repo, gw, join(), NOW))
    run(flow.on_membership(repo, gw, join(by=STRANGER_ID, chat=-1007), NOW))     # switched off: not checked every hour
    assert flow.plan(repo, NOW) == {"queued": 1}
    assert flow.plan(repo, NOW + timedelta(minutes=1)) == {"queued": 0}
    assert flow.plan(repo, NOW + timedelta(hours=1)) == {"queued": 1}
    assert f"{G}:2026-11-07:group.check.08" in repo.jobs.jobs


# ---------------------------------------------------------------- Done when 4: the job gate stops a group's jobs
def _drive(repo, gw, now):
    al = Alerts()
    handlers = {**flow.make_handlers(lambda: _Ctx(repo), gw, lambda: now), "class.start": _boom_if_run}
    return run(jobs.run_due(repo.jobs, al, now, handlers=handlers, gate=flow.job_gate(repo.group))), al


class _Ctx:
    def __init__(self, repo):
        self.repo = repo

    def __enter__(self):
        return self.repo

    def __exit__(self, *a):
        return False


RAN = []


async def _boom_if_run(job):
    RAN.append(job.idempotency_key)


def test_a_job_for_a_group_that_is_not_ready_is_cancelled_not_failed_and_the_preflight_still_runs():
    repo, gw = MemRepo(), FakeGw()
    gw.rights = GroupRights("member")
    run(flow.on_membership(repo, gw, join("left", "member"), NOW))
    repo.enqueue(f"{G}:2026-11-07:class.start", "class.start", {}, G, NOW)
    repo.enqueue(f"{G}:2026-11-07:group.check.08", flow.KIND_PREFLIGHT, {}, G, NOW)
    RAN.clear()
    counts, al = _drive(repo, gw, NOW)
    assert RAN == [] and counts["cancelled"] == 1 and counts["done"] == 1 and al.items == []
    j = repo.jobs.jobs[f"{G}:2026-11-07:class.start"]
    assert j.status == "cancelled" and "preflight has not passed" in j.last_error


def test_a_job_for_a_ready_group_runs_normally():
    repo, gw = MemRepo(), FakeGw()
    run(flow.on_membership(repo, gw, join(), NOW))
    repo.enqueue(f"{G}:2026-11-07:class.start", "class.start", {}, G, NOW)
    RAN.clear()
    counts, _ = _drive(repo, gw, NOW)
    assert RAN == [f"{G}:2026-11-07:class.start"] and "cancelled" not in counts


def test_channel_jobs_and_jobs_without_a_chat_are_not_touched_by_the_group_gate():
    repo = MemRepo()
    gate = flow.job_gate(repo.group)
    assert gate(jobs.Job(1, "k", "channel.start", {}, C.CHANNEL_ID)) is None
    assert gate(jobs.Job(2, "k", "x", {}, None)) is None


def test_the_gate_reasons():
    ok = rules.automation_gate("supergroup", "active", True, True)
    assert ok is None
    assert "disconnected" in rules.automation_gate("supergroup", "disconnected", True, True)
    assert "no longer" in rules.automation_gate("supergroup", "removed", True, True)
    assert "switched off" in rules.automation_gate("supergroup", "active", False, True)
    assert "preflight" in rules.automation_gate("supergroup", "active", True, False)
    assert rules.automation_gate("channel", "removed", False, False) is None


# ---------------------------------------------------------------- welcome and request text rules
def test_welcome_validation():
    good = "<b>Hello</b>\nMessages here are analysed to improve the lessons & more."
    for bad, why in [("", "empty"), ("Hello everyone", "analysed"), ("Analysed. <b>x", "never closed"), ("Analysed. <a href='x'>x</a>", "not allowed"),
                     ("Analysed. a < b", "&lt;"), ("Analysed </i>", "no matching"), ("analysed " + "x" * 4000, "limit")]:
        try:
            rules.validate_welcome(bad)
        except ValueError as exc:
            assert why in str(exc), (bad, str(exc))
        else:
            raise AssertionError(f"accepted: {bad!r}")
    try:
        rules.validate_welcome(good)
    except ValueError as exc:
        assert "&amp;" in str(exc)                 # a bare & breaks Telegram's HTML
    assert rules.validate_welcome(good.replace("&", "&amp;")).startswith("<b>Hello")
    assert rules.validate_welcome("Messages are analysed to improve lessons, as we analyse them.")


def test_the_request_text_names_what_is_missing_in_british_english():
    t = rules.permission_request_text("missing_permissions", ("delete messages", "pin messages"))
    assert "delete messages and pin messages" in t and "@maylearnolbot" in t
    assert "make @maylearnolbot an administrator" in rules.permission_request_text("not_admin", ("restrict members",))


# ---------------------------------------------------------------- Done when 3: per-group schedule changes take effect
def test_a_per_group_schedule_row_changes_that_group_only():
    now = NOW
    rows = [layers.SettingRow(str(G), "schedule.group.class_start", "08:30")]
    assert layers.resolve("schedule.group.class_start", G, rows, now) == "08:30"
    assert layers.resolve("schedule.group.class_start", -1007, rows, now) == "07:00"           # another group keeps the default
    over = rows + [layers.SettingRow(str(G), "schedule.group.class_start", "09:00", is_override=True)]
    assert layers.resolve("schedule.group.class_start", G, over, now) == "09:00"                # an admin override wins
    thr = [layers.SettingRow(str(G), "mastery_threshold", 70)]
    assert layers.resolve("mastery_threshold", G, thr, now) == 70 and layers.resolve("mastery_threshold", -1007, thr, now) == 60


def test_the_daily_order_review_reminder_class_is_enforced():
    cfg = dict(C.DEFAULT_SETTINGS)
    assert rules.schedule_problems(cfg) == []
    assert rules.schedule_problems({**cfg, "schedule.group.class_start": "06:30"})              # start before the 06:45 reminder
    assert rules.schedule_problems({**cfg, "schedule.group.review": "06:50"})                   # review after the reminder
    assert rules.schedule_problems({**cfg, "schedule.group.class_reminder": ""}) == []          # an off time is skipped


def test_group_setting_keys_are_all_valid_settings():
    for key, label in rules.GROUP_SETTING_KEYS:
        assert key in layers.VALIDATORS and key in C.DEFAULT_SETTINGS and label


# ---------------------------------------------------------------- static guards (no database, no framework)
import re
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent


def test_pure_phase_2_modules_import_no_framework():
    for name in ("group_rules", "group_flow"):
        src = (BACKEND / f"app/cm/{name}.py").read_text()
        assert not re.search(r"^\s*(?:from|import) (?:sqlalchemy|aiogram|fastapi)", src, re.M), name


def test_group_templates_have_no_inline_styles_or_scripts_and_every_form_has_csrf():
    tdir = BACKEND / "app/admin_web/templates"
    for t in (tdir / "cm_groups.html", tdir / "cm_group.html"):
        s = t.read_text()
        assert "style=" not in s and "<script" not in s, t.name
        forms = re.findall(r"<form[^>]*method=\"post\".*?</form>", s, re.S)
        assert forms or t.name == "cm_groups.html"          # the list page only links; the group page holds the forms
        for form in forms:
            assert 'name="csrf"' in form, t.name


def test_group_routes_are_csrf_protected_and_pages_check_the_view_right():
    src = (BACKEND / "app/admin_web/cm_groups_router.py").read_text()
    found = re.findall(r"@router\.post\(.*?\)\ndef (\w+)\((.*?)\):", src, re.S)
    assert len(found) >= 11
    for name, args in found:
        assert "csrf_protect" in args, name
    for name in ("groups_page", "group_page"):
        assert "_need(" in src.split(f"def {name}(")[1].split("@router")[0], name


def test_every_group_operation_checks_the_role_and_writes_an_audit_entry():
    src = (BACKEND / "app/cm/group_store.py").read_text()
    for fn in ("set_active", "disconnect", "reconnect", "set_welcome_enabled", "set_welcome_text", "send_welcome_now", "set_restriction"):
        body = src.split(f"def {fn}(")[1].split("\ndef ")[0]
        assert "_need(" in body, fn
        assert "audit(" in body, fn
    assert "queue_check" in src and "_need(role" in src.split("def queue_check(")[1].split("\ndef ")[0]
    for fn in ("set_group_setting", "clear_group_setting"):           # role + audit come from store.set_setting / clear_setting
        assert "store.set_setting(" in src or "store.clear_setting(" in src


def test_disconnect_cancels_waiting_jobs_and_refuses_while_locked():
    body = (BACKEND / "app/cm/group_store.py").read_text().split("def disconnect(")[1].split("\ndef ")[0]
    assert 'status="cancelled"' in body and '("pending", "retry")' in body
    assert "CmPermissionBackup" in body and "Unlock it first" in body


def test_migration_0009_matches_the_model_and_chains_from_0008():
    mig = (BACKEND / "alembic/versions/0009_group_onboarding.py").read_text()
    model = (BACKEND / "app/database/models/cm_group_models.py").read_text()
    assert 'revision = "0009"' in mig and 'down_revision = "0008"' in mig
    cols_sql = set(re.findall(r"^\s{8}(\w+) [A-Z]", mig.split("CREATE TABLE cm_group_settings")[1].split("CONSTRAINT")[0], re.M))
    cols_model = set(re.findall(r"^    (\w+): Mapped", model, re.M))
    assert cols_sql == cols_model, (cols_sql ^ cols_model)
    assert "REFERENCES cm_chats (chat_id) ON DELETE CASCADE" in mig


def test_roles_and_health_for_groups():
    assert roles.can("Owner", "group.manage") and roles.can("Moderator", "group.manage") and not roles.can("Editor", "group.manage")
    assert roles.can("Editor", "content.manage") and roles.can("Editor", "schedule.manage")        # an Editor edits the welcome text and schedules
    base = dict(chats_total=2, chats_without_timezone=0, chats_not_active=0, jobs_retrying=0, jobs_dead=0, jobs_stuck=0, alerts_critical=0,
                alerts_warning=0, locked_chats=0, updates_last_hour=3)
    assert health.headline(health.components(base)) == "green"
    for extra, want in (({"groups_total": 1}, "green"), ({"groups_total": 1, "groups_not_ready": 1}, "red"),
                        ({"groups_total": 1, "groups_removed": 1}, "red"), ({"groups_total": 2, "groups_off": 1}, "amber"),
                        ({"groups_total": 1, "groups_unchecked": 1}, "amber"), ({"groups_total": 1, "groups_disconnected": 1}, "green")):
        assert health.headline(health.components({**base, **extra})) == want, extra


def test_the_new_setting_is_validated_and_the_job_engine_still_counts_as_before():
    assert layers.VALIDATORS["group.activate_any_adder"]("on") is True
    assert C.DEFAULT_SETTINGS["group.activate_any_adder"] is False
    repo = MemRepo()
    counts = run(jobs.run_due(repo.jobs, Alerts(), NOW, handlers={}))
    assert counts == {"done": 0, "retry": 0, "dead": 0}                  # no 'cancelled' key unless a job was cancelled
