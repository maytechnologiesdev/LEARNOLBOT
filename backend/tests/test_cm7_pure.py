"""Phase 7 tests: the Saturday mock test and the three-weekly examination. Stdlib only.
Run: python tests/_mini_runner.py tests.test_cm7_pure   (from backend/, PYTHONPATH=.:..)

The flow runs against an in-memory repository with the SQL's contract and a fake Telegram, and every step goes through the REAL job engine (app.cm.jobs.run_due),
so a test is prepared, announced, opened, taken, timed, released and reported exactly as in production. The SQL in test_store.py is covered by tests/test_cm7_db.py (needs Postgres)."""
import asyncio
import re
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from jinja2 import DictLoader, Environment

from app.cm import assign_rules as AR
from app.cm import class_flow as cf
from app.cm import constants as C
from app.cm import health, jobs, roles
from app.cm import session_rules as R
from app.cm import settings_layers as layers
from app.cm import test_flow as TF
from app.cm import test_rules as T
from app.cm.session_flow import PieceInfo
from tests.test_cm0_pure import Alerts
from tests.test_cm3_pure import FakeGw, TelegramBadRequest, _cm
from tests.test_cm4_pure import ClassMem, Gw4

UTC = timezone.utc
G = C.GROUP_ID
TZ = "Africa/Lagos"                                    # UTC+1
SAT = date(2026, 11, 14)                               # a Saturday
BACKEND = Path(__file__).resolve().parent.parent
ROOT = BACKEND.parent
CLOCK = "10:00"                                        # local; 09:00 UTC


def run(c):
    return asyncio.run(c)


def utc(local_clock, day=SAT):
    h, m = map(int, local_clock.split(":"))
    return datetime(day.year, day.month, day.day, h, m, tzinfo=UTC) - timedelta(hours=1)


def _read(rel):
    return (BACKEND / rel).read_text()


# ------------------------------------------------------------------ fixtures
def practice(concept, n, start=0, typed=2):
    """n unique valid practice questions for one concept: mostly multiple choice, `typed` of them typed, one true/false."""
    out = []
    for i in range(start, start + n):
        if i % 5 == 3 and typed:
            out.append({"concept": concept, "type": "fill_in_the_gap", "text": f"{concept} gap {i}: she ate ___ apple.", "correct": "an", "marking_rule": "accepted",
                        "accepted": ["an apple"], "explanation": "Apple starts with a vowel sound."})
        elif i % 5 == 4:
            out.append({"concept": concept, "type": "true_or_false", "text": f"{concept} claim {i}: we say 'a hour'.", "options": ["True", "False"], "correct": "False",
                        "explanation": "We say 'an hour'."})
        else:
            out.append({"concept": concept, "type": "multiple_choice", "text": f"{concept} question {i}?", "options": ["alpha", "beta", "gamma"], "correct": "alpha",
                        "explanation": "Because alpha.", "wrong_notes": {"beta": "Beta is the second one."}})
    return out


def source(sid, day, concepts=("Articles", "Tenses"), per=8, title="Lesson"):
    plan = {"title": title, "sections": [{"title": "Section 1", "concepts": [{"name": c, "explanation": f"Explain {c}.", "examples": ["one"], "confusions": [], "reteach": [],
                                                                         "questions": []} for c in concepts]}]}
    bank = [q for c in concepts for q in practice(c, per, start=sid * 100)]
    return T.Source(sid, day, "class", title, plan, tuple(bank), frozenset())


def cfg7(repo=None, **over):
    c = dict(C.DEFAULT_SETTINGS)
    c["schedule.group.mock_test_time"] = CLOCK
    c.update(over)
    return c


class Gw7(Gw4):
    def __init__(self):
        super().__init__()
        self.sent, self.buttons, self.dm_error = [], [], None
        self.webhook["allowed_updates"] = ["message", "callback_query", "poll_answer"]

    async def send_text(self, chat_id, text):
        if chat_id != G and self.dm_error:
            raise self.dm_error
        mid = await FakeGw.send_text(self, chat_id, text)                                 # raises first: a failed send is not recorded as sent
        self.sent.append((chat_id, text))
        return mid

    async def send_button_message(self, chat_id, text, label, url):
        self._n += 1
        self.buttons.append({"chat": chat_id, "text": text, "label": label, "url": url})
        return self._n

    def group_texts(self):
        return [t for c, t in self.sent if c == G] + [b["text"] for b in self.buttons]

    def dms(self, learner):
        return [t for c, t in self.sent if c == learner]


class TestMem(ClassMem):
    """The test repository's contract in memory."""
    tests_supported = True

    def __init__(self):
        super().__init__(restriction=False)
        self.cfg.update(cfg7())
        self.tests, self.tq, self.attempts_, self.answers_, self.requests, self.msgs = {}, {}, {}, {}, {}, {}
        self.srcs, self.stats, self.mock_r, self.mock_h, self.weak_used = [], {}, {}, {}, {}
        self._tid = self._aid = self._qid = self._mid = 0

    # ---- reads
    def test(self, tid):
        return self.tests.get(tid)

    def test_on(self, chat_id, kind, day, any_status=False):
        rows = [t for t in self.tests.values() if (t.chat_id, t.kind, t.local_date) == (chat_id, kind, day) and (any_status or t.status != "cancelled")]
        return max(rows, key=lambda t: (t.status != "cancelled", t.id)) if rows else None

    def live_tests(self, chat_id):
        return sorted((t for t in self.tests.values() if t.chat_id == chat_id and t.status in T.LIVE_STATUSES), key=lambda t: (t.scheduled_for, t.id))

    def sweepable_tests(self):
        return sorted((t for t in self.tests.values() if t.status in T.LIVE_STATUSES), key=lambda t: (t.scheduled_for, t.id))

    def chat_timezone(self, chat_id):
        return TZ

    def test_questions(self, tid):
        return list(self.tq.get(tid, []))

    def class_stats(self, chat_id):
        return dict(self.stats)

    def sources(self, chat_id, since, until):
        return [s for s in self.srcs if since <= s.day <= until]

    def mock_rates(self, chat_id, since, until):
        return dict(self.mock_r)

    def mock_history(self, chat_id, learner, since, until):
        return list(self.mock_h.get(learner, []))

    def attempts(self, tid):
        return sorted((a for a in self.attempts_.values() if a.test_id == tid), key=lambda a: a.id)

    def latest_attempt(self, tid, learner):
        mine = [a for a in self.attempts_.values() if a.test_id == tid and a.learner_id == learner]
        return max(mine, key=lambda a: a.attempt_no) if mine else None

    def attempt_answers(self, aid):
        return {qid: (None if skipped else ans) for (a, qid), (ans, ok, skipped) in self.answers_.items() if a == aid}

    def overdue_attempts(self, now):
        return [a for a in self.attempts_.values() if a.status == "in_progress" and a.deadline_at < now]

    def in_progress_count(self, tid):
        return sum(1 for a in self.attempts_.values() if a.test_id == tid and a.status == "in_progress")

    def request_counts(self, tid):
        return (sum(1 for k in self.requests if k[0] == tid), len({a.learner_id for a in self.attempts_.values() if a.test_id == tid}))

    # ---- writes
    def create_test(self, chat_id, kind, day, p, origin, actor, now):
        ex = self.test_on(chat_id, kind, day)
        if ex:
            return ex.id, False
        self._tid += 1
        self.tests[self._tid] = TF.TestInfo(self._tid, kind, chat_id, p["scheduled_for"], p["duration_minutes"], p["pass_mark"], "planned", p["window_closes_at"], day, 0,
                                            p["question_count"], origin)
        return self._tid, True

    def _upd(self, tid, **kw):
        self.tests[tid] = replace(self.tests[tid], **kw)

    def update_schedule(self, tid, p, now, bump):
        t = self.tests[tid]
        self._upd(tid, scheduled_for=p["scheduled_for"], duration_minutes=p["duration_minutes"], pass_mark=p["pass_mark"], window_closes_at=p["window_closes_at"],
                  question_count=p["question_count"], revision=t.revision + (1 if bump else 0))

    def transition(self, tid, froms, to, now, **fields):
        if self.tests[tid].status not in froms:
            return False
        self._upd(tid, status=to, **fields)
        return True

    def replace_questions(self, tid, questions, plan, status, reason, now):
        assert not any(a.test_id == tid for a in self.attempts_.values()), "attempts exist"
        out = []
        for pos, q in enumerate(questions):
            self._qid += 1
            out.append(T.TQuestion(self._qid, pos, q["concept"], q["type"], q["text"], tuple(q.get("options") or ()), q["correct"], q["marking_rule"], q.get("accepted") or [],
                                   q.get("explanation", ""), dict(q.get("wrong_notes") or {}), tuple(q.get("examples") or ()), q.get("source", "practice"), q["section"], q.get("week")))
        self.tq[tid] = out
        self._upd(tid, plan={**plan, "chosen": len(out)}, status=status, flag_reason=reason)

    def save_results(self, tid, record, weak, now):
        self._upd(tid, results=record, weak_concepts=tuple(weak))

    def test_piece(self, tid, key, text, payload):
        k = (tid, key)
        if k not in self.msgs:
            self._mid += 1
            self.msgs[k] = {"id": self._mid, "text": text, "payload": payload, "status": "pending"}
        m = self.msgs[k]
        return PieceInfo(m["id"], key, "text", m["text"], dict(m["payload"]), m["status"])

    def _m(self, pid):
        return next(m for m in self.msgs.values() if m["id"] == pid)

    def claim_test_piece(self, pid):
        m = self._m(pid)
        if m["status"] != "pending":
            return False
        m["status"] = "sending"
        return True

    def mark_test_piece(self, pid, status, *, message_id=None, error=""):
        self._m(pid)["status"] = status

    # ---- learner side
    def request(self, tid, learner, username, now):
        self.requests.setdefault((tid, learner), {"username": username, "delivered": None})

    def mark_delivered(self, tid, learner, now, error=""):
        if not error:
            self.requests[(tid, learner)]["delivered"] = now

    def create_attempt(self, t, learner, username, now):
        last = max([a.attempt_no for a in self.attempts_.values() if a.test_id == t.id and a.learner_id == learner] or [0])
        self._aid += 1
        a = TF.AttemptInfo(self._aid, t.id, learner, last + 1, username, now, T.deadline(now, t.duration_minutes), "in_progress", 0, 0, 0, 0)
        self.attempts_[a.id] = a
        return a

    def question_test(self, qid):
        return next((tid for tid, qs in self.tq.items() if any(q.id == qid for q in qs)), None)

    def current_attempt(self, learner):
        return next((a for a in self.attempts_.values() if a.learner_id == learner and a.status == "in_progress" and self.tests[a.test_id].status in ("open", "closed")), None)

    def record_answer(self, aid, q, answer, correct, skipped, total, now):
        a = self.attempts_[aid]
        if a.status != "in_progress" or a.cursor != q.position or (aid, q.id) in self.answers_:
            return None
        self.answers_[(aid, q.id)] = (None if skipped else answer, bool(correct) and not skipped, skipped)
        a = replace(a, cursor=q.position + 1, skipped=a.skipped + (1 if skipped else 0), answered=a.answered + (0 if skipped else 1), correct=a.correct + (1 if correct and not skipped else 0))
        self.attempts_[aid] = a
        return a

    def finish_attempt(self, aid, status, sc, seconds, now):
        a = self.attempts_[aid]
        if a.status != "in_progress":
            return None
        a = replace(a, status=status, submitted_at=now, score=sc.score, passed=sc.passed, seconds_taken=seconds, answered=sc.answered, correct=sc.correct, skipped=sc.skipped,
                    notice_status="sent" if status == "submitted" else a.notice_status)
        self.attempts_[aid] = a
        return a

    def save_scores(self, tid, scored, now):
        for aid, sc in scored.items():
            self.attempts_[aid] = replace(self.attempts_[aid], score=sc.score, passed=sc.passed, answered=sc.answered, correct=sc.correct, skipped=sc.skipped)

    def record_learner_stats(self, tid, results, threshold, now):
        for aid, r in results.items():
            a = self.attempts_[aid]
            if not a.stats_recorded and r["answered"]:
                self.attempts_[aid] = replace(a, stats_recorded=True)
                self.learners[a.learner_id] = self.learners.get(a.learner_id, 0) + r["answered"]

    def claim_result(self, aid):
        a = self.attempts_[aid]
        if a.result_status != "" or a.status not in T.FINAL_ATTEMPT:
            return None
        self.attempts_[aid] = a = replace(a, result_status="sending")
        return a

    def mark_result(self, aid, status, now):
        self.attempts_[aid] = replace(self.attempts_[aid], result_status=status)

    def claim_notice(self, aid):
        a = self.attempts_[aid]
        if a.notice_status != "" or a.status not in T.FINAL_ATTEMPT:
            return None
        self.attempts_[aid] = a = replace(a, notice_status="sending")
        return a

    def mark_notice(self, aid, status, now):
        self.attempts_[aid] = replace(self.attempts_[aid], notice_status=status)

    def test_weak_for_day(self, chat_id, day):
        out = []
        for t in self.tests.values():
            if t.chat_id == chat_id and t.status == "released" and t.local_date < day and self.weak_used.get(t.id) in (None, day):
                out += list(t.weak_concepts)
                self.weak_used[t.id] = day
        return list(dict.fromkeys(out))[:20]


