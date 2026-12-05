"""N2 tests that need only the standard library (no FastAPI/SQLAlchemy/aiogram/Postgres/Redis)."""
import json

import pytest

from app.core.dedup import UpdateDeduplicator
from app.core.errors import GENERIC_MESSAGE, RetryableError, ValidationFailure
from app.core.kv import InMemoryKV, kv_lock
from app.core.messaging import TELEGRAM_MAX_MESSAGE, callback_fits, escape_html, split_message
from app.core.ratelimit import SendRateLimiter
from app.core.security import secret_matches
from app.learning_engine import placement as pl
from app.learning_engine.placement_bank import BANK
from app.learning_engine.placement_flow import PlacementFlow
from app.users import validation as v
from bots.student_bot import callbacks as cb, keyboards as kb, templates as tpl
from bots.telegram_sender import TelegramSender, classify_telegram_error


# ------------------------------------------------------------ message splitting / escaping
def test_long_text_is_split_and_never_exceeds_4096():
    text = "\n".join(f"line {i} " + "word " * 40 for i in range(300))
    chunks = split_message(text)
    assert len(chunks) > 1 and all(len(c) <= TELEGRAM_MAX_MESSAGE for c in chunks)


def test_split_measures_length_after_escaping():
    text = "&" * 5000                      # each & becomes &amp; (5 chars)
    chunks = split_message(text)
    assert all(len(c) <= TELEGRAM_MAX_MESSAGE for c in chunks)
    assert "".join(c.replace("&amp;", "&") for c in chunks).count("&") == 5000


def test_single_word_longer_than_limit_is_hard_cut():
    chunks = split_message("x" * 10000)
    assert all(len(c) <= TELEGRAM_MAX_MESSAGE for c in chunks) and sum(len(c) for c in chunks) == 10000


def test_short_text_is_one_chunk_and_html_is_escaped():
    assert split_message("a < b & c") == ["a &lt; b &amp; c"]
    assert escape_html('<script>"x"</script>') == "&lt;script&gt;&quot;x&quot;&lt;/script&gt;"


def test_trusted_html_mode_keeps_tags():
    assert split_message("<b>hi</b>", escape=False) == ["<b>hi</b>"]


# ------------------------------------------------------------ KV, lock, dedup, rate limit
async def test_kv_nx_ttl_and_incr():
    now = [0.0]
    kv = InMemoryKV(clock=lambda: now[0])
    assert await kv.set("a", "1", ex=5, nx=True) and not await kv.set("a", "2", nx=True)
    now[0] = 6
    assert await kv.get("a") is None and await kv.set("a", "3", nx=True)
    assert [await kv.incr("n", ex=2) for _ in range(3)] == [1, 2, 3]
    now[0] = 9
    assert await kv.incr("n", ex=2) == 1


async def test_lock_is_exclusive_and_released():
    kv = InMemoryKV()
    async with kv_lock(kv, "x") as first:
        async with kv_lock(kv, "x") as second:
            assert first is True and second is False
    async with kv_lock(kv, "x") as again:
        assert again is True


async def test_duplicate_update_id_is_processed_once():
    d = UpdateDeduplicator(InMemoryKV(), "student")
    assert await d.claim(10) is True
    assert await d.claim(10) is False          # in flight
    await d.complete(10)
    assert await d.claim(10) is False          # done
    assert await d.claim(11) is True


async def test_released_update_can_be_retried():
    d = UpdateDeduplicator(InMemoryKV(), "student")
    await d.claim(5)
    await d.release(5)
    assert await d.claim(5) is True


async def test_rate_limiter_spaces_messages_to_one_per_second_per_chat():
    clock = [1000.2]
    slept = []

    async def sleep(s):
        slept.append(s)
        clock[0] += s

    rl = SendRateLimiter(InMemoryKV(), clock=lambda: clock[0], sleep=sleep)
    await rl.acquire(1)
    await rl.acquire(1)                        # same second, same chat -> must wait for the next second
    assert len(slept) == 1 and 0.8 <= slept[0] <= 0.9
    await rl.acquire(2)                        # different chat is independent


async def test_rate_limiter_gives_up_with_retryable_error():
    async def sleep(s):
        pass

    rl = SendRateLimiter(InMemoryKV(), clock=lambda: 1000.0, sleep=sleep, max_wait_seconds=2.0, global_per_second=0)
    with pytest.raises(RetryableError):
        await rl.acquire(1)


