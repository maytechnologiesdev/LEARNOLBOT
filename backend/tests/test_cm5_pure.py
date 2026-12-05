"""Phase 5 tests: take-away assignments and the next-day review. Stdlib only.
Run: python tests/_mini_runner.py tests.test_cm5_pure   (from backend/, PYTHONPATH=.:..)

The flow runs against an in-memory repository with the SQL's contract and a fake Telegram; the real job engine runs the jobs. The SQL itself is
covered by tests/test_cm5_db.py (needs Postgres)."""
import asyncio
import re
from collections import defaultdict
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.cm import assign_flow as AF
from app.cm import assign_rules as AR
from app.cm import class_flow, class_rules as K, group_rules, health, jobs, roles
from app.cm import constants as C
from app.cm import session_flow as sflow
from app.cm import session_rules as R
from app.cm import settings_layers as layers
from app.cm.jobs import make_key
from tests.test_cm0_pure import Alerts
from tests.test_cm3_pure import FakeGw, MemRepo, plan_with, _cm

UTC = timezone.utc
T0 = datetime(2026, 11, 7, 12, 0, tzinfo=UTC)
G = C.GROUP_ID
BACKEND = Path(__file__).resolve().parent.parent
ROOT = BACKEND.parent


# ------------------------------------------------------------------ fakes
class Gw5(FakeGw):
    def __init__(self):
        super().__init__()
        self.sent, self.buttons, self.dm_error = [], [], None

    async def send_text(self, chat_id, text):
        if chat_id != G and self.dm_error:
            raise self.dm_error
        self.sent.append((chat_id, text))
        return await FakeGw.send_text(self, chat_id, text)

    async def send_button_message(self, chat_id, text, label, url):
        self._n += 1
        self.buttons.append({"chat": chat_id, "text": text, "label": label, "url": url})
        return self._n

    def group_texts(self):
        return [t for c, t in self.sent if c == G]

    def dms(self, learner):
        return [t for c, t in self.sent if c == learner]


class MemA(MemRepo):
    assignments_supported = True

    def __init__(self):
        super().__init__()
        self.A, self.Q, self.REQ, self.SUB, self.ANS, self.inputs, self.stats = {}, {}, {}, {}, {}, {}, {}
        self._a = self._q = self._s = 0

    def settings(self, chat_id, now):
        return dict(self.cfg)

    # --- the class's leftovers
    def assign_inputs(self, sid):
        return self.inputs.get(sid)

    def assign(self, aid):
        return self.A.get(aid)

    def assign_by_session(self, sid):
        return next((a for a in self.A.values() if a.session_id == sid), None)

    def create_assignment(self, session, count, accuracy, plan, questions, status, now, actor):
        old = self.assign_by_session(session.id)
        if old:
            return old.id, False
        self._a += 1
        self.A[self._a] = AF.AssignInfo(self._a, session.id, session.chat_id, session.day, count, status, accuracy, plan, 0, 0, None, None, None, {}, (), None)
        self._put(self._a, questions)
        return self._a, True

    def _put(self, aid, questions):
        self.Q = {k: v for k, v in self.Q.items() if v.assignment_id != aid if hasattr(v, "assignment_id")} if False else {k: v for k, v in self.Q.items() if k[0] != aid}
        for pos, q in enumerate(questions):
            self._q += 1
            self.Q[(aid, pos)] = AR.AQuestion(self._q, pos, q["concept"], q["type"], q["text"], tuple(q["options"]), q["correct"], q["marking_rule"], q["accepted"],
                                             q.get("explanation", ""), q.get("wrong_notes", {}), tuple(q.get("examples", ())), q.get("source", "practice"))

    def replace_questions(self, aid, count, accuracy, plan, questions, status, now):
        self._put(aid, questions)
        self.A[aid] = replace(self.A[aid], question_count=count, accuracy=accuracy, plan=plan, status=status, regenerated=self.A[aid].regenerated + 1)

    def assign_questions(self, aid):
        return [q for (a, _p), q in sorted(self.Q.items()) if a == aid]

    def mark_button_posted(self, aid, now):
        self.A[aid] = replace(self.A[aid], button_posted_at=now)

    def open_assignments(self, chat_id, before):
        return [a for a in self.A.values() if a.chat_id == chat_id and a.status == "open" and a.day < before]

    def close_assignment(self, aid, now):
        if self.A[aid].closed_at is None:
            self.A[aid] = replace(self.A[aid], closed_at=now)
        for k, s in list(self.SUB.items()):
            if k[0] == aid and s.status == "in_progress":
                self.SUB[k] = replace(s, status="submitted")

    def review_data(self, aid):
        n = len(self.assign_questions(aid))
        qid = {q.id for q in self.assign_questions(aid)}
        subs = [s for (a, _l), s in self.SUB.items() if a == aid]
        fin = sum(1 for s in subs if s.answered + s.skipped >= n and n)
        return {"answers": [(l, q, a, sk) for (sid, q), (a, ok, sk) in self.ANS.items() for l in [self._learner(sid)] if q in qid],
                "tapped": sum(1 for k in self.REQ if k[0] == aid), "started": len(subs), "finished": fin, "partial": len(subs) - fin}

    def _learner(self, sub_id):
        return next(s.learner_id for s in self.SUB.values() if s.id == sub_id)

    def save_marks(self, aid, marks, now):
        for (sid, q), (a, ok, sk) in list(self.ANS.items()):
            l = self._learner(sid)
            if (l, q) in marks and not sk:
                self.ANS[(sid, q)] = (a, marks[(l, q)], sk)
        for k, s in list(self.SUB.items()):
            if k[0] != aid:
                continue
            mine = [v for (sid, _q), v in self.ANS.items() if sid == s.id]
            real = [v for v in mine if not v[2]]
            ok = sum(1 for v in real if v[1])
            self.SUB[k] = replace(s, answered=len(real), skipped=len(mine) - len(real), correct=ok, incorrect=len(real) - ok, status="reviewed" if s.status == "submitted" else s.status)

    def save_review(self, aid, record, weak, now):
        self.A[aid] = replace(self.A[aid], review=record, weak_concepts=tuple(weak))

    def record_learner_stats(self, aid, results, threshold, now):
        n = 0
        for k, s in list(self.SUB.items()):
            if k[0] == aid and not s.stats_recorded and s.answered > 0:
                st = self.stats.setdefault(s.learner_id, {"answered": 0, "correct": 0})
                st["answered"] += s.answered
                st["correct"] += s.correct
                self.SUB[k] = replace(s, stats_recorded=True)
                n += 1
        return n

    def mark_reviewed(self, aid, now):
        if self.A[aid].status == "open":
            self.A[aid] = replace(self.A[aid], status="reviewed", reviewed_at=now)

    def weak_for_day(self, chat_id, day):
        out = []
        for a in sorted(self.A.values(), key=lambda a: a.day, reverse=True):
            if a.chat_id == chat_id and a.status == "reviewed" and a.day < day and a.used_for_day in (None, day):
                out += list(a.weak_concepts)
                self.A[a.id] = replace(a, used_for_day=day)
        return list(dict.fromkeys(out))[:20]

    def pending_results(self, aid):
        return [s.id for (a, _l), s in self.SUB.items() if a == aid and s.result_status == "" and s.answered + s.skipped > 0]

    def claim_result(self, sub_id):
        k = next(k for k, s in self.SUB.items() if s.id == sub_id)
        s = self.SUB[k]
        if s.result_status != "" or s.status not in ("submitted", "reviewed"):
            return None
        self.SUB[k] = replace(s, result_status="sending")
        qs = self.assign_questions(s.assignment_id)
        rows = [(s.learner_id, q, a, sk) for (sid, q), (a, ok, sk) in self.ANS.items() if sid == s.id]
        rv = AR.analyse(qs, rows, threshold=60, min_responders=1)
        return self.SUB[k], {"me": rv.learners[s.learner_id], "answers": {q: a for _l, q, a, sk in rows if not sk}}

    def mark_result(self, sub_id, status, now, error=""):
        k = next(k for k, s in self.SUB.items() if s.id == sub_id)
        self.SUB[k] = replace(self.SUB[k], result_status=status)

    # --- the learner's side
    def request(self, aid, learner, username, now):
        new = (aid, learner) not in self.REQ
        self.REQ.setdefault((aid, learner), {"username": username, "delivered": None, "attempts": 0})
        return new

    def mark_delivered(self, aid, learner, now, error=""):
        r = self.REQ[(aid, learner)]
        r["attempts"] += 1
        if not error and r["delivered"] is None:
            r["delivered"] = now
        r["error"] = error

    def submission(self, aid, learner, create, now):
        if (aid, learner) not in self.SUB and create:
            self._s += 1
            self.SUB[(aid, learner)] = AF.SubInfo(self._s, aid, learner, "in_progress", 0, 0, 0, 0, 0)
        return self.SUB.get((aid, learner))

    def question_assignment(self, qid):
        return next((a for (a, _p), q in self.Q.items() if q.id == qid), None)

    def current_submission(self, learner):
        for (aid, l), s in self.SUB.items():
            a = self.A[aid]
            if l == learner and s.status == "in_progress" and a.status == "open" and a.closed_at is None:
                return s
        return None

    def record_answer(self, sub_id, q, answer, correct, skipped, total, now):
        k = next(k for k, s in self.SUB.items() if s.id == sub_id)
        s = self.SUB[k]
        if s.status != "in_progress" or s.cursor != q.position or (sub_id, q.id) in self.ANS:
            return None
        self.ANS[(sub_id, q.id)] = (None if skipped else answer, bool(correct) and not skipped, skipped)
        cur = q.position + 1
        s = replace(s, cursor=cur, answered=s.answered + (0 if skipped else 1), correct=s.correct + (1 if correct and not skipped else 0),
                    incorrect=s.incorrect + (1 if (not correct and not skipped) else 0), skipped=s.skipped + (1 if skipped else 0),
                    status="submitted" if cur >= total else "in_progress")
        self.SUB[k] = s
        return s


