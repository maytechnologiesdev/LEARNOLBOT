"""Phase 1 flow tests: planner, preflight and the staged post, run against an in-memory repo and a fake Telegram.
Stdlib only. Run: python tests/_mini_runner.py tests.test_cm1_flow_pure   (from backend/, PYTHONPATH=.:.. )

They drive the real job engine (app.cm.jobs.run_due) minute by minute, so retries, dead jobs and crash recovery behave
exactly as in production. What they cannot cover is the SQL in channel_store.SqlRepo (see test_cm1_db.py)."""
import asyncio
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

from app.cm import channel_flow as flow
from app.cm import channel_posts as posts
from app.cm import channel_rules as rules
from app.cm import constants as C
from app.cm import jobs
from app.cm.channel_flow import BotRights, ChatInfo, ItemView, PieceInfo, PostInfo
from tests.test_cm0_pure import MemJobStore
from tests.test_cm1_pure import IDIOM, WORD

UTC = timezone.utc
CH = C.CHANNEL_ID
START = datetime(2026, 11, 7, 3, 59, tzinfo=UTC)            # 04:59 in Lagos; the Word of the Day is due at 06:00 = 05:00 UTC


class Crash(BaseException):
    """A killed process: not an Exception, so the job engine cannot catch it and the job is left 'running'."""


class TgError(Exception):
    pass


class TelegramBadRequest(Exception):
    pass


class TelegramNetworkError(Exception):
    pass


class FakeGateway:
    def __init__(self):
        self.sent: list[tuple] = []
        self.rights = BotRights("ok")
        self.webhook = {"url": "https://example.org/hook", "last_error_date": None}
        self.fail: dict[int, Exception] = {}                # nth send call (1-based) -> exception raised INSTEAD of sending
        self.crash_after: int | None = None                 # nth send call -> sent, then the process dies before it is recorded
        self.calls = 0
        self._mid = 1000

    def _go(self, what):
        self.calls += 1
        if self.calls in self.fail:
            raise self.fail.pop(self.calls)
        self._mid += 1
        self.sent.append(what + (self._mid,))
        if self.crash_after == self.calls:
            raise Crash()
        return self._mid

    async def send_text(self, chat_id, text):
        return self._go(("text", text))

    async def send_audio(self, chat_id, audio, caption):
        return self._go(("audio", audio, caption)), "TG_FILE_ID_1"

    async def send_poll(self, chat_id, question, options, correct_option_id, explanation):
        return self._go(("poll", question))

    async def bot_rights(self, chat_id):
        return self.rights

    async def webhook_info(self):
        return self.webhook


