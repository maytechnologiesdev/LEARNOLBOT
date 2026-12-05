"""Phase 8 tests: reports, leaderboards, group analytics, retention and deletion on request. Stdlib only.
Run: python tests/_mini_runner.py tests.test_cm8_pure   (from backend/, PYTHONPATH=.:..)

The flows run against an in-memory repository with the SQL's contract and a fake Telegram, and every step goes through the REAL job engine (app.cm.jobs.run_due), so a report is
planned, built, posted and sent exactly as in production. The SQL in report_store.py is covered by tests/test_cm8_db.py (needs Postgres)."""
import asyncio
import json
import re
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from jinja2 import DictLoader, Environment

from app.cm import constants as C
from app.cm import health, jobs, roles
from app.cm import report_flow as RF
from app.cm import report_rules as RR
from app.cm import retention_flow as DF
from app.cm import settings_layers as layers
from app.cm.session_flow import PieceInfo
from tests.test_cm0_pure import Alerts
from tests.test_cm3_pure import G, FakeGw, TelegramBadRequest
from tests.test_cm4_pure import ClassMem, Gw4

UTC = timezone.utc
TZ = "Africa/Lagos"                                    # UTC+1
BACKEND = Path(__file__).resolve().parent.parent
MON = date(2026, 11, 23)                               # a Monday: the week 16-22 November has just ended
WEEK = RR.period_of("week", date(2026, 11, 17))        # 2026-W47


def run(c):
    return asyncio.run(c)


def utc(local_clock, day=MON):
    return RR.post_instant(day, local_clock, TZ)


class Gw8(Gw4):
    def __init__(self):
        super().__init__()
        self.sent, self.dm_error, self.group_error = [], None, None

    async def send_text(self, chat_id, text):
        if chat_id != G and self.dm_error:
            raise self.dm_error
        if chat_id == G and self.group_error:
            raise self.group_error
        mid = await FakeGw.send_text(self, chat_id, text)
        self.sent.append((chat_id, text))
        return mid

    def group_texts(self):
        return [t for c, t in self.sent if c == G]

    def dms(self, learner):
        return [t for c, t in self.sent if c == learner]


def tally(learner, day, concept, n, ok, source="class"):
    return RR.Tally(learner, day, source, concept, n, ok)


def week_tallies():
    """Seven learners in the week 16-22 November. Learner 1 is strong on Articles, weak on Tenses; learner 7 answered once."""
    d = [date(2026, 11, 16) + timedelta(days=i) for i in range(7)]
    out = [tally(1, d[0], "Articles", 10, 9), tally(1, d[1], "Tenses", 6, 2), tally(1, d[2], "Articles", 4, 4, "takeaway")]
    for learner in range(2, 7):
        out += [tally(learner, d[0], "Articles", 6, 4), tally(learner, d[3], "Tenses", 5, 1, "takeaway")]
    out.append(tally(7, d[5], "Articles", 1, 1, "test"))
    return out


