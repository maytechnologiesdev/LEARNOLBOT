"""Staged channel post of a Sound of the Day. Pure: standard library only.

Six parts, like the Word of the Day, gap between parts from the same setting (default 2 minutes):
  1. The sound, its IPA, its kind, its audio
  2. How the sound is made
  3. Words with the sound, with their audio
  4. Telling it apart from sounds it is mixed up with
  5. Common errors, and practice to try (with the invitation to the lesson in the group)
  6. Quick poll (the first assessment question)

It reuses Phase 1's text helpers, so the same rules hold: Telegram HTML with only <b> and <i>, every value escaped, a part longer than
Telegram allows is cut at paragraph boundaries into pieces, and the audio of a part is sent as its own messages after the text.
"""
from __future__ import annotations

from app.cm import channel_posts as cp
from app.cm import session_rules as R
from app.cm import sound_content as sc
from app.core.messaging import escape_html

SOUND_PARTS = 6
TITLE = ("Sound and pronunciation", "How the sound is made", "Words with the sound", "Telling it apart", "Common errors and practice", "Quick poll")


def _head(c: dict, i: int) -> str:
    return f"\U0001F50A {cp._b('Sound of the Day')} \u00b7 {escape_html(c['name'])} {escape_html(sc.ipa_slashes(c['ipa']))} \u00b7 {i}/{SOUND_PARTS}"


def _audio_pieces(part_no: int, first_piece: int, items: list[tuple[str, str]]) -> list[cp.PartPlan]:
    return [cp.PartPlan(part_no, first_piece + n, "audio", cp._b(label)[:cp.CAPTION_MAX], 0, {"audio": file}) for n, (label, file) in enumerate(items)]


def build_sound_parts(content: dict, gap_seconds: int, invite: str | None = None) -> list[cp.PartPlan]:
    c = sc.clean_sound(content)
    ipa = sc.ipa_slashes(c["ipa"])
    parts: list[cp.PartPlan] = []
    # 1. the sound itself
    kind = c["kind"] + (f", {c['voicing']}" if c["voicing"] else "")
    body = (f"{cp._b(c['name'])}\n\U0001F5E3 {cp._b('Sound (British English):')} {cp._i(ipa)}\n\U0001F4DA {cp._b('Kind:')} {escape_html(kind)}")
    audio = sc.main_audio(c)
    if audio:
        body += f"\n\U0001F50A {cp._i('Listen to the sound.')}"
    text1 = "\n\n".join([_head(c, 1), body])
    if audio and len(text1) <= cp.CAPTION_MAX:
        parts.append(cp.PartPlan(1, 1, "audio", text1, 0, {"audio": audio}))
    else:
        parts.append(cp.PartPlan(1, 1, "text", text1, 0))
        if audio:
            parts.append(cp.PartPlan(1, 2, "audio", "", 0, {"audio": audio}))
    # 2. how it is made
    p2 = [cp._para("How it is made", escape_html(c["production"]))]
    for label, key in (("Tongue", "tongue"), ("Lips", "lips"), ("Teeth", "teeth"), ("Airflow", "airflow")):
        if c[key]:
            p2.append(f"{cp._b(label + ':')} {escape_html(c[key])}")
    parts += cp._emit(2, _head(c, 2), p2, gap_seconds)
    # 3. words, then their audio
    p3 = []
    for pos in sc.POSITIONS:
        ws = c["example_words_by_position"][pos][:sc.MAX_EXAMPLE_WORDS_PER_POSITION]
        if ws:
            p3.append(cp._para(sc.POSITION_LABELS[pos].capitalize(), "\n".join(f"\u2022 {escape_html(w)}" for w in ws)))
    texts3 = cp._emit(3, _head(c, 3), p3, gap_seconds)
    parts += texts3
    parts += _audio_pieces(3, len(texts3) + 1, sc.word_audio(c))
    # 4. telling it apart
    p4 = []
    if c["differences"]:
        p4.append(cp._para("What is the difference?", escape_html(c["differences"])))
    if c["confusable_sounds"]:
        p4.append(cp._para("Easy to mix up with", "\n".join(f"\u2022 {escape_html(x)}" for x in c["confusable_sounds"])))
    if not p4:
        p4.append(cp._para("Listening tip", "Say the sound slowly, then in a word, and listen to how the air moves."))
    parts += cp._emit(4, _head(c, 4), p4, gap_seconds)
    # 5. common errors and practice
    p5 = []
    if c["common_errors"]:
        p5.append(cp._para("Common errors", cp._bullets(c["common_errors"], "\u26A0\uFE0F")))
    tasks = [f"{ex.get('title', '').strip()}: {ex.get('instructions', '').strip()}".strip(": ") for ex in c["exercises"] if ex.get("instructions") or ex.get("title")]
    if tasks:
        p5.append(cp._para("Practise", "\n".join(f"{n}. {escape_html(t)}" for n, t in enumerate(tasks[:5], 1))))
    if invite:
        p5.append(f"\U0001F4AC {cp._b('Practise it together')}\nThe interactive lesson on this sound is in the group {escape_html(invite)}.")
    if not p5:
        p5.append(cp._para("Practise", "Say the sound ten times, then say each example word slowly."))
    parts += cp._emit(5, _head(c, 5), p5, gap_seconds)
    # 6. quick poll: the first assessment question (a quiz poll; a channel's polls are anonymous)
    q = R.validate_question(c["assessment_questions"][0], "The quick poll")
    options = R.shuffle_options(q["options"], q["correct"], q["type"], f"sound:{c['ipa']}")
    parts.append(cp.PartPlan(6, 1, "poll", q["text"], gap_seconds,
                             {"question": q["text"], "options": options, "correct_option_id": options.index(q["correct"]), "explanation": q["explanation"]}))
    return parts
