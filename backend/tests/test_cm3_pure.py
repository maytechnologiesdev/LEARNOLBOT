"""Phase 3 tests: the teaching engine. Stdlib only.
Run: python tests/_mini_runner.py tests.test_cm3_pure   (from backend/, PYTHONPATH=.:..)

The session flow runs against an in-memory repository and a fake Telegram, and every step goes through the REAL job engine
(app.cm.jobs.run_due), so retries, restarts and the key chain behave as they do in production. The SQL in session_store.py is
covered by tests/test_cm3_db.py (needs Postgres)."""
import asyncio
import copy
import re
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.cm import constants as C
from app.cm import group_rules, health, jobs, roles
from app.cm import session_flow as flow
from app.cm import session_rules as R
from app.cm import settings_layers as layers
from app.cm.jobs import make_key
from tests.test_cm0_pure import Alerts, MemJobStore

UTC = timezone.utc
T0 = datetime(2026, 11, 7, 7, 0, tzinfo=UTC)
G = C.GROUP_ID
BACKEND = Path(__file__).resolve().parent.parent
OK = group_rules.GroupRights("administrator", True, True, True)
NAMES = {101: "adaeze_okoro", 102: "tunde_b", 103: "ngozi", 104: "emeka_k", 105: "zainab", 106: "chidi", 107: "bola", 108: "femi"}


def run(c):
    return asyncio.run(c)


class TelegramBadRequest(Exception):
    pass


class TelegramNetworkError(Exception):
    pass


class FakeGw:
    def __init__(self):
        self.texts, self.polls, self.stopped = [], [], []
        self.send_error = None
        self.poll_errors = []                       # one error per poll attempt, in order; empty means the poll is sent
        self.rights = OK
        self._n = 1000

    async def send_text(self, chat_id, text):
        if self.send_error:
            raise self.send_error
        self._n += 1
        self.texts.append(text)
        return self._n

    async def send_group_poll(self, chat_id, question, options, correct_option_id, explanation, open_period):
        if self.poll_errors:
            raise self.poll_errors.pop(0)
        self._n += 1
        self.polls.append({"q": question, "options": options, "correct": correct_option_id, "open_period": open_period, "explanation": explanation})
        return self._n, f"poll-{self._n}"

    async def stop_poll(self, chat_id, message_id):
        self.stopped.append(message_id)

    async def group_rights(self, chat_id):
        return self.rights


async def _nosleep(_):
    return None


