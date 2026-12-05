"""Dashboard pages for the channel (Phase 1): Word of the Day and Idiom of the Day.

Same login, session, CSRF and roles as cm_router.py. Pages: Channel (queue, schedule, controls), the item editor with a
preview of every part and its delay, History and a post's detail. Every change goes through app/cm/channel_store.py,
which checks the role and writes the audit entry.
"""
from __future__ import annotations

import asyncio
from datetime import date, timedelta

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse
from markupsafe import Markup
from sqlalchemy import select

from app.admin_web.cm_router import _need, _role
from app.admin_web.router import Auth, _guard, _redirect, csrf_protect, current, flash, render, templates
from app.cm import channel_content as cc
from app.cm import channel_flow as flow
from app.cm import channel_posts as posts
from app.cm import channel_rules as rules
from app.cm import channel_store as cs
from app.cm import roles, store
from app.core.errors import ValidationFailure
from app.database.models.cm_channel_models import CmPost
from app.database.session import sync_session

router = APIRouter(prefix="/admin/cm/channel", include_in_schema=False)

templates.env.filters["tg_preview"] = lambda text: Markup(posts.safe_preview_html(text or ""))   # nosec: only our own tags survive
templates.env.filters["cm_dt"] = lambda d: d.strftime("%d %b %Y %H:%M UTC") if d else "-"
templates.env.filters["cm_d"] = lambda d: d.strftime("%d %b %Y") if d else "-"
templates.env.filters["minsec"] = lambda s: f"{int(s) // 60} min {int(s) % 60} s" if int(s) % 60 else f"{int(s) // 60} min"

BASE = "/admin/cm/channel"


def _kind(kind: str) -> str:
    if kind not in cc.KINDS:
        raise HTTPException(status_code=404, detail="not found")
    return kind


def _form(kind: str, form: dict):
    """The stored shape of a submitted form. A sound's exercises are JSON, so a typo is reported on the page instead of losing the field."""
    try:
        return cc.from_form(kind, form)
    except ValueError as exc:
        raise ValidationFailure(str(exc)) from None


def _item_url(kind: str, item_id: int) -> str:
    return f"{BASE}/item/{kind}/{item_id}"


def _do(action, ok_url, ok_message: str, err_url: str | None = None):
    """Run an admin action. A refusal becomes a red message; success goes to ok_url (a string, or a function of the action's result)."""
    try:
        result = action()
    except ValidationFailure as exc:
        return flash(_redirect(err_url or (ok_url if isinstance(ok_url, str) else BASE + "/")), exc.user_message, "error")
    return flash(_redirect(ok_url(result) if callable(ok_url) else ok_url), ok_message, "ok")


def _caps(role: str | None) -> dict:
    return {"can_edit": roles.can(role, "content.manage"), "can_schedule": roles.can(role, "schedule.manage"),
            "can_publish": roles.can(role, "channel.publish"), "can_pause": roles.can(role, "channel.pause")}


# ------------------------------------------------------------------ the Channel page
@router.get("/", response_class=HTMLResponse)
def channel_page(request: Request, kind: str = "word", status: str = "", q: str = "", rep: str = "", rep_kind: str = "word",
                 auth: Auth = Depends(current)):
    kind = _kind(kind)
    with sync_session() as s:
        role = _role(s, auth)
        _need(role, "view.overview")
        chat = cs.channel_chat(s)
        cfg = store.effective(s, chat.chat_id)
        items = cs.list_items(s, kind, status, q)
        counts = {k: cs.status_counts(s, k) for k in cc.KINDS}
        report = cs.repetition_report(s, _kind(rep_kind), rep) if rep.strip() else None
        run = cs.channel_counts(s)
        schedule = cs.upcoming(s)
        s.expunge_all()
    paused = {"all": bool(cfg.get("paused")), **{k: bool(cfg.get(a.pause_key)) for k, a in rules.ACTIVITIES.items()}}
    times = {k: cfg.get(a.time_key) for k, a in rules.ACTIVITIES.items()}
    return render(request, "cm_channel.html", auth, role=role, chat=chat, kind=kind, status=status, q=q, items=items, counts=counts,
                  report=report, rep=rep, rep_kind=rep_kind, run=run, schedule=schedule, paused=paused, times=times,
                  activities=rules.ACTIVITIES, statuses=cc.STATUSES, gap=int(cfg["post_part_gap_seconds"]),
                  repetition_days=int(cfg["repetition_days"]), **_caps(role))


