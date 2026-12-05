"""Phase 1 (channel: Word and Idiom of the Day) tests that need only the standard library.
Run: python tests/_mini_runner.py tests.test_cm1_pure   (from backend/, with PYTHONPATH=.:.. )
The SQL layer, jobs and dashboard are covered in test_cm1_flow_pure.py (fakes) and test_cm1_db.py (needs Postgres)."""
import json
from datetime import date, datetime, timedelta, timezone

from app.cm import channel_ai as ai
from app.cm import channel_content as cc
from app.cm import channel_posts as posts
from app.cm import channel_rules as rules
from app.cm import constants as C
from app.cm import settings_layers as L

UTC = timezone.utc

WORD = {
    "word": "eloquent", "ipa": "/\u02c8el\u0259kw\u0259nt/", "part_of_speech": "adjective",
    "definition": "Able to speak or write fluently and persuasively.",
    "simple_definition": "Good at speaking clearly and in a way that makes people listen.",
    "extra_meanings": ["Clearly expressing a feeling without words: an eloquent silence."],
    "usage_context": "Used to praise speakers, writers and sometimes gestures.",
    "formal_informal_notes": "Fairly formal.",
    "common_mistakes": ["Do not say 'eloquence person'; say 'an eloquent person'."],
    "synonyms": ["articulate", "fluent"], "antonyms": ["inarticulate"], "related_words": ["eloquence", "eloquently"],
    "confusable_words": ["elegant: graceful, not about speech"],
    "grammar_forms": {"base": "eloquent", "comparative": "more eloquent", "superlative": "most eloquent"},
    "examples": ["She gave an eloquent speech.", "His eloquent reply surprised everyone.", "The silence was more eloquent than words."],
    "quick_poll": {"question": "Which person is eloquent?", "options": ["One who speaks well", "One who is silent", "One who is late"],
                   "correct_index": 0, "explanation": "Eloquent means fluent and persuasive."},
}
IDIOM = {
    "idiom": "break the ice", "meaning": "To make people feel relaxed at a first meeting.",
    "simple_explanation": "Start a conversation so nobody feels shy.", "context": "Used at parties, meetings and classes.",
    "situations": ["a first day at work", "meeting new classmates"], "register": "conversational",
    "examples": ["He told a joke to break the ice.", "A quick game helped to break the ice at the workshop."],
    "common_mistakes": ["Do not say 'break an ice'."], "similar_idioms": ["get the ball rolling"],
    "when_not_to_use": "Not for breaking real ice, and not in very formal writing.",
}


def _fails(fn, *a):
    try:
        fn(*a)
    except ValueError:
        return True
    return False


# ---------------------------------------------------------------- settings added in Phase 1
def test_new_settings_have_defaults_validators_and_the_document_defaults_still_hold():
    d, v = C.DEFAULT_SETTINGS, L.VALIDATORS
    assert d["schedule.channel.word_of_day"] == "06:00" and d["schedule.channel.idiom_of_day"] == "20:00"
    assert d["post_part_gap_seconds"] == 120 and d["repetition_days"] == 180
    for k in ("channel.word_of_day.paused", "channel.idiom_of_day.paused", "channel.post_catchup_minutes", "channel.runway_warning_days"):
        assert k in d and k in v, k
    assert v["channel.word_of_day.paused"]("on") is True and v["channel.post_catchup_minutes"]("90") == 90
    assert d["channel.runway_warning_days"] == 3                       # "warning below 3 days" (Health Centre)
    assert _fails(v["channel.post_catchup_minutes"], "-5")


# ---------------------------------------------------------------- cleaning and keys
def test_norm_key_ignores_case_accents_punctuation_and_leading_to():
    assert cc.norm_key("  Caf\u00e9 ") == "cafe" and cc.norm_key("Don't") == "dont"
    assert cc.norm_key("To break the ice!", "idiom") == "break the ice" == cc.norm_key("break  the ice", "idiom")
    assert cc.norm_key("to go", "word") == "to go"                     # only idioms lose a leading 'to'


def test_clean_accepts_textareas_and_lists_and_fills_the_spelling():
    w = cc.clean_word({"word": " eloquent ", "examples": "1. First one\n- Second one\n\nsecond ONE", "grammar_forms": "Base: eloquent\nbad line\nComparative: more eloquent"})
    assert w["examples"] == ["First one.", "Second one."] and w["spelling"] == "E-L-O-Q-U-E-N-T"
    assert w["grammar_forms"] == {"base": "eloquent", "comparative": "more eloquent"}
    assert cc.clean_poll({"question": "", "options": "", "correct_index": ""}) is None


