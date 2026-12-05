"""SQL side of Phase 4: the class flow's repository, the Classroom page operations, the mistake log and the numbers for the Overview.

Every dashboard operation checks the role (app/cm/roles.py) and writes an audit entry, exactly like session_store.py.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import and_, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.administration.audit import audit
from app.cm import class_flow as flow
from app.cm import class_rules as K
from app.cm import group_rules, lesson_ai, mistakes, roles, store
from app.cm import session_flow as sflow
from app.cm import session_rules as R
from app.cm import session_store as ss
from app.cm.assign_store import SqlAssignMixin
from app.cm.test_store import SqlTestMixin
from app.cm.report_store import SqlReportMixin
from app.cm import settings_layers as layers
from app.cm.group_store import _Enq, _info as _group_info
from app.cm.jobs import make_key
from app.core.errors import ValidationFailure
from app.database.models import CmChat, CmConceptStat, CmGroupSettings, CmJob, CmPermissionBackup, CmSession, User
from app.database.models.cm_class_models import CmClassDay, CmFeedbackCount, CmLessonPlan, CmLockState, CmMistakeLog
from app.database.session import sync_session


# ================================================================ the flow's repository
def _view(p: CmLessonPlan) -> K.PlanView:
    names = frozenset(R.norm_concept(c["name"]) for s in (p.sections or []) for c in s.get("concepts", []))
    return K.PlanView(p.id, p.status, p.day, p.priority, p.carryover_flag, names, p.topic)


def _record(p: CmLessonPlan) -> flow.LessonRecord:
    return flow.LessonRecord(p.id, p.chat_id, p.day, p.topic, p.intro, list(p.objectives or []), list(p.understand or []), p.estimated_minutes,
                             list(p.sections or []), list(p.assessment or []), p.carryover_flag, p.status, p.priority, list(p.practice or []))


def _cd(r: CmClassDay) -> flow.ClassDay:
    return flow.ClassDay(r.id, r.chat_id, r.day, r.lesson_plan_id, r.carry_plan_id, r.session_id, tuple(r.weak_concepts or ()), r.review_done_at,
                         r.topic_announced_at, r.reminder_sent_at, r.closed_at, r.outcome, tuple(r.dropped or ()), r.note)


class SqlClassRepo(SqlReportMixin, SqlTestMixin, SqlAssignMixin, ss.SqlSessionRepo):
    """class_flow.ClassRepo on a session. Inherits sessions, the outbox, jobs, alerts, audit, settings and the lock from the Phase 3 repository."""

    # ---- groups
    def group(self, chat_id):
        chat = self.s.get(CmChat, chat_id)
        gs = self.s.get(CmGroupSettings, chat_id) if chat is not None else None
        out = _group_info(chat, gs) if chat is not None and gs is not None and chat.type in group_rules.GROUP_TYPES else None
        self.s.commit()
        return out

    def connected_groups(self):
        rows = self.s.execute(select(CmChat, CmGroupSettings).join(CmGroupSettings, CmGroupSettings.chat_id == CmChat.chat_id)
                              .where(CmChat.type.in_(group_rules.GROUP_TYPES), CmChat.status == "active", CmGroupSettings.active.is_(True))).all()
        out = [_group_info(c, g) for c, g in rows]
        self.s.commit()
        return out

    def reschedule(self, key, run_at):
        r = self.s.execute(update(CmJob).where(CmJob.idempotency_key == key, CmJob.status == "pending", CmJob.run_at != run_at).values(run_at=run_at))
        self.s.commit()
        return (r.rowcount or 0) > 0

    # ---- lessons
    def plan_views(self, chat_id):
        rows = list(self.s.scalars(select(CmLessonPlan).where(CmLessonPlan.chat_id == chat_id, CmLessonPlan.status.in_(("approved", "scheduled")))))
        out = [_view(p) for p in rows]
        self.s.commit()
        return out

    def lesson(self, plan_id):
        p = self.s.get(CmLessonPlan, plan_id, populate_existing=True)
        out = _record(p) if p is not None else None
        self.s.commit()
        return out

    def count_flagged_lessons(self, chat_id):
        n = self.s.scalar(select(func.count()).select_from(CmLessonPlan).where(CmLessonPlan.chat_id == chat_id, CmLessonPlan.status.in_(("flagged", "draft")))) or 0
        self.s.commit()
        return n

    def revision_concepts(self, chat_id):
        rows = list(self.s.scalars(select(CmConceptStat).where(CmConceptStat.chat_id == chat_id, CmConceptStat.flagged.is_(True))))
        out = {R.norm_concept(r.label): r.label for r in rows}
        self.s.commit()
        return out

    # ---- class days
    def _day_row(self, chat_id, day, now=None, create=True):
        r = self.s.scalar(select(CmClassDay).where(CmClassDay.chat_id == chat_id, CmClassDay.day == day).with_for_update())
        if r is None and create:
            self.s.execute(pg_insert(CmClassDay).values(chat_id=chat_id, day=day, weak_concepts=[], dropped=[], created_at=now or store.now_utc())
                           .on_conflict_do_nothing(index_elements=[CmClassDay.chat_id, CmClassDay.day]))
            r = self.s.scalar(select(CmClassDay).where(CmClassDay.chat_id == chat_id, CmClassDay.day == day).with_for_update())
        return r

    def class_day(self, chat_id, day):
        r = self.s.scalar(select(CmClassDay).where(CmClassDay.chat_id == chat_id, CmClassDay.day == day))
        out = _cd(r) if r is not None else None
        self.s.commit()
        return out

    def set_review(self, chat_id, day, weak, now):
        r = self._day_row(chat_id, day, now)
        r.weak_concepts, r.review_done_at = list(weak), now
        self.s.commit()

    def set_outcome(self, chat_id, day, outcome, note, now):
        r = self._day_row(chat_id, day, now)
        r.outcome, r.note = outcome, note[:500]
        self.s.commit()

    def open_class(self, chat_id, day, lesson_id, carry_id, plan, extra_settings, title, start_at, now):
        """One transaction: the session, the day's row, the plans' new status and the start job. Either all of it exists or none of it."""
        live = self.s.scalar(select(CmSession).where(CmSession.chat_id == chat_id, CmSession.status.in_(R.LIVE_STATUSES)))
        if live is not None:
            self.s.rollback()
            raise sflow.SessionBlocked(f"'{live.title}' is already {live.status} in this group, so the class cannot be queued yet")
        cfg = self.settings(chat_id, now)
        settings = {**R.session_settings(cfg, "class"), **extra_settings}
        row = CmSession(chat_id=chat_id, kind="class", day=day, status="scheduled", title=title[:R.TITLE_MAX], plan=plan,
                        cursor={"phase": "start", "sec": 0, "con": 0, "att": 1}, settings=settings, is_test=False, created_by="system", created_at=now, updated_at=now)
        self.s.add(row)
        self.s.flush()
        cd = self._day_row(chat_id, day, now)
        cd.lesson_plan_id, cd.carry_plan_id, cd.session_id, cd.outcome, cd.closed_at, cd.dropped = lesson_id, carry_id, row.id, "", None, []
        for pid in (lesson_id, carry_id):
            if pid is not None:
                self.s.execute(update(CmLessonPlan).where(CmLessonPlan.id == pid).values(status="scheduled", updated_at=now))
        sflow.enqueue_start(_Enq(self.s), row.id, chat_id, day, start_at)
        sid = row.id
        self.s.commit()
        return sid

    def mark_announced(self, chat_id, day, now):
        r = self._day_row(chat_id, day, now)
        r.topic_announced_at = now
        if r.note == "changed":
            r.note = ""
        self.s.commit()

    def mark_reminded(self, chat_id, day, now):
        r = self._day_row(chat_id, day, now)
        r.reminder_sent_at = now
        self.s.commit()

    def unclosed_classes(self):
        rows = self.s.execute(select(CmClassDay, CmSession).join(CmSession, CmSession.id == CmClassDay.session_id)
                              .where(CmClassDay.closed_at.is_(None), CmSession.status.in_(("done", "unfinished", "cancelled")))).all()
        out = [(_cd(c), ss._info(s)) for c, s in rows]
        self.s.commit()
        return out

    def closed_sending_pieces(self):
        """Phase 9: messages of a session that is over (done, unfinished, cancelled) which are still 'sending'. The process died between claiming the send and
        writing its result; the session's job will never come back to them, so nothing else would ever decide what happened to them."""
        from app.database.models import CmSessionMessage

        rows = self.s.execute(select(CmSessionMessage.id, CmSession.id, CmSession.chat_id, CmSession.title, CmSessionMessage.msg_key)
                              .join(CmSession, CmSession.id == CmSessionMessage.session_id)
                              .where(CmSessionMessage.status == "sending", CmSession.status.in_(("done", "unfinished", "cancelled")))).all()
        self.s.commit()
        return [(r[0], r[1], r[2], r[3], r[4]) for r in rows]

    def close_class(self, class_day_id, session_id, outcome, dropped, carry, now):
        cd = self.s.get(CmClassDay, class_day_id, with_for_update=True)
        if cd is None or cd.closed_at is not None:
            self.s.commit()
            return
        cd.closed_at, cd.outcome, cd.dropped = now, outcome, list(dropped)
        used = outcome in ("done", "unfinished")
        for pid in (cd.lesson_plan_id, cd.carry_plan_id):
            if pid is not None:
                self.s.execute(update(CmLessonPlan).where(CmLessonPlan.id == pid).values(
                    status="used" if used else "approved", used_session_id=session_id if used else None, priority=False, updated_at=now))
        if carry:
            self.s.add(CmLessonPlan(chat_id=cd.chat_id, day=carry["for_day"], topic=carry["topic"], intro=carry["intro"], objectives=carry["objectives"],
                                    understand=carry["understand"], estimated_minutes=None, sections=carry["sections"], assessment=[], practice=carry.get("practice", []), carryover_flag=True,
                                    status="approved", flag_reason="", priority=False, origin="carryover", validation={}, source_session_id=session_id,
                                    created_by="system", approved_by="system", approved_at=now, created_at=now, updated_at=now))
        self.s.commit()

    # ---- locks
    def open_locks(self):
        rows = self.s.execute(select(CmLockState, CmSession.status).outerjoin(CmSession, CmSession.id == CmLockState.session_id)
                              .where(CmLockState.unlocked_at.is_(None))).all()
        out = [(l.chat_id, l.session_id, st, l.locked_at or l.created_at) for l, st in rows]
        self.s.commit()
        return out

    def unlock_job_active(self, chat_id):
        n = self.s.scalar(select(func.count()).select_from(CmJob).where(CmJob.chat_id == chat_id, CmJob.kind == flow.KIND_UNLOCK,
                                                                        CmJob.status.in_(("pending", "retry", "running")))) or 0
        self.s.commit()
        return n > 0

    # ---- mistakes
    def mistake_rows(self, chat_id, since):
        rows = self.s.execute(select(CmMistakeLog.category, CmMistakeLog.anonymised_example, func.sum(CmMistakeLog.count))
                              .where(CmMistakeLog.chat_id == chat_id, CmMistakeLog.day >= since).group_by(CmMistakeLog.category, CmMistakeLog.anonymised_example)).all()
        out = [(c, e, int(n)) for c, e, n in rows]
        self.s.commit()
        return out