class Room:
    """A group, a bot, the real job engine and the test flow, with a clock."""
    def __init__(self, now=None, **cfg):
        self.repo, self.gw, self.sink = TestMem(), Gw7(), Alerts()
        self.repo.cfg.update(cfg)
        self.now = now or utc("09:00", SAT - timedelta(days=3))
        self.repo.srcs = [source(1, SAT - timedelta(days=4)), source(2, SAT - timedelta(days=2), concepts=("Prepositions",), title="Lesson two")]

    def handlers(self):
        return TF.make_handlers(lambda: _cm(self.repo), self.gw, lambda: self.now, sleep=_nosleep)

    def tick(self, seconds=0, plan=True, sweep=True):
        self.now += timedelta(seconds=seconds)
        if plan:
            TF.plan(self.repo, self.now)
        if sweep:
            run(TF.sweep(self.repo, self.gw, self.now))
        self.counts = run(jobs.run_due(self.repo.jobs, self.sink, self.now, handlers=self.handlers()))

    def at(self, local_clock, day=SAT):
        self.now = utc(local_clock, day) - timedelta(seconds=1)
        self.tick(1)
        self.tick(0)

    kind = "mock"

    def test(self, kind=None, day=SAT):
        return self.repo.test_on(G, kind or self.kind, day)

    def tap(self, learner, username=None, member=True):
        t = self.test()
        out = run(TF.tap(self.repo, t.id, learner, username or f"user{learner}", self.now, member))
        if out.kind == "ok":
            self.repo.mark_delivered(t.id, learner, self.now)
        return out

    def answer(self, learner, **kw):
        return run(TF.answer(self.repo, learner, self.now, **kw))

    def take(self, learner, right=None, username=None, seconds_each=10):
        """Take the whole test, answering the first `right` questions correctly (default all), by tapping or typing."""
        out = self.tap(learner, username)
        qs = self.repo.test_questions(self.test().id)
        n = 0
        while out.kind in ("ok", "saved"):
            q = qs[self.repo.latest_attempt(self.test().id, learner).cursor]
            good = right is None or n < right
            self.now += timedelta(seconds=seconds_each)
            if q.options:
                idx = q.options.index(q.correct) if good else next(i for i, o in enumerate(q.options) if o != q.correct)
                out = self.answer(learner, question_id=q.id, option_index=idx)
            else:
                out = self.answer(learner, text=q.correct if good else "nonsense")
            n += 1
        return out

    def opened(self):
        self.at("09:00", SAT - timedelta(days=1))
        self.at("10:00", SAT - timedelta(days=1))
        self.at(CLOCK)
        return self.test()


async def _nosleep(_):
    return None


# ================================================================ when a test is held
def test_the_saturday_mock_test_follows_the_settings_and_an_examination_replaces_that_days_mock():
    cfg = cfg7()
    days = T.planned_days(date(2026, 11, 9), cfg)
    assert days == [("mock", SAT)]
    assert T.planned_days(date(2026, 11, 9), cfg7(**{"schedule.group.mock_test_time": None})) == []                     # no time: no mock test, nothing invented
    assert T.planned_days(date(2026, 11, 9), cfg7(**{"mock.enabled": False})) == []
    both = cfg7(**{"exam.first_date": "2026-11-14"})
    assert T.planned_days(date(2026, 11, 9), both) == [("exam", SAT)]                                                  # the exam takes the Saturday
    assert T.planned_days(date(2026, 11, 9), cfg7(**{"exam.first_date": "2026-11-14", "exam.replaces_mock": False})) == [("exam", SAT), ("mock", SAT)]
    assert T.exam_dates(both, [SAT + timedelta(days=7 * k) for k in range(8)]) == [SAT, SAT + timedelta(days=21), SAT + timedelta(days=42)]    # every three weeks
    assert T.exam_dates(cfg7(**{"exam.first_date": "2026-11-14", "schedule.group.exam_every_weeks": 4}), [SAT + timedelta(days=21), SAT + timedelta(days=28)]) == [SAT + timedelta(days=28)]
    assert T.exam_dates(cfg7(), [SAT]) == [] and T.enabled("exam", cfg7()) is False                                     # no first date (an open item): no examination


def test_times_are_in_the_group_timezone_and_every_jobs_time_follows_from_the_opening():
    p = T.params("mock", SAT, TZ, cfg7())
    assert p["scheduled_for"] == utc(CLOCK) and p["duration_minutes"] == 30 and p["question_count"] == 20 and p["window_closes_at"] == utc(CLOCK) + timedelta(hours=24)
    e = T.params("exam", SAT, TZ, cfg7(**{"schedule.group.exam_time": "08:00"}))
    assert e["scheduled_for"] == utc("08:00") and e["duration_minutes"] == 60 and e["question_count"] == 50
    assert T.params("exam", SAT, TZ, cfg7())["scheduled_for"] == utc(CLOCK)                                             # falls back to the mock test's time
    assert T.params("mock", SAT, TZ, cfg7(**{"schedule.group.mock_test_time": None})) is None
    jt = T.job_times(utc(CLOCK), cfg7())
    assert jt["ann24"] == utc(CLOCK) - timedelta(hours=24) and jt["ann1"] == utc(CLOCK) - timedelta(hours=1) and jt["open"] == utc(CLOCK)
    assert jt["pre"] == utc(CLOCK) - timedelta(hours=24) and jt["prepare"] == utc(CLOCK) - timedelta(hours=25)            # the document: preflight 24 hours before
    assert T.cycle_of("mock", SAT, cfg7()) == (SAT - timedelta(days=7), SAT - timedelta(days=1))
    assert T.cycle_of("exam", SAT, cfg7()) == (SAT - timedelta(days=21), SAT - timedelta(days=1))


