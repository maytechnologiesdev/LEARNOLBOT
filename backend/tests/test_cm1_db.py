"""Phase 1 tests that need PostgreSQL (TEST_DATABASE_URL_SYNC). Written with the code; NOT run in the build sandbox
(no SQLAlchemy or Postgres there), so run them in CI before relying on the SQL layer: `pytest -m db tests/test_cm1_db.py`.
The posting flow itself is covered without a database in test_cm1_flow_pure.py; these check that SqlRepo and the admin
operations do the same thing on real rows."""
import asyncio
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.cm import channel_flow as flow
from app.cm import channel_store as cs
from app.cm import constants as C
from app.cm import jobs, store
from app.core.errors import ValidationFailure
from app.database.models import AdminAuditLog, CmAlert, CmChat, CmJob
from app.database.models.cm_channel_models import CmPost, CmPostPart, CmWord
from tests.test_cm1_pure import IDIOM, WORD

pytestmark = pytest.mark.db
OWNER, EDITOR, MOD = C.OWNER, C.EDITOR, C.MODERATOR
NOW = datetime(2026, 11, 7, 5, 0, tzinfo=timezone.utc)                      # 06:00 in Lagos


@pytest.fixture
def s(factory):
    with factory() as session:
        store.seed_chats(session)
        store.set_chat_timezone(session, "web:owner", OWNER, C.CHANNEL_ID, "Africa/Lagos")
        session.commit()
        yield session
        session.rollback()


def _approved(s, data=WORD, kind="word"):
    row = cs.create_item(s, "web:ed", EDITOR, kind, data)
    assert row.status == "flagged"                                          # no validation source: it waits for an admin
    cs.approve_item(s, "web:ed", EDITOR, kind, row.id, "Oxford Learner's Dictionaries")
    s.commit()
    return row


def test_new_item_is_checked_and_flagged_until_an_admin_approves_it(s):
    row = cs.create_item(s, "web:ed", EDITOR, "word", WORD)
    assert row.status == "flagged" and "No validation source" in row.flag_reason and row.norm_key == "eloquent"
    cs.approve_item(s, "web:ed", EDITOR, "word", row.id, "dictionary")
    assert row.status == "approved" and row.approved_by == "web:ed" and row.validation["manual_approval"]["checked_against"] == "dictionary"
    actions = [a.action for a in s.scalars(select(AdminAuditLog).where(AdminAuditLog.action.like("cm.channel.%")))]
    assert {"cm.channel.create", "cm.channel.approve"} <= set(actions)


def test_incomplete_content_cannot_be_approved_and_a_moderator_cannot_edit(s):
    row = cs.create_item(s, "web:ed", EDITOR, "word", {**WORD, "definition": ""})
    with pytest.raises(ValidationFailure):
        cs.approve_item(s, "web:ed", EDITOR, "word", row.id, "dictionary")
    with pytest.raises(ValidationFailure):
        cs.create_item(s, "web:mod", MOD, "word", WORD)


def test_a_duplicate_live_word_is_refused_by_the_code_and_by_the_database(s):
    cs.create_item(s, "web:ed", EDITOR, "word", WORD)
    with pytest.raises(ValidationFailure):
        cs.create_item(s, "web:ed", EDITOR, "word", {**WORD, "word": "ELOQUENT "})
    s.add(CmWord(word="x", norm_key="eloquent", extra_meanings=[], common_mistakes=[], synonyms=[], antonyms=[], related_words=[],
                 confusable_words=[], grammar_forms={}, examples=[]))
    with pytest.raises(IntegrityError):
        s.flush()


def test_editing_an_approved_item_sends_it_back_for_approval(s):
    row = _approved(s)
    cs.update_item(s, "web:ed", EDITOR, "word", row.id, {**WORD, "definition": "A changed definition."})
    assert row.status == "flagged" and row.approved_by is None


def test_schedule_blocks_a_repeat_a_double_booking_and_a_past_date(s):
    a = _approved(s)
    today = date(2026, 11, 7)
    with pytest.raises(ValidationFailure):
        cs.schedule_item(s, "web:ed", EDITOR, "word", a.id, today - timedelta(days=30))
    cs.schedule_item(s, "web:ed", EDITOR, "word", a.id, today + timedelta(days=2)); s.commit()
    b = _approved(s, {**WORD, "word": "lucid"})
    with pytest.raises(ValidationFailure):
        cs.schedule_item(s, "web:ed", EDITOR, "word", b.id, today + timedelta(days=2))


def test_pause_resume_never_masks_a_higher_pause(s):
    assert cs.set_pause(s, "web:mod", MOD, "word", True) is True
    assert store.effective(s, C.CHANNEL_ID)["channel.word_of_day.paused"] is True
    store.set_setting(s, "web:owner", OWNER, "paused", True, None)          # the Owner's global pause
    assert cs.set_pause(s, "web:mod", MOD, "all", True) is True
    assert cs.set_pause(s, "web:mod", MOD, "all", False) is True            # still paused: the global one holds
    assert cs.set_pause(s, "web:mod", MOD, "word", False) is True


