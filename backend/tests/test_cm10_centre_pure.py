"""Admin Audit & Health Centre tests. Stdlib only. Run: python tests/_mini_runner.py tests.test_cm10_centre_pure   (from backend/, PYTHONPATH=.:..)

'Done when': every phase's activities appear in preflight and the upcoming schedule (tests/test_cm9_health_pure.py); every failure type raises an alert with the right severity
(same file); the audit log covers every admin and bot action (same file); a deliberately broken setup shows as a warning before its scheduled time (below)."""
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from app.cm import centre_rules as CR
from app.cm import class_rules as K
from app.cm import constants as C
from app.cm import health
from app.cm import health_rules as HR
from app.cm import schedule_view as SV
from tests.test_cm9_health_pure import NOW, chats

UTC = timezone.utc
BACKEND = Path(__file__).resolve().parent.parent


def _facts(**o):
    base = dict(timezone_valid=True, schedule_problems=(), paused=False, bot="ok", bot_detail="", lock_enabled=True, webhook="ok", webhook_detail="", lesson="ready",
                lesson_label="Articles", carry_label="", flagged_waiting=0, runway=10, runway_warning_days=3, stale_lock=False, no_messages=False)
    base.update(o)
    return K.ClassFacts(**base)


# ---------------------------------------------------------------- the reason of a failed preflight
def test_a_stored_preflight_gives_its_failed_check_as_the_reason():
    checks = [{"id": "runway", "status": "warn", "detail": "Only 2 days", "label": "Lesson runway"},
              {"id": "content", "status": "fail", "detail": "No approved lesson.", "label": "Lesson ready and approved"}]
    assert CR.preflight_reason(checks) == "Lesson ready and approved: No approved lesson."          # a failure is named before a warning
    assert CR.preflight_reason([{"id": "a", "status": "pass", "detail": "x", "label": "y"}]) == ""
    assert CR.preflight_reason(None) == ""


# ---------------------------------------------------------------- the seven areas
def test_the_overview_has_the_seven_areas_and_the_worst_thing_decides_each_colour():
    comps = health.components({"chats_total": 2, "chats_not_active": 0, "chats_without_timezone": 0, "jobs_dead": 1, "jobs_stuck": 0, "jobs_retrying": 0,
                               "alerts_critical": 0, "alerts_warning": 0, "locked_chats": 0, "updates_last_hour": 5})
    areas = CR.areas(comps, [HR.Finding("disk_low", "critical", None, "Only 3% of the disk is free.")], [])
    by = {a.key: a for a in areas}
    assert [a.key for a in areas] == list(CR.AREA_ORDER) and len(areas) == 7
    assert by["jobs"].status == "red" and by["integrations"].status == "red" and by["bot"].status == "green" and by["schedule"].status == "green"
    assert CR.headline(areas) == "red"


def test_a_blocked_or_at_risk_schedule_item_colours_the_schedule_area_with_its_reason():
    items = SV.build(chats(ok=False, ok_reason="the bot is no longer an admin in this group"), NOW)
    sched = {a.key: a for a in CR.areas([], [], items)}["schedule"]
    assert sched.status == "red" and any("no longer an admin" in r for r in sched.reasons)


def test_an_open_alert_a_flow_raised_still_counts_in_its_area():
    areas = CR.areas([], [], [], [{"type": "class_missed", "severity": "critical", "chat_id": C.GROUP_ID, "message": "The class did not run."}])
    assert {a.key: a.status for a in areas}["group"] == "red"


# ---------------------------------------------------------------- the live indicators
def test_an_indicator_that_was_not_measured_is_grey_never_green_and_one_with_a_finding_takes_its_colour():
    ind = {"minutes_since_update": 400, "ever_received": True, "db_ms": 20, "jobs_overdue": 0}
    rows = {r.name: r for r in CR.indicators(ind, HR.evaluate(ind))}
    assert rows["Last update received"].status == "red" and "6 hour" in rows["Last update received"].value
    assert rows["Database answer time"].status == "green"
    assert rows["Disk free"].status == "grey" and rows["Disk free"].value == "not measured yet"
    assert rows["Webhook"].status == "grey"


