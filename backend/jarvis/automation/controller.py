"""Runs automation one at a time, reports progress, and can be stopped at once.

Every run (a single action or a multi-step workflow) is a Run with numbered steps. Progress is published to every open
JARVIS window as `automation` events, and each step is written to the audit log (what was done, never typed text).
Stop sets the run's abort flag (long operations check it between items) and cancels the background task.
"""

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from threading import Event
from typing import Any

logger = logging.getLogger("jarvis.automation")

PENDING, RUNNING, DONE, FAILED, SKIPPED, STOPPED = "pending", "running", "done", "failed", "skipped", "stopped"


@dataclass
class Step:
    label: str
    status: str = PENDING
    detail: str = ""


@dataclass
class Run:
    id: str
    title: str
    steps: list[Step]
    status: str = RUNNING  # running | done | failed | stopped
    abort: Event = field(default_factory=Event)
    task: asyncio.Task | None = None
    started: float = field(default_factory=time.time)
    ended: float | None = None

    def snapshot(self) -> dict:
        return {"id": self.id, "title": self.title, "status": self.status, "started": self.started, "ended": self.ended,
                "steps": [{"n": i + 1, "label": s.label, "status": s.status, "detail": s.detail} for i, s in enumerate(self.steps)]}


class AutomationController:
    def __init__(self, bus: Any = None, journal: Any = None):
        self._bus, self._journal = bus, journal
        self.current: Run | None = None
        self.last: Run | None = None

    @property
    def running(self) -> bool:
        return self.current is not None and self.current.status == RUNNING

    def begin(self, title: str, labels: list[str]) -> Run:
        if self.running:
            raise RuntimeError("busy")
        run = Run(uuid.uuid4().hex[:10], title, [Step(x) for x in labels])
        self.current = run
        self._publish(run)
        return run

    def step(self, run: Run, i: int, status: str, detail: str = "", tool: str = "", risk: str = "safe") -> None:
        run.steps[i].status, run.steps[i].detail = status, detail
        if self._journal is not None and tool and status in (DONE, FAILED, STOPPED):
            try:
                self._journal.log(tool, risk, status, f"{run.steps[i].label}" + (f": {detail}" if detail and status != DONE else ""), run.id)
            except Exception:  # the audit log must never break the action
                logger.warning("could not write the automation log")
        self._publish(run)

    def finish(self, run: Run, status: str) -> None:
        run.status, run.ended = status, time.time()
        for s in run.steps:
            if s.status in (PENDING, RUNNING):
                s.status = SKIPPED if status != STOPPED else STOPPED
        self.last = run
        if self.current is run:
            self.current = None
        self._publish(run)

    def stop(self) -> Run | None:
        """The emergency stop: ends the current run immediately. Safe to call at any time, from any thread of control."""
        run = self.current
        if run is None or run.status != RUNNING:
            return None
        run.abort.set()
        if run.task is not None and run.task is not asyncio.current_task():
            run.task.cancel()
        self.finish(run, STOPPED)
        logger.info("automation stopped by the user")
        return run

    def _publish(self, run: Run) -> None:
        if self._bus is not None:
            self._bus.publish({"type": "automation", "run": run.snapshot()})
