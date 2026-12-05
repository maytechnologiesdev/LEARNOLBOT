"""SQL side of Phase 1 (synchronous SQLAlchemy, like store.py). Two things live here:

  * SqlRepo: the database half of the posting flow (app/cm/channel_flow.py defines what it must do);
  * admin operations on the Word and Idiom banks (create, edit, validate, approve, flag, skip, schedule, pause,
    publish now, stop, retry, generate). Each one checks the role, changes rows and writes an audit entry; the caller's
    transaction commits it (the dashboard uses `with sync_session()`).

The decisions are in the pure modules (channel_content, channel_rules, channel_posts); this file reads and writes rows.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.administration.audit import audit
from app.cm import channel_ai as ai
from app.cm import channel_content as cc
from app.cm import channel_flow as flow
from app.cm import channel_posts as posts
from app.cm import channel_rules as rules
from app.cm import constants as C
from app.cm import roles, store
from app.cm.jobs import make_key
from app.core.errors import ValidationFailure
from app.database.models import CmActivity, CmAlert, CmChat, CmJob, CmSetting
from app.database.models.cm_channel_models import CmIdiom, CmPost, CmPostPart, CmPreflightResult, CmWord
from app.database.models.cm_sound_models import CmSound
from app.database.session import sync_session

MODELS = {"word": CmWord, "idiom": CmIdiom, "sound": CmSound}
PAUSE_KEYS = {"all": "paused", "word": rules.ACTIVITIES["word"].pause_key, "idiom": rules.ACTIVITIES["idiom"].pause_key,
              "sound": rules.ACTIVITIES["sound"].pause_key}
UNSENT = ("pending", "sending")                      # still to send (a "sending" one is turned into "unconfirmed", never re-sent)
DELIVERED = ("sent", "unconfirmed")                 # on its way to the channel or in it


def _model(kind: str):
    if kind not in MODELS:
        raise ValidationFailure("Unknown content type.")
    return MODELS[kind]


def head_of_row(kind: str, row) -> str:
    return row.word if kind == "word" else row.name if kind == "sound" else row.idiom


def head_col(kind: str, m):
    """The column holding an item's headword (for searches and for the 'avoid these' list of the AI helper)."""
    return m.word if kind == "word" else m.name if kind == "sound" else m.idiom


def content_of(kind: str, row) -> dict:
    if kind == "word":
        d: dict[str, Any] = {k: getattr(row, k) for k in cc.WORD_TEXT + cc.WORD_LISTS}
        d["grammar_forms"], d["quick_poll"] = dict(row.grammar_forms or {}), row.quick_poll
        return d
    if kind == "sound":                                                       # Phase 6
        from app.cm import sound_content as sc
        d = {k: getattr(row, k) for k in sc.SOUND_TEXT + sc.SOUND_LISTS}
        d.update(example_words_by_position=dict(row.example_words_by_position or {}), exercises=list(row.exercises or []),
                 assessment_questions=list(row.assessment_questions or []), audio_file_ids=dict(row.audio_file_ids or {}))
        return d
    return {k: getattr(row, k) for k in cc.IDIOM_TEXT + cc.IDIOM_LISTS}


def _item_view(kind: str, row) -> flow.ItemView:
    return flow.ItemView(row.id, kind, head_of_row(kind, row), row.norm_key, row.status, row.scheduled_for, content_of(kind, row),
                         (row.audio_file_id or None) if kind == "word" else ((row.audio_file_ids or {}).get("sound") or None) if kind == "sound" else None)


