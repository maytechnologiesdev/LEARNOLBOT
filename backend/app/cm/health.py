"""Overview status. Pure: counts in, red/amber/green out. Worst component decides the headline."""
from __future__ import annotations

from dataclasses import dataclass

GREEN, AMBER, RED = "green", "amber", "red"
_ORDER = {GREEN: 0, AMBER: 1, RED: 2}


@dataclass(frozen=True)
class Component:
    name: str
    status: str
    detail: str


def components(c: dict[str, int]) -> list[Component]:
    out: list[Component] = []
    if c["chats_total"] == 0:
        out.append(Component("Chats", RED, "No channel or group is registered."))
    elif c["chats_not_active"]:
        out.append(Component("Chats", RED, f"{c['chats_not_active']} chat(s) are not active."))
    elif c["chats_without_timezone"]:
        out.append(Component("Chats", AMBER, f"{c['chats_without_timezone']} chat(s) have no timezone, so no schedule will run for them."))
    else:
        out.append(Component("Chats", GREEN, f"{c['chats_total']} registered, all with a timezone."))

    if c["jobs_dead"] or c["jobs_stuck"]:
        out.append(Component("Jobs", RED, f"{c['jobs_dead']} dead, {c['jobs_stuck']} stuck."))
    elif c["jobs_retrying"]:
        out.append(Component("Jobs", AMBER, f"{c['jobs_retrying']} waiting to retry."))
    else:
        out.append(Component("Jobs", GREEN, "No failed or stuck jobs."))

    if c["alerts_critical"]:
        out.append(Component("Alerts", RED, f"{c['alerts_critical']} critical open."))
    elif c["alerts_warning"]:
        out.append(Component("Alerts", AMBER, f"{c['alerts_warning']} warning(s) open."))
    else:
        out.append(Component("Alerts", GREEN, "Nothing open."))

    if c["locked_chats"]:
        out.append(Component("Locks", AMBER, f"{c['locked_chats']} chat(s) hold a permission backup (locked or waiting to be restored)."))
    else:
        out.append(Component("Locks", GREEN, "No chat is locked."))

    out.append(Component("Bot traffic", GREEN if c["updates_last_hour"] else AMBER,
                         f"{c['updates_last_hour']} update(s) in the last hour." if c["updates_last_hour"] else "No updates in the last hour."))
    if c.get("groups_total"):                                # Phase 2
        out.append(_groups(c))
    if c.get("sessions_total"):                              # Phase 3
        out.append(_sessions(c))
    if c.get("classes_groups"):                              # Phase 4
        out += _classes(c)
    if c.get("assign_total"):                                # Phase 5
        out.append(_assignments(c))
    if c.get("sound_groups"):                                # Phase 6
        out.append(_sound_lessons(c))
    if c.get("tests_groups"):                                # Phase 7
        out.append(_tests(c))
    if c.get("reports_groups"):                              # Phase 8
        out.append(_reports(c))
    if "retention_enabled" in c:
        out.append(_retention(c))
    if "runway_word" in c:                                  # Phase 1: only when the channel has a timezone and numbers exist
        out += _channel(c)
    return out


def _groups(c: dict[str, int]) -> Component:
    if c.get("groups_removed"):
        return Component("Groups", RED, f"The bot was removed from {c['groups_removed']} group(s). Automation there has stopped.")
    if c.get("groups_not_ready"):
        return Component("Groups", RED, f"{c['groups_not_ready']} group(s) are failing the preflight (the bot is not an admin or is missing a right), so their automation is stopped.")
    if c.get("groups_unchecked"):
        return Component("Groups", AMBER, f"{c['groups_unchecked']} group(s) have not been checked yet. The first preflight runs within a minute of the worker starting.")
    if c.get("groups_off"):
        return Component("Groups", AMBER, f"{c['groups_off']} group(s) are registered but switched off. Activate them on the Groups page.")
    live = c["groups_total"] - c.get("groups_disconnected", 0)
    return Component("Groups", GREEN, f"{live} connected group(s), all passing the preflight." if live else "No group is connected (all are disconnected).")


def _sessions(c: dict[str, int]) -> Component:
    if c.get("sessions_stalled"):
        return Component("Sessions", RED, f"{c['sessions_stalled']} running session(s) have not moved for a long time. Open the Sessions page and pause or resume them.")
    if c.get("sessions_paused"):
        return Component("Sessions", AMBER, f"{c['sessions_paused']} session(s) are paused and waiting for an admin to resume them.")
    if c.get("sessions_unfinished"):
        return Component("Sessions", AMBER, f"{c['sessions_unfinished']} session(s) stopped at their time limit with work left to carry over.")
    live = c.get("sessions_running", 0)
    flagged = c.get("concepts_flagged", 0)
    tail = f" {flagged} concept(s) are flagged for revision." if flagged else ""
    return Component("Sessions", GREEN, (f"{live} session(s) running normally." if live else "No session is running.") + tail)


