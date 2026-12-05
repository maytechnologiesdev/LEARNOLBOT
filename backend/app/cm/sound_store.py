"""SQL side of Phase 6: the sound lesson's repository (on top of the Phase 3 and 4 repositories), the Sounds page operations and the numbers
for the Overview. The Sound bank itself (create, edit, check, approve, schedule, generate, preview) is Phase 1's channel_store with a third kind.

Every dashboard operation checks the role (app/cm/roles.py) and writes an audit entry, exactly like class_store.py.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, timedelta

from sqlalchemy import func, select, update

from app.administration.audit import audit
from app.cm import group_rules, roles, store
from app.cm import session_flow as sflow
from app.cm import session_rules as R
from app.cm import settings_layers as layers
from app.cm import sound_content as sc
from app.cm import sound_flow as flow
from app.cm import sound_rules as SR
from app.cm.channel_store import channel_chat
from app.cm.class_store import SqlClassRepo
from app.cm.group_store import _Enq
from app.core.errors import ValidationFailure
from app.database.models import CmChat, CmGroupSettings, CmSession
from app.database.models.cm_channel_models import CmPost
from app.database.models.cm_sound_models import CmSound, CmSoundDay, CmSoundProgress
from app.database.session import sync_session


# ================================================================ the flow's repository
def _record(r: CmSound) -> flow.SoundRecord:
    from app.cm.channel_store import content_of

    content = content_of("sound", r)
    return flow.SoundRecord(r.id, sc.label_of(content), r.status, content, sc.main_audio(content))


def _day(r: CmSoundDay) -> flow.SoundDay:
    return flow.SoundDay(r.id, r.chat_id, r.day, r.sound_id, r.carry_progress_id, r.session_id, r.announced_at, r.closed_at, r.outcome, r.note)


def _progress(r: CmSoundProgress) -> flow.ProgressRecord:
    rem = dict(r.remaining) if r.remaining else None
    return flow.ProgressRecord(r.id, r.session_id, r.chat_id, r.sound_id, (rem or {}).get("topic") or "the earlier lesson", r.completed_sections, r.stopped_at_section,
                               r.stopped_at_concept, rem, r.continuations, r.status, r.continued_in_session_id)


class SqlSoundRepo(SqlClassRepo):
    """sound_flow.SoundRepo on a session. Inherits groups, sessions, the outbox, jobs, alerts, audit, settings and the lock."""

    def sound_clock(self, now):
        try:
            chat = channel_chat(self.s)
        except ValidationFailure:
            chat = None
        out = store.effective(self.s, chat.chat_id, now).get(SR.SOUND_TIME_KEY) if chat is not None else None
        self.s.commit()
        return out

    def live_session(self, chat_id):
        r = self.s.scalar(select(CmSession).where(CmSession.chat_id == chat_id, CmSession.status.in_(R.LIVE_STATUSES)))
        out = None
        if r is not None:
            from app.cm.session_store import _info
            out = _info(r)
        self.s.commit()
        return out

    def sound(self, sound_id):
        r = self.s.get(CmSound, sound_id)
        out = _record(r) if r is not None else None
        self.s.commit()
        return out

    def post_sound_id(self, day):
        pid = self.s.scalar(select(CmPost.content_id).where(CmPost.content_type == "sound", CmPost.post_date == day,
                                                            CmPost.status.in_(("running", "completed", "failed", "stopped")))
                            .order_by(CmPost.id.desc()).limit(1))
        self.s.commit()
        return pid

    def next_sound_id(self, day):
        pid = self.s.scalar(select(CmSound.id).where(CmSound.status.in_(("approved", "scheduled")))
                            .order_by((CmSound.scheduled_for == day).desc(), CmSound.scheduled_for.is_(None), CmSound.scheduled_for, CmSound.id).limit(1))
        self.s.commit()
        return pid

    def _day_row(self, chat_id, day, now=None, create=True):                      # noqa: D401  (the sound day, not the class day)
        r = self.s.scalar(select(CmSoundDay).where(CmSoundDay.chat_id == chat_id, CmSoundDay.day == day).with_for_update())
        if r is None and create:
            r = CmSoundDay(chat_id=chat_id, day=day, created_at=now or store.now_utc())
            self.s.add(r)
            self.s.flush()
        return r

    def sound_day(self, chat_id, day):
        r = self.s.scalar(select(CmSoundDay).where(CmSoundDay.chat_id == chat_id, CmSoundDay.day == day))
        out = _day(r) if r is not None else None
        self.s.commit()
        return out

    def set_outcome(self, chat_id, day, outcome, note, now):
        r = self._day_row(chat_id, day, now)
        r.outcome, r.note = outcome, note[:500]
        self.s.commit()

    def pending_progress(self, chat_id):
        r = self.s.scalar(select(CmSoundProgress).where(CmSoundProgress.chat_id == chat_id, CmSoundProgress.status == "pending",
                                                        CmSoundProgress.remaining.is_not(None)).order_by(CmSoundProgress.id).limit(1))
        out = _progress(r) if r is not None else None
        self.s.commit()
        return out

    def progress(self, progress_id):
        r = self.s.get(CmSoundProgress, progress_id)
        out = _progress(r) if r is not None else None
        self.s.commit()
        return out

    def open_lesson(self, chat_id, day, sound_id, carry_progress_id, plan, extra_settings, title, start_at, now):
        """One transaction: the session, the day's row, the carried lesson marked as continued and the start job."""
        live = self.s.scalar(select(CmSession).where(CmSession.chat_id == chat_id, CmSession.status.in_(R.LIVE_STATUSES)))
        if live is not None:
            self.s.rollback()
            raise sflow.SessionBlocked(f"'{live.title}' is already {live.status} in this group, so the sound lesson cannot be queued yet")
        cfg = self.settings(chat_id, now)
        settings = {**R.session_settings(cfg, "sound"), **extra_settings}
        row = CmSession(chat_id=chat_id, kind="sound", day=day, status="scheduled", title=title[:R.TITLE_MAX], plan=plan,
                        cursor={"phase": "start", "sec": 0, "con": 0, "att": 1}, settings=settings, is_test=False, created_by="system", created_at=now, updated_at=now)
        self.s.add(row)
        self.s.flush()
        sd = self._day_row(chat_id, day, now)
        sd.sound_id, sd.carry_progress_id, sd.session_id, sd.outcome, sd.closed_at, sd.announced_at = sound_id, carry_progress_id, row.id, "", None, None
        if carry_progress_id is not None:
            self.s.execute(update(CmSoundProgress).where(CmSoundProgress.id == carry_progress_id)
                           .values(status="continued", continued_in_session_id=row.id, updated_at=now))
        sflow.enqueue_start(_Enq(self.s), row.id, chat_id, day, start_at)
        sid = row.id
        self.s.commit()
        return sid

    def mark_announced(self, chat_id, day, now):
        r = self._day_row(chat_id, day, now, create=False)
        if r is not None and r.announced_at is None:
            r.announced_at = now
        self.s.commit()

    def unclosed_lessons(self):
        from app.cm.session_store import _info

        rows = self.s.execute(select(CmSoundDay, CmSession).join(CmSession, CmSession.id == CmSoundDay.session_id)
                              .where(CmSoundDay.closed_at.is_(None), CmSession.status.in_(("done", "unfinished", "cancelled")))).all()
        out = [(_day(d), _info(s)) for d, s in rows]
        self.s.commit()
        return out

    def close_lesson(self, day_id, session_id, outcome, progress, topic, sound_id, carried_progress_id, now):
        sd = self.s.get(CmSoundDay, day_id, with_for_update=True)
        if sd is None or sd.closed_at is not None:
            self.s.commit()
            return
        sd.closed_at, sd.outcome = now, outcome
        if progress is not None:
            remaining = {**progress.remaining, "topic": topic} if progress.remaining else None
            row = self.s.scalar(select(CmSoundProgress).where(CmSoundProgress.session_id == session_id).with_for_update())
            vals = dict(chat_id=sd.chat_id, sound_id=sound_id, completed_sections=progress.completed_sections, stopped_at_section=progress.stopped_at_section,
                        stopped_at_concept=progress.stopped_at_concept[:80], remaining=remaining, continuations=progress.continuations, status=progress.status, updated_at=now)
            if row is None:
                self.s.add(CmSoundProgress(session_id=session_id, created_at=now, **vals))
            else:
                for k, v in vals.items():
                    setattr(row, k, v)
        elif carried_progress_id is not None and outcome in ("cancelled", "missed"):
            # nothing of the carried lesson was taught (the session never began): it goes back to waiting
            self.s.execute(update(CmSoundProgress).where(CmSoundProgress.id == carried_progress_id)
                           .values(status="pending", continued_in_session_id=None, updated_at=now))
        self.s.commit()