# ================================================================ the flow's repository
class SqlRepo:
    """flow.Repo on a SQLAlchemy session. Every method ends the transaction (commit), so a worker never sits on an open
    one while it waits for Telegram."""

    def __init__(self, session: Session):
        self.s = session

    # ---- reads
    def channels(self):
        rows = list(self.s.scalars(select(CmChat).where(CmChat.type == "channel", CmChat.status == "active")))
        out = [flow.ChatInfo(r.chat_id, r.type, r.status, r.timezone, r.username) for r in rows]
        self.s.commit()
        return out

    def chat(self, chat_id):
        r = self.s.get(CmChat, chat_id)
        out = flow.ChatInfo(r.chat_id, r.type, r.status, r.timezone, r.username) if r else None
        self.s.commit()
        return out

    def settings(self, chat_id, now):
        out = store.effective(self.s, chat_id, now)
        self.s.commit()
        return out

    def load_items(self, kind):
        m = _model(kind)
        rows = list(self.s.scalars(select(m).where(m.status.in_(cc.USABLE_STATUSES)).order_by(m.id)))
        out = [_item_view(kind, r) for r in rows]
        self.s.commit()
        return out

    def count_flagged(self, kind):
        m = _model(kind)
        n = self.s.scalar(select(func.count()).select_from(m).where(m.status == "flagged")) or 0
        self.s.commit()
        return n

    def load_uses(self, kind):
        m = _model(kind)
        out = []
        for r in self.s.scalars(select(m).where(m.status.in_(("published", "scheduled")))):
            if r.status == "published":
                on = r.scheduled_for or (r.published_at.date() if r.published_at else None)
                if on:
                    out.append(rules.Use(r.id, r.norm_key, on, "published"))
            elif r.scheduled_for:
                out.append(rules.Use(r.id, r.norm_key, r.scheduled_for, "scheduled"))
        self.s.commit()
        return out

    def _info(self, p: CmPost | None):
        if p is None:
            return None
        parts = list(self.s.execute(select(CmPostPart.part_no, CmPostPart.piece_no, CmPostPart.delay_seconds, CmPostPart.status)
                                    .where(CmPostPart.post_id == p.id)))
        delays = {pn: d for pn, pc, d, _ in parts if pc == 1}
        sent = len({pn for pn, _, _, st in parts if st in DELIVERED})
        return flow.PostInfo(p.id, p.chat_id, p.content_type, p.content_id, p.post_date, p.mode, p.status, p.started_at,
                             p.parts_total, sent, delays)

    def post_for(self, chat_id, kind, day):
        p = self.s.scalar(select(CmPost).where(CmPost.chat_id == chat_id, CmPost.content_type == kind, CmPost.post_date == day))
        out = self._info(p)
        self.s.commit()
        return out

    def post(self, post_id):
        out = self._info(self.s.get(CmPost, post_id))
        self.s.commit()
        return out

    def pieces(self, post_id, part_no):
        rows = list(self.s.scalars(select(CmPostPart).where(CmPostPart.post_id == post_id, CmPostPart.part_no == part_no)
                                   .order_by(CmPostPart.piece_no)))
        out = [flow.PieceInfo(r.id, r.part_no, r.piece_no, r.kind, r.text, dict(r.payload or {}), r.status) for r in rows]
        self.s.commit()
        return out

    def next_part(self, post_id):
        n = self.s.scalar(select(func.min(CmPostPart.part_no)).where(CmPostPart.post_id == post_id, CmPostPart.status.in_(UNSENT)))
        self.s.commit()
        return n

    # ---- writes
    def create_post(self, chat_id, kind, day, now, item, plan, mode, actor):
        existing = self.s.scalar(select(CmPost).where(CmPost.chat_id == chat_id, CmPost.content_type == kind,
                                                      CmPost.post_date == day).with_for_update())
        if existing is not None:
            sent = self.s.scalar(select(func.count()).select_from(CmPostPart).where(CmPostPart.post_id == existing.id,
                                                                                    CmPostPart.status.in_(DELIVERED))) or 0
            if existing.status == "failed" and sent == 0:
                self.s.execute(delete(CmPost).where(CmPost.id == existing.id))      # its parts go with it (ON DELETE CASCADE)
                self.s.flush()
            else:
                self.s.rollback()
                return None
        post = CmPost(chat_id=chat_id, content_type=kind, content_id=item.id, post_date=day, mode=mode, status="running",
                      parts_total=posts.parts_total(plan), started_at=now, requested_by=actor[:120])
        self.s.add(post)
        try:
            with self.s.begin_nested():
                self.s.flush()
        except IntegrityError:                                                      # another worker made today's post first
            self.s.rollback()
            return None
        for p in plan:
            self.s.add(CmPostPart(post_id=post.id, content_type=kind, content_id=item.id, part_no=p.part_no, piece_no=p.piece_no,
                                  idempotency_key=make_key(chat_id, day, f"{kind}.p{p.part_no}.{p.piece_no}"), kind=p.kind, text=p.text, payload=p.payload, delay_seconds=p.delay_seconds, status="pending"))
        row = self.s.scalar(select(_model(kind)).where(_model(kind).id == item.id).with_for_update())
        if row is not None and row.status in ("approved", "scheduled"):
            row.status, row.scheduled_for = "scheduled", row.scheduled_for or day
        pid = post.id
        self.s.commit()
        return pid

    def claim(self, piece_id):
        """Atomically take a pending message (pending -> sending). False if anyone else already has it, so two workers
        can never both send it."""
        r = self.s.execute(update(CmPostPart).where(CmPostPart.id == piece_id, CmPostPart.status == "pending")
                           .values(status="sending", claimed_at=store.now_utc()))
        self.s.commit()
        return (r.rowcount or 0) == 1

    def mark(self, piece_id, status, *, message_id=None, error="", now=None):
        vals: dict[str, Any] = {"status": status, "error": error[:500]}
        if message_id is not None:
            vals["message_id"] = message_id
        if status == "sent":
            vals["sent_at"] = now or store.now_utc()
        self.s.execute(update(CmPostPart).where(CmPostPart.id == piece_id).values(**vals))
        self.s.commit()

    def remember_audio(self, kind, content_id, file_id):
        if kind == "word":
            self.s.execute(update(CmWord).where(CmWord.id == content_id).values(audio_file_id=file_id[:400]))
            self.s.commit()
        elif kind == "sound":                                                 # Telegram's own file ID replaces the link of the sound's main audio
            row = self.s.get(CmSound, content_id, with_for_update=True)
            if row is not None:
                row.audio_file_ids = {**(row.audio_file_ids or {}), "sound": file_id[:400]}
            self.s.commit()

    def mark_published(self, kind, content_id, day, now):
        m = _model(kind)
        row = self.s.scalar(select(m).where(m.id == content_id).with_for_update())
        if row is not None and row.status != "published":
            row.status, row.published_at, row.scheduled_for, row.flag_reason = "published", now, day, ""
        self.s.commit()

    def complete_post(self, post_id, now):
        self.s.execute(update(CmPost).where(CmPost.id == post_id).values(status="completed", completed_at=now, last_error=""))
        self.s.commit()

    def fail_post(self, post_id, error, now):
        self.s.execute(update(CmPost).where(CmPost.id == post_id, CmPost.status == "running").values(status="failed", last_error=error[:1000]))
        self.s.commit()

    def enqueue(self, key, job_kind, payload, chat_id, run_at):
        _, created = store.SqlJobStore(self.s).enqueue(key, job_kind, payload, chat_id, run_at)
        self.s.commit()
        return created

    def reschedule(self, key, run_at):
        r = self.s.execute(update(CmJob).where(CmJob.idempotency_key == key, CmJob.status == "pending", CmJob.run_at != run_at)
                           .values(run_at=run_at))
        self.s.commit()
        return (r.rowcount or 0) > 0

    def log(self, chat_id, event, detail=None):
        store.log_activity(self.s, chat_id, event, detail)
        self.s.commit()

    def audit(self, actor, action, target, before, after):
        audit(self.s, actor, action, target, before, after)
        self.s.commit()

    def alert(self, severity, type_, chat_id, message):
        store.raise_alert(self.s, severity, type_, chat_id, message)
        self.s.commit()

    def resolve_alerts(self, types, chat_id, note):
        now = store.now_utc()
        for a in self.s.scalars(select(CmAlert).where(CmAlert.type.in_(types), CmAlert.chat_id == chat_id, CmAlert.status != "resolved")):
            a.status, a.resolved_at = "resolved", now
            a.notes = (a.notes + "\n" if a.notes else "") + f"{now:%Y-%m-%d %H:%M} {note}"
        self.s.commit()

    def record_preflight(self, chat_id, kind, day, status, checks, now):
        data = [asdict(c) for c in checks]
        stmt = pg_insert(CmPreflightResult).values(chat_id=chat_id, activity=kind, for_date=day, status=status, checks=data, checked_at=now)
        stmt = stmt.on_conflict_do_update(index_elements=[CmPreflightResult.chat_id, CmPreflightResult.activity, CmPreflightResult.for_date],
                                          set_={"status": status, "checks": data, "checked_at": now})
        self.s.execute(stmt)
        self.s.commit()


