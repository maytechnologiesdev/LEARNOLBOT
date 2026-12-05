"""Phase 9 tests: the Health Centre. Stdlib only. Run: python tests/_mini_runner.py tests.test_cm9_health_pure   (from backend/, PYTHONPATH=.:..)

'Done when': every phase's activities appear in preflight and the upcoming schedule; every failure type raises an alert with the right severity;
a deliberately broken setup (bot demoted, content missing, failing job) shows as a warning before its scheduled time."""
import asyncio
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.cm import activities as A
from app.cm import constants as C
from app.cm import health_rules as HR
from app.cm import health_sweep as HS
from app.cm import schedule_view as SV
from app.cm import jobs
from tests.test_cm0_pure import Alerts, MemJobStore

UTC = timezone.utc
NOW = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
BACKEND = Path(__file__).resolve().parent.parent


def cfg(**o):
    c = dict(C.DEFAULT_SETTINGS)
    c.update({"schedule.group.mock_test_time": "10:00", "exam.first_date": "2026-12-05", "exam.replaces_mock": False})
    c.update(o)
    return c


def chats(**kw):
    channel = SV.ChatFacts(C.CHANNEL_ID, "MAY LEARNOL", "channel", "Africa/Lagos", cfg(), runway={"runway_word": 20, "runway_idiom": 20, "runway_sound": 20})
    group = SV.ChatFacts(C.GROUP_ID, "MAY LEARNOL group", "group", "Africa/Lagos", cfg(), runway={"classes_runway": 20})
    return [channel, SV.replace_facts(group, **kw) if kw else group]


# ================================================================ every activity is in the preflight and the schedule
def test_every_activity_has_a_preflight_of_its_own_or_is_covered_by_one_that_does():
    own = {a.preflight for a in A.ACTIVITIES if a.preflight}
    for a in A.ACTIVITIES:
        assert a.preflight or a.covered_by in own, f"{a.key} appears in no preflight"
    assert len({a.key for a in A.ACTIVITIES}) == len(A.ACTIVITIES)
    assert {a.phase for a in A.ACTIVITIES} >= {1, 4, 5, 6, 7, 8}


def test_the_preflight_kinds_the_code_records_are_all_in_the_list():
    src = "\n".join((BACKEND / "app/cm" / f).read_text() for f in ("channel_flow.py", "class_flow.py", "sound_flow.py", "test_flow.py", "report_flow.py"))
    recorded = set(re.findall(r'record_preflight\([^,]+,\s*"(\w+)"', src)) | {"sound_lesson", "mock", "exam", "word", "idiom", "sound"}
    assert {"class", "report"} <= recorded
    assert recorded <= {a.preflight for a in A.ACTIVITIES if a.preflight}, recorded - {a.preflight for a in A.ACTIVITIES}


def test_every_job_kind_the_worker_handles_belongs_to_a_listed_activity():
    from app.cm import (assign_flow, channel_flow, class_flow, group_flow, report_flow, retention_flow, session_flow, sound_flow, test_flow)
    kinds = set()
    for mod in (channel_flow, group_flow, session_flow, class_flow, assign_flow, sound_flow, test_flow, report_flow, retention_flow):
        kinds |= set(mod.make_handlers(lambda: None, None, lambda: None))
    orphans = sorted(k for k in kinds if not any(k.startswith(p) for p in A.JOB_PREFIXES))
    assert len(kinds) > 25 and not orphans, orphans
    assert set(A.JOB_PREFIXES.values()) <= set(A.BY_KEY)


def test_the_schedule_lists_every_activity_for_the_next_week_and_the_next_day():
    items = SV.build(chats(), NOW)
    assert {a.key for a in A.ACTIVITIES} <= {i.activity for i in items}, {a.key for a in A.ACTIVITIES} - {i.activity for i in items}
    nxt = SV.within(items, NOW, 24)
    assert nxt and all(i.when <= NOW + timedelta(hours=24) for i in nxt) and len(nxt) < len(items)
    assert SV.worst(items) == "ready" and all(i.when == sorted(items, key=lambda x: x.when)[n].when for n, i in enumerate(items))


