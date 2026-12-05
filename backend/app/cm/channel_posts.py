"""Staged posts for the channel. Pure: standard library only.

A Word of the Day is six PARTS, an Idiom of the Day five (build document, Phase 1). A part is one Telegram message, or
several when its text is longer than Telegram allows: those PIECES are cut at paragraph boundaries and go out one after
another inside the same step. The gap setting (default 2 minutes) separates PARTS, never the pieces of one part.

Text is Telegram HTML. Every value that comes from the content is escaped; the only tags are <b> and <i>, always opened
and closed on the same line, so a cut at a line break can never leave a tag open.
"""
from __future__ import annotations

import re
import re
from dataclasses import dataclass, field

from app.cm import channel_content as cc
from app.core.messaging import TELEGRAM_MAX_MESSAGE, escape_html

CAPTION_MAX = 1024                       # Telegram's limit for a caption on an audio message
WORD_PARTS, IDIOM_PARTS = 6, 5
TITLES = {
    "word": ("Word and pronunciation", "Definition and simple English", "Usage and common mistakes",
             "Related words and word forms", "Examples", "Quick poll"),
    "idiom": ("Idiom and meaning", "Simple explanation and context", "Examples", "Mistakes and similar idioms",
              "When not to use it"),
    "sound": ("Sound and pronunciation", "How the sound is made", "Words with the sound", "Telling it apart",
              "Common errors and practice", "Quick poll"),                      # Phase 6 (sound_posts.py builds them)
}


@dataclass(frozen=True)
class PartPlan:
    part_no: int                         # 1-based, the staged part
    piece_no: int                        # 1-based, further pieces only when the text is too long
    kind: str                            # 'text' | 'audio' | 'poll'
    text: str                            # Telegram HTML (the caption for 'audio', the question for 'poll')
    delay_seconds: int                   # wait before this message; the gap for piece 1 of parts 2.., else 0
    payload: dict = field(default_factory=dict)


def _b(s: str) -> str:
    return f"<b>{escape_html(s)}</b>"


def _i(s: str) -> str:
    return f"<i>{escape_html(s)}</i>"


def _bullets(items: list[str], mark: str = "\u2022") -> str:
    return "\n".join(f"{mark} {escape_html(i)}" for i in items)


def _term_bullets(items: list[str]) -> str:
    """'elegant: graceful' -> '\u2022 <b>elegant:</b> graceful' (the word before the first colon in bold)."""
    out = []
    for i in items:
        head, sep, tail = i.partition(":")
        out.append(f"\u2022 {_b(head + ':')} {escape_html(tail.strip())}" if sep and tail.strip() else f"\u2022 {escape_html(i)}")
    return "\n".join(out)


def norm_ok(form: str) -> bool:
    """A word form worth highlighting (not 'not used', 'none', 'invariable')."""
    return form.strip().lower() not in ("not used", "none", "invariable", "n/a", "-", "\u2013")


def _tok(w: str) -> str:
    if len(w) >= 7:
        return re.escape(w[:-2]) + r"[a-z\u00e0-\u024f]*"
    if len(w) >= 4:
        return re.escape(w[:-1]) + r"[a-z\u00e0-\u024f]*"
    return re.escape(w) + r"(?:e?s|e?d|ing)?"


def emphasise(text: str, targets: list[str]) -> str:
    """Escaped Telegram HTML of `text` with the target word, its forms or the idiom in bold, so the eye finds it in the
    example. A multi-word target is matched as a whole phrase. Nothing is bold if nothing matches."""
    esc = escape_html(text)
    pats = []
    for t in sorted({x.strip() for x in targets if x and x.strip()}, key=len, reverse=True):
        words = re.findall(r"[A-Za-z\u00c0-\u024f]+", t)
        if words:
            pats.append(r"\b" + r"\s+".join(_tok(w) for w in words) + r"\b")
    if not pats:
        return esc
    return re.sub("(?:" + "|".join(pats) + ")", lambda m: f"<b>{m.group(0)}</b>", esc, flags=re.I)


def _examples(items: list[str], targets: list[str]) -> str:
    return "\n".join(f"{n}. <i>{emphasise(i, targets)}</i>" for n, i in enumerate(items, 1))


def _para(label: str, body: str) -> str:
    return f"{_b(label)}\n{body}"