# ---------------------------------------------------------------- typography
def test_sentences_get_a_capital_a_full_stop_and_curly_quotes():
    t = cc.tidy_sentence
    assert t("she gave an eloquent speech") == "She gave an eloquent speech."
    assert t('He said "hello"  -  then left...') == "He said \u201chello\u201d \u2013 then left\u2026"
    assert t("Don't say 'eloquence person'; say 'an eloquent person'") == "Don\u2019t say \u2018eloquence person\u2019; say \u2018an eloquent person\u2019."
    assert t("the students' books") == "The students\u2019 books."
    assert t("Many people use it,but few know why.It is rare") == "Many people use it, but few know why. It is rare."
    assert t("Is it ready ?") == "Is it ready?" and t("Use it e.g.") == "Use it e.g."
    assert t("It costs 3.50 pounds") == "It costs 3.50 pounds."


def test_tidying_twice_changes_nothing_and_phrases_get_no_full_stop():
    for raw in ('she said "no" -- twice', "Don't go", "a first day at work", "break the ice"):
        assert cc.tidy_sentence(cc.tidy_sentence(raw)) == cc.tidy_sentence(raw)
        assert cc.tidy_phrase(cc.tidy_phrase(raw)) == cc.tidy_phrase(raw)
    assert cc.tidy_phrase("a first day at work") == "a first day at work"
    assert cc.tidy_question("Which person is eloquent") == "Which person is eloquent?"


def test_clean_applies_typography_to_sentences_but_not_to_the_word_ipa_or_forms():
    w = cc.clean_word({"word": "eloquent", "ipa": "/\u02c8el\u0259kw\u0259nt/", "definition": "able to speak well", "examples": "she spoke -- and they listened",
                       "synonyms": "articulate ,fluent", "grammar_forms": "base: eloquent", "quick_poll": {"question": "which is eloquent", "options": "a speaker\nan owl", "correct_index": 0, "explanation": "it means fluent"}})
    assert w["definition"] == "Able to speak well." and w["examples"] == ["She spoke \u2013 and they listened."]
    assert w["synonyms"] == ["articulate, fluent"] and w["word"] == "eloquent" and w["ipa"].startswith("/")
    assert w["quick_poll"]["question"] == "Which is eloquent?" and w["quick_poll"]["options"] == ["a speaker", "an owl"]
    assert w["quick_poll"]["explanation"] == "It means fluent."


# ---------------------------------------------------------------- checks
def test_a_complete_word_has_nothing_blocking_or_uncertain():
    r = cc.check_word(WORD, audio_present=True)
    assert r.blocking == [] and r.uncertain == [], r
    assert "no audio" in " ".join(cc.check_word(WORD).warnings)        # missing audio is a warning, never a block


def test_blocking_findings_cannot_be_approved_by_an_admin():
    bad = {**WORD, "definition": "", "examples": ["One only."], "grammar_forms": {"base": "eloquent"}, "quick_poll": None}
    r = cc.check_word(bad)
    text = " ".join(r.blocking)
    assert not r.can_be_approved_by_an_admin
    for needle in ("definition is missing", "two examples", "grammar forms missing", "quick poll is missing"):
        assert needle in text, needle


def test_poll_limits_are_telegrams():
    p = {"question": "q" * 301, "options": ["a", "a"], "correct_index": 5, "explanation": "e" * 201}
    errs = " ".join(cc.check_poll(p))
    assert "301" in errs and "same" in errs and "which option is correct" in errs and "201" in errs
    assert cc.check_poll({"question": "Q?", "options": ["a", "b"], "correct_index": 1, "explanation": ""}) == []


def test_uncertain_findings_ipa_examples_and_american_spelling():
    odd = {**WORD, "ipa": "EL-uh-kwent", "examples": ["She gave a color speech.", "Nothing relevant here at all."]}
    r = cc.check_word(odd)
    text = " ".join(r.uncertain)
    assert "respelling" in text and "example 2" in text and "American spelling 'color'" in text
    assert r.blocking == []                                            # these need a person, they do not forbid approval
    assert "check" not in cc.US_SPELLINGS or "check" in cc.US_AMBIGUOUS
    assert cc.check_spelling_uk(["Please check the program."]) == []   # ambiguous words never raise a false alarm


