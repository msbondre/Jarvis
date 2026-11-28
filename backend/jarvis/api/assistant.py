"""Memory, tasks/reminders, saved conversations, live events and assistant status.

Destructive bulk operations (delete everything) require an explicit `confirm=true`; single deletes are what a UI
button does after its own confirmation dialog.
"""

import asyncio
import json
import time
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from jarvis.core import lifecycle
from jarvis.core.errors import ConfirmationRequiredError, InvalidInputError, NotFoundError
from jarvis.core.timeutil import utcnow
from jarvis.services.memory import CATEGORIES

router = APIRouter(tags=["assistant"])


def _confirm(confirm: bool, what: str) -> None:
    if not confirm:
        raise ConfirmationRequiredError(f"This permanently deletes {what}. Repeat the request with confirm=true to proceed.")


# ===================================================================== memory
class MemoryIn(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    category: str | None = None
    source: Literal["manual", "suggested"] = "manual"
    allow_sensitive: bool = False  # the user explicitly chose to store something health-related


class MemoryPatch(BaseModel):
    text: str | None = Field(default=None, min_length=1, max_length=2000)
    category: str | None = None
    allow_sensitive: bool = False


def _memories(request: Request):
    svc = request.app.state.memory
    if svc is None:
        raise InvalidInputError("Memory is turned off (JARVIS_MEMORY_ENABLED=false).")
    return svc


@router.get("/memories")
async def list_memories(request: Request, q: str | None = None, category: str | None = None, limit: int = Query(200, ge=1, le=1000), offset: int = Query(0, ge=0)) -> dict:
    svc = _memories(request)
    if category and category not in CATEGORIES:
        raise InvalidInputError(f"category must be one of: {', '.join(CATEGORIES)}.")
    return {"items": [m.to_dict() for m in svc.find(category=category, q=q, limit=limit, offset=offset)], "count": svc.count(), "categories": list(CATEGORIES)}


@router.get("/memories/export")
async def export_memories(request: Request) -> dict:
    return {"exported_at": utcnow().isoformat(), "memories": _memories(request).export()}


@router.post("/memories", status_code=201)
async def add_memory(body: MemoryIn, request: Request) -> dict:
    r = _memories(request).add(body.text, source=body.source, category=body.category, allow_sensitive=body.allow_sensitive)
    return {"status": r.status, "memory": r.memory.to_dict(), "previous": r.previous}


@router.patch("/memories/{memory_id}")
async def edit_memory(memory_id: int, body: MemoryPatch, request: Request) -> dict:
    return _memories(request).update(memory_id, text=body.text, category=body.category, allow_sensitive=body.allow_sensitive).to_dict()


@router.delete("/memories/{memory_id}")
async def delete_memory(memory_id: int, request: Request) -> dict:
    return {"deleted": _memories(request).delete(memory_id).to_dict()}


@router.delete("/memories")
async def delete_all_memories(request: Request, confirm: bool = False) -> dict:
    svc = _memories(request)
    _confirm(confirm, "every saved memory")
    return {"deleted": svc.delete_all()}


# ===================================================================== tasks & reminders
class TaskIn(BaseModel):
    kind: Literal["task", "reminder"] = "task"
    title: str = Field(min_length=1, max_length=400)
    notes: str = Field(default="", max_length=4000)
    due: datetime | None = Field(default=None, description="ISO date-time. Without an offset it is the user's local time.")
    notify: bool | None = None


class TaskPatch(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=400)
    notes: str | None = Field(default=None, max_length=4000)
    due: datetime | None = None  # send `null` explicitly to clear the date
    notify: bool | None = None
    status: Literal["open", "done"] | None = None


class SnoozeIn(BaseModel):
    minutes: float | None = Field(default=None, gt=0, le=60 * 24 * 30)
    until: datetime | None = None


def _tasks(request: Request):
    svc = request.app.state.tasks
    if svc is None:
        raise InvalidInputError("Tasks and reminders are turned off (JARVIS_REMINDERS_ENABLED=false).")
    return svc


@router.get("/tasks")
async def list_tasks(
    request: Request, kind: Literal["task", "reminder"] | None = None, status: Literal["open", "done"] | None = None,
    q: str | None = None, overdue: bool | None = None, limit: int = Query(300, ge=1, le=1000),
) -> dict:
    svc = _tasks(request)
    now = svc.now()
    return {"items": [t.to_dict(now) for t in svc.find(kind=kind, status=status, q=q, overdue=overdue, limit=limit)], "counts": svc.counts(), "now": now.isoformat()}


@router.post("/tasks", status_code=201)
async def add_task(body: TaskIn, request: Request) -> dict:
    svc = _tasks(request)
    return svc.add(body.kind, body.title, due=body.due, notes=body.notes, notify=body.notify).to_dict(svc.now())


@router.patch("/tasks/{task_id}")
async def edit_task(task_id: int, body: TaskPatch, request: Request) -> dict:
    svc = _tasks(request)
    fields = body.model_fields_set
    task = svc.get(task_id)
    if fields & {"title", "notes", "due", "notify"}:
        kw = {k: getattr(body, k) for k in ("title", "notes", "notify") if k in fields and getattr(body, k) is not None}
        if "due" in fields:
            kw["due"] = body.due
        task = svc.update(task_id, **kw)
    if body.status == "done":
        task = svc.complete(task_id)
    elif body.status == "open":
        task = svc.reopen(task_id)
    return task.to_dict(svc.now())


@router.post("/tasks/{task_id}/snooze")
async def snooze_task(task_id: int, request: Request, body: SnoozeIn | None = None) -> dict:
    svc = _tasks(request)
    body = body or SnoozeIn()
    return svc.snooze(task_id, until=body.until, minutes=body.minutes or 10).to_dict(svc.now())


@router.delete("/tasks/{task_id}")
async def delete_task(task_id: int, request: Request) -> dict:
    svc = _tasks(request)
    return {"deleted": svc.delete(task_id).to_dict(svc.now())}


@router.delete("/tasks")
async def clear_completed(request: Request, kind: Literal["task", "reminder"] | None = None, confirm: bool = False) -> dict:
    """Removes finished items only (open tasks are never deleted in bulk)."""
    svc = _tasks(request)
    _confirm(confirm, "all completed items")
    return {"deleted": svc.delete_completed(kind)}


# ===================================================================== conversations
class RenameIn(BaseModel):
    title: str = Field(min_length=1, max_length=120)


def _conversations(request: Request):
    svc = request.app.state.conversations
    if svc is None:
        raise InvalidInputError("Saving conversations is turned off (JARVIS_HISTORY_ENABLED=false).")
    return svc


@router.get("/conversations")
async def list_conversations(request: Request, limit: int = Query(200, ge=1, le=1000)) -> dict:
    svc = request.app.state.conversations
    return {"enabled": svc is not None, "items": svc.summaries(limit) if svc else []}


@router.get("/conversations/{conversation_id}")
async def get_conversation(conversation_id: str, request: Request) -> dict:
    return _conversations(request).get(conversation_id)


@router.patch("/conversations/{conversation_id}")
async def rename_conversation(conversation_id: str, body: RenameIn, request: Request) -> dict:
    return _conversations(request).rename(conversation_id, body.title)


@router.delete("/conversations/{conversation_id}")
async def delete_conversation(conversation_id: str, request: Request) -> dict:
    if not _conversations(request).delete(conversation_id):
        raise NotFoundError("That conversation isn't saved.")
    return {"deleted": conversation_id}


@router.delete("/conversations")
async def delete_all_conversations(request: Request, confirm: bool = False) -> dict:
    svc = _conversations(request)
    _confirm(confirm, "every saved conversation")
    return {"deleted": svc.delete_all()}


# ===================================================================== live events (reminders)
def _sse(payload: dict) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


@router.get("/events")
async def events(request: Request) -> StreamingResponse:
    """Server-Sent Events for open windows: `reminder_due`, `test_notification`, and a `ready` hello."""
    bus = request.app.state.bus
    queue = bus.subscribe()

    async def stream() -> AsyncIterator[str]:
        try:
            yield _sse({"type": "ready"})
            quiet = 0
            while not lifecycle.shutting_down.is_set():  # ends by itself when JARVIS is asked to stop
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=1)
                    quiet = 0
                    yield _sse(event)
                except asyncio.TimeoutError:
                    quiet += 1
                    if quiet >= 15:  # a comment line every ~15 s keeps proxies and the browser from giving up on the stream
                        quiet = 0
                        yield ": keep-alive\n\n"
        finally:
            bus.unsubscribe(queue)

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ===================================================================== status & notification test
@router.get("/assistant")
async def assistant_status(request: Request) -> dict:
    st = request.app.state
    s = st.settings
    sched, toaster = st.scheduler, st.toaster
    return {
        "memory": {"enabled": st.memory is not None, "count": st.memory.count() if st.memory else 0, "learning": s.memory_learning},
        "history": {"enabled": st.conversations is not None, "count": st.conversations.count() if st.conversations else 0},
        "tasks": {"enabled": st.tasks is not None, "counts": st.tasks.counts() if st.tasks else None},
        "scheduler": {
            "running": bool(sched and sched.running), "poll_seconds": s.reminder_poll_seconds,
            "fired_total": sched.fired_total if sched else 0, "last_tick": sched.last_tick.isoformat() if sched and sched.last_tick else None,
            "open_windows": st.bus.subscribers,
        },
        "notifications": {
            "windows": {"supported": toaster.supported(), "enabled": toaster.enabled, "last_result": toaster.last},
            "in_app": True,
        },
    }


@router.post("/assistant/test-notification")
async def test_notification(request: Request) -> dict:
    """Really raises a Windows notification and an in-app one, and reports what happened (nothing is assumed)."""
    st = request.app.state
    delivered = st.bus.publish({"type": "test_notification", "message": "This is a test notification from JARVIS."})
    ok = None
    if st.toaster.active:
        ok = await asyncio.to_thread(st.toaster.send, "JARVIS test", "If you can read this, notifications work.")
    return {
        "in_app": {"windows_reached": delivered},
        "windows": {"attempted": st.toaster.active, "ok": ok, "error": st.toaster.last.get("error"), "supported": st.toaster.supported(), "at": time.time()},
    }