def test_a_whole_word_post_through_sql_repo(s):
    row = _approved(s)
    repo = cs.SqlRepo(s)

    class Gw:
        sent = []

        async def bot_rights(self, chat_id):
            return flow.BotRights("ok")

        async def webhook_info(self):
            return {"url": "https://x"}

        async def send_text(self, chat_id, text):
            self.sent.append(text)
            return 100 + len(self.sent)

        async def send_audio(self, *a):
            raise AssertionError

        async def send_poll(self, chat_id, q, o, c, e):
            self.sent.append(q)
            return 100 + len(self.sent)

    gw = Gw()

    async def nosleep(_):
        return None
    handlers = flow.make_handlers(lambda: _Ctx(repo), gw, lambda: NOW, nosleep)
    flow.plan(repo, NOW - timedelta(minutes=1))
    t = NOW - timedelta(minutes=1)
    for _ in range(15):
        t += timedelta(minutes=1)
        flow.plan(repo, t)
        asyncio.run(jobs.run_due(store.SqlJobStore(s), lambda *a: None, t, handlers=handlers))
    post = s.scalar(select(CmPost))
    assert post.status == "completed" and len(gw.sent) == 6
    assert s.get(CmWord, row.id).status == "published"
    assert s.scalars(select(CmPostPart).where(CmPostPart.status == "sent")).all().__len__() == 6


class _Ctx:
    def __init__(self, repo):
        self.repo = repo

    def __enter__(self):
        return self.repo

    def __exit__(self, *a):
        return False


def test_the_unique_index_allows_one_post_per_chat_type_and_day(s):
    row = _approved(s)
    repo = cs.SqlRepo(s)
    item = flow.ItemView(row.id, "word", "eloquent", row.norm_key, "approved", None, cs.content_of("word", row), None)
    from app.cm import channel_posts as posts
    plan = posts.build_parts("word", item.content, 120)
    first = repo.create_post(C.CHANNEL_ID, "word", date(2026, 11, 7), NOW, item, plan, "auto", "bot")
    assert first is not None
    assert repo.create_post(C.CHANNEL_ID, "word", date(2026, 11, 7), NOW, item, plan, "auto", "bot") is None


def test_stop_and_retry(s):
    row = _approved(s)
    repo = cs.SqlRepo(s)
    item = flow.ItemView(row.id, "word", "eloquent", row.norm_key, "approved", None, cs.content_of("word", row), None)
    from app.cm import channel_posts as posts
    pid = repo.create_post(C.CHANNEL_ID, "word", date(2026, 11, 7), NOW, item, posts.build_parts("word", item.content, 120), "auto", "bot")
    cs.stop_post(s, "web:ed", EDITOR, pid)
    assert s.get(CmPost, pid).status == "stopped"
    assert all(p.status == "cancelled" for p in s.scalars(select(CmPostPart).where(CmPostPart.post_id == pid)))
    with pytest.raises(ValidationFailure):
        cs.retry_post(s, "web:ed", EDITOR, pid)                              # only a failed post can be retried
    repo.fail_post(pid, "x", NOW)                                            # no-op: it is not running
    s.get(CmPost, pid).status = "failed"
    s.execute(CmPostPart.__table__.update().where(CmPostPart.post_id == pid).values(status="pending"))
    cs.retry_post(s, "web:ed", EDITOR, pid)
    assert s.get(CmPost, pid).status == "running"
    assert s.scalar(select(CmJob).where(CmJob.kind == flow.KIND_PART)) is not None


def test_channel_counts_and_upcoming_do_not_crash_on_an_empty_bank(s):
    assert cs.channel_counts(s)["runway_word"] == 0
    assert cs.upcoming(s)
    _approved(s)
    assert cs.channel_counts(s)["runway_word"] == 1


def test_claim_is_atomic_and_every_message_has_its_key(s):
    row = _approved(s)
    repo = cs.SqlRepo(s)
    item = flow.ItemView(row.id, "word", "eloquent", row.norm_key, "approved", None, cs.content_of("word", row), None)
    from app.cm import channel_posts as posts
    pid = repo.create_post(C.CHANNEL_ID, "word", date(2026, 11, 7), NOW, item, posts.build_parts("word", item.content, 120), "auto", "bot")
    parts = list(s.scalars(select(CmPostPart).where(CmPostPart.post_id == pid).order_by(CmPostPart.part_no)))
    assert parts[1].idempotency_key == f"{C.CHANNEL_ID}:2026-11-07:word.p2.1"
    assert repo.claim(parts[1].id) is True and repo.claim(parts[1].id) is False


def test_a_message_the_bot_lost_track_of_is_not_sent_again_and_can_be_settled_by_an_admin(s):
    row = _approved(s)
    repo = cs.SqlRepo(s)
    item = flow.ItemView(row.id, "word", "eloquent", row.norm_key, "approved", None, cs.content_of("word", row), None)
    from app.cm import channel_posts as posts
    pid = repo.create_post(C.CHANNEL_ID, "word", date(2026, 11, 7), NOW, item, posts.build_parts("word", item.content, 120), "auto", "bot")
    piece = s.scalar(select(CmPostPart).where(CmPostPart.post_id == pid, CmPostPart.part_no == 1))
    repo.claim(piece.id)                                                     # 'sending', then the process dies
    assert repo.next_part(pid) == 1                                          # still visible to the sender, which marks it unconfirmed
    repo.mark(piece.id, "unconfirmed", error="lost track")
    assert repo.next_part(pid) == 2 and repo.post(pid).sent_parts == 1       # the continuation is next; an unconfirmed message counts as out
    cs.resolve_piece(s, "web:ed", EDITOR, piece.id, "arrived")
    assert s.get(CmPostPart, piece.id).status == "sent"
