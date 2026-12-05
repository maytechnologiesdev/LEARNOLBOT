"""Phase 5 tests that need PostgreSQL (TEST_DATABASE_URL_SYNC). Written with the code; NOT run in the build sandbox (no SQLAlchemy or
Postgres there), so run them in CI before relying on the SQL layer: `pytest -m db tests/test_cm5_db.py`.
The flow is covered without a database in test_cm5_pure.py; these check that the SQL does the same on real rows: one assignment per class,
an answer stored once, the learner's statistics added once, a private result claimed once, the weak concepts handed over once per morning,
questions frozen once a learner has tapped, and a role check plus an audit entry on every dashboard action."""
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import func, inspect, select
from sqlalchemy.exc import IntegrityError

from app.cm import assign_flow as AF
from app.cm import assign_rules as AR
from app.cm import assign_store as st
from app.cm import class_rules as K
from app.cm import class_store as cs
from app.cm import constants as C
from app.cm import group_store as gs
from app.cm import store
from app.core.errors import ValidationFailure
from app.database.models import AdminAuditLog, CmChat, CmGroupSettings, CmLearnerStat, CmSession
from app.database.models.cm_assign_models import (CmAssignment, CmAssignmentQuestion, CmAssignmentRequest, CmSubmission, CmSubmissionAnswer)
from app.database.models.cm_class_models import CmLessonPlan
from tests.test_cm3_pure import plan_with

pytestmark = pytest.mark.db
OWNER, EDITOR, MOD = C.OWNER, C.EDITOR, C.MODERATOR
G = C.GROUP_ID
NOW = datetime(2026, 11, 9, 8, 0, tzinfo=timezone.utc)
DAY = date(2026, 11, 9)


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


PRACTICE = [{"concept": "Idea 1", "type": "fill_in_the_gap", "text": "Fill ___", "correct": "an", "accepted": ["an hour"], "explanation": "Silent h."},
            {"concept": "Idea 1", "type": "multiple_choice", "text": "Pick one", "options": ["x", "y"], "correct": "y", "explanation": "y is right."},
            {"concept": "Idea 2", "type": "short_answer", "text": "Say why", "correct": "vowel sound", "marking_rule": "keywords", "keywords": {"all": [["vowel"], ["sound"]], "none": []}, "explanation": "It is the sound that counts."}]


def _class(s, practice=True):
    p = plan_with(n_questions=2, concepts=2)
    lesson = {"topic": "Articles", "intro": "Small words matter.", "objectives": ["Choose a or an"], "understand": [], "estimated_minutes": None, "sections": p["sections"],
              "assessment": [{"concept": "Idea 1", "type": "multiple_choice", "text": "Final?", "options": ["alpha", "beta"], "correct": "alpha", "explanation": "Because."}],
              "practice": PRACTICE if practice else []}
    lp, _ = cs.create_lesson(s, "tola", OWNER, G, lesson)
    cs.approve_lesson(s, "tola", OWNER, lp.id, "the grammar book")
    s.commit()
    repo = cs.SqlClassRepo(s)
    plan = K.assemble(repo.lesson(lp.id).as_lesson(), None)
    sid = repo.open_class(G, DAY, lp.id, None, plan, {"lock": False, "start_deadline": (NOW + timedelta(hours=1)).isoformat()}, plan["title"], NOW, NOW)
    s.get(CmSession, sid).status = "done"
    s.commit()
    return sid, lp.id


def _make(s, count=3):
    sid, _lid = _class(s)
    repo = cs.SqlClassRepo(s)
    inp = repo.assign_inputs(sid)
    cfg = {**store.effective(s, G, NOW), "assignment_table": [{"min_pct": 0, "questions": count}]}
    chosen, info, n, acc = AF.build(inp, cfg, "seed")
    sess = repo.session(sid)
    aid, created = repo.create_assignment(sess, n, acc, info, chosen, "open", NOW, "system")
    return repo, sid, aid, created


def test_the_migration_head_has_the_new_tables_and_the_lesson_column(s):
    insp = inspect(s.get_bind())
    assert {"cm_assignments", "cm_assignment_questions", "cm_assignment_requests", "cm_submissions", "cm_submission_answers"} <= set(insp.get_table_names())
    assert "practice" in {c["name"] for c in insp.get_columns("cm_lesson_plans")}


def test_a_lessons_practice_bank_is_stored_and_read_back_and_feeds_the_assignment(s):
    sid, lid = _class(s)
    assert len(s.get(CmLessonPlan, lid).practice) == 3
    inp = cs.SqlClassRepo(s).assign_inputs(sid)
    assert len(inp.practice) == 3 and inp.topic and inp.plan["sections"]


