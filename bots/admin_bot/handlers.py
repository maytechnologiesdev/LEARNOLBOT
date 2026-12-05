"""Admin bot handlers. Thin (A1): parse -> VocabularyService -> format. State lives in the KV store (A3)."""
from __future__ import annotations

import uuid

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy import select

from app.core.config import get_settings
from app.core.errors import ValidationFailure
from app.core.queue import get_queue
from app.database.models import VocabularyGenerationJob
from app.vocabulary import state_machine as sm
from app.vocabulary.generation import GenerationRequest
from app.vocabulary.importer import MAX_IMPORT_BYTES
from app.vocabulary.service import EDITABLE_FIELDS, VocabularyService
from bots.admin_bot import callbacks as cb
from bots.admin_bot import templates as t

router = Router(name="admin")
STATE_TTL = 600


def _kb(rows: list[list[tuple[str, str]]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=a, callback_data=b) for a, b in r] for r in rows])


def _review_kb(word_id) -> InlineKeyboardMarkup:
    return _kb([[("✅ Approve", cb.build("rv", "a", word_id)), ("🚀 Approve+publish", cb.build("rv", "p", word_id))],
                [("✏️ Edit", cb.build("rv", "e", word_id)), ("❌ Reject", cb.build("rv", "r", word_id))],
                [("🗄 Archive", cb.build("rv", "x", word_id)), ("⏭ Next", cb.build("rv", "s", word_id))]])


async def _svc(session, fn):
    """Run a VocabularyService call on the async session."""
    return await session.run_sync(lambda s: fn(VocabularyService(s)))


def _id(parts: tuple[str, ...]) -> uuid.UUID | None:
    try:
        return uuid.UUID(parts[2])
    except (IndexError, ValueError):
        return None


async def _show_next(user_id: int, sender, session, kv, *, after_id: uuid.UUID | None = None) -> None:
    def work(svc: VocabularyService):
        queue = svc.pending_queue(limit=2)
        queue = [w for w in queue if w.id != after_id] or []
        if not queue:
            return None, 0
        return t.word_card(queue[0], svc.pending_count()), queue[0].id
    card, wid = await _svc(session, work)
    if card is None:
        return await sender.send_text(user_id, t.QUEUE_EMPTY, escape=False)
    await kv.set(f"adm:cur:{user_id}", str(wid), ex=3600)
    await sender.send_text(user_id, card, reply_markup=_review_kb(wid), escape=False)


@router.message(Command("review"))
async def cmd_review(message: Message, sender, session, kv):
    await _show_next(message.from_user.id, sender, session, kv)


@router.message(Command("inventory"))
async def cmd_inventory(message: Message, sender, session):
    inv = await _svc(session, lambda s: s.inventory())
    await sender.send_text(message.from_user.id, t.inventory_text(inv), escape=False)


@router.message(Command("generate"))
async def cmd_generate(message: Message, sender, session, actor):
    parsed = t.parse_generate_args(message.text or "")
    if parsed is None:
        raise ValidationFailure("Use: /generate count level topic [type]   e.g. /generate 10 5 Science noun")
    count, level, topic, word_type, extras = parsed
    settings = get_settings()
    if not (settings.gemini_api_key and settings.gemini_model_id):
        raise ValidationFailure("Gemini is not configured yet (GEMINI_API_KEY / GEMINI_MODEL_ID).")
    req = GenerationRequest(count, level, topic, word_type, extras)
    job = await _svc(session, lambda s: s.create_generation_job(req, actor, settings.gemini_model_id))
    await session.commit()                                   # the job row must exist before a worker looks for it
    get_queue().enqueue("generate_vocabulary", {"job_id": str(job.id), "batch": 0}, idempotency_key=f"vocabgen:{job.id}:0")
    plan = ", ".join(f"{d['needed']} x {d['lo']}-{d['hi']} letters" for d in job.length_plan)
    await sender.send_text(message.from_user.id,
                           f"Generation started: {count} Level {level} words about {topic}.\nPlan: {plan}\n"
                           f"Results arrive in /review as pending words. Check progress with /jobs.")


@router.message(Command("jobs"))
async def cmd_jobs(message: Message, sender, session):
    jobs = list((await session.scalars(select(VocabularyGenerationJob).order_by(
        VocabularyGenerationJob.created_at.desc()).limit(5))).all())
    text = "\n\n".join(t.job_line(j) for j in jobs) or "No generation jobs yet."
    await sender.send_text(message.from_user.id, text, escape=False)


@router.message(Command("publish"))
async def cmd_publish(message: Message, sender, session, actor):
    arg = (message.text or "").partition(" ")[2].strip()
    level = int(arg) if arg.isdigit() and 1 <= int(arg) <= 5 else None
    done, failed = await _svc(session, lambda s: s.bulk_publish_approved(actor, level))
    text = f"Published {done} approved word(s)." + ("\nNot published:\n" + "\n".join(failed[:10]) if failed else "")
    await sender.send_text(message.from_user.id, text)


@router.message(Command("edit"))
async def cmd_edit(message: Message, sender, session, kv, actor):
    parts = (message.text or "").split(maxsplit=2)
    cur = await kv.get(f"adm:cur:{message.from_user.id}")
    if len(parts) < 3 or parts[1] not in EDITABLE_FIELDS or not cur:
        raise ValidationFailure("Open a word with /review first, then: /edit field value. Fields: " + ", ".join(EDITABLE_FIELDS))
    word = await _svc(session, lambda s: s.edit_word(uuid.UUID(cur), actor, **{parts[1]: parts[2]}))
    card = await _svc(session, lambda s: t.word_card(s.get(word.id), s.pending_count()))
    await sender.send_text(message.from_user.id, "Saved.\n\n" + card, reply_markup=_review_kb(word.id), escape=False)