@contextmanager
def repo_session():
    """A SqlRepo on its own session, for the job handlers."""
    with sync_session() as s:
        yield SqlRepo(s)


# ================================================================ helpers for the admin operations
def channel_chat(session: Session) -> CmChat:
    chat = session.get(CmChat, C.CHANNEL_ID)
    if chat is None:
        raise ValidationFailure("The channel is not registered yet.")
    return chat


def _get(session: Session, kind: str, item_id: int, lock: bool = False):
    m = _model(kind)
    q = select(m).where(m.id == item_id)
    row = session.scalar(q.with_for_update() if lock else q)
    if row is None:
        raise ValidationFailure("That item does not exist.")
    return row


def _snap(kind: str, row) -> dict:
    return {"id": row.id, "item": head_of_row(kind, row), "status": row.status, "flag_reason": (row.flag_reason or "")[:300],
            "scheduled_for": row.scheduled_for.isoformat() if row.scheduled_for else None}


def _live_twin(session: Session, kind: str, key: str, exclude_id: int | None = None):
    m = _model(kind)
    q = select(m).where(m.norm_key == key, m.status.in_(cc.LIVE_STATUSES))
    if exclude_id is not None:
        q = q.where(m.id != exclude_id)
    return session.scalar(q)


def source_verdict(kind: str, content: dict) -> cc.Verdict:
    """Ask the validation source about this content. THE SOURCE IS AN OPEN ITEM in the build document, so none is
    configured and the verdict is 'no source': nothing is auto-approved and an admin approves each item. To add one,
    return a cc.Verdict(source_name, {field: 'match' | 'mismatch' | 'unknown'}) here; no other code changes."""
    return cc.NO_SOURCE


def _revalidate(kind: str, row, generator_uncertain: list[str] | None = None) -> cc.Report:
    content = content_of(kind, row)
    report = cc.check(kind, content, bool(getattr(row, "audio_file_id", None)))
    uncertain = generator_uncertain if generator_uncertain is not None else list((row.validation or {}).get("generator_uncertain", []))
    verdict = source_verdict(kind, content)
    status, reasons = cc.decide(kind, report, verdict, uncertain)
    if row.status not in ("published", "skipped"):
        if status == "flagged":
            row.scheduled_for = None
        row.status, row.flag_reason = status, "\n".join(reasons)
    row.validation = {"checked_at": store.now_utc().isoformat(), "report": report.as_dict(), "source": verdict.source,
                      "generator_uncertain": uncertain, "manual_approval": None}
    row.updated_at = store.now_utc()
    return report


def _apply(kind: str, row, cleaned: dict) -> None:
    for k, v in cleaned.items():
        setattr(row, k, v)
    row.norm_key = cc.key_of(kind, cleaned)