class ReportMem(ClassMem):
    reports_supported = True

    def __init__(self):
        super().__init__(restriction=False)
        self.cfg.update({"schedule.group.report_time": "18:00"})
        self.tal, self.qrows, self.names_ = [], [], {}
        self.runs, self.reps, self.board, self.an, self.pieces8, self.dels = {}, {}, {}, {}, {}, {}
        self.retention_runs, self.purged, self.purge_error = [], [], None
        self._rid = self._repid = self._pid = self._did = 0
        self.stats_rows = {}          # learner -> (chat title, tz): who has data
        self.first = None
        self.notice = {}

    def settings(self, chat_id, now):
        return dict(self.cfg)

    # ---- numbers
    def tallies(self, chat_id, start, end, tz):
        return [t for t in self.tal if start <= t.day <= end]

    def learner_tallies(self, chat_id, learner, start, end, tz):
        return [t for t in self.tallies(chat_id, start, end, tz) if t.learner == learner]

    def question_rows(self, chat_id, start, end, tz):
        return list(self.qrows)

    def answers_count(self, chat_id, start, end):
        return sum(t.answered for t in self.tallies(chat_id, start, end, TZ))

    def past_points(self, chat_id, kind, before_start, limit):
        out = {}
        for (c, learner, k, key), r in sorted(self.reps.items(), key=lambda kv: kv[1]["end"]):
            if k == kind and r["end"] < before_start:
                out.setdefault(learner, []).append(RR.Point(key, r["answered"], r["accuracy"]))
        return {k: v[-limit:] for k, v in out.items()}

    def names(self, chat_id, ids):
        return {i: self.names_.get(i) for i in ids}

    def learner_groups(self, learner_id):
        return [(G, "MAY LEARNOL", TZ)] if learner_id in {t.learner for t in self.tal} else []

    # ---- runs
    def run(self, rid):
        return self.runs.get(rid)

    def run_for(self, chat_id, kind, key):
        return next((r for r in self.runs.values() if (r.chat_id, r.kind, r.key) == (chat_id, kind, key)), None)

    def live_runs(self, chat_id):
        return [r for r in self.runs.values() if r.status == "planned"]

    def create_run(self, chat_id, p, due, origin, actor, now):
        ex = self.run_for(chat_id, p.kind, p.key)
        if ex:
            return ex.id, False
        self._rid += 1
        self.runs[self._rid] = RF.RunInfo(self._rid, chat_id, p.kind, p.key, p.start, p.end, due, "planned", 0, origin)
        return self._rid, True

    def move_run(self, rid, due, now):
        r = self.runs[rid]
        self.runs[rid] = replace(r, due_at=due, revision=r.revision + 1)

    def set_run_posted(self, rid, now):
        r = self.runs[rid]
        if r.status in ("built", "late", "posted"):
            self.runs[rid] = replace(r, status="posted", posted_at=now)

    def store_build(self, rid, reports, names, entries, analytics, status, now):
        r = self.runs[rid]
        for x in reports:
            k = (r.chat_id, x.learner, r.kind, r.key)
            old = self.reps.get(k)
            if old and old["status"] not in ("", "skipped"):
                continue                                                       # a report already sent is never overwritten
            self._repid += 1
            self.reps[k] = {"id": old["id"] if old else self._repid, "run": rid, "learner": x.learner, "r": x, "answered": x.answered, "correct": x.correct, "accuracy": x.accuracy,
                            "name": names.get(x.learner), "status": "", "end": r.end, "key": r.key, "kind": r.kind, "chat": r.chat_id, "start": r.start, "at": now}
        self.board[(r.chat_id, r.kind, r.key)] = ([e for e in entries], {x.learner: names.get(x.learner) for x in reports})
        self.an[(r.chat_id, r.kind, r.key)] = {"data": analytics, "purged": None, "end": r.end}
        self.runs[rid] = replace(r, status="posted" if r.status == "posted" else status, participants=analytics["participants"], reports=len(reports), built_at=now)

    def analytics(self, chat_id, kind, key):
        a = self.an.get((chat_id, kind, key))
        return a["data"] if a else None

    def save_analytics(self, chat_id, p, data, now):
        a = self.an.get((chat_id, p.kind, p.key))
        if a and a["purged"]:
            return
        self.an[(chat_id, p.kind, p.key)] = {"data": data, "purged": None, "end": p.end}

    def leaderboard(self, chat_id, kind, key):
        return self.board.get((chat_id, kind, key), ([], {}))

    def report_ids(self, rid, statuses):
        return sorted(r["id"] for r in self.reps.values() if r["run"] == rid and r["status"] in statuses)

    def _byid(self, i):
        return next((r for r in self.reps.values() if r["id"] == i), None)

    def claim_report(self, i):
        r = self._byid(i)
        if r is None or r["status"] not in ("", "skipped"):
            return None
        r["status"] = "sending"
        x = r["r"]
        return RF.ReportRow(i, r["run"], r["chat"], r["learner"], r["name"], r["kind"], r["key"], r["start"], r["end"], x.answered, x.correct, x.accuracy, x.strengths, x.weaknesses,
                            x.to_record(), "sending")

    def mark_report(self, i, status, now):
        self._byid(i)["status"] = status

    def report_piece(self, rid, key, text, payload):
        k = (rid, key)
        if k not in self.pieces8:
            self._pid += 1
            self.pieces8[k] = {"id": self._pid, "key": key, "text": text, "status": "pending"}
        p = self.pieces8[k]
        return PieceInfo(p["id"], key, "text", p["text"], {}, p["status"])

    def _piece(self, i):
        return next(p for p in self.pieces8.values() if p["id"] == i)

    def claim_report_piece(self, i):
        p = self._piece(i)
        if p["status"] != "pending":
            return False
        p["status"] = "sending"
        return True

    def mark_report_piece(self, i, status, *, message_id=None, error=""):
        self._piece(i)["status"] = status

    # ---- retention and deletion
    def retention_chats(self):
        return [(G, TZ)]

    def oldest_day(self, chat_id, tz):
        return self.first

    def purge(self, chat_id, cutoff_day, tz, now):
        if self.purge_error:
            raise self.purge_error
        before = len(self.tal)
        self.tal = [t for t in self.tal if t.day >= cutoff_day]
        gone = {k for k, r in self.reps.items() if r["end"] < cutoff_day}
        for k in gone:
            del self.reps[k]
        self.purged.append(cutoff_day)
        return {"responses": before - len(self.tal), "reports": len(gone)}

    def purge_global(self, cutoff_day, now):
        return {"activity": 0}

    def mark_source_purged(self, chat_id, cutoff_day, now):
        for a in self.an.values():
            if a["end"] < cutoff_day and not a["purged"]:
                a["purged"] = now

    def start_retention(self, kind, actor, now):
        self.retention_runs.append({"kind": kind, "status": "running"})
        return len(self.retention_runs)

    def finish_retention(self, rid, status, detail, error, now):
        self.retention_runs[rid - 1].update(status=status, detail=detail, error=error)

    def open_deletion(self, learner_id, chat_id):
        return next((d for d in self.dels.values() if d.learner_id == learner_id and d.chat_id == chat_id and d.status == "pending"), None)

    def create_deletion(self, learner_id, chat_id, source, by, now):
        self._did += 1
        self.dels[self._did] = DF.DeletionInfo(self._did, learner_id, chat_id, source, by, "pending", now)
        return self._did

    def deletion(self, i):
        return self.dels.get(i)

    def done_deletions(self):
        return [d for d in self.dels.values() if d.status == "done"]

    def erase_data(self, learner_id, chat_id, before):
        keep = [t for t in self.tal if t.learner != learner_id or (before is not None and datetime(t.day.year, t.day.month, t.day.day, tzinfo=UTC) > before)]
        n = len(self.tal) - len(keep)
        self.tal = keep
        mine = [k for k, r in self.reps.items() if r["learner"] == learner_id and (before is None or r["at"] <= before)]
        for k in mine:
            del self.reps[k]
        return {"responses": n, "reports": len(mine)}

    def erase_learner(self, i, now):
        d = self.dels[i]
        counts = self.erase_data(d.learner_id, d.chat_id, None)
        self.dels[i] = replace(d, status="done", completed_at=now, counts=counts)
        return counts

    def claim_deletion_notice(self, i):
        if self.dels[i].notice_status:
            return False
        self.dels[i] = replace(self.dels[i], notice_status="sending")
        return True

    def mark_deletion_notice(self, i, status):
        self.dels[i] = replace(self.dels[i], notice_status=status)


class Hall:
    def __init__(self, now=None, **cfg):
        self.repo, self.gw, self.alerts = ReportMem(), Gw8(), Alerts()
        self.repo.cfg.update(cfg)
        self.now = now or utc("17:00")
        self.repo.tal = week_tallies()
        self.repo.names_ = {1: "ada", 2: "bayo", 3: None}

    def handlers(self):
        from contextlib import contextmanager

        @contextmanager
        def cm():
            yield self.repo
        return {**RF.make_handlers(cm, self.gw, lambda: self.now, sleep=_nosleep), **DF.make_handlers(cm, self.gw, lambda: self.now)}

    def tick(self, minutes=0):
        self.now += timedelta(minutes=minutes)
        RF.plan(self.repo, self.now)
        DF.plan(self.repo, self.now)
        return run(jobs.run_due(self.repo.jobs, self.alerts, self.now, limit=200, handlers=self.handlers()))

    def go(self, until="18:30", step=15):
        end = utc(until)
        while self.now < end:
            self.tick(step)


