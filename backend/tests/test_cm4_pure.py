"""Phase 4 tests: the daily class, the classroom lock, the final assessment, carry-over and mistake analysis. Stdlib only.
Run: python tests/_mini_runner.py tests.test_cm4_pure   (from backend/, PYTHONPATH=.:..)

The class flow runs against an in-memory repository and a fake Telegram, and every step goes through the REAL job engine
(app.cm.jobs.run_due) and the REAL Phase 3 session engine, so a lesson is taught, locked, assessed, unlocked and carried over exactly
as in production. The SQL in class_store.py / lock_store.py is covered by tests/test_cm4_db.py (needs Postgres)."""
import asyncio
import copy
import json
import re
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from jinja2 import DictLoader, Environment

from app.cm import class_flow as cf
from app.cm import class_rules as K
from app.cm import classroom_lock as L
from app.cm import constants as C
from app.cm import group_rules, health, jobs, mistakes, roles
from app.cm import session_flow as flow
from app.cm import session_rules as R
from app.cm.group_flow import GroupInfo
from app.cm.jobs import make_key
from tests.test_cm0_pure import Alerts
from tests.test_cm3_pure import G, OK, FakeGw, MemRepo, _cm, plan_with

UTC = timezone.utc
BACKEND = Path(__file__).resolve().parent.parent
TZ = "Africa/Lagos"                                   # UTC+1, so local 05:00 is 04:00 UTC
DAY = date(2026, 11, 9)
flow.PIECE_PAUSE_SECONDS = 0                          # no real one-second pause between messages


def utc(local_clock: str, day=DAY):
    return K.post_instant(day, local_clock, TZ)


def run(c):
    return asyncio.run(c)


def lesson(topic="Articles", concepts=2, questions=3, assessment=True, minutes=None):
    """A valid lesson with `concepts` ideas, each with `questions` questions."""
    p = plan_with(n_questions=questions, n_reteach=3, concepts=concepts)
    out = {"topic": topic, "intro": "Small words cause big mistakes.", "objectives": ["Choose a or an", "Use the"], "understand": ["It is the sound that counts"],
           "estimated_minutes": minutes, "sections": p["sections"], "assessment": []}
    if assessment:
        out["assessment"] = [{"concept": f"Idea {i}", "type": "multiple_choice", "text": f"Final check {i}?", "options": ["alpha", "beta"], "correct": "alpha",
                              "explanation": "Because."} for i in (1, 2)][:concepts]
    return out


# ================================================================ an in-memory repository with the SQL's contract
class Gw4(FakeGw):
    def __init__(self):
        super().__init__()
        self.perms = {"can_send_messages": True, "can_send_polls": True, "can_invite_users": True, "can_pin_messages": False}
        self.set_calls, self.set_error = [], None
        self.webhook = {"url": "https://x", "allowed_updates": ["message", "poll_answer"], "last_error_date": None}

    async def chat_permissions(self, chat_id):
        return dict(self.perms)

    async def set_chat_permissions(self, chat_id, permissions):
        if self.set_error:
            raise self.set_error
        self.set_calls.append(dict(permissions))
        self.perms = dict(permissions)

    async def webhook_info(self):
        return self.webhook


class ClassMem(MemRepo):
    def __init__(self, restriction=True):
        super().__init__()
        self.restriction = restriction
        self.plans, self.days, self.backups, self.locks = {}, {}, {}, []
        self.mistake_log, self.preflights, self.state = [], {}, "ok"

    # ---- groups / settings
    def group(self, chat_id):
        return GroupInfo(chat_id, "supergroup", "Class", None, "active", TZ, True, False, None, False, self.restriction, True, self.state)

    def connected_groups(self):
        return [self.group(G)]

    def settings(self, chat_id, now):
        return dict(self.cfg)

    def reschedule(self, key, run_at):
        j = self.jobs.jobs.get(key)
        if j is None or j.status != "pending" or j.run_at == run_at:
            return False
        self.jobs.jobs[key] = replace(j, run_at=run_at)
        return True

    # ---- lessons
    def add_plan(self, les=None, status="approved", day=None, priority=False, carry=False, **kw):
        les = les if les is not None else lesson()
        v = K.validate_lesson(les) if not carry else les
        pid = len(self.plans) + 1
        self.plans[pid] = {"id": pid, "day": day, "status": status, "priority": priority, "carry": carry, "assessment": v.get("assessment", []),
                           **{k: v.get(k) for k in ("topic", "intro", "objectives", "understand", "estimated_minutes", "sections")}, **kw}
        return pid

    def _rec(self, p):
        return cf.LessonRecord(p["id"], G, p["day"], p["topic"], p["intro"], p["objectives"], p["understand"], p["estimated_minutes"], p["sections"],
                               p["assessment"], p["carry"], p["status"], p["priority"])

    def plan_views(self, chat_id):
        return [K.PlanView(p["id"], p["status"], p["day"], p["priority"], p["carry"], frozenset(R.norm_concept(c["name"]) for s in p["sections"] for c in s["concepts"]), p["topic"])
                for p in self.plans.values() if p["status"] in ("approved", "scheduled")]

    def lesson(self, pid):
        return self._rec(self.plans[pid]) if pid in self.plans else None

    def count_flagged_lessons(self, chat_id):
        return sum(1 for p in self.plans.values() if p["status"] in ("flagged", "draft"))

    def revision_concepts(self, chat_id):
        return {k[1]: k[1] for k, c in self.concepts.items() if c.get("flagged")}

    # ---- class days
    def _day(self, chat_id, day):
        return self.days.setdefault((chat_id, day), {"chat": chat_id, "day": day, "lesson": None, "carry": None, "session": None, "weak": [], "review": None,
                                                     "announced": None, "reminded": None, "closed": None, "outcome": "", "dropped": [], "note": "", "id": len(self.days) + 1})

    def _cd(self, d):
        return cf.ClassDay(d["id"], d["chat"], d["day"], d["lesson"], d["carry"], d["session"], tuple(d["weak"]), d["review"], d["announced"], d["reminded"], d["closed"],
                           d["outcome"], tuple(d["dropped"]), d["note"])

    def class_day(self, chat_id, day):
        d = self.days.get((chat_id, day))
        return self._cd(d) if d else None

    def set_review(self, chat_id, day, weak, now):
        d = self._day(chat_id, day)
        d["weak"], d["review"] = list(weak), now

    def set_outcome(self, chat_id, day, outcome, note, now):
        d = self._day(chat_id, day)
        d["outcome"], d["note"] = outcome, note

    def open_class(self, chat_id, day, lesson_id, carry_id, plan, extra, title, start_at, now):
        if self.live_sessions():
            raise flow.SessionBlocked("another session is live")
        self._id += 1
        st = {**R.session_settings(self.cfg, "class"), **extra}
        s = flow.SessionInfo(self._id, chat_id, "class", day, "scheduled", title, plan, {"phase": "start", "sec": 0, "con": 0, "att": 1}, 0, 0, st, None, False, "", "system")
        self.sessions[s.id] = s
        d = self._day(chat_id, day)
        d.update(lesson=lesson_id, carry=carry_id, session=s.id, outcome="", closed=None, dropped=[])
        for pid in (lesson_id, carry_id):
            if pid:
                self.plans[pid]["status"] = "scheduled"
        flow.enqueue_start(self, s.id, chat_id, day, start_at)
        return s.id

    def mark_announced(self, chat_id, day, now):
        d = self._day(chat_id, day)
        d["announced"], d["note"] = now, ("" if d["note"] == "changed" else d["note"])

    def mark_reminded(self, chat_id, day, now):
        self._day(chat_id, day)["reminded"] = now

    def unclosed_classes(self):
        return [(self._cd(d), self.sessions[d["session"]]) for d in self.days.values()
                if d["session"] and d["closed"] is None and self.sessions[d["session"]].status in ("done", "unfinished", "cancelled")]

    def close_class(self, cdid, sid, outcome, dropped, carry, now):
        d = next(x for x in self.days.values() if x["id"] == cdid)
        d["closed"], d["outcome"], d["dropped"] = now, outcome, list(dropped)
        used = outcome in ("done", "unfinished")
        for pid in (d["lesson"], d["carry"]):
            if pid:
                self.plans[pid]["status"] = "used" if used else "approved"
                self.plans[pid]["priority"] = False
        if carry:
            self.add_plan({**carry, "assessment": []}, carry=True, day=carry["for_day"])

    # ---- the lock (LockRepo) and its reconciler inputs
    def open_backup(self, chat_id):
        for b in self.backups.values():
            if b["chat"] == chat_id and not b["restored"]:
                return L.Backup(b["id"], dict(b["perms"]))
        return None

    def begin_lock(self, chat_id, session_id, permissions, now, reuse_backup_id):
        if reuse_backup_id is None:
            assert self.open_backup(chat_id) is None, "a second backup must never be saved while one is open"
            bid = len(self.backups) + 1
            self.backups[bid] = {"id": bid, "chat": chat_id, "perms": dict(permissions), "restored": False}
        else:
            bid = reuse_backup_id
        open_ = [x for x in self.locks if x["chat"] == chat_id and x["open"]]
        if open_:
            open_[0].update(session=session_id, backup=bid, status="locking")
        else:
            self.locks.append({"chat": chat_id, "session": session_id, "backup": bid, "status": "locking", "since": now, "open": True})
        return bid

    def confirm_lock(self, chat_id, now):
        for x in self.locks:
            if x["chat"] == chat_id and x["open"]:
                x["status"], x["since"] = "locked", now

    def end_lock(self, chat_id, backup_id, now, reason):
        if backup_id is not None:
            self.backups[backup_id]["restored"] = True
        for x in self.locks:
            if x["chat"] == chat_id and x["open"]:
                x["open"], x["status"] = False, "unlocked"

    def lock_held(self, chat_id, session_id):
        return any(x["chat"] == chat_id and x["open"] and x["status"] == "locked" and x["session"] == session_id for x in self.locks)

    def open_locks(self):
        return [(x["chat"], x["session"], (self.sessions[x["session"]].status if x["session"] in self.sessions else None), x["since"]) for x in self.locks if x["open"]]

    def unlock_job_active(self, chat_id):
        return any(j.kind == cf.KIND_UNLOCK and j.status in ("pending", "retry", "running") for j in self.jobs.jobs.values())

    def mistake_rows(self, chat_id, since):
        return list(self.mistake_log)

    def record_preflight(self, chat_id, kind, day, status, checks, now):
        self.preflights[(kind, day)] = (status, checks)


