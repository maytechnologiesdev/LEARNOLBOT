"""Phase 2 rules: group onboarding, the join/removal preflight, the automation gate and the welcome text. Pure.

Standard library only. The order of steps is in group_flow.py, the SQL in group_store.py.

Vocabulary used everywhere in Phase 2:
  chat status   (cm_chats.status)            active | removed | disconnected      (inactive is unused for groups)
  management    (cm_group_settings.active)   an admin has switched this group's automation on or off
  ready         (cm_group_settings.ready)    the last preflight passed (the bot is an admin with what it needs)
  gate          automation_gate()            the ONE test every later phase's job must pass before it touches a group
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from app.cm.constants import BOT_USERNAME

GROUP_TYPES = ("group", "supergroup")
IN_CHAT = ("member", "administrator", "creator", "restricted")
GONE = ("left", "kicked")

# Telegram right -> what an admin sees. Section 0: restrict members, delete messages, pin messages.
RIGHTS = {"can_delete_messages": "delete messages", "can_pin_messages": "pin messages", "can_restrict_members": "restrict members"}

# Job kinds that must still run when the gate is closed (they are what re-opens it).
GATE_EXEMPT_KINDS = frozenset({"group.preflight", "group.welcome", "unlock.session"})      # unlock.session (Phase 4): a closed gate must never stop a group being unlocked

ALERT_TYPES = {"removed": "group_removed", "not_admin": "group_not_admin", "missing_permissions": "group_missing_permissions",
               "no_messages": "group_no_messages"}
ALL_GROUP_ALERTS = tuple(ALERT_TYPES.values())


# ------------------------------------------------------------------ what Telegram tells us
@dataclass(frozen=True)
class GroupRights:
    status: str                         # creator | administrator | member | restricted | left | kicked
    can_restrict_members: bool = False
    can_delete_messages: bool = False
    can_pin_messages: bool = False
    reads_all_messages: bool = False    # bot privacy mode is off (an administrator receives every message regardless)
    detail: str = ""


@dataclass(frozen=True)
class Verdict:
    ready: bool
    state: str                          # ok | removed | not_admin | missing_permissions | no_messages
    missing: tuple[str, ...] = ()       # human names of the rights that are off
    detail: str = ""


def required_rights(restriction_enabled: bool) -> tuple[str, ...]:
    """Delete and pin always; restrict only when the classroom lock is switched on for the group."""
    return tuple(k for k in RIGHTS if k != "can_restrict_members" or restriction_enabled)


def evaluate(r: GroupRights, restriction_enabled: bool = True) -> Verdict:
    """Pure judgement of one reading of the bot's own membership. Never raises."""
    if r.status in GONE:
        return Verdict(False, "removed", (), f"The bot is no longer in the group ({r.status}). {r.detail}".strip())
    if r.status not in ("administrator", "creator"):
        return Verdict(False, "not_admin", tuple(RIGHTS[k] for k in required_rights(restriction_enabled)),
                       f"The bot is a '{r.status}', not an administrator.")
    if r.status == "creator":
        return Verdict(True, "ok")
    off = tuple(RIGHTS[k] for k in required_rights(restriction_enabled) if not getattr(r, k))
    if off:
        return Verdict(False, "missing_permissions", off, "The bot is an administrator but these rights are off: " + ", ".join(off) + ".")
    return Verdict(True, "ok")


def alert_severity(management_active: bool) -> str:
    """A group nobody has activated yet (someone else added the bot) only warns; an active one is critical."""
    return "critical" if management_active else "warning"


# ------------------------------------------------------------------ membership updates
def classify_membership(old: str | None, new: str) -> str:
    """'removed' | 'joined' | 'changed' for a my_chat_member update about the bot itself."""
    if new in GONE:
        return "removed"
    if old is None or old in GONE:
        return "joined"
    return "changed"


@dataclass(frozen=True)
class MembershipEvent:
    chat_id: int
    chat_type: str
    title: str
    username: str | None
    old_status: str | None
    new_status: str
    actor_id: int | None = None         # the person who added, removed or promoted the bot