async def _nosleep(_):
    return None


# ================================================================ periods
def test_period_maths():
    assert (WEEK.start, WEEK.end, WEEK.key) == (date(2026, 11, 16), date(2026, 11, 22), "2026-W47")
    assert RR.last_complete("week", MON) == WEEK and RR.last_complete("week", date(2026, 11, 22)).key == "2026-W46"        # Sunday: this week is not complete yet
    m = RR.last_complete("month", date(2026, 12, 1))
    assert (m.start, m.end, m.key) == (date(2026, 11, 1), date(2026, 11, 30), "2026-11")
    assert RR.parse_key("week", "2026-W47") == WEEK and RR.parse_key("month", "2026-11") == m
    assert RR.parse_key("week", "2026-W99") is None and RR.parse_key("month", "2026-13") is None and RR.parse_key("week", "x") is None
    assert RR.previous_period(WEEK).key == "2026-W46" and RR.next_period(m).key == "2026-12"
    assert RR.due_instant(WEEK, TZ, "18:00") == datetime(2026, 11, 23, 17, 0, tzinfo=UTC)
    assert RR.period_label(WEEK) == "Monday 16 November to Sunday 22 November 2026" and RR.period_label(m) == "November 2026"


def test_planned_periods_follow_settings():
    cfg = dict(C.DEFAULT_SETTINGS)
    assert [p.kind for p in RR.planned_periods(MON, cfg)] == ["week", "month"]
    assert [p.kind for p in RR.planned_periods(MON, {**cfg, "report.month.enabled": False})] == ["week"]
    assert RR.planned_periods(MON, {**cfg, "report.enabled": False}) == []
    assert RR.catchup_ok(utc("20:00"), utc("18:00"), 48) and not RR.catchup_ok(utc("18:00") + timedelta(hours=49), utc("18:00"), 48)


def test_add_months_and_cutoff():
    assert RR.add_months(date(2026, 3, 31), -1) == date(2026, 2, 28) and RR.add_months(date(2026, 1, 15), -13) == date(2024, 12, 15)
    assert RR.retention_cutoff(date(2026, 11, 22), 12) == date(2025, 11, 22)
    ps = RR.snapshot_periods(date(2025, 10, 1), date(2025, 11, 22), date(2026, 11, 22))
    assert ps and all(p.start < date(2025, 11, 22) and p.end < date(2026, 11, 22) for p in ps) and ps[0].start <= date(2025, 10, 1)
    assert RR.snapshot_periods(None, date(2025, 11, 22), date(2026, 11, 22)) == []


# ================================================================ reports
def test_learner_reports_strengths_weaknesses_trend_history():
    prev = {1: [RR.Point("2026-W45", 12, 60.0), RR.Point("2026-W46", 20, 62.5)]}
    reps = {r.learner: r for r in RR.build_reports(week_tallies(), threshold=60, past=prev, history_periods=6, previous_key="2026-W46")}
    assert set(reps) == {1, 2, 3, 4, 5, 6, 7}
    r = reps[1]
    assert (r.answered, r.correct, r.accuracy, r.active_days) == (20, 15, 75.0, 3)
    assert "Articles" in r.strengths and "Tenses" in r.weaknesses
    assert r.trend == "up" and r.previous_accuracy == 62.5 and [h.key for h in r.history] == ["2026-W45", "2026-W46"]
    assert r.by_source["takeaway"] == [4, 4]
    assert reps[7].trend == "first" and reps[7].strengths == ()                                          # one answer labels nobody
    assert reps[2].trend == "first"


def test_trend_needs_enough_answers():
    assert RR.trend_of(80.0, 3, RR.Point("k", 20, 50.0)) == "few" and RR.trend_of(80.0, 10, RR.Point("k", 2, 50.0)) == "few"
    assert RR.trend_of(50.0, 10, RR.Point("k", 10, 52.0)) == "steady" and RR.trend_of(40.0, 10, RR.Point("k", 10, 52.0)) == "down" and RR.trend_of(None, 0, None) == "none"


def test_record_round_trip():
    r = RR.build_reports(week_tallies(), threshold=60, past={1: [RR.Point("2026-W46", 20, 62.5)]}, previous_key="2026-W46")[0]
    back = RR.LearnerReport.from_record(r.learner, r.answered, r.correct, r.accuracy, r.strengths, r.weaknesses, json.loads(json.dumps(r.to_record())))
    assert back == r


def test_private_report_text():
    r = RR.build_reports(week_tallies(), threshold=60, past={1: [RR.Point("2026-W46", 20, 62.5)]}, previous_key="2026-W46")[0]
    t = RR.private_report_text(WEEK, r, threshold=60, place=(1, 7), show_place=True)
    assert "Your weekly report: Monday 16 November to Sunday 22 November 2026" in t and "75% (15 of 20 answered correctly)" in t and "up from 62%" in t
    assert "Your place on the leaderboard: 1 of 7 learners" in t and "<b>Your strengths</b>" in t and "Tenses" in t and "Only you can see this report" in t
    assert "place on the leaderboard" not in RR.private_report_text(WEEK, r, threshold=60, place=(1, 7), show_place=False)
    assert "did not answer" in RR.private_report_text(WEEK, RR.LearnerReport(9, 0, 0, None, (), (), {}, {}, 0, (), "none"), threshold=60, place=None, show_place=False)
    assert "<script>" not in RR.private_report_text(WEEK, replace(r, weaknesses=("<script>",)), threshold=60, place=None, show_place=False)