# ------------------------------------------------------------------ an in-memory repository with the SQL's contract
class MemRepo:
    def __init__(self):
        self.jobs = MemJobStore()
        self.sessions: dict[int, flow.SessionInfo] = {}
        self.sections, self.questions, self.responses, self.pieces = {}, {}, [], {}
        self.concepts, self.learners = {}, {}
        self.logs, self.audits, self.alerts = [], [], {}
        self.cfg = dict(C.DEFAULT_SETTINGS)
        self._id = 0

    # --- creating a session (the SQL does this in session_store.create_session)
    def create(self, plan, kind="class", **settings):
        plan = R.validate_plan(plan)
        self._id += 1
        st = R.session_settings(self.cfg, kind)
        st.update(settings)
        s = flow.SessionInfo(self._id, G, kind, T0.date(), "scheduled", plan["title"], plan, {"phase": "start", "sec": 0, "con": 0, "att": 1}, 0, 0, st, None, True)
        self.sessions[s.id] = s
        flow.enqueue_start(self, s.id, G, s.day, T0)
        return s.id

    def _set(self, sid, **kw):
        self.sessions[sid] = replace(self.sessions[sid], **kw)

    # --- reads
    def session(self, sid):
        return self.sessions.get(sid)

    def live_sessions(self):
        return [s for s in self.sessions.values() if s.status in ("scheduled", "running")]

    def step_job(self, chat_id, day, name):
        j = self.jobs.jobs.get(make_key(chat_id, day, name))
        return (j.status, j.last_error) if j else None

    def enqueue(self, key, job_kind, payload, chat_id, run_at):
        return self.jobs.enqueue(key, job_kind, payload, chat_id, run_at)[1]

    # --- state
    def save_cursor(self, sid, expect, cursor):
        s = self.sessions[sid]
        if s.step_no != expect or s.status not in ("scheduled", "running"):
            return False
        self._set(sid, cursor=dict(cursor))
        return True

    def advance_to_wait(self, sid, expect, cursor, run_at):
        s = self.sessions[sid]
        if s.step_no != expect or s.status != "running":
            return False
        self._set(sid, cursor=dict(cursor), step_no=expect + 1, resumes=0)
        self.jobs.enqueue(make_key(G, s.day, R.step_key_name(sid, expect + 1)), flow.KIND_STEP, {"session_id": sid, "step": expect + 1}, G, run_at)
        return True

    def restart_step(self, sid):
        self._set(sid, resumes=self.sessions[sid].resumes + 1)
        return self.sessions[sid].resumes

    def set_status(self, sid, status, now, reason=""):
        allowed = {"paused": ("scheduled", "running"), "cancelled": ("scheduled", "running", "paused"), "running": ("scheduled", "paused"),
                   "unfinished": ("running",), "done": ("running",)}[status]
        if self.sessions[sid].status not in allowed:
            return False
        self._set(sid, status=status, pause_reason=reason if status in ("paused", "cancelled") else "")
        return True

    def mark_started(self, sid, now):
        s = self.sessions[sid]
        if s.status not in ("scheduled", "running"):
            return False
        self._set(sid, status="running", started_at=s.started_at or now)
        return True

    # --- sections
    def open_section(self, sid, pos, title, now):
        self.sections.setdefault((sid, pos), {"title": title, "status": "running", "mastery": None, "loops": 0})

    def add_section_loop(self, sid, pos):
        self.sections[(sid, pos)]["loops"] += 1

    def close_section(self, sid, pos, mastery, now):
        self.sections[(sid, pos)].update(status="done", mastery=mastery)

    def section_results(self, sid, pos, min_responders):
        last = {}
        for q in sorted((q for q in self.questions.values() if q["sid"] == sid and q["sec"] == pos and q["status"] == "closed"), key=lambda q: (q["con"], q["att"])):
            last[q["con"]] = q
        flagged = {k for (chat, k), c in self.concepts.items() if c.get("flagged") and c.get("sid") == sid}
        return [R.ConceptResult(q["concept"], R.pct(q["correct_count"], q["responders"]) if q["responders"] >= min_responders else None, q["responders"], q["att"] - 1,
                                R.norm_concept(q["concept"]) in flagged) for q in last.values()]

    # --- questions
    def _info(self, q):
        return flow.QuestionInfo(q["id"], q["sid"], q["sec"], q["con"], q["att"], q["concept"], q["type"], q["text"], tuple(q["options"]), q["correct"], q["explanation"],
                                 q["status"], q["poll_id"], q["message_id"], q["sent_at"], q["responders"], q["correct_count"], q["skipped"])

    def get_or_create_question(self, sid, sec, con, att, concept, spec, now):
        for q in self.questions.values():
            if (q["sid"], q["sec"], q["con"], q["att"]) == (sid, sec, con, att):
                return self._info(q)
        qid = len(self.questions) + 1
        self.questions[qid] = {"id": qid, "sid": sid, "sec": sec, "con": con, "att": att, "concept": concept, "type": spec["type"], "text": spec["text"],
                               "options": list(spec["options"]), "correct": spec["correct"], "explanation": spec.get("explanation", ""), "status": "new", "poll_id": None,
                               "message_id": None, "sent_at": None, "responders": 0, "correct_count": 0, "skipped": 0}
        return self._info(self.questions[qid])

    def question(self, qid):
        return self._info(self.questions[qid]) if qid in self.questions else None

    def mark_poll_sent(self, piece_id, qid, message_id, poll_id, now):
        self.questions[qid].update(status="open", poll_id=poll_id, message_id=message_id, sent_at=now)
        self.pieces[piece_id]["status"] = "sent"

    def close_question(self, qid, now, void):
        q = self.questions[qid]
        if q["status"] in ("closed", "void"):
            return self._info(q)
        if void:
            q["status"] = "void"
            return self._info(q)
        mine = [r for r in self.responses if r["question_id"] == qid]
        earlier = {r["learner_id"] for r in self.responses if self.questions[r["question_id"]]["sid"] == q["sid"] and r["question_id"] != qid and not r["skipped"]}
        skipped = earlier - {r["learner_id"] for r in mine}
        for lid in sorted(skipped):
            self.responses.append({"question_id": qid, "learner_id": lid, "answer": None, "correct_answer": q["correct"], "is_correct": False, "response_seconds": None,
                                   "attempt_no": q["att"], "skipped": True, "answered_at": now})
        real = [r for r in mine if not r["skipped"]]
        right = sum(1 for r in real if r["is_correct"])
        q.update(status="closed", responders=len(real), correct_count=right, skipped=len(skipped))
        if real:
            c = self.concepts.setdefault((G, R.norm_concept(q["concept"])), {"attempts": 0, "correct": 0, "flagged": False})
            c["attempts"] += len(real)
            c["correct"] += right
            for r in real:
                ls = self.learners.setdefault(r["learner_id"], {"answered": 0, "correct": 0})
                ls["answered"] += 1
                ls["correct"] += 1 if r["is_correct"] else 0
        return self._info(q)

    # --- the outbox
    def piece(self, sid, key, kind, text, payload):
        for pid, p in self.pieces.items():
            if p["key"] == key:
                return flow.PieceInfo(pid, key, p["kind"], p["text"], p["payload"], p["status"])
        pid = len(self.pieces) + 1
        self.pieces[pid] = {"key": key, "kind": kind, "text": text, "payload": payload, "status": "pending"}
        return flow.PieceInfo(pid, key, kind, text, payload, "pending")

    def claim_piece(self, pid):
        if self.pieces[pid]["status"] != "pending":
            return False
        self.pieces[pid]["status"] = "sending"
        return True

    def mark_piece(self, pid, status, *, message_id=None, error=""):
        self.pieces[pid]["status"] = status

    # --- concept flags and the summary
    def flag_concept(self, chat_id, concept, reason, sid, now):
        self.concepts.setdefault((chat_id, R.norm_concept(concept)), {"attempts": 0, "correct": 0}).update(flagged=True, reason=reason, sid=sid)

    def unflag_concept(self, chat_id, concept, now):
        c = self.concepts.get((chat_id, R.norm_concept(concept)))
        if c:
            c["flagged"] = False

    def summary_inputs(self, sid):
        qs = [q for q in self.questions.values() if q["sid"] == sid and q["status"] == "closed"]
        who = {r["learner_id"] for r in self.responses if not r["skipped"] and self.questions[r["question_id"]]["sid"] == sid}
        return {"questions": [{"concept": q["concept"], "attempt": q["att"], "text": q["text"], "responders": q["responders"], "correct": q["correct_count"]} for q in qs],
                "participants": len(who), "flagged": [k[1] for k, c in self.concepts.items() if c.get("flagged") and c.get("sid") == sid]}

    def log(self, chat_id, event, detail=None):
        self.logs.append(event)

    def audit(self, actor, action, target, before, after):
        self.audits.append(action)

    def alert(self, severity, type_, chat_id, message):
        self.alerts[(type_, chat_id)] = {"severity": severity, "status": "open", "message": message}

    def resolve_alerts(self, types, chat_id, note):
        for t in types:
            if (t, chat_id) in self.alerts:
                self.alerts[(t, chat_id)]["status"] = "resolved"

    def open_alerts(self):
        return {k[0] for k, v in self.alerts.items() if v["status"] == "open"}

    # --- what a learner does (the SQL does this in session_store.record_answer)
    def answer(self, learner, correct: bool, at: datetime, qid=None):
        q = next(q for q in self.questions.values() if q["status"] == "open") if qid is None else self.questions[qid]
        pick = q["correct"] if correct else next(o for o in q["options"] if o != q["correct"])
        marked = R.mark_answer(q["options"], q["correct"], [q["options"].index(pick)])
        self.responses.append({"question_id": q["id"], "learner_id": learner, "answer": marked[0], "correct_answer": q["correct"], "is_correct": marked[1],
                               "response_seconds": (at - q["sent_at"]).total_seconds(), "attempt_no": q["att"], "skipped": False, "answered_at": at})


