"""Phase 9 failure drills: stop the server mid-class, mid-lock and mid-exam, at EVERY call to Telegram, and confirm the recovery. Stdlib only.
Run: python tests/_mini_runner.py tests.test_cm9_drills_pure   (from backend/, PYTHONPATH=.:..)   See tests/drills.py for how a drill works.

'Done when': no group is left locked and no content repeats after any drill."""
import asyncio
from collections import Counter
from dataclasses import replace
from datetime import timedelta

from app.cm import jobs, outage
from tests import drills as D
from tests import test_cm7_pure as T7
from tests.test_cm4_pure import DAY, Hall, G, lesson


def run(c):
    return asyncio.run(c)


# ------------------------------------------------------------------ the in-memory heartbeat the test sweep needs (the SQL has the same contract)
def _beat(self, name, now):
    prev = getattr(self, "beats", {}).get(name)
    self.__dict__.setdefault("beats", {})[name] = now
    return prev


def _extend_open(self, seconds, since, now):
    n, d = 0, timedelta(seconds=seconds)
    for aid, a in list(self.attempts_.items()):
        if a.status == "in_progress" and a.deadline_at > since:
            self.attempts_[aid] = replace(a, deadline_at=a.deadline_at + d)
            n += 1
    for tid, t in list(self.tests.items()):
        if t.status == "open" and t.window_closes_at > since:
            self.tests[tid] = replace(t, window_closes_at=t.window_closes_at + d)
            n += 1
    return n


class TestMemOutage(T7.TestMem):
    beat, extend_open = _beat, _extend_open


class ExamRoom(T7.Room):
    """The Phase 7 room with a repository that keeps the sweep's heartbeat (the SQL repository does the same)."""
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        new = TestMemOutage()
        new.cfg, new.srcs = self.repo.cfg, self.repo.srcs
        self.repo = new


def walk(r, to, step=60):
    """Time passes the way it does: a tick every minute (planner, sweep, jobs), never a jump."""
    while r.now < to:
        r.tick(min(step, (to - r.now).total_seconds()))


# ================================================================ the class and its lock
class ClassWorld:
    def __init__(self):
        self.kill = D.Kill()
        self.h = Hall()
        self.raw = self.h.gw
        self.original = dict(self.raw.perms)
        self.h.gw = D.KillingGateway(self.raw, self.kill)
        self.h.repo.add_plan(lesson("Articles", concepts=2, questions=2), day=DAY)
        self.cancel_after_restart = False
        import types

        def closed_sending_pieces(repo):                         # the in-memory version of class_store.closed_sending_pieces
            return [(pid, sid, G, "class", p["key"]) for pid, p in repo.pieces.items() if p["status"] == "sending"
                    for sid in [next(iter(repo.sessions))] if repo.sessions[sid].status in ("done", "unfinished", "cancelled")]
        self.h.repo.closed_sending_pieces = types.MethodType(closed_sending_pieces, self.h.repo)

    repo = property(lambda s: s.h.repo)
    sink = property(lambda s: s.h.sink)


def vote_once(h):
    q = h.open_q()
    if q is not None and not any(r["question_id"] == q["id"] and r["learner_id"] == 101 for r in h.repo.responses):
        h.vote(5, 1)


def class_play(w):
    h = w.h
    h.at("05:00")
    h.at("06:45")
    h.at("07:00")
    for _ in range(60):
        if h.session().status not in ("running", "scheduled"):
            break
        vote_once(h)
        h.finish_window()
    class_settle(w)                                            # the rest of the day (closing the class, unlocking) is part of the scenario


def class_settle(w, limit=400):
    h = w.h
    if w.cancel_after_restart and h.session() is not None and h.session().status in ("scheduled", "running", "paused"):
        h.repo.set_status(h.session().id, "cancelled", h.now, "Cancelled by an admin after the restart.")
        w.cancelled = True
    for _ in range(limit):
        vote_once(h)
        h.tick(60)
        s, cd = h.session(), h.repo.class_day(G, DAY)
        if s and s.status in ("done", "unfinished", "cancelled") and cd and cd.closed_at is not None and not h.repo.unlock_job_active(G) and h.repo.open_backup(G) is None:
            h.tick(60)
            return


def class_check(w, clean, killed, where):
    h, raw, out = w.h, w.raw, []
    if raw.perms != w.original or h.repo.open_backup(G) is not None or any(x["open"] for x in h.repo.locks):
        out.append("the group is left locked")
    for d in D.duplicates(raw.texts, clean.raw.texts):
        out.append("a message went out twice: " + d)
    for d in D.duplicates([p["q"] for p in raw.polls], [p["q"] for p in clean.raw.polls]):
        out.append("a question was asked twice: " + d)
    s = h.session()
    want = "cancelled" if getattr(w, "cancelled", False) else "done"
    if s is None or s.status != want:
        out.append(f"the class ended as {s.status if s else 'never opened'}, not {want}")
    dead = [j.idempotency_key for j in h.repo.jobs.jobs.values() if j.status in ("dead", "running")]
    if dead:
        out.append(f"jobs left dead or running: {dead[:3]}")
    if any(p["status"] == "sending" for p in h.repo.pieces.values()):
        out.append("a message is left 'sending': the bot never decided whether it went out")
    if any(p["status"] == "unconfirmed" for p in h.repo.pieces.values()) and "session_message_unconfirmed" not in h.repo.open_alerts() | {k[0] for k in h.repo.alerts}:
        out.append("a message was lost without any alert")
    return out