# ================================================================ leaderboard
def test_leaderboard_bases_ties_and_minimum():
    reps = RR.build_reports(week_tallies(), threshold=60)
    by_correct = RR.rank_learners(reps, "correct")
    assert [e.learner for e in by_correct][:2] == [1, 2] and by_correct[0].rank == 1 and by_correct[0].score == 15
    ties = [e for e in by_correct if e.learner in (2, 3, 4, 5, 6)]
    assert {e.rank for e in ties} == {2}                                                                   # equal in everything: they share a rank
    assert [e.rank for e in by_correct][-1] == 7                                                           # 1, 2, 2, 2, 2, 2, 7
    acc = RR.rank_learners(reps, "accuracy", min_answers=10)
    assert [e.learner for e in acc] == [1, 2, 3, 4, 5, 6][:len(acc)] and 7 not in [e.learner for e in acc]
    assert RR.rank_learners(reps, "accuracy", min_answers=100) == [] and RR.place_of(by_correct, 1) == (1, 7) and RR.place_of(by_correct, 99) is None
    assert RR.score_text(by_correct[0], "correct") == "15 correct" and RR.score_text(acc[0], "accuracy").endswith("%")


# ================================================================ analytics
def test_analytics_never_holds_a_learner_and_respects_small_sample():
    qrows = [RR.QRow("class", 1, "Tenses", "She ___ home.", 6, 1, "went"), RR.QRow("test", 2, "Articles", "a/an?", 3, 0, "an"), RR.QRow("class", 3, "Articles", "Easy", 6, 6, "x")]
    a = RR.analyse_group(week_tallies(), qrows, WEEK, threshold=60, min_responders=5, previous={"participants": 4, "answers": 100})
    assert a["participants"] == 7 and a["answers"] == 76
    assert [c["concept"] for c in a["revise"]] == ["Tenses"] and a["revise"][0]["learners"] == 6
    assert [q["id"] for q in a["hardest"]] == [1] and a["hardest_hidden"] == 1                              # the 3-responder question is not ranked: too few
    assert a["participation"]["trend"] == "up" and len(a["daily"]) == 7 and a["active_days"] == 5
    flat = json.dumps(a)
    assert "learner_id" not in flat and '"learner":' not in flat and "ada" not in flat
    small = RR.analyse_group([tally(1, date(2026, 11, 16), "Tenses", 5, 0)], [], WEEK, threshold=60, min_responders=5)
    assert small["small_sample"] and small["revise"] == []
    assert RR.participation_trend(3, 10, {"participants": 3, "answers": 9}, 5)["trend"] == "small" and RR.participation_trend(3, 10, None, 5)["trend"] == "first"
    assert RR.participation_trend(10, 1, {"participants": 10, "answers": 1}, 5)["trend"] == "steady" and RR.participation_trend(8, 1, {"participants": 10, "answers": 1}, 5)["trend"] == "down"


def test_group_post_text_modes_and_no_mistake_beside_a_name():
    reps = RR.build_reports(week_tallies(), threshold=60)
    a = RR.analyse_group(week_tallies(), [RR.QRow("class", 1, "Tenses", "She ___ home.", 6, 1, "went")], WEEK, threshold=60, min_responders=5)
    entries = RR.rank_learners(reps, "correct")
    names = {1: "ada", 2: "bayo", 3: None}
    t = RR.group_post_text(WEEK, a, entries, names, mode="names", basis="correct", size=3, shown=3, private_sent=True)
    assert "@ada \u2013 15 correct" in t and "a learner \u2013" in t and "and 4 more." in t and "private report" in t
    assert "Tenses" in t and "We will come back" in t and "She ___ home." in t
    for line in t.splitlines():
        if "@ada" in line:
            assert "wrong" not in line and "Tenses" not in line
    ranks = RR.group_post_text(WEEK, a, entries, names, mode="ranks", basis="correct", size=3, shown=3, private_sent=False)
    assert "@" not in ranks and "1. 15 correct" in ranks and "private report" not in ranks
    off = RR.group_post_text(WEEK, a, entries, names, mode="off", basis="correct", size=3, shown=3, private_sent=False)
    assert "Leaderboard" not in off
    empty = RR.group_post_text(WEEK, RR.analyse_group([], [], WEEK, threshold=60, min_responders=5), [], {}, mode="names", basis="correct", size=3, shown=3, private_sent=False)
    assert "nothing to report" in empty


def test_ondemand_text():
    assert "no answers from you" in RR.ondemand_text([], 60)
    p = RR.Period("custom", date(2026, 10, 24), date(2026, 11, 22), "last30")
    r = RR.build_reports(week_tallies(), threshold=60)[0]
    t = RR.ondemand_text([("MAY LEARNOL", p, r)], 60)
    assert "Your report for MAY LEARNOL" in t and "24 October to 22 November 2026" in t


# ================================================================ export
def test_csv_is_safe_and_analytics_export_has_no_learner():
    assert RR.csv_safe("=1+1") == "'=1+1" and RR.csv_safe("@x") == "'@x" and RR.csv_safe(-5) == "-5" and RR.csv_safe(None) == "" and RR.csv_safe("Ada") == "Ada"
    a = RR.analyse_group(week_tallies(), [RR.QRow("class", 1, "Tenses", "q", 6, 1, "went")], WEEK, threshold=60, min_responders=5)
    rows = RR.analytics_rows([a])
    assert rows and all(len(r) == len(RR.ANALYTICS_HEADER) for r in rows) and "learner_id" not in RR.ANALYTICS_HEADER
    reps = RR.report_rows([{"period": "week", "period_key": "k", "learner_id": 1, "username": "=cmd", "answered": 3, "correct": 2, "accuracy": 66.7, "strengths": ["a"], "weaknesses": [], "record": {}, "status": ""}])
    assert len(reps[0]) == len(RR.REPORT_HEADER)


# ================================================================ the planner
def test_planner_creates_one_run_per_period_and_queues_jobs():
    h = Hall(now=utc("09:00"))
    out = RF.plan(h.repo, h.now)
    assert out["created"] == 1 and len(h.repo.runs) == 1                                                  # the week; the month (November) ends on the 30th
    assert RF.plan(h.repo, h.now)["created"] == 0 and len(h.repo.runs) == 1
    run_ = next(iter(h.repo.runs.values()))
    assert run_.due_at == utc("18:00") and len(h.repo.jobs.jobs) == 2
    assert all(j.kind in ("report.pre", "report.build") for j in h.repo.jobs.jobs.values())
    assert {j.run_at for j in h.repo.jobs.jobs.values()} == {utc("17:00"), utc("18:00")}
    DEC = RR.last_complete("month", date(2026, 12, 1))
    h2 = Hall(now=RR.post_instant(date(2026, 12, 1), "09:00", TZ))
    RF.plan(h2.repo, h2.now)
    assert {r.kind for r in h2.repo.runs.values()} == {"week", "month"} and DEC.key in {r.key for r in h2.repo.runs.values()}


