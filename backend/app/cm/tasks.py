"""Celery / serverless tasks (Phase 0, Phase 1). Same functions in both modes; all idempotent."""
from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack

from app.cm import assign_flow, assign_store  # noqa: F401
from app.cm import channel_flow as flow
from app.cm import report_flow, report_store, retention_flow
from app.cm import channel_store, class_flow, class_store, group_flow, group_store, jobs, session_flow, session_store, sound_flow, sound_store, store, test_flow, test_store
from app.core.tasks import task
from app.database.session import sync_session


assign_flow.register()                                  # Phase 5 plugs into Phase 4's review and after-class hooks (the worker only; see assign_flow.register)

test_flow.register()                                    # Phase 7: a released mock test or examination steers the next topics (the worker only)


@task("cm.run_due_jobs")
def run_due_jobs(payload: dict) -> None:
    """Every minute: queue today's and tomorrow's channel jobs (Phase 1 planner), recover jobs a dead process left
    'running', then run what is due. Channel jobs need a Telegram bot; without a token they are left pending, loudly."""
    _plan_channel()
    _plan_groups()
    _plan_classes()
    _plan_sound_lessons()
    _plan_tests()
    _plan_reports()
    _watch_sessions()
    with sync_session() as session:
        sink = lambda sev, typ, chat, msg: (store.raise_alert(session, sev, typ, chat, msg), session.commit())  # noqa: E731
        jobs.recover_stuck(store.SqlJobStore(session), sink, store.now_utc())
        asyncio.run(_run_due(session, sink))


def _plan_channel() -> None:
    try:
        with sync_session() as session:
            flow.plan(channel_store.SqlRepo(session), store.now_utc())
    except Exception as exc:  # noqa: BLE001  a planner failure must not stop the jobs that are already queued
        with sync_session() as session:
            store.raise_alert(session, "warning", "channel_planner_failed", None, f"The channel planner failed: {type(exc).__name__}: {exc}"[:500])


def _plan_groups() -> None:
    try:
        with group_store.repo_session() as repo:
            group_flow.plan(repo, store.now_utc())
    except Exception as exc:  # noqa: BLE001
        with sync_session() as session:
            store.raise_alert(session, "warning", "group_planner_failed", None, f"The group planner failed: {type(exc).__name__}: {exc}"[:500])


def _plan_classes() -> None:
    """Phase 4: queue the daily class jobs (review, topic, reminder, preflights) for every connected group."""
    try:
        class_store.plan_classes()
    except Exception as exc:  # noqa: BLE001
        with sync_session() as session:
            store.raise_alert(session, "warning", "class_planner_failed", None, f"The class planner failed: {type(exc).__name__}: {str(exc)[:300]}")


def _plan_sound_lessons() -> None:
    """Phase 6: queue the Sound of the Day lesson jobs (preflight, opening) for every connected group."""
    try:
        sound_store.plan_lessons()
    except Exception as exc:  # noqa: BLE001
        with sync_session() as session:
            store.raise_alert(session, "warning", "sound_planner_failed", None, f"The Sound of the Day planner failed: {type(exc).__name__}: {str(exc)[:300]}")


def _plan_tests() -> None:
    """Phase 7: create the Saturday mock tests and the three-weekly examinations the settings call for, and queue every live test's jobs."""
    try:
        test_store.plan_tests()
    except Exception as exc:  # noqa: BLE001
        with sync_session() as session:
            store.raise_alert(session, "warning", "test_planner_failed", None, f"The test planner failed: {type(exc).__name__}: {str(exc)[:300]}")


def _plan_reports() -> None:
    """Phase 8: create the weekly and monthly report runs the settings call for, queue their jobs, and queue the daily retention run."""
    try:
        report_store.plan_reports()
    except Exception as exc:  # noqa: BLE001
        with sync_session() as session:
            store.raise_alert(session, "warning", "report_planner_failed", None, f"The report planner failed: {type(exc).__name__}: {str(exc)[:300]}")


async def _sweep_tests(gw) -> None:
    """Phase 7: expire attempts whose timer ran out, close tests whose window ended, queue the release."""
    try:
        with class_store.repo_session() as repo:
            await test_flow.sweep(repo, gw, store.now_utc())
    except Exception as exc:  # noqa: BLE001
        with sync_session() as session:
            store.raise_alert(session, "warning", "test_sweep_failed", None, f"The test sweep failed: {type(exc).__name__}: {str(exc)[:300]}")
            session.commit()