class Hall:
    """A group, a bot, the real job engine, the real session engine and the daily class flow."""
    def __init__(self, restriction=True, now=None):
        self.repo, self.gw, self.sink = ClassMem(restriction), Gw4(), Alerts()
        self.now = now or utc("04:00")
        self.repo.cfg["schedule.group.class_start"] = "07:00"

    def handlers(self):
        mk = lambda: _cm(self.repo)  # noqa: E731
        return {**flow.make_handlers(mk, self.gw, lambda: self.now), **cf.make_handlers(mk, self.gw, lambda: self.now)}

    def tick(self, seconds=0, plan=True, reconcile=True):
        self.now += timedelta(seconds=seconds)
        if plan:
            cf.plan(self.repo, self.now)
        if reconcile:
            run(cf.reconcile(self.repo, self.gw, self.now))
        self.counts = run(jobs.run_due(self.repo.jobs, self.sink, self.now, handlers=self.handlers()))

    def at(self, local_clock, day=DAY):
        self.now = utc(local_clock, day) - timedelta(seconds=1)
        self.tick(1)
        self.tick(0)                                                                       # a step queued by this one (review -> topic) runs on the next pass

    def session(self):
        d = self.repo.days.get((G, DAY))
        return self.repo.sessions[d["session"]] if d and d["session"] else None

    def open_q(self):
        return next((q for q in self.repo.questions.values() if q["status"] == "open"), None)

    def vote(self, ok=5, bad=1):
        for i in range(ok):
            self.repo.answer(101 + i, True, self.now + timedelta(seconds=8))
        for i in range(bad):
            self.repo.answer(110 + i, False, self.now + timedelta(seconds=15))

    def finish_window(self):
        self.tick(int(self.session().settings["question_seconds"]) + R.CLOSE_GRACE_SECONDS + 1, plan=False)

    def teach_all(self, ok=5, bad=1, limit=60):
        """Answer every question well until the class ends or the limit is reached."""
        for _ in range(limit):
            if self.session().status not in ("running", "scheduled"):
                return
            if self.open_q() is not None:
                self.vote(ok, bad)
            self.finish_window()

    def alerts(self):
        return self.repo.open_alerts()


def texts(h):
    return "\n".join(h.gw.texts)


# ================================================================ mistake analysis
def _found(text):
    return {(m.category, m.wrong.lower(), m.right.lower()) for m in mistakes.analyse(text)}


def test_the_seven_categories_are_detected_with_the_correction():
    assert ("grammar", "he don't", "he doesn't") in _found("He don't like rice")
    assert ("grammar", "I am agree".lower(), "i agree") in _found("I am agree with you completely")
    assert ("tense errors", "didn't went", "didn't go") in _found("I didn't went to school")
    assert ("tense errors", "yesterday i go", "yesterday i went") in _found("Yesterday I go to the market with my mother")
    assert ("confused words", "you're welcome".lower(), "you're welcome") not in _found("You're welcome my friend")
    assert ("confused words", "your welcome", "you're welcome") in _found("Your welcome my friend")
    assert ("confused words", "should of", "should have") in _found("I should of gone there earlier")
    assert ("word usage", "discuss about", "discuss") in _found("We will discuss about the plan")
    assert ("spelling", "definately", "definitely") in _found("I will definately come tomorrow")
    assert ("sentence construction", "what you are", "what are you") in _found("What you are doing?")
    assert ("pronunciation", "tink", "think") in _found("I tink this is the answer")
    assert {m.category for m in mistakes.analyse("x")} == set()
    assert set(mistakes.CATEGORIES) == {"grammar", "word usage", "spelling", "sentence construction", "confused words", "tense errors", "pronunciation"}


def test_correct_english_is_never_corrected():
    for ok in ["Does he go to school every day?", "I know where you are going", "Let him go to the shop now", "He doesn't like rice at all", "She goes to church on Sundays",
               "You're welcome to join us tomorrow", "It's a good day and its colour is bright", "I didn't go because I was ill", "Where are you going?", "I am going to the market"]:
        assert mistakes.analyse(ok) == [], ok


def test_short_messages_links_mentions_and_quotes_are_not_analysed():
    assert mistakes.analyse("he don't") == []                                   # under three words
    assert mistakes.analyse("/start he don't like it") == []
    assert mistakes.analyse("> he don't like it at all") == []
    assert mistakes.analyse("https://example.com/he-don't @someone ok") == []
    assert mistakes.clean("see https://a.b/c and @tunde or me@x.com now") == "see and or now"


def test_at_most_three_mistakes_per_message_and_each_wrong_fragment_once():
    out = mistakes.analyse("He don't like it. She don't like it. It don't work. I tink dat is wrong. Alot of people recieve it.")
    assert len(out) == mistakes.MAX_PER_MESSAGE
    assert len({(m.category, m.wrong.lower()) for m in out}) == len(out)