def test_webhook_secret_check_fails_closed():
    assert secret_matches("s3", "s3")
    assert not secret_matches("s3", "wrong") and not secret_matches("s3", None)
    assert not secret_matches("", "") and not secret_matches("", None)


# ------------------------------------------------------------ sender
class Boom(Exception):
    pass


def _err(name, text="", **attrs):
    cls = type(name, (Exception,), {})
    e = cls(text)
    for k, val in attrs.items():
        setattr(e, k, val)
    return e


class FakeBot:
    def __init__(self, fail=None):
        self.sent, self.fail = [], list(fail or [])

    async def send_message(self, chat_id, text, **kw):
        if self.fail:
            raise self.fail.pop(0)
        self.sent.append(text)
        return type("M", (), {"message_id": len(self.sent)})()

    async def edit_message_text(self, text, **kw):
        if self.fail:
            raise self.fail.pop(0)
        self.sent.append(text)


def _sender(bot, on_unreachable=None, sleeps=None):
    async def sleep(s):
        if sleeps is not None:
            sleeps.append(s)

    return TelegramSender(bot, SendRateLimiter(InMemoryKV(), global_per_second=1000, chat_per_second=1000, sleep=sleep),
                          on_unreachable, sleep=sleep)


def test_error_classification():
    assert classify_telegram_error(_err("TelegramRetryAfter", retry_after=3)).retry_after == 3
    assert classify_telegram_error(_err("TelegramForbiddenError", "Forbidden: bot was blocked by the user")).kind == "unreachable"
    assert classify_telegram_error(_err("TelegramBadRequest", "message is not modified")).kind == "not_modified"
    assert classify_telegram_error(_err("TelegramBadRequest", "chat not found")).kind == "unreachable"
    assert classify_telegram_error(Boom("x")).kind == "other"


async def test_sender_splits_and_attaches_keyboard_to_last_chunk_only():
    bot = FakeBot()
    marks = []
    orig = bot.send_message

    async def spy(chat_id, text, **kw):
        marks.append(kw.get("reply_markup"))
        return await orig(chat_id, text, **kw)

    bot.send_message = spy
    res = await _sender(bot).send_text(1, ("lorem ipsum " * 1000), reply_markup="KB")
    assert res.delivered and len(bot.sent) > 1 and all(len(m) <= 4096 for m in bot.sent)
    assert marks[-1] == "KB" and all(m is None for m in marks[:-1])


async def test_sender_honours_retry_after():
    sleeps = []
    bot = FakeBot([_err("TelegramRetryAfter", retry_after=2)])
    res = await _sender(bot, sleeps=sleeps).send_text(1, "hi")
    assert res.delivered and sleeps == [2.5] and bot.sent == ["hi"]


async def test_blocked_user_is_unreachable_not_an_exception():
    flagged = []

    async def mark(chat_id):
        flagged.append(chat_id)

    bot = FakeBot([_err("TelegramForbiddenError", "Forbidden: bot was blocked by the user")])
    res = await _sender(bot, mark).send_text(42, "hi")
    assert not res.delivered and res.unreachable and flagged == [42]


async def test_unknown_telegram_error_propagates_for_the_error_handler():
    with pytest.raises(Boom):
        await _sender(FakeBot([Boom("x")])).send_text(1, "hi")


async def test_edit_not_modified_is_ignored():
    res = await _sender(FakeBot([_err("TelegramBadRequest", "Bad Request: message is not modified")])).edit_text(1, 7, "same")
    assert res.delivered


# ------------------------------------------------------------ placement
def test_bank_integrity():
    ids = [q.id for q in BANK]
    assert len(ids) == len(set(ids))
    for level in range(1, 6):
        assert sum(q.level == level for q in BANK) >= 6
    for q in BANK:
        assert len(q.options) == 4 and len({o.lower() for o in q.options}) == 4
        assert 0 <= q.answer < 4 and q.prompt.strip()


def _run(policy, seed=1):
    st = pl.PlacementState(seed=seed)
    while (q := pl.advance(st)) is not None:
        pos = st.current_order.index(q.answer)
        pl.record_answer(st, pos if policy(q) else pl.NOT_SURE)
    return pl.compute_result(st.answers), st


@pytest.mark.parametrize("known_up_to,expected", [(0, 1), (2, 2), (3, 3), (4, 4), (5, 5)])
def test_placement_ends_at_a_sensible_level(known_up_to, expected):
    for seed in (1, 2, 3):
        result, st = _run(lambda q: q.level <= known_up_to, seed)
        assert result.level == expected and result.provisional is True
        assert len(st.answers) == pl.QUESTION_COUNT