@contextmanager
def repo_session():
    with sync_session() as s:
        yield SqlClassRepo(s)


def reconcile_sync(gw=None) -> dict[str, int]:
    """Every minute, from the worker: close out finished classes and queue unlocks for locks nobody holds."""
    import asyncio

    with repo_session() as repo:
        return asyncio.run(flow.reconcile(repo, gw, store.now_utc()))


def plan_classes() -> dict[str, int]:
    with repo_session() as repo:
        return flow.plan(repo, store.now_utc())


# ================================================================ mistake analysis (called by the bot for each group message)
@dataclass(frozen=True)
class GroupMessage:
    chat_id: int
    chat_type: str
    learner_id: int
    text: str
    names: tuple[str, ...]            # the sender's first name, last name and username: removed from anything that is stored


def handle_group_message_sync(msg: GroupMessage) -> str | None:
    """Analyse one group message. Returns the private correction to send to the sender, or None.

    What is kept: (category, anonymised example, count) per day. What is NOT kept: the message, the sender, who made which mistake. The
    only per-person record is a counter of corrections sent today (no content), which enforces the daily cap."""
    if msg.chat_type not in group_rules.GROUP_TYPES or not msg.text:
        return None
    found = mistakes.analyse(msg.text)
    if not found:
        return None
    with sync_session() as s:
        out = handle_message(s, msg, found, store.now_utc())
        s.commit()
        return out