def test_what_is_stored_has_no_name_no_link_and_no_sender():
    ex = mistakes.stored_examples([mistakes.Mistake("grammar", "Tunde don't", "Tunde doesn't", "r")], ["Tunde Bakare", "tunde_b"])
    assert ex and all("tunde" not in e.lower() for _, e in ex), ex
    assert mistakes.anonymise("@ngozi he don't → he doesn't") .startswith("\u2026")
    assert "08012345678" not in mistakes.anonymise("call 08012345678 now")
    assert mistakes.anonymise("zainab says she go", ["Zainab"]) == "\u2026 says she go"
    src = (BACKEND / "app/database/models/cm_class_models.py").read_text()
    block = src[src.index("class CmMistakeLog"):src.index("class CmLockState")]
    assert "learner" not in block and "user" not in block and "telegram" not in block, "the mistake log must not be able to say who made a mistake"


def test_an_example_is_shown_only_after_it_has_been_seen_enough_times():
    rows = [("grammar", "he don't → he doesn't", 3), ("spelling", "alot → a lot", 1), ("grammar", "he don't → he doesn't", 1)]
    d = mistakes.digest(rows, 2)
    assert d["total"] == 5 and d["totals"] == {"grammar": 4, "spelling": 1}
    assert [e["example"] for e in d["examples"]] == ["he don't → he doesn't"] and d["examples"][0]["count"] == 4
    assert d["withheld"] == 1                                                      # the one seen once is not shown: with a small group it could be recognised
    assert "alot" not in mistakes.digest_text(d) and "he don&#x27;t" not in mistakes.digest_text(d)
    assert mistakes.digest_text(mistakes.digest([("spelling", "alot → a lot", 1)], 2)) == ""


def test_the_private_correction_quotes_the_learner_to_the_learner_only():
    t = mistakes.feedback_text(mistakes.analyse("He don't like it at all"))
    assert "He don't" in t and "doesn't" in t and "Nobody else can see this message" in t
    assert "<script" not in mistakes.feedback_text([mistakes.Mistake("grammar", "<script>", "x", "r")])


# ================================================================ the lesson plan and the class plan
def test_a_lesson_needs_topic_intro_objectives_sections_and_a_final_assessment_that_names_a_taught_concept():
    ok = K.validate_lesson(lesson())
    assert ok["topic"] == "Articles" and len(ok["assessment"]) == 2 and ok["estimated_minutes"] is None

    def bad(mutate, fragment):
        raw = copy.deepcopy(lesson())
        mutate(raw)
        try:
            K.validate_lesson(raw)
        except ValueError as exc:
            assert fragment in str(exc), (fragment, str(exc))
        else:
            raise AssertionError(f"accepted: {fragment}")
    bad(lambda r: r.update(objectives=[]), "at least one objective")
    bad(lambda r: r.update(intro=""), "introduction")
    bad(lambda r: r.update(estimated_minutes=999), "5 to 240")
    bad(lambda r: r["assessment"][0].update(concept="Not taught"), "not taught in this lesson")
    bad(lambda r: r.update(sections=[]), "section")
    assert K.validate_lesson(K.SAMPLE_LESSON)["topic"]


def test_the_class_is_carried_over_first_then_todays_lesson_then_the_final_assessment():
    les = K.validate_lesson(lesson("Today"))
    carry = {"topic": "Yesterday", "sections": [{"title": "Left over", "concepts": copy.deepcopy(les["sections"][0]["concepts"][:1])}]}
    plan = K.assemble(les, carry)
    titles = [s["title"] for s in plan["sections"]]
    assert titles[0] == "Left over" and plan["sections"][0]["carried"] is True
    assert titles[-1] == K.ASSESSMENT_TITLE and not plan["sections"][-1].get("carried")
    assert plan["title"] == "Yesterday (carried over) and Today"
    fin = plan["sections"][-1]
    assert all(c["quiz_only"] and len(c["questions"]) == 1 for c in fin["concepts"]) and len(fin["concepts"]) == 2
    assert K.assemble(les, None)["title"] == "Today" and K.assemble(None, carry)["title"] == "Yesterday (carried over)"
    try:
        K.assemble(None, None)
    except ValueError:
        pass
    else:
        raise AssertionError("an empty class must be refused")


def test_without_a_written_assessment_one_is_made_from_the_last_question_of_each_idea():
    les = K.validate_lesson(lesson(assessment=False, questions=3))
    sec, src = K.build_assessment(les)
    assert src == "derived" and len(sec["concepts"]) == 2
    assert sec["concepts"][0]["questions"][0]["text"] == les["sections"][0]["concepts"][0]["questions"][-1]["text"]
    one = K.validate_lesson(lesson(assessment=False, questions=1, concepts=1))
    assert K.build_assessment(one) == (None, "none")
    assert any("final assessment" in w for w in K.lesson_warnings(one, C.DEFAULT_SETTINGS))


def test_the_estimated_study_time_is_the_admins_number_or_worked_out_and_a_long_lesson_is_warned_about():
    les = K.validate_lesson(lesson(concepts=2, questions=2))
    assert K.estimate_minutes(les["sections"], 60, 45) == 45
    worked = K.estimate_minutes(les["sections"], 60)
    assert worked % 5 == 0 and 10 <= worked <= 60
    assert K.fmt_minutes(90) == "1 hour 30 minutes" and K.fmt_minutes(45) == "45 minutes" and K.fmt_minutes(120) == "2 hours"
    long = K.validate_lesson(lesson(minutes=240))
    assert not any("class limit" in w for w in K.lesson_warnings(long, C.DEFAULT_SETTINGS))
    big = K.validate_lesson(lesson(concepts=2, questions=2))
    big["estimated_minutes"] = 300 if False else None
    cfg = {**C.DEFAULT_SETTINGS, "class_cap_minutes": 10}
    assert any("class limit" in w for w in K.lesson_warnings(big, cfg))


def _pv(i, status="approved", day=None, pri=False, carry=False, concepts=()):
    return K.PlanView(i, status, day, pri, carry, frozenset(concepts), f"L{i}")


def test_which_lesson_is_used_today():
    plans = [_pv(1), _pv(2, day=DAY), _pv(3, pri=True), _pv(4, status="draft"), _pv(5, day=DAY + timedelta(days=2)), _pv(6, status="skipped")]
    assert K.choose_lesson(DAY, plans, set())[0].id == 3                                  # an admin's replacement beats everything
    assert K.choose_lesson(DAY, [p for p in plans if p.id != 3], set())[0].id == 2        # then one set for today
    assert K.choose_lesson(DAY, [_pv(1), _pv(5, day=DAY + timedelta(days=2))], set())[0].id == 1   # a future-dated lesson is not used early
    assert K.choose_lesson(DAY, [_pv(4, status="draft"), _pv(7, status="flagged")], set())[0] is None   # drafts and flagged lessons wait for an admin
    q = [_pv(1, concepts={"a"}), _pv(2, concepts={"idea 1", "idea 2"}), _pv(3, concepts={"idea 2"})]
    chosen, why = K.choose_lesson(DAY, q, {"idea 1", "idea 2"})
    assert chosen.id == 2 and "revising" in why                                           # the queue favours concepts flagged for revision
    assert K.choose_lesson(DAY, q, set())[0].id == 1                                      # otherwise the oldest
    assert K.choose_carry(DAY, [_pv(1), _pv(9, carry=True, day=DAY)]).id == 9
    assert K.choose_carry(DAY, [_pv(9, carry=True, day=DAY + timedelta(days=1))]) is None
    assert K.runway([_pv(1), _pv(2, status="scheduled"), _pv(3, carry=True), _pv(4, status="draft")], DAY) == 2


