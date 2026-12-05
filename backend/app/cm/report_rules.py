"""Phase 8 rules: reports, leaderboards, group analytics, retention and deletion. Pure: standard library only.

The order of steps is in report_flow.py and retention_flow.py and the SQL is in report_store.py. Everything that can be decided without Telegram or a database is decided here:

  - WHICH period a report covers and WHEN it is made: a week (Monday to Sunday) or a calendar month, made at the report time of the day after it ends    period_of, last_complete, due_instant
  - what one learner's report holds: accuracy, strengths, weaknesses, history, the trend against the period before                                    build_reports
  - the leaderboard of a group for a period (a score beside a name, never a mistake beside one)                                                      rank_learners
  - what the group learns: how many took part, the ideas to revise (never from a small sample), the hardest questions, how participation moved        analyse_group
  - what people read, in British English                                                                                                             the *_text functions
  - how long records are kept, which periods must be summarised before their learner rows go, the CSV an admin exports                              retention_cutoff, snapshot_periods, *_rows
  - the preflight list                                                                                                                               evaluate_report

Privacy by construction: the analytics hold counts and concepts, never a learner. A learner's report is shown to that learner and to admins with the right to see it.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from app.cm import session_rules as R
from app.cm.channel_rules import Check, plan_status, post_instant  # noqa: F401  (plan_status is re-exported for the flow)
from app.cm.session_rules import esc

# ------------------------------------------------------------------ vocabulary
PERIODS = ("week", "month")
PERIOD_LABELS = {"week": "Weekly", "month": "Monthly"}
PERIOD_LOWER = {"week": "week", "month": "month"}
SOURCES = ("class", "takeaway", "test")
SOURCE_LABELS = {"class": "Class questions", "takeaway": "Take-away assignments", "test": "Mock tests and examinations"}
BASES = ("correct", "accuracy")
DISPLAY_MODES = ("names", "ranks", "off")
REPORT_STATUSES = ("", "sending", "sent", "unconfirmed", "unreachable", "skipped")
RUN_STATUSES = ("planned", "building", "built", "posted", "failed", "late")
LEARNER_UNKNOWN = "a learner"
TREND_MIN_ANSWERS = 5               # a trend needs at least this many answers in both periods, so one question cannot make a learner "improve"
TREND_POINTS = 3.0                  # percentage points that count as a change
PARTICIPATION_CHANGE = 0.10         # a change of 10 per cent in learners taking part counts as up or down
HARDEST_SHOWN = 5
ONDEMAND_DAYS = 30                  # /report: the last 30 days, worked out when the learner asks
DELETE_CB = "dl"                    # callback data: dl:y | dl:n
KEEP_FOREVER = ("the deletion log", "the audit log")


# ------------------------------------------------------------------ periods
@dataclass(frozen=True)
class Period:
    kind: str
    start: date
    end: date
    key: str

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1


def period_of(kind: str, day: date) -> Period:
    """The week (Monday to Sunday) or the calendar month that contains `day`."""
    if kind == "week":
        start = day - timedelta(days=day.weekday())
        y, w, _ = start.isocalendar()
        return Period("week", start, start + timedelta(days=6), f"{y}-W{w:02d}")
    if kind == "month":
        start = day.replace(day=1)
        end = (start + timedelta(days=32)).replace(day=1) - timedelta(days=1)
        return Period("month", start, end, f"{start.year}-{start.month:02d}")
    raise ValueError(f"unknown period kind {kind!r}")


def parse_key(kind: str, key: str) -> Period | None:
    """'2026-W46' (week) or '2026-11' (month) back to its period; None for anything else."""
    key = (key or "").strip()
    try:
        if kind == "week":
            m = re.fullmatch(r"(\d{4})-W(\d{2})", key)
            return period_of("week", date.fromisocalendar(int(m[1]), int(m[2]), 1)) if m else None
        if kind == "month":
            m = re.fullmatch(r"(\d{4})-(\d{2})", key)
            return period_of("month", date(int(m[1]), int(m[2]), 1)) if m else None
    except ValueError:
        return None
    return None


def last_complete(kind: str, today: date) -> Period:
    """The latest period that ended before `today` (the group's local date): a period is reported the day after it ends."""
    if kind == "week":
        return period_of("week", today - timedelta(days=today.weekday() + 1))
    return period_of("month", today.replace(day=1) - timedelta(days=1))


def previous_period(p: Period) -> Period:
    return period_of(p.kind, p.start - timedelta(days=1))


def next_period(p: Period) -> Period:
    return period_of(p.kind, p.end + timedelta(days=1))


def due_instant(p: Period, tz: str, clock: str) -> datetime:
    """The UTC moment the report of `p` is made: the group's local `clock` on the day after the period ends."""
    return post_instant(p.end + timedelta(days=1), clock, tz)


def enabled(kind: str, cfg: dict) -> bool:
    return bool(cfg.get("report.enabled", True)) and bool(cfg.get(f"report.{kind}.enabled", True))


def planned_periods(today: date, cfg: dict) -> list[Period]:
    """The periods the settings call for today: the latest complete week and the latest complete month, for each kind that is switched on."""
    return [last_complete(k, today) for k in PERIODS if enabled(k, cfg)]


def clock_of(cfg: dict) -> str | None:
    v = cfg.get("schedule.group.report_time")
    return str(v) if v else None


def catchup_ok(now: datetime, due: datetime, hours: int) -> bool:
    """A report that is later than this is still BUILT (the numbers are true) but not posted or sent by itself; an admin can send it."""
    return now <= due + timedelta(hours=max(0, int(hours)))


def period_label(p: Period) -> str:
    if p.kind == "week":
        return f"{p.start:%A} {p.start.day} {p.start:%B} to {p.end:%A} {p.end.day} {p.end:%B %Y}"
    if p.kind == "month":
        return f"{p.start:%B %Y}"
    return f"{p.start.day} {p.start:%B} to {p.end.day} {p.end:%B %Y}"                   # a custom stretch (the learner's own /report)


def job_step(kind: str, key: str, what: str) -> str:
    return f"rpt.{kind}.{key}.{what}"


# ------------------------------------------------------------------ what the data layer hands over
@dataclass(frozen=True)
class Tally:
    """Answers of one learner on one local day on one concept from one source (class, takeaway or test). The SQL adds them up; skipped questions are not in them."""
    learner: int
    day: date
    source: str
    concept: str
    answered: int
    correct: int


@dataclass(frozen=True)
class QRow:
    """One question's results over the period. No learner is in it."""
    source: str
    qid: int
    concept: str
    text: str
    responders: int
    correct: int
    correct_answer: str = ""


@dataclass(frozen=True)
class Point:
    """An earlier report of a learner: (period key, answers, accuracy per cent). Read back from the stored reports."""
    key: str
    answered: int
    accuracy: float | None


def pct(ok: int, n: int) -> float | None:
    return round(ok * 100 / n, 1) if n else None


def whole(x: float | None) -> str:
    return "-" if x is None else f"{int(round(x))}%"


# ------------------------------------------------------------------ a learner's report
@dataclass(frozen=True)
class LearnerReport:
    learner: int
    answered: int
    correct: int
    accuracy: float | None
    strengths: tuple[str, ...]
    weaknesses: tuple[str, ...]
    by_source: dict            # source -> [answered, correct]
    concepts: dict             # concept -> [answered, correct]
    active_days: int
    history: tuple[Point, ...]
    trend: str                 # up | down | steady | first | few | none
    previous_accuracy: float | None = None

    def to_record(self) -> dict:
        return {"by_source": {k: list(v) for k, v in self.by_source.items()}, "concepts": {k: list(v) for k, v in self.concepts.items()}, "active_days": self.active_days,
                "trend": self.trend, "previous_accuracy": self.previous_accuracy,
                "history": [{"key": p.key, "answered": p.answered, "accuracy": p.accuracy} for p in self.history]}

    @staticmethod
    def from_record(learner: int, answered: int, correct: int, accuracy: float | None, strengths, weaknesses, rec: dict) -> LearnerReport:
        rec = rec or {}
        return LearnerReport(learner, answered, correct, accuracy, tuple(strengths or ()), tuple(weaknesses or ()),
                             {k: list(v) for k, v in (rec.get("by_source") or {}).items()}, {k: list(v) for k, v in (rec.get("concepts") or {}).items()},
                             int(rec.get("active_days", 0)), tuple(Point(h["key"], int(h["answered"]), h.get("accuracy")) for h in rec.get("history") or ()),
                             rec.get("trend", "none"), rec.get("previous_accuracy"))


def trend_of(accuracy: float | None, answered: int, previous: Point | None) -> str:
    if answered == 0 or accuracy is None:
        return "none"
    if previous is None or previous.accuracy is None:
        return "first"
    if answered < TREND_MIN_ANSWERS or previous.answered < TREND_MIN_ANSWERS:
        return "few"
    diff = accuracy - previous.accuracy
    return "up" if diff >= TREND_POINTS else "down" if diff <= -TREND_POINTS else "steady"


def build_reports(tallies: list[Tally], *, threshold: int, past: dict[int, list[Point]] | None = None, history_periods: int = 6, previous_key: str | None = None) -> list[LearnerReport]:
    """One report for each learner who answered at least one question in the period. `past` holds each learner's earlier reports of the same kind, oldest first; the one
    for `previous_key` (the period just before this one) is what the trend is measured against. Strengths and weaknesses use the Phase 3 rule (a concept counts after two answers)."""
    per: dict[int, dict] = {}
    for t in tallies:
        if t.answered <= 0:
            continue
        d = per.setdefault(t.learner, {"answered": 0, "correct": 0, "src": {}, "con": {}, "days": set()})
        d["answered"] += t.answered
        d["correct"] += t.correct
        s = d["src"].setdefault(t.source, [0, 0])
        s[0] += t.answered
        s[1] += t.correct
        c = d["con"].setdefault(t.concept, [0, 0])
        c[0] += t.answered
        c[1] += t.correct
        d["days"].add(t.day)
    out = []
    for learner in sorted(per):
        d = per[learner]
        earlier = (past or {}).get(learner, [])
        prev = next((p for p in earlier if p.key == previous_key), None) if previous_key else (earlier[-1] if earlier else None)
        strong, weak = R.strengths_weaknesses({c: (v[0], v[1]) for c, v in d["con"].items()}, threshold)
        acc = pct(d["correct"], d["answered"])
        out.append(LearnerReport(learner, d["answered"], d["correct"], acc, tuple(strong), tuple(weak), d["src"], d["con"], len(d["days"]),
                                 tuple(earlier[-history_periods:]) if history_periods > 0 else (), trend_of(acc, d["answered"], prev), prev.accuracy if prev else None))
    return out


# ------------------------------------------------------------------ the leaderboard
@dataclass(frozen=True)
class Entry:
    rank: int
    learner: int
    score: float
    answered: int
    correct: int
    accuracy: float


def rank_learners(reports: list[LearnerReport], basis: str = "correct", min_answers: int = 10) -> list[Entry]:
    """'correct' ranks by the number of correct answers; 'accuracy' ranks by per cent correct among learners with at least `min_answers` answers (so one lucky answer cannot
    win). Ties are broken by accuracy, then by the number of answers; learners equal in all of them share a rank (1, 2, 2, 4)."""
    rows = []
    for r in reports:
        if r.answered <= 0 or r.accuracy is None:
            continue
        if basis == "accuracy":
            if r.answered < max(1, int(min_answers)):
                continue
            score = r.accuracy
        else:
            if r.correct <= 0:
                continue
            score = float(r.correct)
        rows.append((score, r.accuracy, r.answered, r))
    rows.sort(key=lambda t: (-t[0], -t[1], -t[2], t[3].learner))
    out: list[Entry] = []
    for i, (score, acc, n, r) in enumerate(rows):
        same = i and (score, acc, n) == (rows[i - 1][0], rows[i - 1][1], rows[i - 1][2])
        out.append(Entry(out[-1].rank if same else i + 1, r.learner, score, n, r.correct, acc))
    return out


def place_of(entries: list[Entry], learner: int) -> tuple[int, int] | None:
    for e in entries:
        if e.learner == learner:
            return e.rank, len(entries)
    return None


def score_text(e: Entry, basis: str) -> str:
    return f"{int(e.score)} correct" if basis != "accuracy" else f"{int(round(e.score))}%"


def entry_label(username: str | None, mode: str) -> str:
    """'names' shows the learner's Telegram username when they have one; 'ranks' shows no name at all. Only a score is ever shown beside it."""
    if mode == "names":
        return "@" + username.lstrip("@") if username else LEARNER_UNKNOWN
    return ""


# ------------------------------------------------------------------ the group's analytics
def analyse_group(tallies: list[Tally], qrows: list[QRow], period: Period, *, threshold: int, min_responders: int, previous: dict | None = None, shown: int = HARDEST_SHOWN) -> dict:
    """Aggregates only: counts, concepts, questions, days. No learner appears, so this is what stays after the learners' own rows are purged.
    A concept is 'to revise' only when at least `min_responders` different learners answered on it and fewer than `threshold` per cent of the answers were right
    (the Phase 3 small-sample rule); a question is 'hardest' on the same condition."""
    people: set[int] = set()
    answers = correct = 0
    src: dict[str, dict] = {s: {"answers": 0, "correct": 0, "who": set()} for s in SOURCES}
    con: dict[str, dict] = {}
    days: dict[date, dict] = {}
    for t in tallies:
        if t.answered <= 0:
            continue
        people.add(t.learner)
        answers += t.answered
        correct += t.correct
        s = src.setdefault(t.source, {"answers": 0, "correct": 0, "who": set()})
        s["answers"] += t.answered
        s["correct"] += t.correct
        s["who"].add(t.learner)
        c = con.setdefault(t.concept, {"answers": 0, "correct": 0, "who": set()})
        c["answers"] += t.answered
        c["correct"] += t.correct
        c["who"].add(t.learner)
        d = days.setdefault(t.day, {"answers": 0, "who": set()})
        d["answers"] += t.answered
        d["who"].add(t.learner)
    concepts = sorted(({"concept": k, "answers": v["answers"], "correct": v["correct"], "learners": len(v["who"])} for k, v in con.items()), key=lambda x: (x["correct"] / x["answers"], -x["answers"], x["concept"]))
    revise = [c for c in concepts if c["learners"] >= min_responders and c["correct"] * 100 < threshold * c["answers"]]
    eligible = [q for q in qrows if q.responders >= min_responders]
    hardest = sorted((q for q in eligible if q.correct < q.responders), key=lambda q: (q.correct / q.responders, -q.responders, q.source, q.qid))[:max(0, shown)]
    daily = []
    d = period.start
    while d <= period.end:
        v = days.get(d)
        daily.append({"day": d.isoformat(), "learners": len(v["who"]) if v else 0, "answers": v["answers"] if v else 0})
        d += timedelta(days=1)
    active = [x["learners"] for x in daily if x["learners"]]
    record = {"kind": period.kind, "key": period.key, "start": period.start.isoformat(), "end": period.end.isoformat(), "participants": len(people), "answers": answers, "correct": correct,
              "accuracy": pct(correct, answers), "small_sample": len(people) < min_responders, "min_responders": min_responders, "threshold": threshold,
              "by_source": {k: {"answers": v["answers"], "correct": v["correct"], "learners": len(v["who"])} for k, v in src.items() if v["answers"]},
              "concepts": concepts, "revise": revise,
              "hardest": [{"source": q.source, "id": q.qid, "concept": q.concept, "text": q.text, "responders": q.responders, "correct": q.correct, "correct_answer": q.correct_answer} for q in hardest],
              "hardest_hidden": sum(1 for q in qrows if q.responders < min_responders and q.correct < q.responders),
              "daily": daily, "active_days": len(active), "avg_daily_learners": round(sum(active) / len(active), 1) if active else 0.0}
    record["participation"] = participation_trend(len(people), answers, previous, min_responders)
    return record


def participation_trend(learners: int, answers: int, previous: dict | None, min_responders: int) -> dict:
    """How participation moved against the period before. 'first' = nothing to compare with; 'small' = too few learners in both periods to call it a trend."""
    if not previous:
        return {"trend": "first", "previous_learners": None, "previous_answers": None}
    pl, pa = int(previous.get("participants", 0)), int(previous.get("answers", 0))
    base = {"previous_learners": pl, "previous_answers": pa}
    if learners < min_responders and pl < min_responders:
        return {"trend": "small", **base}
    if pl == 0:
        return {"trend": "up" if learners else "steady", **base}
    change = (learners - pl) / pl
    return {"trend": "up" if change >= PARTICIPATION_CHANGE else "down" if change <= -PARTICIPATION_CHANGE else "steady", **base}


# ------------------------------------------------------------------ what people read
def _bul(items: list[str]) -> str:
    return "\n".join(f"\u2022 {esc(i)}" for i in items)


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def trend_sentence(r: LearnerReport, p: Period) -> str:
    prev = f"the previous {PERIOD_LOWER.get(p.kind, 'period')}"
    if r.trend == "up":
        return f"That is up from {whole(r.previous_accuracy)} in {prev}."
    if r.trend == "down":
        return f"That is down from {whole(r.previous_accuracy)} in {prev}. A few good practice sessions will bring it back up."
    if r.trend == "steady":
        return f"That is about the same as {prev} ({whole(r.previous_accuracy)})."
    if r.trend == "few":
        return f"There were too few answers in one of the two {PERIOD_LOWER.get(p.kind, 'period')}s to say whether you are improving."
    return ""


def private_report_text(p: Period, r: LearnerReport, *, threshold: int, place: tuple[int, int] | None, show_place: bool, label: str | None = None) -> str:
    """One learner's own report. Their name is not in it and nobody else sees it."""
    title = f"Your {PERIOD_LOWER.get(p.kind, 'period')}ly report" if label is None else label
    out = [f"<b>{esc(title)}: {esc(period_label(p))}</b>"]
    if r.answered == 0:
        return "\n\n".join(out + ["You did not answer any questions in this period. Your next class, take-away or test will appear in your next report."])
    out.append(f"You answered {_plural(r.answered, 'question')} and {r.correct} {'was' if r.correct == 1 else 'were'} correct: {R.fmt_rate(r.correct, r.answered)}.")
    t = trend_sentence(r, p)
    if t:
        out.append(t)
    if show_place and place:
        out.append(f"Your place on the leaderboard: {place[0]} of {_plural(place[1], 'learner')} who took part.")
    if r.active_days:
        out.append(f"You were active on {_plural(r.active_days, 'day')}.")
    srcs = [f"{SOURCE_LABELS[s]}: {R.fmt_rate(v[1], v[0])}" for s, v in ((s, r.by_source[s]) for s in SOURCES if s in r.by_source) if v[0]]
    if len(srcs) > 1 or (srcs and "class" not in r.by_source):
        out.append("<b>Where your answers came from</b>\n" + _bul(srcs))
    if r.strengths:
        out.append("<b>Your strengths</b>\n" + _bul(list(r.strengths)))
    out.append("<b>What to work on</b>\n" + (_bul(list(r.weaknesses)) if r.weaknesses else f"No idea fell below {threshold}%. Keep it up."))
    if r.history:
        line = ", ".join(f"{h.key}: {whole(h.accuracy)}" for h in r.history if h.accuracy is not None)
        if line:
            out.append(f"<b>Your recent {PERIOD_LOWER.get(p.kind, 'period')}s</b>\n{esc(line)}.")
    out.append("<i>Only you can see this report.</i>")
    return "\n\n".join(x for x in out if x)


def group_post_text(p: Period, a: dict, entries: list[Entry], names: dict[int, str | None], *, mode: str, basis: str, size: int, shown: int, private_sent: bool) -> str:
    """The group's review of a period: aggregates with their counts, and a score beside a name (never a mistake beside one)."""
    out = [f"<b>{PERIOD_LABELS[p.kind]} review: {esc(period_label(p))}</b>"]
    n = int(a["participants"])
    if n == 0:
        return "\n\n".join(out + ["No one answered a question in this period, so there is nothing to report."])
    out.append(f"{_plural(n, 'learner')} took part and answered {a['answers']} questions: {R.fmt_rate(a['correct'], a['answers'])}.")
    if a.get("small_sample"):
        out.append(f"Fewer than {a['min_responders']} learners took part, so treat these figures as a rough guide.")
    part = a.get("participation") or {}
    prev = f"the previous {PERIOD_LOWER[p.kind]}"
    if part.get("trend") == "up":
        out.append(f"Participation is up: {_plural(n, 'learner')}, compared with {part['previous_learners']} in {prev}.")
    elif part.get("trend") == "down":
        out.append(f"Participation is down: {_plural(n, 'learner')}, compared with {part['previous_learners']} in {prev}. Every learner who joins in helps the whole group.")
    elif part.get("trend") == "steady":
        out.append(f"Participation is steady: {_plural(n, 'learner')}, compared with {part['previous_learners']} in {prev}.")
    revise = a.get("revise") or []
    if revise:
        out.append("<b>Ideas to revise</b>\n" + "\n".join(f"\u2022 {esc(c['concept'])}: {R.fmt_rate(c['correct'], c['answers'])}, {_plural(c['learners'], 'learner')}" for c in revise[:shown])
                   + "\nWe will come back to these in the lessons that follow.")
    elif a.get("small_sample"):
        out.append("With so few learners I cannot say which ideas the group should revise. Each learner has their own corrections in their private report.")
    else:
        out.append(f"No idea fell below {a['threshold']}%. Well done.")
    hard = (a.get("hardest") or [])[:max(0, min(shown, 3))]
    if hard:
        parts = ["<b>The questions most people missed</b>"]
        for q in hard:
            parts.append(f"<b>{esc(q['text'])}</b>\nCorrect answer: <b>{esc(q['correct_answer'])}</b>. {R.fmt_rate(q['correct'], q['responders'])}.")
        out.append("\n\n".join(parts))
    if mode != "off" and entries:
        rows = []
        for e in entries[:max(1, size)]:
            who = entry_label(names.get(e.learner), mode)
            rows.append(f"{e.rank}. " + (f"{esc(who)} \u2013 " if who else "") + score_text(e, basis))
        how = "most correct answers" if basis != "accuracy" else "highest accuracy"
        out.append(f"<b>Leaderboard</b> ({how})\n" + "\n".join(rows) + (f"\nand {len(entries) - size} more." if len(entries) > size else ""))
    if private_sent:
        out.append("Everyone who took part has received a private report.")
    return "\n\n".join(out)


def ondemand_text(sections: list[tuple[str, Period, LearnerReport]], threshold: int) -> str:
    """/report: the last 30 days, worked out when the learner asks. One section for each group the learner has answered in."""
    if not sections:
        return "I have no answers from you in the last 30 days, so there is nothing to report yet. Join in a class, a take-away or a test and ask me again."
    return "\n\n\u2014\u2014\u2014\n\n".join(private_report_text(p, r, threshold=threshold, place=None, show_place=False, label=f"Your report for {title}") for title, p, r in sections)


ASK_DELETE = ("<b>Delete your learning data?</b>\n\nThis removes everything the MAY LEARNOL groups hold about you: your answers in classes, your take-away assignments, your mock test and "
              "examination attempts, your statistics, your reports and your place on the leaderboards.\n\nWhat stays: totals for the whole group, which no longer say who answered "
              "what, and the messages already posted in a group, which only that group's admins can delete. Your account, level, words and Pro subscription are separate and are not touched by this.\n\n"
              "This cannot be undone. Do you want to go ahead?")
DELETE_DONE = ("Your learning data has been deleted from the MAY LEARNOL groups. If you join in again later, a new record starts from that day.\n\n"
               "Backups of the system keep older copies until they expire; if a backup is ever restored, this deletion is carried out again before anyone can see the data.")
DELETE_CANCELLED = "Nothing was deleted."
DELETE_PENDING = "Your request is already being carried out. I will tell you when it is done."
DELETE_BUSY = "I could not record your request just now. Please try again in a few minutes."
NO_REPORT_YET = "You have no report yet. Reports are made on the first day after each week and each month. Ask me for /report to see your last 30 days now."
REPORT_STALE = "That request has expired. Send /deletemydata again if you still want to delete your data."


def delete_keyboard_data() -> list[tuple[str, str]]:
    return [("Yes, delete my data", f"{DELETE_CB}:y"), ("No, keep it", f"{DELETE_CB}:n")]


def parse_delete_cb(data: str | None) -> str | None:
    if not data:
        return None
    parts = data.split(":")
    return parts[1] if len(parts) == 2 and parts[0] == DELETE_CB and parts[1] in ("y", "n") else None


# ------------------------------------------------------------------ retention and deletion
def add_months(d: date, n: int) -> date:
    m = d.year * 12 + (d.month - 1) + n
    y, mo = divmod(m, 12)
    mo += 1
    last = (date(y + (mo == 12), mo % 12 + 1, 1) - timedelta(days=1)).day
    return date(y, mo, min(d.day, last))


def retention_cutoff(today: date, months: int) -> date:
    """Records older than this local date are removed (months back from today)."""
    return add_months(today, -max(1, int(months)))


def snapshot_periods(first_day: date | None, cutoff: date, today: date) -> list[Period]:
    """The complete weeks and months that start before the cutoff and whose learner rows are about to go. Each is summarised first (the analytics keep them, anonymously)."""
    if first_day is None:
        return []
    out: list[Period] = []
    for kind in PERIODS:
        p = period_of(kind, first_day)
        while p.start < cutoff and p.end < today:
            out.append(p)
            p = next_period(p)
    return out


RETENTION_TARGETS = (
    ("responses", "Answers to class questions"), ("submissions", "Take-away assignment submissions and answers"), ("assignment_requests", "Take-away assignment requests"),
    ("test_attempts", "Mock test and examination attempts and answers"), ("test_requests", "Mock test and examination requests"), ("learner_stats", "Learner statistics"),
    ("reports", "Learner reports"), ("leaderboards", "Leaderboard rows"), ("activity", "Activity log entries"), ("jobs", "Finished jobs and dead-job records"),
    ("alerts", "Resolved alerts"),
)
DELETION_TARGETS = (
    ("responses", "Answers to class questions"), ("submissions", "Take-away assignment submissions and answers"), ("assignment_requests", "Take-away assignment requests"),
    ("test_attempts", "Mock test and examination attempts and answers"), ("test_requests", "Mock test and examination requests"), ("learner_stats", "Learner statistics"),
    ("reports", "Learner reports"), ("leaderboards", "Leaderboard rows"), ("feedback_counts", "Daily private-feedback counters"),
)


def total(counts: dict) -> int:
    return sum(int(v) for v in (counts or {}).values() if isinstance(v, (int, float)))


# ------------------------------------------------------------------ the export an admin downloads
def csv_safe(v) -> str:
    """A cell that a spreadsheet would run as a formula is made plain text (a leading apostrophe). Numbers are written as they are."""
    if v is None:
        return ""
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, (int, float)):
        return str(v)
    s = str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