class MemRepo:
    def __init__(self, tz="Africa/Lagos"):
        self.chat_row = ChatInfo(CH, "channel", "active", tz, "MAYLEARNOLS")
        self.cfg: dict = dict(C.DEFAULT_SETTINGS)
        self.items: dict[tuple, dict] = {}
        self.post_rows: dict[int, dict] = {}
        self.piece_rows: list[dict] = []
        self.jobs = MemJobStore()
        self.logs, self.audits, self.alerts, self.preflights = [], [], {}, {}
        self._item_id = 0
        self._post_id = 0
        self._piece_id = 0

    # ---- test helpers
    def add(self, kind, content, status="approved", audio=None, scheduled_for=None):
        self._item_id += 1
        from app.cm import channel_content as _cc
        from app.cm.channel_content import norm_key
        if kind == "sound":                                                  # Phase 6: a sound is labelled by its name and keyed by its IPA
            head, key = _cc.head_of("sound", content), _cc.key_of("sound", _cc.clean("sound", content))
        else:
            head = content["word"] if kind == "word" else content["idiom"]
            key = norm_key(head, kind)
        self.items[(kind, self._item_id)] = dict(id=self._item_id, kind=kind, label=head, key=key, status=status,
                                                 scheduled_for=scheduled_for, content=content, audio=audio, published_at=None)
        return self._item_id

    def item(self, kind, i):
        return self.items[(kind, i)]

    def alert_types(self, status=None):
        return sorted(t for (t, _), a in self.alerts.items() if status is None or a["status"] == status)

    def events(self):
        return [e for _, e, _ in self.logs]

    # ---- Repo
    def channels(self):
        return [self.chat_row]

    def chat(self, chat_id):
        return self.chat_row if chat_id == CH else None

    def settings(self, chat_id, now):
        return dict(self.cfg)

    def load_items(self, kind):
        return [ItemView(r["id"], kind, r["label"], r["key"], r["status"], r["scheduled_for"], r["content"], r["audio"])
                for (k, _), r in sorted(self.items.items()) if k == kind and r["status"] in ("approved", "scheduled")]

    def count_flagged(self, kind):
        return sum(1 for (k, _), r in self.items.items() if k == kind and r["status"] == "flagged")

    def load_uses(self, kind):
        out = []
        for (k, _), r in self.items.items():
            if k == kind and r["status"] == "published":
                out.append(rules.Use(r["id"], r["key"], r["scheduled_for"], "published"))
            elif k == kind and r["status"] == "scheduled" and r["scheduled_for"]:
                out.append(rules.Use(r["id"], r["key"], r["scheduled_for"], "scheduled"))
        return out

    def _info(self, pid):
        p = self.post_rows.get(pid)
        if p is None:
            return None
        pcs = [x for x in self.piece_rows if x["post_id"] == pid]
        delays = {x["part_no"]: x["delay_seconds"] for x in pcs if x["piece_no"] == 1}
        sent = len({x["part_no"] for x in pcs if x["status"] in ("sent", "unconfirmed")})
        return PostInfo(pid, p["chat_id"], p["kind"], p["content_id"], p["day"], p["mode"], p["status"], p["started_at"], p["parts_total"], sent, delays)

    def post_for(self, chat_id, kind, day):
        return next((self._info(i) for i, p in self.post_rows.items() if (p["chat_id"], p["kind"], p["day"]) == (chat_id, kind, day)), None)

    def post(self, post_id):
        return self._info(post_id)

    def create_post(self, chat_id, kind, day, now, item, plan, mode, actor):
        old = self.post_for(chat_id, kind, day)
        if old:
            if not (old.status == "failed" and old.sent_parts == 0):
                return None
            self.piece_rows = [x for x in self.piece_rows if x["post_id"] != old.id]
            del self.post_rows[old.id]
        self._post_id += 1
        pid = self._post_id
        self.post_rows[pid] = dict(chat_id=chat_id, kind=kind, content_id=item.id, day=day, mode=mode, status="running",
                                   started_at=now, parts_total=posts.parts_total(plan), actor=actor)
        for p in plan:
            self._piece_id += 1
            self.piece_rows.append(dict(id=self._piece_id, post_id=pid, part_no=p.part_no, piece_no=p.piece_no, kind=p.kind, text=p.text,
                                        payload=p.payload, delay_seconds=p.delay_seconds, status="pending", message_id=None, error=""))
        row = self.item(kind, item.id)
        row["status"], row["scheduled_for"] = "scheduled", row["scheduled_for"] or day
        return pid

    def pieces(self, post_id, part_no):
        return [PieceInfo(x["id"], x["part_no"], x["piece_no"], x["kind"], x["text"], x["payload"], x["status"])
                for x in sorted(self.piece_rows, key=lambda r: (r["part_no"], r["piece_no"])) if x["post_id"] == post_id and x["part_no"] == part_no]

    def next_part(self, post_id):
        left = [x["part_no"] for x in self.piece_rows if x["post_id"] == post_id and x["status"] in ("pending", "sending")]
        return min(left) if left else None

    def claim(self, piece_id):
        x = next(r for r in self.piece_rows if r["id"] == piece_id)
        if x["status"] != "pending":
            return False
        x["status"] = "sending"
        return True

    def mark(self, piece_id, status, *, message_id=None, error="", now=None):
        x = next(r for r in self.piece_rows if r["id"] == piece_id)
        x["status"], x["error"] = status, error
        if message_id is not None:
            x["message_id"] = message_id

    def remember_audio(self, kind, content_id, file_id):
        self.item(kind, content_id)["audio"] = file_id

    def mark_published(self, kind, content_id, day, now):
        r = self.item(kind, content_id)
        if r["status"] != "published":
            r["status"], r["published_at"], r["scheduled_for"] = "published", now, day

    def complete_post(self, post_id, now):
        self.post_rows[post_id]["status"] = "completed"

    def fail_post(self, post_id, error, now):
        self.post_rows[post_id]["status"] = "failed"
        self.post_rows[post_id]["error"] = error

    def enqueue(self, key, job_kind, payload, chat_id, run_at):
        return self.jobs.enqueue(key, job_kind, payload, chat_id, run_at)[1]

    def reschedule(self, key, run_at):
        j = self.jobs.jobs[key]
        if j.status == "pending" and j.run_at != run_at:
            self.jobs.jobs[key] = replace(j, run_at=run_at)
            return True
        return False

    def log(self, chat_id, event, detail=None):
        self.logs.append((chat_id, event, detail or {}))

    def audit(self, actor, action, target, before, after):
        self.audits.append((actor, action, target, before, after))

    def alert(self, severity, type_, chat_id, message):
        a = self.alerts.setdefault((type_, chat_id), dict(severity=severity, status="open", n=0, message=""))
        if a["status"] == "resolved":
            a.update(status="open", n=0)
        a["n"] += 1
        a["message"] = message
        if C.SEVERITIES.index(severity) > C.SEVERITIES.index(a["severity"]):
            a["severity"] = severity

    def resolve_alerts(self, types, chat_id, note):
        for t in types:
            if (t, chat_id) in self.alerts and self.alerts[(t, chat_id)]["status"] != "resolved":
                self.alerts[(t, chat_id)]["status"] = "resolved"

    def record_preflight(self, chat_id, kind, day, status, checks, now):
        self.preflights[(chat_id, kind, day)] = (status, checks)