@contextmanager
def repo_session():
    with sync_session() as s:
        yield SqlSoundRepo(s)


def reconcile_sync() -> dict[str, int]:
    """Every minute, from the worker: close out finished sound lessons (saves where a cut-off one stopped)."""
    import asyncio

    with repo_session() as repo:
        return asyncio.run(flow.reconcile(repo, store.now_utc()))


def plan_lessons() -> dict[str, int]:
    with repo_session() as repo:
        return flow.plan(repo, store.now_utc())


# ================================================================ the Sounds page: operations
def _need(role: str, capability: str) -> None:
    roles.require(role, capability)


def _group(session, chat_id: int):
    chat = session.get(CmChat, chat_id)
    gs = session.get(CmGroupSettings, chat_id)
    if chat is None or gs is None or chat.type not in group_rules.GROUP_TYPES:
        raise ValidationFailure("That is not a group.")
    return chat, gs


def _today(chat: CmChat, now: datetime) -> date:
    from app.cm.channel_rules import local_today

    return local_today(now, chat.timezone)


def _preconditions(session, chat_id: int):
    chat, gs = _group(session, chat_id)
    gate = group_rules.automation_gate(chat.type, chat.status, gs.active, gs.ready)
    if gate:
        raise ValidationFailure(f"Nothing can run in this group right now: {gate}.")
    if not layers.valid_timezone(chat.timezone):
        raise ValidationFailure("Set the group's timezone first.")
    live = session.scalar(select(CmSession).where(CmSession.chat_id == chat_id, CmSession.status.in_(R.LIVE_STATUSES)))
    if live is not None:
        raise ValidationFailure(f"'{live.title}' is already {live.status}. Use the Sessions page to resume or cancel it.")
    now = store.now_utc()
    return chat, _today(chat, now), now