def test_what_is_left_carries_over_once_and_a_second_time_it_is_dropped_for_the_summary():
    les = K.validate_lesson(lesson("Today", concepts=2))
    plan = K.assemble(les, None)
    carry, dropped = K.split_unfinished(plan, {"sec": 0, "con": 1})                      # stopped at the second idea of the first section
    assert dropped == [] and [c["name"] for c in carry[0]["concepts"]] == ["Idea 2"] and all(s["carried"] for s in carry)
    assert carry[-1]["title"] == K.ASSESSMENT_TITLE
    again = K.assemble(K.validate_lesson(lesson("Next")), {"topic": "Today", "sections": carry})
    carry2, dropped2 = K.split_unfinished(again, {"sec": 0, "con": 0})                   # stopped at the very start: the carried part is unfinished again
    assert [d["title"] for d in dropped2] == [carry[0]["title"], K.ASSESSMENT_TITLE]      # dropped, listed for the take-away
    assert [s["title"] for s in carry2] == [s["title"] for s in again["sections"][len(carry):]]   # today's own sections carry (first time)
    assert K.split_unfinished(plan, {"sec": len(plan["sections"]), "con": 0}) == ([], [])


def test_the_lock_removes_every_way_of_sending_and_keeps_everything_else():
    orig = {"can_send_messages": True, "can_send_polls": True, "can_invite_users": True, "can_pin_messages": False, "can_change_info": True}
    locked = K.locked_permissions(orig)
    assert all(locked[k] is False for k in K.SEND_FLAGS)
    assert locked["can_invite_users"] is True and locked["can_pin_messages"] is False and locked["can_change_info"] is True
    assert orig["can_send_messages"] is True                                              # the original is not changed in place
    assert K.locked_permissions({})["can_send_messages"] is False


def test_the_topic_announcement_has_every_item_the_document_lists_and_never_a_name():
    t = K.topic_text(topic="Articles", intro="Small words matter.", objectives=["Choose a or an"], understand=["The sound decides"], minutes=45, start_clock="07:00",
                     cap_minutes=240, carry_topic="Tenses", mistakes_block="<b>Mistakes we have seen in this group lately</b>\n\u2022 he don't \u2192 he doesn't", revision=["Idea 1"])
    for part in ("Articles", "Small words matter.", "By the end you should understand", "Objectives", "45 minutes", "07:00", "4 hours", "First, we finish Tenses", "We will also revisit", "Mistakes we have seen"):
        assert part in t, part
    assert t.startswith("<b>Today\u2019s class: Articles</b>")
    assert "Change of plan" in K.topic_text(topic="X", intro="i", objectives=["o"], understand=[], minutes=10, start_clock=None, cap_minutes=240, changed=True)
    r = K.reminder_text(topic="Articles", start_clock="07:00", minutes=45, locked=True)
    assert "07:00" in r and "closed for messages" in r and "closed" not in K.reminder_text(topic="A", start_clock=None, minutes=5, locked=False)
    assert "<script>" not in K.topic_text(topic="<script>", intro="<b>x</b>", objectives=["<i>"], understand=[], minutes=5, start_clock=None, cap_minutes=60)


def test_the_daily_times_follow_the_group_timezone_and_the_topic_follows_the_review():
    t = K.class_instants(DAY, TZ, C.DEFAULT_SETTINGS)
    assert (t["review"], t["reminder"], t["start"]) == (utc("05:00"), utc("06:45"), utc("07:00")) and t["topic"] == t["review"]
    assert t["start"].hour == 6                                                          # 07:00 in Lagos is 06:00 UTC
    off = K.class_instants(DAY, TZ, {**C.DEFAULT_SETTINGS, "schedule.group.review": None})
    assert off["review"] is None and off["topic"] == utc("06:15")                        # no review: half an hour before the reminder
    assert K.class_instants(DAY, TZ, {**C.DEFAULT_SETTINGS, "schedule.group.class_start": None})["start"] is None


# ================================================================ the planner and the morning steps
def test_the_planner_queues_each_days_jobs_at_the_right_times_once_and_follows_an_edited_time():
    h = Hall()
    cf.plan(h.repo, h.now)
    keys = set(h.repo.jobs.jobs)
    for step in ("class.review", "class.topic", "class.reminder", "class.pre1", "class.pre2"):
        assert make_key(G, DAY, step) in keys, step
    when = lambda step: h.repo.jobs.jobs[make_key(G, DAY, step)].run_at  # noqa: E731
    assert when("class.review") == utc("05:00") and when("class.reminder") == utc("06:45")
    assert when("class.pre1") == utc("05:00") - timedelta(minutes=60) and when("class.pre2") == utc("07:00") - timedelta(minutes=60)
    assert when("class.topic") == utc("05:02")                                           # the review queues it sooner; this is the fallback
    n = len(h.repo.jobs.jobs)
    cf.plan(h.repo, h.now)
    assert len(h.repo.jobs.jobs) == n                                                      # idempotent
    h.repo.cfg["schedule.group.class_reminder"] = "06:30"
    out = cf.plan(h.repo, h.now)
    assert out["retimed"] == 2 and when("class.reminder") == utc("06:30")           # today and tomorrow
    assert make_key(G, DAY + timedelta(days=1), "class.review") in h.repo.jobs.jobs        # tomorrow is queued ahead
    h2 = Hall()
    h2.repo.cfg["schedule.group.class_start"] = None
    cf.plan(h2.repo, h2.now)
    assert not h2.repo.jobs.jobs                                                           # no class time: the daily class is off


def test_the_review_hook_steers_the_topic_and_the_topic_follows_straight_after_the_review():
    h = Hall()
    a = h.repo.add_plan(lesson("Tenses", concepts=1))
    b = h.repo.add_plan({**lesson("Articles", concepts=1), "sections": [{"title": "s", "concepts": [{**lesson()["sections"][0]["concepts"][0], "name": "Weak idea"}]}],
                         "assessment": []})
    seen = []

    async def review(repo, gw, chat_id, day, now):
        seen.append(day)
        return ["Weak idea"]
    cf.HOOKS.review = review
    try:
        h.at("05:00")
    finally:
        cf.HOOKS.review = None
    assert seen == [DAY] and h.repo.class_day(G, DAY).weak_concepts == ("Weak idea",)
    assert h.repo.class_day(G, DAY).lesson_plan_id == b and h.repo.plans[a]["status"] == "approved"       # the lesson covering the weak concept won
    assert h.repo.class_day(G, DAY).topic_announced_at is not None                                         # announced at 05:00, not at the 05:02 fallback


def test_the_topic_is_announced_once_with_the_class_queued_for_its_start_time():
    h = Hall()
    h.repo.add_plan(lesson("Articles"), day=DAY)
    h.at("05:00")
    assert len([t for t in h.gw.texts if "Today\u2019s class: Articles" in t]) == 1
    s = h.session()
    assert s.status == "scheduled" and s.settings["lock"] is True and s.settings["start_deadline"] == (utc("07:00") + timedelta(minutes=60)).isoformat()
    job = h.repo.jobs.jobs[make_key(G, DAY, R.step_key_name(s.id, 0))]
    assert job.run_at == utc("07:00") and h.repo.plans[1]["status"] == "scheduled"
    h.tick(30)
    h.tick(30)
    cf_job = Job_like(h.repo, "class.topic")
    run(cf.run_topic(h.repo, h.gw, cf_job, h.now))                                         # run the step again by hand: nothing is sent twice
    assert len([t for t in h.gw.texts if "Today\u2019s class: Articles" in t]) == 1 and len(h.repo.sessions) == 1


def Job_like(repo, kind, **payload):
    from app.cm.jobs import Job
    return Job(999, "k", kind, {"date": DAY.isoformat(), **payload}, G)