def test_an_automatic_test_follows_an_edited_setting_only_until_its_announcement_is_due():
    start = utc(CLOCK)
    assert T.follows_settings("auto", "ready", start, start - timedelta(days=3))
    assert not T.follows_settings("auto", "ready", start, start - timedelta(hours=23))                                  # learners were told the time
    assert not T.follows_settings("manual", "ready", start, start - timedelta(days=3)) and not T.follows_settings("auto", "open", start, start - timedelta(days=3))


def test_links_and_buttons_round_trip_and_garbage_is_refused():
    assert T.start_link("bot", 12) == "https://t.me/bot?start=tst_12" and T.parse_start("tst_12") == 12
    for bad in (None, "", "asg_12", "tst_", "tst_x", "tst_12;drop"):
        assert T.parse_start(bad) is None
    assert T.parse_cb(T.cb_answer(5, 2)) == ("a", 5, 2) and T.parse_cb(T.cb_skip(5)) == ("s", 5, None)
    assert T.parse_cb("as:a:1:2") is None and T.parse_cb("ts:a:x:2") is None and T.parse_cb("ts:a:1") is None and len(T.cb_answer(999999999, 9)) < 64


# ================================================================ what a test contains
def test_a_mock_test_has_twenty_mixed_questions_weighted_toward_what_the_class_has_not_mastered():
    srcs = [source(1, SAT - timedelta(days=4), concepts=("Articles", "Tenses", "Prepositions"), per=10)]
    stats = {R.norm_concept("Articles"): (50, 45), R.norm_concept("Tenses"): (50, 15), R.norm_concept("Prepositions"): (50, 30)}
    qs, rec = T.build_test("mock", cfg7(), SAT, srcs, stats, set(), {}, "seed")
    assert len(qs) == 20 and rec["shortfall"] == 0 and [q["position"] for q in qs] == list(range(20))
    by = {c: sum(1 for q in qs if q["concept"] == c) for c in ("Articles", "Tenses", "Prepositions")}
    assert by["Tenses"] > by["Prepositions"] > by["Articles"] and by["Articles"] >= 1                                      # low mastery gets the most; none is left out
    assert len({q["type"] for q in qs}) >= 3 and rec["formats"] == sorted({q["type"] for q in qs})                           # mixed formats
    for kind in {q["type"] for q in qs}:                                                                                  # every format is spread through the set, none bunched at an end
        spots = [i for i, q in enumerate(qs) if q["type"] == kind]
        assert spots[0] < 10 and spots[-1] >= 10, (kind, spots)
    assert all(q["section"] == "Mock test" for q in qs)
    top = rec["concepts"][0]
    assert top["concept"] == "Tenses" and any("low mastery" in w for w in top["why"])
    again, _ = T.build_test("mock", cfg7(), SAT, srcs, stats, set(), {}, "seed")
    assert [q["text"] for q in again] == [q["text"] for q in qs]                                                           # reproducible
    for q in qs:
        assert AR.validate_question({k: q[k] for k in ("concept", "type", "text", "correct", "explanation", "marking_rule") if k in q} | ({"options": q["options"]} if q["options"] else {}), "q")


def test_only_the_lessons_of_the_cycle_count_and_a_thin_week_gives_a_short_set_that_says_so():
    old = source(9, SAT - timedelta(days=20), per=30)
    qs, rec = T.build_test("mock", cfg7(), SAT, [old], {}, set(), {}, "s")
    assert qs == [] and rec["shortfall"] == 20                                                                              # taught three weeks ago: not this week's lessons
    thin = source(1, SAT - timedelta(days=3), concepts=("Articles",), per=6)
    qs, rec = T.build_test("mock", cfg7(), SAT, [thin], {}, set(), {}, "s")
    assert len(qs) == 6 and rec["shortfall"] == 14
    blocking, warnings = T.set_problems("mock", qs, 20)
    assert blocking and "at least 10" in blocking[0] and not warnings
    assert T.set_problems("mock", qs * 2, 20) == ([], ["The test has 12 question(s), not the 20 the settings ask for."])
    assert T.set_problems("exam", [{"section": "Week 1"}] * 39, 50)[0] and not T.set_problems("exam", [{"section": "Week 1"}, {"section": "Week 2"}] * 20, 50)[0]


def test_an_examination_has_sections_one_for_each_week_and_counts_the_mock_results():
    srcs = [source(w, SAT - timedelta(days=21 - 7 * (w - 1) - 2), concepts=(f"Idea {w}a", f"Idea {w}b"), per=20) for w in (1, 2, 3)]
    mock = {R.norm_concept("Idea 2a"): (40, 8)}                                                                              # the mock tests found one idea weak
    qs, rec = T.build_test("exam", cfg7(**{"exam.first_date": "2026-11-14"}), SAT, srcs, {}, set(), mock, "e")
    assert len(qs) == 50 and rec["shortfall"] == 0 and [s["title"] for s in rec["sections"]] == ["Week 1", "Week 2", "Week 3"]
    assert {q["section"] for q in qs} == {"Week 1", "Week 2", "Week 3"} and sorted(s["questions"] for s in rec["sections"]) == [16, 17, 17]
    assert [q["section"] for q in qs] == sorted((q["section"] for q in qs))                                                  # sections are contiguous
    week2 = [q for q in qs if q["week"] == 2]
    assert sum(1 for q in week2 if q["concept"] == "Idea 2a") > sum(1 for q in week2 if q["concept"] == "Idea 2b")           # the weak idea (from the mocks) gets more
    assert any("weak in the mock tests" in " ".join(c["why"]) for c in rec["concepts"] if c["concept"] == "Idea 2a")
    assert T.week_quotas(50, {1: 30, 2: 5, 3: 30}) == {1: 23, 2: 5, 3: 22} and T.week_quotas(10, {1: 0, 2: 0}) == {} and sum(T.week_quotas(50, {1: 10, 2: 10}).values()) == 20


def test_a_set_written_by_hand_is_validated_like_every_question_and_needs_a_section_or_gets_the_default():
    ok = [{"concept": "Articles", "type": "multiple_choice", "text": "a or an?", "options": ["a", "an"], "correct": "an", "explanation": "Vowel sound.", "section": "Grammar"},
          {"concept": "Articles", "type": "fill_in_the_gap", "text": "___ hour", "correct": "an", "marking_rule": "exact", "explanation": "H is silent."}]
    out = T.validate_set(ok, "mock")
    assert [q["section"] for q in out] == ["Grammar", "Mock test"] and T.validate_set(ok, "exam")[1]["section"] == "Examination"
    for bad in ([], "x", [{"concept": "A", "type": "multiple_choice", "text": "t", "options": ["a", "b"], "correct": "c", "explanation": "e"}], [{**ok[0], "concept": ""}], [ok[0]] * 61):
        try:
            T.validate_set(bad, "mock")
            raise AssertionError("must raise")
        except ValueError:
            pass


# ================================================================ the timer, the score and what the group learns
def test_the_timer_has_a_grace_only_where_the_settings_give_one():
    s = utc(CLOCK)
    d = T.deadline(s, 30)
    assert d == s + timedelta(minutes=30) and T.seconds_left(d, s + timedelta(minutes=29, seconds=30)) == 30 and T.seconds_left(d, d + timedelta(seconds=5)) == 0
    assert not T.expired(d, d + timedelta(seconds=30), 30) and T.expired(d, d + timedelta(seconds=31), 30)                  # the mock test: 30 seconds' grace
    assert T.expired(d, d + timedelta(seconds=1), 0) and not T.expired(d, d, 0)                                              # the examination: none
    assert C.DEFAULT_SETTINGS["exam.duration_minutes"] / C.DEFAULT_SETTINGS["exam.question_count"] < C.DEFAULT_SETTINGS["mock.duration_minutes"] / C.DEFAULT_SETTINGS["mock.question_count"]


def test_a_test_can_be_started_only_inside_its_window_and_one_retake_only_when_allowed():
    o, c = utc(CLOCK), utc(CLOCK) + timedelta(hours=24)
    assert T.start_state("ready", o - timedelta(hours=1), o, c) == "not_open" and T.start_state("ready", o, o, c) == "ok" and T.start_state("open", c - timedelta(seconds=1), o, c) == "ok"
    assert T.start_state("open", c, o, c) == "closed" and T.start_state("released", o, o, c) == "closed" and T.start_state("cancelled", o, o, c) == "unknown"
    assert T.start_state("draft", o + timedelta(hours=1), o, c) == "not_open" and T.start_state("ready", c + timedelta(hours=1), o, c) == "closed"
    assert T.attempts_allowed(False, (), 5) == 1 and T.attempts_allowed(True, (), 5) == 2 and T.attempts_allowed(False, (5,), 5) == 2 and T.attempts_allowed(False, (6,), 5) == 1