class World:
    def __init__(self, repo=None, gw=None, start=START):
        self.repo, self.gw, self.now = repo or MemRepo(), gw or FakeGateway(), start

        @contextmanager
        def cm():
            yield self.repo

        async def nosleep(_):
            return None

        self.handlers = flow.make_handlers(cm, self.gw, lambda: self.now, nosleep)

    def sink(self, sev, typ, chat, msg):
        self.repo.alert(sev, typ, chat, msg)

    def tick(self, minutes=1, planner=True):
        for _ in range(minutes):
            self.now += timedelta(minutes=1)
            if planner:
                flow.plan(self.repo, self.now)
            asyncio.run(jobs.run_due(self.repo.jobs, self.sink, self.now, handlers=self.handlers))

    def until(self, hh_mm_utc, day=date(2026, 11, 7)):
        target = datetime.combine(day, datetime.strptime(hh_mm_utc, "%H:%M").time(), tzinfo=UTC)
        while self.now < target:
            self.tick()

    def texts(self):
        return [s for s in self.gw.sent]


# ---------------------------------------------------------------- planner
def test_planner_queues_preflight_and_start_for_today_and_tomorrow_and_is_idempotent():
    w = World()
    first = flow.plan(w.repo, w.now)
    assert first["queued"] == 12                                 # (pre + start) x (word, idiom, sound) x (today, tomorrow); the sound joined in Phase 6
    assert flow.plan(w.repo, w.now) == {"queued": 0, "retimed": 0}
    k = jobs.make_key(CH, date(2026, 11, 7), "word.start")
    assert w.repo.jobs.jobs[k].run_at == datetime(2026, 11, 7, 5, 0, tzinfo=UTC)                      # 06:00 in Lagos
    assert w.repo.jobs.jobs[jobs.make_key(CH, date(2026, 11, 7), "word.pre")].run_at == datetime(2026, 11, 7, 4, 0, tzinfo=UTC)   # 60 min before
    assert w.repo.jobs.jobs[jobs.make_key(CH, date(2026, 11, 7), "idiom.start")].run_at == datetime(2026, 11, 7, 19, 0, tzinfo=UTC)
    assert w.repo.jobs.jobs[jobs.make_key(CH, date(2026, 11, 7), "sound.start")].run_at == datetime(2026, 11, 7, 12, 0, tzinfo=UTC)   # 13:00 in Lagos (Phase 6)


def test_default_schedule_runs_when_the_admin_set_nothing_and_a_changed_time_moves_pending_jobs():
    w = World()
    flow.plan(w.repo, w.now)
    w.repo.cfg["schedule.channel.word_of_day"] = "07:30"
    assert flow.plan(w.repo, w.now)["retimed"] == 4              # today's and tomorrow's preflight and start jobs follow the new time
    assert w.repo.jobs.jobs[jobs.make_key(CH, date(2026, 11, 7), "word.start")].run_at == datetime(2026, 11, 7, 6, 30, tzinfo=UTC)


def test_no_timezone_means_no_schedule_and_an_empty_time_switches_an_activity_off():
    w = World(MemRepo(tz=None))
    assert flow.plan(w.repo, w.now) == {"queued": 0, "retimed": 0}
    w = World()
    w.repo.cfg["schedule.channel.idiom_of_day"] = None
    assert flow.plan(w.repo, w.now)["queued"] == 8 and not [k for k in w.repo.jobs.jobs if "idiom" in k]      # word and sound remain (Phase 6 added the sound)


def test_far_too_late_to_be_todays_post_is_not_queued():
    w = World(start=datetime(2026, 11, 7, 12, 0, tzinfo=UTC))   # 13:00 Lagos: the 06:00 word is 7 hours old
    flow.plan(w.repo, w.now)
    assert jobs.make_key(CH, date(2026, 11, 7), "word.start") not in w.repo.jobs.jobs
    assert jobs.make_key(CH, date(2026, 11, 8), "word.start") in w.repo.jobs.jobs