def test_one_assignment_per_class_and_its_questions_round_trip_in_order(s):
    repo, sid, aid, created = _make(s)
    assert created
    again, made = repo.create_assignment(repo.session(sid), 3, None, {}, [], "open", NOW, "system")
    assert (again, made) == (aid, False) and s.scalar(select(func.count()).select_from(CmAssignmentQuestion)) == 3
    qs = repo.assign_questions(aid)
    assert [q.position for q in qs] == [0, 1, 2] and all(isinstance(q.options, tuple) for q in qs)
    assert {q.marking_rule for q in qs} <= set(AR.MARKING_RULES)
    with pytest.raises(IntegrityError):
        s.add(CmAssignment(session_id=sid, chat_id=G, day=DAY, question_count=1, status="open", plan={}, review={}, weak_concepts=[]))
        s.commit()
    s.rollback()


def test_an_answer_is_stored_once_the_counts_move_and_the_last_answer_submits(s):
    repo, sid, aid, _ = _make(s)
    AF.tap(repo, aid, 501, "ada", NOW)
    qs = repo.assign_questions(aid)
    sub = repo.submission(aid, 501, False, NOW)
    first = repo.record_answer(sub.id, qs[0], qs[0].correct, True, False, 3, NOW)
    assert (first.cursor, first.answered, first.correct) == (1, 1, 1)
    assert repo.record_answer(sub.id, qs[0], qs[0].correct, True, False, 3, NOW) is None              # the same question twice: refused
    assert repo.record_answer(sub.id, qs[2], "x", False, False, 3, NOW) is None                         # not the question being asked
    repo.record_answer(sub.id, qs[1], None, False, True, 3, NOW)
    last = repo.record_answer(sub.id, qs[2], "wrong", False, False, 3, NOW)
    assert last.status == "submitted" and (last.answered, last.skipped, last.incorrect) == (2, 1, 1)
    assert s.scalar(select(func.count()).select_from(CmSubmissionAnswer)) == 3
    assert repo.current_submission(501) is None
    assert s.scalar(select(CmAssignmentRequest.delivered_at).where(CmAssignmentRequest.learner_id == 501)) is None   # delivered only when the bot says so
    repo.mark_delivered(aid, 501, NOW)
    assert s.scalar(select(CmAssignmentRequest.delivered_at).where(CmAssignmentRequest.learner_id == 501)) is not None


def _played(s):
    repo, sid, aid, _ = _make(s)
    for learner, right in ((501, True), (502, False)):
        AF.tap(repo, aid, learner, f"u{learner}", NOW)
        for q in repo.assign_questions(aid):
            ans = (q.correct if right else ("zzz" if not q.options else next(o for o in q.options if o != q.correct)))
            repo.record_answer(repo.submission(aid, learner, False, NOW).id, q, ans, AR.mark(q, ans), False, 3, NOW)
    return repo, sid, aid


def test_the_review_marks_again_closes_once_and_adds_to_the_learners_statistics_exactly_once(s):
    repo, sid, aid = _played(s)
    repo.close_assignment(aid, NOW + timedelta(days=1))
    data = repo.review_data(aid)
    assert data["tapped"] == 2 and data["started"] == 2 and data["finished"] == 2 and len(data["answers"]) == 6
    qs = repo.assign_questions(aid)
    rv = AR.analyse(qs, data["answers"], threshold=60, min_responders=1)
    marks = {(l, q): ok for l, me in rv.learners.items() for q, ok in me["mark"].items()}
    sub = repo.submission(aid, 501, False, NOW)
    s.query(CmSubmissionAnswer).filter(CmSubmissionAnswer.submission_id == sub.id).update({"is_correct": False})   # a stored mark that disagrees with the rules
    s.commit()
    repo.save_marks(aid, marks, NOW)
    again = repo.submission(aid, 501, False, NOW)
    assert (again.correct, again.incorrect, again.status) == (3, 0, "reviewed")
    assert repo.record_learner_stats(aid, {}, 60, NOW) == 2 and repo.record_learner_stats(aid, {}, 60, NOW) == 0
    ls = s.scalar(select(CmLearnerStat).where(CmLearnerStat.learner_id == 501, CmLearnerStat.chat_id == G))
    assert (ls.answered, ls.correct) == (3, 3) and ls.accuracy == 100.0