def test_planner_respects_no_time_pause_and_catchup():
    for cfg in ({"schedule.group.report_time": None}, {"report.paused": True}, {"report.enabled": False}):
        h = Hall(now=utc("09:00"), **cfg)
        assert RF.plan(h.repo, h.now)["created"] == 0
    h = Hall(now=utc("18:00") + timedelta(hours=60))
    assert RF.plan(h.repo, h.now)["created"] == 0                                                         # long past its time: not reported by itself


def test_changing_the_report_time_moves_a_run_that_has_not_started():
    h = Hall(now=utc("09:00"))
    RF.plan(h.repo, h.now)
    h.repo.cfg["schedule.group.report_time"] = "19:30"
    assert RF.plan(h.repo, h.now)["moved"] == 1
    r = next(iter(h.repo.runs.values()))
    assert r.due_at == utc("19:30") and r.revision == 1
    h.go("19:45")
    assert h.repo.runs[r.id].status == "posted" and len(h.gw.group_texts()) == 1


# ================================================================ the whole flow through the real job engine
def test_report_is_built_posted_and_sent_once():
    h = Hall(now=utc("09:00"))
    h.go("18:30")
    r = next(x for x in h.repo.runs.values() if x.kind == "week")
    assert r.status == "posted" and r.participants == 7 and r.reports == 7
    posts = h.gw.group_texts()
    assert len(posts) == 1 and "Weekly review" in posts[0] and "Leaderboard" in posts[0]
    assert all(len(h.gw.dms(i)) == 1 for i in range(1, 8)) and "Your weekly report" in h.gw.dms(1)[0]
    assert "Your place on the leaderboard: 1 of 7" in h.gw.dms(1)[0]
    h.go("21:00")                                                                                         # more minutes pass: nothing is sent again
    assert len(h.gw.group_texts()) == 1 and all(len(h.gw.dms(i)) == 1 for i in range(1, 8))
    assert all(v["status"] == "sent" for v in h.repo.reps.values()) and not h.alerts.items
    assert r.key in {k[3] for k in h.repo.reps} and h.repo.preflights.get(("report", r.local_day))[0] == "ready"


def test_rebuild_never_overwrites_a_sent_report_or_reposts():
    h = Hall(now=utc("09:00"))
    h.go("18:30")
    r = next(x for x in h.repo.runs.values() if x.kind == "week")
    before = dict(h.repo.reps)
    h.repo.tal.append(tally(1, date(2026, 11, 20), "Articles", 50, 0))                                    # new data arrives after the send
    RF.build_now_job(h.repo, h.repo.runs[r.id], h.now, "ann")
    h.tick(1)
    assert h.repo.reps[(G, 1, "week", r.key)]["answered"] == before[(G, 1, "week", r.key)]["answered"]
    assert len(h.gw.group_texts()) == 1 and len(h.gw.dms(1)) == 1


def test_unreachable_learner_is_normal_and_a_timeout_is_not_repeated():
    h = Hall(now=utc("09:00"))
    h.gw.dm_error = TelegramBadRequest("blocked")
    h.go("18:30")
    assert all(v["status"] == "unreachable" for v in h.repo.reps.values()) and not h.alerts.items
    h2 = Hall(now=utc("09:00"))
    h2.gw.dm_error = TimeoutError("read timeout")
    h2.go("18:30")
    assert all(v["status"] == "unconfirmed" for v in h2.repo.reps.values()) and "report_unconfirmed" in h2.repo.open_alerts()
    n = len(h2.gw.sent)
    h2.go("20:00")
    assert len(h2.gw.sent) == n


def test_group_timeout_is_marked_unconfirmed_and_not_resent():
    h = Hall(now=utc("09:00"), **{"report.private": False})
    h.gw.group_error = TimeoutError("read timeout")
    h.go("18:30")
    assert "report_message_unconfirmed" in h.repo.open_alerts() and h.gw.group_texts() == []
    h.gw.group_error = None
    h.go("19:30")
    assert h.gw.group_texts() == []


def test_late_build_is_kept_but_not_sent_by_itself():
    h = Hall(now=utc("09:00"))
    RF.plan(h.repo, h.now)
    h.now = utc("18:00") + timedelta(hours=50)
    run(jobs.run_due(h.repo.jobs, h.alerts, h.now, limit=50, handlers=h.handlers()))
    r = next(iter(h.repo.runs.values()))
    assert r.status == "late" and h.gw.sent == [] and "report_late" in h.repo.open_alerts()


def test_pause_skips_and_build_now_still_works():
    h = Hall(now=utc("09:00"))
    RF.plan(h.repo, h.now)
    h.repo.cfg["report.paused"] = True
    h.go("18:30")
    r = next(iter(h.repo.runs.values()))
    assert r.status == "planned" and h.gw.sent == []
    RF.build_now_job(h.repo, r, h.now, "mod")
    h.tick(1)
    h.tick(1)
    assert h.repo.runs[r.id].status == "posted" and len(h.gw.group_texts()) == 1


def test_switches_group_post_and_private_are_independent():
    h = Hall(now=utc("09:00"), **{"report.post_group": False})
    h.go("18:30")
    assert h.gw.group_texts() == [] and len(h.gw.dms(1)) == 1
    h2 = Hall(now=utc("09:00"), **{"report.private": False})
    h2.go("18:30")
    assert len(h2.gw.group_texts()) == 1 and h2.gw.dms(1) == [] and "private report" not in h2.gw.group_texts()[0]