def make_inputs(rates, plan=None, dropped=(), practice=(), asked_first=True, flagged=()):
    """rates: {concept number: (responders, correct)} for attempt 1 of each concept."""
    plan = plan or R.validate_plan(plan_with(n_questions=4, concepts=len(rates)))
    qs, asked = [], set()
    for i, (n, (resp, ok)) in enumerate(rates.items(), 1):
        text = f"Concept {n} question 1?"
        qs.append({"concept": f"Idea {n}", "attempt": 1, "text": text, "responders": resp, "correct": ok})
        asked.add(R.norm_concept(text))
    return AF.Inputs("Test lesson", qs, frozenset(asked), frozenset(R.norm_concept(f) for f in flagged), list(dropped), list(practice), plan)


class Room5:
    def __init__(self, rates=None, practice=(), dropped=(), cfg=None, plan=None):
        self.repo, self.gw, self.sink = MemA(), Gw5(), Alerts()
        self.repo.cfg.update(cfg or {})
        self.now = T0
        plan_v = R.validate_plan(plan or plan_with(n_questions=4, concepts=2))
        self.sid = self.repo.create(plan_v)
        s = self.repo.sessions[self.sid]
        self.repo.sessions[self.sid] = replace(s, status="done", title="Test lesson")
        self.repo.inputs[self.sid] = make_inputs(rates or {1: (10, 4), 2: (10, 9)}, plan_v, dropped, practice)
        self.repo.jobs.jobs.clear()

    @property
    def s(self):
        return self.repo.sessions[self.sid]

    def tick(self, seconds=0):
        self.now += timedelta(seconds=seconds)
        handlers = AF.make_handlers(lambda: _cm(self.repo), self.gw, lambda: self.now, sleep=_nosleep)
        asyncio.run(self._run(handlers))

    async def _run(self, handlers):
        original, orig2 = asyncio.sleep, sflow.asyncio.sleep
        sflow.asyncio.sleep = _nosleep
        try:
            self.counts = await jobs.run_due(self.repo.jobs, self.sink, self.now, handlers=handlers)
        finally:
            sflow.asyncio.sleep = orig2

    def close_class(self, outcome="done"):
        cd = type("CD", (), {"chat_id": G, "day": T0.date()})()
        asyncio.run(AF.after_class_hook(self.repo, self.gw, cd, self.s, outcome, self.now))

    def make(self):
        self.close_class()
        self.tick()
        return next(iter(self.repo.A.values()), None)


async def _nosleep(_):
    return None


def practice_items():
    return [
        {"concept": "Idea 1", "type": "fill_in_the_gap", "text": "Fill: she waited for ___ hour.", "correct": "an", "marking_rule": "accepted", "accepted": ["an hour"],
         "explanation": "Silent h.", "wrong_notes": {"a": "Hour starts with a vowel sound."}, "examples": ["an heir"]},
        {"concept": "Idea 1", "type": "short_answer", "text": "Why do we say 'an hour'?", "correct": "Because hour begins with a vowel sound.", "marking_rule": "keywords",
         "keywords": {"all": [["vowel"], ["sound"]], "none": ["spelling"]}, "explanation": "It is the sound that counts."},
        {"concept": "Idea 2", "type": "sentence_correction", "text": "Correct: He go home.", "correct": "He goes home.", "marking_rule": "accepted", "accepted": ["He goes home"],
         "explanation": "With he, she or it the verb takes -s in the present simple."},
        {"concept": "Idea 2", "type": "multiple_choice", "text": "Pick the right one.", "options": ["x", "y", "z"], "correct": "y", "explanation": "y is right."},
    ]


def _full_cfg(**kw):
    return {"assignment_table": [{"min_pct": 0, "questions": 4}], **kw}


def _tap_all(room, aid, learners):
    for l in learners:
        out = AF.tap(room.repo, aid, l, f"user{l}", room.now)
        assert out.kind == "ok", out.kind


def _answer_all(room, aid, learner, right=True):
    """Answer every question correctly (or wrongly); returns the last Out."""
    out = None
    for q in room.repo.assign_questions(aid):
        if q.options:
            idx = list(q.options).index(q.correct) if right else next(i for i, o in enumerate(q.options) if o != q.correct)
            out = AF.answer(room.repo, learner, room.now, question_id=q.id, option_index=idx)
        else:
            out = AF.answer(room.repo, learner, room.now, text=q.correct if right else "totally wrong")
    return out


