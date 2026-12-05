"""Phase 6 tests that need PostgreSQL (TEST_DATABASE_URL_SYNC). Written with the code; NOT run in the build sandbox (no SQLAlchemy or Postgres
there), so run them in CI before relying on the SQL layer: `pytest -m db tests/test_cm6_db.py`.
The flow is covered without a database in test_cm6_pure.py; these check that the SQL does the same on real rows: a sound is stored and read back
whole, two live sounds cannot share an IPA, a lesson's session and day are created together, a cut-off lesson's place is saved once and its
carried lesson is marked continued, a lesson cancelled before it began hands the carried one back, the widened constraints accept 'sound' posts
and 'audio' messages, and a role check plus an audit entry guard every dashboard action."""
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import delete, func, inspect, select

from app.cm import channel_store as chs
from app.cm import class_rules as K
from app.cm import constants as C
from app.cm import group_store as gs
from app.cm import session_flow as sflow
from app.cm import sound_content as sc
from app.cm import sound_rules as SR
from app.cm import sound_store as st
from app.cm import store
from app.core.errors import ValidationFailure
from app.database.models import AdminAuditLog, CmChat, CmGroupSettings, CmSession
from app.database.models.cm_channel_models import CmPost
from app.database.models.cm_session_models import CmSessionMessage
from app.database.models.cm_sound_models import CmSound, CmSoundDay, CmSoundProgress
from tests.test_cm6_pure import sound, with_audio

pytestmark = pytest.mark.db
OWNER, EDITOR, MOD = C.OWNER, C.EDITOR, C.MODERATOR
G = C.GROUP_ID
NOW = datetime(2026, 11, 9, 12, 15, tzinfo=timezone.utc)
DAY = date(2026, 11, 9)


@pytest.fixture
def s(factory):
    with factory() as session:
        store.seed_chats(session)
        gs.seed_group_settings(session)
        row = session.get(CmGroupSettings, G)
        row.ready, row.state, row.active = True, "ok", True
        session.get(CmChat, G).timezone = "Africa/Lagos"
        session.execute(delete(CmSound))
        session.commit()
        yield session
        session.rollback()
        session.execute(delete(CmSound))
        session.commit()


def _approved(s, content=None, actor="tola"):
    row = chs.create_item(s, actor, OWNER, "sound", content or with_audio())
    chs.approve_item(s, actor, OWNER, "sound", row.id, "the pronunciation guide")
    s.commit()
    return row.id


def _plan(s, sound_id, carry=None):
    row = s.get(CmSound, sound_id)
    return K.assemble(sc.to_lesson(chs.content_of("sound", row)), carry)


def test_the_migration_head_has_the_sound_tables_and_the_widened_constraints(s):
    insp = inspect(s.get_bind())
    assert {"cm_sounds", "cm_sound_progress", "cm_sound_days"} <= set(insp.get_table_names())
    s.add(CmPost(chat_id=C.CHANNEL_ID, content_type="sound", content_id=1, post_date=DAY, status="running", parts_total=6))   # 'sound' is allowed
    s.flush()
    sid = s.scalar(select(CmSession.id).limit(1))
    if sid is None:
        s.add(CmSession(chat_id=G, kind="sound", day=DAY, status="scheduled", title="t", plan={}, cursor={}, settings={}, is_test=False, created_by="x"))
        s.flush()
        sid = s.scalar(select(CmSession.id).limit(1))
    s.add(CmSessionMessage(session_id=sid, msg_key="1:s0.c0.audio1:1", kind="audio", text="cap", payload={"audio": "FILE"}, status="pending"))
    s.flush()                                                                                                                                # 'audio' is allowed


def test_a_sound_is_stored_whole_and_read_back_in_the_same_shape(s):
    content = with_audio()
    row = chs.create_item(s, "tola", OWNER, "sound", content)
    s.commit()
    back = chs.content_of("sound", s.get(CmSound, row.id))
    assert back == sc.clean_sound(content) and row.norm_key == "θ" and row.status in ("draft", "flagged")
    assert chs.SqlRepo(s).__class__ and sc.main_audio(back) == "FILE-SOUND"


