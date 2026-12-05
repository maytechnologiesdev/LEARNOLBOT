"""Phase 4 mistake analysis. Pure: standard library only.

The build document asks the bot to look at the messages Telegram delivers to it, sort the mistakes into seven categories, keep them
WITHOUT learner names, show them only as anonymised examples, and give each learner private feedback if they have started the bot.

How this module does that
  - It is rule-based and runs inside the webhook call, on one message, with nothing kept afterwards. No message text, no learner ID and no
    name is ever stored by this module's callers: only (category, anonymised example, count) reaches the database, and the private
    correction is sent straight away and not recorded.
  - A rule fires only on a pattern that is wrong in (almost) every context. A rule that would sometimes flag correct English ("he go" after
    "does") has a guard. Fewer, surer corrections are better than many doubtful ones: a learner who is "corrected" wrongly stops trusting the bot.
  - It reports a short fragment (the matched words, two to five of them) and its correction, never the whole sentence, so a name or a detail
    elsewhere in the sentence cannot leak into an example. The fragment is anonymised again before storage (see `anonymise`).

The categories are the document's: grammar, word usage, spelling, sentence construction, confused words, tense errors, and observable
pronunciation confusion (a spelling that follows a sound: "tink" for "think").

What it cannot do: it cannot judge style, meaning or anything that needs understanding a sentence. A model could, later, behind the same
`analyse()` signature. See docs/CM_PHASE4_NOTES.md.
"""
from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass

GRAMMAR, WORD_USAGE, SPELLING, CONSTRUCTION, CONFUSED, TENSE, PRONUNCIATION = (
    "grammar", "word usage", "spelling", "sentence construction", "confused words", "tense errors", "pronunciation")
CATEGORIES = (GRAMMAR, WORD_USAGE, SPELLING, CONSTRUCTION, CONFUSED, TENSE, PRONUNCIATION)

MAX_PER_MESSAGE = 3          # one long message must not flood the log or the learner
MIN_WORDS = 3                # a one-word reply is not analysed
MAX_CHARS = 1000


@dataclass(frozen=True)
class Mistake:
    category: str
    wrong: str               # the words as the learner wrote them (a fragment, not the sentence)
    right: str
    rule: str                # one plain sentence saying why

    def example(self) -> str:
        """The form that is stored and shown to the group: lower case, anonymised by the caller."""
        return f"{_tidy(self.wrong)} \u2192 {_tidy(self.right)}"


def _tidy(s: str) -> str:
    return re.sub(r"\bi\b", "I", " ".join(s.lower().split()))


# ------------------------------------------------------------------ small tables
_THIRD = {"have": "has", "go": "goes", "do": "does", "like": "likes", "want": "wants", "need": "needs", "know": "knows", "think": "thinks",
          "live": "lives", "work": "works", "speak": "speaks", "eat": "eats", "play": "plays", "make": "makes", "take": "takes", "come": "comes"}
_BASE = {v: k for k, v in _THIRD.items()} | {"says": "say", "sees": "see", "gets": "get"}
_PAST_TO_BASE = {"went": "go", "saw": "see", "ate": "eat", "came": "come", "took": "take", "gave": "give", "made": "make", "knew": "know", "got": "get",
                 "had": "have", "did": "do", "said": "say", "told": "tell", "wrote": "write", "ran": "run", "bought": "buy", "brought": "bring",
                 "found": "find", "left": "leave", "felt": "feel", "heard": "hear", "thought": "think"}
_BASE_TO_PAST = {"go": "went", "come": "came", "eat": "ate", "see": "saw", "have": "had", "buy": "bought", "take": "took", "make": "made", "do": "did",
                 "get": "got", "meet": "met", "write": "wrote"}
_ING = {"go": "going", "come": "coming", "eat": "eating", "work": "working", "study": "studying", "read": "reading", "write": "writing",
        "play": "playing", "learn": "learning", "do": "doing", "take": "taking", "make": "making", "see": "seeing", "watch": "watching",
        "run": "running", "swim": "swimming"}