# ------------------------------------------------------------------ splitting
def pack(header: str, paragraphs: list[str], limit: int = TELEGRAM_MAX_MESSAGE) -> list[str]:
    """Join paragraphs under a header into messages no longer than `limit`, cutting only between paragraphs; a
    paragraph that is itself too long is cut between its lines. Pieces after the first say '(continued)'."""
    head2 = header + " (continued)"
    pieces: list[list[str]] = [[]]

    def size(parts: list[str], h: str) -> int:
        return len("\n\n".join([h] + parts))

    units: list[str] = []
    for p in paragraphs:
        if not p.strip():
            continue
        if size([p], head2) <= limit:
            units.append(p)
            continue
        line_group: list[str] = []
        for line in p.split("\n"):
            if size(line_group + [line], head2) > limit - 2 and line_group:
                units.append("\n".join(line_group))
                line_group = []
            if size([line], head2) > limit:
                raise ValueError("a single line is longer than a Telegram message")
            line_group.append(line)
        if line_group:
            units.append("\n".join(line_group))
    for u in units:
        h = header if len(pieces) == 1 else head2
        if pieces[-1] and size(pieces[-1] + [u], h) > limit:
            pieces.append([u])
        else:
            pieces[-1].append(u)
    return ["\n\n".join([header if i == 0 else head2] + body) for i, body in enumerate(pieces)]


def _emit(part_no: int, header: str, paragraphs: list[str], gap: int) -> list[PartPlan]:
    texts = pack(header, paragraphs)
    return [PartPlan(part_no, i, "text", t, gap if (i == 1 and part_no > 1) else 0) for i, t in enumerate(texts, 1)]


# ------------------------------------------------------------------ the word
def build_word_parts(w: dict, gap_seconds: int, audio: str | None = None) -> list[PartPlan]:
    """The six parts of a Word of the Day. `audio` is a Telegram file ID or an https URL, or None."""
    w = cc.clean_word(w)
    word = w["word"]
    n = WORD_PARTS

    def head(i: int) -> str:
        return f"\U0001F4D8 {_b('Word of the Day')} \u00b7 {escape_html(word)} \u00b7 {i}/{n}"

    parts: list[PartPlan] = []
    # 1. word, spelling, pronunciation, IPA, part of speech, audio
    p1 = [f"{_b(word)}\n\U0001F524 {_b('Spelling:')} {escape_html(w['spelling'])}\n\U0001F5E3 {_b('Pronunciation (British):')} {_i(w['ipa'])}"
          f"\n\U0001F4DA {_b('Part of speech:')} {escape_html(w['part_of_speech'])}"]
    if audio:
        p1[0] += f"\n\U0001F50A {_i('Listen to the audio pronunciation.')}"
    text1 = "\n\n".join([head(1)] + p1)
    if audio and len(text1) <= CAPTION_MAX:
        parts.append(PartPlan(1, 1, "audio", text1, 0, {"audio": audio}))
    else:
        parts.append(PartPlan(1, 1, "text", text1, 0))
        if audio:
            parts.append(PartPlan(1, 2, "audio", "", 0, {"audio": audio}))
    # 2. definition, simple English, other meanings
    p2 = [_para("Definition", escape_html(w["definition"])), _para("In simple English", escape_html(w["simple_definition"]))]
    if w["extra_meanings"]:
        p2.append(_para("Other meanings", _bullets(w["extra_meanings"])))
    parts += _emit(2, head(2), p2, gap_seconds)
    # 3. usage, formal or informal, common mistakes
    p3 = [_para("How it is used", escape_html(w["usage_context"]))]
    if w["formal_informal_notes"]:
        p3.append(_para("Formal or informal?", escape_html(w["formal_informal_notes"])))
    p3.append(_para("Common mistakes", _bullets(w["common_mistakes"], "\u26A0\uFE0F")))
    parts += _emit(3, head(3), p3, gap_seconds)
    # 4. synonyms, antonyms, related and confusable words, grammar forms
    p4 = []
    for label, key in (("Synonyms", "synonyms"), ("Antonyms", "antonyms"), ("Related words", "related_words")):
        if w[key]:
            p4.append(f"{_b(label + ':')} {escape_html(', '.join(w[key]))}")
    if w["confusable_words"]:
        p4.append(_para("Often confused with", _term_bullets(w["confusable_words"])))
    p4.append(_para("Word forms", "\n".join(f"{_b(k + ':')} {escape_html(v)}" for k, v in w["grammar_forms"].items())))
    parts += _emit(4, head(4), p4, gap_seconds)
    # 5. examples
    targets = [word] + [v for v in w["grammar_forms"].values() if norm_ok(v)]
    parts += _emit(5, head(5), [_para("Examples", _examples(w["examples"], targets))], gap_seconds)
    # 6. quick poll (a quiz poll: channels cannot have non-anonymous polls, so answers are anonymous)
    poll = w["quick_poll"]
    parts.append(PartPlan(6, 1, "poll", poll["question"], gap_seconds,
                          {"question": poll["question"], "options": poll["options"],
                           "correct_option_id": poll["correct_index"], "explanation": poll["explanation"]}))
    return parts