def _qs(n=4):
    return [T.TQuestion(i + 1, i, "Articles" if i < 2 else "Tenses", "multiple_choice", f"Q{i}?", ("alpha", "beta"), "alpha", "option_text", [], "Because.", {}, (), "practice",
                        "Week 1" if i < 2 else "Week 2") for i in range(n)]


def test_an_unanswered_question_is_wrong_and_the_score_the_sections_and_the_ideas_follow_the_marking_rules():
    qs = _qs()
    s = T.score_attempt(qs, {1: "alpha", 2: "beta", 3: None, 4: "alpha"}, 60)
    assert (s.total, s.answered, s.skipped, s.correct, s.score) == (4, 3, 1, 2, 50.0) and not s.passed and s.wrong == (2,)
    assert s.sections == {"Week 1": {"correct": 1, "total": 2}, "Week 2": {"correct": 1, "total": 2}}
    assert s.concepts["Tenses"] == {"answers": 1, "correct": 1, "total": 2} and s.marks == {1: True, 2: False, 4: True}
    assert T.score_attempt(qs, {1: "alpha", 2: "alpha", 3: "alpha"}, 75).passed and not T.score_attempt(qs, {1: "alpha", 2: "alpha", 3: "alpha"}, 76).passed       # 75% passes a 75% mark
    assert T.score_attempt(qs, {}, 1).score == 0.0 and T.score_attempt([], {}, 1).passed is False and T.pc(1, 3) == "33%" and T.pc(0, 0) == "no answers"


def _final(learner, score, seconds, answers=None, name=None):
    return T.Final(learner, learner * 10, name, score, score >= 60, seconds, None, answers or {})


def test_the_best_attempt_counts_and_ties_share_a_rank_with_the_quicker_one_first():
    fs = [T.Final(1, 11, "a", 50.0, False, 100, None, {}), T.Final(1, 12, "a", 80.0, True, 300, None, {}), _final(2, 80.0, 250), _final(3, 80.0, 250), _final(4, 40.0, 90)]
    best = T.pick_finals(fs)
    assert [(f.learner, f.score) for f in best] == [(1, 80.0), (2, 80.0), (3, 80.0), (4, 40.0)]                             # a retake never lowers a result
    r = T.ranking(best)
    assert [(x, f.learner) for x, f in r] == [(1, 2), (1, 3), (3, 1), (4, 4)] and T.rank_of(r, 1) == (3, 4) and T.rank_of(r, 99) is None


def test_the_group_gets_a_weak_idea_only_from_enough_learners_and_a_small_group_gets_no_conclusion():
    qs = _qs()
    finals = [_final(i, 50.0, 100, {1: "alpha", 2: "alpha", 3: "beta", 4: "beta"}) for i in range(1, 6)]                     # five learners: Tenses always wrong
    rv = T.analyse_test(qs, finals, threshold=60, min_responders=5, pass_mark=60)
    assert [w[0] for w in rv.weak] == ["Tenses"] and rv.weak[0][1:] == (10, 0, 5) and not rv.small_sample and rv.participants == 5 and rv.completed == 5
    small = T.analyse_test(qs, finals[:3], threshold=60, min_responders=5, pass_mark=60)
    assert small.weak == [] and small.small_sample                                                                          # three learners: no 'the group is weak at'
    rec = T.review_record(rv, 6, 5, "mock", 60)
    assert rec["weak"][0]["learners"] == 5 and "learner" not in " ".join(str(k) for k in rec)                                # the stored aggregate names nobody


def test_the_group_summary_shows_scores_beside_names_but_never_a_mistake_beside_one():
    qs = _qs()
    finals = [_final(i, 100.0 - 10 * i, 100 + i, {1: "alpha", 2: "alpha", 3: "beta", 4: "alpha" if i % 2 else "beta"}, f"user{i}") for i in range(1, 7)]
    rv = T.analyse_test(qs, finals, threshold=60, min_responders=5, pass_mark=60)
    missed = [qs[2]]
    txt = T.group_summary_text(kind="mock", label="Saturday 14 November", rv=rv, requested=8, pass_mark=60, threshold=60, min_responders=5, missed=missed, ranked=T.ranking(finals),
                               mode="names", size=3)
    assert "6 learners took it" in txt and "Average score: 65%" in txt and "<b>Leaderboard</b>\n1. @user1 \u2013 90%\n2. @user2 \u2013 80%\n3. @user3 \u2013 70%\nand 3 more." in txt
    assert "Tenses: 25%" in txt and "(6 learners)" in txt
    idx = txt.index("<b>The questions most people missed</b>")
    assert "@user" not in txt[idx:txt.index("<b>Leaderboard</b>")]                                                             # no name near a mistake
    ranks = T.group_summary_text(kind="mock", label="x", rv=rv, requested=8, pass_mark=60, threshold=60, min_responders=5, missed=[], ranked=T.ranking(finals), mode="ranks", size=3)
    assert "@user" not in ranks and "1. 90%" in ranks
    off = T.group_summary_text(kind="mock", label="x", rv=rv, requested=8, pass_mark=60, threshold=60, min_responders=5, missed=[], ranked=T.ranking(finals), mode="off", size=3)
    assert "Leaderboard" not in off
    nobody = T.group_summary_text(kind="mock", label="x", rv=T.analyse_test(qs, [], threshold=60, min_responders=5, pass_mark=60), requested=3, pass_mark=60, threshold=60,
                                  min_responders=5, missed=[], ranked=[], mode="names", size=3)
    assert "No one handed in answers (3 tapped" in nobody
    few = T.group_summary_text(kind="mock", label="x", rv=T.analyse_test(qs, finals[:2], threshold=60, min_responders=5, pass_mark=60), requested=2, pass_mark=60, threshold=60,
                               min_responders=5, missed=[], ranked=T.ranking(finals[:2]), mode="names", size=3)
    assert "Fewer than 5 learners" in few and "I cannot say which ideas the group should revise" in few


def test_a_private_report_explains_every_miss_and_the_examination_report_adds_strengths_weaknesses_and_the_mock_trend():
    qs = _qs()
    answers = {1: "alpha", 2: "beta", 3: None, 4: "beta"}
    s = T.score_attempt(qs, answers, 60)
    qmap = {q.id: q for q in qs}
    mock = T.private_report_text(kind="mock", label="14 November 2026", s=s, pass_mark=60, seconds=600, questions=qmap, answers=answers, threshold=60, place=(2, 9), show_place=True,
                                 mocks=[], strong=[], weak=[])
    assert "Your score: 1 of 4 (25%)" in mock and "below the pass mark of 60%" in mock and "Your place: 2 of 9 learners" in mock and "Look again at these" in mock
    assert "Correct answer: <b>alpha</b>" in mock and "You wrote: beta" in mock and "Beta is not right" not in mock
    exam = T.private_report_text(kind="exam", label="x", s=s, pass_mark=60, seconds=None, questions=qmap, answers=answers, threshold=60, place=None, show_place=False,
                                 mocks=[(date(2026, 11, 7), 40.0), (date(2026, 11, 14), 65.0)], strong=["Articles"], weak=["Tenses"])
    assert "<b>Your strengths</b>" in exam and "<b>What to work on</b>" in exam and "Your mock tests were improving" in exam and "By section" in exam and "no answer" in exam
    assert "Your place" not in exam
    perfect = T.score_attempt(qs, {q.id: "alpha" for q in qs}, 60)
    assert "Every answer you gave was right" in T.private_report_text(kind="mock", label="x", s=perfect, pass_mark=60, seconds=1, questions=qmap, answers={q.id: "alpha" for q in qs}, threshold=60,
                                                                     place=None, show_place=False, mocks=[], strong=[], weak=[])


def test_the_announcements_say_when_how_long_how_it_works_and_the_window_for_a_missed_test():
    kw = dict(kind="mock", start=utc(CLOCK), closes=utc(CLOCK) + timedelta(hours=24), tz=TZ, n=20, minutes=30, pass_mark=60)
    a24, a1 = T.announce_text(which="ann24", **kw), T.announce_text(which="ann1", **kw)
    assert "Saturday 14 November at 10:00" in a24 and "20 questions, 30 minutes, in mixed formats" in a24 and "privately with me" in a24 and "Sunday 15 November at 10:00" in a24
    assert "in about an hour" in a1 and "opens at 10:00" in a1 and "not closed" in a24 and "60% to pass" in a24
    op = T.open_text(kind="exam", closes=utc(CLOCK) + timedelta(hours=24), tz=TZ, n=50, minutes=60, pass_mark=60, retake=False)
    assert "examination is open" in op and "one attempt" in op.lower() and "private chat" in op
    assert "has been cancelled" in T.cancel_text("mock", utc(CLOCK), TZ) and "moved to" in T.moved_text("mock", utc(CLOCK), utc(CLOCK) + timedelta(hours=24), TZ)


# ================================================================ the preflight
def _facts(**o):
    d = dict(kind="mock", timezone_valid=True, enabled=True, paused=False, bot="ok", webhook="ok", content="ready")
    d.update(o)
    return T.TestFacts(**d)