# ================================================================ create, edit, validate, approve ...
def create_item(session: Session, actor: str, role: str, kind: str, data: dict, *, audio: str | None = None, origin: str = "manual",
                model_id: str | None = None, generator_uncertain: list[str] | None = None, validate: bool = True):
    roles.require(role, "content.manage")
    cleaned = cc.clean(kind, data)
    head = cc.head_of(kind, cleaned)
    if not head:
        raise ValidationFailure({"word": "Enter the word.", "sound": "Enter the name of the sound."}.get(kind, "Enter the idiom."))
    key = cc.key_of(kind, cleaned)
    if not key:
        raise ValidationFailure("That does not look like a sound." if kind == "sound" else "That does not look like a word.")
    twin = _live_twin(session, kind, key)
    if twin is not None:
        raise ValidationFailure(f"'{head_of_row(kind, twin)}' is already in the bank (status: {twin.status}). Edit that one instead.")
    row = _model(kind)(status="draft", created_by=actor[:120], origin=origin, model_id=model_id)
    _apply(kind, row, cleaned)
    if kind == "word" and audio is not None:
        row.audio_file_id = audio.strip() or None
    session.add(row)
    session.flush()
    if validate:
        _revalidate(kind, row, generator_uncertain if generator_uncertain is not None else [])
    elif generator_uncertain:
        row.validation = {"generator_uncertain": generator_uncertain}
    audit(session, actor, "cm.channel.create", f"{kind}:{row.id}", None, {**_snap(kind, row), "origin": origin})
    return row


def update_item(session: Session, actor: str, role: str, kind: str, item_id: int, data: dict, *, audio: str | None = None):
    roles.require(role, "content.manage")
    row = _get(session, kind, item_id, lock=True)
    if row.status == "published":
        raise ValidationFailure("A published item cannot be edited. Add a new item instead.")
    before_content = content_of(kind, row)
    before = _snap(kind, row)
    cleaned = cc.clean(kind, data)
    head = cc.head_of(kind, cleaned)
    if not head:
        raise ValidationFailure({"word": "Enter the word.", "sound": "Enter the name of the sound."}.get(kind, "Enter the idiom."))
    twin = _live_twin(session, kind, cc.key_of(kind, cleaned), exclude_id=row.id)
    if twin is not None:
        raise ValidationFailure(f"'{head_of_row(kind, twin)}' is already in the bank (status: {twin.status}).")
    old_audio = getattr(row, "audio_file_id", None)
    _apply(kind, row, cleaned)
    if kind == "word" and audio is not None:
        row.audio_file_id = audio.strip() or None
    changed = {k: {"from": str(before_content.get(k))[:300], "to": str(cleaned.get(k))[:300]}
               for k in cleaned if before_content.get(k) != cleaned.get(k)}
    if kind == "word" and old_audio != row.audio_file_id:
        changed["audio"] = {"from": old_audio or "", "to": row.audio_file_id or ""}
    if changed and row.status in ("approved", "scheduled"):
        row.status, row.scheduled_for, row.approved_by, row.approved_at = "draft", None, None, None     # changed after it was checked
    if changed:
        _revalidate(kind, row, list((row.validation or {}).get("generator_uncertain", [])))
    audit(session, actor, "cm.channel.edit", f"{kind}:{row.id}", before, {**_snap(kind, row), "changed": changed})
    return row


def validate_item(session: Session, actor: str, role: str, kind: str, item_id: int):
    roles.require(role, "content.manage")
    row = _get(session, kind, item_id, lock=True)
    if row.status in ("published", "skipped"):
        raise ValidationFailure(f"A {row.status} item is not checked again.")
    before = _snap(kind, row)
    _revalidate(kind, row)
    audit(session, actor, "cm.channel.validate", f"{kind}:{row.id}", before, _snap(kind, row))
    return row


def approve_item(session: Session, actor: str, role: str, kind: str, item_id: int, checked_against: str):
    """An admin's decision that this item is right. Allowed for 'uncertain' flags, never for content that is incomplete
    or that Telegram would refuse. The admin says what they checked it against; that goes into the audit log."""
    roles.require(role, "content.manage")
    row = _get(session, kind, item_id, lock=True)
    if row.status not in ("draft", "flagged", "approved"):
        raise ValidationFailure(f"A {row.status} item cannot be approved.")
    note = (checked_against or "").strip()
    if len(note) < 3:
        raise ValidationFailure("Say what you checked it against (for example the dictionary you used).")
    content = content_of(kind, row)
    report = cc.check(kind, content, bool(getattr(row, "audio_file_id", None)))
    if report.blocking:
        raise ValidationFailure("Fix these first: " + "; ".join(report.blocking))
    before = _snap(kind, row)
    now = store.now_utc()
    v = dict(row.validation or {})
    v.update(report=report.as_dict(), manual_approval={"by": actor, "at": now.isoformat(), "checked_against": note[:200],
                                                       "overrode": row.flag_reason[:600]})
    row.validation = v
    row.status, row.flag_reason, row.approved_by, row.approved_at, row.updated_at = "approved", "", actor[:120], now, now
    audit(session, actor, "cm.channel.approve", f"{kind}:{row.id}", before, {**_snap(kind, row), "checked_against": note[:200]})
    return row


