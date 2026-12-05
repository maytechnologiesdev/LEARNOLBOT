"""Roles and what each may do. Pure. Owner does everything; Editor manages content and schedules;
Moderator manages group controls and overrides (section 'Roles' of Phase 0)."""
from __future__ import annotations

from app.cm.constants import EDITOR, MODERATOR, OWNER, ROLES

# capability -> roles that hold it. Later phases add capabilities here, never new role names.
CAPABILITIES: dict[str, frozenset[str]] = {
    "view.overview": frozenset({OWNER, EDITOR, MODERATOR}),
    "alerts.view": frozenset({OWNER, EDITOR, MODERATOR}),
    "alerts.manage": frozenset({OWNER, MODERATOR}),          # acknowledge, resolve, add notes
    "content.manage": frozenset({OWNER, EDITOR}),            # words, idioms, sounds, tests (later phases)
    "schedule.manage": frozenset({OWNER, EDITOR}),           # posting times, chat timezone
    "group.control": frozenset({OWNER, MODERATOR}),          # start, pause, cancel, unlock now
    "override.apply": frozenset({OWNER, MODERATOR}),         # admin overrides, the third settings layer
    "settings.global.write": frozenset({OWNER}),             # global defaults and thresholds
    "audit.read": frozenset({OWNER}),                        # ASSUMPTION: the document does not say who reads the audit log
    "admins.manage": frozenset({OWNER}),
    "channel.publish": frozenset({OWNER, EDITOR}),           # Phase 1: publish now, stop a post in progress, retry failed parts
    "channel.pause": frozenset({OWNER, EDITOR, MODERATOR}),  # Phase 1: anyone may stop automatic posting; resuming is the same right
    "group.manage": frozenset({OWNER, MODERATOR}),           # Phase 2: activate, deactivate, disconnect, reconnect, welcome on/off, lock on/off
    "recovery.run": frozenset({OWNER, MODERATOR}),           # unlock, restart a session, re-run a failed job
    "class.replace_topic": frozenset({OWNER, EDITOR, MODERATOR}),   # Phase 4: choose another lesson for today (an override)
    "assignment.manage": frozenset({OWNER, EDITOR}),         # Phase 5: edit or regenerate an assignment, change its size table
    "assignment.run": frozenset({OWNER, MODERATOR}),         # Phase 5: create now, post the button again, run the review now, cancel
    "sound.run": frozenset({OWNER, MODERATOR}),              # Phase 6: start a sound lesson now, continue an unfinished one, pause and resume the lesson
    "test.manage": frozenset({OWNER, EDITOR}),               # Phase 7: schedule, reschedule, edit or regenerate the question set, change a test's duration and pass mark
    "test.run": frozenset({OWNER, MODERATOR}),
    "report.view": frozenset({OWNER, EDITOR, MODERATOR}),    # Phase 8: leaderboards and the anonymised analytics; export of the analytics
    "report.personal": frozenset({OWNER, MODERATOR}),        # Phase 8: individual reports with the learner's ID and username; export of reports and leaderboards
    "report.manage": frozenset({OWNER, EDITOR}),             # Phase 8: report time, leaderboard and report settings
    "report.run": frozenset({OWNER, MODERATOR}),             # Phase 8: build now, post again, send now, pause the reports
    "launch.view": frozenset({OWNER, EDITOR, MODERATOR}),    # Phase 9: the Health Centre, the upcoming schedule, the launch checklist and the pilot
    "launch.manage": frozenset({OWNER}),                     # Phase 9: sign the checklist, record a drill, start or stop the pilot
    "data.manage": frozenset({OWNER}),                       # Phase 8: run retention now, delete a learner's records, replay the deletion log               # Phase 7: start now, stop, extend, cancel, release the results, allow a retake, pause the programme
}


def can(role: str | None, capability: str) -> bool:
    """False for an unknown role or capability (fails closed)."""
    return role in ROLES and role in CAPABILITIES.get(capability, frozenset())


def capabilities_of(role: str | None) -> frozenset[str]:
    return frozenset(c for c, roles in CAPABILITIES.items() if role in roles)


def require(role: str | None, capability: str) -> None:
    from app.core.errors import ValidationFailure   # lazy: keeps this module importable on its own

    if not can(role, capability):
        raise ValidationFailure("You do not have permission to do that.")
