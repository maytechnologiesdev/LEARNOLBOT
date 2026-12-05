"""N4 tests that need only the standard library."""
import random
from datetime import date, datetime, timedelta, timezone

from app.learning_engine import level_rules as lr
from app.learning_engine import progress as pg
from app.learning_engine import srs
from app.learning_engine.distribution import Candidate, effective_level, level_mix, pick_words
from app.learning_engine.quiz_builder import (OPTION_COUNT, WordFacts, build_for_word, build_question, score_answer,
                                              validate_question_dict)
from app.learning_engine.word_card import PAGES, CardWord, render_page

NOW = datetime(2026, 11, 2, 8, 0, tzinfo=timezone.utc)


def _facts(n: int) -> list[WordFacts]:
    pos = ("noun", "verb", "adjective")
    return [WordFacts(f"id{i}", f"word{i}", pos[i % 3], f"definition number {i}", (f"Sentence {i} uses word{i} here.",),
                      (f"syn{i}",), (f"ant{i}",), 2) for i in range(n)]


# ---------------------------------------------------------------- SRS
def test_success_lengthens_interval():
    s = srs.initial_state(NOW)
    s1 = srs.apply_review(s, True, NOW)
    s2 = srs.apply_review(s1, True, NOW)
    s3 = srs.apply_review(s2, True, NOW)
    assert s1.interval_days < s2.interval_days < s3.interval_days


def test_failure_shortens_interval_and_resets_streak():
    s = srs.initial_state(NOW)
    for _ in range(4):
        s = srs.apply_review(s, True, NOW)
    before = s.interval_days
    f = srs.apply_review(s, False, NOW)
    assert f.interval_days < before and f.consecutive_successes == 0 and f.failures == 1 and f.ease < s.ease


def test_ease_never_below_minimum_and_interval_capped():
    s = srs.initial_state(NOW)
    for _ in range(30):
        s = srs.apply_review(s, False, NOW)
    assert s.ease == srs.SrsParams().ease_min and s.interval_days >= srs.SrsParams().min_interval_days
    s = srs.initial_state(NOW)
    for _ in range(40):
        s = srs.apply_review(s, True, NOW)
    assert s.interval_days <= srs.SrsParams().max_interval_days


def test_mastery_needs_spaced_successes_not_one_lucky_answer():
    s = srs.initial_state(NOW)
    s = srs.apply_review(s, True, NOW)
    assert s.status == "learning"
    for _ in range(3):
        s = srs.apply_review(s, True, NOW)
    assert s.consecutive_successes == 4
    for _ in range(4):
        s = srs.apply_review(s, True, NOW)
    assert s.status == "mastered"
    assert srs.apply_review(s, False, NOW).status == "learning"


def test_due_and_retention():
    s = srs.initial_state(NOW)
    assert not srs.is_due(s, NOW) and srs.is_due(s, NOW + timedelta(days=2))
    s = srs.apply_review(srs.apply_review(s, True, NOW), False, NOW)
    assert s.retention_score == 0.5


def test_params_from_settings_ignores_unknown_keys():
    p = srs.SrsParams.from_settings({"ease_start": 2.0, "bogus": 1})
    assert p.ease_start == 2.0


# ---------------------------------------------------------------- distribution
def test_never_returns_already_delivered_words():
    cands = [Candidate(f"w{i}", 2, f"t{i % 3}") for i in range(20)]
    done = {f"w{i}" for i in range(10)}
    r = pick_words(cands, count=8, already=done, recent_topics=[], rng=random.Random(1))
    assert not ({c.word_id for c in r.picked} & done) and len(r.picked) == 8 and r.shortage == 0


def test_topic_diversity_limit_honoured_when_possible():
    cands = [Candidate(f"a{i}", 2, "food") for i in range(10)] + [Candidate(f"b{i}", 2, "travel") for i in range(10)]
    for seed in range(20):
        r = pick_words(cands, count=8, already=set(), recent_topics=[], max_consecutive=2, rng=random.Random(seed))
        topics = [c.topic for c in r.picked]
        assert all(not (topics[i] == topics[i + 1] == topics[i + 2]) for i in range(len(topics) - 2))
        assert not r.relaxed_diversity


def test_diversity_respects_recent_history():
    cands = [Candidate("a", 2, "food"), Candidate("b", 2, "travel")]
    r = pick_words(cands, count=1, already=set(), recent_topics=["food", "food"], max_consecutive=2, rng=random.Random(0))
    assert r.picked[0].topic == "travel"