def test_every_indicator_of_the_document_list_has_a_row():
    names = " | ".join(r.name for r in CR.indicators({}, [])).lower()
    for word in ("last update", "webhook", "rate-limit", "failed or doubtful", "errors", "quota", "slow calls", "database", "jobs overdue", "disk", "memory", "load",
                 "dead jobs", "retry", "stalled", "carry-overs", "locked", "removed", "lost a right", "days of approved", "awaiting review", "repetition", "answered", "tapped"):
        assert word in names, word


def test_locked_groups_show_how_long_and_whether_a_class_holds_them():
    t = datetime(2026, 12, 4, 7, 0, tzinfo=UTC)
    rows = CR.lock_rows([(1, "A", t, True), (2, "B", t, False), (3, "C", t - timedelta(hours=5), True)], t + timedelta(minutes=30))
    assert [r.status for r in rows] == ["green", "red", "red"] and rows[0].minutes == 30 and "Unlock now" in rows[1].why


# ---------------------------------------------------------------- the audit date filter
def test_the_audit_window_takes_a_date_range_or_days_back_and_never_fails_on_bad_input():
    now = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
    since, until = CR.audit_window(now, 7)
    assert since == now - timedelta(days=7) and until is None
    since, until = CR.audit_window(now, 7, "2026-11-01", "2026-11-03")
    assert since == datetime(2026, 11, 1, tzinfo=UTC) and until == datetime(2026, 11, 4, tzinfo=UTC)       # both days included
    assert CR.audit_window(now, 7, "2026-11-03", "2026-11-01") == CR.audit_window(now, 7, "2026-11-01", "2026-11-03")
    assert CR.audit_window(now, 7, "garbage", "") == CR.audit_window(now, 7)
    assert CR.audit_window(now, 9999)[0] == now - timedelta(days=365)


# ---------------------------------------------------------------- the preflight backup check
def test_the_class_preflight_checks_that_the_original_permissions_can_be_saved_before_a_lock():
    ok = {c.id: c for c in K.evaluate_class(_facts(backup="ok"))}
    assert ok["backup"].status == "pass"
    bad = {c.id: c for c in K.evaluate_class(_facts(backup="unreadable"))}
    assert bad["backup"].status == "fail" and K.alert_for(bad["backup"]) == ("class_lock_backup", "critical")
    unk = {c.id: c for c in K.evaluate_class(_facts(backup="unknown"))}
    assert unk["backup"].status == "warn" and K.alert_for(unk["backup"]) == ("class_lock_backup", "warning")
    assert "backup" not in {c.id for c in K.evaluate_class(_facts())}                      # no lock planned: nothing to back up
    assert K.plan_status(list(bad.values())) == "blocked"


