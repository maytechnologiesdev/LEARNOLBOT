"""The /channel admin commands of the student bot. Pure: standard library only.

Admins are recognised by their Telegram ID (the cm admin list and SUPER_ADMIN_TELEGRAM_ID), the same way the rest of the
bot does it, so there is no second bot and no second token. This module only parses the text and words the reply; the
doing is in channel_admin.py, and the role checks and audit entries are in channel_store.py as for the dashboard.
"""
from __future__ import annotations

from dataclasses import dataclass

from app.core.messaging import escape_html

KINDS = ("word", "idiom", "sound")
SCOPES = ("all", "word", "idiom")


class CommandError(ValueError):
    """The admin typed something that cannot be understood. The message is shown to them as written."""


@dataclass(frozen=True)
class Parsed:
    action: str
    kind: str | None = None
    scope: str | None = None
    item_id: int | None = None
    text: str = ""


HELP = (
    "<b>Channel commands</b>\n\n"
    "<b>/channel</b>: today's state of the Word and Idiom of the Day\n"
    "<b>/channel queue</b> [word|idiom|sound]: items waiting, flagged first\n"
    "<b>/channel pause</b> [all|word|idiom|sound]: stop new posts\n"
    "<b>/channel resume</b> [all|word|idiom|sound]\n"
    "<b>/channel publish</b> word|idiom|sound [id]: post the next approved item now, or the one you name\n"
    "<b>/channel stop</b> word|idiom|sound: stop the remaining parts of today's post\n"
    "<b>/channel retry</b> word|idiom|sound: send the unsent parts of a failed post\n"
    "<b>/channel approve</b> word|idiom|sound id what you checked it against\n"
    "<b>/channel skip</b> word|idiom|sound id\n\n"
    "Everything is recorded in the audit log under your name."
)


def _kind(tok: str | None) -> str:
    if tok not in KINDS:
        raise CommandError("Say <b>word</b> or <b>idiom</b>.")
    return tok


def _id(tok: str | None) -> int:
    if not tok or not tok.isdigit():
        raise CommandError("Give the item's number, as shown by /channel queue.")
    return int(tok)


def parse(args: str | None) -> Parsed:
    toks = (args or "").split()
    if not toks or toks[0].lower() in ("status",):
        return Parsed("status")
    cmd, rest = toks[0].lower(), toks[1:]
    if cmd == "help":
        return Parsed("help")
    if cmd == "queue":
        return Parsed("queue", kind=_kind(rest[0].lower()) if rest else None)
    if cmd in ("pause", "resume"):
        scope = rest[0].lower() if rest else "all"
        if scope not in SCOPES:
            raise CommandError("Say <b>all</b>, <b>word</b> or <b>idiom</b>.")
        return Parsed(cmd, scope=scope)
    if cmd in ("stop", "retry"):
        return Parsed(cmd, kind=_kind(rest[0].lower() if rest else None))
    if cmd == "publish":
        kind = _kind(rest[0].lower() if rest else None)
        return Parsed("publish", kind=kind, item_id=_id(rest[1]) if len(rest) > 1 else None)
    if cmd == "skip":
        return Parsed("skip", kind=_kind(rest[0].lower() if rest else None), item_id=_id(rest[1] if len(rest) > 1 else None))
    if cmd == "approve":
        kind = _kind(rest[0].lower() if rest else None)
        item_id = _id(rest[1] if len(rest) > 1 else None)
        note = " ".join(rest[2:]).strip()
        if len(note) < 3:
            raise CommandError("Say what you checked it against, for example: <code>/channel approve word 12 Oxford dictionary</code>")
        return Parsed("approve", kind=kind, item_id=item_id, text=note)
    raise CommandError("I do not know that one. Send /channel help.")


def status_text(rows: list[dict]) -> str:
    """rows: one dict per activity with label, time, state, item, status, reasons, runway, flagged, unconfirmed."""
    out = ["<b>Channel</b>"]
    for r in rows:
        icon = {"ready": "\U0001F7E2", "at_risk": "\U0001F7E0", "blocked": "\U0001F534"}.get(r["status"], "\u26AA")
        out.append(f"\n{icon} <b>{escape_html(r['label'])}</b> \u00b7 {escape_html(r['state'])}")
        if r.get("time"):
            out.append(f"Next post: {escape_html(r['when'])} at {escape_html(r['time'])}")
        out.append(f"Item: {escape_html(r['item'] or 'none chosen')} \u00b7 {r['runway']} day(s) of approved content \u00b7 {r['flagged']} flagged")
        for why in r.get("reasons", [])[:3]:
            out.append(f"\u2022 {escape_html(why)}")
    if rows and rows[0].get("unconfirmed"):
        out.append(f"\n\u26A0\uFE0F {rows[0]['unconfirmed']} message(s) the bot lost track of: see the post page in the dashboard.")
    return "\n".join(out)


def queue_text(kind: str, flagged: list[tuple[int, str]], approved: list[tuple[int, str]]) -> str:
    def lines(items):
        return "\n".join(f"{i}. {escape_html(h)}" for i, h in items) or "none"
    return (f"<b>{kind.capitalize()} queue</b>\n\n<b>Flagged</b> (need an admin)\n{lines(flagged)}\n\n<b>Approved</b>\n{lines(approved)}")
