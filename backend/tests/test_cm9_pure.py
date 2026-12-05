"""Phase 9 tests: pacing of sends across chats, deferral in the job engine. Stdlib only.
Run: python tests/_mini_runner.py tests.test_cm9_pure   (from backend/, PYTHONPATH=.:..)

The failure drills (a process killed at every step of a class, a lock and an examination) are in tests/test_cm9_drills_pure.py; the Health Centre
rules (alerts for every failure type, the upcoming schedule, the audit, the launch checklist) are in tests/test_cm9_health_pure.py.
Everything runs through the REAL job engine, the REAL flows and the REAL pacer against an in-memory repository and a fake Telegram."""
import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from app.cm import constants as C
from app.cm import jobs, pacing
from app.cm.jobs import Job
from app.cm.send_errors import SendDeferred, classify, retry_after_of
from app.core.kv import InMemoryKV
from tests.test_cm0_pure import Alerts, MemJobStore

UTC = timezone.utc
NOW = datetime(2026, 11, 28, 7, 0, tzinfo=UTC)
GROUP, GROUP2, LEARNER = -1003974566041, -1003851239703, 555001


def run(c):
    return asyncio.run(c)


class TelegramRetryAfter(Exception):                      # the name is what the code recognises, like aiogram's class
    def __init__(self, retry_after):
        super().__init__(f"Flood control: retry after {retry_after}")
        self.retry_after = retry_after


class TelegramForbiddenError(Exception):
    pass


class TelegramNetworkError(Exception):
    pass


class Clock:
    """A clock that only moves when somebody sleeps, so the tests take no real time."""
    def __init__(self, t=1_700_000_040.0):                # a multiple of 60: the start of a minute
        self.t = t

    def __call__(self):
        return self.t

    async def sleep(self, seconds):
        self.t += seconds


class Wire:
    """A fake Telegram that records when (on the fake clock) each message left."""
    def __init__(self, clock):
        self.clock, self.log, self.fail = clock, [], {}

    async def send_text(self, chat_id, text):
        if self.fail.get(chat_id):
            raise self.fail[chat_id]
        self.log.append((self.clock.t, chat_id))
        return len(self.log)

    async def group_rights(self, chat_id):
        return "rights"

    async def webhook_info(self):
        return {"url": "https://x"}


def make(clock=None, kv=None, **kw):
    clock = clock or Clock()
    kv = kv or InMemoryKV(clock=clock)
    pacer = pacing.Pacer(kv, clock=clock, sleep=clock.sleep, **kw)
    wire = Wire(clock)
    return clock, kv, pacer, wire, pacing.PacedGateway(wire, pacer)


# ================================================================ reading errors
def test_errors_are_read_the_same_way_everywhere():
    assert classify(TelegramRetryAfter(7)) == "retry_after" and retry_after_of(TelegramRetryAfter(7)) == 7.0
    assert classify(SendDeferred(12.5, "busy")) == "retry_after" and retry_after_of(SendDeferred(12.5, "busy")) == 12.5
    assert classify(TelegramForbiddenError("blocked")) == "rejected" and retry_after_of(TelegramForbiddenError("x")) is None
    assert classify(TelegramNetworkError("timeout")) == "ambiguous"
    from app.cm.channel_flow import classify as old_place
    assert old_place is classify                                     # every flow imports it from channel_flow, and still gets the same function


def test_a_retry_after_hidden_inside_another_error_is_still_found():
    try:
        try:
            raise TelegramRetryAfter(9)
        except TelegramRetryAfter as inner:
            raise RuntimeError("send failed") from inner
    except RuntimeError as outer:
        assert classify(outer) == "retry_after" and retry_after_of(outer) == 9.0


# ================================================================ spacing
def test_a_burst_to_one_chat_leaves_one_message_a_second():
    clock, kv, pacer, wire, gw = make()
    for i in range(6):
        run(gw.send_text(GROUP, f"m{i}"))
    seconds = [int(t) for t, _ in wire.log]
    assert len(set(seconds)) == 6 and seconds == sorted(seconds)    # never two in the same second
    assert clock.t - 1_700_000_040.0 < 8


def test_two_chats_do_not_wait_for_each_other_but_the_whole_bot_stays_under_its_limit():
    clock, kv, pacer, wire, gw = make(global_per_second=25)
    for chat in range(1, 61):                                        # 60 private chats at the same instant
        run(gw.send_text(chat, "result"))
    per_second: dict[int, int] = {}
    for t, _ in wire.log:
        per_second[int(t)] = per_second.get(int(t), 0) + 1
    assert max(per_second.values()) <= 25 and len(wire.log) == 60
    first = [(t, c) for t, c in wire.log][:25]
    assert len({int(t) for t, _ in first}) == 1                      # different chats really did go out together