def test_low_inventory_relaxes_then_reports_shortage_and_never_duplicates():
    cands = [Candidate(f"a{i}", 2, "food") for i in range(3)] + [Candidate("a0", 2, "food")]
    r = pick_words(cands, count=5, already=set(), recent_topics=[], max_consecutive=1, rng=random.Random(0))
    assert r.relaxed_diversity and r.shortage == 2 and len({c.word_id for c in r.picked}) == 3


def test_level_mix_next_level_only_when_eligible_and_allowed():
    assert level_mix(5, 3, next_level_share=0.2, eligible=False, cap_level=5) == {3: 5}
    assert level_mix(5, 3, next_level_share=0.2, eligible=True, cap_level=5) == {3: 4, 4: 1}
    assert level_mix(5, 4, next_level_share=0.2, eligible=True, cap_level=4) == {4: 5}   # free cap blocks level 5
    assert level_mix(1, 3, next_level_share=0.5, eligible=True, cap_level=5) == {3: 1}


def test_free_cap_never_changes_level_only_content():
    assert effective_level(5, 4) == 4 and effective_level(2, 4) == 2 and effective_level(0, 4) == 1


# ---------------------------------------------------------------- level rules
def _a(level, correct, total=10):
    return lr.Assessment(level, correct, total)


def test_no_promotion_from_a_single_quiz():
    assert lr.evaluate(2, [_a(2, 10)]).action == "stay"
    assert lr.evaluate(2, [_a(2, 10)], lr.LevelRules(min_assessments=1)).action == "stay"   # hard floor of two


def test_promotes_after_sustained_accuracy():
    d = lr.evaluate(2, [_a(2, 9), _a(2, 9), _a(2, 10)])
    assert d.action == "promote" and d.evidence["rule_version"] == lr.RULE_VERSION


def test_one_weak_assessment_blocks_promotion():
    assert lr.evaluate(2, [_a(2, 10), _a(2, 10), _a(2, 6)]).action == "stay"


def test_other_level_and_tiny_quizzes_do_not_count():
    assert lr.evaluate(3, [_a(2, 10), _a(2, 10), _a(2, 10)]).action == "stay"
    assert lr.evaluate(2, [_a(2, 3, 3)] * 3).action == "stay"


def test_no_demotion_in_v1_only_reinforce():
    d = lr.evaluate(3, [_a(3, 2), _a(3, 3), _a(3, 2)])
    assert d.action == "reinforce"


def test_top_level_stays():
    assert lr.evaluate(5, [_a(5, 10)] * 3).action == "stay"


def test_next_level_eligibility():
    assert lr.next_level_eligible(0.95, 3, 0.9) and not lr.next_level_eligible(0.95, 1, 0.9)
    assert not lr.next_level_eligible(0.8, 5, 0.9) and not lr.next_level_eligible(0.95, 5, 0.5)


# ---------------------------------------------------------------- progress
def test_streak_rules():
    d = date(2026, 11, 2)
    assert pg.update_streak(None, 0, 0, d) == (1, 1)
    assert pg.update_streak(d, 3, 5, d) == (3, 5)
    assert pg.update_streak(d - timedelta(days=1), 3, 3, d) == (4, 4)
    assert pg.update_streak(d - timedelta(days=3), 9, 9, d) == (1, 9)


def test_achievements_awarded_once():
    st = pg.Stats(words_learned=10, quizzes_done=1, streak=3)
    first = pg.newly_earned(st, set())
    assert {"first_word", "ten_words", "first_quiz", "streak_3"} <= set(first)
    assert pg.newly_earned(st, set(first)) == []


def test_promotion_progress_caps_at_100():
    assert pg.promotion_progress(1, 3) == 33 and pg.promotion_progress(9, 3) == 100


# ---------------------------------------------------------------- quiz builder
def test_questions_are_valid_and_have_one_correct_answer():
    pool = _facts(12)
    rng = random.Random(7)
    for w in pool:
        qs = build_for_word(w, pool, rng, count=6)
        assert qs
        for q in qs:
            d = q.to_dict()
            assert validate_question_dict(d), d
            assert len(q.options) == OPTION_COUNT and 0 <= q.answer_index < OPTION_COUNT
            assert w.headword in q.explanation and q.explanation