def test_manual_post_and_send_after_the_fact():
    h = Hall(now=utc("09:00"), **{"report.private": False})
    h.go("18:30")
    r = next(x for x in h.repo.runs.values() if x.kind == "week")
    RF.queue_delivery(h.repo, h.repo.runs[r.id], h.repo.cfg, h.now, "mod", manual=True, post=False, send=True)
    h.tick(2)
    assert len(h.gw.dms(1)) == 1 and len(h.gw.group_texts()) == 1
    RF.queue_delivery(h.repo, h.repo.runs[r.id], h.repo.cfg, h.now + timedelta(seconds=5), "mod", manual=True, post=True, send=False)
    h.tick(2)
    assert len(h.gw.group_texts()) == 2                                                                   # Post again is a deliberate second post


def test_preflight_warns_about_a_clash_and_a_missing_right():
    h = Hall(now=utc("09:00"), **{"schedule.group.report_time": "08:00"})
    RF.plan(h.repo, h.now - timedelta(hours=9))
    h.repo.cfg["schedule.group.report_time"] = "08:00"
    r = next(iter(h.repo.runs.values())) if h.repo.runs else None
    assert RR.time_clash("08:00", h.repo.cfg).startswith("The report time 08:00 falls inside the daily class")
    assert RR.time_clash("18:00", h.repo.cfg) == "" and RR.time_clash(None, h.repo.cfg) == ""
    checks = RR.evaluate_report(RR.ReportFacts("week", True, True, False, "not_admin", "x", 5, "clash"))
    assert RR.plan_status(checks) == "blocked" and {c.id for c in checks if c.status != "pass"} == {"bot", "clash"}
    assert RR.evaluate_report(RR.ReportFacts("week", False, True, False))[0].status == "fail"
    assert RR.alert_for(RR.Check("clash", "warn", "d", "l")) == ("report_clash", "warning") and RR.alert_for(RR.Check("data", "warn", "d", "l")) is None


def test_ondemand_report_from_real_data():
    h = Hall(now=utc("09:00"))
    h.repo.tal = [tally(1, date(2026, 11, 20), "Articles", 5, 4)]
    t = RF.ondemand(h.repo, 1, h.now)
    assert "Your report for MAY LEARNOL" in t and "4 were correct" in t
    assert "no answers from you" in RF.ondemand(h.repo, 99, h.now)


# ================================================================ retention
def old_data(h):
    h.repo.tal += [tally(1, date(2025, 3, 3), "Articles", 4, 3), tally(2, date(2025, 3, 4), "Tenses", 6, 5), tally(2, date(2025, 11, 30), "Tenses", 2, 1)]
    h.repo.first = date(2025, 3, 3)
    h.repo.reps[(G, 1, "week", "2025-W10")] = {"id": 900, "run": None, "learner": 1, "end": date(2025, 3, 9), "at": utc("09:00"), "status": "sent", "r": None, "answered": 4, "accuracy": 75.0}


def test_retention_summarises_before_it_purges_and_keeps_analytics():
    h = Hall(now=utc("09:00"))
    old_data(h)
    out = run(DF.run_retention(h.repo, h.now, "bot"))
    assert out["errors"] == [] and out["totals"]["responses"] == 2 and out["totals"]["reports"] == 1
    assert all(t.day >= date(2025, 11, 23) for t in h.repo.tal)                                           # the March 2025 rows are gone; those after the cutoff stay
    march = h.repo.analytics(G, "week", "2025-W10")
    assert march is not None and march["participants"] == 2 and march["answers"] == 10                    # summarised BEFORE the rows went
    assert h.repo.an[(G, "week", "2025-W10")]["purged"] is not None and '"learner_id"' not in json.dumps(march)
    assert h.repo.retention_runs[0]["status"] == "done" and "cm.retention.run" in h.repo.audits
    again = run(DF.run_retention(h.repo, h.now, "bot"))
    assert again["totals"].get("responses", 0) == 0                                                      # repeating removes nothing more


def test_retention_honours_the_months_setting():
    h = Hall(now=utc("09:00"), retention_months=1)
    h.repo.tal = [tally(1, date(2026, 9, 1), "A", 3, 3), tally(1, date(2026, 11, 20), "A", 3, 3)]
    h.repo.first = date(2026, 9, 1)
    run(DF.run_retention(h.repo, h.now, "bot"))
    assert [t.day for t in h.repo.tal] == [date(2026, 11, 20)]


def test_retention_failure_is_recorded_alerted_and_repeatable():
    h = Hall(now=utc("09:00"))
    old_data(h)
    h.repo.purge_error = RuntimeError("disk full")
    try:
        run(DF.run_retention(h.repo, h.now, "bot"))
        raise AssertionError("should have raised")
    except RuntimeError:
        pass
    assert h.repo.retention_runs[0]["status"] == "failed" and "retention_failed" in h.repo.open_alerts()
    h.repo.purge_error = None
    run(DF.run_retention(h.repo, h.now, "bot"))
    assert h.repo.retention_runs[1]["status"] == "done" and "retention_failed" not in h.repo.open_alerts()


def test_retention_is_scheduled_daily_through_the_job_engine_and_can_be_switched_off():
    h = Hall(now=utc("01:00"))
    old_data(h)
    h.tick(0)
    h.now = datetime(2026, 11, 23, 2, 31, tzinfo=UTC)
    h.tick(0)
    assert h.repo.retention_runs and h.repo.retention_runs[0]["kind"] == "scheduled"
    h2 = Hall(now=utc("01:00"), **{"retention.enabled": False})
    assert DF.plan(h2.repo, h2.now) == {"queued": 0}


# ================================================================ deletion on request
def test_deletion_request_is_logged_runs_once_and_tells_the_learner_once():
    h = Hall(now=utc("09:00"))
    st1 = run(DF.request_deletion(h.repo, 2, h.now, source="learner", requested_by="learner"))
    st2 = run(DF.request_deletion(h.repo, 2, h.now, source="learner", requested_by="learner"))
    assert st1[0] == "created" and st2 == ("pending", st1[1])
    h.tick(1)
    d = h.repo.dels[st1[1]]
    assert d.status == "done" and d.counts["responses"] == 2 and d.completed_at is not None and all(t.learner != 2 for t in h.repo.tal)
    assert h.gw.dms(2) == [RR.DELETE_DONE] and d.notice_status == "sent"
    h.tick(5)
    assert h.gw.dms(2) == [RR.DELETE_DONE]                                                                # told once
    assert {"cm.data.delete_requested", "cm.data.deleted"} <= set(h.repo.audits) and any(t.learner == 1 for t in h.repo.tal)