def flag_item(session: Session, actor: str, role: str, kind: str, item_id: int, reason: str):
    roles.require(role, "content.manage")
    row = _get(session, kind, item_id, lock=True)
    if row.status in ("published", "skipped"):
        raise ValidationFailure(f"A {row.status} item cannot be flagged.")
    if not (reason or "").strip():
        raise ValidationFailure("Say why it is flagged.")
    before = _snap(kind, row)
    row.status, row.flag_reason, row.scheduled_for, row.approved_by, row.approved_at = "flagged", reason.strip()[:1000], None, None, None
    row.updated_at = store.now_utc()
    audit(session, actor, "cm.channel.flag", f"{kind}:{row.id}", before, _snap(kind, row))
    return row


def skip_item(session: Session, actor: str, role: str, kind: str, item_id: int):
    roles.require(role, "content.manage")
    row = _get(session, kind, item_id, lock=True)
    if row.status == "published":
        raise ValidationFailure("A published item cannot be skipped. Use Stop on its post if parts are still to go out.")
    before = _snap(kind, row)
    row.status, row.scheduled_for, row.updated_at = "skipped", None, store.now_utc()
    audit(session, actor, "cm.channel.skip", f"{kind}:{row.id}", before, _snap(kind, row))
    return row


def reopen_item(session: Session, actor: str, role: str, kind: str, item_id: int):
    roles.require(role, "content.manage")
    row = _get(session, kind, item_id, lock=True)
    if row.status != "skipped":
        raise ValidationFailure("Only a skipped item can be reopened.")
    twin = _live_twin(session, kind, row.norm_key, exclude_id=row.id)
    if twin is not None:
        raise ValidationFailure(f"'{head_of_row(kind, twin)}' is already in the bank.")
    before = _snap(kind, row)
    row.status = "draft"
    _revalidate(kind, row)
    audit(session, actor, "cm.channel.reopen", f"{kind}:{row.id}", before, _snap(kind, row))
    return row


def schedule_item(session: Session, actor: str, role: str, kind: str, item_id: int, day: date):
    roles.require(role, "schedule.manage")
    row = _get(session, kind, item_id, lock=True)
    if row.status not in ("approved", "scheduled"):
        raise ValidationFailure("Only an approved item can be scheduled.")
    chat = channel_chat(session)
    if not chat.timezone:
        raise ValidationFailure("Set the channel's timezone first.")
    today = rules.local_today(store.now_utc(), chat.timezone)
    if day < today:
        raise ValidationFailure("That date has already passed.")
    m = _model(kind)
    other = session.scalar(select(m).where(m.status == "scheduled", m.scheduled_for == day, m.id != row.id))
    if other is not None:
        raise ValidationFailure(f"'{head_of_row(kind, other)}' is already scheduled for {day:%d %B %Y}.")
    cfg = store.effective(session, chat.chat_id)
    uses = SqlRepo(session).load_uses(kind)
    rep = rules.repetition_check(row.norm_key, row.id, day, uses, int(cfg["repetition_days"]))
    if rep.blocked:
        raise ValidationFailure(f"Blocked: {rep.reason}.")
    before = _snap(kind, row)
    row.status, row.scheduled_for, row.updated_at = "scheduled", day, store.now_utc()
    audit(session, actor, "cm.channel.schedule", f"{kind}:{row.id}", before, _snap(kind, row))
    return row


def unschedule_item(session: Session, actor: str, role: str, kind: str, item_id: int):
    roles.require(role, "schedule.manage")
    row = _get(session, kind, item_id, lock=True)
    if row.status != "scheduled":
        raise ValidationFailure("That item is not scheduled.")
    before = _snap(kind, row)
    row.status, row.scheduled_for, row.updated_at = "approved", None, store.now_utc()
    audit(session, actor, "cm.channel.unschedule", f"{kind}:{row.id}", before, _snap(kind, row))
    return row


# ================================================================ pause, posting time, publish now, stop, retry
def set_pause(session: Session, actor: str, role: str, scope: str, paused: bool) -> bool:
    """Pause or resume automatic posting: scope 'all' (the whole channel), 'word' or 'idiom'. Pausing writes an override;
    resuming REMOVES that override, so it can never hide a pause set higher up (the Owner's global one). Returns whether
    the activity is still paused afterwards, for the message."""
    roles.require(role, "channel.pause")
    if scope not in PAUSE_KEYS:
        raise ValidationFailure("Unknown pause scope.")
    chat = channel_chat(session)
    key, now = PAUSE_KEYS[scope], store.now_utc()
    row = session.scalar(select(CmSetting).where(CmSetting.scope == str(chat.chat_id), CmSetting.key == key,
                                                 CmSetting.is_override.is_(True)).with_for_update())
    before = {"paused": bool(row.value.get("v"))} if row else None
    if paused:
        if row is None:
            session.add(CmSetting(scope=str(chat.chat_id), key=key, value={"v": True}, is_override=True, updated_by=actor))
        else:
            row.value, row.updated_by, row.updated_at = {"v": True}, actor, now
    elif row is not None:
        session.delete(row)
    session.flush()
    audit(session, actor, "cm.channel.pause" if paused else "cm.channel.resume", f"chat:{chat.chat_id}:{scope}", before, {"paused": paused})
    cfg = store.effective(session, chat.chat_id, now)
    return bool(cfg.get("paused")) or (scope != "all" and bool(cfg.get(key)))