# ------------------------------------------------------------------ a classroom: repo + gateway + the real job engine
def plan_with(n_questions=4, n_reteach=3, concepts=1, sections=1):
    def concept(i):
        qs = [{"type": "multiple_choice", "text": f"Concept {i} question {n}?", "options": ["alpha", "beta", "gamma"], "correct": "alpha", "explanation": "Because."} for n in range(1, n_questions + 1)]
        return {"name": f"Idea {i}", "explanation": f"Explain idea {i}.", "examples": ["one", "two"], "confusions": ["mixing it up"],
                "reteach": [{"explanation": f"Again {k}.", "examples": [f"new example {k}"], "confusions": [f"confusion {k}"]} for k in range(1, n_reteach + 1)], "questions": qs}
    return {"title": "Test lesson", "sections": [{"title": f"Section {s + 1}", "concepts": [concept(s * 10 + i + 1) for i in range(concepts)]} for s in range(sections)]}


class Room:
    def __init__(self, plan=None, **settings):
        self.repo, self.gw, self.alerts = MemRepo(), FakeGw(), Alerts()
        self.sid = self.repo.create(plan or plan_with(), **settings)
        self.now = T0
        self.sink = Alerts()

    def tick(self, seconds=0):
        self.now += timedelta(seconds=seconds)
        handlers = flow.make_handlers(lambda: _cm(self.repo), self.gw, lambda: self.now)
        asyncio.run(self._run(handlers))

    async def _run(self, handlers):
        original = asyncio.sleep
        flow.asyncio.sleep = _nosleep
        try:
            self.counts = await jobs.run_due(self.repo.jobs, self.sink, self.now, handlers=handlers)
        finally:
            flow.asyncio.sleep = original

    def open_q(self):
        return next((q for q in self.repo.questions.values() if q["status"] == "open"), None)

    def vote(self, correct_ids, wrong_ids):
        for lid in correct_ids:
            self.repo.answer(lid, True, self.now + timedelta(seconds=8))
        for lid in wrong_ids:
            self.repo.answer(lid, False, self.now + timedelta(seconds=15))

    def finish_window(self):
        self.tick(int(self.repo.sessions[self.sid].settings["question_seconds"]) + R.CLOSE_GRACE_SECONDS + 1)

    def play(self, rounds):
        """rounds: list of (correct_ids, wrong_ids), one per question asked. Starts the session first."""
        self.tick()
        for correct_ids, wrong_ids in rounds:
            if self.open_q() is None:
                break
            self.vote(correct_ids, wrong_ids)
            self.finish_window()

    @property
    def s(self):
        return self.repo.sessions[self.sid]


class _cm:
    def __init__(self, repo):
        self.repo = repo

    def __enter__(self):
        return self.repo

    def __exit__(self, *a):
        return False


GOOD = ([101, 102, 103, 104, 105], [106])          # 5 of 6 correct = 83%
BAD = ([101], [102, 103, 104, 105, 106])           # 1 of 6 = 17%