# ================================================================ a deliberately broken setup warns before its time
def _at(items, key):
    return next(i for i in items if i.activity == key)


def test_a_demoted_bot_shows_as_blocked_days_before_the_class():
    items = SV.build(chats(ok=False, ok_reason="the bot is no longer an admin in this group"), NOW)
    cls = [i for i in items if i.chat_id == C.GROUP_ID]
    assert cls and all(i.status == "blocked" and "no longer an admin" in i.reason for i in cls)
    first_class = _at(items, "class").when
    assert first_class - NOW > timedelta(hours=12)                      # the warning exists long before the class
    assert all(i.status == "ready" for i in items if i.chat_id == C.CHANNEL_ID)      # the channel is a separate chat and is not blamed


def test_missing_content_shows_as_blocked_for_the_days_it_will_run_out_and_at_risk_just_before():
    c = chats()
    c[1] = SV.replace_facts(c[1], runway={"classes_runway": 2})
    items = SV.build(c, NOW, 24 * 7)
    classes = [i for i in items if i.activity == "class"]
    assert [i.status for i in classes[:3]] == ["at_risk", "blocked", "blocked"] or [i.status for i in classes[:2]] == ["at_risk", "blocked"] or classes[0].status in ("at_risk", "blocked")
    assert any(i.status == "blocked" and "no approved content" in i.reason for i in classes)
    assert [i for i in items if i.activity in ("class_topic", "takeaway") and i.status == "blocked"]       # what follows the class is blocked with it


def test_a_pause_a_switched_off_group_and_a_failed_preflight_each_show_with_their_reason():
    paused = SV.build([SV.replace_facts(chats()[1], cfg=cfg(**{"class.paused": True}))], NOW)
    assert _at(paused, "class").status == "blocked" and "class.paused" in _at(paused, "class").reason
    off = SV.build([SV.replace_facts(chats()[1], active=False)], NOW)
    assert {i.status for i in off} == {"blocked"} and "switched off" in off[0].reason
    day = _at(SV.build(chats(), NOW), "class").when.astimezone(timezone(timedelta(hours=1))).date()
    failed = SV.build([SV.replace_facts(chats()[1], pre={("class", day): ("blocked", "No lesson is approved")})], NOW)
    assert _at(failed, "class").status == "blocked" and _at(failed, "class").reason == "No lesson is approved"
    assert _at(failed, "class_reminder").status == "blocked"            # the reminder is covered by the class preflight


def test_a_failing_job_is_dead_after_its_retries_raises_an_alert_and_the_queue_warning_comes_before_that():
    store, alerts = MemJobStore(), Alerts()
    store.enqueue("-1:2026-11-29:class.topic", "class.topic", {}, C.GROUP_ID, NOW)

    async def broken(job):
        raise RuntimeError("boom")

    now = NOW
    for _ in range(C.MAX_RETRIES + 1):
        asyncio.run(jobs.run_due(store, alerts, now, handlers={"class.topic": broken}))
        now = store.jobs["-1:2026-11-29:class.topic"].run_at
    assert store.jobs["-1:2026-11-29:class.topic"].status == "dead" and ("critical", "job_dead", C.GROUP_ID) == alerts.items[0][:3]
    early = HR.evaluate({"jobs_overdue": 6, "oldest_overdue_minutes": 12})                # long before a job dies, the queue itself warns
    assert [(f.type, f.severity) for f in early] == [("queue_backlog", "warning")]