# ---------------------------------------------------------------- done-when 1: a word and an idiom publish on schedule, in staged parts
def test_word_publishes_at_six_in_six_parts_about_two_minutes_apart():
    w = World()
    wid = w.repo.add("word", WORD, audio="https://example.org/eloquent.mp3")
    w.repo.add("word", {**WORD, "word": "lucid"})
    w.until("04:59")
    assert w.gw.sent == []                                       # nothing before the time
    w.until("05:00")
    assert [s[0] for s in w.gw.sent] == ["audio"]                # part 1 goes out at once, in the same job that started the post
    w.until("05:12")
    assert [s[0] for s in w.gw.sent] == ["audio", "text", "text", "text", "text", "poll"]
    assert w.repo.item("word", wid)["status"] == "published" and w.repo.item("word", wid)["published_at"] is not None
    assert w.repo.post_rows[1]["status"] == "completed"
    texts = " ".join(s[1] for s in w.gw.sent if s[0] == "text")
    assert "Definition" in texts and "Examples" in texts and w.gw.sent[-1][1] == "Which person is eloquent?"
    # the worker runs once a minute, so parts land 1 to 3 minutes apart, 2 on average, and never closer than the gap
    due = sorted(j.run_at for k, j in w.repo.jobs.jobs.items() if k[len(str(CH)) + 12:].startswith("word.p") and k[-1].isdigit())
    assert due == [datetime(2026, 11, 7, 5, m, tzinfo=UTC) for m in (2, 4, 6, 8, 10)]
    assert w.repo.audits[0][1] == "cm.post.start" and any(a[1] == "cm.post.completed" for a in w.repo.audits)
    ev = w.repo.events()
    assert "post.started" in ev and ev.count("post.part_sent") == 5 and "post.completed" in ev        # in the activity log


def test_idiom_publishes_at_eight_in_the_evening_in_five_parts():
    w = World()
    w.repo.add("idiom", IDIOM)
    w.until("19:00")
    w.until("19:10")
    assert [s[0] for s in w.gw.sent] == ["text"] * 5
    assert w.repo.post_rows[1]["kind"] == "idiom" and w.repo.post_rows[1]["status"] == "completed"


def test_the_audio_id_telegram_returns_replaces_the_url_for_next_time():
    w = World()
    wid = w.repo.add("word", WORD, audio="https://example.org/eloquent.mp3")
    w.until("05:12")
    assert w.repo.item("word", wid)["audio"] == "TG_FILE_ID_1"


def test_a_long_part_goes_out_as_several_pieces_in_one_step():
    long = {**WORD, "examples": [f"Example number {i} with an eloquent speaker: " + "word " * 90 for i in range(1, 21)]}
    w = World()
    w.repo.add("word", long)
    w.until("05:12")
    msgs = [s[1] for s in w.gw.sent if s[0] == "text" and "Examples" in s[1] or s[0] == "text" and "(continued)" in s[1]]
    assert len(msgs) >= 3 and all(len(m) <= 4096 for m in msgs)
    assert w.repo.post_rows[1]["status"] == "completed"
    assert len([s for s in w.gw.sent if s[0] == "poll"]) == 1


# ---------------------------------------------------------------- done-when 2: a repeated word or idiom is blocked
def test_a_word_used_inside_the_repetition_period_is_blocked_and_the_next_one_goes_out():
    w = World()
    old = w.repo.add("word", WORD, status="published")
    w.repo.item("word", old).update(scheduled_for=date(2026, 10, 20), published_at=START)     # 18 days ago
    again = w.repo.add("word", {**WORD, "word": "Eloquent"})                                    # same word typed again
    other = w.repo.add("word", {**WORD, "word": "lucid"})
    w.until("05:01")
    assert w.repo.item("word", again)["status"] == "approved"                                  # blocked, still waiting
    assert w.repo.item("word", other)["status"] == "published"
    assert any(e == "post.candidate_skipped" for e in w.repo.events())
    assert w.gw.sent and "lucid" in w.gw.sent[0][1]                                            # the blocked twin was not posted


def test_the_same_word_is_allowed_again_after_the_period():
    w = World()
    old = w.repo.add("word", WORD, status="published")
    w.repo.item("word", old).update(scheduled_for=date(2026, 11, 7) - timedelta(days=180), published_at=START)
    w.repo.item("word", old)["status"] = "published"
    again = w.repo.add("word", WORD)
    w.until("05:01")
    assert w.repo.item("word", again)["status"] == "published"