REPORT_HEADER = ["period", "period_key", "learner_id", "username", "answered", "correct", "accuracy_percent", "strengths", "weaknesses", "trend", "active_days", "sent"]
LEADERBOARD_HEADER = ["period", "period_key", "rank", "learner_id", "username", "score", "answered", "correct", "accuracy_percent"]
ANALYTICS_HEADER = ["period", "period_key", "section", "name", "answers", "correct", "learners_or_responders", "detail"]


def report_rows(rows: list[dict]) -> list[list]:
    return [[r["period"], r["period_key"], r["learner_id"], r.get("username") or "", r["answered"], r["correct"], r.get("accuracy") if r.get("accuracy") is not None else "",
             "; ".join(r.get("strengths") or ()), "; ".join(r.get("weaknesses") or ()), (r.get("record") or {}).get("trend", ""), (r.get("record") or {}).get("active_days", ""),
             r.get("status") or ""] for r in rows]


def leaderboard_rows(rows: list[dict]) -> list[list]:
    return [[r["period"], r["period_key"], r["rank"], r["learner_id"], r.get("username") or "", r["score"], r["answered"], r["correct"], r.get("accuracy") if r.get("accuracy") is not None else ""]
            for r in rows]


def analytics_rows(records: list[dict]) -> list[list]:
    """Anonymised: one line for each fact. No learner appears."""
    out: list[list] = []
    for a in records:
        k, key = a["kind"], a["key"]
        out.append([k, key, "summary", "participants", a["answers"], a["correct"], a["participants"], f"accuracy {a['accuracy']}" if a.get("accuracy") is not None else ""])
        for s, v in (a.get("by_source") or {}).items():
            out.append([k, key, "source", SOURCE_LABELS.get(s, s), v["answers"], v["correct"], v["learners"], ""])
        for c in a.get("concepts") or ():
            out.append([k, key, "concept", c["concept"], c["answers"], c["correct"], c["learners"], "revise" if c in (a.get("revise") or []) else ""])
        for q in a.get("hardest") or ():
            out.append([k, key, "hardest_question", q["text"], q["responders"], q["correct"], q["responders"], f"{q['source']}; answer: {q['correct_answer']}"])
        for d in a.get("daily") or ():
            out.append([k, key, "day", d["day"], d["answers"], "", d["learners"], ""])
        part = a.get("participation") or {}
        out.append([k, key, "participation", part.get("trend", ""), "", "", a["participants"], f"previous {part.get('previous_learners')}"])
    return out