def set_posting_time(session: Session, actor: str, role: str, kind: str, clock: str | None, clear: bool = False) -> None:
    """Change an activity's posting time for the channel (HH:MM in the channel's timezone). Empty switches it off;
    clear goes back to the default."""
    if kind not in rules.ACTIVITIES:
        raise ValidationFailure("Unknown activity.")
    chat = channel_chat(session)
    key = rules.ACTIVITIES[kind].time_key
    if clear:
        store.clear_setting(session, actor, role, key, chat.chat_id, override=False)
    else:
        store.set_setting(session, actor, role, key, (clock or "").strip(), chat.chat_id)


def publish_now(session: Session, actor: str, role: str, kind: str, item_id: int) -> str:
    roles.require(role, "channel.publish")
    chat = channel_chat(session)
    try:
        key = flow.publish_now(SqlRepo(session), chat.chat_id, kind, item_id, store.now_utc(), actor)
    except flow.FlowError as exc:
        raise ValidationFailure(str(exc)) from None
    return key


def next_candidate_id(session: Session, kind: str) -> int:
    """The item that would be posted next (what Publish now with no number means)."""
    chat = channel_chat(session)
    if not chat.timezone:
        raise ValidationFailure("Set the channel's timezone first.")
    cfg = store.effective(session, chat.chat_id)
    repo = SqlRepo(session)
    day = rules.local_today(store.now_utc(), chat.timezone)
    ch = flow.choose_item(kind, day, repo.load_items(kind), repo.load_uses(kind), int(cfg["repetition_days"]))
    if ch.item is None:
        why = ch.skipped[0][1] if ch.skipped else "nothing is approved"
        raise ValidationFailure(f"No {kind} can be published: {why}.")
    return ch.item.id


def stop_post(session: Session, actor: str, role: str, post_id: int) -> None:
    """Stop the remaining parts of a post in progress. Parts already sent stay in the channel."""
    roles.require(role, "channel.publish")
    p = session.scalar(select(CmPost).where(CmPost.id == post_id).with_for_update())
    if p is None or p.status != "running":
        raise ValidationFailure("That post is not in progress.")
    before = {"status": p.status}
    p.status = "stopped"
    session.execute(update(CmPostPart).where(CmPostPart.post_id == p.id, CmPostPart.status.in_(UNSENT)).values(status="cancelled"))
    session.execute(update(CmJob).where(CmJob.kind == flow.KIND_PART, CmJob.status.in_(("pending", "retry")),
                                        CmJob.payload["post_id"].astext == str(p.id)).values(status="cancelled"))
    audit(session, actor, "cm.channel.stop", f"post:{p.id}", before, {"status": "stopped"})


def retry_post(session: Session, actor: str, role: str, post_id: int) -> None:
    """Queue the first unsent part of a failed post again. The next parts follow as usual."""
    roles.require(role, "channel.publish")
    p = session.scalar(select(CmPost).where(CmPost.id == post_id).with_for_update())
    if p is None or p.status != "failed":
        raise ValidationFailure("Only a failed post can be retried.")
    n = session.scalar(select(func.min(CmPostPart.part_no)).where(CmPostPart.post_id == p.id, CmPostPart.status.in_(UNSENT)))
    if n is None:
        raise ValidationFailure("Every part of that post was already sent.")
    now = store.now_utc()
    p.status, p.last_error = "running", ""
    key = make_key(p.chat_id, p.post_date, f"{p.content_type}.p{n}.r{int(now.timestamp())}")
    store.SqlJobStore(session).enqueue(key, flow.KIND_PART, {"post_id": p.id, "part_no": n, "kind": p.content_type}, p.chat_id, now)
    audit(session, actor, "cm.channel.retry", f"post:{p.id}", {"status": "failed"}, {"status": "running", "from_part": n})


def resolve_piece(session: Session, actor: str, role: str, piece_id: int, action: str) -> int:
    """An admin settles a message the bot lost track of. 'arrived': it is in the channel, mark it sent. 'resend': it is not
    there, send it once more (the part's job is queued again). Returns the post's ID."""
    roles.require(role, "channel.publish")
    pc = session.scalar(select(CmPostPart).where(CmPostPart.id == piece_id).with_for_update())
    if pc is None or pc.status != "unconfirmed":
        raise ValidationFailure("That message is not waiting for confirmation.")
    p = session.scalar(select(CmPost).where(CmPost.id == pc.post_id).with_for_update())
    now = store.now_utc()
    if action == "arrived":
        pc.status, pc.error = "sent", "confirmed in the channel by " + actor
    elif action == "resend":
        if p.status == "stopped":
            raise ValidationFailure("That post was stopped.")
        pc.status, pc.error = "pending", ""
        if p.status in ("completed", "failed"):
            p.status, p.last_error = "running", ""
        key = make_key(p.chat_id, p.post_date, f"{p.content_type}.p{pc.part_no}.r{int(now.timestamp())}")
        store.SqlJobStore(session).enqueue(key, flow.KIND_PART, {"post_id": p.id, "part_no": pc.part_no, "kind": p.content_type}, p.chat_id, now)
    else:
        raise ValidationFailure("Unknown action.")
    session.flush()
    left = session.scalar(select(func.count()).select_from(CmPostPart).where(CmPostPart.post_id == p.id, CmPostPart.status == "unconfirmed")) or 0
    if left == 0:
        for a in session.scalars(select(CmAlert).where(CmAlert.type == f"{p.content_type}_message_unconfirmed", CmAlert.chat_id == p.chat_id,
                                                       CmAlert.status != "resolved")):
            a.status, a.resolved_at = "resolved", now
    audit(session, actor, f"cm.channel.piece_{action}", f"post:{p.id}", {"part": pc.part_no, "piece": pc.piece_no, "status": "unconfirmed"},
          {"status": pc.status, "key": pc.idempotency_key})
    return p.id