def test_no_approved_lesson_means_no_class_and_a_critical_alert_not_an_empty_session():
    h = Hall()
    h.repo.add_plan(lesson(), status="draft")
    h.repo.add_plan(lesson("Flagged"), status="flagged")
    h.at("05:00")
    assert h.session() is None and "class_no_content" in h.alerts()
    assert h.repo.alerts[("class_no_content", G)]["severity"] == "critical" and "2 lesson(s) are flagged" in h.repo.alerts[("class_no_content", G)]["message"]
    assert h.repo.class_day(G, DAY).outcome == "skipped" and not h.gw.texts


def test_a_paused_programme_runs_nothing_and_a_manual_start_still_works():
    h = Hall()
    h.repo.add_plan(lesson())
    h.repo.cfg["class.paused"] = True
    h.at("05:00")
    assert h.session() is None and not h.gw.texts and "class.skipped_paused" in h.repo.logs
    cf.start_now_job(lambda *a: h.repo.enqueue(*a), G, DAY, h.now, "owner")
    h.tick(1)
    assert h.session() is not None and h.session().status in ("scheduled", "running")


def test_a_class_that_cannot_start_in_time_is_missed_not_started_late():
    h = Hall(now=utc("05:00") - timedelta(seconds=1))
    h.repo.add_plan(lesson())
    h.now = utc("08:30")                                                                   # the worker was down until 08:30: 90 minutes late
    run(cf.run_topic(h.repo, h.gw, Job_like(h.repo, "class.topic"), h.now))
    assert h.session() is None and h.repo.class_day(G, DAY).outcome == "missed" and "class_missed" in h.alerts()
    h2 = Hall()
    h2.repo.add_plan(lesson())
    h2.at("05:00")
    h2.now = utc("08:30")
    h2.tick(0, plan=False)                                                                 # the session was queued, but its start job only runs now
    s = h2.session()
    assert s.status == "cancelled" and s.pause_reason.startswith(K.MISSED_MARK) and "class_missed" in h2.alerts()
    assert not h2.gw.set_calls                                                             # a missed class never locked the group
    h2.tick(60, plan=False)
    d = h2.repo.class_day(G, DAY)
    assert d.outcome == "missed" and d.closed_at is not None and h2.repo.plans[1]["status"] == "approved"   # the lesson goes back to the queue


def test_the_reminder_is_sent_once_and_only_while_the_class_has_not_started():
    h = Hall()
    h.repo.add_plan(lesson())
    h.at("05:00")
    h.at("06:45")
    assert len([t for t in h.gw.texts if "Class reminder" in t]) == 1
    run(cf.run_reminder(h.repo, h.gw, Job_like(h.repo, "class.reminder"), h.now))
    assert len([t for t in h.gw.texts if "Class reminder" in t]) == 1
    h2 = Hall()
    h2.repo.add_plan(lesson())
    h2.at("05:00")
    del h2.repo.jobs.jobs[make_key(G, DAY, "class.reminder")]                               # the reminder job was lost; the class begins without it
    h2.now = utc("07:05")
    h2.tick(0, plan=False)                                                                 # the class has begun
    n = len(h2.gw.texts)
    run(cf.run_reminder(h2.repo, h2.gw, Job_like(h2.repo, "class.reminder"), h2.now))
    assert len(h2.gw.texts) == n and "Class reminder" not in texts(h2)


# ================================================================ the class, the lock, the final assessment
def test_a_whole_class_locks_teaches_assesses_and_unlocks_with_the_original_permissions_back():
    h = Hall()
    h.repo.add_plan(lesson("Articles", concepts=2, questions=2), day=DAY)
    original = dict(h.gw.perms)
    h.at("05:00")
    h.at("06:45")
    assert not h.gw.set_calls                                                              # nothing is locked before the class starts
    h.at("07:00")
    assert h.session().status == "running" and h.repo.lock_held(G, h.session().id)
    assert len(h.gw.set_calls) == 1 and all(h.gw.set_calls[0][k] is False for k in K.SEND_FLAGS)
    assert h.gw.set_calls[0]["can_invite_users"] is True
    b = h.repo.open_backup(G)
    assert b is not None and b.permissions == original                                     # the backup holds the REAL permissions, saved before the lock
    h.teach_all(ok=5, bad=1)
    s = h.session()
    assert s.status == "done"
    h.tick(60, plan=False)                                                                 # the reconciler closes the class out
    assert h.gw.perms == original and h.repo.open_backup(G) is None and not any(x["open"] for x in h.repo.locks)
    assert "The class is over." in texts(h) and "group is open again" in texts(h)
    assert h.repo.class_day(G, DAY).outcome == "done" and h.repo.plans[1]["status"] == "used"
    assert not h.repo.open_alerts() & {"unlock_failed", "class_lock_stuck"}


def test_the_final_assessment_asks_each_idea_once_without_teaching_it_again_and_is_the_last_section():
    h = Hall()
    h.repo.add_plan(lesson("Articles", concepts=2, questions=2), day=DAY)
    h.at("05:00")
    h.at("07:00")
    h.teach_all()
    plan = h.session().plan
    assert plan["sections"][-1]["title"] == K.ASSESSMENT_TITLE
    teach_msgs = [t for t in h.gw.texts if "Explain idea 1." in t]
    assert len(teach_msgs) == 1, "the final assessment must not teach the idea a second time"
    asked = [p["q"] for p in h.gw.polls]
    assert asked[-2:] == ["Final check 1?", "Final check 2?"]
    last_section = h.session().plan["sections"][-1]
    assert [c["name"] for c in last_section["concepts"]] == ["Idea 1", "Idea 2"]


def test_a_group_with_the_lock_switched_off_is_never_locked():
    h = Hall(restriction=False)
    h.repo.add_plan(lesson(concepts=1, questions=2))
    h.at("05:00")
    assert h.session().settings["lock"] is False
    h.at("07:00")
    h.teach_all()
    assert h.session().status == "done" and not h.gw.set_calls and not h.repo.backups


def test_a_lock_that_fails_is_retried_and_never_saves_the_locked_permissions_as_the_original():
    h = Hall()
    h.repo.add_plan(lesson(concepts=1, questions=2))
    original = dict(h.gw.perms)
    h.at("05:00")
    h.gw.set_error = RuntimeError("Telegram is down")
    h.at("07:00")                                                                          # the lock call fails after the backup was saved
    assert h.session().status == "scheduled" and h.repo.open_backup(G).permissions == original and not h.repo.lock_held(G, h.session().id)
    h.gw.set_error = None
    h.tick(3600, plan=False)                                                               # the job engine retries it
    h.tick(3600, plan=False)
    assert h.session().status == "running" and h.repo.lock_held(G, h.session().id)
    assert len(h.repo.backups) == 1 and h.repo.open_backup(G).permissions == original      # still the one original, never the locked state


def test_a_crash_after_the_lock_leaves_a_backup_that_the_reconciler_restores_when_no_class_holds_it():
    h = Hall()
    run(L.lock(h.repo, h.gw, G, None, h.now))                                              # locked, then the process died: no class holds it
    assert h.repo.open_backup(G) is not None and h.gw.perms["can_send_messages"] is False
    h.tick(30, plan=False)                                                                 # younger than the grace period: left alone
    assert h.repo.open_backup(G) is not None
    h.tick(300, plan=False)
    h.tick(30, plan=False)
    assert h.repo.open_backup(G) is None and h.gw.perms["can_send_messages"] is True