def _classes(c: dict[str, int]) -> list[Component]:
    out: list[Component] = []
    if c.get("locks_stale") or c.get("locks_too_long"):
        n = c.get("locks_stale", 0) + c.get("locks_too_long", 0)
        out.append(Component("Classroom lock", RED, f"{n} group(s) stay locked although no class is running or the class ran far past its limit. "
                                                    "Open the Classroom page and press Unlock now."))
    elif c.get("locks_open"):
        out.append(Component("Classroom lock", AMBER, f"{c['locks_open']} group(s) are locked right now, for a running class."))
    else:
        out.append(Component("Classroom lock", GREEN, "No group is locked."))
    warn = c.get("runway_warning_days", 3)
    if c.get("classes_runway", 0) == 0 and not c.get("carryover_pending"):
        out.append(Component("Lesson plans", RED, "No lesson is approved, so no class will run. " + (f"{c['lessons_waiting']} are waiting for review." if c.get("lessons_waiting") else "Add one on the Classroom page.")))
    elif c.get("classes_runway", 0) < warn:
        out.append(Component("Lesson plans", AMBER, f"{c['classes_runway']} day(s) of approved lessons left (warning below {warn})."
                                                    + (f" {c['lessons_waiting']} wait for review." if c.get("lessons_waiting") else "")))
    else:
        out.append(Component("Lesson plans", GREEN, f"{c['classes_runway']} day(s) of approved lessons." + (f" {c['lessons_waiting']} wait for review." if c.get("lessons_waiting") else "")))
    if c.get("classes_missed_week"):
        out.append(Component("Daily class", AMBER, f"{c['classes_missed_week']} class(es) in the last 7 days did not run (missed or no lesson)."))
    elif c.get("carryover_pending"):
        out.append(Component("Daily class", AMBER, f"{c['carryover_pending']} unfinished lesson(s) will be finished at the start of the next class."))
    else:
        out.append(Component("Daily class", GREEN, "No missed class in the last 7 days." + (f" {c['mistakes_24h']} mistake(s) analysed in the last day." if c.get("mistakes_24h") else "")))
    return out


def _assignments(c: dict[str, int]) -> Component:
    if c.get("assign_overdue"):
        return Component("Take-away assignments", RED, f"{c['assign_overdue']} assignment(s) were not reviewed after more than a day and a half. Open the Assignments page and press Run the review now.")
    if c.get("assign_missing"):
        return Component("Take-away assignments", AMBER, f"{c['assign_missing']} recent class(es) have no take-away assignment. Open the Assignments page and press Create now.")
    if c.get("assign_draft"):
        return Component("Take-away assignments", AMBER, f"{c['assign_draft']} assignment(s) have no questions, so no button was posted. Add practice questions to the lesson or write the assignment by hand.")
    if c.get("assign_undelivered") or c.get("assign_results_stuck") or c.get("assign_results_unconfirmed"):
        bits = []
        if c.get("assign_undelivered"):
            bits.append(f"{c['assign_undelivered']} learner(s) tapped for an assignment but it never reached them")
        if c.get("assign_results_stuck"):
            bits.append(f"{c['assign_results_stuck']} private result(s) are stuck sending")
        if c.get("assign_results_unconfirmed"):
            bits.append(f"{c['assign_results_unconfirmed']} private result(s) may not have arrived")
        return Component("Take-away assignments", AMBER, "; ".join(bits) + ".")
    return Component("Take-away assignments", GREEN, f"{c.get('assign_open', 0)} open, none overdue.")


def _sound_lessons(c: dict[str, int]) -> Component:
    if c.get("sound_dropped"):
        return Component("Sound of the Day lessons", AMBER, f"{c['sound_dropped']} cut-off lesson(s) were carried over as often as allowed and are still unfinished. "
                                                           "Open the Sounds page and press Continue lesson, or drop them.")
    if c.get("sound_missed_week"):
        return Component("Sound of the Day lessons", AMBER, f"{c['sound_missed_week']} lesson(s) in the last 7 days did not run (missed or no sound).")
    if c.get("sound_waiting"):
        return Component("Sound of the Day lessons", AMBER, f"{c['sound_waiting']} cut-off lesson(s) will be finished from where they stopped at the start of the next lesson.")
    return Component("Sound of the Day lessons", GREEN, f"{c.get('sound_lessons_week', 0)} lesson(s) held in the last 7 days; none waiting.")