# ================================================================ the plan and the rules
def test_a_valid_plan_is_accepted_and_every_telegram_limit_is_enforced_up_front():
    p = R.validate_plan(copy.deepcopy(R.SAMPLE_PLAN))
    assert R.plan_counts(p) == {"sections": 1, "concepts": 1, "questions": 2}

    def bad(mutate, fragment):
        q = copy.deepcopy(R.SAMPLE_PLAN)
        mutate(q)
        try:
            R.validate_plan(q)
        except ValueError as exc:
            assert fragment in str(exc), str(exc)
            return
        raise AssertionError("accepted: " + fragment)
    first = lambda q: q["sections"][0]["concepts"][0]["questions"][0]          # noqa: E731
    bad(lambda q: first(q).update(type="essay"), "type must be one of")
    bad(lambda q: first(q).update(text="x" * 301), "limit is 300")
    bad(lambda q: first(q).update(options=["only one"], correct="only one"), "2 to 10 options")
    bad(lambda q: first(q).update(options=[f"o{i}" for i in range(11)], correct="o1"), "2 to 10 options")
    bad(lambda q: first(q).update(options=["a" * 101, "b"], correct="b"), "limit is 100")
    bad(lambda q: first(q).update(correct="nope"), "must be one of the options")
    bad(lambda q: first(q).update(options=["A", "a"], correct="A"), "two options are the same")
    bad(lambda q: first(q).update(explanation="e" * 201), "limit is 200")
    bad(lambda q: q.update(sections=[]), "at least one section")
    bad(lambda q: q["sections"][0]["concepts"][0].update(questions=[]), "at least one question")
    bad(lambda q: q["sections"][0]["concepts"].append(copy.deepcopy(q["sections"][0]["concepts"][0])), "appears twice")


def test_true_or_false_and_all_eight_question_types():
    assert len(R.QUESTION_TYPES) == 8
    for t in R.QUESTION_TYPES:
        q = {"type": t, "text": "Q?", "options": ["a", "b"], "correct": "a"}
        if t == "true_or_false":
            q = {"type": t, "text": "Q?", "correct": "true"}
        out = R.validate_question(q, "x")
        assert out["type"] == t
    tf = R.validate_question({"type": "true_or_false", "text": "Q?", "correct": "False"}, "x")
    assert tf["options"] == ["True", "False"] and tf["correct"] == "False"
    assert R.shuffle_options(["True", "False"], "True", "true_or_false", "seed") == ["True", "False"]


def test_marking_one_answer():
    opts = ["alpha", "beta", "gamma"]
    assert R.mark_answer(opts, "beta", [1]) == ("beta", True)
    assert R.mark_answer(opts, "beta", [0]) == ("alpha", False)
    assert R.mark_answer(opts, "beta", []) is None and R.mark_answer(opts, "beta", [0, 1]) is None and R.mark_answer(opts, "beta", [3]) is None
    a = R.shuffle_options(opts, "beta", "multiple_choice", "7:0:0:1")
    assert a == R.shuffle_options(opts, "beta", "multiple_choice", "7:0:0:1") and sorted(a) == sorted(opts)


def test_every_percentage_is_shown_with_its_respondent_count():
    assert R.fmt_rate(5, 6) == "83% (5 of 6 answered correctly)"
    assert "0 answered" in R.fmt_rate(0, 0)
    assert R.pct(1, 3) == 33 and R.pct(0, 0) is None


def test_the_mastery_decision_in_the_documents_order():
    kw = dict(threshold=60, min_responders=5, max_loops=3, has_next_question=True, time_left=True)
    assert R.decide(responders=4, correct=0, loops_used=0, **kw).action == "small_sample"          # fewer than 5: the rule does not apply
    assert R.decide(responders=5, correct=3, loops_used=0, **kw).action == "met"                    # exactly 60%
    assert R.decide(responders=5, correct=2, loops_used=0, **kw).action == "reteach"                # 40%
    assert R.decide(responders=10, correct=6, loops_used=2, **kw).action == "met"
    assert R.decide(responders=5, correct=1, loops_used=3, **kw).action == "flag"                   # three loops used
    assert R.decide(responders=5, correct=1, loops_used=1, **{**kw, "has_next_question": False}).action == "flag"
    assert R.decide(responders=5, correct=1, loops_used=1, **{**kw, "time_left": False}).action == "unfinished"
    assert R.decide(responders=5, correct=1, loops_used=3, **{**kw, "time_left": False}).action == "flag"
    assert R.decide(responders=7, correct=4, loops_used=0, **kw).action == "reteach"                # 57% is below 60
    assert R.decide(responders=5, correct=3, loops_used=0, **{**kw, "threshold": 80}).action == "reteach"


def test_strengths_and_areas_to_improve_need_two_answers():
    s, w = R.strengths_weaknesses({"a": (1, 1), "b": (2, 2), "c": (4, 1), "d": (3, 2)}, 60)
    assert s == ["b"] and w == ["c"]


