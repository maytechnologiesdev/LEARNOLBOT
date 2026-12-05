"""The failure-drill harness (Phase 9). Not a test file: tests/test_cm9_drills_pure.py uses it.

A drill answers one question: "if the server is stopped at THIS moment, what does the restart leave behind?" It does not guess the moments. It counts
every call the bot makes to Telegram in one clean run (a message, a poll, a permissions change, a rights check...) and then, for every one of them, runs the
whole scenario again from the start and kills the process

  before  the call: Telegram never received it,                      (the lock was saved but never applied, the message was never sent)
  after   the call: Telegram DID receive it, the process died before it could write that down.   (the group is locked, the message is out)

The kill is a BaseException, so no `except Exception` in the flows or the job engine can swallow it: the job stays 'running' exactly as it does when the
operating system kills the worker. Then the restart is played as production plays it: the lease runs out, `jobs.recover_stuck` gives the job back, and the
one-minute ticks (planner, reconciler, job engine) carry on until nothing is left to do. The scenario's own checks decide whether the result is acceptable.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta

from app.cm import constants as C
from app.cm import jobs


class ProcessKilled(BaseException):
    """The process died here. Deliberately not an Exception."""


@dataclass
class Kill:
    at: int | None = None            # the number of the call to die on (1 = the first); None = never
    mode: str = "before"             # 'before' or 'after' that call
    armed: bool = True
    calls: int = 0
    where: str = ""                  # the name of the call it died on, for the failure message
    fired: bool = False

    def hit(self, name: str, phase: str) -> None:
        if not self.armed or self.fired:
            return
        if phase == "before":
            self.calls += 1
        if self.at is not None and self.calls == self.at and phase == self.mode:
            self.fired, self.where = True, f"{phase} {name} (call {self.at})"
            raise ProcessKilled(self.where)


class KillingGateway:
    """Wraps a fake Telegram. Every async method is a point where the process can die; plain attributes (the lists a test reads) pass through."""

    def __init__(self, inner, kill: Kill):
        self._inner, self.kill = inner, kill

    def __getattr__(self, name):
        attr = getattr(self._inner, name)
        if not callable(attr):
            return attr

        async def call(*a, **k):
            self.kill.hit(name, "before")
            result = await attr(*a, **k)
            self.kill.hit(name, "after")
            return result

        return call


@dataclass
class Report:
    name: str
    points: int = 0
    runs: int = 0
    killed_runs: int = 0
    problems: list[str] = field(default_factory=list)

    def summary(self) -> str:
        return f"{self.name}: {self.points} kill points x 2, {self.runs} runs ({self.killed_runs} really interrupted), {len(self.problems)} problem(s)"


def restart(now_set: Callable, now_get: Callable, store, sink, seconds: int = C.JOB_LEASE_SECONDS + 1) -> int:
    """A new process starts after `seconds` (the lease of a job the dead process held has run out) and recovers the jobs it left 'running'."""
    now_set(now_get() + timedelta(seconds=seconds))
    return jobs.recover_stuck(store, sink, now_get())


def run_drill(name: str, build: Callable, play: Callable, settle: Callable, check: Callable, now_set: Callable, now_get: Callable,
              modes=("before", "after"), only: Callable[[str], bool] | None = None) -> Report:
    """build() -> a world with `.kill` (a Kill), `.repo` and `.sink`. play(w) runs the scenario and may be killed. settle(w) carries on until nothing is left.
    check(w, clean, killed, where) -> list of problems for one run, `clean` being what the uninterrupted run left behind."""
    report = Report(name)
    clean_w = build()
    clean_w.kill.at = None
    play(clean_w)
    report.points = clean_w.kill.calls                      # every call of a whole uninterrupted scenario: `play` must run it to the very end
    clean_w.kill.armed = False
    settle(clean_w)
    clean = clean_w
    bad = check(clean_w, clean, False, "no kill")
    report.problems += [f"the clean run itself: {p}" for p in bad]
    for k in range(1, report.points + 1):
        for mode in modes:
            w = build()
            w.kill.at, w.kill.mode = k, mode
            killed = False
            try:
                play(w)
            except ProcessKilled:
                killed = True
            report.runs += 1
            report.killed_runs += 1 if killed else 0
            where = w.kill.where or "never reached"
            w.kill.armed = False                                  # the new process is a new process: no more kills
            if killed:
                restart(lambda v: now_set(w, v), lambda: now_get(w), w.repo.jobs, w.sink)
            try:
                settle(w)
                problems = check(w, clean, killed, where)
            except Exception as exc:  # noqa: BLE001  a crash of the restart itself is the worst finding there is
                problems = [f"the restart itself failed: {type(exc).__name__}: {exc}"]
            report.problems += [f"[{where}] {p}" for p in problems]
    return report


def duplicates(delivered: list[str], clean: list[str]) -> list[str]:
    """Texts that reached Telegram more often than in the uninterrupted run: a message that went out twice."""
    have, ok = Counter(delivered), Counter(clean)
    return sorted(t[:70] for t, n in have.items() if n > max(1, ok[t]))