# ------------------------------------------------------------------ the preflight
@dataclass(frozen=True)
class ReportFacts:
    kind: str
    timezone_valid: bool
    enabled: bool
    paused: bool
    bot: str = "ok"
    bot_detail: str = ""
    answers: int = 0                  # answers in the period the report will cover so far
    clash: str = ""                   # the report time falls inside a class or a sound lesson
    private: bool = True


ALERTS = {"schedule": ("report_schedule_invalid", "critical"), "bot": ("report_bot_cannot_post", "critical"), "clash": ("report_clash", "warning")}


def evaluate_report(f: ReportFacts) -> list[Check]:
    out: list[Check] = []

    def add(id_: str, status: str, detail: str, name: str) -> None:
        out.append(Check(id_, status, detail, name))

    label = f"{PERIOD_LOWER[f.kind]}ly report"
    if not f.timezone_valid:
        add("schedule", "fail", "The group has no valid timezone, so the report cannot be timed.", "Timezone and schedule")
    elif not f.enabled:
        add("schedule", "skip", f"The {label} is switched off for this group.", "Timezone and schedule")
    else:
        add("schedule", "pass", "Timezone and report time are valid.", "Timezone and schedule")
    if not f.enabled or not f.timezone_valid:
        return out
    add("paused", "fail" if f.paused else "pass", "Reports are paused, so nothing will be built, posted or sent until they are resumed." if f.paused else "Reports are on.", "Not paused")
    if f.bot == "ok":
        add("bot", "pass", "The bot is an admin of the group with the rights it needs.", "Bot ready in the group")
    elif f.bot == "unknown":
        add("bot", "warn", f"Telegram could not be asked about the bot's rights. {f.bot_detail}".strip(), "Bot ready in the group")
    else:
        add("bot", "fail", f"The bot cannot post the review in the group. {f.bot_detail}".strip(), "Bot ready in the group")
    add("data", "pass", f"{f.answers} answer(s) so far in the period." if f.answers else "No answers so far in the period: the review will say there is nothing to report.", "Data for the period")
    if f.clash:
        add("clash", "warn", f.clash, "No clash with a lesson")
    return out


def alert_for(check: Check) -> tuple[str, str] | None:
    if check.status in ("pass", "skip") or check.id not in ALERTS:
        return None
    t, on_fail = ALERTS[check.id]
    return t, on_fail if check.status == "fail" else "warning"


def alert_types() -> list[str]:
    return [v[0] for v in ALERTS.values()]


def time_clash(clock: str | None, cfg: dict) -> str:
    """The report time falls inside the daily class (from its start, for the class cap) or after the Sound lesson opens: the post would interrupt a lesson."""
    if not clock:
        return ""

    def mins(v) -> int | None:
        try:
            h, m = str(v).split(":")
            return int(h) * 60 + int(m)
        except (ValueError, AttributeError):
            return None
    at = mins(clock)
    start = mins(cfg.get("schedule.group.class_start"))
    if at is not None and start is not None and start <= at < start + int(cfg.get("class_cap_minutes", 240)):
        return f"The report time {clock} falls inside the daily class, which starts at {cfg['schedule.group.class_start']}. Choose a time after the class."
    return ""