def handle_message(s, msg: GroupMessage, found: list, now: datetime) -> str | None:
    """The database half of the analysis, on a session the caller owns (so tests can run it on their own)."""
    chat = s.get(CmChat, msg.chat_id)
    gs = s.get(CmGroupSettings, msg.chat_id)
    if chat is None or gs is None or chat.status != "active" or not gs.active:
        return None
    cfg = store.effective(s, msg.chat_id, now)
    if not cfg.get("class.analysis_enabled"):
        return None
    day = layers.local_now(chat.timezone, now).date() if layers.valid_timezone(chat.timezone) else now.date()
    for cat, example in mistakes.stored_examples(found, msg.names):
        stmt = pg_insert(CmMistakeLog).values(chat_id=msg.chat_id, day=day, category=cat, anonymised_example=example, count=1)
        s.execute(stmt.on_conflict_do_update(constraint="uq_cm_mistake_log_example", set_={"count": CmMistakeLog.count + 1}))
    cap = int(cfg.get("class.feedback_daily_cap", 0))
    started = s.scalar(select(func.count()).select_from(User).where(User.telegram_id == msg.learner_id, User.status == "active", User.is_reachable.is_(True))) or 0
    if cap <= 0 or not started:                                         # only a learner who has started the bot, and only while the cap allows
        return None
    stmt = pg_insert(CmFeedbackCount).values(chat_id=msg.chat_id, learner_id=msg.learner_id, day=day, count=1)
    stmt = stmt.on_conflict_do_update(index_elements=[CmFeedbackCount.chat_id, CmFeedbackCount.learner_id, CmFeedbackCount.day],
                                      set_={"count": CmFeedbackCount.count + 1}, where=CmFeedbackCount.count < cap).returning(CmFeedbackCount.count)
    return mistakes.feedback_text(found) if s.execute(stmt).first() is not None else None     # a row comes back only if the cap was not yet reached