# ================================================================ question rules and marking
def test_a_question_has_options_or_a_marking_rule_and_the_errors_say_what_to_fix():
    ok = AR.validate_question({"type": "multiple_choice", "text": "t", "options": ["a", "b"], "correct": "A", "explanation": "e"}, "Q")
    assert ok["marking_rule"] == "option_text" and ok["correct"] == "a"
    typed = AR.validate_question({"type": "fill_in_the_gap", "text": "t", "correct": "an", "accepted": ["an", "An hour"], "explanation": "e"}, "Q")
    assert typed["marking_rule"] == "accepted" and typed["accepted"] == ["An hour"]
    tf = AR.validate_question({"type": "true_or_false", "text": "t", "correct": "true", "explanation": "e"}, "Q")
    assert tf["options"] == ["True", "False"] and tf["correct"] == "True"
    for bad, frag in [({"type": "multiple_choice", "text": "t", "options": ["a", "b"], "correct": "a"}, "the explanation"),
                      ({"type": "multiple_choice", "text": "t", "correct": "a", "explanation": "e"}, "needs options"),
                      ({"type": "multiple_choice", "text": "t", "options": ["a", "b"], "correct": "c", "explanation": "e"}, "one of the options"),
                      ({"type": "short_answer", "text": "t", "correct": "x", "marking_rule": "vibes", "explanation": "e"}, "marking_rule"),
                      ({"type": "short_answer", "text": "t", "correct": "x", "marking_rule": "keywords", "explanation": "e"}, "keywords"),
                      ({"type": "essay", "text": "t", "correct": "x", "explanation": "e"}, "type must be"),
                      ({"type": "short_answer", "text": "t", "explanation": "e"}, "model answer"),
                      ({"type": "multiple_choice", "text": "t", "options": ["a", "a"], "correct": "a", "explanation": "e"}, "same"),
                      ({"type": "multiple_choice", "text": "t", "options": ["a", "b"], "correct": "a", "marking_rule": "exact", "explanation": "e"}, "option_text")]:
        try:
            AR.validate_question(bad, "Q")
            assert False, frag
        except ValueError as exc:
            assert frag in str(exc), (frag, str(exc))
    assert set(AR.MARKING_RULES) == {"option_text", "exact", "accepted", "keywords"}
    for t in ("multiple_choice", "grammar", "sentence_correction", "vocabulary", "fill_in_the_gap", "short_answer", "sentence_construction"):
        assert t in AR.ASSIGN_TYPES                                              # the document's seven kinds of assignment question


def test_marking_follows_each_rule_and_an_empty_or_skipped_answer_is_never_right():
    def q(rule, correct, accepted=()):
        return AR.AQuestion(1, 0, "c", "short_answer", "t", (), correct, rule, accepted)
    opt = AR.AQuestion(1, 0, "c", "multiple_choice", "t", ("alpha", "beta"), "beta", "option_text", [])
    assert AR.mark(opt, "beta") and not AR.mark(opt, "alpha")
    ex = q("exact", "He goes home.")
    assert AR.mark(ex, "He goes   home.") and not AR.mark(ex, "he goes home.") and not AR.mark(ex, "He goes home")
    ac = q("accepted", "an hour", ["one hour"])
    assert AR.mark(ac, "An Hour.") and AR.mark(ac, "  one hour ") and not AR.mark(ac, "a hour")
    assert AR.mark(q("accepted", "don't"), "don\u2019t")                           # a curly apostrophe is the same apostrophe
    kw = q("keywords", "x", {"all": [["vowel", "vowels"], ["sound"]], "none": ["spelling"]})
    assert AR.mark(kw, "It starts with a vowel sound") and AR.mark(kw, "the SOUND is a vowel")
    assert not AR.mark(kw, "it is about spelling and the vowel sound") and not AR.mark(kw, "a vowel") and not AR.mark(kw, "sounds like a vowel")   # a whole word, not a part of one
    for rule in ("option_text", "exact", "accepted", "keywords"):
        assert not AR.mark(q(rule, "x", {"all": [["x"]]} if rule == "keywords" else []), None) and not AR.mark(q(rule, "x"), "   ")


# ================================================================ size, targets and selection
def test_the_size_table_follows_the_documents_bands_and_never_falls_between_them():
    t = AR.DEFAULT_TABLE
    cases = {100: 5, 80: 5, 79.6: 7, 60: 7, 59.9: 10, 50: 10, 49.9: 12, 30: 12, 29.9: 15, 0: 15}
    for pct, n in cases.items():
        assert AR.size_for(t, pct, 60)[0] == n, pct
    assert AR.size_for(t, None, 60) == (7, 60, True)                           # no answers: the mastery threshold stands in, and it says so
    assert [(b["min_pct"], b["questions"]) for b in C.DEFAULT_SETTINGS["assignment_table"]] == [(b["min_pct"], b["questions"]) for b in t]   # the table in the settings is the document's
    answers, right, pct = AR.class_accuracy([{"responders": 10, "correct": 4}, {"responders": 10, "correct": 9}, {"responders": 0, "correct": 0}])
    assert (answers, right, round(pct)) == (20, 13, 65)


def test_concepts_the_class_struggled_with_get_the_questions_and_a_concept_for_tomorrow_gets_none():
    qs = [{"concept": "Weak", "attempt": 1, "responders": 10, "correct": 3}, {"concept": "Weak", "attempt": 2, "responders": 10, "correct": 7},
          {"concept": "Strong", "attempt": 1, "responders": 10, "correct": 10}, {"concept": "Flagged", "attempt": 1, "responders": 10, "correct": 8}]
    order = ["Weak", "Strong", "Flagged", "Tomorrow", "Dropped"]
    w = {x.label: x for x in AR.concept_weights(qs, {"flagged"}, ["Dropped"], order)}
    assert "Tomorrow" not in w                                                  # not reached, not dropped: tomorrow teaches it
    assert w["Weak"].weight > w["Flagged"].weight > w["Strong"].weight
    assert "needed re-teaching" in w["Weak"].reasons and "flagged for revision" in w["Flagged"].reasons
    assert w["Dropped"].weight == 100 + AR.WEIGHT_FLOOR and "not reached; summarised here" in w["Dropped"].reasons
    pool_cap = {x.key: 10 for x in w.values()}
    got = AR.allocate(7, list(w.values()), pool_cap)
    assert sum(got.values()) == 7 and got["weak"] > got["strong"] and got["dropped"] >= got["weak"]
    tight = AR.allocate(7, list(w.values()), {**pool_cap, "dropped": 1, "weak": 1})
    assert tight["dropped"] == 1 and tight["weak"] == 1 and sum(tight.values()) == 7        # a small pool is respected and the rest goes where there is room
    assert sum(AR.allocate(9, list(w.values()), {k: 1 for k in pool_cap}).values()) == 4    # never more than exists


def test_an_all_understood_class_still_gets_a_spread_and_nothing_measured_is_a_middling_weight():
    qs = [{"concept": f"C{i}", "attempt": 1, "responders": 10, "correct": 10} for i in range(3)]
    got = AR.allocate(6, AR.concept_weights(qs, set(), [], [f"C{i}" for i in range(3)]), {f"c{i}": 9 for i in range(3)})
    assert sorted(got.values()) == [2, 2, 2]
    w = AR.concept_weights([{"concept": "X", "attempt": 1, "responders": 0, "correct": 0}], set(), [], ["X"])[0]
    assert w.rate is None and w.weight == 50 + AR.WEIGHT_FLOOR


def test_the_pool_prefers_practice_then_unasked_class_questions_then_repeats_and_skips_the_assessment():
    plan = R.validate_plan(plan_with(n_questions=3, concepts=1))
    plan["sections"].append({"title": "Final assessment", "concepts": [{"name": "Idea 1", "explanation": "x", "examples": [], "confusions": [], "reteach": [],
                                                                      "questions": [{"type": "multiple_choice", "text": "Assessment only?", "options": ["a", "b"], "correct": "a", "explanation": "x"}]}]})
    asked = {R.norm_concept("Concept 1 question 1?")}
    pool = AR.build_pool(plan, asked, [practice_items()[0]])
    texts = [p["text"] for p in pool["idea 1"]]
    assert texts[0].startswith("Fill:") and texts[-1] == "Concept 1 question 1?"             # practice first, the one the class asked last
    assert "Assessment only?" not in texts and len(texts) == 4
    assert [p["source"] for p in pool["idea 1"]] == ["practice", "lesson", "lesson", "class"]
    dup = AR.build_pool(plan, asked, [{**practice_items()[0], "text": "Concept 1 question 2?"}])
    assert sum(1 for p in dup["idea 1"] if p["text"] == "Concept 1 question 2?") == 1       # the same question is never in twice