@router.post("/pause")
def pause(scope: str = Form(""), paused: str = Form(""), auth: Auth = Depends(csrf_protect)):
    on = paused == "1"

    def action():
        with sync_session() as s:
            return cs.set_pause(s, auth.actor.id, _role(s, auth) or "", scope, on)
    try:
        still = action()
    except ValidationFailure as exc:
        return flash(_redirect(BASE + "/"), exc.user_message, "error")
    if on:
        return flash(_redirect(BASE + "/"), "Automatic publishing paused. A post already under way will finish its parts.", "ok")
    if still:
        return flash(_redirect(BASE + "/"), "Resumed here, but a higher setting (the global or chat pause) still holds it.", "error")
    return flash(_redirect(BASE + "/"), "Resumed.", "ok")


@router.post("/time")
def posting_time(kind: str = Form(""), clock: str = Form(""), clear: str = Form(""), auth: Auth = Depends(csrf_protect)):
    def action():
        with sync_session() as s:
            cs.set_posting_time(s, auth.actor.id, _role(s, auth) or "", kind, clock, clear=bool(clear))
    return _guard(action, BASE + "/", "Posting time saved." if not clear else "Back to the default time.")


@router.post("/check-now")
def check_now(kind: str = Form(""), auth: Auth = Depends(csrf_protect)):
    """Run the preflight now, with live Telegram checks, for the next post of one activity."""
    def action():
        from app.cm.gateway import open_gateway
        with sync_session() as s:
            role = _role(s, auth) or ""
            roles.require(role, "schedule.manage")
            if kind not in rules.ACTIVITIES:
                raise ValidationFailure("Unknown activity.")
            chat = cs.channel_chat(s)
            if not chat.timezone:
                raise ValidationFailure("Set the channel's timezone first.")
            chat_id, tz = chat.chat_id, chat.timezone

        async def go():
            async with open_gateway() as gw:
                with cs.repo_session() as repo:
                    now = store.now_utc()
                    day = rules.local_today(now, tz)
                    clock = repo.settings(chat_id, now).get(rules.ACTIVITIES[kind].time_key)
                    if clock and rules.post_instant(day, clock, tz) + timedelta(minutes=30) < now:
                        day += timedelta(days=1)          # today's time has gone: check tomorrow's post
                    await flow.preflight(repo, gw, chat_id, kind, day, now)
        try:
            asyncio.run(go())
        except ValidationFailure:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ValidationFailure(f"The check could not run: {type(exc).__name__}.") from None
    return _guard(action, BASE + "/", "Checked. See the schedule below and the Alerts page.")


# ------------------------------------------------------------------ adding items
@router.get("/new", response_class=HTMLResponse)
def new_item(request: Request, kind: str = "word", auth: Auth = Depends(current)):
    kind = _kind(kind)
    with sync_session() as s:
        role = _role(s, auth)
        _need(role, "content.manage")
    return render(request, "cm_channel_item.html", auth, role=role, kind=kind, item=None, form=cc.to_form(kind, {}), audio="", parts=None,
                  report=None, **_caps(role), registers=cc.REGISTERS, today=date.today())


@router.post("/generate")
def generate(kind: str = Form("word"), subject: str = Form(""), hint: str = Form(""), auth: Auth = Depends(csrf_protect)):
    kind = _kind(kind)

    def action():
        with sync_session() as s:
            return cs.generate_item(s, auth.actor.id, _role(s, auth) or "", kind, subject, hint).id
    return _do(action, lambda item_id: _item_url(kind, item_id), "Draft written. It is flagged until you check it and approve it.", f"{BASE}/?kind={kind}")


@router.post("/create")
def create(request_kind: str = Form("word", alias="kind"), word: str = Form(""), spelling: str = Form(""), ipa: str = Form(""),
           part_of_speech: str = Form(""), definition: str = Form(""), simple_definition: str = Form(""), extra_meanings: str = Form(""),
           usage_context: str = Form(""), formal_informal_notes: str = Form(""), common_mistakes: str = Form(""), synonyms: str = Form(""),
           antonyms: str = Form(""), related_words: str = Form(""), confusable_words: str = Form(""), grammar_forms: str = Form(""),
           examples: str = Form(""), poll_question: str = Form(""), poll_options: str = Form(""), poll_correct: str = Form(""),
           poll_explanation: str = Form(""), audio: str = Form(""), idiom: str = Form(""), meaning: str = Form(""),
           simple_explanation: str = Form(""), context: str = Form(""), situations: str = Form(""), register: str = Form(""),
           similar_idioms: str = Form(""), when_not_to_use: str = Form(""),
           name: str = Form(""), sound_kind: str = Form(""), voicing: str = Form(""), production: str = Form(""), tongue: str = Form(""), lips: str = Form(""), teeth: str = Form(""), airflow: str = Form(""), differences: str = Form(""), confusable_sounds: str = Form(""), common_errors: str = Form(""), example_words_by_position: str = Form(""), audio_file_ids: str = Form(""), exercises: str = Form(""), assessment_questions: str = Form(""), auth: Auth = Depends(csrf_protect)):
    kind = _kind(request_kind)
    form = {k: v for k, v in locals().items() if k not in ("request_kind", "auth", "kind", "audio")}

    def action():
        with sync_session() as s:
            return cs.create_item(s, auth.actor.id, _role(s, auth) or "", kind, _form(kind, form), audio=audio if kind == "word" else None).id
    return _do(action, lambda item_id: _item_url(kind, item_id), "Saved and checked. Review the flags below.", f"{BASE}/new?kind={kind}")