def test_group_summary_is_aggregate_only():
    qs = [{"concept": "A", "attempt": 1, "text": "q1", "responders": 6, "correct": 2}, {"concept": "A", "attempt": 2, "text": "q2", "responders": 6, "correct": 5},
          {"concept": "B", "attempt": 1, "text": "q3", "responders": 6, "correct": 1}]
    s = R.summarise(qs, 6, ["C"], 60, 5)
    assert s["answers"] == 18 and s["correct"] == 8 and s["correct_pct"] == 44 and s["incorrect_pct"] == 56 and s["participants"] == 6
    assert s["hardest"][0]["text"] == "q3" and s["needs_work"] == ["B", "C"]                        # A recovered on its second question
    text = R.summary_text("Lesson", s, 60)
    assert "44%" in text and "8 of 18" in text and "6 learners" in text


def test_remaining_plan_never_repeats_finished_work():
    p = R.validate_plan(plan_with(n_questions=2, n_reteach=0, concepts=2, sections=3))
    rest = R.remaining_plan(p, 1, 1)
    assert [s["title"] for s in rest["sections"]] == ["Section 2", "Section 3"] and [c["name"] for c in rest["sections"][0]["concepts"]] == ["Idea 12"]
    assert R.remaining_plan(p, 3, 0) is None


def test_long_messages_split_at_paragraphs_under_the_limit():
    text = "\n\n".join(f"<b>P{i}</b> " + "word " * 120 for i in range(20))
    parts = R.split_message(text)
    assert len(parts) > 1 and all(len(x) <= R.MESSAGE_LIMIT for x in parts) and "\n\n".join(parts) == text
    assert R.split_message("short") == ["short"]


# ================================================================ a whole session
def test_a_class_that_understands_moves_on_and_every_response_field_is_stored():
    room = Room(plan_with(n_questions=2, concepts=2))
    room.play([GOOD, GOOD])
    assert room.s.status == "done"
    assert len(room.gw.polls) == 2 and all(p["open_period"] == 60 for p in room.gw.polls)
    assert [q["att"] for q in room.repo.questions.values()] == [1, 1]
    r = room.repo.responses[0]
    assert set(r) == {"question_id", "learner_id", "answer", "correct_answer", "is_correct", "response_seconds", "attempt_no", "skipped", "answered_at"}
    assert r["response_seconds"] == 8 and r["attempt_no"] == 1 and r["skipped"] is False
    assert room.repo.sections[(room.sid, 0)]["status"] == "done" and room.repo.sections[(room.sid, 0)]["mastery"] == 83.0
    assert any("Summary" in t and "83%" in t for t in room.gw.texts)
    assert room.s.step_no == 2 and "cm.session.start" in room.repo.audits and "cm.session.done" in room.repo.audits


def test_below_the_threshold_re_teaches_with_a_different_question_and_stops_at_three_loops_then_flags():
    room = Room(plan_with(n_questions=4, n_reteach=3))
    room.play([BAD] * 4)
    assert room.s.status == "done"
    asked = [q for q in room.repo.questions.values()]
    assert [q["att"] for q in asked] == [1, 2, 3, 4]                                              # one question, then one per loop
    assert len({q["text"] for q in asked}) == 4                                                   # each a DIFFERENT question
    reteach = [t for t in room.gw.texts if "once more" in t]
    assert len(reteach) == 3 and "go 1 of 3" in reteach[0] and "new example 1" in reteach[0] and "confusion 1" in reteach[0]
    assert room.repo.sections[(room.sid, 0)]["loops"] == 3
    flagged = room.repo.concepts[(G, "idea 1")]
    assert flagged["flagged"] and "after 3 re-teach loop" in flagged["reason"]
    assert any("noted this idea for revision" in t for t in room.gw.texts)
    assert "concept_flagged" in room.repo.open_alerts() and "cm.concept.flag" in room.repo.audits


def test_a_concept_that_recovers_on_the_second_try_moves_on_and_clears_its_flag():
    room = Room()
    room.repo.flag_concept(G, "Idea 1", "old", 99, T0)
    room.play([BAD, GOOD])
    assert [q["att"] for q in room.repo.questions.values()] == [1, 2] and room.s.status == "done"
    assert room.repo.concepts[(G, "idea 1")]["flagged"] is False


def test_a_small_sample_shows_the_respondent_count_and_does_not_re_teach():
    room = Room()
    room.play([([101], [102, 103])])                              # 3 answered, 1 right: below the threshold but only 3 people
    assert room.s.status == "done" and len(room.repo.questions) == 1 and not any("once more" in t for t in room.gw.texts)
    text = next(t for t in room.gw.texts if "Check:" in t)
    assert "Only 3 answered" in text and "I need at least 5" in text and "33% (1 of 3 answered correctly)" in text
    nobody = Room()
    nobody.play([([], [])])
    assert any("Nobody answered" in t for t in nobody.gw.texts) and nobody.s.status == "done"


def test_the_group_never_sees_a_learner_name_or_who_got_it_wrong():
    room = Room()
    for lid, name in NAMES.items():
        room.repo.learners[lid] = {"answered": 0, "correct": 0, "name": name}
    room.play([BAD, BAD, BAD, BAD])
    everything = " ".join(room.gw.texts) + " ".join(p["q"] for p in room.gw.polls)
    assert not any(n in everything for n in NAMES.values()) and not re.search(r"\b10[1-8]\b", everything)
    assert all(p["options"] for p in room.gw.polls) and all(isinstance(p["correct"], int) for p in room.gw.polls)