# ================================================================ generation
def generate_item(session: Session, actor: str, role: str, kind: str, subject: str, hint: str, generator=None):
    roles.require(role, "content.manage")
    from app.gemini.base import GeneratorError

    if generator is None:
        from app.core.errors import FatalError
        from app.gemini.provider import get_generator
        try:
            generator = get_generator()
        except FatalError as exc:
            raise ValidationFailure(f"The AI helper is not configured: {exc}") from None
    chat = channel_chat(session)
    cfg = store.effective(session, chat.chat_id)
    m = _model(kind)
    since = store.now_utc() - timedelta(days=int(cfg["repetition_days"]))
    col = head_col(kind, m)
    avoid = list(session.scalars(select(col).where((m.status.in_(cc.LIVE_STATUSES)) | (m.published_at >= since)).limit(300)))
    subject = (subject or "").strip() or None
    if subject and kind != "sound" and _live_twin(session, kind, cc.norm_key(subject, kind)):
        raise ValidationFailure(f"'{subject}' is already in the bank.")
    try:
        content, uncertain, model_id = ai.generate(kind, generator, subject, (hint or "").strip() or None, avoid)
    except GeneratorError as exc:
        raise ValidationFailure(f"The AI helper could not answer just now ({exc}). Try again in a minute.") from None
    except ai.DraftError as exc:
        raise ValidationFailure(f"The AI helper's reply could not be used ({exc}). Try again.") from None
    row = create_item(session, actor, role, kind, content, origin="generated", model_id=model_id or None, generator_uncertain=uncertain)
    audit(session, actor, "cm.channel.generate", f"{kind}:{row.id}", None, {"item": head_of_row(kind, row), "asked_for": subject or "(its choice)",
                                                                            "uncertain": uncertain})
    return row


# ================================================================ reading, for the pages
def list_items(session: Session, kind: str, status: str = "", q: str = "", limit: int = 200) -> list:
    m = _model(kind)
    stmt = select(m).order_by(m.id.desc()).limit(limit)
    if status in cc.STATUSES:
        stmt = stmt.where(m.status == status)
    if q.strip():
        col = head_col(kind, m)
        stmt = stmt.where(col.ilike(f"%{q.strip()[:60]}%"))
    return list(session.scalars(stmt))


def status_counts(session: Session, kind: str) -> dict[str, int]:
    m = _model(kind)
    got = dict(session.execute(select(m.status, func.count()).group_by(m.status)).all())
    return {s: got.get(s, 0) for s in cc.STATUSES}


def preview(kind: str, content: dict, gap_seconds: int, audio: str | None) -> list[dict]:
    """Every part with its delay, for the editor: exactly what would be sent."""
    plan = posts.build_parts(kind, content, gap_seconds, audio)
    offsets = posts.planned_offsets(plan)
    return [{"part": p.part_no, "piece": p.piece_no, "of": posts.parts_total(plan), "title": posts.title_of(kind, p.part_no), "kind": p.kind,
             "text": p.text, "delay": p.delay_seconds, "at": offsets[p.part_no], "payload": p.payload} for p in plan]


def repetition_report(session: Session, kind: str, text: str) -> dict:
    """The Repetition check tool: where has this word or idiom been used, and when may it be used again?"""
    chat = channel_chat(session)
    cfg = store.effective(session, chat.chat_id)
    days = int(cfg["repetition_days"])
    key = cc.norm_key(text, kind)
    m = _model(kind)
    rows = list(session.scalars(select(m).where(m.norm_key == key).order_by(m.id))) if key else []
    today = rules.local_today(store.now_utc(), chat.timezone) if chat.timezone else store.now_utc().date()
    uses = SqlRepo(session).load_uses(kind)
    rep = rules.repetition_check(key, -1, today, uses, days)
    return {"key": key, "days": days, "today": today, "blocked": rep.blocked, "reason": rep.reason, "available_from": rep.available_from,
            "rows": [{"id": r.id, "item": head_of_row(kind, r), "status": r.status, "on": r.scheduled_for or (r.published_at.date() if r.published_at else None)}
                     for r in rows]}


def history(session: Session, limit: int = 60) -> list[dict]:
    out = []
    for p in session.scalars(select(CmPost).order_by(CmPost.started_at.desc()).limit(limit)):
        m = _model(p.content_type)
        item = session.get(m, p.content_id)
        sent = session.scalar(select(func.count(func.distinct(CmPostPart.part_no))).where(CmPostPart.post_id == p.id, CmPostPart.status.in_(DELIVERED))) or 0
        out.append({"post": p, "item": head_of_row(p.content_type, item) if item else "(deleted)", "sent": sent})
    return out