# ------------------------------------------------------------------ one item
@router.get("/item/{kind}/{item_id}", response_class=HTMLResponse)
def item_page(request: Request, kind: str, item_id: int, auth: Auth = Depends(current)):
    kind = _kind(kind)
    with sync_session() as s:
        role = _role(s, auth)
        _need(role, "view.overview")
        row = cs._get(s, kind, item_id)
        chat = cs.channel_chat(s)
        cfg = store.effective(s, chat.chat_id)
        content = cs.content_of(kind, row)
        audio = (row.audio_file_id or "") if kind == "word" else ""
        try:
            parts = cs.preview(kind, content, int(cfg["post_part_gap_seconds"]), audio or None)
            preview_error = ""
        except (ValueError, KeyError, TypeError) as exc:
            parts, preview_error = None, f"A preview cannot be built yet: {exc}"
        report = cc.check(kind, content, bool(audio))
        post = None
        if row.status == "published":
            post = s.scalar(select(CmPost).where(CmPost.content_type == kind, CmPost.content_id == row.id).order_by(CmPost.id.desc()))
        s.expunge_all()
    return render(request, "cm_channel_item.html", auth, role=role, kind=kind, item=row, form=cc.to_form(kind, content), audio=audio,
                  parts=parts, preview_error=preview_error, report=report, post=post, registers=cc.REGISTERS, today=date.today(),
                  head=cs.head_of_row(kind, row), **_caps(role))


@router.post("/item/{kind}/{item_id}/save")
def item_save(kind: str, item_id: int, word: str = Form(""), spelling: str = Form(""), ipa: str = Form(""), part_of_speech: str = Form(""),
              definition: str = Form(""), simple_definition: str = Form(""), extra_meanings: str = Form(""), usage_context: str = Form(""),
              formal_informal_notes: str = Form(""), common_mistakes: str = Form(""), synonyms: str = Form(""), antonyms: str = Form(""),
              related_words: str = Form(""), confusable_words: str = Form(""), grammar_forms: str = Form(""), examples: str = Form(""),
              poll_question: str = Form(""), poll_options: str = Form(""), poll_correct: str = Form(""), poll_explanation: str = Form(""),
              audio: str = Form(""), idiom: str = Form(""), meaning: str = Form(""), simple_explanation: str = Form(""),
              context: str = Form(""), situations: str = Form(""), register: str = Form(""), similar_idioms: str = Form(""),
              when_not_to_use: str = Form(""),
              name: str = Form(""), sound_kind: str = Form(""), voicing: str = Form(""), production: str = Form(""), tongue: str = Form(""), lips: str = Form(""), teeth: str = Form(""), airflow: str = Form(""), differences: str = Form(""), confusable_sounds: str = Form(""), common_errors: str = Form(""), example_words_by_position: str = Form(""), audio_file_ids: str = Form(""), exercises: str = Form(""), assessment_questions: str = Form(""), auth: Auth = Depends(csrf_protect)):
    kind = _kind(kind)
    form = {k: v for k, v in locals().items() if k not in ("kind", "item_id", "audio", "auth")}

    def action():
        with sync_session() as s:
            cs.update_item(s, auth.actor.id, _role(s, auth) or "", kind, item_id, _form(kind, form), audio=audio if kind == "word" else None)
    return _guard(action, _item_url(kind, item_id), "Saved and checked again. If it was approved, it needs approving again.")


@router.post("/item/{kind}/{item_id}/validate")
def item_validate(kind: str, item_id: int, auth: Auth = Depends(csrf_protect)):
    kind = _kind(kind)

    def action():
        with sync_session() as s:
            cs.validate_item(s, auth.actor.id, _role(s, auth) or "", kind, item_id)
    return _guard(action, _item_url(kind, item_id), "Checked again.")


@router.post("/item/{kind}/{item_id}/approve")
def item_approve(kind: str, item_id: int, checked_against: str = Form(""), auth: Auth = Depends(csrf_protect)):
    kind = _kind(kind)

    def action():
        with sync_session() as s:
            cs.approve_item(s, auth.actor.id, _role(s, auth) or "", kind, item_id, checked_against)
    return _guard(action, _item_url(kind, item_id), "Approved. It can now be scheduled or posted.")