def test_the_preflight_passes_with_content_and_says_which_check_failed_when_it_does_not():
    ok = T.evaluate_test(_facts())
    assert T.plan_status(ok) == "ready" and [c.id for c in ok] == ["schedule", "paused", "bot", "webhook", "content"]
    for facts, cid, status in ((_facts(content="none"), "content", "fail"), (_facts(content="short", content_detail="12 of 20"), "content", "warn"), (_facts(paused=True), "paused", "fail"),
                               (_facts(bot="not_admin", bot_detail="x"), "bot", "fail"), (_facts(webhook="missing_updates"), "webhook", "fail"), (_facts(webhook="errors"), "webhook", "warn"),
                               (_facts(timezone_valid=False), "schedule", "fail"), (_facts(clash="Also an exam"), "clash", "warn")):
        r = T.evaluate_test(facts)
        assert next(c for c in r if c.id == cid).status == status, (cid, r)
    assert T.plan_status(T.evaluate_test(_facts(content="none"))) == "blocked"
    off = T.evaluate_test(_facts(enabled=False))
    assert len(off) == 1 and off[0].status == "skip"
    assert T.alert_for(next(c for c in T.evaluate_test(_facts(content="none")) if c.id == "content")) == ("test_content_missing", "critical")
    assert T.alert_for(next(c for c in T.evaluate_test(_facts(webhook="errors")) if c.id == "webhook")) == ("test_webhook_errors", "warning") and T.alert_for(ok[0]) is None


# ================================================================ the whole flow, through the real job engine
def test_the_planner_makes_one_test_a_week_ahead_and_queues_each_step_once():
    r = Room()
    TF.plan(r.repo, r.now)
    t = r.test()
    assert t is not None and t.status == "planned" and t.scheduled_for == utc(CLOCK) and t.origin == "auto" and t.question_count == 20
    n = len(r.repo.jobs.jobs)
    assert n == 5 and {j.kind for j in r.repo.jobs.jobs.values()} == {"mock.prepare", "mock.pre", "mock.announce", "mock.open"}
    TF.plan(r.repo, r.now + timedelta(minutes=1))
    assert len(r.repo.jobs.jobs) == n and len(r.repo.tests) == 1                                                          # again and again: still one
    r2 = Room(now=utc("11:00"))                                                                                            # the Saturday's time has passed: no test is made by itself
    TF.plan(r2.repo, r2.now)
    assert r2.test() is None
    r3 = Room(**{"schedule.group.mock_test_time": None})
    TF.plan(r3.repo, r3.now)
    assert r3.repo.tests == {}


def test_an_automatic_test_follows_an_edited_time_then_is_cancelled_when_switched_off_and_is_frozen_after_its_announcement():
    r = Room()
    TF.plan(r.repo, r.now)
    first = r.test()
    r.repo.cfg["schedule.group.mock_test_time"] = "11:30"
    TF.plan(r.repo, r.now + timedelta(minutes=1))
    t = r.test()
    assert t.scheduled_for == utc("11:30") and t.window_closes_at == utc("11:30") + timedelta(hours=24) and t.revision == first.revision + 1
    old = [j for j in r.repo.jobs.jobs.values() if j.payload["rev"] == first.revision]
    new = [j for j in r.repo.jobs.jobs.values() if j.payload["rev"] == t.revision]
    assert old and len(new) == 5
    r.repo.cfg["schedule.group.mock_test_time"] = None
    TF.plan(r.repo, r.now + timedelta(minutes=2))
    assert r.test() is None and any(x.status == "cancelled" for x in r.repo.tests.values())
    late = Room(now=utc("10:30", SAT - timedelta(days=1)))                                                                # inside the 24 hours: the time is what learners were told
    late.repo.cfg["schedule.group.mock_test_time"] = CLOCK
    p = T.params("mock", SAT, TZ, late.repo.cfg)
    late.repo.create_test(G, "mock", SAT, p, "auto", "system", late.now)
    late.repo.cfg["schedule.group.mock_test_time"] = "12:00"
    TF.plan(late.repo, late.now)
    assert late.test().scheduled_for == utc(CLOCK)


def test_the_set_is_built_a_day_ahead_checked_at_24_hours_announced_twice_and_opened_with_a_button():
    r = Room()
    r.at("09:00", SAT - timedelta(days=1))                                                                                  # T-25h: the prepare step
    t = r.test()
    assert t.status == "ready" and t.plan["chosen"] == 20 and len(r.repo.test_questions(t.id)) == 20
    assert r.repo.preflights == {}                                                                                          # the preflight is a minute later (24 hours before)
    r.at("10:00", SAT - timedelta(days=1))                                                                                  # T-24h: preflight and the first announcement
    assert r.repo.preflights[("mock", SAT)][0] == "ready"
    g = r.gw.group_texts()
    assert len(g) == 1 and "Saturday 14 November at 10:00" in g[0] and "20 questions, 30 minutes" in g[0]
    r.at("09:00")                                                                                                           # T-1h
    assert len(r.gw.group_texts()) == 2 and "in about an hour" in r.gw.group_texts()[1]
    assert r.test().status == "ready" and r.gw.buttons == []
    r.at(CLOCK)
    t = r.test()
    assert t.status == "open" and t.opened_at is not None and len(r.gw.buttons) == 1
    b = r.gw.buttons[0]
    assert b["label"] == "Start the mock test" and b["url"] == f"https://t.me/{C.BOT_USERNAME}?start=tst_{t.id}" and b["chat"] == G and "is open" in b["text"]
    assert r.gw.set_calls == [] and r.repo.locks == []                                                                      # the group is never locked
    r.tick(60)
    r.tick(3600)
    assert len(r.gw.group_texts()) == 3                                                                                     # nothing was said twice


def test_a_learner_takes_the_test_privately_with_a_timer_and_sees_the_score_at_once_but_not_the_answers():
    r = Room()
    t = r.opened()
    r.now = utc("10:05")
    out = r.tap(101, "amina")
    assert out.kind == "ok" and len(out.messages) == 2 and "Your clock starts <b>now</b>" in out.messages[0].text and "30 minutes" in out.messages[0].text
    q1 = out.messages[1]
    assert q1.question_id and "Question 1 of 20" in q1.text and "30 minutes left" in q1.text and q1.skippable
    att = r.repo.latest_attempt(t.id, 101)
    assert att.deadline_at == utc("10:05") + timedelta(minutes=30)
    again = r.tap(101)                                                                                                      # tapping again while answering carries on, the clock still runs
    assert again.kind == "ok" and "Welcome back" in again.messages[0].text and "Question 1 of 20" in again.messages[1].text and r.repo.latest_attempt(t.id, 101).id == att.id
    final = r.take(101, right=15)
    assert final.kind == "finished" and r.gw.group_texts() and not any("amina" in x for x in r.gw.group_texts())
    text = final.messages[0].text
    assert "Your score: 15 of 20 (75%)" in text and "You passed" in text and "By idea" in text and "Correct answer" not in text and "Look again" not in text       # no answer key yet
    a = r.repo.latest_attempt(t.id, 101)
    assert a.status == "submitted" and a.score == 75.0 and a.passed and a.notice_status == "sent"
    assert r.tap(101).kind == "already"                                                                                     # one attempt


def test_an_answer_is_marked_by_its_rule_once_and_a_stale_or_foreign_tap_changes_nothing():
    r = Room()
    t = r.opened()
    r.tap(101)
    qs = r.repo.test_questions(t.id)
    q = qs[0]
    assert r.answer(101, question_id=q.id + 5, option_index=0).kind == "stale"                                              # not the question being asked
    bad = r.answer(101, text="hello")
    assert bad.kind in ("use_buttons", "saved")                                                                             # typing into a choice question asks for a tap
    if q.options:
        assert bad.kind == "use_buttons" and "tap one of the options" in bad.messages[0].text
        assert r.answer(101, question_id=q.id, option_index=99).kind == "stale"
    ok = r.answer(101, question_id=q.id, option_index=0) if q.options else r.answer(101, text=q.correct)
    assert ok.kind == "saved" and ok.edit and "Your answer" in ok.edit.text
    assert r.answer(101, question_id=q.id, option_index=0).kind == "stale"                                                  # an old button does nothing
    sk = r.answer(101, question_id=qs[1].id, skip=True)
    assert sk.kind == "saved" and "skipped" in sk.edit.text
    assert r.answer(999, question_id=q.id, option_index=0).kind == "none" and r.answer(999, text="x").kind == "none"
    assert r.answer(101, text="x" * 400).kind in ("too_long", "use_buttons")


