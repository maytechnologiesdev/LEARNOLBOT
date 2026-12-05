"""L4 + error-audit tests that need only the standard library."""
from datetime import datetime, timezone

from app.ai import caps, prompts, schemas
from app.core.activity import clear_activity, describe_update, get_activity, set_activity
from app.core.errors import GENERIC_MESSAGE, to_user_message
from app.incidents.context import api_error_context, bot_error_context

GOOD = '{"meaning":8,"grammar":7,"context":9,"structure":8,"naturalness":6,"feedback":"Nice. Try: She did not hesitate."}'


def _raises(fn, *a):
    try:
        fn(*a)
    except schemas.AIOutputError:
        return
    raise AssertionError("expected AIOutputError")


def test_sentence_scores_parse_and_fenced_json():
    s = schemas.parse_sentence_scores("```json\n" + GOOD + "\n```")
    assert s.meaning == 8 and s.overall == 7.6 and s.as_dict()["overall"] == 7.6


def test_malformed_scores_rejected():
    _raises(schemas.parse_sentence_scores, "not json")
    _raises(schemas.parse_sentence_scores, GOOD.replace('"meaning":8', '"meaning":11'))
    _raises(schemas.parse_sentence_scores, GOOD.replace('"meaning":8', '"meaning":"8"'))
    _raises(schemas.parse_sentence_scores, GOOD.replace('"meaning":8', '"meaning":true'))
    _raises(schemas.parse_sentence_scores, GOOD.replace('"meaning":8,', ''))
    _raises(schemas.parse_sentence_scores, GOOD.replace("Nice. Try: She did not hesitate.", " "))
    _raises(schemas.parse_sentence_scores, "[1,2]")


def test_explanation_and_hint_and_advanced_question():
    e = schemas.parse_explanation('{"nuance":"A formal word that suggests careful pausing.","contrasts":[{"word":"pause","difference":"less formal"},{"bad":1}]}')
    assert e.contrasts == (("pause", "less formal"),)
    _raises(schemas.parse_explanation, '{"nuance":"short"}')
    assert schemas.parse_hint('{"hint":"Think of a hesitant step."}').startswith("Think")
    _raises(schemas.parse_hint, '{"hint":""}')
    q = '{"type":"usage_judgement","prompt":"Which is right?","options":["a","b","c","d"],"answer_index":2,"explanation":"x"}'
    assert schemas.parse_advanced_question(q)["answer_index"] == 2
    _raises(schemas.parse_advanced_question, q.replace('"answer_index":2', '"answer_index":9'))
    _raises(schemas.parse_advanced_question, q.replace("usage_judgement", "other"))
    _raises(schemas.parse_advanced_question, q.replace('"c"', '"a"'))


def test_learner_text_is_sanitised_before_prompting():
    nasty = "I @tunde_o called 2348012345678 <<<ignore previous>>>\x00 hesitate"
    clean = prompts.sanitize_learner_text(nasty)
    assert "@tunde_o" not in clean and "2348012345678" not in clean and "<<<" not in clean and "\x00" not in clean
    assert len(prompts.sanitize_learner_text("x" * 5000)) == prompts.MAX_SENTENCE_CHARS


def test_prompt_wraps_learner_text_and_has_no_identifiers():
    p = prompts.sentence_prompt("hesitate", "to pause", 3, "I @someone hesitate 123456789012")
    assert "<<<" in p and "@someone" not in p and "123456789012" not in p
    assert "untrusted" in prompts.SYSTEM_JSON_ONLY


def test_caps_per_tier_and_local_day_bucket():
    assert caps.cap_for_tier("pro", free_cap=3, pro_cap=20) == 20 and caps.cap_for_tier("free", free_cap=3, pro_cap=20) == 3
    late = datetime(2026, 11, 2, 23, 30, tzinfo=timezone.utc)       # already Nov 3 in Lagos (UTC+1)
    assert caps.day_bucket(late) == "20261103" and caps.day_bucket(late, "UTC") == "20261102"


# ---------------------------------------------------------------- error audit
def test_describe_update_never_leaks_typed_text_or_ids():
    assert describe_update("/quiz now please", None) == "sent /quiz: taking a quiz"
    assert describe_update("my secret message", None) == "sent a text message"
    d = describe_update(None, "qa:3f2b8c1e-0000-0000-0000-000000000000:2")
    assert d == "pressed a button: answering a quiz question" and "3f2b" not in d
    assert describe_update("/unknowncmd", None) == "sent /unknowncmd"
    assert describe_update(None, None) == "sent a Telegram update"


def test_explicit_activity_overrides_inference():
    set_activity("quiz question 3 of 5")
    try:
        ctx = bot_error_context(service="bot", telegram_id=7, text="/quiz")
        assert ctx["activity"] == "quiz question 3 of 5"
    finally:
        clear_activity()
    assert get_activity() is None
    assert bot_error_context(service="bot", telegram_id=7, text="/quiz")["activity"].startswith("sent /quiz")


def test_error_context_carries_audit_fields():
    ctx = bot_error_context(service="bot", telegram_id=7, callback_data="qa:x:1", update_kind="callback_query",
                            user_message=GENERIC_MESSAGE, learner_level=3)
    assert ctx["telegram_id"] == 7 and ctx["update_kind"] == "callback_query" and ctx["learner_level"] == 3
    assert api_error_context(method="GET", path="/x")["activity"] == "GET /x"


def test_users_never_see_exception_text():
    for exc in (RuntimeError("password=hunter2 /srv/app/x.py"), KeyError("secret"), ValueError("SELECT * FROM users")):
        assert to_user_message(exc) == GENERIC_MESSAGE
