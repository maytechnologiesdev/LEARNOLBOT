"""Scheduler INTERFACE: recurring work is defined ONCE here; each backend triggers it its own way."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Schedule:
    name: str            # also the cron endpoint name: POST /internal/cron/<name>
    task_name: str       # the real job enqueued
    cron: str            # "m h dom mon dow" in UTC
    description: str = ""


#: Later phases append here (daily delivery, revision reminders, expiry checks, cleanup...).
SCHEDULES: list[Schedule] = [
    Schedule("heartbeat", "system.heartbeat", "*/5 * * * *", "Proves the worker + scheduler pipeline is alive"),
    Schedule("vocab_reap_stuck_jobs", "vocabulary.reap_stuck_jobs", "*/10 * * * *",
             "Fails vocabulary generation jobs that stopped making progress (never leave one stuck)"),
    Schedule("deliver_daily_words", "learning.schedule_deliveries", "*/15 * * * *",
             "Finds learners whose local delivery time has arrived and enqueues delivery batches (idempotent)"),
    Schedule("revision_reminders", "learning.send_revision_reminders", "0 * * * *",
             "At most one revision reminder per learner per local day, daytime hours only"),
    Schedule("check_expiries", "subscriptions.check_expiries", "5 * * * *", "Ends Pro subscriptions whose time has run out (history kept)"),
    Schedule("send_expiry_notices", "subscriptions.send_expiry_notices", "30 * * * *",
             "Reminders at 7, 3 and 1 days before expiry; once per mark; daytime Lagos only"),
    Schedule("push_admin_notifications", "admin.push_notifications", "* * * * *",
             "Delivers payment requests, code-limit, critical-incident and broadcast alerts to the Super Admin in Telegram"),
    Schedule("broadcast_reap_stuck", "broadcast.reap_stuck", "*/10 * * * *",
             "Resumes broadcasts that stopped making progress (idempotent; a finished broadcast is left alone)"),
    Schedule("cm_run_due_jobs", "cm.run_due_jobs", "* * * * *",
             "Channel module: runs due keyed jobs, retries failures three times, then dead-letters and alerts"),
    Schedule("cm_purge_updates", "cm.purge_updates", "20 3 * * *", "Channel module: forgets duplicate-update records older than 7 days"),
]


def get_schedule(name: str) -> Schedule | None:
    return next((s for s in SCHEDULES if s.name == name), None)
