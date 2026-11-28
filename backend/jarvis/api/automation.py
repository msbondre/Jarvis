"""Computer-control status, the emergency Stop, and the audit log."""

from fastapi import APIRouter, Query, Request

router = APIRouter(tags=["automation"])


@router.get("/automation")
async def automation_status(request: Request) -> dict:
    hub = request.app.state.automation
    s = request.app.state.settings
    c = hub.controller
    return {
        "enabled": s.automation_enabled,
        "browser": {"enabled": s.automation_browser, "open": hub.browser.is_open, "allow_local_urls": s.automation_allow_local_urls},
        "desktop_input": {"enabled": s.automation_desktop, "reason": hub.disabled("desktop")},
        "folders": [str(p) for p in hub.guard.roots],
        "running": c.running,
        "current": c.current.snapshot() if c.current else None,
        "last": c.last.snapshot() if c.last else None,
    }


@router.post("/automation/stop")
async def automation_stop(request: Request) -> dict:
    """The emergency stop: ends whatever automation is running right now (and is safe to press when nothing is)."""
    run = request.app.state.automation.controller.stop()
    return {"stopped": run is not None, "run": run.snapshot() if run else None}


@router.get("/automation/log")
async def automation_log(request: Request, limit: int = Query(50, ge=1, le=500)) -> dict:
    """What JARVIS did on the computer: tool, risk class, outcome and a short summary. Never typed text or file contents."""
    return {"items": request.app.state.automation.journal.recent(limit)}