def test_irregular_forms_count_as_using_the_word():
    go = {**WORD, "word": "go", "part_of_speech": "verb",
          "grammar_forms": {"base": "go", "present": "goes", "past": "went", "past participle": "gone", "present participle": "going"},
          "examples": ["They went home early.", "She goes to school by bus."]}
    assert not [u for u in cc.check_word(go).uncertain if u.startswith("example")]


def test_forms_required_by_class_of_word():
    verb = {**WORD, "part_of_speech": "verb", "grammar_forms": {"base": "run"}}
    assert "past participle" in " ".join(cc.check_word(verb).blocking)
    other = {**WORD, "part_of_speech": "preposition", "grammar_forms": {"form": "invariable"}}
    assert not [b for b in cc.check_word(other).blocking if "grammar" in b]


def test_size_limits_and_placeholders_block():
    big = {**WORD, "examples": ["x" * 600, "A fine example of an eloquent speech."]}
    assert "longer than 500" in " ".join(cc.check_word(big).blocking)
    assert "placeholder" in " ".join(cc.check_word({**WORD, "usage_context": "TODO write this"}).blocking)


def test_idiom_checks():
    assert cc.check_idiom(IDIOM).blocking == [] and cc.check_idiom(IDIOM).uncertain == []
    r = cc.check_idiom({**IDIOM, "register": "slangy", "situations": [], "examples": ["Nothing here.", "Or here."]})
    assert "register must be" in " ".join(r.blocking) and "situation" in " ".join(r.blocking)
    assert "example 1" in " ".join(r.uncertain)
    inflected = {**IDIOM, "examples": ["She broke the ice with a joke.", "We need something to break the ice."]}
    assert cc.check_idiom(inflected).uncertain == []


# ---------------------------------------------------------------- status decision: nothing uncertain is approved
def test_with_no_validation_source_nothing_is_approved_and_the_reason_says_so():
    status, reasons = cc.decide("word", cc.check_word(WORD, True), None)
    assert status == "flagged" and any("No validation source" in r for r in reasons)


def test_a_source_that_confirms_everything_approves_a_clean_item():
    v = cc.Verdict("Dictionary X", {f: "match" for f in cc.VERIFIED_FIELDS["word"]})
    assert cc.decide("word", cc.check_word(WORD, True), v) == ("approved", [])
    unsure = cc.Verdict("Dictionary X", {"definition": "match", "ipa": "mismatch", "grammar_forms": "unknown", "examples": "match"})
    status, reasons = cc.decide("word", cc.check_word(WORD, True), unsure)
    assert status == "flagged" and any("disagrees about the ipa" in r for r in reasons) and any("could not confirm the grammar forms" in r for r in reasons)


def test_generator_uncertainty_and_blocking_always_flag():
    v = cc.Verdict("Dictionary X", {f: "match" for f in cc.VERIFIED_FIELDS["word"]})
    status, reasons = cc.decide("word", cc.check_word(WORD, True), v, ["ipa"])
    assert status == "flagged" and "not sure about ipa" in " ".join(reasons)
    status, reasons = cc.decide("word", cc.check_word({**WORD, "definition": ""}), v)
    assert status == "flagged" and reasons[0].startswith("must fix")


# ---------------------------------------------------------------- staged parts
def test_word_is_six_parts_two_minutes_apart_with_audio_and_poll():
    plan = posts.build_word_parts(WORD, 120, audio="https://example.org/eloquent.mp3")
    assert posts.parts_total(plan) == 6 and [p.part_no for p in plan] == [1, 2, 3, 4, 5, 6]
    assert [p.delay_seconds for p in plan] == [0, 120, 120, 120, 120, 120]
    assert plan[0].kind == "audio" and plan[0].payload["audio"].endswith(".mp3") and len(plan[0].text) <= posts.CAPTION_MAX
    assert plan[-1].kind == "poll" and plan[-1].payload["correct_option_id"] == 0 and plan[-1].payload["options"][0] == "One who speaks well"
    assert posts.total_duration_seconds(plan) == 600 and posts.planned_offsets(plan) == {1: 0, 2: 120, 3: 240, 4: 360, 5: 480, 6: 600}
    contents = {p.part_no: p.text for p in plan}
    assert "/\u02c8el\u0259kw\u0259nt/" in contents[1] and "Definition" in contents[2] and "simple English" in contents[2]
    assert "Common mistakes" in contents[3] and "Synonyms" in contents[4] and "Word forms" in contents[4] and "Examples" in contents[5]