_IRREGULAR_PLURAL = {"childs": "children", "mans": "men", "womans": "women", "foots": "feet", "tooths": "teeth", "mouses": "mice"}
_UNCOUNTABLE = {"informations": "information", "advices": "advice", "furnitures": "furniture", "equipments": "equipment", "homeworks": "homework",
                "luggages": "luggage", "knowledges": "knowledge"}
_NOT_AFTER = {"does", "did", "do", "can", "could", "will", "would", "shall", "should", "may", "might", "must", "to", "let", "make", "help",
              "that", "if", "whether", "not", "and"}        # "does he go?", "to go", "let him go": the bare verb is right here

_MISSPELLED = {
    "recieve": "receive", "definately": "definitely", "definate": "definite", "seperate": "separate", "occured": "occurred", "untill": "until",
    "wich": "which", "becuase": "because", "beacuse": "because", "tommorow": "tomorrow", "tomorow": "tomorrow", "goverment": "government",
    "enviroment": "environment", "neccessary": "necessary", "necessery": "necessary", "adress": "address", "begining": "beginning",
    "beleive": "believe", "freind": "friend", "wierd": "weird", "thier": "their", "alot": "a lot", "embarass": "embarrass", "calender": "calendar",
    "grammer": "grammar", "langauge": "language", "diffrent": "different", "intresting": "interesting", "importent": "important",
    "sucess": "success", "sucessful": "successful", "truely": "truly", "writting": "writing", "comming": "coming", "accomodation": "accommodation",
    "refered": "referred", "occassion": "occasion", "completly": "completely", "finaly": "finally", "realy": "really", "peice": "piece",
    "bussiness": "business", "buisness": "business", "wensday": "Wednesday", "febuary": "February", "persue": "pursue", "knowlege": "knowledge",
}
_AMERICAN = {"color": "colour", "colors": "colours", "colorful": "colourful", "favorite": "favourite", "favorites": "favourites",
             "center": "centre", "centers": "centres", "neighbor": "neighbour", "neighbors": "neighbours", "behavior": "behaviour",
             "honor": "honour", "flavor": "flavour", "humor": "humour", "theater": "theatre", "defense": "defence", "traveling": "travelling",
             "traveled": "travelled", "gray": "grey", "jewelry": "jewellery", "mom": "mum"}
_TH_SOUND = {"tink": "think", "tinks": "thinks", "tinking": "thinking", "fink": "think", "dat": "that", "dese": "these", "tousand": "thousand",
             "tirty": "thirty", "sree": "three"}
_NOUNS = r"car|house|friends?|books?|names?|parents|teacher|home|family|country|phone|school|work|money|job|mother|father|brother|sister"


# ------------------------------------------------------------------ rules
@dataclass(frozen=True)
class _Rule:
    category: str
    rx: re.Pattern
    fix: Callable[[re.Match], str | None]       # the corrected words, or None to skip this match
    rule: str


def _r(category: str, pattern: str, fix, rule: str, flags: int = re.I) -> _Rule:
    return _Rule(category, re.compile(pattern, flags), fix if callable(fix) else (lambda m, t=fix: m.expand(t)), rule)


def _prev_word(text: str, start: int) -> str:
    m = re.search(r"([A-Za-z']+)\W*$", text[:start])
    return m.group(1).lower() if m else ""


def _HAVE_BEEN(subject: str) -> str:
    return "I have been" if subject.lower() in ("i am", "i'm") else ("we have been" if subject.lower() in ("we are", "we're") else "they have been")


def _agree(m: re.Match) -> str | None:
    verb = m.group(2).lower()
    return f"{m.group(1)} {_THIRD[verb]}"