def purge_feedback_counts(session, now: datetime | None = None) -> int:
    """The daily-cap counters are only needed for today: drop anything older than two days."""
    now = now or store.now_utc()
    n = session.execute(CmFeedbackCount.__table__.delete().where(CmFeedbackCount.day < (now - timedelta(days=2)).date())).rowcount or 0
    return n


# ================================================================ dashboard operations
def _need(role: str, capability: str) -> None:
    roles.require(role, capability)


def _plan(session, plan_id: int, lock: bool = False) -> CmLessonPlan:
    p = session.get(CmLessonPlan, plan_id, with_for_update=lock)
    if p is None:
        raise ValidationFailure("That lesson does not exist.")
    return p


def _group(session, chat_id: int):
    chat = session.get(CmChat, chat_id)
    gs = session.get(CmGroupSettings, chat_id)
    if chat is None or gs is None or chat.type not in group_rules.GROUP_TYPES:
        raise ValidationFailure("That group is not registered.")
    return chat, gs


def _snap(p: CmLessonPlan) -> dict:
    return {"topic": p.topic, "status": p.status, "day": p.day.isoformat() if p.day else None, "priority": p.priority, "sections": len(p.sections or []),
            "assessment": len(p.assessment or []), "practice": len(p.practice or []), "flag_reason": p.flag_reason}


def _validated(raw: Any) -> dict:
    try:
        return K.validate_lesson(raw)
    except ValueError as exc:
        raise ValidationFailure(str(exc)) from None


def _fill(p: CmLessonPlan, lesson: dict) -> None:
    p.topic, p.intro, p.objectives, p.understand = lesson["topic"], lesson["intro"], lesson["objectives"], lesson["understand"]
    p.estimated_minutes, p.sections, p.assessment = lesson["estimated_minutes"], lesson["sections"], lesson["assessment"]
    p.practice = lesson.get("practice", [])


def create_lesson(session, actor: str, role: str, chat_id: int, raw: Any, *, origin: str = "manual", model_id: str | None = None,
                  uncertain: list[str] | None = None) -> tuple[CmLessonPlan, list[str]]:
    _need(role, "content.manage")
    _group(session, chat_id)
    lesson = _validated(raw)
    now = store.now_utc()
    p = CmLessonPlan(chat_id=chat_id, topic=lesson["topic"], intro="", objectives=[], understand=[], sections=[], assessment=[], practice=[], origin=origin, model_id=model_id,
                     validation={"generator_uncertain": uncertain or []}, created_by=actor[:120], created_at=now, updated_at=now)
    _fill(p, lesson)
    if uncertain:
        p.status, p.flag_reason = "flagged", "The AI helper was not sure about: " + ", ".join(uncertain)[:600]
    else:
        p.status = "draft"
    session.add(p)
    session.flush()
    cfg = store.effective(session, chat_id, now)
    audit(session, actor, "cm.class.lesson_create", f"lesson:{p.id}", None, {**_snap(p), "origin": origin})
    return p, K.lesson_warnings(lesson, cfg)


def generate_lesson(session, actor: str, role: str, chat_id: int, topic: str, hint: str, generator=None) -> CmLessonPlan:
    _need(role, "content.manage")
    from app.gemini.base import GeneratorError

    if generator is None:
        from app.core.errors import FatalError
        from app.gemini.provider import get_generator
        try:
            generator = get_generator()
        except FatalError as exc:
            raise ValidationFailure(f"The AI helper is not configured: {exc}") from None
    _group(session, chat_id)
    now = store.now_utc()
    recent = list(session.scalars(select(CmLessonPlan.topic).where(CmLessonPlan.chat_id == chat_id, CmLessonPlan.created_at >= now - timedelta(days=90)).limit(200)))
    revise = list(dict.fromkeys(r.label for r in session.scalars(select(CmConceptStat).where(CmConceptStat.chat_id == chat_id, CmConceptStat.flagged.is_(True)))))
    counts = mistakes.digest(_mistake_rows(session, chat_id, (now - timedelta(days=14)).date()), 1)["totals"]
    try:
        lesson, uncertain, model_id = lesson_ai.generate(generator, (topic or "").strip() or None, (hint or "").strip() or None, revise, recent, counts)
    except GeneratorError as exc:
        raise ValidationFailure(f"The AI helper could not answer just now ({exc}). Try again in a minute.") from None
    except lesson_ai.DraftError as exc:
        raise ValidationFailure(f"The AI helper's reply could not be used ({exc}). Try again.") from None
    p, _ = create_lesson(session, actor, role, chat_id, lesson, origin="generated", model_id=model_id or None, uncertain=uncertain)
    audit(session, actor, "cm.class.lesson_generate", f"lesson:{p.id}", None, {"topic": p.topic, "asked_for": (topic or "(its choice)")[:120], "uncertain": uncertain})
    return p