def test_no_audio_means_a_text_part_one_and_the_gap_setting_is_honoured():
    plan = posts.build_word_parts(WORD, 30)
    assert plan[0].kind == "text" and "Listen" not in plan[0].text
    assert [p.delay_seconds for p in plan] == [0, 30, 30, 30, 30, 30]


def test_idiom_is_five_parts():
    plan = posts.build_idiom_parts(IDIOM, 120)
    assert posts.parts_total(plan) == 5 and all(p.kind == "text" for p in plan)
    assert [p.delay_seconds for p in plan] == [0, 120, 120, 120, 120]
    t = {p.part_no: p.text for p in plan}
    assert "Meaning" in t[1] and "Context" in t[2] and "Register" in t[2] and "Examples" in t[3] and "Similar idioms" in t[4] and "When not to use it" in t[5]


def test_a_long_part_is_split_at_paragraph_boundaries_and_every_piece_fits():
    long = {**WORD, "examples": [f"Example number {i} with an eloquent speaker: " + "word " * 90 for i in range(1, 21)]}
    plan = posts.build_word_parts(long, 120)
    five = [p for p in plan if p.part_no == 5]
    assert len(five) >= 3 and [p.piece_no for p in five] == list(range(1, len(five) + 1))
    assert five[0].delay_seconds == 120 and all(p.delay_seconds == 0 for p in five[1:])      # the gap is between parts, not pieces
    assert all(len(p.text) <= 4096 for p in plan)
    assert all("(continued)" in p.text for p in five[1:]) and "(continued)" not in five[0].text
    joined = "\n".join(p.text for p in five)
    for i in range(1, 21):
        assert joined.count(f"Example number {i} ") == 1                # nothing lost, nothing repeated
    for p in plan:
        assert p.text.count("<b>") == p.text.count("</b>")


def test_a_cut_never_leaves_a_tag_open_and_one_giant_line_is_refused():
    paras = [f"<b>Label {i}</b>\n" + "\n".join(f"line {j} " + "x" * 200 for j in range(30)) for i in range(3)]
    for piece in posts.pack("<b>Head</b>", paras):
        assert len(piece) <= 4096 and piece.count("<b>") == piece.count("</b>")
    try:
        posts.pack("h", ["x" * 5000])
    except ValueError:
        pass
    else:
        raise AssertionError("a line longer than a message must be refused")


def test_content_is_escaped_so_it_cannot_break_telegram_html():
    w = {**WORD, "definition": "Using <b> & \"quotes\" <script>"}
    two = [p for p in posts.build_word_parts(w, 120) if p.part_no == 2][0].text
    assert "<script>" not in two and "&lt;script&gt;" in two and "&amp;" in two


def test_preview_keeps_our_tags_and_escapes_everything_else():
    html = posts.safe_preview_html("<b>Hi</b> &amp; <script>x</script>\nnext")
    assert "<b>Hi</b>" in html and "<script>" not in html and "&lt;script&gt;" in html and "<br>" in html


# ---------------------------------------------------------------- time
def test_post_instant_uses_the_chat_timezone():
    assert rules.post_instant(date(2026, 11, 7), "06:00", "Africa/Lagos") == datetime(2026, 11, 7, 5, 0, tzinfo=UTC)
    assert rules.post_instant(date(2026, 7, 1), "06:00", "Europe/London") == datetime(2026, 7, 1, 5, 0, tzinfo=UTC)   # summer time
    assert rules.post_instant(date(2026, 1, 1), "06:00", "Europe/London") == datetime(2026, 1, 1, 6, 0, tzinfo=UTC)
    now = datetime(2026, 11, 6, 23, 30, tzinfo=UTC)
    assert rules.plan_days(now, "Africa/Lagos") == [date(2026, 11, 7), date(2026, 11, 8)]      # 00:30 on the 7th in Lagos


def test_timing_catch_up_window():
    at = datetime(2026, 11, 7, 5, 0, tzinfo=UTC)
    assert rules.timing(at - timedelta(minutes=1), at, 180) == "early"
    assert rules.timing(at, at, 180) == "on_time" and rules.timing(at + timedelta(minutes=180), at, 180) == "on_time"
    assert rules.timing(at + timedelta(minutes=181), at, 180) == "missed"