def test_admin_deletion_does_not_message_the_learner_and_unreachable_is_fine():
    h = Hall(now=utc("09:00"))
    run(DF.request_deletion(h.repo, 3, h.now, source="admin", requested_by="owner"))
    h.tick(1)
    assert h.gw.dms(3) == [] and all(t.learner != 3 for t in h.repo.tal)
    h2 = Hall(now=utc("09:00"))
    h2.gw.dm_error = TelegramBadRequest("blocked")
    run(DF.request_deletion(h2.repo, 4, h2.now, source="learner", requested_by="learner"))
    h2.tick(1)
    assert next(iter(h2.repo.dels.values())).status == "done" and next(iter(h2.repo.dels.values())).notice_status == "unreachable"


def test_replay_only_removes_what_existed_when_the_deletion_was_done():
    h = Hall(now=utc("09:00"))
    run(DF.request_deletion(h.repo, 2, h.now, source="admin", requested_by="owner"))
    h.tick(1)
    done_at = h.repo.dels[1].completed_at
    h.repo.tal.append(tally(2, date(2026, 11, 24), "Articles", 3, 3))                                     # the learner joined in again afterwards
    h.repo.tal.append(tally(2, date(2026, 11, 20), "Articles", 3, 3))                                     # an old row that "came back" with a restored backup
    h.now = done_at + timedelta(days=2)
    out = run(DF.replay_deletions(h.repo, h.now, "owner"))
    assert out["requests"] == 1 and [t.day for t in h.repo.tal if t.learner == 2] == [date(2026, 11, 24)]


# ================================================================ health, roles, settings, wiring
def test_health_tiles():
    base = {"chats_total": 1, "chats_without_timezone": 0, "chats_not_active": 0, "jobs_retrying": 0, "jobs_dead": 0, "jobs_stuck": 0, "alerts_critical": 0, "alerts_warning": 0,
            "locked_chats": 0, "updates_last_hour": 3, "retention_never": 1}
    def comp(**kw):
        items = {c.name: c for c in health.components({**base, "reports_groups": 1, "retention_enabled": 1, "reports_total": 2, **kw})}
        return items["Reports and leaderboards"], items["Retention"]
    assert comp()[0].status == "green" and comp()[1].status == "amber"                                       # never run yet
    assert comp(reports_overdue=1)[0].status == "red" and comp(reports_stuck=1)[0].status == "amber" and comp(reports_unscheduled=1)[0].status == "amber"
    assert comp(retention_failed=1)[1].status == "red" and comp(deletions_pending=1)[1].status == "red" and comp(retention_stale=1)[1].status == "amber"
    assert comp(retention_enabled=0)[1].status == "amber" and comp(retention_never=0)[1].status == "green"


def test_roles():
    assert roles.can("Editor", "report.manage") and not roles.can("Moderator", "report.manage")
    assert roles.can("Moderator", "report.personal") and not roles.can("Editor", "report.personal") and roles.can("Editor", "report.view")
    assert roles.can("Owner", "data.manage") and not roles.can("Moderator", "data.manage") and not roles.can("Editor", "data.manage") and not roles.can(None, "report.view")


def test_settings_defaults_and_validation():
    d = C.DEFAULT_SETTINGS
    assert d["retention_months"] == 12 and d["schedule.group.report_time"] == "18:00" and d["leaderboard.display"] == "names"
    for k in ("report.enabled", "report.paused", "leaderboard.basis", "retention.enabled", "report.catchup_hours"):
        assert k in layers.VALIDATORS and k in d
    assert layers.VALIDATORS["leaderboard.basis"]("Accuracy") == "accuracy" and layers.VALIDATORS["schedule.group.report_time"]("18:30") == "18:30"
    for k, bad in (("leaderboard.basis", "wins"), ("schedule.group.report_time", "6pm"), ("report.catchup_hours", "-1"), ("leaderboard.size", "0")):
        try:
            layers.VALIDATORS[k](bad)
            raise AssertionError(k)
        except ValueError:
            pass
    keys = re.findall(r'"([\w.]+)"', _read("app/cm/report_store.py").split("REPORT_SETTING_KEYS = (")[1].split(")")[0])
    assert len(keys) == 13 and set(keys) <= set(layers.VALIDATORS)


def test_job_kinds_are_registered_and_not_critical():
    from app.cm.test_flow import job_kinds as _tk  # noqa: F401
    handlers = Hall().handlers()
    assert set(RF.job_kinds() + DF.job_kinds()) <= set(handlers)
    assert not any(jobs._is_critical(k) for k in RF.job_kinds() + DF.job_kinds())


def _read(rel):
    return (BACKEND / rel).read_text()


def test_migration_matches_models_and_analytics_has_no_learner_column():
    mig, mod = _read("alembic/versions/0015_reports_retention.py"), _read("app/database/models/cm_report_models.py")
    tables = re.findall(r'__tablename__ = "(\w+)"', mod)
    assert len(tables) == 7 and all(f"CREATE TABLE {t} (" in mig and f"DROP TABLE IF EXISTS {t}" in mig for t in tables)
    assert 'down_revision = "0014"' in mig and 'revision = "0015"' in mig
    block = mod.split("class CmGroupAnalytics")[1].split("class CmRetentionRun")[0]
    assert not re.findall(r"^    learner\w*:", block, re.M)
    ana = mig.split("CREATE TABLE cm_group_analytics")[1].split("CREATE TABLE cm_retention_runs")[0]
    assert "learner" not in ana
    for t in tables:                                                                                        # every model column is in the migration
        cols = re.findall(r"^    (\w+): Mapped", mod.split(f'__tablename__ = "{t}"')[1].split("\nclass ")[0], re.M)
        sql = mig.split(f"CREATE TABLE {t} (")[1].split(")\"\"\"")[0]
        assert all(re.search(rf"^\s+{c} ", sql, re.M) for c in cols), (t, [c for c in cols if not re.search(rf"^\s+{c} ", sql, re.M)])