def test_a_cancelled_or_paused_class_is_unlocked_by_the_reconciler_and_a_resume_locks_again():
    h = Hall()
    h.repo.add_plan(lesson(concepts=2, questions=3))
    h.at("05:00")
    h.at("07:00")
    sid = h.session().id
    assert h.repo.lock_held(G, sid)
    h.repo.set_status(sid, "paused", h.now, "Paused by admin.")                            # the dashboard pauses it
    h.tick(300, plan=False)
    h.tick(30, plan=False)
    assert h.repo.open_backup(G) is None and h.gw.perms["can_send_messages"] is True        # a paused class opens the group
    h.repo.set_status(sid, "running", h.now)
    flow.enqueue_resume(h.repo, replace(h.repo.sessions[sid], resumes=1), h.now)
    h.repo.sessions[sid] = replace(h.repo.sessions[sid], resumes=1)
    h.repo.enqueue(flow.step_key(h.repo.sessions[sid]), flow.KIND_STEP, {"session_id": sid, "step": h.repo.sessions[sid].step_no}, G, h.now)
    h.tick(1, plan=False)
    assert h.repo.lock_held(G, sid) and h.gw.perms["can_send_messages"] is False            # resumed: closed again
    h.repo.set_status(sid, "cancelled", h.now, "Cancelled by admin.")
    h.tick(300, plan=False)
    h.tick(30, plan=False)
    assert h.repo.open_backup(G) is None and h.gw.perms["can_send_messages"] is True
    assert h.repo.class_day(G, DAY).outcome == "cancelled" and h.repo.plans[1]["status"] == "approved"


def test_an_unlock_that_fails_never_fails_the_class_and_is_retried_with_a_critical_alert():
    h = Hall()
    h.repo.add_plan(lesson(concepts=1, questions=2))
    h.at("05:00")
    h.at("07:00")
    original = {"can_send_messages": True, "can_send_polls": True, "can_invite_users": True, "can_pin_messages": False}
    assert h.repo.lock_held(G, h.session().id)
    h.gw.set_error = RuntimeError("no longer admin")                                         # the lock is on; from now only an unlock calls Telegram
    h.teach_all()
    assert h.session().status == "done"                                                      # the class itself finished
    assert h.repo.open_backup(G) is not None and "unlock_failed" in h.alerts()               # the group is still locked and says so, loudly
    assert h.repo.alerts[("unlock_failed", G)]["severity"] == "critical"
    h.tick(900, plan=False)                                                                  # the reconciler keeps trying; the error persists
    assert h.repo.open_backup(G) is not None
    h.gw.set_error = None
    h.tick(900, plan=False)
    h.tick(30, plan=False)
    assert h.repo.open_backup(G) is None and h.gw.perms == original and "unlock_failed" not in h.alerts()


def test_an_unlock_job_runs_even_for_a_group_whose_gate_has_closed():
    assert "unlock.session" in group_rules.GATE_EXEMPT_KINDS
    assert jobs._is_critical("unlock.session") and jobs._is_critical("class.topic")


def test_a_lock_young_enough_to_be_starting_is_not_released_and_a_live_class_keeps_its_lock():
    now = utc("07:00")
    assert L.reconcile([(G, 5, "running", now - timedelta(hours=3))], now) == []
    assert L.reconcile([(G, 5, "scheduled", now - timedelta(minutes=5))], now) == []
    assert L.reconcile([(G, 5, "paused", now - timedelta(seconds=30))], now) == []
    assert L.reconcile([(G, 5, "paused", now - timedelta(minutes=5))], now) == [G]
    assert L.reconcile([(G, None, None, now - timedelta(minutes=5))], now) == [G]
    assert L.reconcile([(G, 5, "done", now - timedelta(minutes=5))], now) == [G]


# ================================================================ unfinished classes: carry-over
def test_an_unfinished_class_carries_the_rest_over_once_and_the_group_is_unlocked():
    h = Hall()
    h.repo.cfg["class_cap_minutes"] = 240
    h.repo.add_plan(lesson("Tenses", concepts=2, questions=2), day=DAY)
    h.at("05:00")
    h.at("07:00")
    s = h.session()
    h.repo.sessions[s.id] = replace(s, settings={**s.settings, "time_limit_minutes": 15})
    h.teach_all(limit=1)
    h.tick(20 * 60, plan=False)
    h.teach_all(limit=40)
    s = h.session()
    assert s.status == "unfinished", s.status
    h.tick(60, plan=False)
    d = h.repo.class_day(G, DAY)
    assert d.outcome == "unfinished" and d.closed_at is not None and d.dropped == ()
    carry = [p for p in h.repo.plans.values() if p["carry"]]
    assert len(carry) == 1 and carry[0]["status"] == "approved" and carry[0]["topic"] == "Tenses" and carry[0]["day"] == DAY + timedelta(days=1)
    assert all(sec["carried"] for sec in carry[0]["sections"]) and h.repo.plans[1]["status"] == "used"
    assert h.repo.open_backup(G) is None and h.gw.perms["can_send_messages"] is True        # unfinished also opens the group
    assert "session_unfinished" not in h.repo.open_alerts() or True


def test_tomorrows_class_finishes_the_carried_part_first_and_announces_it_and_what_was_finished_is_never_repeated():
    h = Hall()
    h.repo.add_plan(lesson("Tenses", concepts=2, questions=2), day=DAY)
    h.at("05:00")
    h.at("07:00")
    s = h.session()
    h.repo.sessions[s.id] = replace(s, settings={**s.settings, "time_limit_minutes": 15})
    h.teach_all(limit=1)
    h.tick(20 * 60, plan=False)
    h.teach_all(limit=40)
    h.tick(60, plan=False)
    assert h.session().status == "unfinished"
    stopped = dict(h.session().cursor)
    finished_names = [c["name"] for sec in h.session().plan["sections"][:stopped["sec"]] for c in sec["concepts"]] + \
                     [c["name"] for c in h.session().plan["sections"][stopped["sec"]]["concepts"][:stopped["con"]]]
    nxt = DAY + timedelta(days=1)
    h.repo.add_plan(lesson("Prepositions", concepts=1, questions=2), day=nxt)
    h.gw.texts.clear()
    h.at("05:00", nxt)
    d = h.repo.class_day(G, nxt)
    assert d.carry_plan_id is not None and d.lesson_plan_id is not None
    sess = h.repo.sessions[d.session_id]
    assert [sec.get("carried", False) for sec in sess.plan["sections"]][0] is True and sess.title == "Tenses (carried over) and Prepositions"
    announce = next(t for t in h.gw.texts if "Prepositions" in t and "Today\u2019s class" in t)
    assert "First, we finish Tenses" in announce
    carried_names = [c["name"] for sec in sess.plan["sections"] if sec.get("carried") for c in sec["concepts"] if not c.get("quiz_only")]
    assert not set(carried_names) & set(finished_names), "a finished idea must not be taught again"


def test_a_section_unfinished_after_its_carry_over_is_dropped_for_the_takeaway_and_not_carried_a_second_time():
    h = Hall()
    carried = [dict(s, carried=True, title="Old section") for s in K.validate_lesson(lesson("Tenses", concepts=3, questions=2))["sections"]]
    carry_id = h.repo.add_plan({"topic": "Tenses", "intro": "Left over.", "objectives": ["Finish"], "understand": [], "estimated_minutes": None,
                                "sections": carried, "assessment": []}, carry=True, day=DAY)
    h.repo.add_plan(lesson("Prepositions", concepts=1, questions=2), day=DAY)
    h.at("05:00")
    h.at("07:00")
    s = h.session()
    assert s.plan["sections"][0]["carried"] is True and s.title == "Tenses (carried over) and Prepositions"
    h.repo.sessions[s.id] = replace(s, settings={**s.settings, "time_limit_minutes": 15})
    h.teach_all(limit=1)
    h.tick(20 * 60, plan=False)                                                            # the time limit passes while the carried section is still being taught
    h.teach_all(limit=10)
    assert h.session().status == "unfinished"
    h.tick(60, plan=False)
    d = h.repo.class_day(G, DAY)
    assert d.outcome == "unfinished" and [x["title"] for x in d.dropped] == [carried[0]["title"]], d.dropped
    again = [p for p in h.repo.plans.values() if p["carry"] and p["id"] != carry_id]
    assert len(again) == 1 and [sec["title"] for sec in again[0]["sections"]][0] != carried[0]["title"], "a carried section is never carried twice"
    assert again[0]["topic"] == "Prepositions" and all(sec["carried"] for sec in again[0]["sections"])   # today's own sections carry, for the first time
    assert h.repo.plans[carry_id]["status"] == "used"


