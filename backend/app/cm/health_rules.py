"""Phase 9: the live indicators of the Health Centre and the alert each failure raises. Pure: numbers in, findings out.

Every failure type in the document's list ("Live indicators") has an entry in CATALOGUE: its alert type, how bad it is at each level, and the sentence an admin reads.
`evaluate()` turns one set of indicators into findings; health_sweep.py raises each finding (grouped, as every alert is) and RESOLVES an alert of this catalogue that
the indicators no longer show. A failure that the flows already alert on (a dead job, a removed bot, a missed class) keeps its own alert; the catalogue covers what had none.
"""
from __future__ import annotations

from dataclasses import dataclass
from statistics import median

INFO, WARNING, CRITICAL = "info", "warning", "critical"


@dataclass(frozen=True)
class Finding:
    type: str
    severity: str
    chat_id: int | None
    message: str


#: alert type -> (the failure it stands for in the document's list, who raises it)
CATALOGUE: dict[str, str] = {
    "bot_silent": "Bot status / last update received: the bot has stopped receiving updates",
    "webhook_errors": "Webhook errors and the pending-update backlog",
    "telegram_rate_limited": "Telegram API rate-limit counts",
    "telegram_errors": "Telegram API errors",
    "pacing_degraded": "The send pacer lost the shared store (spacing holds per process only)",
    "ai_errors": "Content-generation provider errors",
    "ai_quota": "Content-generation provider quota",
    "ai_slow": "Content-generation provider response time",
    "db_slow": "Database response time",
    "queue_backlog": "Queue: jobs overdue",
    "disk_low": "Storage",
    "memory_low": "Server resources: memory",
    "load_high": "Server resources: load",
    "jobs_retrying_many": "Failed and retried jobs",
    "session_stalled": "Stalled sessions",
    "carryover_waiting": "Unfinished carry-overs",
    "lock_too_long": "Groups locked too long",
    "content_runway_low": "Content runway: fewer than 3 days of approved content",
    "content_runway_empty": "Content runway: nothing approved left",
    "content_review_waiting": "Items awaiting review / repetition conflicts",
    "engagement_drop": "Engagement: a drop in poll responses",
    "engagement_undelivered": "Engagement: learners who tapped for an assignment or test but could not receive it",
}
OWNED = frozenset(CATALOGUE)


def _pct(part: float, whole: float) -> float:
    return 100.0 * part / whole if whole else 0.0