def test_someone_who_took_part_but_skipped_a_question_is_recorded_as_skipped_and_not_counted():
    room = Room(plan_with(n_questions=1, concepts=2))
    room.play([([101, 102, 103, 104, 105, 106], []), ([101, 102, 103, 104, 105], [])])      # 106 answers the first, not the second
    skipped = [r for r in room.repo.responses if r["skipped"]]
    assert [r["learner_id"] for r in skipped] == [106] and skipped[0]["answer"] is None and skipped[0]["is_correct"] is False
    second = [q for q in room.repo.questions.values() if q["con"] == 1][0]
    assert second["responders"] == 5 and second["skipped"] == 1                                # the rate is over the 5 who answered


def test_polls_are_named_per_attempt_and_options_are_recorded_as_shown():
    room = Room()
    room.tick()
    q = room.open_q()
    assert q["options"] == room.gw.polls[0]["options"] and q["options"][room.gw.polls[0]["correct"]] == q["correct"]


# ================================================================ crashes, restarts and Telegram failures
def test_a_session_resumes_at_the_exact_question_after_a_restart_with_nothing_repeated():
    room = Room(plan_with(n_questions=2, concepts=2))
    room.tick()                                                   # question 1 is open and the session is waiting
    room.vote(*GOOD)
    texts_before, polls_before = list(room.gw.texts), len(room.gw.polls)
    # the process dies and starts again: new gateway object, new handlers, same stored state
    room.gw = FakeGw()
    room.gw._n = 5000
    room.finish_window()
    assert room.s.cursor["phase"] == "wait" and room.s.cursor["con"] == 1 and room.s.cursor["att"] == 1     # question 2 is open
    assert len(room.gw.polls) == 1 and room.gw.polls[0]["q"].startswith("Concept 2")                         # the NEXT question, not the first again
    assert not any(t in room.gw.texts for t in texts_before) and polls_before == 1
    room.vote(*GOOD)
    room.finish_window()
    assert room.s.status == "done"


def test_a_step_that_dies_half_way_is_retried_and_sends_nothing_twice():
    room = Room()
    room.gw.send_error = TelegramBadRequest("chat not found")     # certainly not sent
    room.tick()
    assert room.counts["retry"] == 1 and room.s.status == "running" and room.gw.texts == []
    room.gw.send_error = None
    room.tick(31)                                                 # the first backoff is 30 seconds
    assert room.s.cursor["phase"] == "wait" and len(room.gw.polls) == 1
    assert len(room.gw.texts) == len(set(room.gw.texts))          # no message twice
    assert sum("Explain idea 1" in t for t in room.gw.texts) == 1


def test_a_message_the_bot_lost_track_of_is_never_sent_again_and_the_session_carries_on():
    room = Room()
    room.repo.piece(room.sid, R.message_key(room.sid, "open"), "text", "x", {})
    room.repo.pieces[1]["status"] = "sending"                     # the process died after the send began
    room.tick()
    assert room.repo.pieces[1]["status"] == "unconfirmed" and "session_message_unconfirmed" in room.repo.open_alerts()
    assert not any("Test lesson" in t and "work through" in t for t in room.gw.texts)             # the opening was NOT sent again
    assert room.s.cursor["phase"] == "wait"                       # and the continuation went out


def test_a_timeout_after_the_send_began_is_treated_as_delivered_not_retried():
    room = Room()
    room.gw.send_error = TelegramNetworkError("timed out")
    try:
        room.tick()
    except Exception:
        pass
    assert "session_message_unconfirmed" in room.repo.open_alerts()
    assert room.counts["retry"] == 1                              # two messages in doubt: Telegram keeps timing out, so the step retries later
    assert all(p["status"] in ("unconfirmed", "pending") for p in room.repo.pieces.values())


def test_a_poll_in_doubt_cannot_be_matched_to_answers_so_it_is_voided_and_the_lesson_moves_on():
    room = Room(plan_with(n_questions=1, concepts=2))
    room.gw.poll_errors = [TelegramNetworkError("timed out")]          # the first poll only
    room.tick()
    voided = [q for q in room.repo.questions.values() if q["status"] == "void"]
    assert len(voided) == 1 and voided[0]["con"] == 0
    assert any("may not have reached everyone" in t for t in room.gw.texts)
    assert any(q["con"] == 1 and q["status"] == "open" for q in room.repo.questions.values())


def test_a_duplicate_or_stale_job_does_nothing():
    room = Room()
    room.tick()
    step = room.s.step_no
    run(flow.drive(room.repo, room.gw, room.sid, 0, lambda: room.now))            # the old step number
    assert room.s.step_no == step and len(room.gw.polls) == 1
    assert run(flow.drive(room.repo, room.gw, room.sid, step, lambda: room.now)) == "wait"      # the current step, too early: it must NOT close the poll
    assert len(room.gw.polls) == 1 and room.open_q() is not None and room.gw.stopped == []
    due = room.open_q()["sent_at"] + timedelta(seconds=65)
    assert any(j.run_at == due and j.status == "pending" for j in room.repo.jobs.jobs.values())  # it queued itself for the end of the window