_RULES: list[_Rule] = [
    # ---- grammar
    _r(GRAMMAR, r"\b(he|she|it) don't\b", r"\1 doesn't", "With he, she and it we say doesn't."),
    _r(GRAMMAR, r"\b(i|you|we|they) doesn't\b", r"\1 don't", "With I, you, we and they we say don't."),
    _r(GRAMMAR, r"\b(he|she|it) (have|go|do|like|want|need|know|think|live|work|speak|eat|play|make|take|come)\b", _agree,
       "With he, she and it the verb takes -s (has, goes, does, likes)."),
    _r(GRAMMAR, r"\bI am agree\b", "I agree", "Agree is a verb on its own: say I agree, not I am agree."),
    _r(GRAMMAR, r"\bmore (better|bigger|easier|faster|happier|cheaper|smaller|taller|older)\b", r"\1", "Do not use more with a word that already ends in -er."),
    _r(GRAMMAR, r"\b(can|could|will|would|should|must|may|might|shall) (goes|speaks|eats|likes|wants|needs|knows|thinks|lives|works|plays|makes|takes|comes|has|does|says|sees|gets)\b",
       lambda m: f"{m.group(1)} {_BASE.get(m.group(2).lower(), m.group(2).lower().rstrip('s'))}", "After can, will, should and similar words, use the base verb with no -s."),
    _r(GRAMMAR, r"\b(childs|mans|womans|foots|tooths|mouses)\b", lambda m: _IRREGULAR_PLURAL[m.group(1).lower()], "This noun has an irregular plural."),
    _r(GRAMMAR, r"\ba (hour|honest|honour|heir|umbrella|apple|egg|orange|idea|answer|example|animal|important|interesting|old|open|easy|english)\b", r"an \1",
       "Use an before a vowel sound (an hour, an apple) and a before a consonant sound."),
    _r(GRAMMAR, r"\ban (university|uniform|union|unit|user|useful|european|one|once|usual|unique)\b", r"a \1",
       "Use a before a consonant sound: university and one begin with the sound /j/ and /w/."),
    _r(GRAMMAR, r"\b(don't|doesn't|didn't|can't|won't|haven't|hasn't) (have|got|know|see|want|need|do|say) (no|nothing|nobody|nowhere)\b",
       lambda m: f"{m.group(1)} {m.group(2)} " + {"no": "any", "nothing": "anything", "nobody": "anybody", "nowhere": "anywhere"}[m.group(3).lower()],
       "English does not use two negatives together. Use any, anything, anybody or anywhere after a negative."),
    # ---- word usage
    _r(WORD_USAGE, r"\bmany (water|money|rice|information|advice|furniture|homework|luggage|traffic|news)\b", r"much \1", "Use much with a word you cannot count."),
    _r(WORD_USAGE, r"\b(informations|advices|furnitures|equipments|homeworks|luggages|knowledges)\b", lambda m: _UNCOUNTABLE[m.group(1).lower()],
       "This word cannot be counted, so it has no plural."),
    _r(WORD_USAGE, r"\bdiscuss about\b", "discuss", "Discuss is followed directly by what you discuss."),
    _r(WORD_USAGE, r"\bexplain me\b", "explain to me", "Say explain to me, not explain me."),
    _r(WORD_USAGE, r"\bmarried with\b", "married to", "We are married to someone."),
    _r(WORD_USAGE, r"\bdepend of\b", "depend on", "Depend goes with on."),
    _r(WORD_USAGE, r"\bcomprises of\b", "comprises", "Comprise is followed directly by what it includes."),
    _r(WORD_USAGE, r"\bI have (\d{1,2}) years\b", r"I am \1 years old", "In English we say how old we are with be: I am 20 years old."),
    # ---- tense errors
    _r(TENSE, r"\b(didn't|did not) (" + "|".join(_PAST_TO_BASE) + r")\b", lambda m: f"{m.group(1)} {_PAST_TO_BASE[m.group(2).lower()]}",
       "After didn't, use the base verb: I didn't go, not I didn't went."),
    _r(TENSE, r"\bdid (he|she|it|i|you|we|they) (" + "|".join(_PAST_TO_BASE) + r")\b", lambda m: f"did {m.group(1)} {_PAST_TO_BASE[m.group(2).lower()]}",
       "After did, use the base verb: Did she go, not Did she went."),
    _r(TENSE, r"\b(yesterday|last (?:night|week|month|year)),? (i|we|they|he|she) (go|come|eat|see|have|buy|take|make|do|get|meet|write)\b",
       lambda m: f"{m.group(1)} {m.group(2)} {_BASE_TO_PAST[m.group(3).lower()]}", "Yesterday and last week need the past tense."),
    _r(TENSE, r"\b(i am|he is|she is|it is|we are|you are|they are|i'm|he's|she's|we're|you're|they're) (go|come|eat|work|study|read|write|play|learn|do|take|make|see|watch|run|swim)\b",
       lambda m: f"{m.group(1)} {_ING[m.group(2).lower()]}", "After am, is and are, an action in progress needs -ing."),
    _r(TENSE, r"\b(i am|i'm|we are|we're|they are|they're) (here|living|working|studying|staying) since\b", lambda m: f"{_HAVE_BEEN(m.group(1))} {m.group(2)} since",
       "With since, use the present perfect: I have been here since Monday."),
    # ---- confused words
    _r(CONFUSED, r"\byour (a|an|the|not|welcome)\b", r"you're \1", "You're means you are. Your shows that something belongs to you."),
    _r(CONFUSED, r"\byou're (name|book|car|phone|friend|house|mother|father|teacher|school|work|job|family|own)\b", r"your \1", "Your shows that something belongs to you."),
    _r(CONFUSED, r"\bit's (own|name|colour|color|shape|size|purpose|meaning|use|value|place)\b", r"its \1", "Its (no apostrophe) shows that something belongs to it."),
    _r(CONFUSED, r"\bits (a|an|the|been|not|going|time|my|very|so|really|too|only|just|all|okay|ok|fine|raining)\b", r"it's \1", "It's means it is or it has."),
    _r(CONFUSED, r"\bthere (own|" + _NOUNS + r")\b", r"their \1", "Their shows that something belongs to them. There points to a place."),
    _r(CONFUSED, r"\btheir (is|are|was|were)\b", r"there \1", "There is and there are describe what exists. Their shows that something belongs to them."),
    _r(CONFUSED, r"\bthey're (own|" + _NOUNS + r")\b", r"their \1", "They're means they are. Their shows that something belongs to them."),
    _r(CONFUSED, r"\btheir (going|coming|not|here)\b", r"they're \1", "They're means they are."),
    _r(CONFUSED, r"\b(more|less|better|worse|bigger|smaller|older|younger|faster|slower|taller|higher|lower|rather|other|easier|harder|cheaper|larger|greater) then\b",
       r"\1 than", "Use than to compare, and then for time."),
    _r(CONFUSED, r"\b(would|could|should|must|might) of\b", r"\1 have", "Say would have, could have and should have. Of is only how have sounds when we speak quickly."),
    _r(CONFUSED, r"\b(will|would|might|may|could|can|to|don't|doesn't|didn't|not|never) loose (my|your|his|her|the|our|their|a|it|weight|time|money|control|hope|all|everything|face)\b",
       r"\1 lose \2", "Lose (one o) means to no longer have something. Loose means not tight."),
    _r(CONFUSED, r"\b(i|you|we|they|to) advice (you|him|her|them|me|us)\b", r"\1 advise \2", "Advise (with s) is the verb. Advice (with c) is the noun."),
    _r(CONFUSED, r"\b(an|some|good|your|my|any) advise\b", r"\1 advice", "Advice (with c) is the noun. Advise (with s) is the verb."),
    _r(CONFUSED, r"\bwho's (car|book|phone|house|idea|turn|fault|bag)\b", r"whose \1", "Whose shows who owns something. Who's means who is."),
    _r(CONFUSED, r"\bsay me\b", "tell me", "We tell someone something. We say something to someone."),
    _r(CONFUSED, r"\bsaid me\b", "told me", "We told someone something. We said something to someone."),
    _r(CONFUSED, r"\bborrow (me|him|her|us|them)\b", r"lend \1", "You borrow from someone and lend to someone."),
    # ---- sentence construction
    _r(CONSTRUCTION, r"\bI very (like|love|want|enjoy|hate|need)\b", r"I really \1", "Very goes with adjectives. With a verb, use really or very much."),
    _r(CONSTRUCTION, r"\bI and (my friend|my friends|my brother|my sister|my mother|my father)\b", r"\1 and I", "Put the other person first: my friend and I."),
]