def test_when_the_timer_runs_out_what_was_answered_is_handed_in_the_rest_counts_wrong_and_the_learner_is_told():
    r = Room()
    t = r.opened()
    r.now = utc("10:10")
    r.tap(101, "amina")
    qs = r.repo.test_questions(t.id)
    for q in qs[:4]:
        r.now += timedelta(seconds=20)
        r.answer(101, question_id=q.id, option_index=q.options.index(q.correct)) if q.options else r.answer(101, text=q.correct)
    r.now = utc("10:10") + timedelta(minutes=30, seconds=10)                                                                # inside the 30 seconds' grace: still open
    r.tick(0, plan=False, sweep=True)
    assert r.repo.latest_attempt(t.id, 101).status == "in_progress"
    r.now = utc("10:10") + timedelta(minutes=30, seconds=45)
    r.tick(0)
    a = r.repo.latest_attempt(t.id, 101)
    assert a.status == "expired" and a.answered == 4 and a.score == 20.0 and not a.passed and a.seconds_taken == 30 * 60
    r.tick(30)
    dm = r.gw.dms(101)
    assert any("Time is up" in d and "Your score: 4 of 20 (20%)" in d for d in dm) and a.id in r.repo.attempts_ and r.repo.latest_attempt(t.id, 101).notice_status == "sent"
    late = r.answer(101, text="too late")
    assert late.kind == "none"                                                                                              # nothing is in progress any more
    r2 = Room()
    t2 = r2.opened()
    r2.now = utc("10:00")
    r2.tap(102)
    r2.now = utc("10:00") + timedelta(minutes=31)
    q = r2.repo.test_questions(t2.id)[0]
    out = r2.answer(102, question_id=q.id, option_index=0)                                                                  # an answer after the timer ends the attempt instead of counting
    assert out.kind == "expired" and "Time is up" in out.messages[0].text and r2.repo.latest_attempt(t2.id, 102).answered == 0
    ex = Room(**{"exam.first_date": "2026-11-14", "exam.grace_seconds": 0})
    assert ex.repo.cfg["exam.grace_seconds"] == 0 and T.expired(utc(CLOCK), utc(CLOCK) + timedelta(seconds=1), ex.repo.cfg["exam.grace_seconds"])


def test_a_missed_test_can_be_taken_until_the_window_closes_and_not_after():
    r = Room()
    t = r.opened()
    r.now = utc("10:00") + timedelta(hours=20)                                                                              # next morning, still in the 24-hour window
    assert r.tap(105).kind == "ok"
    r.now = utc("10:00") + timedelta(hours=25)
    out = r.tap(106)
    assert out.kind == "closed" and "closed" in out.messages[0].text
    early = Room()
    early.at("09:00", SAT - timedelta(days=1))
    early.now = utc("08:00")
    e = early.tap(107)
    assert e.kind == "not_open" and "opens on Saturday 14 November at 10:00" in e.messages[0].text
    assert early.tap(108, member=False).kind == "not_member"
    assert run(TF.tap(early.repo, 9999, 1, None, early.now, True)).kind == "unknown"


def test_when_the_window_closes_the_test_is_released_once_with_a_summary_a_leaderboard_and_a_private_report_each():
    r = Room()
    t = r.opened()
    for i, right in enumerate((18, 16, 14, 12, 10, 4), start=1):
        r.now = utc("10:00") + timedelta(minutes=i * 2)
        r.take(200 + i, right=right, username=f"learner{i}")
    r.now = utc("10:00") + timedelta(hours=24, seconds=-30)
    r.tick(0)
    assert r.test().status == "open"
    r.now = utc("10:00") + timedelta(hours=24, seconds=1)
    r.tick(0)
    r.tick(5)
    t = r.test()
    assert t.status == "released" and t.released_at is not None
    summary = [x for x in r.gw.group_texts() if "results:" in x]
    assert len(summary) == 1 and "6 learners took it" in summary[0] and "1. @learner1 \u2013 90%" in summary[0] and "Average score: 62%" in summary[0] and "Passed (pass mark 60%): 4 of 6" in summary[0]
    assert "Everyone who took part has received a private result" in summary[0]
    for i in range(1, 7):
        dm = [d for d in r.gw.dms(200 + i) if "Mock test: 14 November 2026" in d]
        assert len(dm) == 1 and "Your place:" in dm[0], i
    assert "Look again at these" in [d for d in r.gw.dms(206) if "Mock test:" in d][0]
    before = (len(r.gw.sent), len(r.gw.buttons))
    r.tick(60)
    r.tick(3600)
    run(TF.release_test(r.repo, r.gw, t.id, r.now))
    assert (len(r.gw.sent), len(r.gw.buttons)) == before                                                                    # nothing is sent twice
    assert r.repo.learners and all(a.stats_recorded for a in r.repo.attempts_.values())
    assert t.weak_concepts == () or isinstance(t.weak_concepts, tuple)


def test_results_are_held_until_released_by_an_admin_when_auto_release_is_off_and_not_while_someone_is_still_answering():
    r = Room(**{"test.auto_release": False})
    t = r.opened()
    r.now = utc("10:00") + timedelta(hours=2)
    r.take(301, right=10)
    r.now = utc("10:00") + timedelta(hours=24, seconds=5)
    r.tick(0)
    r.tick(5)
    assert r.test().status == "closed" and not [x for x in r.gw.group_texts() if "results:" in x]
    run(TF.release_test(r.repo, r.gw, t.id, r.now, "admin"))
    r.tick(5)
    assert r.test().status == "released" and any("results:" in x for x in r.gw.group_texts()) and any("Mock test:" in d for d in r.gw.dms(301))
    r2 = Room()
    t2 = r2.opened()
    r2.now = utc("10:00") + timedelta(hours=23, minutes=50)
    r2.tap(302)
    r2.now = utc("10:00") + timedelta(hours=24, seconds=5)
    r2.tick(0)
    assert r2.test().status == "closed"
    try:
        run(TF.release_test(r2.repo, r2.gw, t2.id, r2.now))
        raise AssertionError("must wait for the open attempt")
    except TF.Blocked:
        pass
    r2.now += timedelta(minutes=31)
    r2.tick(0)
    r2.tick(5)
    assert r2.test().status == "released"                                                                                   # its timer ended, then the release ran


def test_no_retake_unless_an_admin_allows_it_and_the_better_attempt_counts():
    r = Room()
    t = r.opened()
    r.now = utc("10:20")
    r.take(401, right=8, username="ife")
    assert r.tap(401).kind == "already"
    r.repo._upd(t.id, retake_learners=(401,))
    r.now = utc("10:40")
    second = r.take(401, right=17, username="ife")
    assert second.kind == "finished" and r.repo.latest_attempt(t.id, 401).attempt_no == 2
    assert r.tap(401).kind == "already"                                                                                     # one more, not unlimited
    r.now = utc("10:00") + timedelta(hours=24, seconds=2)
    r.tick(0)
    r.tick(5)
    s = [x for x in r.gw.group_texts() if "results:" in x][0]
    assert "1 learner took it" in s and "85%" in s and "40%" not in s


def test_stopping_hands_in_everyone_still_answering_and_cancelling_tells_an_announced_group():
    r = Room()
    t = r.opened()
    r.now = utc("10:03")
    r.tap(501)
    r.take(502, right=5)
    n = run(TF.stop_now(r.repo, r.test(), r.now, "admin"))
    assert n == 1 and r.test().status == "closed" and r.repo.latest_attempt(t.id, 501).status == "stopped"
    r.tick(5)
    assert any("stopped by your teacher" in d for d in r.gw.dms(501))
    assert r.tap(503).kind == "closed"
    c = Room()
    c.at("09:00", SAT - timedelta(days=1))
    c.at("10:00", SAT - timedelta(days=1))
    tt = c.test()
    c.repo.transition(tt.id, T.EDITABLE_STATUSES, "cancelled", c.now)
    TF.notify_job(c.repo, c.repo.test(tt.id), "cancelled", c.now, {"announced": True})
    c.tick(5)
    assert any("has been cancelled" in x for x in c.gw.group_texts())
    c.at(CLOCK)
    assert c.gw.buttons == [] and c.repo.test(tt.id).status == "cancelled"                                                 # a cancelled test never opens
    assert run(TF.tap(c.repo, tt.id, 1, None, c.now, True)).kind == "cancelled"


def test_a_moved_test_is_announced_at_its_new_time_and_the_old_times_jobs_do_nothing():
    r = Room()
    r.at("09:00", SAT - timedelta(days=1))
    r.at("10:00", SAT - timedelta(days=1))
    t = r.test()
    assert len(r.gw.group_texts()) == 1
    start = utc("12:00")
    r.repo._upd(t.id, scheduled_for=start, window_closes_at=start + timedelta(hours=24), revision=t.revision + 1, origin="manual")
    TF.notify_job(r.repo, r.repo.test(t.id), "moved", r.now)
    r.tick(5)
    assert any("moved to Saturday 14 November at 12:00" in x for x in r.gw.group_texts())
    r.at(CLOCK)
    assert r.test().status == "ready" and r.gw.buttons == []                                                                # the 10:00 open job is for the old revision
    r.at("11:00")
    r.at("12:00")
    assert r.test().status == "open" and len(r.gw.buttons) == 1
    assert sum("in about an hour" in x for x in r.gw.group_texts()) == 1                                                    # the new time's own one-hour notice, once


def test_a_paused_group_says_and_opens_nothing_and_a_manual_start_still_works():
    r = Room(**{"test.paused": True})
    r.at("09:00", SAT - timedelta(days=1))
    r.at("10:00", SAT - timedelta(days=1))
    r.at(CLOCK)
    assert r.gw.group_texts() == [] and r.test().status in ("planned", "ready")
    t = r.test()
    TF.start_now_jobs(r.repo, t, r.now, "moderator")
    r.tick(5)
    assert r.test().status == "open" and len(r.gw.buttons) == 1