def update_lesson(session, actor: str, role: str, plan_id: int, raw: Any) -> list[str]:
    """Editing takes away an approval: an approved lesson becomes a draft again, because what was approved is no longer what is stored."""
    _need(role, "content.manage")
    p = _plan(session, plan_id, lock=True)
    if p.status in ("scheduled", "used"):
        raise ValidationFailure(f"A {p.status} lesson cannot be edited. " + ("It is queued for a class: replace today's topic or cancel the class first." if p.status == "scheduled" else ""))
    if p.carryover_flag:
        raise ValidationFailure("A carried-over lesson is the unfinished part of a class and cannot be edited.")
    lesson = _validated(raw)
    before = _snap(p)
    _fill(p, lesson)
    p.status, p.flag_reason, p.approved_by, p.approved_at, p.updated_at = "draft", "", None, None, store.now_utc()
    audit(session, actor, "cm.class.lesson_update", f"lesson:{p.id}", before, _snap(p))
    return K.lesson_warnings(lesson, store.effective(session, p.chat_id, store.now_utc()))


def approve_lesson(session, actor: str, role: str, plan_id: int, checked_against: str) -> CmLessonPlan:
    """An admin's decision that the lesson is right. Allowed for a lesson the AI helper was unsure about; the admin says what they checked it against."""
    _need(role, "content.manage")
    p = _plan(session, plan_id, lock=True)
    if p.status not in ("draft", "flagged"):
        raise ValidationFailure(f"A {p.status} lesson cannot be approved.")
    note = (checked_against or "").strip()
    if len(note) < 3:
        raise ValidationFailure("Say what you checked it against (for example the grammar book you used).")
    lesson = _validated({"topic": p.topic, "intro": p.intro, "objectives": p.objectives, "understand": p.understand, "estimated_minutes": p.estimated_minutes,
                         "sections": p.sections, "assessment": p.assessment, "practice": p.practice or []})
    before, now = _snap(p), store.now_utc()
    v = dict(p.validation or {})
    v["manual_approval"] = {"by": actor, "at": now.isoformat(), "checked_against": note[:200], "overrode": p.flag_reason[:600]}
    p.validation, p.status, p.flag_reason, p.approved_by, p.approved_at, p.updated_at = v, "approved", "", actor[:120], now, now
    audit(session, actor, "cm.class.lesson_approve", f"lesson:{p.id}", before, {**_snap(p), "checked_against": note[:200]})
    return p


def flag_lesson(session, actor: str, role: str, plan_id: int, reason: str) -> None:
    _need(role, "content.manage")
    p = _plan(session, plan_id, lock=True)
    if p.status in ("scheduled", "used"):
        raise ValidationFailure(f"A {p.status} lesson cannot be flagged.")
    if not (reason or "").strip():
        raise ValidationFailure("Say why it is flagged.")
    before = _snap(p)
    p.status, p.flag_reason, p.day, p.priority, p.approved_by, p.approved_at, p.updated_at = "flagged", reason.strip()[:1000], None, False, None, None, store.now_utc()
    audit(session, actor, "cm.class.lesson_flag", f"lesson:{p.id}", before, _snap(p))


def skip_lesson(session, actor: str, role: str, plan_id: int) -> None:
    _need(role, "content.manage")
    p = _plan(session, plan_id, lock=True)
    if p.status in ("scheduled", "used"):
        raise ValidationFailure(f"A {p.status} lesson cannot be skipped.")
    before = _snap(p)
    p.status, p.priority, p.updated_at = "skipped", False, store.now_utc()
    audit(session, actor, "cm.class.lesson_skip", f"lesson:{p.id}", before, _snap(p))


def reopen_lesson(session, actor: str, role: str, plan_id: int) -> None:
    _need(role, "content.manage")
    p = _plan(session, plan_id, lock=True)
    if p.status != "skipped":
        raise ValidationFailure("Only a skipped lesson can be reopened.")
    before = _snap(p)
    p.status, p.updated_at = "draft", store.now_utc()
    audit(session, actor, "cm.class.lesson_reopen", f"lesson:{p.id}", before, _snap(p))