def test_two_live_sounds_cannot_share_an_ipa_but_an_old_published_one_does_not_block(s):
    chs.create_item(s, "tola", OWNER, "sound", sound())
    s.commit()
    with pytest.raises(ValidationFailure):
        chs.create_item(s, "tola", OWNER, "sound", sound(name="Same sound, other name"))
    s.rollback()
    first = s.scalar(select(CmSound))
    first.status = "published"
    s.commit()
    chs.create_item(s, "tola", OWNER, "sound", sound(name="Voiceless th again"))
    s.commit()
    assert s.scalar(select(func.count()).select_from(CmSound)) == 2


def test_an_unfinished_sound_cannot_be_approved(s):
    row = chs.create_item(s, "tola", OWNER, "sound", sound(production=""))
    s.commit()
    with pytest.raises(ValidationFailure):
        chs.approve_item(s, "tola", OWNER, "sound", row.id, "checked")


def test_opening_a_lesson_creates_the_session_the_day_and_the_start_job_together_and_marks_the_carried_lesson(s):
    sid = _approved(s)
    repo = st.SqlSoundRepo(s)
    plan = _plan(s, sid)
    sess = repo.open_lesson(G, DAY, sid, None, plan, {"lock": False, "sound_lesson": True}, plan["title"], NOW, NOW)
    row = s.get(CmSession, sess)
    day = s.scalar(select(CmSoundDay))
    assert row.kind == "sound" and row.settings["time_limit_minutes"] == 180 and day.session_id == sess and day.sound_id == sid and day.outcome == ""
    with pytest.raises(sflow.SessionBlocked):                                                  # one live session per group
        repo.open_lesson(G, DAY + timedelta(days=1), sid, None, plan, {}, plan["title"], NOW, NOW)
    s.rollback()
    assert repo.live_session(G).id == sess and repo.post_sound_id(DAY) is None


def test_a_cut_off_lesson_saves_its_place_once_and_the_carried_lesson_is_marked_continued(s):
    sid = _approved(s)
    repo = st.SqlSoundRepo(s)
    plan = _plan(s, sid)
    a = repo.open_lesson(G, DAY, sid, None, plan, {}, plan["title"], NOW, NOW)
    cut = SR.progress_after("unfinished", plan, {"phase": "ask", "sec": 1, "con": 0, "att": 1}, carried_continuations=None, max_continuations=2)
    s.get(CmSession, a).status = "unfinished"
    s.commit()
    day = repo.sound_day(G, DAY)
    repo.close_lesson(day.id, a, "unfinished", cut, "Voiceless th", sid, None, NOW)
    repo.close_lesson(day.id, a, "unfinished", cut, "Voiceless th", sid, None, NOW)           # a second close changes nothing
    rows = s.scalars(select(CmSoundProgress)).all()
    assert len(rows) == 1 and (rows[0].status, rows[0].completed_sections, rows[0].stopped_at_section) == ("pending", 1, 2)
    assert rows[0].remaining["topic"] == "Voiceless th" and rows[0].remaining["sections"]
    assert repo.pending_progress(G).id == rows[0].id and st.waiting(s)[0]["stopped_at"] == 2
    # the next day carries it first
    carry = SR.carry_of(repo.pending_progress(G).topic, repo.pending_progress(G).remaining)
    plan2 = K.assemble(sc.to_lesson(chs.content_of("sound", s.get(CmSound, sid))), carry)
    b = repo.open_lesson(G, DAY + timedelta(days=1), sid, rows[0].id, plan2, {}, plan2["title"], NOW, NOW)
    s.expire_all()
    assert s.get(CmSoundProgress, rows[0].id).status == "continued" and s.get(CmSoundProgress, rows[0].id).continued_in_session_id == b
    assert repo.pending_progress(G) is None


