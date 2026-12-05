"""Phase 3: a learner's answer to a quiz poll the bot sent to a group.

A `poll_answer` update carries the poll, the person and the options they chose, so there is no message and no learner middleware
involved. The handler turns it into a plain AnswerEvent and hands it to app/cm/session_store.py in a worker thread (the engine uses
synchronous SQL). A database failure is raised, so the webhook releases the update and Telegram sends it again; a repeat is
harmless because one learner can have one answer per question.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from aiogram import Router
from aiogram.types import PollAnswer

from app.cm import session_rules, session_store

poll_router = Router(name="poll_answers")


@poll_router.poll_answer()
async def on_poll_answer(event: PollAnswer) -> None:
    user = event.user
    if user is None or user.is_bot:
        return                                    # an anonymous admin or a bot: there is no learner to credit
    ev = session_rules.AnswerEvent(poll_id=event.poll_id, learner_id=user.id, option_ids=tuple(event.option_ids or ()),
                                   received_at=datetime.now(timezone.utc), username=user.username)
    await asyncio.to_thread(session_store.handle_answer_sync, ev)