def schedule_lesson(session, actor: str, role: str, plan_id: int, day: date | None) -> None:
    """Choose the day an approved lesson is taught. No day puts it back in the queue."""
    _need(role, "content.manage")
    p = _plan(session, plan_id, lock=True)
    if p.status != "approved" or p.carryover_flag:
        raise ValidationFailure("Only an approved lesson can be given a day.")
    if day is not None:
        clash = session.scalar(select(CmLessonPlan).where(CmLessonPlan.chat_id == p.chat_id, CmLessonPlan.day == day, CmLessonPlan.id != p.id,
                                                          CmLessonPlan.status.in_(("approved", "scheduled")), CmLessonPlan.carryover_flag.is_(False)))
        if clash is not None:
            raise ValidationFailure(f"'{clash.topic}' is already set for {day:%d %B %Y}. Move or skip it first.")
    before = _snap(p)
    p.day, p.updated_at = day, store.now_utc()
    audit(session, actor, "cm.class.lesson_schedule", f"lesson:{p.id}", before, _snap(p))


def _today(session, chat: CmChat, now: datetime) -> date:
    return layers.local_now(chat.timezone, now).date() if layers.valid_timezone(chat.timezone) else now.date()


def replace_today(session, actor: str, role: str, chat_id: int, plan_id: int) -> None:
    """Use this lesson for today's class instead. Allowed until the class starts. If a class is already queued it is rebuilt from the new
    lesson and the group is told about the change."""
    _need(role, "class.replace_topic")
    chat, _ = _group(session, chat_id)
    if not layers.valid_timezone(chat.timezone):
        raise ValidationFailure("Set the group's timezone first.")
    now = store.now_utc()
    day = _today(session, chat, now)
    new = _plan(session, plan_id, lock=True)
    if new.chat_id != chat_id or new.status != "approved" or new.carryover_flag:
        raise ValidationFailure("Only an approved lesson of this group can be used.")
    cd = session.scalar(select(CmClassDay).where(CmClassDay.chat_id == chat_id, CmClassDay.day == day).with_for_update())
    s = session.get(CmSession, cd.session_id, with_for_update=True) if cd is not None and cd.session_id else None
    if s is not None and s.status != "scheduled":
        raise ValidationFailure(f"Today's class is already {s.status}, so its topic cannot be replaced. Cancel it first if it must change.")
    before = {"lesson": cd.lesson_plan_id if cd else None}
    session.execute(update(CmLessonPlan).where(CmLessonPlan.chat_id == chat_id, CmLessonPlan.priority.is_(True), CmLessonPlan.id != new.id).values(priority=False))
    new.priority, new.day, new.updated_at = True, day, now
    if s is None:                                                                  # nothing queued yet: the topic step will pick it
        audit(session, actor, "cm.class.replace_topic", f"chat:{chat_id}", before, {"lesson": new.id, "queued": False})
        return
    carry = session.get(CmLessonPlan, cd.carry_plan_id) if cd.carry_plan_id else None
    plan = K.assemble(_record(new).as_lesson(), _record(carry).as_lesson() if carry else None)
    if cd.lesson_plan_id and cd.lesson_plan_id != new.id:
        session.execute(update(CmLessonPlan).where(CmLessonPlan.id == cd.lesson_plan_id).values(status="approved", priority=False, updated_at=now))
    new.status = "scheduled"
    s.plan, s.title, s.updated_at = plan, plan["title"][:R.TITLE_MAX], now
    cd.lesson_plan_id = new.id
    if cd.topic_announced_at is not None:
        cd.note, cd.topic_announced_at, cd.reminder_sent_at = "changed", None, None          # announce the change; the reminder follows it
        store.SqlJobStore(session).enqueue(make_key(chat_id, day, f"class.topic.p{new.id}"), flow.KIND_TOPIC, {"date": day.isoformat()}, chat_id, now)
    audit(session, actor, "cm.class.replace_topic", f"chat:{chat_id}", before, {"lesson": new.id, "queued": True, "session": s.id})
    store.log_activity(session, chat_id, "class.topic_replaced", {"lesson": new.id, "by": actor})