# ================================================================ every failure type raises an alert with the right severity
CASES = [
    ("bot_silent", "warning", {"ever_received": True, "minutes_since_update": 150}), ("bot_silent", "critical", {"ever_received": True, "minutes_since_update": 400}),
    ("webhook_errors", "critical", {"webhook": {"url": "", "pending_update_count": 0}}), ("webhook_errors", "warning", {"webhook": {"url": "x", "pending_update_count": 5, "recent_error": True}}),
    ("webhook_errors", "critical", {"webhook": {"url": "x", "pending_update_count": 2000}}),
    ("telegram_rate_limited", "warning", {"telegram": {"rate_limited": 6, "sent": 50}}), ("telegram_rate_limited", "critical", {"telegram": {"rate_limited": 40}}),
    ("telegram_errors", "warning", {"telegram": {"rejected": 6, "ambiguous": 6, "sent": 30}}), ("telegram_errors", "critical", {"telegram": {"rejected": 20, "sent": 5}}),
    ("pacing_degraded", "warning", {"pacing_degraded": True}),
    ("ai_errors", "warning", {"ai": {"calls": 10, "errors": 3}}), ("ai_errors", "critical", {"ai": {"calls": 10, "errors": 8}}),
    ("ai_quota", "warning", {"ai": {"quota": 1}}), ("ai_quota", "critical", {"ai": {"quota": 6}}), ("ai_slow", "warning", {"ai": {"calls": 10, "slow": 4}}),
    ("db_slow", "warning", {"db_ms": 1500}), ("db_slow", "critical", {"db_ms": 9000}),
    ("queue_backlog", "warning", {"jobs_overdue": 5, "oldest_overdue_minutes": 6}), ("queue_backlog", "critical", {"jobs_overdue": 1, "oldest_overdue_minutes": 20}),
    ("disk_low", "warning", {"disk_free_pct": 10}), ("disk_low", "critical", {"disk_free_pct": 2}),
    ("memory_low", "warning", {"memory_free_pct": 8}), ("memory_low", "critical", {"memory_free_pct": 2}),
    ("load_high", "warning", {"load_per_cpu": 2.5}), ("load_high", "critical", {"load_per_cpu": 5}),
    ("jobs_retrying_many", "warning", {"jobs_retrying": 7}),
    ("session_stalled", "critical", {"sessions_stalled": 1}), ("carryover_waiting", "info", {"carryover_pending": 1}), ("lock_too_long", "critical", {"locks_too_long": 1}),
    ("content_runway_low", "warning", {"runway_word": 2}), ("content_runway_empty", "critical", {"runway_idiom": 0}), ("content_runway_empty", "critical", {"classes_runway": 0}),
    ("content_review_waiting", "info", {"lessons_waiting": 2}),
    ("engagement_drop", "warning", {"responders_by_class": [3, 12, 11, 12, 10, 12]}),
    ("engagement_undelivered", "warning", {"assign_undelivered": 2}),
]


def test_every_failure_type_raises_its_alert_with_the_right_severity():
    for typ, sev, ind in CASES:
        got = [(f.type, f.severity) for f in HR.evaluate(ind)]
        assert (typ, sev) in got, (typ, sev, ind, got)
    assert {t for t, _, _ in CASES} == set(HR.CATALOGUE), set(HR.CATALOGUE) ^ {t for t, _, _ in CASES}


def test_healthy_numbers_raise_nothing_and_an_unmeasured_number_is_never_a_problem():
    healthy = {"ever_received": True, "minutes_since_update": 5, "webhook": {"url": "x", "pending_update_count": 0}, "telegram": {"sent": 80},
               "ai": {"calls": 20, "errors": 1}, "db_ms": 12, "jobs_overdue": 0, "disk_free_pct": 60, "memory_free_pct": 40, "load_per_cpu": 0.3,
               "runway_word": 30, "classes_runway": 30, "responders_by_class": [11, 12, 10, 12, 11, 13]}
    assert HR.evaluate(healthy) == [] and HR.evaluate({}) == []
    assert HR.evaluate({"responders_by_class": [2, 3]}) == []                          # too little history to call a drop
    assert HR.evaluate({"runway_word": 0, "word_off": 1}) == []                        # a switched-off activity needs no content


class Repo:
    def __init__(self):
        self.raised, self.open, self.resolved = [], set(), []

    def alert(self, sev, typ, chat, msg):
        self.raised.append((sev, typ, chat)); self.open.add((typ, chat))

    def open_owned(self, types):
        return [k for k in self.open if k[0] in types]

    def resolve(self, typ, chat, note):
        self.open.discard((typ, chat)); self.resolved.append(typ)