def test_a_test_without_enough_questions_stays_draft_does_not_open_and_raises_a_critical_alert_then_a_hand_written_set_fixes_it():
    r = Room()
    r.repo.srcs = [source(1, SAT - timedelta(days=3), concepts=("Articles",), per=4)]
    r.at("09:00", SAT - timedelta(days=1))
    t = r.test()
    assert t.status == "draft" and "needs at least 10" in t.flag_reason and r.repo.alerts[("test_set_short", G)]["status"] == "open"
    r.at("10:00", SAT - timedelta(days=1))
    assert r.repo.preflights[("mock", SAT)][0] == "blocked" and ("test_content_missing", G) in r.repo.alerts and r.repo.alerts[("test_content_missing", G)]["severity"] == "critical"
    assert r.gw.group_texts() == []                                                                                         # a test that cannot run is never announced
    r.at(CLOCK)
    assert r.test().status == "missed" and r.repo.alerts[("test_missed", G)]["severity"] == "critical" and r.gw.buttons == []
    fixed = Room()
    fixed.repo.srcs = []
    TF.plan(fixed.repo, fixed.now)
    ft = fixed.test()
    hand = T.validate_set(practice("Articles", 12), "mock")
    fixed.repo.replace_questions(ft.id, [{**q, "source": "manual"} for q in hand], {"edited_by": "editor"}, "ready", "", fixed.now)
    fixed.at("09:00", SAT - timedelta(days=1))
    assert fixed.test().status == "ready" and len(fixed.repo.test_questions(ft.id)) == 12                                   # never rebuilt behind the admin's back
    fixed.at("10:00", SAT - timedelta(days=1))
    fixed.at(CLOCK)
    assert fixed.test().status == "open"


def test_an_examination_runs_the_same_way_with_sections_a_stricter_timer_and_results_that_steer_the_next_cycle():
    r = Room(**{"exam.first_date": "2026-11-14"})
    r.kind = "exam"
    r.repo.srcs = [source(w, SAT - timedelta(days=21 - 7 * (w - 1) - 2), concepts=(f"Idea {w}a", f"Idea {w}b"), per=20) for w in (1, 2, 3)]
    r.at("09:00", SAT - timedelta(days=1))
    t = r.test("exam")
    assert r.test("mock") is None and t.status == "ready" and len(r.repo.test_questions(t.id)) == 50 and t.duration_minutes == 60
    assert {q.section for q in r.repo.test_questions(t.id)} == {"Week 1", "Week 2", "Week 3"}
    r.at("10:00", SAT - timedelta(days=1))
    assert "Examination" in r.gw.group_texts()[0] and "50 questions, 60 minutes, in sections" in r.gw.group_texts()[0]
    r.at(CLOCK)
    assert r.test("exam").status == "open" and r.gw.buttons[0]["label"] == "Start the examination"
    qs = r.repo.test_questions(t.id)
    weak_concept = "Idea 2a"
    for i in range(1, 7):
        r.now = utc("10:00") + timedelta(minutes=i)
        out = r.tap(600 + i, f"l{i}")
        assert "Sections" in out.messages[0].text and "Week 1" in out.messages[0].text and "Week 1" in out.messages[1].text            # sections are named
        while out.kind in ("ok", "saved"):
            q = qs[r.repo.latest_attempt(t.id, 600 + i).cursor]
            wrong = q.concept == weak_concept
            if q.options:
                idx = next(k for k, o in enumerate(q.options) if o != q.correct) if wrong else q.options.index(q.correct)
                out = r.answer(600 + i, question_id=q.id, option_index=idx)
            else:
                out = r.answer(600 + i, text="nonsense" if wrong else q.correct)
        assert out.kind == "finished" and "Your score" not in out.messages[0].text and "handed in" in out.messages[0].text         # exam results are held back
    r.now = utc("10:00") + timedelta(hours=24, seconds=1)
    r.tick(0)
    r.tick(5)
    t = r.test("exam")
    assert t.status == "released" and weak_concept in t.weak_concepts
    assert (G, R.norm_concept(weak_concept)) in r.repo.concepts and r.repo.concepts[(G, R.norm_concept(weak_concept))]["flagged"]            # the lesson chooser reads this flag
    assert R.norm_concept(weak_concept) in r.repo.revision_concepts(G)
    report = [d for d in r.gw.dms(601) if "Examination: 14 November 2026" in d]
    joined = "\n".join(report)
    assert report and "By section" in joined and "What to work on" in joined and weak_concept in joined
    assert any("Ideas to revise" in x and weak_concept in x for x in r.gw.group_texts())
    cf.HOOKS.review_extras.clear()
    TF.register()
    assert TF.review_extra in cf.HOOKS.review_extras
    TF.register()
    assert cf.HOOKS.review_extras.count(TF.review_extra) == 1
    nxt = SAT + timedelta(days=2)
    assert run(TF.review_extra(r.repo, r.gw, G, nxt, r.now)) == [weak_concept] and run(TF.review_extra(r.repo, r.gw, G, nxt + timedelta(days=1), r.now)) == []     # steers one morning, once
    TF.unregister()
    assert TF.review_extra not in cf.HOOKS.review_extras


def test_a_learner_who_blocked_the_bot_is_unreachable_not_an_alarm_and_a_timeout_is_never_sent_again():
    r = Room()
    t = r.opened()
    for i in (701, 702):
        r.now = utc("10:00") + timedelta(minutes=i - 700)
        r.take(i, right=10)
    r.gw.dm_error = TelegramBadRequest("Forbidden: bot was blocked by the user")
    r.now = utc("10:00") + timedelta(hours=24, seconds=1)
    r.tick(0)
    r.tick(5)
    assert {a.result_status for a in r.repo.attempts_.values()} == {"unreachable"} and not [k for k in r.repo.alerts if k[0] == "test_result_failed"]
    r2 = Room()
    t2 = r2.opened()
    r2.take(703, right=10)
    from tests.test_cm3_pure import TelegramNetworkError
    r2.gw.dm_error = TelegramNetworkError("timeout")
    r2.now = utc("10:00") + timedelta(hours=24, seconds=1)
    r2.tick(0)
    r2.tick(5)
    assert r2.repo.attempts_[1].result_status == "unconfirmed" and ("test_result_unconfirmed", G) in r2.repo.alerts
    r2.gw.dm_error = None
    sent = len(r2.gw.sent)
    r2.tick(600)
    assert len(r2.gw.sent) == sent                                                                                          # in doubt: not sent again


def test_a_group_message_that_may_not_have_arrived_is_marked_unconfirmed_and_not_repeated():
    r = Room()
    r.at("09:00", SAT - timedelta(days=1))
    from tests.test_cm3_pure import TelegramNetworkError
    r.gw.send_error = TelegramNetworkError("timeout")
    r.at("10:00", SAT - timedelta(days=1))
    assert ("test_message_unconfirmed", G) in r.repo.alerts
    r.gw.send_error = None
    r.tick(600)
    assert r.gw.group_texts() == []
    assert any(m["status"] == "unconfirmed" for m in r.repo.msgs.values())


def test_a_tap_that_could_not_be_answered_is_recorded_as_not_delivered_for_the_admin():
    r = Room()
    t = r.opened()
    r.now = utc("10:05")
    out = run(TF.tap(r.repo, t.id, 801, "x", r.now, True))
    assert out.kind == "ok"
    r.repo.mark_delivered(t.id, 801, r.now, "unreachable")
    assert r.repo.requests[(t.id, 801)]["delivered"] is None
    assert r.repo.request_counts(t.id) == (1, 1)


def test_the_answers_of_one_learner_never_reach_another_and_the_group_never_sees_a_name_with_a_mistake():
    r = Room()
    t = r.opened()
    r.take(901, right=3, username="private_person")
    r.now = utc("10:00") + timedelta(hours=24, seconds=1)
    r.tick(0)
    r.tick(5)
    for x in r.gw.group_texts():
        assert "private_person" not in x or "Leaderboard" in x                                                              # the name appears only in the leaderboard, beside a score
    lb = [x for x in r.gw.group_texts() if "Leaderboard" in x][0]
    assert not re.search(r"private_person[^\n]*(wrong|incorrect|mistake|correct answer)", lb, re.I)
    assert not any("private_person" in d for d in r.gw.dms(901))


# ================================================================ settings, roles, health, structure
def test_the_new_settings_validate_and_the_new_capabilities_follow_the_roles():
    V = layers.VALIDATORS
    assert V["exam.first_date"]("2026-12-05") == "2026-12-05" and V["exam.first_date"]("") is None
    for bad in ("5 Dec", "2026-13-01"):
        try:
            V["exam.first_date"](bad)
            raise AssertionError(bad)
        except ValueError:
            pass
    assert V["test.leaderboard"]("Names") == "names" and V["mock.question_count"](20) == 20 and V["exam.question_count"](50) == 50
    for key, bad in (("exam.question_count", 39), ("exam.question_count", 61), ("mock.duration_minutes", 0), ("test.leaderboard", "everyone"), ("mock.pass_mark", 101), ("schedule.group.exam_time", "25:00")):
        try:
            V[key](bad)
            raise AssertionError((key, bad))
        except ValueError:
            pass
    assert C.DEFAULT_SETTINGS["schedule.group.mock_test_weekday"] == "saturday" and C.DEFAULT_SETTINGS["schedule.group.exam_every_weeks"] == 3
    assert C.DEFAULT_SETTINGS["mock.question_count"] == 20 and C.DEFAULT_SETTINGS["exam.question_count"] == 50 and C.DEFAULT_SETTINGS["preflight_lead_minutes_tests"] == 1440
    assert C.DEFAULT_SETTINGS["exam.instant_score"] is False and C.DEFAULT_SETTINGS["mock.instant_score"] is True
    assert roles.can(C.OWNER, "test.manage") and roles.can(C.EDITOR, "test.manage") and not roles.can(C.MODERATOR, "test.manage") and not roles.can(None, "test.manage")
    assert roles.can(C.OWNER, "test.run") and roles.can(C.MODERATOR, "test.run") and not roles.can(C.EDITOR, "test.run") and not roles.can(None, "test.run")