def test_a_lesson_cancelled_before_it_began_gives_the_carried_lesson_back(s):
    sid = _approved(s)
    repo = st.SqlSoundRepo(s)
    plan = _plan(s, sid)
    first = repo.open_lesson(G, DAY, sid, None, plan, {}, plan["title"], NOW, NOW)
    s.get(CmSession, first).status = "unfinished"
    s.commit()
    cut = SR.progress_after("unfinished", plan, {"phase": "ask", "sec": 1, "con": 0, "att": 1}, carried_continuations=None, max_continuations=2)
    repo.close_lesson(repo.sound_day(G, DAY).id, first, "unfinished", cut, "Voiceless th", sid, None, NOW)
    pid = s.scalar(select(CmSoundProgress.id))
    carry = SR.carry_of("Voiceless th", repo.progress(pid).remaining)
    plan2 = K.assemble(None, carry)
    second = repo.open_lesson(G, DAY + timedelta(days=1), None, pid, plan2, {}, plan2["title"], NOW, NOW)
    s.get(CmSession, second).status = "cancelled"
    s.commit()
    repo.close_lesson(repo.sound_day(G, DAY + timedelta(days=1)).id, second, "cancelled", None, "x", None, pid, NOW)
    s.expire_all()
    assert s.get(CmSoundProgress, pid).status == "pending" and s.get(CmSoundProgress, pid).continued_in_session_id is None


def test_the_unclosed_lessons_are_found_once_the_session_has_ended(s):
    sid = _approved(s)
    repo = st.SqlSoundRepo(s)
    plan = _plan(s, sid)
    a = repo.open_lesson(G, DAY, sid, None, plan, {}, plan["title"], NOW, NOW)
    assert repo.unclosed_lessons() == []
    s.get(CmSession, a).status = "done"
    s.commit()
    assert [d.session_id for d, _ in repo.unclosed_lessons()] == [a]
    repo.close_lesson(repo.sound_day(G, DAY).id, a, "done", SR.progress_after("done", plan, {}, carried_continuations=None, max_continuations=2), "t", sid, None, NOW)
    assert repo.unclosed_lessons() == [] and s.scalar(select(CmSoundProgress.status)) == "finished"


def test_dashboard_actions_check_the_role_and_write_an_audit_entry(s):
    sid = _approved(s)
    for fn in (lambda: st.start_lesson_now(s, "x", EDITOR, G, sid), lambda: st.continue_lesson(s, "x", EDITOR, 1), lambda: st.drop_progress(s, "x", EDITOR, 1),
               lambda: st.set_lesson_paused(s, "x", EDITOR, G, True)):
        with pytest.raises(ValidationFailure) as exc:
            fn()
        assert "permission" in str(exc.value).lower()
    key = st.start_lesson_now(s, "tola", MOD, G, sid)
    s.commit()
    assert key.startswith(f"{G}:") and s.scalar(select(func.count()).select_from(AdminAuditLog).where(AdminAuditLog.action == "cm.sound.start_now")) == 1
    st.set_lesson_paused(s, "tola", OWNER, G, True)
    s.commit()
    assert store.effective(s, G, NOW)["sound.paused"] is True


def test_start_now_refuses_an_unfinished_sound_and_a_group_that_is_busy(s):
    draft = chs.create_item(s, "tola", OWNER, "sound", sound(production="")).id
    s.commit()
    with pytest.raises(ValidationFailure):
        st.start_lesson_now(s, "tola", OWNER, G, draft)
    ok = _approved(s, sound(name="Voiced th", ipa="/ð/", voicing="voiced"))
    repo = st.SqlSoundRepo(s)
    plan = _plan(s, ok)
    repo.open_lesson(G, DAY, ok, None, plan, {}, plan["title"], NOW, NOW)
    with pytest.raises(ValidationFailure):
        st.start_lesson_now(s, "tola", OWNER, G, ok)


def test_choices_lists_only_sounds_that_can_be_taught_and_counts_are_empty_without_a_group(s):
    ok = _approved(s)
    chs.create_item(s, "tola", OWNER, "sound", sound(name="Voiced th", ipa="/ð/", voicing="voiced", production=""))
    s.commit()
    assert [c["id"] for c in st.choices(s)] == [ok]
    c = st.sound_counts(s, NOW)
    assert c.get("sound_groups") == 1 and c["sound_waiting"] == 0 and c["sound_dropped"] == 0