def test_the_sweep_raises_what_it_sees_and_closes_an_alert_whose_problem_has_gone_but_never_touches_other_alerts():
    r = Repo()
    r.open |= {("job_dead", C.GROUP_ID), ("disk_low", None)}
    out = HS.apply(r, HR.evaluate({"disk_free_pct": 3}), NOW)
    assert out == {"raised": 1, "resolved": 0} and r.raised == [("critical", "disk_low", None)]
    out = HS.apply(r, HR.evaluate({"disk_free_pct": 50}), NOW)
    assert out["resolved"] == 1 and r.resolved == ["disk_low"] and ("job_dead", C.GROUP_ID) in r.open     # job_dead belongs to the job engine


def test_the_resources_of_this_machine_can_be_read_without_error():
    res = HS.resources()
    assert all(isinstance(v, float) for v in res.values())


# ================================================================ launch checklist and pilot week
def test_an_automatic_item_cannot_be_signed_while_its_evidence_says_no_and_the_launch_needs_every_item():
    from app.cm import launch_rules as L
    ind = {"runway_word": 3, "runway_idiom": 30, "classes_runway": 30, "alerts_open_serious": 1, "locks_open": 0}
    ev = L.evidence(ind, {"class_kill": "passed"}, None)
    ok, why = L.can_sign("content_runway", ev)
    assert not ok and "3 day" in why
    assert not L.can_sign("drills", ev)[0] and "lock_kill" in ev["drills"][1] and not L.can_sign("pilot", ev)[0] and not L.can_sign("no_alerts", ev)[0]
    assert L.can_sign("seed_content", ev) == (True, "") and not L.can_sign("nope", ev)[0]
    good = L.evidence({"runway_word": 9, "runway_idiom": 9, "runway_sound": 9, "classes_runway": 9}, {k: "passed" for k in L.REQUIRED_DRILLS}, "passed")
    assert all(ok for ok, _ in good.values()) and all(L.can_sign(i.key, good)[0] for i in L.ITEMS)
    assert not L.launch_ready({i.key for i in L.ITEMS} - {"contacts"}) and L.launch_ready({i.key for i in L.ITEMS})
    assert not L.evidence({}, {k: "passed" for k in L.REQUIRED_DRILLS}, "passed")["content_runway"][0]       # unmeasured runway is not 'enough'


def test_the_pilot_week_passes_only_when_it_ends_with_no_unresolved_warning_or_critical_alert():
    from app.cm import launch_rules as L
    start = NOW

    def alert(sev, day, hours=1, resolved_after=None, typ="x"):
        c = start + timedelta(days=day, hours=hours)
        return {"severity": sev, "type": typ, "created_at": c, "resolved_at": c + timedelta(hours=resolved_after) if resolved_after else None}

    mid = L.evaluate_pilot(start, start + timedelta(days=2, hours=3), [alert("warning", 1, resolved_after=2)])
    assert mid.status == "running" and mid.day_no == 3 and mid.days[1].opened == 1 and mid.days[1].resolved == 1
    end = start + timedelta(days=7, minutes=1)
    assert L.evaluate_pilot(start, end, [alert("warning", 1, resolved_after=2), alert("info", 3)]).status == "passed"          # resolved warning and an info note are fine
    r = L.evaluate_pilot(start, end, [alert("critical", 5, typ="lock_too_long")])
    assert r.status == "failed" and r.unresolved == ["lock_too_long (critical)"]
    old = {"severity": "warning", "type": "old", "created_at": start - timedelta(days=9), "resolved_at": start - timedelta(days=8)}
    assert L.evaluate_pilot(start, end, [old]).status == "passed"                                                         # an alert closed before the pilot is not the pilot's
    stale = {"severity": "warning", "type": "left_open", "created_at": start - timedelta(days=9), "resolved_at": None}
    assert L.evaluate_pilot(start, end, [stale]).status == "failed"                                                       # one still open at the end is


# ================================================================ the audit log covers every admin and bot action
#: Admin functions that write no audit line themselves because the function they hand the work to does (checked by hand in Phase 9, each line says where).
DELEGATING = {
    ("assign_store", "set_paused"), ("assign_store", "set_table"), ("group_store", "set_group_setting"), ("group_store", "clear_group_setting"),   # -> store.set_setting / clear_setting
    ("channel_store", "set_posting_time"), ("report_store", "set_report_setting"), ("report_store", "set_retention_months"), ("test_store", "set_test_setting"),
    ("channel_store", "publish_now"),                                   # -> channel_flow.publish_now writes repo.audit
    ("launch_store", "restart_session"),                                # -> session_store.restart_session writes cm.session.restart
    ("report_store", "request_deletion_admin"), ("report_store", "replay_deletions"),   # -> retention_flow writes cm.data.delete_requested / cm.data.replay_deletions
}