def test_clash_detection_uses_the_real_length_of_a_staged_post():
    assert rules.clashes(date(2026, 11, 7), "Africa/Lagos", {"word": "06:00", "idiom": "20:00", "sound": "13:00"}, 120) == []
    c = rules.clashes(date(2026, 11, 7), "Africa/Lagos", {"word": "06:00", "idiom": "06:08", "sound": "13:00"}, 120)
    assert len(c) == 1 and "Word of the Day (06:00)" in c[0] and "Idiom of the Day (06:08)" in c[0]
    assert rules.clashes(date(2026, 11, 7), "Africa/Lagos", {"word": "06:00", "idiom": "06:15"}, 120) == []   # 12 min post, no overlap
    assert rules.clashes(date(2026, 11, 7), "Africa/Lagos", {"word": None, "idiom": "06:00"}, 120) == []     # an activity that is off


# ---------------------------------------------------------------- repetition
def test_repetition_is_blocked_inside_the_period_and_allowed_exactly_at_its_end():
    d0 = date(2026, 1, 1)
    uses = [rules.Use(1, "eloquent", d0, "published")]
    assert rules.repetition_check("eloquent", 2, d0 + timedelta(days=179), uses, 180).blocked
    r = rules.repetition_check("eloquent", 2, d0 + timedelta(days=179), uses, 180)
    assert r.available_from == d0 + timedelta(days=180) and "can be used again from" in r.reason
    assert not rules.repetition_check("eloquent", 2, d0 + timedelta(days=180), uses, 180).blocked
    assert rules.repetition_check("eloquent", 1, d0 + timedelta(days=5), uses, 180).blocked        # the same item is not exempt
    assert not rules.repetition_check("fluent", 2, d0 + timedelta(days=5), uses, 180).blocked


def test_two_scheduled_uses_inside_the_period_conflict_but_an_item_never_conflicts_with_its_own_schedule():
    d = date(2026, 3, 1)
    uses = [rules.Use(1, "eloquent", d, "scheduled"), rules.Use(2, "eloquent", d + timedelta(days=30), "scheduled")]
    assert rules.repetition_check("eloquent", 2, d + timedelta(days=30), uses, 180).blocked        # item 1 is 30 days earlier
    assert not rules.repetition_check("eloquent", 1, d, [uses[0]], 180).blocked


def test_candidate_order_scheduled_first_then_overdue_then_approved():
    d = date(2026, 11, 7)
    items = [rules.Candidate(5, "approved", None), rules.Candidate(3, "approved", None), rules.Candidate(9, "scheduled", d),
             rules.Candidate(7, "scheduled", d - timedelta(days=2)), rules.Candidate(8, "scheduled", d + timedelta(days=1))]
    assert [c.item_id for c in rules.order_candidates(d, items)] == [9, 7, 3, 5]                  # 8 is reserved for tomorrow


def test_projection_gives_each_day_its_own_item_or_the_next_free_one():
    d = date(2026, 11, 7)
    days = [d + timedelta(days=i) for i in range(4)]
    items = [rules.Candidate(1, "approved", None), rules.Candidate(2, "scheduled", days[1]), rules.Candidate(3, "approved", None)]
    assert rules.project(days, items) == {days[0]: 1, days[1]: 2, days[2]: 3, days[3]: None}


# ---------------------------------------------------------------- preflight
def _facts(**kw):
    base = dict(kind="word", enabled=True, timezone_valid=True, paused=False, bot="ok", webhook="ok", item="ready",
                item_label="eloquent", audio="present", runway=5)
    return rules.PreflightFacts(**{**base, **kw})


def test_a_healthy_plan_is_ready():
    checks = rules.evaluate(_facts())
    assert rules.plan_status(checks) == "ready" and not [c for c in checks if c.status in ("fail", "warn")]


def test_each_failure_blocks_or_downgrades_with_the_right_severity():
    cases = [({"bot": "not_admin"}, "blocked", "word_bot_cannot_post", "critical"),
             ({"bot": "cannot_post"}, "blocked", "word_bot_cannot_post", "critical"),
             ({"item": "none"}, "blocked", "word_content_missing", "critical"),
             ({"item": "flagged", "item_label": "eloquent"}, "blocked", "word_content_missing", "critical"),
             ({"item": "repeated"}, "blocked", "word_content_missing", "critical"),
             ({"audio": "missing"}, "at_risk", "word_audio_missing", "warning"),
             ({"runway": 2}, "at_risk", "word_runway_low", "warning"),
             ({"clash": ("A and B would overlap",)}, "at_risk", "word_schedule_clash", "warning"),
             ({"webhook": "errors"}, "at_risk", "word_webhook_errors", "warning"),
             ({"bot": "unknown"}, "at_risk", "word_bot_cannot_post", "warning"),
             ({"timezone_valid": False}, "blocked", "word_schedule_invalid", "critical")]
    for change, status, alert_type, sev in cases:
        checks = rules.evaluate(_facts(**change))
        assert rules.plan_status(checks) == status, change
        got = [rules.alert_for("word", c) for c in checks if rules.alert_for("word", c)]
        assert (alert_type, sev) in got, (change, got)