def _wh_question(text: str) -> list[tuple[int, Mistake]]:
    """'What you are doing?' -> 'What are you doing?'. Only a sentence that STARTS with the question word and ends in a question mark:
    'I know where you are' is a correct statement and is never touched."""
    out = []
    for part in re.split(r"(?<=[.!?])\s+", text):
        m = re.match(r"^(what|where|when|why|how|who)\s+(you|he|she|they|we|it|i)\s+(are|is|am|have|has|can|will|should|were|was)\b[^?]*\?$", part.strip(), re.I)
        if m:
            subj = "I" if m.group(2).lower() == "i" else m.group(2).lower()
            out.append((text.find(part), Mistake(CONSTRUCTION, f"{m.group(1)} {m.group(2)} {m.group(3)}", f"{m.group(1)} {m.group(3)} {subj}",
                                                 "In a question, the helping verb comes before the subject: What are you doing?")))
    return out


def _word_list(category: str, table: dict[str, str], rule: str) -> _Rule:
    rx = re.compile(r"\b(" + "|".join(re.escape(k) for k in sorted(table, key=len, reverse=True)) + r")\b", re.I)
    return _Rule(category, rx, lambda m, t=table: t[m.group(1).lower()], rule)


_RULES += [
    _word_list(SPELLING, _MISSPELLED, "This is a common misspelling."),
    _word_list(SPELLING, _AMERICAN, "In British English we spell this word differently."),
    _word_list(PRONUNCIATION, _TH_SOUND, "This spelling follows a sound that is easy to mix up: the th sound is said with the tongue between the teeth, not as t, d or f."),
]