def start_class_now(session, actor: str, role: str, chat_id: int) -> str:
    """Queue a manual start for today. The worker runs the normal topic step with the start brought forward, within a minute."""
    _need(role, "group.control")
    chat, gs = _group(session, chat_id)
    gate = group_rules.automation_gate(chat.type, chat.status, gs.active, gs.ready)
    if gate:
        raise ValidationFailure(f"Nothing can run in this group right now: {gate}.")
    if not layers.valid_timezone(chat.timezone):
        raise ValidationFailure("Set the group's timezone first.")
    now = store.now_utc()
    day = _today(session, chat, now)
    live = session.scalar(select(CmSession).where(CmSession.chat_id == chat_id, CmSession.status.in_(R.LIVE_STATUSES)))
    if live is not None and live.status in ("running", "paused"):
        raise ValidationFailure(f"'{live.title}' is already {live.status}. Use the Sessions page to resume or cancel it.")
    cd = session.scalar(select(CmClassDay).where(CmClassDay.chat_id == chat_id, CmClassDay.day == day))
    if cd is not None and cd.closed_at is not None and cd.outcome in ("done", "unfinished"):
        raise ValidationFailure("Today's class has already been held.")
    key = flow.start_now_job(_Enq(session).enqueue, chat_id, day, now, actor)
    audit(session, actor, "cm.class.start_now", f"chat:{chat_id}", None, {"date": day.isoformat(), "job": key})
    store.log_activity(session, chat_id, "class.start_now_queued", {"by": actor})
    return key


def unlock_now(session, actor: str, role: str, chat_id: int) -> str:
    """The Unlock now button. If a class is running it is paused first: a running class would lock the group again at its next step."""
    _need(role, "recovery.run")
    _group(session, chat_id)
    r = session.scalar(select(CmSession).where(CmSession.chat_id == chat_id, CmSession.status.in_(("running", "scheduled")), CmSession.is_test.is_(False)).with_for_update())
    paused = None
    if r is not None and r.status == "running" and r.settings.get("lock"):
        before = {"status": r.status}
        r.status, r.pause_reason, r.updated_at = "paused", f"Paused by {actor}: the group was unlocked by hand. Resume it when you want the class to carry on.", store.now_utc()
        ss._cancel_jobs(session, r, f"Cancelled: the group was unlocked by {actor}.")
        audit(session, actor, "cm.session.pause", f"session:{r.id}", before, {"status": "paused", "why": "unlock now"})
        paused = r.id
    if not store.request_unlock(session, chat_id, actor, "unlock now"):
        raise ValidationFailure("The group is not locked.")
    audit(session, actor, "cm.lock.unlock_now", f"chat:{chat_id}", None, {"paused_session": paused})
    store.log_activity(session, chat_id, "lock.unlock_now", {"by": actor, "paused_session": paused})
    return "queued"


# ================================================================ reading, for the pages and the Overview
def _mistake_rows(session, chat_id: int, since: date) -> list[tuple[str, str, int]]:
    rows = session.execute(select(CmMistakeLog.category, CmMistakeLog.anonymised_example, func.sum(CmMistakeLog.count))
                           .where(CmMistakeLog.chat_id == chat_id, CmMistakeLog.day >= since).group_by(CmMistakeLog.category, CmMistakeLog.anonymised_example)).all()
    return [(c, e, int(n)) for c, e, n in rows]


def list_lessons(session, chat_id: int, status: str = "", limit: int = 200) -> list[CmLessonPlan]:
    q = select(CmLessonPlan).where(CmLessonPlan.chat_id == chat_id).order_by(CmLessonPlan.id.desc()).limit(limit)
    if status in K.LESSON_STATUSES:
        q = q.where(CmLessonPlan.status == status)
    return list(session.scalars(q))


def lesson_status_counts(session, chat_id: int) -> dict[str, int]:
    got = dict(session.execute(select(CmLessonPlan.status, func.count()).where(CmLessonPlan.chat_id == chat_id).group_by(CmLessonPlan.status)).all())
    return {s: got.get(s, 0) for s in K.LESSON_STATUSES}


def get_lesson(session, plan_id: int) -> dict | None:
    p = session.get(CmLessonPlan, plan_id)
    if p is None:
        return None
    cfg = store.effective(session, p.chat_id, store.now_utc())
    lesson = {"topic": p.topic, "intro": p.intro, "objectives": p.objectives, "understand": p.understand, "estimated_minutes": p.estimated_minutes,
              "sections": p.sections, "assessment": p.assessment, "practice": p.practice or []}
    try:
        warnings = K.lesson_warnings(lesson, cfg)
        minutes = K.estimate_minutes(p.sections, int(cfg.get("question_seconds", 60)), p.estimated_minutes)
    except Exception:  # noqa: BLE001  a carried-over plan has no assessment and may have a partial section: the page still opens
        warnings, minutes = [], p.estimated_minutes or 0
    import json
    return {"p": p, "warnings": warnings, "minutes": minutes, "json": json.dumps(lesson, indent=2, ensure_ascii=False),
            "uncertain": list((p.validation or {}).get("generator_uncertain", [])), "approval": (p.validation or {}).get("manual_approval")}