def test_a_class_question_without_its_own_explanation_borrows_the_concepts_so_the_review_still_explains():
    plan = R.validate_plan(plan_with(n_questions=2, concepts=1))
    for q in plan["sections"][0]["concepts"][0]["questions"]:
        q["explanation"] = ""
    pool = AR.build_pool(plan, set(), [])
    assert all(p["explanation"] == "Explain idea 1." for p in pool["idea 1"]) and len(pool["idea 1"]) == 2


def test_selection_varies_the_kind_of_question_shuffles_choices_reproducibly_and_records_how_it_chose():
    w = AR.concept_weights([{"concept": "Idea 1", "attempt": 1, "responders": 10, "correct": 2}], set(), [], ["Idea 1"])
    plan = R.validate_plan(plan_with(n_questions=3, concepts=1))
    pool = AR.build_pool(plan, set(), practice_items()[:2])
    a, info = AR.select_set(2, w, pool, "seed")
    assert [q["type"] for q in a] == ["fill_in_the_gap", "short_answer"]                    # two different kinds, not two gap-fills
    assert info["requested"] == 2 and info["chosen"] == 2 and info["shortfall"] == 0
    b, _ = AR.select_set(3, w, pool, "seed")
    c, _ = AR.select_set(3, w, pool, "seed")
    assert [q["options"] for q in b] == [q["options"] for q in c]                           # same seed, same order
    mc = [q for q in b if q["options"]]
    assert all(q["correct"] in q["options"] for q in mc)
    big, info2 = AR.select_set(50, w, pool, "s")
    assert len(big) == len(pool["idea 1"]) and info2["shortfall"] == 50 - len(big)


# ================================================================ the review's arithmetic and what people read
def _qs():
    return [AR.AQuestion(1, 0, "Idea 1", "multiple_choice", "Q1?", ("alpha", "beta"), "alpha", "option_text", [], "Because.", {"beta": "Beta is the plural."}),
            AR.AQuestion(2, 1, "Idea 1", "fill_in_the_gap", "Q2 ___", (), "an", "accepted", ["an hour"], "Silent h."),
            AR.AQuestion(3, 2, "Idea 2", "multiple_choice", "Q3?", ("x", "y"), "x", "option_text", [])]


def test_analyse_marks_again_finds_weak_concepts_with_the_minimum_and_names_nobody():
    ans = []
    for l in range(1, 7):                                                       # six learners
        ans += [(l, 1, "beta" if l > 1 else "alpha", False), (l, 2, "A" if l > 4 else "an", False), (l, 3, "x", False)]
    rv = AR.analyse(_qs(), ans, threshold=60, min_responders=5)
    assert (rv.concepts["Idea 1"]["answers"], rv.concepts["Idea 1"]["correct"], len(rv.concepts["Idea 1"]["who"])) == (12, 5, 6)     # Q1: 1 right of 6; Q2: 4 right of 6
    weak = {c for c, _n, _ok in rv.weak}
    assert weak == {"Idea 1"} and not rv.small_sample and rv.submitters == 6
    q1 = rv.questions[1]
    assert (q1.answers, q1.correct, q1.wrong_counts) == (6, 1, {"beta": 5})
    few = AR.analyse(_qs(), ans[:6], threshold=60, min_responders=5)
    assert few.small_sample and few.weak == []                                  # fewer than 5 answers on a concept: no conclusion about the group
    sk = AR.analyse(_qs(), [(1, 1, None, True)], threshold=60, min_responders=1)
    assert sk.answers_total == 0 and sk.learners[1]["unanswered"] == 1


def test_the_group_review_is_aggregate_only_with_counts_and_explains_the_commonest_wrong_answer():
    qs = _qs()
    ans = [(l, 1, "beta", False) for l in range(1, 8)] + [(8, 1, "alpha", False)] + [(l, 3, "x", False) for l in range(1, 9)]
    rv = AR.analyse(qs, ans, threshold=60, min_responders=5)
    text = AR.group_review_text(topic="A <b>topic</b>", rv=rv, tapped=9, finished=6, partial=2, missed=AR.most_missed(rv, 3) and [qs[0]], threshold=60, min_responders=5, summarised=["Section 2"])
    assert "9 learners opened it; 6 finished it and 2 did part of it" in text
    assert f"Idea 1: {R.fmt_rate(1, 8)}" in text and "(1 of 8 answered correctly)" in text       # the percentage always has its count
    assert "The most common wrong answer: beta (7 learners)" in text and "Beta is the plural." in text and "Correct answer: <b>alpha</b>" in text
    assert "&lt;b&gt;topic&lt;/b&gt;" in text and "Section 2" in text
    for name in ("adaeze", "user1", "learner 1"):
        assert name not in text.lower()
    assert "private result" in text
    none = AR.group_review_text(topic="T", rv=AR.analyse(qs, [], threshold=60, min_responders=5), tapped=3, finished=0, partial=0, missed=[], threshold=60, min_responders=5, summarised=[])
    assert "nothing to review" in none


def test_a_private_result_holds_only_that_learners_answers_with_the_correction_and_examples():
    qs = _qs()
    qs[1] = replace(qs[1], examples=("an heir", "an honest man"))
    rows = [(5, 1, "beta", False), (5, 2, "a", False), (5, 3, "x", False)]
    me = AR.analyse(qs, rows, threshold=60, min_responders=1).learners[5]
    text = AR.private_result_text(topic="T", total=3, me=me, questions={q.id: q for q in qs}, answers={1: "beta", 2: "a", 3: "x"}, threshold=60)
    assert "Your result: 1 of 3 correct (33%)" in text and "Idea 1: 0/2 (0%) \u2013 revise this" in text
    assert "You wrote: beta" in text and "Correct answer: <b>alpha</b>" in text and "Beta is the plural." in text
    assert "Also accepted: an hour" in text and "More examples: an heir; an honest man" in text
    assert "Q3?" not in text                                                    # a right answer is not repeated
    allright = AR.analyse(qs, [(1, 1, "alpha", False), (1, 2, "an", False), (1, 3, "x", False)], threshold=60, min_responders=1).learners[1]
    assert "Every answer you gave was right" in AR.private_result_text(topic="T", total=3, me=allright, questions={q.id: q for q in qs}, answers={}, threshold=60)


def test_the_button_text_the_link_and_the_callbacks():
    assert AR.start_link("maylearnolbot", 42) == "https://t.me/maylearnolbot?start=asg_42"
    assert AR.parse_start("asg_42") == 42 and AR.parse_start("asg_") is None and AR.parse_start("x asg_4") is None and AR.parse_start("asg_1234567890") is None and AR.parse_start(None) is None
    assert AR.parse_cb(AR.cb_answer(12, 3)) == ("a", 12, 3) and AR.parse_cb(AR.cb_skip(12)) == ("s", 12, None)
    for bad in ("as:a:12", "as:a:x:1", "as:s:1:2", "poll:1", "", None):
        assert AR.parse_cb(bad) is None
    assert len(AR.cb_answer(2_000_000_000, 7).encode()) < 64
    t = AR.button_text(topic="Articles", count=7, concepts=["a or an", "the"], summarised=["Section 3"], review_clock="05:00")
    assert "7 questions" in t and "Start" in t and "If you do not tap, you will not receive it" in t and "05:00" in t and "Section 3" in t