# ------------------------------------------------------------------ cleaning and the main entry
_URL = re.compile(r"(?:https?://|www\.)\S+", re.I)
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")
_MENTION = re.compile(r"@\w+")
_FENCE = re.compile(r"```.*?```|`[^`]*`", re.S)


def clean(text: str) -> str:
    """The text that may be analysed: no links, mentions, e-mail addresses, code or quoted lines."""
    t = _FENCE.sub(" ", text or "")
    t = "\n".join(line for line in t.splitlines() if not line.lstrip().startswith(">"))
    t = _MENTION.sub(" ", _EMAIL.sub(" ", _URL.sub(" ", t)))        # e-mail addresses before mentions, or "me@x.com" loses only its "@x.com" half
    return " ".join(t.split())[:MAX_CHARS]


def worth_analysing(t: str) -> bool:
    if not t or t.startswith("/"):
        return False
    words = re.findall(r"[A-Za-z']+", t)
    letters = sum(c.isalpha() for c in t)
    return len(words) >= MIN_WORDS and letters >= 0.6 * max(len(t.replace(" ", "")), 1)


def analyse(text: str, max_per_message: int = MAX_PER_MESSAGE) -> list[Mistake]:
    """The mistakes in one message, in the order they appear, at most `max_per_message`, one per distinct wrong fragment."""
    t = clean(text)
    if not worth_analysing(t):
        return []
    found: list[tuple[int, Mistake]] = _wh_question(t)
    for rule in _RULES:
        for m in rule.rx.finditer(t):
            if rule.category == GRAMMAR and rule.rule.startswith("With he, she and it the verb") and _prev_word(t, m.start()) in _NOT_AFTER:
                continue
            if rule.category == GRAMMAR and rule.rule.startswith("With he, she and it the verb") and _prev_word(t, m.start()).endswith("n't"):
                continue
            right = rule.fix(m)
            if right is None or right.lower() == m.group(0).lower():
                continue
            found.append((m.start(), Mistake(rule.category, m.group(0), right, rule.rule)))
    found.sort(key=lambda p: p[0])
    out, seen = [], set()
    for _, mk in found:
        key = (mk.category, mk.wrong.lower())
        if key in seen:
            continue
        seen.add(key)
        out.append(mk)
        if len(out) >= max_per_message:
            break
    return out