def test_a_group_gets_at_most_eighteen_a_minute_and_the_nineteenth_is_deferred_not_waited_for():
    clock, kv, pacer, wire, gw = make()
    start = clock.t
    for i in range(18):
        run(gw.send_text(GROUP, f"m{i}"))
    assert clock.t - start < 60                                       # all eighteen fit in the minute
    err = None
    try:
        run(gw.send_text(GROUP, "m19"))
    except SendDeferred as exc:
        err = exc
    assert err is not None and 20 < err.retry_after <= 60 and classify(err) == "retry_after"
    assert len(wire.log) == 18                                        # the nineteenth never left
    run(gw.send_text(LEARNER, "private result"))                      # a learner's private chat has no per-minute limit
    run(gw.send_text(GROUP2, "channel post"))                         # and another group has its own
    clock.t += err.retry_after + 1
    run(gw.send_text(GROUP, "m19 again"))                             # next minute: it goes
    assert len(wire.log) == 21


def test_a_429_from_telegram_stops_every_process_sending_to_that_chat_until_it_is_over():
    clock, kv, pacer, wire, gw = make()
    wire.fail[GROUP] = TelegramRetryAfter(30)
    try:
        run(gw.send_text(GROUP, "boom"))
        raise AssertionError("the 429 must reach the flow")
    except TelegramRetryAfter as exc:
        assert classify(exc) == "retry_after"                         # the flows see exactly what they always saw
    wire.fail.clear()
    other = pacing.PacedGateway(wire, pacing.Pacer(kv, clock=clock, sleep=clock.sleep))     # a second worker on the same shared store
    try:
        run(other.send_text(GROUP, "again"))
        raise AssertionError("must be deferred")
    except SendDeferred as exc:
        assert 25 < exc.retry_after <= 31
    run(other.send_text(GROUP2, "another chat is not affected"))
    clock.t += 31
    run(other.send_text(GROUP, "after the wait"))
    assert [c for _, c in wire.log] == [GROUP2, GROUP]


def test_a_short_429_is_waited_out_inside_the_send():
    clock, kv, pacer, wire, gw = make()
    wire.fail[GROUP] = TelegramRetryAfter(3)
    try:
        run(gw.send_text(GROUP, "boom"))
    except TelegramRetryAfter:
        pass
    wire.fail.clear()
    before = clock.t
    run(gw.send_text(GROUP, "later"))
    assert 2.9 < clock.t - before < 8 and len(wire.log) == 1


def test_the_numbers_are_counted_by_the_hour_and_read_back():
    clock, kv, pacer, wire, gw = make()
    for i in range(3):
        run(gw.send_text(GROUP, "ok"))
    wire.fail[GROUP2] = TelegramForbiddenError("kicked")
    wire.fail[LEARNER] = TelegramNetworkError("timeout")
    for chat in (GROUP2, LEARNER):
        try:
            run(gw.send_text(chat, "x"))
        except Exception:  # noqa: BLE001
            pass
    wire.fail[GROUP2] = TelegramRetryAfter(2)
    try:
        run(gw.send_text(GROUP2, "x"))
    except TelegramRetryAfter:
        pass
    stats = run(pacing.read_stats(kv, clock.t))
    assert stats["sent"] == 3 and stats["rejected"] == 1 and stats["ambiguous"] == 1 and stats["rate_limited"] == 1
    assert stats["waited"] >= 2                                       # the second and third message to the group had to wait their second
    assert run(pacing.read_stats(kv, clock.t + 7200))["sent"] == 0    # two hours later the last hour is empty
    assert run(pacing.read_stats(kv, clock.t + 7200, hours=3))["sent"] == 3


def test_other_calls_pass_straight_through_and_a_missing_method_is_still_missing():
    clock, kv, pacer, wire, gw = make()
    assert run(gw.group_rights(GROUP)) == "rights" and run(gw.webhook_info())["url"]
    assert not hasattr(gw, "no_such_method")
    assert run(pacing.read_stats(kv, clock.t))["sent"] == 0           # a rights check is not a message


def test_when_the_shared_store_is_down_sending_goes_on_and_the_pacer_says_it_is_degraded():
    class DeadKV:
        async def get(self, *a, **k):
            raise ConnectionError("redis is down")
        set = delete = incr = delete_if_equals = get

    clock = Clock()
    kv = pacing.ResilientKV(DeadKV(), InMemoryKV(clock=clock))
    pacer = pacing.Pacer(kv, clock=clock, sleep=clock.sleep)
    wire = Wire(clock)
    gw = pacing.PacedGateway(wire, pacer)
    assert not pacer.degraded
    for i in range(3):
        run(gw.send_text(GROUP, "m"))
    assert pacer.degraded and len(wire.log) == 3 and len({int(t) for t, _ in wire.log}) == 3     # still spaced, inside this process


# ================================================================ the job engine
async def _busy(job):
    raise SendDeferred(10, "spacing the sends of every chat")


def _job_store():
    store = MemJobStore()
    store.enqueue("-1:2026-11-28:class.topic", "class.topic", {}, GROUP, NOW)
    return store