# ================================================================ lessons carry a practice bank
def test_a_lesson_may_hold_practice_questions_and_each_must_belong_to_a_taught_concept():
    r = K.validate_lesson(K.SAMPLE_LESSON)
    assert len(r["practice"]) == 2 and r["practice"][0]["concept"] == "a or an"
    without = dict(K.SAMPLE_LESSON)
    without.pop("practice")
    assert K.validate_lesson(without)["practice"] == []                         # optional: an older lesson is still valid
    bad = {**K.SAMPLE_LESSON, "practice": [{**K.SAMPLE_LESSON["practice"][0], "concept": "Not taught"}]}
    try:
        K.validate_lesson(bad)
        assert False
    except ValueError as exc:
        assert "not taught in this lesson" in str(exc) and "a or an" in str(exc)
    warns = K.lesson_warnings(K.validate_lesson(without), {**C.DEFAULT_SETTINGS, "class_cap_minutes": 240})
    assert any("practice question" in w for w in warns)


# ================================================================ making the assignment after a class
def test_after_a_class_one_keyed_job_makes_the_assignment_and_posts_the_button_once():
    room = Room5(practice=practice_items(), cfg=_full_cfg())
    room.close_class()
    key = make_key(G, T0.date(), "asg.create")
    assert key in room.repo.jobs.jobs
    room.close_class()                                                           # the reconciler running twice makes no second job
    assert sum(1 for k in room.repo.jobs.jobs if k.endswith("asg.create")) == 1
    room.tick()
    a = room.repo.assign_by_session(room.sid)
    assert a and a.status == "open" and a.button_posted_at and a.plan["chosen"] == 4 and a.question_count == 4
    assert len(room.gw.buttons) == 1
    b = room.gw.buttons[0]
    assert b["label"] == AR.BUTTON_LABEL and b["url"] == f"https://t.me/{C.BOT_USERNAME}?start=asg_{a.id}" and b["chat"] == G
    assert "Take-away assignment" in b["text"] and "Idea 1" in b["text"]
    room.tick(120)
    assert len(room.gw.buttons) == 1 and len(room.repo.A) == 1                    # running it again changes nothing


def test_the_size_follows_the_class_result_and_the_weak_concept_gets_most_of_the_questions():
    room = Room5(rates={1: (10, 2), 2: (10, 10)}, practice=practice_items() * 1)         # 60% overall: the 7-question band; the pool holds fewer
    a = room.make()
    sizing = a.plan["sizing"]
    assert sizing["accuracy"] == 60.0 and sizing["count"] == 7 and a.question_count == 7
    by = {c["concept"]: c for c in a.plan["concepts"]}
    assert by["Idea 1"]["weight"] > by["Idea 2"]["weight"]
    qs = room.repo.assign_questions(a.id)
    assert sum(1 for q in qs if q.concept == "Idea 1") > sum(1 for q in qs if q.concept == "Idea 2")
    easy = Room5(rates={1: (10, 10), 2: (10, 10)}, practice=practice_items())
    assert easy.make().question_count == 5 and Room5(rates={1: (10, 1), 2: (10, 1)}, practice=practice_items()).make().question_count == 15


def test_a_class_with_no_answers_uses_the_mastery_threshold_and_says_so():
    room = Room5(rates={1: (0, 0), 2: (0, 0)}, practice=practice_items())
    a = room.make()
    assert a.accuracy is None and a.plan["sizing"]["fallback"] is True and a.question_count == 7


def test_sections_the_class_dropped_are_summarised_in_the_assignment_and_weigh_heavily():
    plan = plan_with(n_questions=4, concepts=2, sections=2)
    room = Room5(rates={1: (10, 9), 2: (10, 9)}, plan=plan, practice=[], dropped=[{"title": "Section 2", "concepts": ["Idea 11"]}])
    a = room.make()
    assert a.plan["summary"][0]["title"] == "Section 2" and a.plan["summary"][0]["concepts"][0]["name"] == "Idea 11"
    assert a.plan["summary"][0]["concepts"][0]["explanation"] == "Explain idea 11."
    qs = room.repo.assign_questions(a.id)
    assert any(q.concept == "Idea 11" for q in qs)                               # questions on what was never taught
    assert "Section 2" in room.gw.buttons[0]["text"] and "did not reach" in room.gw.buttons[0]["text"]
    intro = AF.tap(room.repo, a.id, 501, "u", room.now).messages[0].text
    assert "Not reached in class: Section 2" in intro and "Explain idea 11." in intro


def test_a_short_pool_makes_a_shorter_assignment_with_a_warning_and_an_empty_one_posts_nothing():
    room = Room5(practice=[], plan=plan_with(n_questions=1, concepts=2), rates={1: (10, 3), 2: (10, 4)}, cfg=_full_cfg(assignment_table=[{"min_pct": 0, "questions": 8}]))
    a = room.make()
    assert a.plan["chosen"] == 2 and a.plan["shortfall"] == 6 and a.status == "open" and room.repo.alerts[("assignment_short", G)]["status"] == "open"
    empty = Room5(practice=[], plan=plan_with(n_questions=1, concepts=1), rates={1: (10, 3)})
    empty.repo.inputs[empty.sid] = replace(empty.repo.inputs[empty.sid], plan={"sections": []})
    e = empty.make()
    assert e.status == "draft" and not empty.gw.buttons and empty.repo.alerts[("assignment_empty", G)]["severity"] == "warning"


def test_a_paused_group_gets_no_assignment_and_the_manual_create_still_works():
    room = Room5(practice=practice_items(), cfg=_full_cfg(**{"assignment.paused": True}))
    room.close_class()
    assert not room.repo.jobs.jobs and "assign.skipped_paused" in room.repo.logs
    AF.queue_create(room.repo.enqueue, G, T0.date(), room.sid, room.now, "admin")
    room.tick()
    assert room.repo.assign_by_session(room.sid).status == "open"


def test_a_repository_that_knows_nothing_of_assignments_is_left_alone():
    plain = MemRepo()
    assert asyncio.run(AF.review_hook(plain, FakeGw(), G, T0.date(), T0)) == []
    cd = type("CD", (), {"chat_id": G, "day": T0.date()})()
    asyncio.run(AF.after_class_hook(plain, FakeGw(), cd, None, "done", T0))
    assert not plain.jobs.jobs
    AF.register()
    assert class_flow.HOOKS.review is AF.review_hook and class_flow.HOOKS.after_class is AF.after_class_hook
    AF.unregister()
    assert class_flow.HOOKS.review is None and class_flow.HOOKS.after_class is None


# ================================================================ a learner taps and answers
def _open(room):
    return room.make()


def test_the_first_tap_sends_the_introduction_and_the_first_question_and_a_second_tap_resumes():
    room = Room5(practice=practice_items(), cfg=_full_cfg())
    a = _open(room)
    out = AF.tap(room.repo, a.id, 501, "ada", room.now)
    assert out.kind == "ok" and len(out.messages) == 2
    assert "Take-away assignment" in out.messages[0].text and "4 questions" in out.messages[0].text
    first = out.messages[1]
    assert first.question_id == room.repo.assign_questions(a.id)[0].id and "Question 1 of 4" in first.text and first.skippable
    assert room.repo.REQ[(a.id, 501)]["username"] == "ada"
    q = room.repo.assign_questions(a.id)[0]
    AF.answer(room.repo, 501, room.now, question_id=q.id, option_index=0) if q.options else AF.answer(room.repo, 501, room.now, text="something")
    again = AF.tap(room.repo, a.id, 501, "ada", room.now)
    assert "Welcome back" in again.messages[0].text and "Question 2 of 4" in again.messages[1].text and len(room.repo.REQ) == 1