def start_lesson_now(session, actor: str, role: str, chat_id: int, sound_id: int | None = None) -> str:
    """Queue a lesson now. With a sound it teaches that sound (any approved, scheduled or published one; this is also how a sound is repeated or a
    missed lesson is held). Without one it teaches today's channel sound. It ignores a pause and the catch-up window. A waiting cut-off lesson is NOT
    carried by a manual start: use Continue lesson for that."""
    _need(role, "sound.run")
    chat, day, now = _preconditions(session, chat_id)
    if sound_id is not None:
        r = session.get(CmSound, sound_id)
        if r is None or r.status not in ("approved", "scheduled", "published"):
            raise ValidationFailure("Choose an approved or published sound.")
        from app.cm.channel_store import content_of

        try:
            sc.to_lesson(content_of("sound", r))
        except ValueError as exc:
            raise ValidationFailure(str(exc)) from None
    key = flow.start_now_job(_Enq(session).enqueue, chat_id, day, now, actor, sound_id=sound_id)
    audit(session, actor, "cm.sound.start_now", f"chat:{chat_id}", None, {"date": day.isoformat(), "sound": sound_id, "job": key})
    store.log_activity(session, chat_id, "sound.start_now_queued", {"by": actor, "sound": sound_id})
    return key


def continue_lesson(session, actor: str, role: str, progress_id: int, with_todays_sound: bool = False) -> str:
    """Continue an unfinished lesson from the section where it stopped. By default the remainder alone is taught; with today's sound it is the
    carried-over part first, then today's sound, as at the automatic continuation."""
    _need(role, "sound.run")
    p = session.get(CmSoundProgress, progress_id, with_for_update=True)
    if p is None or not p.remaining:
        raise ValidationFailure("That lesson has nothing left to continue.")
    if p.status not in SR.MANUAL_CONTINUE_STATUSES:
        raise ValidationFailure(f"That lesson is {p.status}, so it cannot be continued.")
    chat, day, now = _preconditions(session, p.chat_id)
    sound_id = None
    if with_todays_sound:
        sound_id = session.scalar(select(CmPost.content_id).where(CmPost.content_type == "sound", CmPost.post_date == day).order_by(CmPost.id.desc()).limit(1))
        if sound_id is None:
            raise ValidationFailure("No sound has been posted in the channel today, so there is no sound to add. Continue the lesson on its own.")
    key = flow.start_now_job(_Enq(session).enqueue, p.chat_id, day, now, actor, sound_id=sound_id, progress_id=p.id, carry_only=sound_id is None)
    audit(session, actor, "cm.sound.continue", f"progress:{p.id}", {"status": p.status}, {"date": day.isoformat(), "stopped_at": p.stopped_at_section, "job": key})
    store.log_activity(session, p.chat_id, "sound.continue_queued", {"by": actor, "progress": p.id})
    return key