# ================================================================ time, pause, the watchdog
def test_the_time_limit_stops_the_session_unfinished_and_keeps_where_it_got_to():
    room = Room(plan_with(n_questions=3, concepts=2, sections=2), time_limit_minutes=15)
    room.tick()
    room.vote(*BAD)
    room.tick(16 * 60)                                            # past the 15 minute limit
    assert room.s.status == "unfinished"
    assert room.s.cursor == {"phase": "reteach", "sec": 0, "con": 0, "att": 2}
    assert any("all the time we have" in t for t in room.gw.texts) and "session_unfinished" in room.repo.open_alerts()
    rest = R.remaining_plan(room.s.plan, room.s.cursor["sec"], room.s.cursor["con"])
    assert [s["title"] for s in rest["sections"]] == ["Section 1", "Section 2"] and len(rest["sections"][0]["concepts"]) == 2


def test_the_watchdog_pauses_a_session_whose_job_the_gate_cancelled_and_resume_carries_on():
    room = Room(plan_with(n_questions=1, concepts=2))
    room.tick()
    room.vote(*GOOD)
    key = make_key(G, room.s.day, R.step_key_name(room.sid, room.s.step_no))
    room.repo.jobs.jobs[key] = replace(room.repo.jobs.jobs[key], status="cancelled", last_error="Not run: the group is disconnected.")
    out = flow.watch(room.repo, room.now)
    assert out["paused"] == 1 and room.s.status == "paused" and "disconnected" in room.s.pause_reason
    assert "session_paused" in room.repo.open_alerts()
    # an admin fixes the cause and resumes (what session_store.resume_session does)
    room.repo.set_status(room.sid, "running", room.now)
    room.repo.restart_step(room.sid)
    flow.enqueue_resume(room.repo, room.s, room.now)
    room.finish_window()
    assert room.open_q() is not None and room.open_q()["concept"] == "Idea 2"


def test_the_watchdog_requeues_a_lost_job_and_cancels_a_session_that_never_started():
    room = Room()
    room.repo.jobs.jobs.clear()
    assert flow.watch(room.repo, T0)["requeued"] == 1
    assert make_key(G, T0.date(), "s1.a0") in room.repo.jobs.jobs
    key = make_key(G, T0.date(), "s1.a0")
    room.repo.jobs.jobs[key] = replace(room.repo.jobs.jobs[key], status="cancelled", last_error="Not run: nope.")
    assert flow.watch(room.repo, T0)["cancelled"] == 1 and room.s.status == "cancelled"


def test_a_paused_session_does_nothing_even_if_a_stale_job_runs():
    room = Room()
    room.tick()
    room.repo.set_status(room.sid, "paused", room.now, reason="Paused by Tola.")
    before = (len(room.gw.texts), len(room.gw.polls))
    room.finish_window()
    assert (len(room.gw.texts), len(room.gw.polls)) == before and room.open_q() is not None       # the poll is left open for the resume to close


def test_the_start_is_blocked_when_the_bot_has_lost_a_right_since_the_last_hourly_check():
    room = Room()
    room.gw.rights = group_rules.GroupRights("administrator", can_delete_messages=False, can_pin_messages=True, can_restrict_members=True)
    room.tick()
    assert room.s.status == "paused" and "session_start_blocked" in room.repo.open_alerts() and room.gw.texts == []
    assert room.repo.alerts[("session_start_blocked", G)]["severity"] == "critical"


# ================================================================ the job engine and wiring
def test_a_dead_session_step_is_a_critical_alert():
    store = MemJobStore()
    store.enqueue("-1:2026-11-07:s1.a0", flow.KIND_STEP, {}, G, T0)
    sink = Alerts()

    async def boom(job):
        raise RuntimeError("x")
    for i in range(4):
        run(jobs.run_due(store, sink, T0 + timedelta(hours=i + 1), handlers={flow.KIND_STEP: boom}))
    assert sink.items and sink.items[0][0] == "critical" and sink.items[0][1] == "job_dead"


def test_the_gate_cancels_session_jobs_for_a_stopped_group():
    store = MemJobStore()
    store.enqueue("-1:2026-11-07:s1.a0", flow.KIND_STEP, {}, G, T0)
    counts = run(jobs.run_due(store, Alerts(), T0, handlers={flow.KIND_STEP: lambda j: None}, gate=lambda j: "the group is disconnected"))
    assert counts["cancelled"] == 1 and store.jobs["-1:2026-11-07:s1.a0"].status == "cancelled"


def test_poll_answers_are_requested_from_telegram_and_checked_by_the_preflight():
    assert "poll_answer" in group_rules.NEEDED_UPDATES
    assert group_rules.missing_updates(["message", "callback_query", "my_chat_member"]) == ["poll_answer"]
    assert group_rules.missing_updates(["message", "my_chat_member", "poll_answer"]) == []
    disp = (BACKEND.parent / "bots/student_bot/dispatcher.py").read_text()
    assert '"poll_answer"' in disp and "poll_router" in disp and "include_router(poll_router)" in disp
    handler = (BACKEND.parent / "bots/student_bot/poll_handlers.py").read_text()
    assert "poll_answer()" in handler and "is_bot" in handler and "handle_answer_sync" in handler