def test_a_tap_is_refused_for_an_unknown_draft_cancelled_closed_or_foreign_assignment():
    room = Room5(practice=practice_items(), cfg=_full_cfg())
    a = _open(room)
    assert AF.tap(room.repo, 999, 1, None, room.now).kind == "unknown"
    assert AF.tap(room.repo, a.id, 1, None, room.now, member=False).kind == "not_member" and (a.id, 1) not in room.repo.REQ     # nothing stored for a stranger
    assert AF.tap(room.repo, a.id, 1, None, room.now, member=None).kind == "ok"                                                # could not check: let them in
    room.repo.A[a.id] = replace(a, status="draft")
    assert AF.tap(room.repo, a.id, 2, None, room.now).kind == "not_open"
    room.repo.A[a.id] = replace(a, status="cancelled")
    assert AF.tap(room.repo, a.id, 2, None, room.now).kind == "unknown"
    room.repo.A[a.id] = replace(a, closed_at=room.now)
    assert AF.tap(room.repo, a.id, 2, None, room.now).kind == "closed"


def test_answers_are_marked_at_once_stored_once_and_the_last_one_submits():
    room = Room5(practice=practice_items(), cfg=_full_cfg())
    a = _open(room)
    AF.tap(room.repo, a.id, 501, "ada", room.now)
    qs = room.repo.assign_questions(a.id)
    first, saw_next = qs[0], None
    out = _answer_all(room, a.id, 501, right=True)
    assert out.kind == "finished" and "whole assignment" in out.messages[0].text
    sub = room.repo.SUB[(a.id, 501)]
    assert (sub.status, sub.answered, sub.correct, sub.incorrect, sub.cursor) == ("submitted", 4, 4, 0, 4)
    assert AF.tap(room.repo, a.id, 501, "ada", room.now).kind == "already"
    assert AF.answer(room.repo, 501, room.now, question_id=first.id, option_index=0).kind in ("already", "stale", "none")


def test_a_wrong_answer_is_marked_wrong_a_skip_is_not_an_answer_and_old_or_double_taps_do_nothing():
    room = Room5(practice=practice_items(), cfg=_full_cfg())
    a = _open(room)
    AF.tap(room.repo, a.id, 501, "ada", room.now)
    qs = room.repo.assign_questions(a.id)
    q0 = qs[0]
    wrong = AF.answer(room.repo, 501, room.now, question_id=q0.id, option_index=next(i for i, o in enumerate(q0.options) if o != q0.correct)) if q0.options else AF.answer(room.repo, 501, room.now, text="nope")
    assert wrong.kind == "saved" and wrong.edit and "Your answer:" in wrong.edit.text and "Question 2 of 4" in wrong.messages[0].text
    dbl = AF.answer(room.repo, 501, room.now, question_id=q0.id, option_index=0)
    assert dbl.kind == "stale"
    q1 = qs[1]
    sk = AF.answer(room.repo, 501, room.now, question_id=q1.id, skip=True)
    sub = room.repo.SUB[(a.id, 501)]
    assert sk.kind == "saved" and (sub.answered, sub.skipped, sub.incorrect, sub.cursor) == (1, 1, 1, 2) and "skipped" in sk.edit.text
    assert AF.answer(room.repo, 501, room.now, question_id=qs[3].id, option_index=0).kind == "stale"      # not the question being asked
    assert AF.answer(room.repo, 777, room.now, text="hello").kind == "none"                                # someone with nothing in progress


def test_typed_answers_need_a_typed_question_and_a_sensible_length():
    room = Room5(practice=practice_items(), cfg=_full_cfg())
    a = _open(room)
    AF.tap(room.repo, a.id, 501, "ada", room.now)
    guard = 0
    while guard < 6:
        guard += 1
        sub = room.repo.SUB[(a.id, 501)]
        q = room.repo.assign_questions(a.id)[sub.cursor]
        if q.options:
            r = AF.answer(room.repo, 501, room.now, text="typed")
            assert r.kind == "use_buttons" and r.messages[0].text == AR.USE_BUTTONS_TEXT and r.messages[1].question_id == q.id
            AF.answer(room.repo, 501, room.now, question_id=q.id, option_index=0)
        else:
            assert AF.answer(room.repo, 501, room.now, text="x" * 400).kind == "too_long" and room.repo.SUB[(a.id, 501)].cursor == sub.cursor
            AF.answer(room.repo, 501, room.now, text="  An   Hour. ")
        if room.repo.SUB[(a.id, 501)].status != "in_progress":
            break
    assert room.repo.SUB[(a.id, 501)].status == "submitted"
    assert any(v[0] == "An Hour." for v in room.repo.ANS.values())             # whitespace tidied, the learner's capitals kept


def test_answers_after_the_review_began_are_refused():
    room = Room5(practice=practice_items(), cfg=_full_cfg())
    a = _open(room)
    AF.tap(room.repo, a.id, 501, "ada", room.now)
    room.repo.A[a.id] = replace(a, closed_at=room.now)
    q = room.repo.assign_questions(a.id)[0]
    assert AF.answer(room.repo, 501, room.now, question_id=q.id, option_index=0).kind == "closed"


# ================================================================ the review
def _play(room, a, learners):
    for l, right in learners:
        AF.tap(room.repo, a.id, l, f"user{l}", room.now)
        _answer_all(room, a.id, l, right)


def _review(room, day_offset=1):
    room.now = T0 + timedelta(days=day_offset)                                   # the morning review is the next day; the jobs it queues run then
    return asyncio.run(_review_async(room, day_offset))


async def _review_async(room, day_offset):
    original = sflow.asyncio.sleep
    sflow.asyncio.sleep = _nosleep
    try:
        return await AF.review_hook(room.repo, room.gw, G, T0.date() + timedelta(days=day_offset), room.now)
    finally:
        sflow.asyncio.sleep = original


def test_the_morning_review_closes_marks_explains_in_the_group_and_queues_one_result_each():
    room = Room5(practice=practice_items(), cfg=_full_cfg(min_responders=2))
    a = _open(room)
    _play(room, a, [(501, True), (502, False), (503, False)])
    weak = _review(room)
    a2 = room.repo.assign(a.id)
    assert a2.status == "reviewed" and a2.closed_at and a2.reviewed_at
    assert a2.review["tapped"] == 3 and a2.review["finished"] == 3 and a2.review["submitters"] == 3
    assert (room.repo.SUB[(a.id, 501)].correct, room.repo.SUB[(a.id, 502)].correct) == (4, 0)
    g = room.gw.group_texts()
    assert len(g) == 1 and "Review of the take-away assignment" in g[0] and "3 learners opened it; 3 finished it" in g[0]
    for l in ("user501", "user502", "501", "502"):
        assert l not in g[0]                                                    # no name or ID in the group
    assert weak and weak == list(a2.weak_concepts)
    assert sum(1 for k in room.repo.jobs.jobs if ".res." in k) == 3
    room.tick(60)
    assert len(room.gw.dms(501)) >= 1 and "Your result: 4 of 4 correct (100%)" in room.gw.dms(501)[0]
    assert "Your result: 0 of 4 correct (0%)" in room.gw.dms(502)[0] and "Correct answer:" in room.gw.dms(502)[0]
    assert "502" not in "".join(room.gw.dms(501))                                # nobody sees anyone else's result
    assert {s.result_status for s in room.repo.SUB.values()} == {"sent"}