def test_results_are_claimed_once_and_weak_concepts_are_handed_over_once_per_morning(s):
    repo, sid, aid = _played(s)
    repo.close_assignment(aid, NOW)
    repo.save_review(aid, {"x": 1}, ["Idea 1", "Idea 2"], NOW)
    repo.mark_reviewed(aid, NOW)
    pending = repo.pending_results(aid)
    assert len(pending) == 2
    first = repo.claim_result(pending[0])
    assert first is not None and first[1]["me"]["answered"] == 3
    assert repo.claim_result(pending[0]) is None                                                        # claimed: never sent twice
    repo.mark_result(pending[0], "sent", NOW)
    assert pending[0] not in repo.pending_results(aid)
    tomorrow = DAY + timedelta(days=1)
    assert repo.weak_for_day(G, tomorrow) == ["Idea 1", "Idea 2"] and repo.weak_for_day(G, tomorrow) == ["Idea 1", "Idea 2"]   # the same morning, the same answer
    assert repo.weak_for_day(G, tomorrow + timedelta(days=1)) == []                                      # already used by an earlier morning
    assert repo.weak_for_day(G, DAY) == []                                                               # an assignment is never used the day it was made


def test_unfinished_submissions_are_handed_in_when_the_assignment_closes(s):
    repo, sid, aid, _ = _make(s)
    AF.tap(repo, aid, 501, "ada", NOW)
    repo.close_assignment(aid, NOW)
    sub = repo.submission(aid, 501, False, NOW)
    assert sub.status == "submitted" and repo.assign(aid).closed_at is not None
    assert AF.answer(repo, 501, NOW, text="late").kind in ("none", "closed")


def test_every_dashboard_operation_checks_the_role_and_writes_an_audit_entry(s):
    repo, sid, aid, _ = _make(s)
    before = s.scalar(select(func.count()).select_from(AdminAuditLog))
    with pytest.raises(Exception):
        st.regenerate(s, "x", MOD, aid)                                                                  # a Moderator cannot edit content
    with pytest.raises(Exception):
        st.cancel(s, "x", EDITOR, aid)                                                                   # an Editor cannot run things
    assert st.regenerate(s, "tola", OWNER, aid) >= 1
    qs = [{"concept": "Idea 1", "type": "fill_in_the_gap", "text": "Hand written ___", "correct": "an", "accepted": ["an hour"], "explanation": "Silent h."}]
    assert st.edit_questions(s, "tola", EDITOR, aid, qs) == 1
    assert repo.assign_questions(aid)[0].source == "manual"
    with pytest.raises(ValidationFailure):
        st.edit_questions(s, "tola", EDITOR, aid, [{"type": "multiple_choice", "text": "no options", "concept": "x", "correct": "a", "explanation": "e"}])
    key = st.run_review_now(s, "tola", MOD, aid)
    assert key.endswith(f"asg{aid}.review.m{int(store.now_utc().timestamp())}") or ".review.m" in key
    st.post_button_again(s, "tola", MOD, aid)
    assert s.scalar(select(func.count()).select_from(AdminAuditLog)) >= before + 4
    st.cancel(s, "tola", OWNER, aid)
    assert s.get(CmAssignment, aid).status == "cancelled"


def test_questions_are_frozen_once_a_learner_has_tapped(s):
    repo, sid, aid, _ = _make(s)
    AF.tap(repo, aid, 501, "ada", NOW)
    with pytest.raises(ValidationFailure):
        st.regenerate(s, "tola", OWNER, aid)
    with pytest.raises(ValidationFailure):
        st.edit_questions(s, "tola", OWNER, aid, [{"concept": "Idea 1", "type": "fill_in_the_gap", "text": "t", "correct": "an", "explanation": "e"}])


def test_create_now_only_for_a_finished_class_without_an_assignment(s):
    sid, _lid = _class(s)
    key = st.create_now(s, "tola", MOD, G, sid)
    assert key
    repo = cs.SqlClassRepo(s)
    s.commit()
    repo.create_assignment(repo.session(sid), 1, None, {}, [], "draft", NOW, "system")
    with pytest.raises(ValidationFailure):
        st.create_now(s, "tola", MOD, G, sid)
    with pytest.raises(Exception):
        st.create_now(s, "tola", EDITOR, G, sid)


def test_the_assignments_page_and_the_overview_numbers_read_real_rows(s):
    repo, sid, aid, _ = _make(s)
    AF.tap(repo, aid, 501, "ada", NOW)
    ov = st.overview(s, NOW)
    g = next(x for x in ov if x["chat"].chat_id == G)
    assert g["items"][0]["tapped"] == 1 and g["items"][0]["chosen"] == 3 and g["table"]
    d = st.detail(s, aid)
    assert len(d["questions"]) == 3 and d["touched"] and "Idea" in d["json"]
    c = st.assign_counts(s, NOW)
    assert c["assign_total"] == 1 and c["assign_open"] == 1 and c["assign_overdue"] == 0
    later = st.assign_counts(s, NOW + timedelta(days=3))
    assert later["assign_overdue"] == 1 and later["assign_undelivered"] == 1