def _tests(c: dict[str, int]) -> Component:
    if c.get("tests_not_ready_soon"):
        return Component("Mock tests and examinations", RED, f"{c['tests_not_ready_soon']} test(s) start within 36 hours and do not have usable questions. Open the Tests page, rebuild or write the questions.")
    bits = []
    if c.get("tests_unreleased"):
        bits.append(f"{c['tests_unreleased']} closed test(s) have waited over 12 hours for their results to be released")
    if c.get("tests_missed_week"):
        bits.append(f"{c['tests_missed_week']} test(s) in the last 7 days did not take place")
    if c.get("tests_undelivered"):
        bits.append(f"{c['tests_undelivered']} learner(s) tapped for a test but it never reached them")
    if c.get("tests_results_stuck"):
        bits.append(f"{c['tests_results_stuck']} private result(s) are stuck sending")
    if c.get("tests_results_unconfirmed"):
        bits.append(f"{c['tests_results_unconfirmed']} private result(s) may not have arrived")
    if c.get("tests_unscheduled"):
        bits.append(f"{c['tests_unscheduled']} group(s) have no mock test time, so no mock test will be held")
    if bits:
        return Component("Mock tests and examinations", AMBER, "; ".join(bits) + ".")
    return Component("Mock tests and examinations", GREEN, f"{c.get('tests_open', 0)} open; none waiting, none late.")


def _reports(c: dict[str, int]) -> Component:
    if c.get("reports_overdue"):
        return Component("Reports and leaderboards", RED, f"{c['reports_overdue']} report(s) were due over two hours ago and have not been built. Open the Reports page and press Build now.")
    bits = []
    if c.get("reports_late"):
        bits.append(f"{c['reports_late']} report(s) in the last 14 days were built too late to go out by themselves")
    if c.get("reports_stuck"):
        bits.append(f"{c['reports_stuck']} private report(s) are stuck sending")
    if c.get("reports_unconfirmed"):
        bits.append(f"{c['reports_unconfirmed']} private report(s) may not have arrived")
    if c.get("reports_unscheduled"):
        bits.append(f"{c['reports_unscheduled']} group(s) have no report time, so no report will be made")
    if bits:
        return Component("Reports and leaderboards", AMBER, "; ".join(bits) + ".")
    return Component("Reports and leaderboards", GREEN, f"{c.get('reports_total', 0)} report run(s) on record; none late, stuck or overdue.")


def _retention(c: dict[str, int]) -> Component:
    if not c.get("retention_enabled"):
        return Component("Retention", AMBER, "The daily retention run is switched off, so old learner records are not being removed.")
    if c.get("retention_failed") or c.get("deletions_pending"):
        bits = []
        if c.get("retention_failed"):
            bits.append("the last retention run failed")
        if c.get("deletions_pending"):
            bits.append(f"{c['deletions_pending']} deletion request(s) have waited over an hour")
        return Component("Retention", RED, "; ".join(bits).capitalize() + ". Open the Data page.")
    if c.get("retention_stale"):
        return Component("Retention", AMBER, "Retention has not run for over two days. Check that the worker is running.")
    if c.get("retention_never"):
        return Component("Retention", AMBER, "Retention has not run yet. The first run is at 02:30 UTC, or press Run retention now on the Data page.")
    return Component("Retention", GREEN, "Ran within the last two days; no deletion request is waiting.")


def _channel(c: dict[str, int]) -> list[Component]:
    out: list[Component] = []
    warn = c.get("runway_warning_days", 3)
    for kind, label in (("word", "Word of the Day"), ("idiom", "Idiom of the Day"), ("sound", "Sound of the Day")):
        if c.get(f"{kind}_off"):
            out.append(Component(f"{label} content", GREEN, "Switched off (no posting time)."))
            continue
        n, flagged = c.get(f"runway_{kind}", 0), c.get(f"{kind}_flagged", 0)
        waiting = f" {flagged} flagged item(s) wait for review." if flagged else ""
        if n == 0:
            out.append(Component(f"{label} content", RED, "No approved item left, so nothing will be posted." + waiting))
        elif n < warn:
            out.append(Component(f"{label} content", AMBER, f"{n} day(s) of approved content left (warning below {warn})." + waiting))
        else:
            out.append(Component(f"{label} content", GREEN, f"{n} day(s) of approved content." + waiting))
    if c.get("posts_failed"):
        out.append(Component("Channel posts", RED, f"{c['posts_failed']} post(s) stopped part-way in the last 7 days."))
    elif c.get("messages_unconfirmed"):
        out.append(Component("Channel posts", AMBER, f"{c['messages_unconfirmed']} message(s) the bot lost track of: check the channel and confirm them."))
    elif c.get("posts_running_long"):
        out.append(Component("Channel posts", AMBER, f"{c['posts_running_long']} post(s) have been running for over two hours."))
    else:
        out.append(Component("Channel posts", GREEN, "No failed posts in the last 7 days."))
    return out


def headline(items: list[Component]) -> str:
    return max((i.status for i in items), key=_ORDER.__getitem__, default=GREEN)