# ------------------------------------------------------------------ the gate (what "automation stops" means)
def automation_gate(chat_type: str, chat_status: str, management_active: bool, ready: bool) -> str | None:
    """None when automation may run for this chat now, otherwise the reason (safe to show an admin).

    Channels are guarded by Phase 1's own preflight, so only groups are judged here."""
    if chat_type not in GROUP_TYPES:
        return None
    if chat_status == "disconnected":
        return "the group is disconnected"
    if chat_status != "active":
        return "the bot is no longer in the group"
    if not management_active:
        return "group management is switched off for this group"
    if not ready:
        return "the preflight has not passed: the bot is missing a right it needs"
    return None


# ------------------------------------------------------------------ per-group schedule
# The settings the Groups page edits, in the order of the daily programme. They are the chat's own rows in cm_settings.
GROUP_SETTING_KEYS: list[tuple[str, str]] = [
    ("schedule.group.review", "Review of the previous take-away assignment"),
    ("schedule.group.class_reminder", "Class reminder"),
    ("schedule.group.class_start", "Class begins"),
    ("schedule.group.mock_test_weekday", "Mock test day"),
    ("schedule.group.mock_test_time", "Mock test time"),
    ("schedule.group.exam_every_weeks", "Examination every (weeks)"),
    ("mastery_threshold", "Mastery threshold (%)"),
    ("min_responders", "Fewest answers the mastery rule needs"),
    ("max_reteach_loops", "Re-teach loops per concept"),
    ("question_seconds", "Seconds a question stays open"),
    ("assignment_table", "Assignment size table (JSON)"),
    ("assignment.paused", "Pause take-away assignments and the review"),
    ("assignment.group_review", "Post the anonymised review in the group"),
    ("assignment.private_results", "Send each learner a private result"),
    ("assignment.review_questions", "Most-missed questions explained in the group review"),
    ("class.paused", "Pause the daily class programme"),
    ("class.start_catchup_minutes", "Latest a class may start after its time (minutes)"),
    ("class.analysis_enabled", "Analyse group messages for mistakes"),
    ("class.announce_mistakes", "Show anonymised common mistakes in the topic announcement"),
    ("class.mistake_min_count", "Times a mistake must be seen before an example is shown"),
    ("class.feedback_daily_cap", "Private corrections per learner per day"),
    ("sound.lesson_enabled", "Run the interactive Sound of the Day lesson in this group"),
    ("sound.paused", "Pause the Sound of the Day lesson"),
    ("sound.lesson_delay_minutes", "Minutes after the channel post when the lesson opens"),
    ("sound.start_catchup_minutes", "Latest a lesson may start after its time (minutes)"),
    ("sound.auto_continue", "Finish a cut-off lesson at the start of the next one"),
    ("sound.max_continuations", "Times a cut-off lesson is carried over by itself"),
    ("sound.lock", "Close the group for messages during the lesson"),
]

SCHEDULE_ORDER = ("schedule.group.review", "schedule.group.class_reminder", "schedule.group.class_start")


def schedule_problems(cfg: dict) -> list[str]:
    """The daily order is review, then the reminder, then the class (section 1). An off (empty) time is skipped."""
    from app.cm.settings_layers import parse_clock

    times = [(k, parse_clock(cfg[k])) for k in SCHEDULE_ORDER if cfg.get(k)]
    out = []
    for (ka, ta), (kb, tb) in zip(times, times[1:]):
        if not ta < tb:
            out.append(f"{_label(ka)} ({cfg[ka]}) must be earlier than {_label(kb).lower()} ({cfg[kb]}).")
    return out


def _label(key: str) -> str:
    return {"schedule.group.review": "The review", "schedule.group.class_reminder": "The class reminder",
            "schedule.group.class_start": "The class start"}.get(key, key)


