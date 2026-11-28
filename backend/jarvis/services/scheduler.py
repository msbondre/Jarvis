"""The reminder scheduler: wakes every few seconds, finds reminders whose time has come, and notifies.

Per due reminder it
  1. claims it in the database (atomically, so it fires exactly once - even across restarts),
  2. publishes a `reminder_due` event to every open JARVIS window (shown as an alert, chime, optionally spoken),
  3. raises a Windows notification (so it still reaches you with no window open).
A reminder that came due while JARVIS was not running fires at the next start and is flagged `late`.
"""

import asyncio
import logging
from collections import deque
from collections.abc import Callable
from datetime import datetime

from jarvis.core.timeutil import from_db, utcnow
from jarvis.services.events import EventBus
from jarvis.services.tasks import TaskService
from jarvis.services.toast import Notifier

logger = logging.getLogger("jarvis.scheduler")


class ReminderScheduler:
    def __init__(
        self,
        tasks: TaskService,
        bus: EventBus,
        notifier: Notifier | None,
        poll_seconds: float = 10.0,
        late_seconds: float = 120.0,
        clock: Callable[[], datetime] = utcnow,
    ):
        self._tasks, self._bus, self._notifier = tasks, bus, notifier
        self._poll, self._late, self._clock = poll_seconds, late_seconds, clock
        self.recent: deque[int] = deque(maxlen=5)  # ids of the last reminders fired ("snooze that" refers to these)
        self.running = False
        self.fired_total = 0
        self.last_tick: datetime | None = None

    def tick(self) -> list[dict]:
        """Fire everything due right now. Safe to call at any time (the loop calls it; tests call it directly)."""
        fired: list[dict] = []
        now = self._clock()
        self.last_tick = now
        for t in self._tasks.due_for_notification():
            if not self._tasks.mark_notified(t.id):
                continue  # someone else claimed it
            overdue_by = (now - from_db(t.remind_at)).total_seconds() if t.remind_at else 0
            late = overdue_by > self._late
            event = {"type": "reminder_due", "task": self._tasks.get(t.id).to_dict(now), "late": late}
            delivered = self._bus.publish(event)
            self.recent.append(t.id)
            self.fired_total += 1
            if self._notifier is not None:
                try:
                    self._notifier.notify("JARVIS reminder" + (" (overdue)" if late else ""), t.title)
                except Exception as exc:  # a failing toast must never stop the other reminders
                    logger.warning("notification failed: %s", type(exc).__name__)
            logger.info("reminder #%s fired (windows=%d, late=%s)", t.id, delivered, late)
            fired.append(event)
        return fired

    async def run(self) -> None:
        self.running = True
        logger.info("reminder scheduler started (every %.1fs)", self._poll)
        try:
            while True:
                try:
                    self.tick()
                except Exception:  # never let one bad tick kill the scheduler
                    logger.exception("scheduler tick failed")
                await asyncio.sleep(self._poll)
        finally:
            self.running = False
            logger.info("reminder scheduler stopped")