def test_the_review_and_the_results_never_happen_twice():
    room = Room5(practice=practice_items(), cfg=_full_cfg(min_responders=2))
    a = _open(room)
    _play(room, a, [(501, False), (502, False)])
    first = _review(room)
    room.tick(60)
    n_group, n_dm = len(room.gw.group_texts()), len(room.gw.sent)
    stats = dict(room.repo.stats)
    again = _review(room)
    room.tick(120)
    assert again == first                                                       # the same weak concepts for the same morning
    assert len(room.gw.group_texts()) == n_group and len(room.gw.sent) == n_dm and room.repo.stats == stats
    assert room.repo.stats[501] == {"answered": 4, "correct": 0}                # the learner's statistics were added exactly once
    AF.register()
    try:
        assert asyncio.run(AF.review_assignment(room.repo, room.gw, a.id, room.now)) == {"skipped": True}   # a reviewed assignment is not reviewed again
    finally:
        AF.unregister()


def test_an_unfinished_submission_is_handed_in_as_it_stands_and_skips_count_as_unanswered():
    room = Room5(practice=practice_items(), cfg=_full_cfg(min_responders=1))
    a = _open(room)
    AF.tap(room.repo, a.id, 501, "ada", room.now)
    qs = room.repo.assign_questions(a.id)
    AF.answer(room.repo, 501, room.now, question_id=qs[0].id, skip=True)
    AF.tap(room.repo, a.id, 502, "bola", room.now)
    _review(room)
    s = room.repo.SUB[(a.id, 501)]
    assert s.status == "reviewed" and s.skipped == 1 and s.answered == 0
    assert room.repo.assign(a.id).review["partial"] == 2 and room.repo.assign(a.id).review["finished"] == 0
    room.tick(60)
    assert "You did not answer 1 question" in room.gw.dms(501)[0]
    assert not room.gw.dms(502)                                                 # tapped, answered nothing: no result to send


def test_nobody_taking_part_posts_nothing_and_a_small_group_is_told_the_figures_are_rough():
    room = Room5(practice=practice_items(), cfg=_full_cfg())
    a = _open(room)
    assert _review(room) == [] and not room.gw.group_texts() and room.repo.assign(a.id).status == "reviewed"
    small = Room5(practice=practice_items(), cfg=_full_cfg())
    b = _open(small)
    _play(small, b, [(501, False), (502, True)])
    _review(small)
    assert "fewer than 5" in small.gw.group_texts()[0]
    assert small.repo.assign(b.id).weak_concepts == () and "cannot say which ideas" in small.gw.group_texts()[0]   # two learners: no conclusion about the group
    assert "Ideas to revise" not in small.gw.group_texts()[0]


def test_the_review_passes_weak_concepts_on_and_respects_the_switches():
    room = Room5(practice=practice_items(), cfg=_full_cfg(min_responders=2, **{"assignment.group_review": False, "assignment.private_results": False}))
    a = _open(room)
    _play(room, a, [(501, False), (502, False), (503, False)])
    weak = _review(room)
    assert weak and not room.gw.group_texts() and not any(".res." in k for k in room.repo.jobs.jobs)
    paused = Room5(practice=practice_items(), cfg=_full_cfg(min_responders=2))
    b = _open(paused)
    _play(paused, b, [(501, False), (502, False)])
    paused.repo.cfg["assignment.paused"] = True
    assert _review(paused) == [] and paused.repo.assign(b.id).status == "open"           # paused: the assignment waits, nothing is lost
    paused.repo.cfg["assignment.paused"] = False
    assert _review(paused)


def test_an_assignment_from_the_same_day_is_not_reviewed_early():
    room = Room5(practice=practice_items(), cfg=_full_cfg())
    a = _open(room)
    assert _review(room, day_offset=0) == [] and room.repo.assign(a.id).status == "open"


def test_a_blocked_learner_is_marked_unreachable_a_timeout_is_not_resent_and_a_rate_limit_retries():
    class TelegramForbiddenError(Exception):
        pass

    class TelegramRetryAfter(Exception):
        pass

    class TimeoutError_(Exception):
        pass
    for exc, want, resent in ((TelegramForbiddenError("blocked"), "unreachable", False), (TimeoutError_("t"), "unconfirmed", False)):
        room = Room5(practice=practice_items(), cfg=_full_cfg(min_responders=1))
        a = _open(room)
        _play(room, a, [(501, True)])
        _review(room)
        room.gw.dm_error = exc
        room.tick(60)
        assert room.repo.SUB[(a.id, 501)].result_status == want
        room.gw.dm_error = None
        room.tick(600)
        assert not room.gw.dms(501) and room.repo.SUB[(a.id, 501)].result_status == want                # never sent again
    room = Room5(practice=practice_items(), cfg=_full_cfg(min_responders=1))
    a = _open(room)
    _play(room, a, [(501, True)])
    _review(room)
    room.gw.dm_error = TelegramRetryAfter("slow down")
    room.tick(60)
    assert room.repo.SUB[(a.id, 501)].result_status == ""                      # back to waiting
    room.gw.dm_error = None
    room.tick(600)
    assert room.repo.SUB[(a.id, 501)].result_status == "sent" and len(room.gw.dms(501)) >= 1


def test_a_long_private_result_is_split_under_the_telegram_limit():
    qs = [AR.AQuestion(i, i, "C", "short_answer", "Question text " * 12, (), "model answer " * 8, "accepted", [], "Because. " * 30) for i in range(1, 15)]
    rows = [(1, q.id, "wrong", False) for q in qs]
    me = AR.analyse(qs, rows, threshold=60, min_responders=1).learners[1]
    text = AR.private_result_text(topic="T", total=14, me=me, questions={q.id: q for q in qs}, answers={q.id: "wrong" for q in qs}, threshold=60)
    parts = R.split_message(text)
    assert len(parts) > 1 and all(len(p) <= 4096 for p in parts)


# ================================================================ the weak concepts reach the topic selector
def test_the_hook_return_matches_how_phase_4_calls_it():
    src = (BACKEND / "app/cm/class_flow.py").read_text()
    assert "await HOOKS.review(repo, gw, chat_id, day, now)" in src and "await HOOKS.after_class(repo, gw, cd, s, outcome, now)" in src
    import inspect
    assert list(inspect.signature(AF.review_hook).parameters) == ["repo", "gw", "chat_id", "day", "now"]
    assert list(inspect.signature(AF.after_class_hook).parameters) == ["repo", "gw", "cd", "s", "outcome", "now"]


# ================================================================ wiring, migration, roles, settings, health
def test_the_migration_matches_the_models_for_every_new_table():
    mig = (BACKEND / "alembic/versions/0012_takeaway_assignments.py").read_text()
    models = (BACKEND / "app/database/models/cm_assign_models.py").read_text()
    assert 'down_revision = "0011"' in mig and 'revision = "0012"' in mig
    for table in ("cm_assignments", "cm_assignment_questions", "cm_assignment_requests", "cm_submissions", "cm_submission_answers"):
        assert f'__tablename__ = "{table}"' in models and f"CREATE TABLE {table} (" in mig, table
        body = models[models.index(f'__tablename__ = "{table}"'):]
        body = body[:body.index("\nclass ")] if "\nclass " in body else body
        model_cols = set(re.findall(r"^    (\w+): Mapped", body, re.M))
        sql = mig[mig.index(f"CREATE TABLE {table} ("):]
        sql = sql[:sql.index('""",')]
        sql_cols = {m for m in re.findall(r"^        (\w+) [A-Z]", sql, re.M) if m != "CONSTRAINT"}
        assert model_cols == sql_cols, (table, model_cols ^ sql_cols)
    assert "ADD COLUMN practice JSONB" in mig and "DROP COLUMN IF EXISTS practice" in mig
    for t in ("cm_submission_answers", "cm_submissions", "cm_assignment_requests", "cm_assignment_questions", "cm_assignments"):
        assert f"DROP TABLE IF EXISTS {t}" in mig[mig.index("DOWNGRADE_SQL"):] or t in mig[mig.index("DOWNGRADE_SQL"):]
    assert "uq_cm_assignments_session" in mig and "uq_cm_submissions_learner" in mig         # one assignment per class; one submission per learner
    init = (BACKEND / "app/database/models/__init__.py").read_text()
    assert "cm_assign_models" in init
    ids = sorted(p.name for p in (BACKEND / "alembic/versions").glob("*.py"))
    assert any(n.startswith("0012") for n in ids) and ids[-1] >= "0013"                # later phases add migrations on top of this one