def drop_progress(session, actor: str, role: str, progress_id: int) -> None:
    """Give up on finishing a cut-off lesson. It stays in the history."""
    _need(role, "sound.run")
    p = session.get(CmSoundProgress, progress_id, with_for_update=True)
    if p is None or p.status not in SR.MANUAL_CONTINUE_STATUSES:
        raise ValidationFailure("That lesson cannot be dropped.")
    before = p.status
    p.status, p.updated_at = "dropped", store.now_utc()
    p.remaining = None
    audit(session, actor, "cm.sound.drop", f"progress:{p.id}", {"status": before}, {"status": "dropped"})


def set_lesson_paused(session, actor: str, role: str, chat_id: int, on: bool) -> None:
    """Pause or resume the group lesson (the channel post has its own pause on the channel page). Nothing already running is stopped:
    use the Sessions page for that."""
    from app.cm.group_store import set_group_setting

    _need(role, "sound.run")
    set_group_setting(session, actor, role, chat_id, "sound.paused", on)
    audit(session, actor, "cm.sound.pause" if on else "cm.sound.resume", f"chat:{chat_id}", None, {"paused": on})


# ================================================================ the Sounds page: reading
def lessons(session, limit: int = 30, chat_id: int | None = None) -> list[dict]:
    """Recent sound lessons with their result: outcome, where it stopped, who took part and how they did (from the session's own counts)."""
    from app.database.models import CmQuestion

    stmt = select(CmSoundDay, CmSession).outerjoin(CmSession, CmSession.id == CmSoundDay.session_id)
    if chat_id is not None:
        stmt = stmt.where(CmSoundDay.chat_id == chat_id)
    rows = session.execute(stmt.order_by(CmSoundDay.day.desc(), CmSoundDay.id.desc()).limit(limit)).all()
    out = []
    for d, s in rows:
        names = {}
        if d.sound_id:
            r = session.get(CmSound, d.sound_id)
            names = {"sound": f"{r.name} {sc.ipa_slashes(r.ipa)}"} if r is not None else {}
        prog = session.scalar(select(CmSoundProgress).where(CmSoundProgress.session_id == d.session_id)) if d.session_id else None
        asked = answered = correct = 0
        if s is not None:
            q = session.execute(select(func.count(), func.coalesce(func.sum(CmQuestion.responders), 0), func.coalesce(func.sum(CmQuestion.correct_count), 0))
                                .where(CmQuestion.session_id == s.id, CmQuestion.status == "closed")).one()
            asked, answered, correct = int(q[0]), int(q[1]), int(q[2])
        out.append({"id": d.id, "day": d.day, "outcome": d.outcome or ("running" if s is not None and s.status in R.LIVE_STATUSES else ""), "note": d.note,
                    "session_id": d.session_id, "status": s.status if s is not None else "", "title": s.title if s is not None else "",
                    "sound": names.get("sound", ""), "stopped_at": prog.stopped_at_section if prog else None, "stopped_concept": prog.stopped_at_concept if prog else "",
                    "progress_status": prog.status if prog else "", "progress_id": prog.id if prog else None,
                    "questions": asked, "answers": answered, "correct": correct,
                    "accuracy": round(100 * correct / answered) if answered else None})
    return out