# ------------------------------------------------------------------ the idiom
def build_idiom_parts(d: dict, gap_seconds: int) -> list[PartPlan]:
    d = cc.clean_idiom(d)
    n = IDIOM_PARTS

    def head(i: int) -> str:
        return f"\U0001F4AC {_b('Idiom of the Day')} \u00b7 {escape_html(d['idiom'])} \u00b7 {i}/{n}"

    parts: list[PartPlan] = []
    parts += _emit(1, head(1), [f"\u201c{_b(d['idiom'])}\u201d", _para("Meaning", escape_html(d["meaning"]))], gap_seconds)
    p2 = [_para("In simple English", escape_html(d["simple_explanation"])), _para("Context", escape_html(d["context"])),
          _para("Situations", _bullets(d["situations"])), f"{_b('Register:')} {escape_html(d['register'])}"]
    parts += _emit(2, head(2), p2, gap_seconds)
    parts += _emit(3, head(3), [_para("Examples", _examples(d["examples"], [cc.norm_key(d["idiom"], "idiom")]))], gap_seconds)
    p4 = [_para("Common mistakes", _bullets(d["common_mistakes"], "\u26A0\uFE0F"))]
    if d["similar_idioms"]:
        p4.append(_para("Similar idioms", "\n".join(f"\u2022 {_i(i)}" for i in d["similar_idioms"])))
    parts += _emit(4, head(4), p4, gap_seconds)
    parts += _emit(5, head(5), [_para("When not to use it", escape_html(d["when_not_to_use"]))], gap_seconds)
    return parts


def build_parts(kind: str, content: dict, gap_seconds: int, audio: str | None = None) -> list[PartPlan]:
    if kind == "word":
        return build_word_parts(content, gap_seconds, audio)
    if kind == "idiom":
        return build_idiom_parts(content, gap_seconds)
    if kind == "sound":                                                       # Phase 6
        from app.cm import sound_posts
        from app.cm.constants import GROUP_USERNAME
        return sound_posts.build_sound_parts(content, gap_seconds, invite=f"@{GROUP_USERNAME}")
    raise ValueError(f"unknown content kind {kind!r}")


def parts_total(plan: list[PartPlan]) -> int:
    return max((p.part_no for p in plan), default=0)


def total_duration_seconds(plan: list[PartPlan]) -> int:
    return sum(p.delay_seconds for p in plan)


def planned_offsets(plan: list[PartPlan]) -> dict[int, int]:
    """part_no -> seconds after the start of the post at which that part is due."""
    out: dict[int, int] = {}
    t = 0
    for p in plan:
        t += p.delay_seconds
        out.setdefault(p.part_no, t)
    return out


def title_of(kind: str, part_no: int) -> str:
    return TITLES[kind][part_no - 1]


# ------------------------------------------------------------------ preview
_TAG = re.compile(r"</?(?:b|i)>")


def safe_preview_html(text: str) -> str:
    """Telegram HTML -> HTML that is safe to show in the dashboard: our own <b>/<i> tags stay, anything else is
    escaped, newlines become <br>. Content values were escaped when the text was built."""
    out, pos = [], 0
    for m in _TAG.finditer(text):
        out.append(text[pos:m.start()].replace("<", "&lt;").replace(">", "&gt;"))
        out.append(m.group(0))
        pos = m.end()
    out.append(text[pos:].replace("<", "&lt;").replace(">", "&gt;"))
    return "".join(out).replace("\n", "<br>")