def test_types_covered_with_rich_data():
    pool = _facts(12)
    kinds = {q.type for w in pool for q in build_for_word(w, pool, random.Random(3), count=8)}
    assert {"multiple_choice", "meaning_identification", "synonym", "antonym", "fill_blank", "correct_usage",
            "sentence_completion", "matching"} <= kinds


def test_small_pool_cannot_make_questions_but_never_crashes():
    pool = _facts(2)
    assert build_for_word(pool[0], pool, random.Random(1)) == []
    assert build_question(pool[0], pool, "multiple_choice", random.Random(1)) is None


def test_fill_blank_hides_the_word_and_usage_distractors_differ():
    pool = _facts(8)
    q = build_question(pool[0], pool, "fill_blank", random.Random(2))
    assert "_____" in q.prompt and "word0" not in q.prompt
    u = build_question(pool[0], pool, "correct_usage", random.Random(2))
    assert len(set(u.options)) == OPTION_COUNT and u.options[u.answer_index] == pool[0].examples[0]
    same_pos = [WordFacts(f"s{i}", f"w{i}", "noun", "d", (f"Another {i} w{i} line.",)) for i in range(6)]
    assert build_question(same_pos[0], same_pos, "correct_usage", random.Random(1)) is None   # same POS: unsafe distractors


def test_scoring_is_code():
    assert score_answer(2, 2) and not score_answer(2, 1) and not score_answer(2, None)


def test_validate_question_rejects_bad_shapes():
    good = {"prompt": "p", "options": ["a", "b", "c", "d"], "answer_index": 1, "explanation": "e"}
    assert validate_question_dict(good)
    assert not validate_question_dict({**good, "options": ["a", "a", "c", "d"]})
    assert not validate_question_dict({**good, "answer_index": 4})
    assert not validate_question_dict({**good, "answer_index": True})
    assert not validate_question_dict({"prompt": "p"})


# ---------------------------------------------------------------- word card
def _card(level):
    return CardWord("hesitate", "verb", level, ("to pause before doing something", "to be unwilling"),
                    ("Don't <hesitate> to ask.", "She did not hesitate.", "He hesitated."), ("pause", "waver"), ("rush",),
                    ("hesitant",), "/ˈhezɪteɪt/", "hes-i-tate", "From Latin haesitare", "Not 'hesistate'", "Often + to-infinitive")


def test_every_page_renders_escaped_and_short():
    for level in (1, 4):
        for p in PAGES:
            out = render_page(_card(level), p)
            assert len(out) < 4096 and "<hesitate>" not in out


def test_beginners_get_shorter_text_than_advanced():
    assert len(render_page(_card(1), "core")) < len(render_page(_card(4), "core"))
    assert "Origin" not in render_page(_card(1), "deeper") and "Origin" in render_page(_card(4), "deeper")


def test_matching_and_sentence_completion_are_fair_and_unique():
    pool = _facts(12)
    for seed in range(30):
        rng = random.Random(seed)
        w = pool[seed % len(pool)]
        m = build_question(w, pool, "matching", rng)
        assert m is not None and validate_question_dict(m.to_dict())
        assert m.prompt.count("\n1. ") == 1 and "A. " in m.prompt and "C. " in m.prompt
        assert score_answer(m.answer_index, m.answer_index) and w.headword in m.explanation
        # the marked answer is the genuine pairing: rebuild it from the prompt
        lines = m.prompt.splitlines()
        nums = {ln[0]: ln[3:] for ln in lines if ln[:2] in ("1.", "2.", "3.")}
        defs = {ln[0]: ln[3:] for ln in lines if ln[:2] in ("A.", "B.", "C.")}
        by_head = {x.headword: x.definition for x in pool}
        truth = ", ".join(f"{n}-{next(k for k, v in defs.items() if v == by_head[h])}" for n, h in sorted(nums.items()))
        assert m.options[m.answer_index] == truth
        sc = build_question(w, pool, "sentence_completion", rng)
        assert sc is not None and "_____" in sc.prompt and "Hint" in sc.prompt
        assert w.definition in sc.prompt and sc.options[sc.answer_index] == w.headword
    two = _facts(2)
    assert build_question(two[0], two, "matching", random.Random(1)) is None
    dup = [WordFacts(f"d{i}", f"w{i}", "noun", "same meaning", ("A w%d here." % i,)) for i in range(6)]
    assert build_question(dup[0], dup, "matching", random.Random(1)) is None      # identical meanings: ambiguous, refused