# ------------------------------------------------------------------ welcome message
# DRAFT WORDING. The build document says the welcome text was "approved in the spec", but that text is not in the document
# that was supplied. Replace it on the Groups page (per group) or here. What the document REQUIRES is the analysis notice,
# and validate_welcome() keeps every edit honest about it.
DEFAULT_WELCOME_HTML = (
    "<b>Welcome to MAY LEARNOL</b>\n\n"
    "I am the MAY LEARNOL tutor. I will run lessons and practice in this group.\n\n"
    "<b>Please note:</b> messages in this group are analysed to improve the lessons. "
    "Learners are never named next to their mistakes in public.\n\n"
    f"To receive private feedback from me, open @{BOT_USERNAME} and press <b>Start</b>."
)
WELCOME_MAX = 3500
_ALLOWED_TAGS = ("b", "i", "u", "s", "code", "strong", "em")
_TAG = re.compile(r"</?(?:%s)>" % "|".join(_ALLOWED_TAGS))
_ENTITY = re.compile(r"&(?:amp|lt|gt|quot|#\d{1,6});")
_ANALYSIS = re.compile(r"analys(?:e|ed|es|ing)\b", re.I)


def validate_welcome(text: str) -> str:
    """The cleaned text, or ValueError with a message for the admin. Telegram's HTML is strict, so a bad tag would make
    every send fail; the analysis notice is required by the document."""
    t = (text or "").strip().replace("\r\n", "\n")
    if not t:
        raise ValueError("The welcome message cannot be empty. Switch welcomes off instead if you want none.")
    if len(t) > WELCOME_MAX:
        raise ValueError(f"The welcome message is {len(t)} characters; the limit is {WELCOME_MAX}.")
    if not _ANALYSIS.search(re.sub(r"<[^>]*>", "", t)):
        raise ValueError("The welcome message must say that group messages are analysed to improve the lessons.")
    stack: list[str] = []
    for m in re.finditer(r"</?[A-Za-z]+>", t):
        tag = m.group(0)
        if not _TAG.fullmatch(tag):
            raise ValueError(f"{tag} is not allowed. Use only <b>, <i>, <u>, <s> and <code>.")
        name = tag.strip("</>")
        if tag.startswith("</"):
            if not stack or stack.pop() != name:
                raise ValueError(f"The tag {tag} has no matching opening tag.")
        else:
            stack.append(name)
    if stack:
        raise ValueError(f"The tag <{stack[-1]}> is never closed.")
    rest = _ENTITY.sub("", _TAG.sub("", t))
    if "<" in rest or ">" in rest or "&" in rest:
        raise ValueError("Write & as &amp;, < as &lt; and > as &gt;.")
    return t


def welcome_text(custom: str | None) -> str:
    return custom if custom else DEFAULT_WELCOME_HTML


# ------------------------------------------------------------------ the message asking group admins for a right
def permission_request_text(state: str, missing: tuple[str, ...]) -> str:
    """Short, polite, and says what to do. Posted in the group once per distinct problem (see request_key)."""
    who = f"@{BOT_USERNAME}"
    if state == "not_admin":
        body = (f"Group admins: please make {who} an administrator of this group and switch on "
                + _join(missing) + ". I use these to run the daily lesson.")
    else:
        body = f"Group admins: please switch on {_join(missing)} for {who} in the group's administrator settings."
    return "<b>I need one more permission before I can run lessons here.</b>\n" + body + "\nI will check again automatically."


def _join(items: tuple[str, ...]) -> str:
    items = tuple(items)
    if not items:
        return "the permissions it needs"
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def request_key(state: str, missing: tuple[str, ...]) -> str:
    """Same problem -> same key, so the group is asked once, not every hour."""
    return f"{state}:{','.join(sorted(missing))}"


# ------------------------------------------------------------------ the webhook must deliver membership updates
NEEDED_UPDATES = ("message", "my_chat_member", "poll_answer")      # poll_answer (Phase 3): every learner's answer to a poll


UPDATE_MEANING = {"my_chat_member": "group joins and removals", "poll_answer": "learners' poll answers", "message": "messages"}


def missing_updates(allowed: list[str] | None) -> list[str]:
    """Telegram's rule: an empty list means 'the default set' (which includes both). A non-empty list is exact. The bot
    was set up before Phase 2 with only message and callback_query, which silently hides every join and removal, and before
    Phase 3 without poll_answer, which would hide every answer to every question."""
    if not allowed:
        return []
    return [u for u in NEEDED_UPDATES if u not in allowed]