def evaluate(ind: dict) -> list[Finding]:
    """`ind` holds whatever the sweep could measure; a missing key means 'not measured' and raises nothing."""
    out: list[Finding] = []
    add = lambda t, sev, msg, chat=None: out.append(Finding(t, sev, chat, msg))  # noqa: E731

    # ---- bot, webhook
    silent = ind.get("minutes_since_update")
    if silent is not None and ind.get("ever_received") and silent >= 120:
        add("bot_silent", CRITICAL if silent >= 360 else WARNING, f"The bot has received no update for {int(silent // 60)} hour(s). Check the webhook and that the server is running.")
    wh = ind.get("webhook")
    if wh:
        pend = int(wh.get("pending_update_count") or 0)
        if not wh.get("url"):
            add("webhook_errors", CRITICAL, "No webhook is set, so Telegram delivers nothing to the bot. Set the webhook again.")
        elif pend >= 1000 or (wh.get("recent_error") and pend >= 100):
            add("webhook_errors", CRITICAL, f"{pend} updates are waiting at Telegram and the webhook is failing: {str(wh.get('last_error_message') or '')[:160]}")
        elif pend >= 100 or wh.get("recent_error"):
            add("webhook_errors", WARNING, f"The webhook reported an error in the last hour ({str(wh.get('last_error_message') or '')[:160]}); {pend} update(s) are waiting.")

    # ---- Telegram API numbers (the pacer's counters, last hour)
    st = ind.get("telegram") or {}
    limited, sent = int(st.get("rate_limited", 0)), int(st.get("sent", 0))
    if limited >= 5:
        add("telegram_rate_limited", CRITICAL if limited >= 30 else WARNING, f"Telegram asked the bot to slow down {limited} times in the last hour ({sent} messages sent).")
    bad = int(st.get("rejected", 0)) + int(st.get("ambiguous", 0))
    if bad >= 10 and _pct(bad, bad + sent) >= 20:
        add("telegram_errors", CRITICAL if _pct(bad, bad + sent) >= 50 else WARNING, f"{bad} of {bad + sent} Telegram calls in the last hour failed or timed out.")
    if ind.get("pacing_degraded"):
        add("pacing_degraded", WARNING, "The shared store (Redis) is not reachable, so message spacing holds only inside one process. Check Redis.")

    # ---- the content-generation provider
    ai = ind.get("ai") or {}
    calls, errors = int(ai.get("calls", 0)), int(ai.get("errors", 0))
    if calls >= 5 and _pct(errors, calls) >= 20:
        add("ai_errors", CRITICAL if _pct(errors, calls) >= 50 else WARNING, f"{errors} of {calls} content-generation calls failed in the last hour.")
    if int(ai.get("quota", 0)) >= 1:
        add("ai_quota", CRITICAL if int(ai["quota"]) >= 5 else WARNING, f"The provider said it was busy or out of quota {ai['quota']} time(s) in the last hour.")
    if calls >= 5 and _pct(int(ai.get("slow", 0)), calls) >= 30:
        add("ai_slow", WARNING, f"{ai['slow']} of {calls} content-generation calls took longer than 20 seconds.")

    # ---- database, queue, storage, server
    db = ind.get("db_ms")
    if db is not None and db >= 1000:
        add("db_slow", CRITICAL if db >= 5000 else WARNING, f"The database took {int(db)} ms to answer a simple question.")
    overdue, lag = int(ind.get("jobs_overdue", 0)), float(ind.get("oldest_overdue_minutes", 0))
    if overdue >= 5 or lag >= 10:
        add("queue_backlog", CRITICAL if lag >= 15 else WARNING, f"{overdue} job(s) are overdue; the oldest by {int(lag)} minute(s). The worker may be stopped or too slow.")
    free = ind.get("disk_free_pct")
    if free is not None and free < 15:
        add("disk_low", CRITICAL if free < 5 else WARNING, f"Only {free:.0f}% of the disk is free.")
    mem = ind.get("memory_free_pct")
    if mem is not None and mem < 10:
        add("memory_low", CRITICAL if mem < 4 else WARNING, f"Only {mem:.0f}% of memory is available.")
    load = ind.get("load_per_cpu")
    if load is not None and load >= 2:
        add("load_high", CRITICAL if load >= 4 else WARNING, f"The server load is {load:.1f} per CPU.")
    if int(ind.get("jobs_retrying", 0)) >= 5:
        add("jobs_retrying_many", WARNING, f"{ind['jobs_retrying']} jobs are waiting to retry after a failure.")

    # ---- sessions, locks, carry-overs
    if int(ind.get("sessions_stalled", 0)):
        add("session_stalled", CRITICAL, f"{ind['sessions_stalled']} running session(s) have not moved for a long time. Open the Recovery page and press Restart session, or pause them on the Sessions page.")
    waiting = int(ind.get("sessions_unfinished", 0)) + int(ind.get("carryover_pending", 0)) + int(ind.get("sound_waiting", 0))
    if waiting:
        add("carryover_waiting", INFO, f"{waiting} unfinished lesson(s) will be continued at the start of the next one.")
    locks = int(ind.get("locks_stale", 0)) + int(ind.get("locks_too_long", 0))
    if locks:
        add("lock_too_long", CRITICAL, f"{locks} group(s) have been locked longer than any class can last. Press Unlock now on the Classroom page.")

    # ---- content runway
    warn = int(ind.get("runway_warning_days", 3))
    for label, key in (("Word of the Day", "runway_word"), ("Idiom of the Day", "runway_idiom"), ("Sound of the Day", "runway_sound"), ("Daily class lessons", "classes_runway")):
        if key not in ind or ind.get(key.replace("runway_", "") + "_off"):
            continue
        n = int(ind[key])
        if n == 0:
            add("content_runway_empty", CRITICAL, f"{label}: no approved item is left, so nothing will be posted.")
        elif n < warn:
            add("content_runway_low", WARNING, f"{label}: {n} day(s) of approved content left (warning below {warn}).")
    review = int(ind.get("items_awaiting_review", 0)) + int(ind.get("lessons_waiting", 0)) + int(ind.get("repetition_conflicts", 0))
    if review:
        add("content_review_waiting", INFO, f"{review} item(s) wait for review or conflict with the repetition rule.")

    # ---- engagement
    recent = [int(x) for x in ind.get("responders_by_class", [])]          # newest first
    if len(recent) >= 4:
        base = median(recent[1:6])
        if base >= 5 and recent[0] < 0.5 * base:
            add("engagement_drop", WARNING, f"Only {recent[0]} learners answered in the last class; the classes before had about {int(base)}.")
    undelivered = int(ind.get("assign_undelivered", 0)) + int(ind.get("tests_undelivered", 0))
    if undelivered:
        add("engagement_undelivered", WARNING, f"{undelivered} learner(s) tapped for an assignment or a test but it never reached them (they may not have started the bot).")
    return out