def test_paused_blocks_but_raises_no_alert_and_an_off_activity_is_skipped():
    checks = rules.evaluate(_facts(paused=True))
    assert rules.plan_status(checks) == "blocked" and not [c for c in checks if rules.alert_for("word", c)]
    off = rules.evaluate(_facts(enabled=False))
    assert [c.status for c in off] == ["skip"] and rules.plan_status(off) == "ready"


def test_alert_types_fit_the_column():
    for kind in ("word", "idiom"):
        assert all(len(t) <= 60 for t in rules.alert_types(kind))


# ---------------------------------------------------------------- generation
class FakeGen:
    model_id = "fake-1"

    def __init__(self, *replies):
        self.replies, self.prompts = list(replies), []

    def generate_json(self, *, system, prompt, temperature=0.7, timeout=40.0):
        self.prompts.append(prompt)
        return self.replies.pop(0)


def test_generation_parses_fenced_json_and_keeps_the_models_doubts():
    reply = "```json\n" + json.dumps({**WORD, "uncertain": ["ipa"]}) + "\n```"
    g = FakeGen(reply)
    content, uncertain, model = ai.generate("word", g, "eloquent", "formal register", [])
    assert content["word"] == "eloquent" and uncertain == ["ipa"] and model == "fake-1"
    assert "'eloquent'" in g.prompts[0] and "British English" in ai.SYSTEM


def test_generation_retries_once_then_gives_up_and_never_sends_learner_data():
    g = FakeGen("not json at all", json.dumps(IDIOM))
    content, _, _ = ai.generate("idiom", g, None, None, ["spill the beans"])
    assert content["idiom"] == "break the ice" and "retry" not in g.prompts[0].lower()
    assert "Your previous reply was rejected" in g.prompts[1] and "spill the beans" in g.prompts[0]
    try:
        ai.generate("word", FakeGen("nope", "still nope"), None, None, [])
    except ai.DraftError:
        pass
    else:
        raise AssertionError


def test_a_reply_without_a_headword_is_rejected():
    try:
        ai.parse("word", json.dumps({"definition": "x"}))
    except ai.DraftError:
        pass
    else:
        raise AssertionError


# ---------------------------------------------------------------- structure: things that cannot be run here but can be read
import re
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent


def test_phase1_pure_modules_import_only_the_standard_library_and_each_other():
    stdlib_ok = {"__future__", "re", "json", "unicodedata", "dataclasses", "datetime", "zoneinfo", "typing", "asyncio", "collections",
                 "html", "app"}
    for name in ("channel_content", "channel_posts", "channel_rules", "channel_ai", "channel_flow"):
        src = (BACKEND / f"app/cm/{name}.py").read_text()
        for m in re.finditer(r"^(?:from|import) ([\w.]+)", src, re.M):
            assert m.group(1).split(".")[0] in stdlib_ok, (name, m.group(0))
        assert not re.search(r"^\s*(?:from|import) (?:sqlalchemy|aiogram)", src, re.M), name


def test_channel_templates_have_no_inline_styles_scripts_and_every_form_has_csrf():
    tdir = BACKEND / "app/admin_web/templates"
    for t in list(tdir.glob("cm_channel*.html")) + [tdir / "_cm_nav.html"]:
        s = t.read_text()
        assert "style=" not in s and "<script" not in s, t.name
        for form in re.findall(r"<form[^>]*method=\"post\".*?</form>", s, re.S):
            assert 'name="csrf"' in form, t.name