def test_the_document_columns_are_all_present():
    models = (BACKEND / "app/database/models/cm_assign_models.py").read_text()
    want = {"cm_assignments": ["id", "session_id", "chat_id", "question_count", "generated_at"],
            "cm_assignment_questions": ["id", "assignment_id", "concept", "type", "text", "options", "correct_answer", "marking_rule"],
            "cm_assignment_requests": ["assignment_id", "learner_id", "requested_at", "delivered_at"],
            "cm_submissions": ["id", "assignment_id", "learner_id", "started_at", "submitted_at", "answered_count", "correct_count", "incorrect_count"],
            "cm_submission_answers": ["submission_id", "question_id", "answer", "is_correct"]}
    for table, cols in want.items():
        body = models[models.index(f'__tablename__ = "{table}"'):]
        body = body[:body.index("\nclass ")] if "\nclass " in body else body
        for c in cols:
            assert re.search(rf"^    {c}: Mapped", body, re.M), (table, c)


def test_roles_settings_and_group_keys():
    assert roles.can(roles.OWNER, "assignment.manage") and roles.can(roles.EDITOR, "assignment.manage") and not roles.can(roles.MODERATOR, "assignment.manage")
    assert roles.can(roles.OWNER, "assignment.run") and roles.can(roles.MODERATOR, "assignment.run") and not roles.can(roles.EDITOR, "assignment.run")
    for k, good, bad in (("assignment.paused", True, "x"), ("assignment.group_review", False, 3), ("assignment.private_results", True, None), ("assignment.review_questions", 5, 11)):
        assert k in C.DEFAULT_SETTINGS
        layers.VALIDATORS[k](good)
        try:
            layers.VALIDATORS[k](bad)
            assert False, k
        except ValueError:
            pass
    keys = {k for k, _l in group_rules.GROUP_SETTING_KEYS}
    assert {"assignment_table", "assignment.paused", "assignment.group_review", "assignment.private_results", "assignment.review_questions"} <= keys
    layers.VALIDATORS["assignment_table"]([{"min_pct": 0, "questions": 3}])


def test_a_failed_assign_job_is_critical_and_the_job_kinds_are_registered():
    assert jobs._is_critical(AF.KIND_CREATE) and jobs._is_critical(AF.KIND_RESULT) and jobs._is_critical(AF.KIND_REVIEW)
    room = Room5()
    assert set(AF.make_handlers(lambda: _cm(room.repo), room.gw, lambda: T0)) == {"assign.create", "assign.result", "assign.review"}


def test_the_button_is_a_piece_of_the_outbox_so_it_is_never_posted_twice():
    room = Room5(practice=practice_items(), cfg=_full_cfg())
    a = _open(room)
    assert [p["payload"].get("button", {}).get("text") for p in room.repo.pieces.values()] == [AR.BUTTON_LABEL]
    s = room.s
    asyncio.run(_say_again(room, s, a))
    assert len(room.gw.buttons) == 1                                            # the same outbox key: the same message
    asyncio.run(_say_again(room, s, replace(a, button_posts=1)))
    assert len(room.gw.buttons) == 2                                            # Post the button again is a new key, on purpose


async def _say_again(room, s, a):
    original = sflow.asyncio.sleep
    sflow.asyncio.sleep = _nosleep
    try:
        await AF.post_button(room.repo, room.gw, a, s, room.repo.cfg, room.now)
    finally:
        sflow.asyncio.sleep = original


def test_health_shows_assignment_trouble_with_the_next_step():
    comps = lambda **c: [x for x in health.components(defaultdict(int, {"chats_total": 1, "assign_total": 1, **c})) if x.name == "Take-away assignments"]
    assert comps(assign_open=1)[0].status == health.GREEN
    assert comps(assign_overdue=1)[0].status == health.RED and "Run the review now" in comps(assign_overdue=1)[0].detail
    assert comps(assign_missing=1)[0].status == health.AMBER and "Create now" in comps(assign_missing=1)[0].detail
    assert comps(assign_draft=1)[0].status == health.AMBER
    d = comps(assign_undelivered=2, assign_results_unconfirmed=1)[0]
    assert d.status == health.AMBER and "tapped for an assignment but it never reached them" in d.detail
    assert not [x for x in health.components(defaultdict(int, {"chats_total": 1})) if x.name == "Take-away assignments"]


def test_the_pages_the_router_the_bot_and_the_worker_are_wired():
    nav = (BACKEND / "app/admin_web/templates/_cm_nav.html").read_text()
    assert "/admin/cm/assignments/" in nav
    assert "cm_assign_router" in (BACKEND / "app/admin_web/router.py").read_text()
    disp = (ROOT / "bots/student_bot/dispatcher.py").read_text()
    assert disp.index("learning_router)") < disp.index("assignment_router)") < disp.index("include_router(router)")
    tasks = (BACKEND / "app/cm/tasks.py").read_text()
    assert "assign_flow.make_handlers" in tasks and "assign_flow.register()" in tasks
    assert "assign_counts" in (BACKEND / "app/admin_web/cm_router.py").read_text()
    store = (BACKEND / "app/cm/class_store.py").read_text()
    assert "class SqlClassRepo(SqlReportMixin, SqlTestMixin, SqlAssignMixin, ss.SqlSessionRepo)" in store             # Phase 8 put its mixin in front of Phase 7's
    from jinja2 import Environment, FileSystemLoader
    env = Environment(loader=FileSystemLoader(str(BACKEND / "app/admin_web/templates")))
    env.filters["cm_when"] = lambda d: str(d)
    env.filters["cm_pct"] = lambda n, d: str(n)
    for t in ("cm_assignments.html", "cm_assignment.html"):
        env.get_template(t)
    handlers = (ROOT / "bots/student_bot/assignment_handlers.py").read_text()
    assert "assign_store" in handlers and "get_chat_member" in handlers and "escape=False" in handlers and "sent:" in handlers
    routes = (BACKEND / "app/admin_web/cm_assign_router.py").read_text()
    for path in ("/create-now", "/{assignment_id}/regenerate", "/{assignment_id}/edit", "/{assignment_id}/repost", "/{assignment_id}/review", "/{assignment_id}/cancel", "/programme", "/table"):
        assert f'"{path}"' in routes, path
    for fn in ("create_now", "regenerate", "edit_questions", "post_button_again", "run_review_now", "cancel"):
        body = (BACKEND / "app/cm/assign_store.py").read_text()
        seg = body[body.index(f"def {fn}("):]
        seg = seg[:seg.index("\ndef ")]
        assert "_need(role," in seg and "audit(session" in seg, fn                        # every dashboard operation checks the role and writes an audit entry