def test_every_admin_action_of_the_module_writes_an_audit_entry_or_hands_over_to_one_that_does():
    found = set()
    for f in sorted((BACKEND / "app/cm").glob("*store*.py")):
        for part in re.split(r"\n(?=def )", f.read_text()):
            m = re.match(r"\s*def (\w+)\(([^)]*)\)", part)
            if m and re.search(r"\bactor\b", m.group(2)) and re.search(r"\brole\b", m.group(2)) and "audit(" not in part and "audit_" not in part:
                found.add((f.stem, m.group(1)))
    assert found == DELEGATING, (found - DELEGATING, DELEGATING - found)        # a NEW admin action without an audit line fails here


def test_every_bot_action_the_document_names_is_logged_with_its_own_audit_action():
    src = "\n".join(p.read_text() for p in (BACKEND / "app/cm").glob("*.py"))
    for action in ("cm.post.completed", "cm.lock.lock", "cm.lock.unlock", "cm.class.open", "cm.report.build", "cm.report.post", "cm.data.deleted", "cm.retention.run"):
        assert f'"{action}"' in src, f"the audit action {action} is never written"
    assert len(set(re.findall(r'"(cm\.[a-z_]+\.[a-z_.]+)"', src))) > 80       # the module writes well over eighty distinct audit actions


def test_the_audit_log_cannot_be_edited_and_the_page_filters_and_exports_it():
    mig = (BACKEND / "alembic/versions/0001_foundation.py").read_text()
    assert "audit_logs is append-only" in mig and "BEFORE UPDATE OR DELETE" in mig
    router = (BACKEND / "app/admin_web/cm_router.py").read_text()
    assert "chat: str" in router and "/audit/export" in router and "csv_safe" in router
    assert 'name="chat"' in (BACKEND / "app/admin_web/templates/cm_audit.html").read_text()


# ================================================================ the pages, the migration and the wiring
def _read(rel):
    return (BACKEND / rel).read_text()


def test_migration_0016_matches_the_models():
    mig, mod = _read("alembic/versions/0016_hardening_launch.py"), _read("app/database/models/cm_launch_models.py")
    tables = re.findall(r'__tablename__ = "(\w+)"', mod)
    assert len(tables) == 4 and all(f"CREATE TABLE {t} (" in mig and f"DROP TABLE IF EXISTS {t}" in mig for t in tables)
    assert 'down_revision = "0015"' in mig and 'revision = "0016"' in mig
    assert "ALTER TABLE cm_jobs ADD COLUMN deferrals INTEGER DEFAULT 0 NOT NULL" in mig and "deferrals: Mapped[int]" in _read("app/database/models/cm_models.py")
    for t in tables:
        cols = re.findall(r"^    (\w+): Mapped", mod.split(f'__tablename__ = "{t}"')[1].split("\nclass ")[0], re.M)
        sql = mig.split(f"CREATE TABLE {t} (")[1].split(")\"\"\"")[0]
        assert all(re.search(rf"^\s+{c} ", sql, re.M) for c in cols), (t, cols)
    assert "cm_launch_models import" in _read("app/database/models/__init__.py")
    ids = sorted(p.name[:4] for p in (BACKEND / "alembic/versions").glob("0*.py"))
    assert "0016" in ids and ids == sorted(ids) and len(set(ids)) == len(ids)


