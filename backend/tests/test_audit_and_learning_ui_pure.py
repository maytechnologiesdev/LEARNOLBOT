"""Stdlib-only tests: audit formatting, clocks, keyboards/templates safety, and a no-leak guard over the source."""
import pathlib
import re
import uuid
from datetime import datetime, time, timezone

from app.incidents.format import ErrorRow, detail_text, fmt_time, list_line, summary_text
from app.learning_engine.clock import in_delivery_slot, local_date, past_delivery_time
from bots.student_bot import learning_keyboards as lk
from bots.student_bot import learning_templates as lt

ROOT = pathlib.Path(__file__).parents[2]


def _row(**over):
    base = dict(event_id="3f2b8c1e-aaaa-bbbb-cccc-000000000000", incident_id="i1",
                occurred_at=datetime(2026, 11, 2, 15, 30, 5, tzinfo=timezone.utc), severity="error", service="bot",
                issue="KeyError: <b>boom</b>", exception_type="KeyError", activity="pressed a button: answering a quiz question",
                telegram_id=555, user_message="Something went wrong on our side.", correlation_id="abc123", occurrences=3)
    return ErrorRow(**{**base, **over})


def test_time_shows_local_and_utc():
    out = fmt_time(datetime(2026, 11, 2, 15, 30, tzinfo=timezone.utc))
    assert "16:30" in out and "15:30 UTC" in out and "02 Nov 2026" in out


def test_list_line_has_time_issue_user_activity_and_escapes():
    out = list_line(_row())
    assert "02 Nov 2026" in out and "user 555" in out and "answering a quiz question" in out and "3f2b8c1e" in out
    assert "<b>boom</b>" not in out and "&lt;b&gt;boom" in out


def test_detail_has_every_audit_field_and_trims_traceback():
    out = detail_text(_row(traceback="x" * 5000 + "TAIL"), max_tb=100)
    for needle in ("When:", "Issue:", "User: 555", "Was doing:", "Shown to user:", "Correlation ID", "TAIL"):
        assert needle in out
    assert len(out) < 1000
    assert "no user" in list_line(_row(telegram_id=None))


def test_summary_text():
    assert "3 (2 users affected)" in summary_text(3, 2, 1, [("KeyError", 3)])


def test_delivery_slot_uses_learner_local_time():
    now = datetime(2026, 11, 2, 7, 5, tzinfo=timezone.utc)          # 08:05 in Lagos (UTC+1)
    assert in_delivery_slot(now, "Africa/Lagos", time(8, 0)) and not in_delivery_slot(now, "UTC", time(8, 0))
    assert not in_delivery_slot(datetime(2026, 11, 2, 7, 20, tzinfo=timezone.utc), "Africa/Lagos", time(8, 0))
    assert past_delivery_time(now, "Africa/Lagos", time(8, 0)) and not past_delivery_time(now, "Africa/Lagos", time(9, 0))
    late = datetime(2026, 11, 2, 23, 30, tzinfo=timezone.utc)
    assert str(local_date(late, "Africa/Lagos")) == "2026-11-03"


def test_all_learning_callbacks_fit_64_bytes_with_real_uuids():
    wid, aid, sid = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()

    class W:
        id, headword = wid, "hesitate"
    boards = [lk.word_list([W()]), lk.card(wid, 3, 5), lk.answers(aid), lk.next_question(sid), lk.after_session(),
              lk.pick_words("sn", [W()]), lk.pick_words("ex", [W()]), lk.fallback_quiz()]
    for board in boards:
        for row in board:
            for b in row:
                assert len(b.data.encode()) <= 64, b.data


def test_level_gating_of_go_deeper_button():
    texts = lambda lvl: [b.text for row in lk.card(uuid.uuid4(), 0, lvl) for b in row]
    assert "Go deeper" not in texts(3) and "Go deeper" in texts(4)


def test_templates_escape_model_and_word_text():
    q = lt.question(1, 5, {"prompt": "<script>", "options": ["a&b", "c", "d", "e"]}, hint="<i>x")
    assert "<script>" not in q and "a&amp;b" in q and "&lt;i&gt;x" in q
    s = lt.sentence_scores("w<", {"overall": 7, "meaning": 7, "grammar": 7, "context": 7, "structure": 7, "naturalness": 7, "feedback": "<b>"})
    assert "w&lt;" in s and "&lt;b&gt;" in s


def test_summary_mentions_promotion_and_badges():
    out = lt.summary(5, 5, "quiz", ["perfect_quiz"], 3)
    assert "5 / 5" in out and "Level 3" in out and "Perfect score" in out


def test_no_source_path_sends_exception_text_to_users():
    """Static guard: handlers must never interpolate an exception into a reply."""
    bad = re.compile(r"(str\((exc|e|err|error)\)|\{(exc|e|err|error)\}|format_exc|\.__traceback__)")
    for folder in ("bots/student_bot", "bots/error_handler.py"):
        path = ROOT / folder
        files = [path] if path.is_file() else list(path.glob("*.py"))
        for f in files:
            for n, line in enumerate(f.read_text("utf-8").splitlines(), 1):
                assert not bad.search(line), f"{f.name}:{n} may leak an exception to a user: {line.strip()}"