def test_channel_posting_routes_are_csrf_protected_and_pages_check_the_view_right():
    src = (BACKEND / "app/admin_web/cm_channel_router.py").read_text()
    posts_found = re.findall(r"@router\.post\(.*?\)\ndef (\w+)\((.*?)\):", src, re.S)
    assert len(posts_found) >= 15
    for name, args in posts_found:
        assert "csrf_protect" in args, name
    for name in ("channel_page", "item_page", "history_page", "post_page", "new_item"):
        body = src.split(f"def {name}(")[1].split("@router")[0]
        assert "_need(" in body, name


def test_every_admin_operation_checks_the_role_and_writes_an_audit_entry():
    src = (BACKEND / "app/cm/channel_store.py").read_text()
    ops = ("create_item", "update_item", "validate_item", "approve_item", "flag_item", "skip_item", "reopen_item", "schedule_item",
           "unschedule_item", "set_pause", "publish_now", "stop_post", "retry_post", "generate_item")
    for fn in ops:
        body = src.split(f"def {fn}(")[1].split("\ndef ")[0]
        assert "roles.require(" in body, fn
        assert "audit(" in body or fn in ("publish_now", "generate_item"), fn      # publish_now audits inside the flow; generate_item via create_item + its own entry
    assert "audit(" in src.split("def generate_item(")[1].split("\ndef ")[0]


def test_migration_0008_matches_the_models_and_chains_from_0007():
    mig = (BACKEND / "alembic/versions/0008_channel_word_idiom_of_the_day.py").read_text()
    models = (BACKEND / "app/database/models/cm_channel_models.py").read_text()
    in_mig = set(re.findall(r"CREATE TABLE (\w+)", mig))
    in_models = set(re.findall(r'__tablename__ = "(\w+)"', models))
    assert in_mig == in_models == {"cm_words", "cm_idioms", "cm_posts", "cm_post_parts", "cm_preflight_results"}
    assert 'down_revision = "0007"' in mig and 'revision = "0008"' in mig
    for table in in_models:
        cols_models = re.search(rf'__tablename__ = "{table}".*?(?=\nclass |\Z)', models, re.S).group(0)
        names = set(re.findall(r"^    (\w+): Mapped\[", cols_models, re.M))
        ddl = re.search(rf"CREATE TABLE {table} \((.*?)\n    \)", mig, re.S).group(1)
        cols_ddl = set(re.findall(r"^\s{8}(\w+) [A-Z]", ddl, re.M)) - {"CONSTRAINT"}
        assert names == cols_ddl, (table, names ^ cols_ddl)


def test_router_and_models_are_registered_and_the_task_runs_the_planner():
    assert "cm_channel_router" in (BACKEND / "app/admin_web/router.py").read_text()
    assert "cm_channel_models" in (BACKEND / "app/database/models/__init__.py").read_text()
    t = (BACKEND / "app/cm/tasks.py").read_text()
    assert "flow.plan(" in t and "handlers=handlers" in t
    assert "cm_bot" not in (BACKEND / "app/core/config.py").read_text()          # one bot, one token
    assert "telegram_admin_bot_token" not in (BACKEND / "app/cm/gateway.py").read_text()


def test_no_content_text_is_sent_to_the_model_that_could_identify_a_learner():
    prompts = ai.SYSTEM + ai.WORD_SHAPE + ai.IDIOM_SHAPE + ai.word_prompt("x", "y", ["z"]) + ai.idiom_prompt("x", "y", ["z"])
    for banned in ("username", "user_id", "email", "phone"):
        assert banned not in prompts.lower(), banned


# ---------------------------------------------------------------- reading comfort: bold, italics, the word picked out
def test_examples_are_italic_with_the_word_and_its_forms_in_bold():
    five = [p for p in posts.build_word_parts(WORD, 120) if p.part_no == 5][0].text
    assert "1. <i>She gave an <b>eloquent</b> speech.</i>" in five
    assert "<b>more eloquent</b>" in five                                  # a form written in grammar_forms is picked out whole
    idiom3 = [p for p in posts.build_idiom_parts(IDIOM, 120) if p.part_no == 3][0].text
    assert "<i>He told a joke to <b>break the ice</b>.</i>" in idiom3


def test_headings_and_labels_are_bold_and_the_ipa_is_italic():
    one = posts.build_word_parts(WORD, 120)[0].text
    assert "<b>Word of the Day</b>" in one and "<b>Spelling:</b>" in one and "<i>/\u02c8el\u0259kw\u0259nt/</i>" in one
    four = [p for p in posts.build_word_parts(WORD, 120) if p.part_no == 4][0].text
    assert "<b>Synonyms:</b>" in four and "<b>base:</b> eloquent" in four and "<b>Elegant:</b>" in four