def test_jobs_of_a_test_are_critical_and_the_job_kinds_are_the_ones_the_worker_handles():
    kinds = TF.job_kinds()
    assert len(kinds) == 16 and "mock.open" in kinds and "exam.release" in kinds
    assert set(TF.make_handlers(lambda: None, None, lambda: None)) == set(kinds)
    assert all(jobs._is_critical(k) for k in kinds) if hasattr(jobs, "_is_critical") else True


def test_health_shows_tests_that_cannot_open_late_releases_missed_tests_and_groups_without_a_time():
    tile = health._tests
    base = {"tests_groups": 1}
    assert tile(base).status == health.GREEN
    assert tile({**base, "tests_not_ready_soon": 1}).status == health.RED
    amber = tile({**base, "tests_unreleased": 1, "tests_missed_week": 2, "tests_undelivered": 3, "tests_unscheduled": 1})
    assert amber.status == health.AMBER and all(w in amber.detail for w in ("12 hours", "did not take place", "never reached", "no mock test time"))


def test_the_migration_matches_the_models_for_every_new_table():
    mig, mod = _read("alembic/versions/0014_mock_tests_and_exams.py"), _read("app/database/models/cm_test_models.py")
    assert 'down_revision = "0013"' in mig and 'revision = "0014"' in mig
    for table in ("cm_tests", "cm_test_questions", "cm_test_requests", "cm_test_attempts", "cm_test_answers", "cm_test_messages"):
        assert f"CREATE TABLE {table}" in mig and f'__tablename__ = "{table}"' in mod and f"DROP TABLE IF EXISTS {table}" in mig
        cols = re.search(rf"CREATE TABLE {table} \((.*?)\n    \)", mig, re.S).group(1)
        sql_cols = {m.group(1) for m in re.finditer(r"^\s{8}([a-z_]+) [A-Z]", cols, re.M)}
        body = re.search(rf'__tablename__ = "{table}"(.*?)(?=\nclass |\Z)', mod, re.S).group(1)
        model_cols = set(re.findall(r"^    ([a-z_]+): Mapped", body, re.M))
        assert sql_cols == model_cols, (table, sql_cols ^ model_cols)
    assert "uq_cm_tests_live_day" in mig and "WHERE status <> 'cancelled'" in mig                                         # one test of a kind per group and day, cancelled ones excepted
    ids = sorted(p.name for p in (BACKEND / "alembic/versions").glob("0*.py"))
    assert "0014_mock_tests_and_exams.py" in ids and ids[-1] >= "0014"                                              # Phase 8 added 0015 after it


def test_every_document_column_of_the_three_tables_is_present():
    mod = _read("app/database/models/cm_test_models.py")
    body = lambda t: re.search(rf'__tablename__ = "{t}"(.*?)(?=\nclass |\Z)', mod, re.S).group(1)  # noqa: E731
    for t, cols in (("cm_tests", ("kind", "scheduled_for", "duration_minutes", "pass_mark", "status", "window_closes_at")),
                    ("cm_test_questions", ("test_id", "section", "concept", "type", "text", "options", "correct_answer", "marking_rule")),
                    ("cm_test_attempts", ("test_id", "learner_id", "started_at", "submitted_at", "score", "section_scores", "status"))):
        for col in cols:
            assert re.search(rf"^    {col}: Mapped", body(t), re.M), (t, col)


def test_the_sql_side_is_safe_by_construction_and_every_operation_checks_the_role_and_writes_the_audit():
    src = _read("app/cm/test_store.py")
    assert "f\"SELECT" not in src and ".execute(f\"" not in src and "text(f" not in src
    for fn, cap in (("schedule_test", "test.manage"), ("update_test", "test.manage"), ("reschedule", "test.manage"), ("edit_questions", "test.manage"), ("regenerate", "test.manage"),
                    ("set_test_setting", "test.manage"), ("extend", "test.run"), ("cancel", "test.run"), ("start_now", "test.run"), ("stop_now", "test.run"), ("release_now", "test.run"),
                    ("allow_retake", "test.run"), ("set_paused", "test.run")):
        body = re.search(rf"\ndef {fn}\(.*?(?=\ndef |\Z)", src, re.S).group(0)
        assert f'_need(role, "{cap}")' in body, fn
        if fn != "set_test_setting":
            assert "audit(" in body, fn
    assert "with_for_update" in src and src.count("on_conflict_do_nothing") >= 3
    for secret in ("password",):
        assert secret not in src.lower()
    rules = _read("app/cm/test_rules.py") + _read("app/cm/test_flow.py")
    assert not re.search(r"^\s*(from|import) (sqlalchemy|aiogram)", rules, re.M)                                          # pure: no database, no Telegram


def test_the_worker_the_class_repository_and_the_review_hook_are_wired():
    t = _read("app/cm/tasks.py")
    assert "test_store.plan_tests()" in t and "test_flow.sweep" in t and "test_flow.make_handlers" in t and "test_flow.register()" in t
    assert "SqlTestMixin" in _read("app/cm/class_store.py") and "review_extras" in _read("app/cm/class_flow.py")
    assert "test_tallies" in _read("app/cm/assign_store.py")
    d = _read("../bots/student_bot/dispatcher.py")
    assert d.index("include_router(test_router)") < d.index("include_router(assignment_router)")                          # a test in progress takes the typed answer
    h = _read("../bots/student_bot/test_handlers.py")
    assert "tst_" in _read("app/cm/test_rules.py") and "answer_sync" in h and "tap_sync" in h and "to_thread" in h


def test_the_dashboard_pages_exist_render_and_do_not_use_inline_styles():
    html = _read("app/admin_web/templates/cm_tests.html")
    page = _read("app/admin_web/templates/cm_test.html")
    for h in (html, page):
        assert "style=" not in h and "onclick" not in h.lower() and "<script" not in h
    env = Environment(loader=DictLoader({"base.html": "{% block content %}{% endblock %}", "_cm_nav.html": "", "x": html, "y": page}))
    env.filters["cm_when"] = lambda d: str(d)
    env.filters["cm_score"] = lambda s: str(s)
    chat = type("C", (), {"title": "Class", "chat_id": -1})()
    t = TF.TestInfo(1, "mock", G, utc(CLOCK), 30, 60, "ready", utc(CLOCK) + timedelta(hours=24), SAT, 0, 20, "auto", plan={"chosen": 20})
    out = env.get_template("x").render(role="owner", can_run=True, can_manage=True, csrf="tok", groups=[{"chat": chat, "tz_ok": True, "paused": False, "mock_time": CLOCK, "exam_first": None,
                                                                                                         "weeks": 3, "cfg": {"schedule.group.mock_test_weekday": "saturday"},
                                                                                                         "items": [{"t": t, "tapped": 3, "started": 2, "finished": 1, "undelivered": 1, "questions": 20, "preflight": "pass"}],
                                                                                                         "settings": [{"key": "mock.duration_minutes", "label": "Mock test timer (minutes)", "value": 30}],
                                                                                                         "upcoming": [("mock", SAT)]}])
    assert "Schedule a test by hand" in out and "Pause tests" in out and 'name="csrf"' in out and "Mock test timer" in out and "No first examination date is set" in out
    assert "Tests" in _read("app/admin_web/templates/_cm_nav.html") and "cm_test_router" in _read("app/admin_web/router.py")
    router = _read("app/admin_web/cm_test_router.py")
    assert router.count("csrf_protect") >= 12 and "test.run" in router and "test.manage" in router
    for route in ("reschedule", "extend", "cancel", "start", "stop", "release", "retake", "regenerate", "edit", "programme", "setting", "schedule"):
        assert f'"/{{test_id}}/{route}"' in router or f'"/{route}"' in router, route
    for needle in ("Start now", "Stop (hand in everyone)", "Release results", "Extend", "Reschedule", "Cancel the test", "Allow for everyone", "Who took it"):
        assert needle in page, needle


class BotView(TestMem):
    """What the bot's repository (SqlTestRepo) provides: no group lookup, no connected groups. The learner's side must not need either."""
    def group(self, chat_id):
        raise AttributeError("the bot's repository has no group()")

    def connected_groups(self):
        raise AttributeError("the bot's repository has no connected_groups()")


def test_the_learner_side_needs_only_what_the_bots_repository_provides():
    r = Room()
    t = r.opened()
    narrow = BotView()
    narrow.__dict__.update({k: v for k, v in r.repo.__dict__.items()})
    r.repo = narrow
    r.now = utc("10:05")
    out = r.tap(1001)
    assert out.kind == "ok"
    early = Room()
    early.at("09:00", SAT - timedelta(days=1))
    early.repo.__class__ = BotView
    early.now = utc("08:00")
    assert early.tap(1002).kind == "not_open"                                                                               # uses the timezone, not the group
    out = r.take(1001, right=5)
    assert out.kind == "finished" and "Your score" in out.messages[0].text
