"""Admin message templates (HTML). Pure functions; every dynamic value is escaped."""
from __future__ import annotations

from app.core.messaging import escape_html as esc

HELP = (
    "<b>Vocabulary admin</b>\n\n"
    "/review: approve, edit, reject or archive pending words\n"
    "/generate <code>count level topic [type]</code>: e.g. <code>/generate 10 5 Science noun</code>\n"
    "Add preferences after a | : <code>/generate 10 5 Law | Latin-derived terms</code>\n"
    "/jobs: recent generation jobs\n"
    "/inventory: published words per level and topic, with warnings\n"
    "/publish <code>[level]</code>: publish every approved word\n"
    "/edit <code>field value</code>: edit the word on screen "
    "(fields: headword, level, topic, definition, example, synonyms, antonyms, related, ipa, etymology, "
    "usage_note, common_mistakes)\n"
    "Send a <b>.csv or .json</b> file with caption <code>/import</code> for bulk import.\n\n"
    "<b>Levels</b> (longest allowed word): 1 = 7 letters, 2 = 10, 3 = 13, 4 = 17, 5 = up to 31."
)
NOT_AUTHORISED = "You are not authorised to use this bot."
NOT_PERMITTED = "Your role does not include that action."
QUEUE_EMPTY = "The review queue is empty."


def word_card(w, pending_total: int | None = None) -> str:
    """`w` is a Word ORM object (duck-typed so tests can pass a stub)."""
    lines = [f"<b>{esc(w.headword)}</b>  <i>{esc(w.part_of_speech)}</i>  /{esc(w.pronunciation.ipa.strip('/')) if w.pronunciation else ''}/",
             f"Level {w.level}  |  {w.word_length} letters  |  {esc(w.category.name if w.category else 'no topic')}  |  {esc(w.status)}"]
    for i, s in enumerate(w.senses, 1):
        lines.append(f"\n{i}. {esc(s.definition)}")
        lines.extend(f"   • {esc(e.sentence)}" for e in s.examples)
    for label, items in (("Synonyms", w.synonyms), ("Antonyms", w.antonyms), ("Related", w.related)):
        if items:
            lines.append(f"{label}: {esc(', '.join(t.term for t in items))}")
    for label, text in (("Etymology", w.etymology), ("Usage", w.usage_note), ("Mistakes", w.common_mistakes)):
        if text:
            lines.append(f"{label}: {esc(text)}")
    if w.review_flags:
        lines.append("\n⚠️ <b>Check:</b> " + esc("; ".join(w.review_flags[:4])))
    if pending_total is not None:
        lines.append(f"\n{pending_total} pending in total")
    return "\n".join(lines)


def job_line(j) -> str:
    plan = ", ".join(f"{d['lo']}-{d['hi']}: {d['filled']}/{d['needed']}" for d in j.length_plan)
    return (f"<b>{esc(j.topic)}</b> L{j.level} x{j.count_requested}  [{esc(j.status)}]  "
            f"created {j.words_created}, rejected {j.words_rejected}\n   letters {esc(plan)}"
            + (f"\n   error: {esc(j.error[:120])}" if j.error else ""))


def inventory_text(inv: dict) -> str:
    lines = ["<b>Inventory</b> (published / pending / approved)"]
    for lvl in range(1, 6):
        c = inv["levels"][lvl]
        span = inv["lengths"].get(lvl)
        letters = f", {span[0]}-{span[1]} letters" if span else ""
        lines.append(f"Level {lvl}: {c['published']} / {c['pending_approval']} / {c['approved']}{letters}")
    if inv["warnings"]:
        lines.append("\n⚠️ <b>Warnings</b>")
        lines.extend("• " + esc(w) for w in inv["warnings"][:15])
    else:
        lines.append("\nNo stock warnings.")
    return "\n".join(lines)


def parse_generate_args(text: str) -> tuple[int, int, str, str | None, str] | None:
    """'/generate 10 5 Law and Order noun | extras' -> (10, 5, 'Law and Order', 'noun', 'extras') or None."""
    from app.vocabulary.draft import PARTS_OF_SPEECH
    body = text.partition(" ")[2].strip()
    body, _, extras = body.partition("|")
    parts = body.split()
    if len(parts) < 3 or not parts[0].isdigit() or not parts[1].isdigit():
        return None
    word_type = None
    if parts[-1].lower() in PARTS_OF_SPEECH and len(parts) > 3:
        word_type = parts.pop().lower()
    return int(parts[0]), int(parts[1]), " ".join(parts[2:]), word_type, extras.strip()