# ---------------------------------------------------------------- Done when: a deliberately broken setup warns before its time
def test_a_broken_setup_bot_demoted_content_missing_job_failing_shows_as_a_warning_before_its_scheduled_time():
    # 1. the bot is demoted in the group: every group activity is blocked, with the reason, hours before the first class
    demoted = SV.build(chats(ok=False, ok_reason="the bot is no longer an admin in this group"), NOW)
    first_class = min(i.when for i in demoted if i.activity == "class")
    assert first_class - NOW > timedelta(hours=1) and all(i.status == "blocked" for i in demoted if i.chat_id == C.GROUP_ID)
    # 2. content is missing: the days it runs out are blocked, the day before is at risk, and the content alert is raised
    low = chats()
    low[1] = SV.replace_facts(low[1], runway={"classes_runway": 2})      # today's class has gone; tomorrow is the last day with a lesson
    classes = [i for i in SV.build(low, NOW) if i.activity == "class"]
    assert classes[0].status == "at_risk" and all(i.status == "blocked" for i in classes[1:])
    found = {f.type: f.severity for f in HR.evaluate({"classes_runway": 0, "runway_word": 1, "runway_warning_days": 3})}
    assert found["content_runway_empty"] == "critical" and found["content_runway_low"] == "warning"
    # 3. a job is failing: the queue warning comes before the job is dead
    f = {x.type: x.severity for x in HR.evaluate({"jobs_overdue": 6, "oldest_overdue_minutes": 12, "jobs_retrying": 5})}
    assert f["queue_backlog"] == "warning" and f["jobs_retrying_many"] == "warning"
    # 4. all three reach the one overview as non-green areas
    areas = {a.key: a.status for a in CR.areas([], HR.evaluate({"jobs_overdue": 6, "oldest_overdue_minutes": 12, "classes_runway": 0}), SV.build(demoted and chats(ok=False, ok_reason="demoted"), NOW))}
    assert areas["schedule"] == "red" and areas["jobs"] == "amber" and areas["content"] == "red"


# ---------------------------------------------------------------- wiring (the SQL and the pages cannot run here, so they are read)
def _read(rel):
    return (BACKEND / rel).read_text()


def test_the_restart_tool_needs_recovery_run_audits_and_refuses_paused_and_finished_sessions():
    src = _read("app/cm/session_store.py")
    body = src.split("def restart_session(")[1].split("\ndef _resolve")[0]
    assert '_need(role, "recovery.run")' in body and '"cm.session.restart"' in body and "paused" in body and "cannot be restarted" in body
    assert "enqueue_resume" in body and "resumes + 1" in body.replace("r.resumes, r.updated_at = r.resumes + 1", "resumes + 1")
    router = _read("app/admin_web/cm_launch_router.py")
    assert '"/recovery/restart"' in router and "csrf_protect" in router.split('"/recovery/restart"')[1].split("@router")[0]


def test_the_sweep_saves_what_it_measured_and_the_page_trusts_it_only_when_fresh():
    sweep, store, launch = _read("app/cm/health_sweep.py"), _read("app/cm/health_store.py"), _read("app/cm/launch_store.py")
    assert "save_snapshot" in sweep and "def save_snapshot" in store and "def load_snapshot" in store
    assert "SNAPSHOT_FRESH_MINUTES = 20" in launch and "fresh" in launch
    mig, mod = _read("alembic/versions/0017_health_centre.py"), _read("app/database/models/cm_health_models.py")
    assert 'revision = "0017"' in mig and 'down_revision = "0016"' in mig and "CREATE TABLE cm_health_snapshots (" in mig and "DROP TABLE IF EXISTS cm_health_snapshots" in mig
    for col in ("name", "taken_at", "data"):
        assert f"    {col}: Mapped" in mod and f"        {col} " in mig
    assert "cm_health_models import" in _read("app/database/models/__init__.py")


def test_the_pages_show_the_new_sections_without_inline_style_or_script():
    t = {n: _read(f"app/admin_web/templates/{n}") for n in ("cm_health.html", "cm_recovery.html", "cm_audit.html", "cm_overview.html")}
    assert "Live indicators" in t["cm_health.html"] and "Groups locked right now" in t["cm_health.html"] and "Unlock now" in t["cm_health.html"] and "Overview" in t["cm_health.html"]
    assert "Restart session" in t["cm_recovery.html"] and "Locked groups" in t["cm_recovery.html"]
    assert 'name="date_from"' in t["cm_audit.html"] and 'name="date_to"' in t["cm_audit.html"] and "_cm_nav.html" in t["cm_audit.html"]
    assert "Summary" in t["cm_overview.html"]
    for n, text in t.items():
        assert "style=" not in text and "<script" not in text, n
    router = _read("app/admin_web/cm_router.py")
    assert "date_from" in router and "audit_window" in router