def post_detail(session: Session, post_id: int) -> dict | None:
    p = session.get(CmPost, post_id)
    if p is None:
        return None
    item = session.get(_model(p.content_type), p.content_id)
    parts = list(session.scalars(select(CmPostPart).where(CmPostPart.post_id == p.id).order_by(CmPostPart.part_no, CmPostPart.piece_no)))
    chat = session.get(CmChat, p.chat_id)
    events = list(session.scalars(select(CmActivity).where(CmActivity.chat_id == p.chat_id, CmActivity.event.like("post.%"),
                                                           CmActivity.detail["post"].astext == str(p.id)).order_by(CmActivity.id).limit(100)))
    return {"post": p, "item": item, "label": head_of_row(p.content_type, item) if item else "(deleted)", "parts": parts, "events": events,
            "username": chat.username if chat else None}


def upcoming(session: Session, days: int = 7) -> list[dict]:
    """Next `days` days of posts, each ready / at risk / blocked with the reasons. Today and tomorrow use the last
    preflight (which includes the live Telegram checks); later days are projected from the database alone."""
    chat = channel_chat(session)
    if not chat.timezone:
        return []
    now = store.now_utc()
    cfg = store.effective(session, chat.chat_id, now)
    repo = SqlRepo(session)
    today = rules.local_today(now, chat.timezone)
    day_list = [today + timedelta(days=i) for i in range(days)]
    out = []
    for kind, act in rules.ACTIVITIES.items():
        clock = cfg.get(act.time_key)
        items, uses = repo.load_items(kind), repo.load_uses(kind)
        proj = rules.project(day_list, [rules.Candidate(i.id, i.status, i.scheduled_for) for i in items])
        by_id = {i.id: i for i in items}
        for d in day_list:
            if not clock:
                continue
            at = rules.post_instant(d, clock, chat.timezone)
            if at + timedelta(minutes=int(cfg["channel.post_catchup_minutes"])) < now:
                continue
            posted = session.scalar(select(CmPost).where(CmPost.chat_id == chat.chat_id, CmPost.content_type == kind, CmPost.post_date == d))
            stored = session.get(CmPreflightResult, (chat.chat_id, kind, d))
            item = by_id.get(proj.get(d))
            if posted is not None:
                status, reasons, src = f"post {posted.status}", [], "post"
            elif stored is not None:
                status, src = stored.status, f"preflight {stored.checked_at.astimezone(rules.UTC):%H:%M} UTC"
                reasons = [c["detail"] for c in stored.checks if c["status"] in ("fail", "warn")]
            else:
                ch = flow.choose_item(kind, d, items, uses, int(cfg["repetition_days"]))
                if item is not None and (ch.item is None or ch.item.id != item.id):
                    why = next((w for i, w in ch.skipped if i == item.id), "")
                else:
                    why = ""
                reasons = [] if item is not None and not why else ([why] if why else ["No approved item for this day."])
                if flow._is_paused(cfg, act):
                    reasons.append("Automatic publishing is paused.")
                status = "blocked" if reasons else "ready"
                if status == "ready" and kind in ("word", "sound") and item is not None and not item.audio:
                    status, reasons = "at_risk", ["No audio attached; the post will go without it."]
                src = "projected (Telegram checks run an hour before)"
            out.append({"date": d, "kind": kind, "label": act.label, "time": clock, "item": item.label if item else "", "status": status,
                        "reasons": reasons, "source": src, "within_24h": at <= now + timedelta(hours=24)})
    return sorted(out, key=lambda r: (r["date"], r["time"]))


def channel_counts(session: Session, now: datetime | None = None) -> dict[str, int]:
    """Numbers for the Overview health tiles (merged into store.counts())."""
    now = now or store.now_utc()
    chat = session.get(CmChat, C.CHANNEL_ID)
    out: dict[str, int] = {}
    if chat is None or not chat.timezone:
        return out
    cfg = store.effective(session, chat.chat_id, now)
    repo = SqlRepo(session)
    today = rules.local_today(now, chat.timezone)
    out["runway_warning_days"] = int(cfg["channel.runway_warning_days"])
    for kind in rules.ACTIVITIES:
        items, uses = repo.load_items(kind), repo.load_uses(kind)
        usable = [i for i in items if not rules.repetition_check(i.key, i.id, today, uses, int(cfg["repetition_days"])).blocked
                  and not cc.check(kind, i.content, bool(i.audio)).blocking]
        out[f"runway_{kind}"] = rules.runway_days(len(usable))
        # approved or scheduled items that the repetition period keeps out of the runway: the document's "repetition conflicts"
        out["repetition_conflicts"] = out.get("repetition_conflicts", 0) + sum(
            1 for i in items if rules.repetition_check(i.key, i.id, today, uses, int(cfg["repetition_days"])).blocked)
        out[f"{kind}_off"] = 0 if cfg.get(rules.ACTIVITIES[kind].time_key) else 1
        out[f"{kind}_flagged"] = repo.count_flagged(kind)
    out["posts_failed"] = session.scalar(select(func.count()).select_from(CmPost).where(CmPost.status == "failed",
                                                                                        CmPost.started_at >= now - timedelta(days=7))) or 0
    out["messages_unconfirmed"] = session.scalar(select(func.count()).select_from(CmPostPart).where(CmPostPart.status == "unconfirmed")) or 0
    out["posts_running_long"] = session.scalar(select(func.count()).select_from(CmPost).where(CmPost.status == "running",
                                                                                              CmPost.started_at <= now - timedelta(hours=2))) or 0
    return out