def waiting(session, chat_id: int | None = None) -> list[dict]:
    """Cut-off lessons that can still be continued."""
    stmt = select(CmSoundProgress).where(CmSoundProgress.status.in_(SR.MANUAL_CONTINUE_STATUSES), CmSoundProgress.remaining.is_not(None))
    if chat_id is not None:
        stmt = stmt.where(CmSoundProgress.chat_id == chat_id)
    rows = session.scalars(stmt.order_by(CmSoundProgress.id)).all()
    out = []
    for p in rows:
        rem = p.remaining or {}
        out.append({"id": p.id, "chat_id": p.chat_id, "status": p.status, "topic": rem.get("topic", ""), "completed": p.completed_sections,
                    "stopped_at": p.stopped_at_section, "concept": p.stopped_at_concept, "left": len(rem.get("sections", [])), "continuations": p.continuations})
    return out


def choices(session) -> list[dict]:
    """Sounds an admin may teach now: approved, scheduled or published, and buildable into a lesson."""
    from app.cm.channel_store import content_of

    out = []
    for r in session.scalars(select(CmSound).where(CmSound.status.in_(("approved", "scheduled", "published"))).order_by(CmSound.name)):
        try:
            sc.to_lesson(content_of("sound", r))
        except ValueError:
            continue
        out.append({"id": r.id, "label": f"{r.name} {sc.ipa_slashes(r.ipa)}", "status": r.status})
    return out


def overview(session) -> list[dict]:
    """One entry for each connected group: whether the lesson is on, its time, the waiting lessons and the recent ones."""
    now = store.now_utc()
    groups = []
    for chat, gs in session.execute(select(CmChat, CmGroupSettings).join(CmGroupSettings, CmGroupSettings.chat_id == CmChat.chat_id)
                                    .where(CmChat.type.in_(group_rules.GROUP_TYPES), CmChat.status == "active")).all():
        cfg = store.effective(session, chat.chat_id, now)
        try:
            ch = channel_chat(session)
            clock = store.effective(session, ch.chat_id, now).get(SR.SOUND_TIME_KEY)
        except ValidationFailure:
            clock = None
        groups.append({"chat": chat, "active": bool(gs.active), "cfg": cfg, "paused": bool(cfg.get("sound.paused")), "enabled": bool(cfg.get("sound.lesson_enabled", True)),
                       "post_time": clock, "delay": int(cfg.get("sound.lesson_delay_minutes", 15)), "waiting": waiting(session, chat.chat_id),
                       "lessons": lessons(session, 20, chat.chat_id)})
    return groups


def sound_counts(session, now: datetime | None = None) -> dict[str, int]:
    """Numbers for the Overview health tiles (merged into store.counts()). Empty when no group runs the lesson."""
    now = now or store.now_utc()

    def n(stmt):
        return session.scalar(stmt) or 0
    groups = n(select(func.count()).select_from(CmGroupSettings).join(CmChat, CmChat.chat_id == CmGroupSettings.chat_id).where(CmChat.status == "active", CmGroupSettings.active.is_(True)))
    if not groups:
        return {}
    return {"sound_groups": groups,
            "sound_waiting": n(select(func.count()).select_from(CmSoundProgress).where(CmSoundProgress.status == "pending", CmSoundProgress.remaining.is_not(None))),
            "sound_dropped": n(select(func.count()).select_from(CmSoundProgress).where(CmSoundProgress.status == "dropped", CmSoundProgress.remaining.is_not(None))),
            "sound_missed_week": n(select(func.count()).select_from(CmSoundDay).where(CmSoundDay.outcome.in_(("missed", "skipped")), CmSoundDay.day >= (now - timedelta(days=7)).date())),
            "sound_lessons_week": n(select(func.count()).select_from(CmSoundDay).where(CmSoundDay.outcome.in_(("done", "unfinished")), CmSoundDay.day >= (now - timedelta(days=7)).date()))}
