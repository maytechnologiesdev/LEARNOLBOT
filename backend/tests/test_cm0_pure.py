"""Phase 0 (channel and group foundations) tests that need only the standard library.
Run: python tests/_mini_runner.py tests.test_cm0_pure   (from backend/, with PYTHONPATH=. )
The SQL layer (app/cm/store.py) is covered by tests/test_cm0_db.py, which needs Postgres."""
import ast
import asyncio
import re
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from app.cm import alerts, constants as C, health, jobs, recovery, roles, settings_layers as L, updates
from app.cm.jobs import Job

UTC = timezone.utc
NOW = datetime(2026, 11, 6, 12, 0, tzinfo=UTC)
BACKEND = Path(__file__).resolve().parents[1]


class MemJobStore:
    """Same contract as SqlJobStore, in memory."""
    def __init__(self):
        self.jobs: dict[str, Job] = {}
        self.dead: list[tuple[int, str]] = []
        self._id = 0

    def enqueue(self, key, kind, payload, chat_id, run_at):
        if key in self.jobs:
            return self.jobs[key], False
        self._id += 1
        self.jobs[key] = Job(self._id, key, kind, payload, chat_id, run_at)
        return self.jobs[key], True

    def claim_due(self, now, limit):
        due = sorted((j for j in self.jobs.values() if j.status in ("pending", "retry") and j.run_at <= now), key=lambda j: (j.run_at, j.id))[:limit]
        out = []
        for j in due:
            c = replace(j, status="running", attempts=j.attempts + 1, locked_at=now)
            self.jobs[j.idempotency_key] = c
            out.append(c)
        return out

    def save(self, job):
        self.jobs[job.idempotency_key] = job

    def stuck(self, now, lease):
        return [j for j in self.jobs.values() if j.status == "running" and j.locked_at <= now - lease]

    def add_dead(self, job, reason, now):
        self.dead.append((job.id, reason))


class Alerts:
    def __init__(self):
        self.items = []

    def __call__(self, severity, type_, chat_id, message):
        self.items.append((severity, type_, chat_id, message))