def _reconcile_sound_lessons() -> None:
    """Phase 6: close out finished sound lessons: record where a cut-off lesson stopped and what is left of it."""
    try:
        sound_store.reconcile_sync()
    except Exception as exc:  # noqa: BLE001
        with sync_session() as session:
            store.raise_alert(session, "warning", "sound_reconcile_failed", None, f"The Sound of the Day reconciler failed: {type(exc).__name__}: {str(exc)[:300]}")
            session.commit()


async def _reconcile_classes(gw) -> None:
    """Phase 4: close out finished classes (carry-over) and queue an unlock for every lock that no running class holds."""
    try:
        with class_store.repo_session() as repo:
            await class_flow.reconcile(repo, gw, store.now_utc())
    except Exception as exc:  # noqa: BLE001
        with sync_session() as session:
            store.raise_alert(session, "warning", "class_reconcile_failed", None, f"The class reconciler failed: {type(exc).__name__}: {str(exc)[:300]}")
            session.commit()


def _watch_sessions() -> None:
    """Phase 3: a live session must always have a job waiting or running. This queues what is missing and pauses what cannot go on."""
    try:
        session_store.watch_sessions()
    except Exception as exc:  # noqa: BLE001
        with sync_session() as session:
            store.raise_alert(session, "warning", "session_watch_failed", None, f"The session watchdog failed: {type(exc).__name__}: {exc}"[:500])


async def _run_due(session, sink) -> None:
    from app.cm.gateway import open_gateway
    from app.core.errors import FatalError

    async with AsyncExitStack() as stack:
        try:
            gw = await stack.enter_async_context(open_gateway())
        except FatalError as exc:
            sink("critical", "channel_bot_token_missing", None, str(exc)[:500])
            return
        handlers = {**flow.make_handlers(channel_store.repo_session, gw, store.now_utc),
                    **group_flow.make_handlers(group_store.repo_session, gw, store.now_utc),
                    **session_flow.make_handlers(session_store.repo_session, gw, store.now_utc),
                    **class_flow.make_handlers(class_store.repo_session, gw, store.now_utc),
                    **assign_flow.make_handlers(class_store.repo_session, gw, store.now_utc),
                    **sound_flow.make_handlers(sound_store.repo_session, gw, store.now_utc),
                    **test_flow.make_handlers(class_store.repo_session, gw, store.now_utc),
                    **report_flow.make_handlers(class_store.repo_session, gw, store.now_utc),      # Phase 8: reports and leaderboards
                    **retention_flow.make_handlers(class_store.repo_session, gw, store.now_utc)}   # Phase 8: retention and deletion      # Phase 7: the mock tests and examinations      # Phase 6: the Sound of the Day lesson in the group      # Phase 5: the take-away, its review and the private results
        # Phase 2: every job that belongs to a group passes the gate first, so a removed, disconnected, switched-off or
        # not-ready group runs nothing (the job is cancelled with the reason, not failed).
        _reconcile_sound_lessons()                        # Phase 6: a finished sound lesson leaves its progress behind before the next one opens
        await _sweep_tests(gw)                            # Phase 7: timers, windows and releases, before the jobs run
        await _reconcile_classes(gw)                      # before the jobs run: a lock nobody holds is queued for unlocking in this same minute
        if store.now_utc().minute % 5 == 0:                # Phase 9: the live indicators, every five minutes; a failing sweep must never stop the jobs
            try:
                from app.cm import health_store
                from app.core.kv import get_kv

                await health_store.run_sweep(gw, gw.pacer.kv if hasattr(gw, "pacer") else get_kv())
            except Exception as exc:  # noqa: BLE001
                sink("warning", "health_sweep_failed", None, f"The health sweep failed: {type(exc).__name__}: {str(exc)[:300]}")
        await jobs.run_due(store.SqlJobStore(session), sink, store.now_utc(), handlers=handlers,
                           gate=group_flow.job_gate(group_store.group_lookup))


@task("cm.purge_updates")
def purge_updates(payload: dict) -> None:
    with sync_session() as session:
        store.purge_updates(session)
        class_store.purge_feedback_counts(session)        # Phase 4: the daily-cap counters older than two days
        session.commit()
