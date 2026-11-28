"""A tiny in-process publish/subscribe bus: the reminder scheduler publishes, each open JARVIS window (a
Server-Sent-Events connection to /api/events) subscribes. Nothing is stored: a window that is closed when a
reminder fires simply doesn't see the event, which is why a due reminder is *also* a persistent state
(overdue, in the list) and a Windows notification, not just a message on this bus."""

import asyncio
import logging
from typing import Any

logger = logging.getLogger("jarvis.events")


class EventBus:
    def __init__(self, queue_size: int = 100):
        self._subs: set[asyncio.Queue[dict[str, Any]]] = set()
        self._size = queue_size

    @property
    def subscribers(self) -> int:
        return len(self._subs)

    def subscribe(self) -> "asyncio.Queue[dict[str, Any]]":
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(self._size)
        self._subs.add(q)
        return q

    def unsubscribe(self, q: "asyncio.Queue[dict[str, Any]]") -> None:
        self._subs.discard(q)

    def publish(self, event: dict[str, Any]) -> int:
        """Deliver to every subscriber (call from the event loop). Returns how many received it."""
        delivered = 0
        for q in list(self._subs):
            try:
                q.put_nowait(event)
                delivered += 1
            except asyncio.QueueFull:  # a stuck window must never block the rest: drop its oldest event
                try:
                    q.get_nowait()
                    q.put_nowait(event)
                    delivered += 1
                except (asyncio.QueueEmpty, asyncio.QueueFull):
                    pass
        return delivered