def classroom_overview(session, now: datetime | None = None) -> list[dict]:
    """One entry per group the bot is in: today's class, lock, carry-over, runway, the latest class preflight, and the anonymised mistakes."""
    now = now or store.now_utc()
    out = []
    from app.database.models.cm_channel_models import CmPreflightResult

    for chat, gs in session.execute(select(CmChat, CmGroupSettings).join(CmGroupSettings, CmGroupSettings.chat_id == CmChat.chat_id)
                                    .where(CmChat.type.in_(group_rules.GROUP_TYPES), CmChat.status != "removed").order_by(CmChat.chat_id.desc())).all():
        cfg = store.effective(session, chat.chat_id, now)
        tz_ok = layers.valid_timezone(chat.timezone)
        day = _today(session, chat, now)
        cd = session.scalar(select(CmClassDay).where(CmClassDay.chat_id == chat.chat_id, CmClassDay.day == day))
        sess = session.get(CmSession, cd.session_id) if cd is not None and cd.session_id else None
        lesson = session.get(CmLessonPlan, cd.lesson_plan_id) if cd is not None and cd.lesson_plan_id else None
        carry_row = session.scalar(select(CmLessonPlan).where(CmLessonPlan.chat_id == chat.chat_id, CmLessonPlan.carryover_flag.is_(True), CmLessonPlan.status == "approved"))
        last = session.scalar(select(CmClassDay).where(CmClassDay.chat_id == chat.chat_id, CmClassDay.closed_at.is_not(None)).order_by(CmClassDay.day.desc()))
        lock = session.scalar(select(CmLockState).where(CmLockState.chat_id == chat.chat_id, CmLockState.unlocked_at.is_(None)))
        pre = session.get(CmPreflightResult, (chat.chat_id, "class", day)) if tz_ok else None
        plans = [_view(p) for p in session.scalars(select(CmLessonPlan).where(CmLessonPlan.chat_id == chat.chat_id, CmLessonPlan.status.in_(("approved", "scheduled"))))]
        rows = _mistake_rows(session, chat.chat_id, day - timedelta(days=flow.MISTAKE_WINDOW_DAYS))
        times = K.class_instants(day, chat.timezone, cfg) if tz_ok else {}
        out.append({"chat": chat, "gs": gs, "day": day, "tz_ok": tz_ok, "class_day": cd, "session": sess, "lesson": lesson, "carry": carry_row, "last": last,
                    "lock": lock, "lock_minutes": int((now - (lock.locked_at or lock.created_at)).total_seconds() // 60) if lock else 0,
                    "pre": pre, "runway": K.runway(plans, day), "paused": bool(cfg.get("paused") or cfg.get("class.paused")),
                    "digest": mistakes.digest(rows, int(cfg["class.mistake_min_count"]), top=8), "cfg": cfg,
                    "clock": {k: cfg.get(f"schedule.group.{k}") for k in ("review", "class_reminder", "class_start")}, "times": times})
    return out


def class_counts(session, now: datetime | None = None) -> dict[str, int]:
    """Numbers for the Overview health tiles (merged into store.counts()). Empty when no group has a class programme to speak of."""
    now = now or store.now_utc()

    def n(stmt):
        return session.scalar(stmt) or 0
    groups = n(select(func.count()).select_from(CmGroupSettings).join(CmChat, CmChat.chat_id == CmGroupSettings.chat_id).where(CmChat.status == "active", CmGroupSettings.active.is_(True)))
    if not groups:
        return {}
    approved = n(select(func.count()).select_from(CmLessonPlan).where(CmLessonPlan.status.in_(("approved", "scheduled")), CmLessonPlan.carryover_flag.is_(False)))
    locks = list(session.execute(select(CmLockState, CmSession.status).outerjoin(CmSession, CmSession.id == CmLockState.session_id).where(CmLockState.unlocked_at.is_(None))).all())
    stale = sum(1 for l, st in locks if st not in ("scheduled", "running") and (now - (l.locked_at or l.created_at)).total_seconds() > 600)
    cap = 240
    long_ = sum(1 for l, st in locks if (now - (l.locked_at or l.created_at)).total_seconds() > (cap + 30) * 60)
    return {"classes_groups": groups, "classes_runway": approved, "lessons_waiting": n(select(func.count()).select_from(CmLessonPlan).where(CmLessonPlan.status.in_(("draft", "flagged")))),
            "locks_open": len(locks), "locks_stale": stale, "locks_too_long": long_,
            "carryover_pending": n(select(func.count()).select_from(CmLessonPlan).where(CmLessonPlan.carryover_flag.is_(True), CmLessonPlan.status == "approved")),
            "classes_missed_week": n(select(func.count()).select_from(CmClassDay).where(CmClassDay.outcome.in_(("missed", "skipped")), CmClassDay.day >= (now - timedelta(days=7)).date())),
            "mistakes_24h": n(select(func.coalesce(func.sum(CmMistakeLog.count), 0)).where(CmMistakeLog.day >= (now - timedelta(days=1)).date()))}