def test_when_every_candidate_is_blocked_nothing_posts_and_an_alert_says_why():
    w = World()
    old = w.repo.add("idiom", IDIOM, status="published")
    w.repo.item("idiom", old).update(scheduled_for=date(2026, 11, 1), published_at=START)
    w.repo.add("idiom", IDIOM)
    w.until("19:01")
    assert w.gw.sent == [] and ("idiom_content_missing", CH) in w.repo.alerts
    assert "repetition period" in w.repo.alerts[("idiom_content_missing", CH)]["message"]


# ---------------------------------------------------------------- done-when 3: a flagged item waits for an admin and does not publish
def test_a_flagged_item_never_publishes_and_the_preflight_warns_before_the_time():
    w = World()
    f = w.repo.add("word", WORD, status="flagged")
    w.until("04:01")                                              # the preflight ran at 04:00 UTC
    status, checks = w.repo.preflights[(CH, "word", date(2026, 11, 7))]
    assert status == "blocked" and ("word_content_missing", CH) in w.repo.alerts
    assert "flagged" in w.repo.alerts[("word_content_missing", CH)]["message"]
    w.until("05:30")
    assert w.gw.sent == [] and w.repo.item("word", f)["status"] == "flagged"
    assert w.repo.alerts[("word_content_missing", CH)]["severity"] == "critical"                # the post really did not happen


def test_approving_the_item_before_the_time_heals_the_alert_and_it_posts():
    w = World()
    f = w.repo.add("word", WORD, status="flagged")
    w.until("04:01")
    assert w.repo.alerts[("word_content_missing", CH)]["status"] == "open"
    w.repo.item("word", f)["status"] = "approved"                  # the admin approves
    asyncio.run(flow.preflight(w.repo, w.gw, CH, "word", date(2026, 11, 7), w.now))             # "Check now"
    assert w.repo.alerts[("word_content_missing", CH)]["status"] == "resolved"
    w.until("05:12")
    assert w.repo.item("word", f)["status"] == "published"


# ---------------------------------------------------------------- done-when 4: pause, resume, skip, publish now
def test_pause_stops_new_posts_and_resume_lets_them_go_but_only_inside_the_catch_up_window():
    w = World()
    w.repo.add("word", WORD)
    w.repo.cfg["channel.word_of_day.paused"] = True
    w.until("05:30")
    assert w.gw.sent == [] and "post.skipped_paused" in w.repo.events()
    w.repo.cfg["channel.word_of_day.paused"] = False
    w.until("06:00")
    assert w.gw.sent == []                                         # the start job already ended; it does not come back by itself
    # the admin uses Publish now
    key = flow.publish_now(w.repo, CH, "word", 1, w.now, "web:editor")
    w.tick(12)
    assert len(w.gw.sent) == 6 and w.repo.post_rows[1]["mode"] == "manual"
    assert any(a[1] == "cm.channel.publish_now" for a in w.repo.audits) and key.startswith(f"{CH}:2026-11-07:word.now1")


def test_chat_wide_pause_stops_every_activity():
    w = World()
    w.repo.add("word", WORD)
    w.repo.add("idiom", IDIOM)
    w.repo.cfg["paused"] = True
    w.until("19:05")
    assert w.gw.sent == [] and w.repo.events().count("post.skipped_paused") == 3          # word, idiom and (Phase 6) sound


def test_late_beyond_the_catch_up_window_is_missed_not_posted_and_raises_a_critical_alert():
    w = World(start=datetime(2026, 11, 7, 5, 59, tzinfo=UTC))
    w.repo.add("word", WORD)
    w.repo.jobs.enqueue(jobs.make_key(CH, date(2026, 11, 7), "word.start"), flow.KIND_START, {"kind": "word", "date": "2026-11-07"}, CH,
                        datetime(2026, 11, 7, 5, 0, tzinfo=UTC))                            # queued long ago, process was down
    w.now = datetime(2026, 11, 7, 8, 30, tzinfo=UTC)                                          # 09:30 in Lagos: 3.5 hours late
    w.tick(1, planner=False)
    assert w.gw.sent == [] and w.repo.alerts[("word_missed", CH)]["severity"] == "critical"
    assert w.repo.audits[-1][1] == "cm.post.missed"


def test_a_slightly_late_start_still_posts():
    w = World(start=datetime(2026, 11, 7, 5, 59, tzinfo=UTC))
    w.repo.add("word", WORD)
    w.repo.jobs.enqueue(jobs.make_key(CH, date(2026, 11, 7), "word.start"), flow.KIND_START, {"kind": "word", "date": "2026-11-07"}, CH,
                        datetime(2026, 11, 7, 5, 0, tzinfo=UTC))
    w.tick(1, planner=False)
    assert len(w.gw.sent) == 1