def run(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------- section 0 ids and registration data
def test_section0_ids():
    assert C.CHANNEL_ID == -1003851239703 and C.GROUP_ID == -1003974566041 and C.BOT_ID == 9248047509
    assert (C.CHANNEL_USERNAME, C.GROUP_USERNAME, C.BOT_USERNAME) == ("MAYLEARNOLS", "maylearnol", "maylearnolbot")


def test_default_schedule_matches_section1():
    d = C.DEFAULT_SETTINGS
    assert d["schedule.channel.word_of_day"] == "06:00" and d["schedule.channel.sound_of_day"] == "13:00"
    assert d["schedule.channel.idiom_of_day"] == "20:00" and d["schedule.group.review"] == "05:00"
    assert d["schedule.group.class_reminder"] == "06:45" and d["schedule.group.class_start"] == "07:00"
    assert d["mastery_threshold"] == 60 and d["min_responders"] == 5 and d["max_reteach_loops"] == 3
    assert d["post_part_gap_seconds"] == 120 and d["repetition_days"] == 180 and d["retention_months"] == 12
    assert [b["questions"] for b in d["assignment_table"]] == [5, 7, 10, 12, 15]
    assert d["schedule.group.mock_test_time"] is None            # open item, never guessed


# ---------------------------------------------------------------- settings layers
def test_settings_order_default_global_chat_override():
    g, chat = "global", str(C.GROUP_ID)
    rows = []
    assert L.resolve("mastery_threshold", C.GROUP_ID, rows, NOW) == 60                       # default
    rows.append(L.SettingRow(g, "mastery_threshold", 70))
    assert L.resolve("mastery_threshold", C.GROUP_ID, rows, NOW) == 70                       # global beats default
    rows.append(L.SettingRow(chat, "mastery_threshold", 80))
    assert L.resolve("mastery_threshold", C.GROUP_ID, rows, NOW) == 80                       # chat beats global
    assert L.resolve("mastery_threshold", C.CHANNEL_ID, rows, NOW) == 70                     # other chat unaffected
    rows.append(L.SettingRow(chat, "mastery_threshold", 90, is_override=True))
    assert L.resolve("mastery_threshold", C.GROUP_ID, rows, NOW) == 90                       # override beats chat
    rows.append(L.SettingRow(g, "mastery_threshold", 99, is_override=True))
    assert L.resolve("mastery_threshold", C.GROUP_ID, rows, NOW) == 90                       # chat override beats global override


def test_override_expiry_falls_back():
    rows = [L.SettingRow("global", "paused", True, True, NOW - timedelta(minutes=1))]
    assert L.resolve("paused", None, rows, NOW) is False
    rows = [L.SettingRow("global", "paused", True, True, NOW + timedelta(hours=1))]
    assert L.resolve("paused", None, rows, NOW) is True


def test_schedule_needs_a_valid_timezone():
    assert not L.schedules_active(None) and not L.schedules_active("") and not L.schedules_active("Mars/Base")
    assert L.schedules_active("Africa/Lagos")
    assert L.local_now("Africa/Lagos", datetime(2026, 11, 6, 5, 0, tzinfo=UTC)).hour == 6     # chat-local time


def test_validators():
    v = L.VALIDATORS
    assert v["mastery_threshold"]("65") == 65
    for bad in ("0", "101", "x", ""):
        try:
            v["mastery_threshold"](bad)
        except ValueError:
            continue
        raise AssertionError(f"accepted {bad!r}")
    assert v["schedule.channel.word_of_day"]("07:30") == "07:30"
    for bad in ("7:30", "25:00", "noon"):
        try:
            v["schedule.channel.word_of_day"](bad)
        except ValueError:
            continue
        raise AssertionError(bad)
    table = v["assignment_table"]([{"min_pct": 0, "questions": 15}, {"min_pct": 80, "questions": 5}])
    assert table[0]["min_pct"] == 80                                                          # sorted high to low
    try:
        v["assignment_table"]([{"min_pct": 10, "questions": 5}])
    except ValueError:
        pass
    else:
        raise AssertionError("a table with no band for 0 must be rejected")
    assert set(v) <= set(C.DEFAULT_SETTINGS)                                                  # no validator for an unknown key


# ---------------------------------------------------------------- roles
def test_roles():
    assert all(roles.can(C.OWNER, c) for c in roles.CAPABILITIES)                             # Owner does everything
    assert roles.can(C.EDITOR, "content.manage") and roles.can(C.EDITOR, "schedule.manage")
    assert not roles.can(C.EDITOR, "group.control") and not roles.can(C.EDITOR, "override.apply")
    assert roles.can(C.MODERATOR, "group.control") and roles.can(C.MODERATOR, "override.apply")
    assert not roles.can(C.MODERATOR, "content.manage") and not roles.can(C.MODERATOR, "settings.global.write")
    assert not roles.can(None, "view.overview") and not roles.can("Intern", "view.overview") and not roles.can(C.OWNER, "nope")


# ---------------------------------------------------------------- duplicate updates
def test_update_decision():
    t = NOW
    assert updates.decide(None, None, t) == "new"
    assert updates.decide(t - timedelta(days=1), t - timedelta(days=1), t) == "duplicate"      # finished
    assert updates.decide(t - timedelta(seconds=5), None, t) == "duplicate"                    # being processed right now
    assert updates.decide(t - timedelta(seconds=61), None, t) == "reclaim"                     # the process died mid-way


# ---------------------------------------------------------------- jobs
def test_idempotency_key_and_enqueue_once():
    key = jobs.make_key(C.GROUP_ID, date(2026, 11, 7), "class_start")
    assert key == "-1003974566041:2026-11-07:class_start"
    s = MemJobStore()
    a, created_a = s.enqueue(key, "class.start", {}, C.GROUP_ID, NOW)
    b, created_b = s.enqueue(key, "class.start", {}, C.GROUP_ID, NOW)
    assert created_a and not created_b and a.id == b.id and len(s.jobs) == 1
    try:
        jobs.make_key(1, date(2026, 1, 1), "bad step!")
    except ValueError:
        pass
    else:
        raise AssertionError


def test_failing_job_retries_three_times_then_dead_with_alert():
    s, al, calls = MemJobStore(), Alerts(), []

    async def boom(job):
        calls.append(job.attempts)
        raise RuntimeError("telegram said no")

    key = jobs.make_key(C.CHANNEL_ID, date(2026, 11, 6), "word")
    s.enqueue(key, "post.word", {}, C.CHANNEL_ID, NOW)
    now = NOW
    for _ in range(10):
        run(jobs.run_due(s, al, now, handlers={"post.word": boom}))
        now += timedelta(hours=1)                                                              # past every back-off
    assert calls == [1, 2, 3, 4], calls                                                        # first run + 3 retries, no more
    j = s.jobs[key]
    assert j.status == "dead" and j.attempts == 4 and "telegram said no" in j.last_error
    assert len(s.dead) == 1 and s.dead[0][0] == j.id                                           # moved to dead_jobs once
    assert [(a[0], a[1]) for a in al.items] == [("warning", "job_dead")]                       # alert raised once


def test_retry_waits_for_backoff():
    s, al = MemJobStore(), Alerts()

    async def boom(job):
        raise RuntimeError("x")

    s.enqueue("c:2026-11-06:s", "k", {}, None, NOW)
    run(jobs.run_due(s, al, NOW, handlers={"k": boom}))
    j = s.jobs["c:2026-11-06:s"]
    assert j.status == "retry" and j.run_at == NOW + timedelta(seconds=30)
    assert run(jobs.run_due(s, al, NOW + timedelta(seconds=10), handlers={"k": boom})) == {"done": 0, "retry": 0, "dead": 0}


def test_job_without_handler_is_a_failure_not_a_crash():
    s, al = MemJobStore(), Alerts()
    s.enqueue("c:2026-11-06:s", "mystery", {}, None, NOW)
    assert run(jobs.run_due(s, al, NOW, handlers={}))["retry"] == 1


def test_restart_mid_session_resumes_without_repeating_a_step():
    """A session is a chain of keyed steps. The process dies during step 2; after restart step 1 is NOT run again."""
    s, al, ran = MemJobStore(), Alerts(), []
    day = date(2026, 11, 7)
    steps = ["announce", "teach", "quiz"]
    for i, step in enumerate(steps):
        s.enqueue(jobs.make_key(C.GROUP_ID, day, step), f"class.{step}", {}, C.GROUP_ID, NOW + timedelta(seconds=i))

    async def ok(job):
        ran.append(job.idempotency_key.split(":")[-1])

    handlers = {f"class.{x}": ok for x in steps}
    run(jobs.run_due(s, al, NOW, limit=1, handlers=handlers))                                   # step 1 done
    claimed = s.claim_due(NOW + timedelta(seconds=5), 1)                                        # step 2 claimed ...
    assert claimed[0].idempotency_key.endswith("teach")                                         # ... and the process dies here
    later = NOW + timedelta(minutes=10)
    assert jobs.recover_stuck(s, al, later) == 1                                                # startup recovery
    run(jobs.run_due(s, al, later, handlers=handlers))
    assert ran == ["announce", "teach", "quiz"], ran                                            # in order: the interrupted step goes first
    assert ran.count("announce") == 1                                                           # the finished step never repeats
    assert all(j.status == "done" for j in s.jobs.values())
    # enqueueing the whole day again (a second scheduler tick, or a restart) creates nothing new
    assert not any(s.enqueue(jobs.make_key(C.GROUP_ID, day, x), f"class.{x}", {}, C.GROUP_ID, later)[1] for x in steps)


def test_job_that_keeps_crashing_the_process_still_ends_dead():
    s, al = MemJobStore(), Alerts()
    s.enqueue("c:2026-11-06:s", "k", {}, None, NOW)
    t = NOW
    for _ in range(6):
        s.claim_due(t, 1)
        t += timedelta(hours=1)
        jobs.recover_stuck(s, al, t)
        t += timedelta(hours=1)
    assert s.jobs["c:2026-11-06:s"].status == "dead" and len(s.dead) == 1 and len(al.items) == 1


def test_finished_job_is_never_claimed_again():
    s = MemJobStore()
    s.enqueue("c:2026-11-06:s", "k", {}, None, NOW)
    s.jobs["c:2026-11-06:s"] = replace(s.jobs["c:2026-11-06:s"], status="done")
    assert s.claim_due(NOW + timedelta(days=1), 5) == []


# ---------------------------------------------------------------- alerts
def test_alert_grouping_rules():
    assert alerts.merged_severity("warning", "info") == "warning" and alerts.merged_severity("warning", "critical") == "critical"
    n = alerts.should_notify_owner
    assert n(True, None, "warning", None, NOW) and n(True, None, "critical", None, NOW)
    assert not n(True, None, "info", None, NOW)                                                  # info stays on the dashboard
    assert not n(False, "warning", "warning", NOW - timedelta(minutes=5), NOW)                   # a repeat is grouped silently
    assert n(False, "warning", "critical", NOW - timedelta(minutes=5), NOW)                      # escalation is announced
    assert n(False, "critical", "critical", NOW - timedelta(minutes=61), NOW)                    # a still-failing critical re-pings hourly
    assert not n(False, "critical", "critical", NOW - timedelta(minutes=10), NOW)
    for bad in (("fatal", "t", "m"), ("info", "", "m"), ("info", "t", "")):
        try:
            alerts.validate(*bad)
        except ValueError:
            continue
        raise AssertionError(bad)


# ---------------------------------------------------------------- startup recovery planning
def test_recovery_restores_locked_chat_without_active_session():
    b = lambda i, chat, sess, hrs, rest=None: recovery.Backup(i, chat, sess, {"can_send_messages": True}, NOW - timedelta(hours=hrs), rest)  # noqa: E731
    backups = [b(1, 10, 7, 3), b(2, 11, 8, 2), b(3, 12, 9, 1, rest=NOW), b(4, 13, None, 1)]
    got = recovery.backups_to_restore(backups, active_sessions={8})
    assert [x.id for x in got] == [1, 4]                       # 2: session still active; 3: already restored; 4: no session at all
    assert recovery.backups_to_restore(backups, active_sessions=set())[1].id == 2


def test_second_backup_is_refused_while_one_is_open():
    open_ = [recovery.Backup(1, 10, 1, {}, NOW)]
    assert not recovery.may_save_backup(open_) and recovery.may_save_backup([])


def test_session_provider_registry():
    recovery._SESSION_PROVIDERS.clear()
    recovery.register_session_provider(lambda: {1, 2})
    recovery.register_session_provider(lambda: {2, 3})
    assert recovery.active_session_ids() == {1, 2, 3}
    recovery._SESSION_PROVIDERS.clear()


# ---------------------------------------------------------------- overview health
def test_overview_status():
    base = dict(chats_total=2, chats_without_timezone=0, chats_not_active=0, jobs_retrying=0, jobs_dead=0, jobs_stuck=0,
                alerts_critical=0, alerts_warning=0, locked_chats=0, updates_last_hour=3)
    assert health.headline(health.components(base)) == "green"
    assert health.headline(health.components({**base, "chats_without_timezone": 2})) == "amber"
    assert health.headline(health.components({**base, "jobs_dead": 1})) == "red"
    assert health.headline(health.components({**base, "alerts_critical": 1, "alerts_warning": 4})) == "red"
    assert health.headline(health.components({**base, "chats_total": 0})) == "red"


# ---------------------------------------------------------------- structure: migration, models, wiring, templates
def _tables_in(path):
    return set(re.findall(r"CREATE TABLE (cm_\w+)", Path(path).read_text()))


def test_migration_matches_models_and_chains_from_0006():
    mig = BACKEND / "alembic/versions/0007_channel_management_foundations.py"
    text = mig.read_text()
    assert 'revision = "0007"' in text and 'down_revision = "0006"' in text
    models = (BACKEND / "app/database/models/cm_models.py").read_text()
    in_models = set(re.findall(r'__tablename__ = "(cm_\w+)"', models))
    assert _tables_in(mig) == in_models and len(in_models) == 9
    assert set(re.findall(r"DROP TABLE (cm_\w+)", text)) == in_models                           # the downgrade removes them all
    assert "CREATE UNIQUE INDEX uq_cm_permission_backups_one_open" in text
    assert "UNIQUE (idempotency_key)" in text and "PRIMARY KEY (bot, update_id)" in text
    assert (BACKEND / "alembic/versions/0006_minimal_administration.py").exists()


def test_every_spec_column_exists():
    m = (BACKEND / "app/database/models/cm_models.py").read_text()
    for col in ("chat_id", "type", "username", "title", "status", "timezone", "welcome_sent",       # chats
                "scope", "key", "value", "updated_by", "updated_at",                                 # settings
                "update_id", "received_at",                                                          # updates_seen
                "job_id", "idempotency_key", "run_at", "attempts", "last_error",                     # jobs
                "failed_at", "reason", "rerun_at",                                                   # dead_jobs
                "admin_id", "name", "role",                                                          # admins
                "event", "detail",                                                                   # activity_log
                "severity", "message", "acknowledged_by", "resolved_at", "notes",                    # alerts
                "session_id", "original_permissions", "saved_at", "restored_at"):                    # permission_backups
        assert re.search(rf"\b{col}: Mapped", m), col


def test_wiring():
    hook = (BACKEND / "app/api/routes/telegram.py").read_text()
    assert hook.count("durable_claim") >= 2 and hook.count("durable_complete") >= 2 and hook.count("durable_release") >= 2       # the one webhook route claims, completes and releases
    assert "seed_chats" in (BACKEND / "app/bootstrap.py").read_text()
    assert "run_startup_recovery" in (BACKEND / "app/main.py").read_text()
    assert "app.cm.tasks" in (BACKEND / "app/tasks/system_tasks.py").read_text()
    sched = (BACKEND / "app/core/scheduler.py").read_text()
    assert '"cm.run_due_jobs"' in sched and '"cm.purge_updates"' in sched
    assert "cm_router" in (BACKEND / "app/admin_web/router.py").read_text()
    assert "cm_channel_id: int = -1003851239703" in (BACKEND / "app/core/config.py").read_text()


def test_every_cm_module_parses_and_pure_modules_use_only_stdlib():
    pure = {"constants", "roles", "settings_layers", "updates", "jobs", "alerts", "recovery", "health"}
    stdlib_ok = {"__future__", "re", "dataclasses", "datetime", "typing", "collections", "zoneinfo", "app"}
    for f in (BACKEND / "app/cm").glob("*.py"):
        tree = ast.parse(f.read_text())
        if f.stem in pure:
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.level == 0:
                    assert node.module.split(".")[0] in stdlib_ok, (f.name, node.module)


def test_templates_have_no_inline_styles_and_every_form_has_csrf():
    for t in (BACKEND / "app/admin_web/templates").glob("cm_*.html"):
        s = t.read_text()
        assert "style=" not in s and "<script" not in s, t.name                                    # the site's CSP forbids both
        for form in re.findall(r"<form[^>]*method=\"post\".*?</form>", s, re.S):
            assert 'name="csrf"' in form, t.name


def test_posting_routes_are_csrf_protected_and_role_checked():
    src = (BACKEND / "app/admin_web/cm_router.py").read_text()
    for fn in re.findall(r"@router\.post\(.*?\)\ndef (\w+)\((.*?)\):", src, re.S):
        assert "csrf_protect" in fn[1], fn[0]
    for name in ("overview", "alerts_page", "audit_page", "settings_page"):
        body = src.split(f"def {name}(")[1].split("@router")[0]
        assert "_need(" in body, name


def test_store_checks_roles_before_writing():
    src = (BACKEND / "app/cm/store.py").read_text()
    for fn in ("alert_action", "set_chat_timezone", "set_setting", "clear_setting", "set_admin", "deactivate_admin"):
        body = src.split(f"def {fn}(")[1].split("\ndef ")[0]
        assert "roles.require(" in body, fn
        assert "audit(" in body or fn == "clear_setting", fn                                       # every admin change is audited