def test_settings_and_roles():
    assert layers.VALIDATORS["question_seconds"]("45") == 45 and C.DEFAULT_SETTINGS["question_seconds"] == 60
    for bad in ("4", "601", "x"):
        try:
            layers.VALIDATORS["question_seconds"](bad)
        except ValueError:
            continue
        raise AssertionError(bad)
    keys = {k for k, _ in group_rules.GROUP_SETTING_KEYS}
    assert {"mastery_threshold", "min_responders", "max_reteach_loops", "question_seconds"} <= keys
    assert roles.can("Owner", "group.control") and roles.can("Moderator", "group.control") and not roles.can("Editor", "group.control")
    st = R.session_settings(C.DEFAULT_SETTINGS, "class")
    assert st == {"mastery_threshold": 60, "min_responders": 5, "max_reteach_loops": 3, "question_seconds": 60, "time_limit_minutes": 240}
    assert R.session_settings(C.DEFAULT_SETTINGS, "sound")["time_limit_minutes"] == 180


def test_health_for_sessions():
    base = dict(chats_total=2, chats_without_timezone=0, chats_not_active=0, jobs_retrying=0, jobs_dead=0, jobs_stuck=0, alerts_critical=0, alerts_warning=0,
                locked_chats=0, updates_last_hour=3)
    for extra, want in (({}, "green"), ({"sessions_total": 1, "sessions_running": 1}, "green"), ({"sessions_total": 1, "sessions_paused": 1}, "amber"),
                        ({"sessions_total": 1, "sessions_unfinished": 1}, "amber"), ({"sessions_total": 1, "sessions_running": 1, "sessions_stalled": 1}, "red")):
        assert health.headline(health.components({**base, **extra})) == want, extra


# ================================================================ what the SQL side must do (checked in source; test_cm3_db.py runs it)
def test_the_migration_matches_the_models_for_every_new_table():
    mig = (BACKEND / "alembic/versions/0010_teaching_engine.py").read_text()
    model = (BACKEND / "app/database/models/cm_session_models.py").read_text()
    assert 'revision = "0010"' in mig and 'down_revision = "0009"' in mig
    classes = re.split(r"^class ", model, flags=re.M)[1:]
    assert len(classes) == 7
    for body in classes:
        table = re.search(r'__tablename__ = "(\w+)"', body).group(1)
        sql = mig.split(f"CREATE TABLE {table} (")[1].split("\n    )\"\"\"")[0]
        cols_sql = set(re.findall(r"^\s{8}(\w+) [A-Z]", sql.split("CONSTRAINT")[0], re.M))
        cols_model = set(re.findall(r"^    (\w+): Mapped", body, re.M))
        assert cols_sql == cols_model, (table, cols_sql ^ cols_model)
    assert '"cm_sessions")' in mig and "DROP TABLE IF EXISTS" in mig


def test_the_document_columns_are_all_present():
    model = (BACKEND / "app/database/models/cm_session_models.py").read_text()
    for col in ("kind", "status", "carryover_from", "current_section", "current_question", "mastery_rate", "loops_used", "marking_rule", "telegram_poll_id",
                "response_seconds", "attempt_no", "skipped", "answered_at", "strengths", "weaknesses", "accuracy", "attempts", "last_seen"):
        assert f"    {col}:" in model, col


def test_the_sql_side_is_safe_by_construction():
    src = (BACKEND / "app/cm/session_store.py").read_text()
    assert "with_for_update(read=True)" in src and "with_for_update=True" in src                 # answers and the close take turns
    assert 'constraint="uq_cm_responses_once"' in src and "on_conflict_do_nothing" in src             # one answer per learner per question
    assert "CmQuestion.status == \"new\"" in src and "def mark_poll_sent" in src                       # piece and question change together
    body = src.split("def advance_to_wait(")[1].split("\n    def ")[0]
    assert "step_no = expect_step + 1" in body.replace("row.step_no, row.resumes, row.updated_at = expect_step + 1", "step_no = expect_step + 1") and "enqueue(" in body
    for fn in ("create_session", "pause_session", "resume_session", "cancel_session", "set_session_setting"):
        body = src.split(f"def {fn}(")[1].split("\ndef ")[0]
        assert '_need(role, "group.control")' in body and "audit(" in body, fn
    assert "automation_gate(" in src.split("def create_session(")[1].split("\ndef ")[0] and "automation_gate(" in src.split("def resume_session(")[1].split("\ndef ")[0]
    assert "_cancel_jobs(" in src.split("def pause_session(")[1].split("\ndef ")[0]
    assert 'CmSession.status.in_(R.LIVE_STATUSES)' in src                                              # one live session per group
    for name in ("uq_cm_responses_once", "uq_cm_questions_attempt"):
        assert name in (BACKEND / "app/database/models/cm_session_models.py").read_text()


def test_the_dashboard_pages_exist_and_do_not_use_inline_styles():
    for name in ("cm_sessions.html", "cm_session.html"):
        t = (BACKEND / "app/admin_web/templates" / name).read_text()
        assert "style=" not in t and "csrf" in t
    assert "/admin/cm/sessions/" in (BACKEND / "app/admin_web/templates/_cm_nav.html").read_text()
    assert "cm_sessions_router" in (BACKEND / "app/admin_web/router.py").read_text()