def _now_set(w, v):
    (w.h if hasattr(w, "h") else w.r).now = v


def _now_get(w):
    return (w.h if hasattr(w, "h") else w.r).now


def test_the_class_survives_a_kill_at_every_call_to_telegram_and_never_leaves_the_group_locked_or_repeats_a_message():
    rep = D.run_drill("class", ClassWorld, class_play, class_settle, class_check, _now_set, _now_get)
    assert rep.points >= 20 and rep.killed_runs == rep.runs == 2 * rep.points, rep.summary()
    assert not rep.problems, rep.summary() + "\n" + "\n".join(rep.problems[:8])


def test_a_class_killed_while_locked_and_then_cancelled_by_an_admin_still_opens_the_group_again():
    class W(ClassWorld):
        def __init__(self):
            super().__init__()
            self.cancel_after_restart = True

    rep = D.run_drill("class cancelled", W, class_play, class_settle, class_check, _now_set, _now_get)
    assert rep.points >= 20 and not rep.problems, rep.summary() + "\n" + "\n".join(rep.problems[:8])


# ================================================================ the examination
class ExamWorld:
    def __init__(self):
        self.kill = D.Kill()
        self.r = ExamRoom()
        self.raw = self.r.gw
        self.r.gw = D.KillingGateway(self.raw, self.kill)

    repo = property(lambda s: s.r.repo)
    sink = property(lambda s: s.r.sink)


def exam_play(w):
    r = w.r
    r.opened()
    for learner in (601, 602, 603):
        r.now = max(r.now, T7.utc("10:00") + timedelta(minutes=learner - 600))
        r.take(learner, right=12 if learner != 603 else 5)
    walk(r, r.test().window_closes_at + timedelta(minutes=45))


def exam_settle(w):
    r = w.r
    walk(r, T7.utc("10:00", T7.SAT) + timedelta(hours=26))
    for _ in range(5):
        r.tick(60)


def exam_check(w, clean, killed, where):
    r, raw, out = w.r, w.raw, []
    for d in D.duplicates(raw.group_texts(), clean.raw.group_texts()):
        out.append("a group message went out twice: " + d)
    for learner in (601, 602, 603):
        for d in D.duplicates(raw.dms(learner), clean.raw.dms(learner)):
            out.append(f"learner {learner} was sent the same message twice: " + d)
    t = r.test()
    if t is None or t.status != "released":
        out.append(f"the test ended as {t.status if t else 'never created'}, not released")
    if any(a.status == "in_progress" for a in r.repo.attempts_.values()):
        out.append("an attempt is still in progress after the window")
    if any(j.status in ("dead", "running") for j in r.repo.jobs.jobs.values()):
        out.append("jobs left dead or running")
    return out


def test_the_mock_test_survives_a_kill_at_every_call_to_telegram_and_every_learner_gets_one_result():
    rep = D.run_drill("mock test", ExamWorld, exam_play, exam_settle, exam_check, _now_set, _now_get)
    assert rep.points >= 8 and rep.killed_runs == rep.runs, rep.summary()
    assert not rep.problems, rep.summary() + "\n" + "\n".join(rep.problems[:8])


# ================================================================ a server that is down while learners are answering
def test_time_lost_to_an_outage_is_given_back_so_an_answer_made_in_time_is_still_counted():
    r = ExamRoom()
    t = r.opened()
    r.now = T7.utc("10:00") + timedelta(minutes=1)
    out = r.tap(700)
    assert out.kind == "ok"
    r.tick(0)
    started_deadline = r.repo.latest_attempt(t.id, 700).deadline_at
    r.now += timedelta(minutes=25)                                # the server is down: no sweep runs, no answer is heard
    r.tick(0)                                                      # it comes back: the first sweep sees the silence
    att = r.repo.latest_attempt(t.id, 700)
    assert att.deadline_at - started_deadline >= timedelta(minutes=23) and "test_timers_extended" in {k[0] for k in r.repo.alerts}
    r.now += timedelta(minutes=6)                                  # 31 minutes after the start of a 30-minute attempt: the learner answered at minute 29, Telegram delivers it now
    q = r.repo.test_questions(t.id)[att.cursor]
    res = r.answer(700, question_id=q.id, option_index=q.options.index(q.correct) if q.options else None, text=None if q.options else q.correct)
    assert res.kind in ("saved", "finished"), res.kind


def test_a_short_gap_gives_no_credit_and_a_very_long_one_is_capped():
    from datetime import datetime, timezone
    a = datetime(2026, 11, 28, 9, 0, tzinfo=timezone.utc)
    assert outage.credit_seconds(None, a) == 0 and outage.credit_seconds(a, a + timedelta(seconds=120)) == 0
    assert outage.credit_seconds(a, a + timedelta(minutes=10)) == 540
    assert outage.credit_seconds(a, a + timedelta(days=2)) == 0 and outage.too_long(a, a + timedelta(days=2))