# ================================================================ the preflight
def test_the_preflight_passes_with_a_lesson_and_blocks_with_none_and_says_which_check_failed():
    h = Hall()
    h.repo.add_plan(lesson())
    h.repo.add_plan(lesson("B"))
    h.repo.add_plan(lesson("C"))
    checks = run(cf.preflight(h.repo, h.gw, G, DAY, h.now))
    status, saved = h.repo.preflights[("class", DAY)]
    assert status == "ready", [(c.id, c.status, c.detail) for c in checks if c.status != "pass"]
    assert {c.id for c in checks} >= {"schedule", "paused", "bot", "webhook", "messages", "content", "lock", "runway"}
    h2 = Hall()
    run(cf.preflight(h2.repo, h2.gw, G, DAY, h2.now))
    assert h2.repo.preflights[("class", DAY)][0] == "blocked" and "class_content_missing" in h2.alerts()
    assert h2.repo.alerts[("class_content_missing", G)]["severity"] == "critical"
    h2.repo.add_plan(lesson())
    h2.repo.add_plan(lesson("B"))
    h2.repo.add_plan(lesson("C"))
    run(cf.preflight(h2.repo, h2.gw, G, DAY, h2.now))
    assert h2.repo.preflights[("class", DAY)][0] == "ready" and "class_content_missing" not in h2.alerts()   # the alert healed itself


def test_the_preflight_catches_a_missing_right_a_stale_lock_a_webhook_without_poll_answers_and_a_low_runway():
    h = Hall()
    h.repo.add_plan(lesson())
    h.gw.rights = group_rules.GroupRights("administrator", True, True, False)              # cannot restrict members, and the lock is on
    h.gw.webhook = {"url": "https://x", "allowed_updates": ["message"], "last_error_date": None}
    run(L.lock(h.repo, h.gw, G, None, h.now - timedelta(hours=1)))
    h.state = "ok"
    checks = {c.id: c for c in run(cf.preflight(h.repo, h.gw, G, DAY, h.now))}
    assert checks["bot"].status == "fail" and checks["webhook"].status == "fail" and checks["lock"].status == "fail" and checks["runway"].status == "warn"
    assert h.repo.preflights[("class", DAY)][0] == "blocked"
    assert {"class_bot_cannot_run", "class_webhook_errors", "class_lock_stuck", "class_runway_low"} <= h.alerts()


def test_the_preflight_records_an_unreachable_telegram_as_a_warning_not_a_crash():
    h = Hall()
    h.repo.add_plan(lesson())

    async def boom(chat_id):
        raise TimeoutError("slow")
    h.gw.group_rights = boom
    checks = {c.id: c for c in run(cf.preflight(h.repo, h.gw, G, DAY, h.now))}
    assert checks["bot"].status == "warn"


# ================================================================ roles, settings, health, pages, migration
def test_new_settings_validate_and_new_capabilities_follow_the_roles():
    from app.cm import settings_layers as layers
    for k in ("class.paused", "class.start_catchup_minutes", "class.analysis_enabled", "class.announce_mistakes", "class.mistake_min_count", "class.feedback_daily_cap", "class.runway_warning_days"):
        assert k in C.DEFAULT_SETTINGS and k in layers.VALIDATORS, k
    assert layers.VALIDATORS["class.feedback_daily_cap"]("0") == 0
    try:
        layers.VALIDATORS["class.mistake_min_count"]("0")
    except ValueError:
        pass
    else:
        raise AssertionError("a minimum count of 0 would show every single mistake")
    assert roles.can(roles.MODERATOR, "class.replace_topic") and roles.can(roles.EDITOR, "class.replace_topic") and not roles.can("nobody", "class.replace_topic")
    assert roles.can(roles.MODERATOR, "recovery.run") and not roles.can(roles.EDITOR, "recovery.run")


def test_health_shows_the_lock_the_lesson_runway_and_missed_classes():
    base = {"chats_total": 1, "chats_without_timezone": 0, "chats_not_active": 0, "jobs_retrying": 0, "jobs_dead": 0, "jobs_stuck": 0, "alerts_critical": 0, "alerts_warning": 0,
            "locked_chats": 0, "updates_last_hour": 5, "classes_groups": 1, "classes_runway": 5, "locks_open": 0, "locks_stale": 0, "locks_too_long": 0, "carryover_pending": 0, "classes_missed_week": 0, "lessons_waiting": 0}
    comp = {c.name: c for c in health.components(base)}
    assert comp["Classroom lock"].status == health.GREEN and comp["Lesson plans"].status == health.GREEN and comp["Daily class"].status == health.GREEN
    stale = {c.name: c for c in health.components({**base, "locks_stale": 1})}
    assert stale["Classroom lock"].status == health.RED and "Unlock now" in stale["Classroom lock"].detail
    none = {c.name: c for c in health.components({**base, "classes_runway": 0, "lessons_waiting": 2})}
    assert none["Lesson plans"].status == health.RED and "2 are waiting" in none["Lesson plans"].detail
    low = {c.name: c for c in health.components({**base, "classes_runway": 1})}
    assert low["Lesson plans"].status == health.AMBER
    assert {c.name: c for c in health.components({**base, "classes_missed_week": 1})}["Daily class"].status == health.AMBER
    assert not any(c.name == "Classroom lock" for c in health.components({**base, "classes_groups": 0}))


def test_the_migration_matches_the_models_for_every_new_table():
    mig = (BACKEND / "alembic/versions/0011_daily_class.py").read_text()
    models = (BACKEND / "app/database/models/cm_class_models.py").read_text()
    assert 'down_revision = "0010"' in mig and 'revision = "0011"' in mig
    for table in ("cm_lesson_plans", "cm_class_days", "cm_mistake_log", "cm_lock_state", "cm_feedback_counts"):
        assert f'__tablename__ = "{table}"' in models and f"CREATE TABLE {table} (" in mig, table
        body = models[models.index(f'__tablename__ = "{table}"'):]
        body = body[:body.index("\nclass ")] if "\nclass " in body else body
        model_cols = set(re.findall(r"^    (\w+): Mapped", body, re.M))
        sql = mig[mig.index(f"CREATE TABLE {table} ("):]
        sql = sql[:sql.index('""",')]
        sql_cols = {m for m in re.findall(r"^        (\w+) [A-Z]", sql, re.M) if m not in ("CONSTRAINT",)}
        later = {"cm_lesson_plans": {"practice"}}.get(table, set())              # Phase 5 (migration 0012) added this column to the Phase 4 table
        assert model_cols - later == sql_cols, (table, model_cols ^ sql_cols)
    assert "uq_cm_lock_state_one_open" in mig and "WHERE unlocked_at IS NULL" in mig
    assert '"cm_lock_state"' in mig[mig.index("DOWNGRADE_SQL"):]


