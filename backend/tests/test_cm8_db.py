"""Phase 8 tests that need PostgreSQL (TEST_DATABASE_URL_SYNC). Written with the code; NOT run in the build sandbox (no SQLAlchemy or Postgres there), so run
them in CI before relying on the SQL layer: `pytest -m db tests/test_cm8_db.py`.
The flows are covered without a database in test_cm8_pure.py; these check that the SQL does the same on real rows: one run per group, kind and period, a report that was sent is
never overwritten by a rebuild, a private report and a group message are claimed once, the analytics survive the purge of the learner rows, a deletion removes the learner's rows and
marks the request done in one transaction, a replay spares newer rows, retention removes only what is older than the cutoff, and a role check plus an audit entry guard every action.
The tallies over responses, submissions and test answers need a full class; they are exercised by the end-to-end checklist in docs/CM_PHASE8_NOTES.md."""
import asyncio
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import func, inspect, select

from app.cm import constants as C
from app.cm import group_store as gs
from app.cm import report_rules as RR
from app.cm import report_store as st
from app.cm import retention_flow as DF
from app.cm import store
from app.core.errors import ValidationFailure
from app.database.models import AdminAuditLog, CmChat, CmGroupSettings
from app.database.models.cm_report_models import CmDeletionRequest, CmGroupAnalytics, CmLeaderboard, CmReport, CmReportRun
from app.database.models.cm_session_models import CmLearnerStat

pytestmark = pytest.mark.db
OWNER, EDITOR, MOD = C.OWNER, C.EDITOR, C.MODERATOR
G = C.GROUP_ID
NOW = datetime(2026, 11, 23, 17, 0, tzinfo=timezone.utc)
WEEK = RR.period_of("week", date(2026, 11, 17))


@pytest.fixture
def s(factory):
    with factory() as session:
        store.seed_chats(session)
        gs.seed_group_settings(session)
        row = session.get(CmGroupSettings, G)
        row.ready, row.state, row.active = True, "ok", True
        session.get(CmChat, G).timezone = "Africa/Lagos"
        session.commit()
        yield session
        session.rollback()


def _reports(learners=(1, 2)):
    return RR.build_reports([RR.Tally(i, date(2026, 11, 17), "class", "Articles", 10, 6 + i) for i in learners], threshold=60)


def _built(s, status="built"):
    repo = st.SqlReportRepo(s)
    rid, created = repo.create_run(G, WEEK, NOW, "auto", "system", NOW)
    assert created
    reps = _reports()
    repo.store_build(rid, reps, {1: "ada", 2: None}, RR.rank_learners(reps), RR.analyse_group([RR.Tally(1, date(2026, 11, 17), "class", "Articles", 10, 7)], [], WEEK, threshold=60, min_responders=5), status, NOW)
    return repo, rid


def test_the_migration_head_has_the_seven_tables(s):
    names = set(inspect(s.get_bind()).get_table_names())
    assert {"cm_report_runs", "cm_report_messages", "cm_reports", "cm_leaderboards", "cm_group_analytics", "cm_retention_runs", "cm_deletion_requests"} <= names


def test_one_run_per_group_kind_and_period(s):
    repo = st.SqlReportRepo(s)
    a, created = repo.create_run(G, WEEK, NOW, "auto", "system", NOW)
    b, again = repo.create_run(G, WEEK, NOW, "manual", "tola", NOW)
    assert created and not again and a == b and repo.run_for(G, "week", WEEK.key).origin == "auto"
    repo.move_run(a, NOW + timedelta(hours=1), NOW)
    assert repo.run(a).revision == 1


def test_build_stores_reports_leaderboard_and_analytics_and_a_sent_report_is_not_overwritten(s):
    repo, rid = _built(s)
    assert s.scalar(select(func.count()).select_from(CmReport)) == 2 and len(repo.leaderboard(G, "week", WEEK.key)[0]) == 2 and repo.analytics(G, "week", WEEK.key)["participants"] == 1
    first = repo.report_ids(rid, ("",))[0]
    assert repo.claim_report(first) is not None and repo.claim_report(first) is None                      # claimed once
    repo.mark_report(first, "sent", NOW)
    again = RR.build_reports([RR.Tally(i, date(2026, 11, 17), "class", "Articles", 50, 1) for i in (1, 2)], threshold=60)
    repo.store_build(rid, again, {}, RR.rank_learners(again), repo.analytics(G, "week", WEEK.key), "built", NOW)
    sent = s.get(CmReport, first)
    assert sent.status == "sent" and sent.answered == 10                                                    # not overwritten
    assert s.scalar(select(func.count()).select_from(CmReport)) == 2


def test_group_messages_are_claimed_once(s):
    repo, rid = _built(s)
    p = repo.report_piece(rid, "post.1", "hello", {})
    assert repo.claim_report_piece(p.id) and not repo.claim_report_piece(p.id)
    repo.mark_report_piece(p.id, "sent", message_id=5)
    assert repo.report_piece(rid, "post.1", "other", {}).status == "sent"