@router.post("/item/{kind}/{item_id}/flag")
def item_flag(kind: str, item_id: int, reason: str = Form(""), auth: Auth = Depends(csrf_protect)):
    kind = _kind(kind)

    def action():
        with sync_session() as s:
            cs.flag_item(s, auth.actor.id, _role(s, auth) or "", kind, item_id, reason)
    return _guard(action, _item_url(kind, item_id), "Flagged. It will not be posted.")


@router.post("/item/{kind}/{item_id}/skip")
def item_skip(kind: str, item_id: int, auth: Auth = Depends(csrf_protect)):
    kind = _kind(kind)

    def action():
        with sync_session() as s:
            cs.skip_item(s, auth.actor.id, _role(s, auth) or "", kind, item_id)
    return _guard(action, f"{BASE}/?kind={kind}", "Skipped.")


@router.post("/item/{kind}/{item_id}/reopen")
def item_reopen(kind: str, item_id: int, auth: Auth = Depends(csrf_protect)):
    kind = _kind(kind)

    def action():
        with sync_session() as s:
            cs.reopen_item(s, auth.actor.id, _role(s, auth) or "", kind, item_id)
    return _guard(action, _item_url(kind, item_id), "Reopened and checked.")


@router.post("/item/{kind}/{item_id}/schedule")
def item_schedule(kind: str, item_id: int, day: str = Form(""), auth: Auth = Depends(csrf_protect)):
    kind = _kind(kind)

    def action():
        try:
            d = date.fromisoformat(day)
        except ValueError:
            raise ValidationFailure("Choose a date.") from None
        with sync_session() as s:
            cs.schedule_item(s, auth.actor.id, _role(s, auth) or "", kind, item_id, d)
    return _guard(action, _item_url(kind, item_id), "Scheduled.")


@router.post("/item/{kind}/{item_id}/unschedule")
def item_unschedule(kind: str, item_id: int, auth: Auth = Depends(csrf_protect)):
    kind = _kind(kind)

    def action():
        with sync_session() as s:
            cs.unschedule_item(s, auth.actor.id, _role(s, auth) or "", kind, item_id)
    return _guard(action, _item_url(kind, item_id), "Back to approved, no date.")


@router.post("/item/{kind}/{item_id}/publish-now")
def item_publish_now(kind: str, item_id: int, auth: Auth = Depends(csrf_protect)):
    kind = _kind(kind)

    def action():
        with sync_session() as s:
            cs.publish_now(s, auth.actor.id, _role(s, auth) or "", kind, item_id)
    return _guard(action, _item_url(kind, item_id), "Queued. Part 1 goes out within a minute, then the rest follow.")


# ------------------------------------------------------------------ history
@router.get("/history", response_class=HTMLResponse)
def history_page(request: Request, auth: Auth = Depends(current)):
    with sync_session() as s:
        role = _role(s, auth)
        _need(role, "view.overview")
        rows = cs.history(s)
        chat = cs.channel_chat(s)
        username = chat.username
        s.expunge_all()
    return render(request, "cm_channel_history.html", auth, role=role, rows=rows, username=username)


@router.get("/post/{post_id}", response_class=HTMLResponse)
def post_page(request: Request, post_id: int, auth: Auth = Depends(current)):
    with sync_session() as s:
        role = _role(s, auth)
        _need(role, "view.overview")
        d = cs.post_detail(s, post_id)
        if d is None:
            raise HTTPException(status_code=404, detail="not found")
        s.expunge_all()
    return render(request, "cm_channel_post.html", auth, role=role, d=d, **_caps(role))


@router.post("/post/{post_id}/stop")
def post_stop(post_id: int, auth: Auth = Depends(csrf_protect)):
    def action():
        with sync_session() as s:
            cs.stop_post(s, auth.actor.id, _role(s, auth) or "", post_id)
    return _guard(action, f"{BASE}/post/{post_id}", "Stopped. Parts already sent stay in the channel.")


@router.post("/post/{post_id}/retry")
def post_retry(post_id: int, auth: Auth = Depends(csrf_protect)):
    def action():
        with sync_session() as s:
            cs.retry_post(s, auth.actor.id, _role(s, auth) or "", post_id)
    return _guard(action, f"{BASE}/post/{post_id}", "Queued again. The unsent parts go out from the next minute.")


@router.post("/post/{post_id}/piece/{piece_id}/{action}")
def piece_resolve(post_id: int, piece_id: int, action: str, auth: Auth = Depends(csrf_protect)):
    """Settle a message the bot lost track of: 'arrived' (it is in the channel) or 'resend' (it is not)."""
    def action_():
        with sync_session() as s:
            cs.resolve_piece(s, auth.actor.id, _role(s, auth) or "", piece_id, action)
    return _do(action_, f"{BASE}/post/{post_id}", "Recorded." if action == "arrived" else "Queued: it will be sent once, within a minute.")