# ------------------------------------------------------------------ anonymising what is stored
def anonymise(example: str, known_names: Iterable[str] = ()) -> str:
    """Remove anything that could point at a person from an example before it is stored: mentions, links, e-mail addresses, long digit
    strings (phone numbers) and any word that is part of the sender's own name or username. The examples are only ever 2-5 words, so this is
    a second line of defence, not the first."""
    t = _MENTION.sub("\u2026", _EMAIL.sub("\u2026", _URL.sub("\u2026", example)))
    t = re.sub(r"\d{5,}", "\u2026", t)
    names = {p.casefold() for n in known_names for p in re.split(r"[\s._-]+", n or "") if len(p) >= 3}
    if names:
        t = " ".join("\u2026" if w.strip(".,!?;:\"'()").casefold() in names else w for w in t.split())
    return " ".join(t.split())[:190]


def stored_examples(mistakes: list[Mistake], known_names: Iterable[str] = ()) -> list[tuple[str, str]]:
    """(category, anonymised example) for each mistake: exactly what the log receives."""
    return [(m.category, anonymise(m.example(), known_names)) for m in mistakes]


# ------------------------------------------------------------------ the private correction
def feedback_text(mistakes: list[Mistake]) -> str:
    """Sent to the learner alone, in a private chat. It quotes their own words back to them, which is fine in private."""
    from html import escape as _e

    def escape(s):
        return _e(s, quote=False)

    lines = ["<b>A quick tip from your tutor</b>", "In the group I noticed:"]
    for m in mistakes:
        lines.append(f"\u2022 \u201c<i>{escape(m.wrong)}</i>\u201d \u2192 <b>{escape(m.right)}</b>\n  {escape(m.rule)}")
    lines.append("Nobody else can see this message. Keep writing: that is how you learn.")
    return "\n".join(lines)


# ------------------------------------------------------------------ what the group and the dashboard may see
def digest(rows: list[tuple[str, str, int]], min_count: int, top: int = 3) -> dict:
    """rows: (category, anonymised example, count) summed over the period. Returns category totals and the examples seen at least
    `min_count` times, most frequent first. An example seen once is withheld: with a small group, a rare mistake can be recognised."""
    totals: dict[str, int] = defaultdict(int)
    by_example: dict[tuple[str, str], int] = defaultdict(int)
    for cat, ex, n in rows:
        totals[cat] += n
        by_example[(cat, ex)] += n
    shown = sorted(((c, e, n) for (c, e), n in by_example.items() if n >= min_count), key=lambda r: (-r[2], r[0], r[1]))
    return {"totals": {c: totals[c] for c in CATEGORIES if totals.get(c)}, "total": sum(totals.values()),
            "examples": [{"category": c, "example": e, "count": n} for c, e, n in shown[:top]], "withheld": len(by_example) - len(shown)}


def digest_text(d: dict) -> str:
    """The block added to the topic announcement. Empty when nothing may be shown."""
    from html import escape as _e

    def escape(s):
        return _e(s, quote=False)

    if not d["examples"]:
        return ""
    lines = [f"\u2022 {escape(e['example'])} ({escape(e['category'])}, seen {e['count']} times)" for e in d["examples"]]
    return "<b>Mistakes we have seen in this group lately</b>\n" + "\n".join(lines)
