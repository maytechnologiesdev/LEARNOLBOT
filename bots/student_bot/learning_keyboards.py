"""N4/L4 keyboards (plain data). Callback scheme (all <= 64 bytes):
    w:<page 0-3>:<word_id>   word card page      qs:q | qs:r | qs:t   start quiz / revision / tutor
    qa:<attempt_id>:<0-3|x>  quiz answer         qn:<session_id>      next question
    pr                       progress            sn:<word_id>         pick word for sentence practice
    ex:<word_id>             deeper explanation  m:words              today's words
"""
from __future__ import annotations

from app.learning_engine.word_card import PAGES, PAGE_LABELS
from bots.student_bot import callbacks as cb
from bots.student_bot.keyboards import Button, Keyboard

MENU = [Button("Menu", cb.build("m", "menu"))]


def word_list(words) -> Keyboard:
    return [[Button(w.headword, cb.build("w", 0, w.id))] for w in words] + [MENU]


def card(word_id, page: int, level: int) -> Keyboard:
    nav = [Button(("• " if i == page else "") + PAGE_LABELS[p], cb.build("w", i, word_id)) for i, p in enumerate(PAGES)]
    extra = [Button("Use it in a sentence", cb.build("sn", word_id))]
    if level >= 4:
        extra.append(Button("Go deeper", cb.build("ex", word_id)))
    return [nav[:2], nav[2:], extra, [Button("Today's words", cb.build("m", "words")), *MENU]]


def answers(attempt_id, option_count: int = 4) -> Keyboard:
    letters = "ABCD"[:option_count]
    return [[Button(letters[i], cb.build("qa", attempt_id, i)) for i in range(option_count)],
            [Button("I'm not sure", cb.build("qa", attempt_id, "x"))]]


def next_question(session_id) -> Keyboard:
    return [[Button("Next question", cb.build("qn", session_id))]]


def after_session() -> Keyboard:
    return [[Button("Another quiz", cb.build("qs", "q")), Button("Revision", cb.build("qs", "r"))],
            [Button("Progress", cb.build("pr")), *MENU]]


def pick_words(prefix: str, words) -> Keyboard:
    return [[Button(w.headword, cb.build(prefix, w.id))] for w in words] + [MENU]


def fallback_quiz() -> Keyboard:
    return [[Button("Take a quiz", cb.build("qs", "q"))], MENU]