def test_the_sql_modules_compile_and_the_new_pages_are_wired_in():
    import py_compile
    for rel in ("app/cm/launch_store.py", "app/cm/health_store.py", "app/cm/health_sweep.py", "app/cm/pacing.py", "app/cm/lock_store.py", "app/admin_web/cm_launch_router.py",
                "app/cm/tasks.py", "app/cm/gateway.py", "app/cm/test_store.py", "app/cm/class_store.py", "app/ai/gateway.py"):
        py_compile.compile(str(BACKEND / rel), doraise=True)
    assert "include_router(cm_launch_router)" in _read("app/admin_web/router.py")
    nav = _read("app/admin_web/templates/_cm_nav.html")
    assert all(x in nav for x in ("/admin/cm/launch/health", "/admin/cm/launch/recovery", "/admin/cm/launch/"))
    assert "PacedGateway(AiogramGateway(bot)" in _read("app/cm/gateway.py") and "health_store.run_sweep" in _read("app/cm/tasks.py")
    assert "launch.manage" in _read("app/cm/roles.py") and "launch.view" in _read("app/cm/roles.py")
    router = _read("app/admin_web/cm_launch_router.py")
    for post in ("/recovery/rerun", "/recovery/pause", "/sign", "/unsign", "/drill", "/pilot/start", "/pilot/stop"):
        assert f'@router.post("{post}")' in router
    assert router.count("csrf_protect") >= 7 and "Depends(csrf_protect)" in router


def _env():
    from jinja2 import DictLoader, Environment
    files = {n: _read(f"app/admin_web/templates/{n}") for n in ("cm_health.html", "cm_recovery.html", "cm_launch.html")}
    env = Environment(loader=DictLoader({"base.html": "{% block content %}{% endblock %}", "_cm_nav.html": "", **files}))
    env.filters["cm_when"] = lambda d: d.strftime("%d %b %Y %H:%M UTC") if d else "never"
    return env


def test_the_new_pages_render_and_the_buttons_follow_the_role():
    from types import SimpleNamespace as NS
    from app.cm import launch_rules as L
    env = _env()
    items = SV.build(chats(ok=False, ok_reason="the bot is no longer an admin in this group"), NOW)
    d = {"next24": SV.within(items, NOW, 24), "week": items, "worst24": SV.worst(SV.within(items, NOW, 24)), "indicators": {}}
    html = env.get_template("cm_health.html").render(role="Owner", d=d, catalogue=HR.CATALOGUE)
    assert "no longer an admin" in html and "will not run" in html and "engagement_drop" in html
    job = NS(job_id=7, idempotency_key="-1:2026-11-29:class.topic", chat_id=C.GROUP_ID)
    dead = [{"job": job, "dead": NS(failed_at=NOW, reason="boom")}]
    html = env.get_template("cm_recovery.html").render(role="Owner", dead=dead, paused=False, can_run=True, csrf="t")
    assert "class.topic" in html and "Re-run</button>" in html and "Pause everything</button>" in html
    html = env.get_template("cm_recovery.html").render(role="Editor", dead=dead, paused=True, can_run=False, csrf="t")
    assert "Re-run</button>" not in html and "Resume everything</button>" not in html and "paused" in html
    ev = L.evidence({"runway_word": 3}, {}, None)
    page_items = [{"item": i, "ok": ev[i.key][0] if i.auto else None, "why": ev[i.key][1] if i.auto else "", "row": None} for i in L.ITEMS]
    pilot = {"pilot": NS(started_at=NOW), "result": L.evaluate_pilot(NOW, NOW + timedelta(days=8), [{"severity": "critical", "type": "lock_too_long", "created_at": NOW, "resolved_at": None}])}
    d = {"items": page_items, "ready": False, "drills": L.REQUIRED_DRILLS, "latest": {"class_kill": "passed"}, "history": [], "pilot": pilot}
    html = env.get_template("cm_launch.html").render(role="Owner", d=d, can_manage=True, csrf="t")
    assert "not signed off yet" in html and "lock_too_long (critical)" in html and "Sign</button>" in html and "Record" in html and "Start a pilot week" in html
    html = env.get_template("cm_launch.html").render(role="Editor", d=d, can_manage=False, csrf="t")
    assert "Sign</button>" not in html and "Record" not in html


def test_the_new_templates_use_no_inline_style_or_script():
    for n in ("cm_health.html", "cm_recovery.html", "cm_launch.html"):
        t = _read(f"app/admin_web/templates/{n}")
        assert "style=" not in t and "<script" not in t and "onclick" not in t