def test_sql_modules_compile_and_wiring_is_present():
    import py_compile
    for rel in ("app/cm/report_store.py", "app/admin_web/cm_report_router.py", "../bots/student_bot/report_handlers.py", "app/cm/tasks.py"):
        py_compile.compile(str(BACKEND / rel), doraise=True)
    assert "SqlReportMixin" in _read("app/cm/class_store.py") and "report_store.report_counts" in _read("app/admin_web/cm_router.py")
    assert "_plan_reports()" in _read("app/cm/tasks.py") and "report_flow.make_handlers" in _read("app/cm/tasks.py") and "retention_flow.make_handlers" in _read("app/cm/tasks.py")
    assert "include_router(cm_report_router)" in _read("app/admin_web/router.py") and "cm_data_router" in _read("app/admin_web/router.py")
    assert "report_router" in _read("../bots/student_bot/dispatcher.py") and "deletemydata" in _read("../bots/student_bot/dispatcher.py")
    nav = _read("app/admin_web/templates/_cm_nav.html")
    assert "/admin/cm/reports/" in nav and "/admin/cm/data/" in nav


def _env():
    files = {n: _read(f"app/admin_web/templates/{n}") for n in ("cm_reports.html", "cm_report_run.html", "cm_data.html")}
    env = Environment(loader=DictLoader({"base.html": "{% block content %}{% endblock %}", "_cm_nav.html": "", **files}))
    env.filters["cm_when"] = lambda d: d.strftime("%d %b %Y %H:%M UTC") if d else "never"
    return env


def test_templates_render():
    env = _env()
    now = utc("18:00")
    chat = SimpleNamespace(chat_id=G, title="MAY LEARNOL")
    run_ = SimpleNamespace(id=1, period_key="2026-W47", period_start=WEEK.start, period_end=WEEK.end, kind="week", status="posted", due_at=now, participants=7, reports=7, built_at=now, posted_at=now)
    g = {"chat": chat, "runs": [run_], "tz_ok": True, "time": "18:00", "paused": False, "clash": "", "upcoming": [("week", "2026-W48", "x", now)], "settings": [{"key": "report.enabled", "label": "On", "value": True}]}
    html = env.get_template("cm_reports.html").render(role="Owner", groups=[g], PL=RR.PERIOD_LABELS, csrf="t", can_manage=True, can_run=True, can_personal=True, can_data=True)
    assert "MAY LEARNOL" in html and "2026-W47" in html and "export/analytics" in html and "export/leaderboards" in html
    html = env.get_template("cm_reports.html").render(role="Editor", groups=[g], PL=RR.PERIOD_LABELS, csrf="t", can_manage=True, can_run=False, can_personal=False, can_data=False)
    assert "export/analytics" in html and "export/leaderboards" not in html and "Build now" not in html
    a = RR.analyse_group(week_tallies(), [RR.QRow("class", 1, "Tenses", "She ___ home.", 6, 1, "went")], WEEK, threshold=60, min_responders=5)
    ana = SimpleNamespace(source_purged_at=now)
    rep = SimpleNamespace(learner_id=1, username_snapshot="ada", answered=20, correct=15, accuracy=75.0, strengths=["Articles"], weaknesses=["Tenses"], record={"trend": "up"}, status="sent")
    board = SimpleNamespace(rank=1, learner_id=1, username_snapshot="ada", score=15.0, answered=20, correct=15, accuracy=75.0)
    d = {"run": run_, "chat": chat, "analytics": ana, "data": a, "board": [board], "reports": [rep], "messages": [], "sent": {s: 0 for s in RR.REPORT_STATUSES}, "personal": True, "label": "Weekly review"}
    html = env.get_template("cm_report_run.html").render(role="Owner", d=d, SL=RR.SOURCE_LABELS, csrf="t", can_manage=True, can_run=True, can_personal=True, can_data=True)
    assert "Group analytics" in html and "Tenses" in html and "removed by retention" in html and "ada" in html
    html = env.get_template("cm_report_run.html").render(role="Editor", d={**d, "personal": False, "board": [], "reports": []}, SL=RR.SOURCE_LABELS, csrf="t", can_manage=True, can_run=False, can_personal=False, can_data=False)
    assert "ada" not in html and "Owner and Moderators only" in html
    dd = {"enabled": True, "global_months": 12, "groups": [{"chat": chat, "months": 12, "cutoff": date(2025, 11, 23), "learners": 7, "analytics": 5, "purged": 2}],
          "runs": [SimpleNamespace(started_at=now, kind="scheduled", actor="bot", status="done", detail={"totals": {"responses": 3}}, error="")],
          "deletions": [SimpleNamespace(requested_at=now, learner_id=2, chat_id=None, source="learner", requested_by="learner", status="done", completed_at=now, counts={"responses": 7}, notice_status="sent")],
          "targets": RR.RETENTION_TARGETS, "deletion_targets": RR.DELETION_TARGETS}
    html = env.get_template("cm_data.html").render(role="Owner", d=dd, csrf="t", can_manage=True, can_run=True, can_personal=True, can_data=True)
    assert "Run retention now" in html and "Delete this learner" in html and "every group" in html
    html = env.get_template("cm_data.html").render(role="Moderator", d=dd, csrf="t", can_manage=False, can_run=True, can_personal=True, can_data=False)
    assert "Run retention now" not in html and "Only the Owner" in html


def test_delete_texts_and_callback():
    assert RR.parse_delete_cb("dl:y") == "y" and RR.parse_delete_cb("dl:n") == "n" and RR.parse_delete_cb("dl:x") is None and RR.parse_delete_cb("zz:y") is None and RR.parse_delete_cb(None) is None
    assert [d for _l, d in RR.delete_keyboard_data()] == ["dl:y", "dl:n"] and len(RR.ASK_DELETE) < 4000 and "cannot be undone" in RR.ASK_DELETE