def test_publish_now_refuses_what_it_should():
    w = World(start=datetime(2026, 11, 7, 7, 0, tzinfo=UTC))
    draft = w.repo.add("word", WORD, status="draft")
    flagged = w.repo.add("word", WORD, status="flagged")
    for iid in (draft, flagged, 99):
        try:
            flow.publish_now(w.repo, CH, "word", iid, w.now, "web:e")
        except flow.FlowError as e:
            assert "cannot be published" in str(e)
        else:
            raise AssertionError(iid)
    ok = w.repo.add("word", {**WORD, "word": "lucid"})
    flow.publish_now(w.repo, CH, "word", ok, w.now, "web:e")
    w.tick(1, planner=False)
    try:
        flow.publish_now(w.repo, CH, "word", w.repo.add("word", {**WORD, "word": "candid"}), w.now, "web:e")
    except flow.FlowError as e:
        assert "already been" in str(e)                          # one Word of the Day per day
    else:
        raise AssertionError


# ---------------------------------------------------------------- the bot loses its rights
def test_a_demoted_bot_raises_a_critical_alert_an_hour_before_and_blocks_the_post():
    w = World()
    w.repo.add("word", WORD)
    w.gw.rights = BotRights("not_admin", "kicked")
    w.until("04:01")
    assert w.repo.preflights[(CH, "word", date(2026, 11, 7))][0] == "blocked"
    assert w.repo.alerts[("word_bot_cannot_post", CH)]["severity"] == "critical"
    w.until("05:30")
    assert w.gw.sent == [] and not w.repo.post_rows              # never posted, no half-made post
    w.until("05:45")
    start = w.repo.jobs.jobs[jobs.make_key(CH, date(2026, 11, 7), "word.start")]
    assert start.status == "dead" and start.attempts == 4         # first run plus three retries on the engine's back-off
    assert ("job_dead", CH) in w.repo.alerts and w.repo.alerts[("word_bot_cannot_post", CH)]["n"] >= 4
    w.gw.rights = BotRights("ok")                                 # the admin re-promotes the bot and uses Publish now
    flow.publish_now(w.repo, CH, "word", 1, w.now, "web:owner")
    w.tick(12, planner=False)
    assert w.repo.item("word", 1)["status"] == "published" and len(w.gw.sent) == 6


def test_preflight_flags_audio_runway_and_clash_as_warnings():
    w = World()
    w.repo.add("word", WORD)                                      # no audio, a runway of one day
    w.repo.cfg["schedule.channel.idiom_of_day"] = "06:05"
    asyncio.run(flow.preflight(w.repo, w.gw, CH, "word", date(2026, 11, 7), w.now))
    status, checks = w.repo.preflights[(CH, "word", date(2026, 11, 7))]
    assert status == "at_risk"
    assert {"word_audio_missing", "word_runway_low", "word_schedule_clash"} <= set(w.repo.alert_types("open"))
    assert all(w.repo.alerts[(t, CH)]["severity"] == "warning" for t in ("word_audio_missing", "word_runway_low"))


def test_a_post_without_audio_still_goes_out_and_the_alert_is_a_warning():
    w = World()
    w.repo.add("word", WORD)
    w.until("05:12")
    assert [s[0] for s in w.gw.sent][0] == "text" and len(w.gw.sent) == 6


def test_unreachable_telegram_in_preflight_is_a_warning_not_a_crash():
    w = World()
    w.repo.add("word", WORD)

    async def boom(_):
        raise TelegramNetworkError("down")
    w.gw.bot_rights = boom
    asyncio.run(flow.preflight(w.repo, w.gw, CH, "word", date(2026, 11, 7), w.now))
    assert w.repo.preflights[(CH, "word", date(2026, 11, 7))][0] == "at_risk"


# ---------------------------------------------------------------- audio that Telegram refuses
def test_audio_that_telegram_refuses_downgrades_to_text_and_warns():
    w = World()
    w.repo.add("word", WORD, audio="https://example.org/missing.mp3")
    w.gw.fail[1] = TelegramBadRequest("wrong file identifier")
    w.until("05:12")
    assert w.gw.sent[0][0] == "text" and len(w.gw.sent) == 6
    assert w.repo.alerts[("word_audio_failed", CH)]["severity"] == "warning" and w.repo.post_rows[1]["status"] == "completed"


