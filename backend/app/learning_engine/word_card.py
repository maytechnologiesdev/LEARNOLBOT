"""Word-card rendering (spec N4 item 3): four pages - Core, Examples, Deeper, Usage. Pure, stdlib only.

Level depth is templated in v1: Levels 1-2 get short, simple text; Levels 3+ get richer text. Output is Telegram HTML
(everything escaped here), and every page stays far below the 4096-character limit.
"""
from __future__ import annotations

import html
from dataclasses import dataclass

PAGES = ("core", "examples", "deeper", "usage")
PAGE_LABELS = {"core": "Core", "examples": "Examples", "deeper": "Deeper", "usage": "Usage"}
SIMPLE_MAX_LEVEL = 2


@dataclass(frozen=True)
class CardWord:
    headword: str
    pos: str
    level: int
    definitions: tuple[str, ...]
    examples: tuple[str, ...] = ()
    synonyms: tuple[str, ...] = ()
    antonyms: tuple[str, ...] = ()
    related: tuple[str, ...] = ()
    ipa: str = ""
    syllables: str = ""
    etymology: str = ""
    common_mistakes: str = ""
    usage_note: str = ""
    topic: str = ""


def _e(text: str) -> str:
    return html.escape(text or "", quote=False)


def _join(items, limit: int) -> str:
    return ", ".join(_e(i) for i in list(items)[:limit])


def render_page(w: CardWord, page: str) -> str:
    simple = w.level <= SIMPLE_MAX_LEVEL
    if page not in PAGES:
        page = "core"
    head = f"<b>{_e(w.headword)}</b> <i>({_e(w.pos)})</i>"
    if page == "core":
        lines = [head]
        if w.ipa:
            lines.append(f"🔊 {_e(w.ipa)}" + (f"  ·  {_e(w.syllables)}" if w.syllables and not simple else ""))
        defs = w.definitions[:1] if simple else w.definitions[:3]
        lines += [f"{i}. {_e(d)}" if len(defs) > 1 else _e(d) for i, d in enumerate(defs, 1)]
        if w.examples:
            lines.append(f"\n💬 <i>{_e(w.examples[0])}</i>")
        return "\n".join(lines)
    if page == "examples":
        shown = w.examples[:2] if simple else w.examples[:5]
        body = "\n".join(f"• <i>{_e(s)}</i>" for s in shown) or "No more examples yet."
        return f"{head}\n\n<b>Examples</b>\n{body}"
    if page == "deeper":
        parts = [head, "\n<b>Deeper</b>"]
        if w.synonyms:
            parts.append(f"Similar: {_join(w.synonyms, 3 if simple else 6)}")
        if w.antonyms:
            parts.append(f"Opposite: {_join(w.antonyms, 3 if simple else 6)}")
        if not simple and w.related:
            parts.append(f"Related: {_join(w.related, 6)}")
        if not simple and w.etymology:
            parts.append(f"Origin: {_e(w.etymology)}")
        if len(parts) == 2:
            parts.append("Nothing more to add for this word yet.")
        return "\n".join(parts)
    parts = [head, "\n<b>Usage</b>"]
    if w.usage_note:
        parts.append(_e(w.usage_note))
    if w.common_mistakes:
        parts.append(f"⚠️ Common mistake: {_e(w.common_mistakes)}")
    if len(parts) == 2:
        parts.append("Use it in a sentence of your own to remember it.")
    return "\n".join(parts)


def page_keyboard_spec(current: str) -> list[tuple[str, str]]:
    """(label, page) pairs; the current page is marked."""
    return [(("• " if p == current else "") + PAGE_LABELS[p], p) for p in PAGES]