def test_deletion_removes_the_learner_and_marks_done_in_one_transaction_and_replay_spares_newer_rows(s):
    repo, rid = _built(s)
    s.add(CmLearnerStat(learner_id=1, chat_id=G, username_snapshot="ada", updated_at=NOW))
    s.commit()
    status, req = asyncio.run(DF.request_deletion(repo, 1, NOW, source="learner", requested_by="learner"))
    assert status == "created" and asyncio.run(DF.request_deletion(repo, 1, NOW, source="learner", requested_by="learner")) == ("pending", req)
    counts = repo.erase_learner(req, NOW)
    assert counts["reports"] == 1 and counts["learner_stats"] == 1 and counts["leaderboards"] == 1
    d = repo.deletion(req)
    assert d.status == "done" and d.completed_at is not None and repo.erase_learner(req, NOW) == counts       # repeating changes nothing
    assert s.scalar(select(func.count()).select_from(CmReport).where(CmReport.learner_id == 1)) == 0 and s.scalar(select(func.count()).select_from(CmReport).where(CmReport.learner_id == 2)) == 1
    s.add(CmReport(learner_id=1, chat_id=G, period="week", period_key="2026-W48", period_start=date(2026, 11, 23), period_end=date(2026, 11, 29), generated_at=NOW + timedelta(days=5), accuracy=50.0,
                   strengths=[], weaknesses=[], record={}))
    s.commit()
    out = asyncio.run(DF.replay_deletions(repo, NOW + timedelta(days=6), "owner"))
    assert out["requests"] == 1 and s.scalar(select(func.count()).select_from(CmReport).where(CmReport.learner_id == 1)) == 1


def test_retention_removes_only_what_is_older_than_the_cutoff_and_keeps_the_analytics(s):
    repo, _rid = _built(s)
    s.add(CmReport(learner_id=3, chat_id=G, period="week", period_key="2025-W10", period_start=date(2025, 3, 3), period_end=date(2025, 3, 9), generated_at=NOW, accuracy=50.0, strengths=[], weaknesses=[], record={}))
    s.add(CmGroupAnalytics(chat_id=G, period="week", period_key="2025-W10", period_start=date(2025, 3, 3), period_end=date(2025, 3, 9), data={"participants": 3}, generated_at=NOW))
    s.commit()
    cutoff = RR.retention_cutoff(date(2026, 11, 23), 12)
    counts = repo.purge(G, cutoff, "Africa/Lagos", NOW)
    repo.mark_source_purged(G, cutoff, NOW)
    assert counts["reports"] == 1 and s.scalar(select(func.count()).select_from(CmReport)) == 2
    old = s.scalar(select(CmGroupAnalytics).where(CmGroupAnalytics.period_key == "2025-W10"))
    assert old is not None and old.source_purged_at is not None and old.data == {"participants": 3}
    assert s.scalar(select(CmGroupAnalytics).where(CmGroupAnalytics.period_key == WEEK.key)).source_purged_at is None


def test_roles_and_audit_guard_every_action(s):
    _repo, rid = _built(s)
    with pytest.raises(Exception):
        st.send_now(s, "ed", EDITOR, rid)
    with pytest.raises(Exception):
        st.export_csv(s, "ed", EDITOR, "reports", G)
    with pytest.raises(Exception):
        st.request_deletion_admin(s, "mod", MOD, "5")
    with pytest.raises(Exception):
        st.set_report_setting(s, "mod", MOD, G, "report.private", "false")
    name, text = st.export_csv(s, "ed", EDITOR, "analytics", G)
    assert name.startswith("analytics-") and "learner" not in text.splitlines()[0]
    name, text = st.export_csv(s, "owner", OWNER, "reports", G)
    assert "learner_id" in text.splitlines()[0] and "ada" in text
    with pytest.raises(ValidationFailure):
        st.request_deletion_admin(s, "owner", OWNER, "abc")
    st.request_deletion_admin(s, "owner", OWNER, "77")
    st.set_report_setting(s, "ed", EDITOR, G, "leaderboard.display", "ranks")
    actions = set(s.scalars(select(AdminAuditLog.action)))
    assert {"cm.report.export_analytics", "cm.report.export_reports", "cm.data.delete_requested"} <= actions
    assert s.scalar(select(func.count()).select_from(CmDeletionRequest)) == 1


def test_counts_and_overview_read_without_error(s):
    _built(s)
    c = st.report_counts(s)
    assert c["reports_total"] == 1 and c["retention_never"] == 1 and c["reports_groups"] >= 1
    assert st.overview(s) and st.data_overview(s)["groups"] is not None
    assert st.detail(s, s.scalar(select(CmReportRun.id)), True)["data"]["participants"] == 1 and st.detail(s, s.scalar(select(CmReportRun.id)), False)["reports"] == []