@router.message(F.document, F.caption.startswith("/import"))
async def on_import(message: Message, sender, session, actor):
    doc = message.document
    if doc.file_size and doc.file_size > MAX_IMPORT_BYTES:
        raise ValidationFailure("That file is too large (limit 2 MB).")
    buf = await message.bot.download(doc)
    content = buf.read() if buf else b""

    def work(svc: VocabularyService):
        report = svc.import_report(content, doc.file_name or "")
        saved, errors = (0, []) if report.file_error else svc.persist_import(report, actor)
        return report, saved, errors
    report, saved, errors = await _svc(session, work)
    text = report.summary() + (f"\nSaved {saved} word(s) as pending approval." if not report.file_error else "")
    if errors:
        text += "\nNot saved:\n" + "\n".join(errors[:8])
    await sender.send_text(message.from_user.id, text)


@router.callback_query(F.data.startswith("rv:"))
async def on_review(query: CallbackQuery, sender, session, kv, actor):
    parts = cb.parse(query.data)
    await query.answer()
    uid, action = query.from_user.id, parts[1] if len(parts) > 1 else ""
    if action == "n":
        return await _show_next(uid, sender, session, kv)
    wid = _id(parts)
    if wid is None:
        raise ValidationFailure("That button is out of date.")
    if action == "s":
        return await _show_next(uid, sender, session, kv, after_id=wid)
    if action == "e":
        return await sender.send_text(uid, "Send: /edit field value\nFields: " + ", ".join(EDITABLE_FIELDS))
    if action in ("r", "x"):                                  # these need a reason: wait for the next text message
        await kv.set(f"adm:reason:{uid}", f"{action}:{wid}", ex=STATE_TTL)
        return await sender.send_text(uid, "Send the reason as your next message (min 3 characters).")
    if action in ("a", "p"):
        def work(svc: VocabularyService):
            svc.transition(wid, sm.APPROVED, actor, "approved")
            if action == "p":
                svc.transition(wid, sm.PUBLISHED, actor, "published on approval")
        await _svc(session, work)
        await sender.send_text(uid, "Published." if action == "p" else "Approved. Use /publish to release approved words.")
        return await _show_next(uid, sender, session, kv, after_id=wid)
    raise ValidationFailure("That button is out of date.")


@router.message(F.text & ~F.text.startswith("/"))
async def on_text(message: Message, sender, session, kv, actor, admin_actor):
    """Plain text is only meaningful inside a flow (N6: reasons, announcement text) or as the reason for a word reject/archive."""
    from bots.admin_bot.flows import handle_text

    uid = message.from_user.id
    if await handle_text(message.text or "", uid, sender, session, kv, admin_actor):
        return
    pending = await kv.get(f"adm:reason:{uid}")
    if not pending:
        return await sender.send_text(uid, "Send /admin to see the commands.")
    action, _, wid = pending.partition(":")
    target = sm.REJECTED if action == "r" else sm.ARCHIVED
    await _svc(session, lambda s: s.transition(uuid.UUID(wid), target, actor, message.text))
    await kv.delete(f"adm:reason:{uid}")
    await sender.send_text(uid, f"Word {target}.")
    await _show_next(uid, sender, session, kv, after_id=uuid.UUID(wid))


# ---------------------------------------------------------------- error audit (spec: users never see backend errors,
# admins can see every one with time, issue and what the user was doing)
ERRORS_PERMISSION = "incidents.read"


async def _may_view_errors(session, user_id: int) -> bool:
    from app.administration.service import admin_has_permission

    return await session.run_sync(lambda s: admin_has_permission(s, user_id, ERRORS_PERMISSION))


@router.message(Command("errors"))
async def cmd_errors(message: Message, sender, session, **_):
    """/errors            last 10 audited errors
    /errors today      24-hour summary
    /errors user <id>  errors a specific learner experienced"""

    from app.incidents import format as fmt
    from app.incidents import query as q

    uid = message.from_user.id
    if not await _may_view_errors(session, uid):
        return await sender.send_text(uid, t.NOT_AUTHORISED)
    args = (message.text or "").split()[1:]
    if args[:1] == ["today"]:
        total, users, open_n, top = await session.run_sync(q.today_summary)
        return await sender.send_text(uid, fmt.summary_text(total, users, open_n, top), escape=False)
    tg = None
    if args[:1] == ["user"]:
        if len(args) < 2 or not args[1].isdigit():
            raise ValidationFailure("Usage: /errors user <telegram id>")
        tg = int(args[1])
    rows = await session.run_sync(lambda s: q.recent_errors(s, limit=10, telegram_id=tg))
    if not rows:
        return await sender.send_text(uid, "No errors recorded. 🎉")
    await sender.send_text(uid, "\n\n".join(fmt.list_line(r) for r in rows) + "\n\nOpen one: /error &lt;id&gt;", escape=False)


@router.message(Command("error"))
async def cmd_error(message: Message, sender, session, **_):
    from app.incidents import format as fmt
    from app.incidents import query as q

    uid = message.from_user.id
    if not await _may_view_errors(session, uid):
        return await sender.send_text(uid, t.NOT_AUTHORISED)
    args = (message.text or "").split()[1:]
    if not args:
        raise ValidationFailure("Usage: /error <id> (the 8 characters shown in /errors)")
    row = await session.run_sync(lambda s: q.find_error(s, args[0]))
    if row is None:
        raise ValidationFailure("I couldn't find an error with that id.")
    from app.core.settings_service import get_system_setting

    show_tb = bool(await get_system_setting(session, "incident_telegram_show_traceback"))   # default off: plan N6
    await sender.send_text(uid, fmt.detail_text(row, show_traceback=show_tb), escape=False)