# ---------------------------------------------------------------- failures: retry three times, then dead, honest about the post
def test_a_part_that_keeps_failing_retries_three_times_then_the_job_is_dead_and_the_post_is_marked_failed():
    w = World()
    w.repo.add("word", WORD)
    w.until("05:00")                                              # part 1 out
    for n in range(10):                                           # part 2 can never be sent
        w.gw.fail[w.gw.calls + 1 + n] = TelegramBadRequest("message is too long")
    w.until("06:00")
    job = w.repo.jobs.jobs[jobs.make_key(CH, date(2026, 11, 7), "word.p2")]
    assert job.status == "dead" and job.attempts == 4             # the first run plus three retries
    assert w.repo.post_rows[1]["status"] == "failed" and len(w.gw.sent) == 1
    assert w.repo.alerts[("word_post_failed", CH)]["severity"] == "critical" and ("job_dead", CH) in w.repo.alerts
    assert w.repo.item("word", 1)["status"] == "published"        # part 1 is public, so it counts as used


def test_a_refused_or_unreachable_send_is_tried_again_and_arrives_exactly_once():
    w = World()
    w.repo.add("word", WORD)
    w.until("05:00")
    e = TelegramNetworkError("Cannot connect to host")           # the server cannot be reached: certainly not sent
    e.__cause__ = type("ClientConnectorError", (Exception,), {})("refused")
    w.gw.fail[w.gw.calls + 1] = e
    w.gw.fail[w.gw.calls + 2] = TelegramBadRequest("flood")
    w.until("05:40")
    texts = [x[1] for x in w.gw.sent]
    assert len(w.gw.sent) == 6 and len(set(texts)) == 6           # every message exactly once
    assert w.repo.post_rows[1]["status"] == "completed" and not [t for t, _ in w.repo.alerts if t.endswith("_unconfirmed")]


def test_a_timeout_after_the_request_left_is_not_sent_again_and_the_post_carries_on():
    w = World()
    w.repo.add("word", WORD)
    w.until("05:00")
    w.gw.fail[w.gw.calls + 1] = TelegramNetworkError("timeout")   # in doubt: it may have arrived
    w.until("05:40")
    assert w.repo.post_rows[1]["status"] == "completed"
    assert len(w.gw.sent) == 5                                    # the one in doubt was not repeated; every other part went out
    doubtful = [x for x in w.repo.piece_rows if x["status"] == "unconfirmed"]
    assert len(doubtful) == 1 and doubtful[0]["part_no"] == 2
    assert w.repo.alerts[("word_message_unconfirmed", CH)]["severity"] == "warning"


def test_a_timeout_that_keeps_happening_stops_the_part_instead_of_marking_everything_in_doubt():
    w = World()
    w.repo.add("word", {**WORD, "examples": [f"Example number {i} with an eloquent speaker: " + "word " * 90 for i in range(1, 21)]})
    w.until("05:07")                                              # parts 1 to 4 out; part 5 is about to go
    base = w.gw.calls
    w.gw.fail.update({base + 1: TelegramNetworkError("t"), base + 2: TelegramNetworkError("t")})
    w.until("05:12")
    inflight = [x for x in w.repo.piece_rows if x["part_no"] == 5]
    assert len([x for x in inflight if x["status"] == "unconfirmed"]) == 2 and any(x["status"] == "sent" for x in inflight)


# ---------------------------------------------------------------- done-when 5 (Phase 0): a restart mid-post resumes without repeating a step
def _restart(w):
    """What a restart does: jobs left 'running' by the dead process are recovered, then work carries on."""
    w.now += timedelta(seconds=C.JOB_LEASE_SECONDS + 1)
    return jobs.recover_stuck(w.repo.jobs, w.sink, w.now)


def test_crash_after_a_part_is_recorded_but_before_the_next_is_queued_repeats_nothing():
    w = World()
    w.repo.add("word", WORD)
    real = w.repo.enqueue
    state = {"armed": False}

    def crashing(key, job_kind, payload, chat_id, run_at):
        if state["armed"] and key.endswith("word.p3"):
            raise Crash()
        return real(key, job_kind, payload, chat_id, run_at)
    w.repo.enqueue = crashing
    w.until("05:01")
    state["armed"] = True
    try:
        w.until("05:05")
    except Crash:
        pass
    sent_before = len(w.gw.sent)                                  # part 2 is out and recorded; the process died before queuing part 3
    state["armed"] = False
    assert _restart(w) >= 1
    w.tick(20, planner=False)
    assert len(w.gw.sent) == 6 and sent_before == 2
    kinds = [s[0] for s in w.gw.sent]
    assert kinds == ["text"] * 5 + ["poll"] and len({s[-1] for s in w.gw.sent}) == 6             # six different messages, none repeated
    assert w.repo.post_rows[1]["status"] == "completed" and "word_possible_duplicate" not in {t for t, _ in w.repo.alerts}