def test_emphasis_never_breaks_the_html_whatever_the_content_says():
    hostile = posts.emphasise("An <b>eloquent</b> & \"quoted\" speech", ["eloquent"])
    assert "&lt;b&gt;" in hostile and hostile.count("<b>") == hostile.count("</b>") == 1
    assert posts.emphasise("Nothing here.", ["eloquent"]) == "Nothing here."
    assert posts.emphasise("It is breaking news.", ["break the ice"]) == "It is breaking news."      # a phrase only counts as a whole
    for kind_plan in (posts.build_word_parts(WORD, 120, "u"), posts.build_idiom_parts(IDIOM, 120)):
        for p in kind_plan:
            for tag in ("b", "i"):
                assert p.text.count(f"<{tag}>") == p.text.count(f"</{tag}>"), p.text


def test_the_text_a_reader_sees_has_curly_quotes_and_proper_dashes():
    t = " ".join(p.text for p in posts.build_word_parts({**WORD, "usage_context": 'used in "formal" speech -- not slang'}, 120))
    assert "\u201cformal\u201d" in t and "speech \u2013 not slang." in t and '"' not in t.replace("&quot;", "")


# ---------------------------------------------------------------- admin commands inside the student bot (one bot, one token)
from app.cm import channel_commands as cmds


def test_commands_parse_and_say_what_is_wrong_in_plain_words():
    assert cmds.parse("").action == "status" and cmds.parse("status").action == "status"
    assert cmds.parse("pause").scope == "all" and cmds.parse("pause word").scope == "word"
    p = cmds.parse("publish word 12")
    assert (p.action, p.kind, p.item_id) == ("publish", "word", 12) and cmds.parse("publish idiom").item_id is None
    a = cmds.parse("approve word 7 Oxford Learner's Dictionary")
    assert a.item_id == 7 and a.text == "Oxford Learner's Dictionary"
    for bad in ("approve word 7", "approve word x oxford", "publish", "pause everything", "dance"):
        try:
            cmds.parse(bad)
        except cmds.CommandError as exc:
            assert str(exc)
        else:
            raise AssertionError(bad)


def test_replies_escape_item_text():
    q = cmds.queue_text("word", [(3, "<script>")], [])
    assert "&lt;script&gt;" in q and "<script>" not in q
    s = cmds.status_text([{"label": "Word of the Day", "time": "06:00", "when": "Sat 07 Nov", "state": "running", "item": "a<b", "status": "ready",
                           "reasons": [], "runway": 3, "flagged": 0}])
    assert "a&lt;b" in s


def test_the_command_is_wired_into_the_student_bot_for_admins_only_and_uses_no_second_token():
    root = BACKEND.parent / "bots/student_bot"
    h = (root / "channel_admin_handlers.py").read_text()
    assert "IsChannelAdmin()" in h and "role_of" in h
    d = (root / "dispatcher.py").read_text()
    assert d.index("channel_admin_router") < d.index("legal_router") < d.index("include_router(router)")
    assert "admin_bot" not in h and "telegram_admin_bot_token" not in (BACKEND / "app/cm/channel_admin.py").read_text()
    assert '("channel"' not in d.split("COMMANDS")[1].split("]")[0]                            # not in the public command menu


# ---------------------------------------------------------------- message tracking: every message has a key and is claimed before it is sent
def test_every_message_row_has_a_unique_idempotency_key_and_is_claimed_atomically():
    models = (BACKEND / "app/database/models/cm_channel_models.py").read_text()
    mig = (BACKEND / "alembic/versions/0008_channel_word_idiom_of_the_day.py").read_text()
    store_ = (BACKEND / "app/cm/channel_store.py").read_text()
    assert "uq_cm_post_parts_key" in models and "uq_cm_post_parts_key" in mig and "'unconfirmed'" in mig and "'unconfirmed'" in models
    claim = store_.split("def claim(")[1].split("def mark(")[0]
    assert 'CmPostPart.status == "pending"' in claim and "rowcount" in claim                    # compare-and-set, not read-then-write
    assert "idempotency_key=make_key(" in store_.split("def create_post(")[1].split("def pieces(")[0]
    flow_ = (BACKEND / "app/cm/channel_flow.py").read_text()
    assert flow_.index("repo.claim(pc.id)") < flow_.index("_send_piece(repo, gw, post, pc)")  # claim first, then send