def test_a_deferred_job_goes_back_in_the_queue_for_that_long_without_using_up_an_attempt():
    store, alerts = _job_store(), Alerts()
    for _ in range(10):                                               # ten busy minutes in a row
        counts = run(jobs.run_due(store, alerts, store.jobs["-1:2026-11-28:class.topic"].run_at, handlers={"class.topic": _busy}))
        assert counts.get("deferred") == 1 and counts.get("dead", 0) == 0
        j = store.jobs["-1:2026-11-28:class.topic"]
        assert j.status == "retry" and j.attempts == 0 and "send rate limit" in j.last_error
    assert j.deferrals == 10 and j.run_at > NOW + timedelta(seconds=100) and not alerts.items and not store.dead


def test_a_deferred_job_runs_again_when_its_wait_is_over_and_finishes_normally():
    store, alerts, ran = _job_store(), Alerts(), []

    async def once_busy(job):
        if not ran:
            ran.append("busy")
            raise TelegramRetryAfter(5)
        ran.append("ok")

    key = "-1:2026-11-28:class.topic"
    run(jobs.run_due(store, alerts, NOW, handlers={"class.topic": once_busy}))
    assert store.jobs[key].status == "retry" and store.jobs[key].run_at == NOW + timedelta(seconds=6)
    assert run(jobs.run_due(store, alerts, NOW + timedelta(seconds=5), handlers={"class.topic": once_busy})) == {"done": 0, "retry": 0, "dead": 0}   # not yet
    run(jobs.run_due(store, alerts, NOW + timedelta(seconds=7), handlers={"class.topic": once_busy}))
    assert store.jobs[key].status == "done" and ran == ["busy", "ok"]


def test_a_job_that_is_held_back_forever_finally_fails_the_normal_way():
    store, alerts = _job_store(), Alerts()
    key, now = "-1:2026-11-28:class.topic", NOW
    for _ in range(C.MAX_DEFERRALS):
        run(jobs.run_due(store, alerts, now, handlers={"class.topic": _busy}))
        now = store.jobs[key].run_at
    assert store.jobs[key].deferrals == C.MAX_DEFERRALS and store.jobs[key].status == "retry"
    for _ in range(C.MAX_RETRIES + 1):                                # now the real retry rule applies: first run plus three retries
        run(jobs.run_due(store, alerts, now, handlers={"class.topic": _busy}))
        now = store.jobs[key].run_at
    assert store.jobs[key].status == "dead" and store.dead and any(a[1] == "job_dead" for a in alerts.items)


def test_a_real_failure_is_not_mistaken_for_a_busy_minute():
    store, alerts = _job_store(), Alerts()

    async def broken(job):
        raise RuntimeError("the lesson has no questions")

    run(jobs.run_due(store, alerts, NOW, handlers={"class.topic": broken}))
    j = store.jobs["-1:2026-11-28:class.topic"]
    assert j.status == "retry" and j.attempts == 1 and j.deferrals == 0


# ================================================================ a whole class through the pacer
def test_a_whole_class_goes_out_through_the_pacer_with_no_chat_sent_to_twice_in_a_second_and_nothing_lost():
    from tests.test_cm4_pure import DAY, Hall, K, lesson
    from tests.test_cm4_pure import Gw4

    class TimedGw(Gw4):
        def __init__(self, stamp):
            super().__init__()
            self.stamp, self.timeline = stamp, []

        async def send_text(self, chat_id, text):
            self.timeline.append((int(self.stamp()), chat_id))
            return await super().send_text(chat_id, text)

        async def send_group_poll(self, chat_id, *a, **k):
            self.timeline.append((int(self.stamp()), chat_id))
            return await super().send_group_poll(chat_id, *a, **k)

    h = Hall()
    raw = TimedGw(lambda: h.now.timestamp())

    async def sleeper(seconds):                                       # waiting moves the class's own clock, so the group's minute really passes
        h.now += timedelta(seconds=seconds)

    kv = InMemoryKV(clock=lambda: h.now.timestamp())
    h.gw = pacing.PacedGateway(raw, pacing.Pacer(kv, clock=lambda: h.now.timestamp(), sleep=sleeper))
    h.repo.add_plan(lesson("Articles", concepts=2, questions=2), day=DAY)
    original = dict(raw.perms)
    h.at("05:00")
    h.at("06:45")
    h.at("07:00")
    h.teach_all(ok=5, bad=1)
    h.tick(60, plan=False)
    assert h.session().status == "done" and raw.perms == original and h.repo.open_backup(K.G if hasattr(K, "G") else -1003974566041) is None
    seconds = [(s, c) for s, c in raw.timeline]
    assert len(seconds) == len(set(seconds)), "two messages left the same chat in the same second"
    assert len(raw.texts) >= 6 and "The class is over." in "\n".join(raw.texts)
    assert not [a for a in h.alerts() if a in ("job_dead", "class_missed")]