def test_crash_between_telegram_accepting_a_message_and_recording_it_never_sends_it_again():
    w = World()
    w.repo.add("word", WORD)
    w.until("05:00")
    w.gw.crash_after = w.gw.calls + 1                             # part 2 reaches Telegram; the process dies before 'sent' is written
    try:
        w.until("05:05")
    except Crash:
        pass
    w.gw.crash_after = None
    _restart(w)
    w.tick(20, planner=False)
    texts = [x[1] for x in w.gw.sent]
    assert len(w.gw.sent) == 6 and len(set(texts)) == 6           # six different messages; part 2 was NOT sent again
    assert w.repo.post_rows[1]["status"] == "completed"
    assert w.repo.alerts[("word_message_unconfirmed", CH)]["severity"] == "warning"
    assert [x["status"] for x in w.repo.piece_rows if x["part_no"] == 2] == ["unconfirmed"]


def test_crash_after_part_one_reached_telegram_continues_with_part_two_and_never_repeats_part_one():
    w = World()
    w.repo.add("word", WORD)
    w.gw.crash_after = 1
    try:
        w.until("05:02")
    except Crash:
        pass
    w.gw.crash_after = None
    _restart(w)
    w.tick(20, planner=False)
    assert w.repo.post_rows[1]["status"] == "completed" and len(w.gw.sent) == 6 and len({s[1] for s in w.gw.sent}) == 6
    assert w.repo.item("word", 1)["status"] == "published"


def test_the_rest_of_a_long_message_is_sent_after_the_bot_loses_track_of_its_first_piece():
    long = {**WORD, "examples": [f"Example number {i} with an eloquent speaker: " + "word " * 90 for i in range(1, 21)]}
    w = World()
    w.repo.add("word", long)
    w.until("05:07")                                              # parts 1 to 4 are out
    w.gw.crash_after = w.gw.calls + 1                             # piece 1 of part 5 is accepted, then the process dies
    try:
        w.until("05:12")
    except Crash:
        pass
    w.gw.crash_after = None
    _restart(w)
    w.tick(20, planner=False)
    p5 = [x for x in w.repo.piece_rows if x["part_no"] == 5]
    assert len(p5) >= 3 and p5[0]["status"] == "unconfirmed" and all(x["status"] == "sent" for x in p5[1:])
    sent = [s[1] for s in w.gw.sent]
    assert len(sent) == len(set(sent))                            # nothing twice, and the continuation arrived
    joined = "\n".join(sent)
    for i in range(1, 21):
        assert joined.count(f"Example number {i} ") == 1
    assert w.repo.post_rows[1]["status"] == "completed"


def test_two_workers_cannot_both_send_the_same_message():
    w = World()
    w.repo.add("word", WORD)
    w.until("05:00")
    pid = next(x["id"] for x in w.repo.piece_rows if x["part_no"] == 2)
    assert w.repo.claim(pid) is True and w.repo.claim(pid) is False


def test_a_second_start_for_the_same_day_cannot_post_again():
    w = World()
    w.repo.add("word", WORD)
    w.repo.add("word", {**WORD, "word": "lucid"})
    w.until("05:12")
    n = len(w.gw.sent)
    w.repo.jobs.enqueue(jobs.make_key(CH, date(2026, 11, 7), "word.start.again"), flow.KIND_START, {"kind": "word", "date": "2026-11-07"}, CH, w.now)
    w.tick(3, planner=False)
    assert len(w.gw.sent) == n and "post.skipped_already_posted" in w.repo.events()


def test_a_stopped_post_sends_no_more_parts():
    w = World()
    w.repo.add("word", WORD)
    w.until("05:03")
    w.repo.post_rows[1]["status"] = "stopped"
    w.tick(15, planner=False)
    assert len(w.gw.sent) == 2


def test_restarting_a_failed_post_with_nothing_sent_replaces_it():
    w = World()
    w.repo.add("word", WORD)
    w.gw.fail.update({n: TelegramBadRequest("x") for n in range(1, 30)})
    w.until("05:40")
    assert w.repo.post_rows[1]["status"] == "failed" and w.gw.sent == []
    w.gw.fail.clear()
    flow.publish_now(w.repo, CH, "word", 1, w.now, "web:o")
    w.tick(12, planner=False)
    assert w.repo.post_rows[2]["status"] == "completed" and 1 not in w.repo.post_rows and len(w.gw.sent) == 6


def test_a_dead_preflight_never_marks_a_post_failed():
    w = World()
    w.repo.add("word", WORD)
    w.until("05:01")
    job = jobs.Job(99, "x", flow.KIND_PREFLIGHT, {"kind": "word", "date": "2026-11-07"}, CH, w.now, "running", 4)
    flow.on_job_failed(w.repo, job, "boom", w.now)
    assert w.repo.post_rows[1]["status"] == "running"
