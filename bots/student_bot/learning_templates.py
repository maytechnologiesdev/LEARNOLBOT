"""N4/L4 message text (Telegram HTML; every dynamic value is escaped here). No aiogram import."""
from __future__ import annotations

import html

from app.learning_engine.progress import ACHIEVEMENTS

LETTERS = "ABCD"


def _e(x) -> str:
    return html.escape(str(x), quote=False)


NOTHING_YET = "You don't have any words yet. Your first words arrive at your delivery time. You can change it in /settings."
NOTHING_DUE = "Nothing is due for revision right now. Come back later, or try a quiz."
PRO_ONLY = "The tutor is part of Pro. Send /upgrade to get it. A quiz or revision works for everyone."
NO_SENTENCE_WORDS = "Learn a few words first, then you can practise them in sentences."
SENTENCE_EXPIRED = "That sentence practice expired. Send /sentence to start again."


def words_header(n: int) -> str:
    return f"<b>Today's words</b> ({n})\nTap a word to open its card."


def question(position: int, total: int, payload: dict, hint: str = "") -> str:
    opts = "\n".join(f"<b>{LETTERS[i]}.</b> {_e(o)}" for i, o in enumerate(payload["options"]))
    tip = f"💡 <i>{_e(hint)}</i>\n\n" if hint else ""
    return f"{tip}<b>Question {position} of {total}</b>\n\n{_e(payload['prompt'])}\n\n{opts}"


def feedback(correct: bool, correct_text: str, explanation: str, duplicate: bool) -> str:
    head = "✅ <b>Correct!</b>" if correct else f"❌ <b>Not quite.</b> The answer was: <b>{_e(correct_text)}</b>"
    note = "\n<i>(Already answered; your first answer counted.)</i>" if duplicate else ""
    return f"{head}\n\n{_e(explanation)}{note}"


def summary(correct: int, total: int, kind: str, achievements: list[str], promoted_to: int | None) -> str:
    label = {"quiz": "Quiz", "revision": "Revision", "tutoring": "Tutoring"}.get(kind, "Session")
    lines = [f"<b>{label} complete:</b> {correct} / {total}"]
    lines += [f"🏅 <b>{_e(ACHIEVEMENTS[c][0])}</b>: {_e(ACHIEVEMENTS[c][1])}" for c in achievements if c in ACHIEVEMENTS]
    if promoted_to:
        lines.append(f"🎉 Your steady results moved you up to <b>Level {promoted_to}</b>!")
    return "\n".join(lines)


def progress(p: dict, level: int | None, needed: int) -> str:
    acc = f"{p['accuracy']}%" if p["accuracy"] is not None else "-"
    lines = ["<b>Your progress</b>", f"Words learned: {p['learned']} (mastered: {p['mastered']})",
             f"Streak: {p['streak']} day(s) · best {p['longest']}", f"Quiz accuracy: {acc}"]
    if level:
        lines.append(f"Level {level}: {p['promotion_pct']}% of the way to a level-up check")
    if p["achievements"]:
        lines.append("Badges: " + ", ".join(_e(ACHIEVEMENTS[c][0]) for c in p["achievements"] if c in ACHIEVEMENTS))
    return "\n".join(lines)


def sentence_prompt(headword: str) -> str:
    return f"Write one sentence using <b>{_e(headword)}</b>. I'll score it and give feedback. (Send /sentence again to cancel.)"


def sentence_scores(headword: str, s: dict) -> str:
    return (f"<b>{_e(headword)}</b>: {s['overall']}/10\n"
            f"Meaning {s['meaning']} · Grammar {s['grammar']} · Context {s['context']}\n"
            f"Structure {s['structure']} · Naturalness {s['naturalness']}\n\n{_e(s['feedback'])}")


def explanation(headword: str, nuance: str, contrasts) -> str:
    lines = [f"<b>{_e(headword)}: deeper</b>", _e(nuance)]
    lines += [f"• vs <b>{_e(w)}</b>: {_e(d)}" for w, d in contrasts]
    return "\n".join(lines)


def reminder(due: int) -> str:
    return f"You have <b>{due}</b> word(s) ready for revision. A few minutes now keeps them in memory."


def daily_intro(n: int) -> str:
    return f"☀️ <b>Your {n} new word(s) for today</b>"