def test_difficulty_moves_up_after_correct_and_down_after_wrong():
    assert pl.target_level([]) == 3
    assert pl.target_level([pl.AnswerRecord("x", 3, True)]) == 4
    assert pl.target_level([pl.AnswerRecord("x", 3, False)]) == 2
    assert pl.target_level([pl.AnswerRecord("x", 5, True)]) == 5
    assert pl.target_level([pl.AnswerRecord("x", 1, False)]) == 1


def test_one_lucky_guess_cannot_lift_a_weak_learner():
    lucky = iter([True] + [False] * 9)
    result, _ = _run(lambda q: next(lucky))
    assert result.level == 1


def test_no_question_is_asked_twice_and_state_round_trips():
    result, st = _run(lambda q: True)
    assert len({a.qid for a in st.answers}) == pl.QUESTION_COUNT
    assert pl.PlacementState.from_dict(json.loads(json.dumps(st.to_dict()))) == st


async def test_flow_is_stateless_double_tap_safe_and_validates():
    kv = InMemoryKV()
    flow = PlacementFlow(kv)
    first = await flow.start(7)
    assert (await PlacementFlow(kv).start(7)) == first            # another "process" resumes the same question
    step = await flow.answer(7, 1, 0)
    assert step.prompt.number == 2
    assert (await flow.answer(7, 1, 0)).prompt.number == 2        # double tap: no double scoring
    with pytest.raises(ValidationFailure):
        await flow.answer(7, 9, 0)                                # button from the future
    with pytest.raises(ValidationFailure):
        await flow.answer(999, 1, 0)                              # no session


async def test_flow_finishes_with_a_provisional_result():
    flow = PlacementFlow(InMemoryKV())
    await flow.start(1)
    step = None
    for n in range(1, 11):
        step = await flow.answer(1, n, pl.NOT_SURE)
    assert step.finished and step.result.level == 1 and step.result.provisional


# ------------------------------------------------------------ preferences, buttons, templates
def test_delivery_time_and_timezone_validation():
    assert str(v.parse_delivery_time("08:30")) == "08:30:00" and str(v.parse_delivery_time("2100")) == "21:00:00"
    for bad in ("", "25:00", "8", "ab:cd", "08:60", "08:00:00"):
        with pytest.raises(ValidationFailure):
            v.parse_delivery_time(bad)
    assert v.validate_timezone("Africa/Lagos") == "Africa/Lagos"
    for bad in ("Mars/Base", "../etc/passwd", ""):
        with pytest.raises(ValidationFailure):
            v.validate_timezone(bad)


def test_daily_words_never_exceed_the_limit():
    assert v.daily_word_options(5) == [1, 2, 3, 4, 5]
    assert v.validate_daily_word_count(5, 5) == 5
    for bad in (0, 6, -1, True):
        with pytest.raises(ValidationFailure):
            v.validate_daily_word_count(bad, 5)


def test_every_button_fits_the_64_byte_limit():
    from datetime import time

    boards = [kb.placement_start(), kb.placement_question(99), kb.main_menu(True),
              kb.level(False), kb.settings_menu(True), kb.delivery_time_picker(time(8, 0)),
              kb.timezone_picker("Africa/Lagos"), kb.daily_words_picker(5, 10)]
    for board in boards:
        assert all(callback_fits(d) for d in kb.all_data(board))
    with pytest.raises(ValueError):
        cb.build("x" * 80)


def test_production_menu_lists_only_built_features():
    prod = " ".join(b.text for row in kb.main_menu(False) for b in row)
    dev = " ".join(b.text for row in kb.main_menu(True) for b in row)
    assert "coming soon" not in prod and "coming soon" not in dev     # N5 built Upgrade: nothing is "coming soon" any more
    assert "Go Pro" in prod and "Go Pro" in dev


def test_templates_escape_dynamic_values():
    from app.learning_engine.placement_flow import PlacementPrompt

    text = tpl.placement_question(PlacementPrompt(1, 10, "<b>x</b> & y", ("<i>", "b", "c", "d")))
    assert "<b>x</b>" not in text and "&lt;b&gt;x&lt;/b&gt;" in text and "&lt;i&gt;" in text
    assert tpl.suspended_text("@help<me>").count("<me>") == 0
    assert GENERIC_MESSAGE