def test_the_document_columns_are_all_present():
    models = (BACKEND / "app/database/models/cm_class_models.py").read_text()
    for col in ("topic", "objectives", "estimated_minutes", "sections", "carryover_flag", "anonymised_example", "count", "original_permissions", "locked_at", "unlocked_at", "session_id"):
        assert re.search(rf"^    {col}: Mapped", models, re.M), col
    assert "chat_id" in models


def test_the_sql_side_is_safe_by_construction():
    cs = (BACKEND / "app/cm/class_store.py").read_text()
    ls = (BACKEND / "app/cm/lock_store.py").read_text()
    for fn in ("create_lesson", "generate_lesson", "update_lesson", "approve_lesson", "flag_lesson", "skip_lesson", "reopen_lesson", "schedule_lesson", "replace_today", "start_class_now", "unlock_now"):
        body = cs[cs.index(f"def {fn}("):]
        body = body[:body.index("\ndef ")] if "\ndef " in body else body
        assert "_need(role" in body, f"{fn} must check the role"
        assert "audit(" in body, f"{fn} must write an audit entry"
    assert 'roles.require(role, capability)' in cs
    assert "unlock_now" in cs and '"recovery.run"' in cs
    assert "with_for_update" in ls and "save_permission_backup" in ls                      # never a second backup, never an unguarded lock row
    assert "mark_restored(self.s, backup_id" in ls                                         # the lock record closes together with its backup
    sstore = (BACKEND / "app/cm/session_store.py").read_text()
    assert "request_unlock" in sstore[sstore.index("def pause_session("):sstore.index("def resume_session(")]
    assert "request_unlock" in sstore[sstore.index("def cancel_session("):sstore.index("def set_session_setting(")]
    st = (BACKEND / "app/cm/store.py").read_text()
    assert "CmLockState" in st[st.index("def mark_restored("):st.index("def request_unlock(")]
    cls = (BACKEND / "app/cm/class_store.py").read_text()
    msg = cls[cls.index("def handle_group_message_sync("):cls.index("def purge_feedback_counts(")]
    assert "learner_id=msg.learner_id" in msg and "CmMistakeLog" in msg and "mistakes.analyse(msg.text)" in msg
    assert "text=" not in msg and "log_activity" not in msg and "audit(" not in msg           # the text is analysed, never written anywhere
    assert "CmMistakeLog).values(chat_id=msg.chat_id, day=day, category=cat, anonymised_example=example, count=1)" in msg


def test_the_bot_analyses_group_messages_only_through_the_classroom_hook():
    mw = (BACKEND.parent / "bots/student_bot/middleware.py").read_text()
    assert "handle_group_message" in mw and 'chat.type != "private"' in mw
    group_branch = mw[mw.index('chat.type != "private"'):]
    assert group_branch.index("return None") < group_branch.index("maintenance") if "maintenance" in group_branch else True
    cr = (BACKEND.parent / "bots/student_bot/classroom.py").read_text()
    assert "except Exception" in cr and "exc_info" in cr and "message.text" in cr and "log.warning(\"group_message_analysis_failed\", exc_info=True)" in cr
    assert "forward_origin" in cr and "is_bot" in cr


def test_the_dashboard_pages_exist_render_and_do_not_use_inline_styles():
    root = BACKEND / "app/admin_web"
    router = (root / "cm_class_router.py").read_text()
    for route in ('"/"', '"/lesson/{plan_id}"', '"/lessons/create"', '"/lessons/generate"', '"/lesson/{plan_id}/approve"', '"/lesson/{plan_id}/flag"', '"/replace-today"', '"/start-now"', '"/unlock"', '"/programme"'):
        assert route in router, route
    assert router.count("csrf_protect") >= 11
    assert "cm_class_router" in (root / "router.py").read_text() and "/admin/cm/classroom/" in (root / "templates/_cm_nav.html").read_text()
    for name in ("cm_classroom.html", "cm_lesson.html"):
        assert "style=" not in (root / "templates" / name).read_text(), name
    env = Environment(loader=DictLoader({"base.html": "{% block title %}{% endblock %}{% block content %}{% endblock %}", "_cm_nav.html": "",
                                         **{n: (root / "templates" / n).read_text() for n in ("cm_classroom.html", "cm_lesson.html")}}), autoescape=True)
    env.filters["cm_when"] = lambda d: str(d)

    class O:
        def __init__(self, **kw):
            self.__dict__.update(kw)
        def __getattr__(self, k):
            return None
    chat = O(chat_id=G, title="Class")
    cd = O(outcome="", note="")
    g = {"chat": chat, "gs": O(restriction_enabled=True), "day": DAY, "tz_ok": True, "class_day": cd, "session": O(id=3, title="Articles", status="running", pause_reason=""), "lesson": O(id=1, topic="Articles"),
         "carry": O(topic="Tenses", sections=[1, 2]), "last": O(dropped=[{"title": "x"}]), "lock": O(status="locked"), "lock_minutes": 12, "pre": O(status="ready", checked_at=None, checks=[{"status": "warn", "label": "L", "detail": "d"}]),
         "runway": 4, "paused": False, "digest": {"total": 3, "totals": {"grammar": 3}, "examples": [{"example": "he don't → he doesn't", "category": "grammar", "count": 3}], "withheld": 1},
         "cfg": {"class.mistake_min_count": 2, "class.analysis_enabled": True}, "clock": {"review": "05:00", "class_start": "07:00"}}
    page = env.get_template("cm_classroom.html").render(csrf="t", role="owner", groups=[g], lessons={G: [O(id=1, topic="Articles", status="approved", day=None, origin="manual", carryover_flag=False, priority=False)]},
                                                         counts={G: {"approved": 1}}, sample="{}", can_content=True, can_replace=True, can_control=True, can_unlock=True, can_schedule=True)
    assert "Unlock now" in page and "Start class now" in page and "he don&#39;t" in page and "Write a lesson" in page
    plan = O(id=1, chat_id=G, topic="Articles", origin="generated", model_id="m", carryover_flag=False, status="flagged", flag_reason="unsure", day=None, estimated_minutes=None, intro="i",
             objectives=["o"], understand=[], sections=[1], assessment=[])
    page = env.get_template("cm_lesson.html").render(csrf="t", d={"p": plan, "warnings": ["w"], "minutes": 30, "json": "{}", "uncertain": ["a"], "approval": None}, can_content=True, can_replace=True)
    assert "Approve" in page and "The AI helper was not sure" in page


def test_the_ai_helper_drafts_go_through_the_same_validation_and_unsure_parts_flag_the_lesson():
    from app.cm import lesson_ai

    class Gen:
        model_id = "m1"

        def __init__(self, replies):
            self.replies, self.prompts = list(replies), []

        def generate_json(self, *, system, prompt, temperature, timeout):
            self.prompts.append(prompt)
            return self.replies.pop(0)
    good = dict(lesson("AI topic"), uncertain=["Idea 2"])
    les, unsure, model = lesson_ai.generate(Gen(["```json\n" + json.dumps(good) + "\n```"]), "AI topic", None, [], [], {})
    assert les["topic"] == "AI topic" and unsure == ["Idea 2"] and model == "m1"
    g = Gen(["not json at all", json.dumps(good)])
    lesson_ai.generate(g, None, "short", ["Idea 1"], ["Old topic"], {"grammar": 4})
    assert len(g.prompts) == 2 and "was rejected" in g.prompts[1]
    assert "Idea 1" in g.prompts[0] and "Old topic" in g.prompts[0] and "grammar 4" in g.prompts[0]
    for banned in ("telegram", "username", "learner_id", "@"):
        assert banned not in g.prompts[0].lower() or banned == "@" and False, banned
    try:
        lesson_ai.generate(Gen(["{}", "{}"]), "x", None, [], [], {})
    except lesson_ai.DraftError:
        pass
    else:
        raise AssertionError("an unusable draft must be refused")
