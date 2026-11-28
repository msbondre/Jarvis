"""Tool discovery and optional integrations (internet search settings, Google connection).

Secrets never appear here: the status shows only whether Google is configured/connected, never a token or the client secret.
"""

import html

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from jarvis.core.errors import InvalidInputError
from jarvis.tools.base import ToolError

router = APIRouter(tags=["tools"])


@router.get("/tools")
async def list_tools(request: Request) -> dict:
    """Every tool JARVIS can use, its permission level, and whether it can run right now (and why not)."""
    agent = request.app.state.agent
    if agent is None:
        return {"enabled": False, "tools": []}
    return {"enabled": True, "tools": request.app.state.registry.describe(agent.context())}


@router.get("/integrations")
async def integrations(request: Request) -> dict:
    s = request.app.state.settings
    return {
        "web": {"mode": s.web_search, "providers": s.web_providers, "searxng": bool(s.searxng_url)},
        "google": request.app.state.google.status(),
        "files": {"roots": [str(p) for p in _roots(request)]},
    }


def _roots(request: Request):
    from jarvis.tools.base import ToolContext
    from jarvis.tools.builtin import search_roots

    return search_roots(ToolContext(request.app.state.settings))


@router.post("/integrations/google/connect")
async def google_connect(request: Request) -> dict:
    """Returns the Google sign-in address. The user approves access on Google's own page: JARVIS never sees a password."""
    try:
        return {"auth_url": request.app.state.google.begin()}
    except ToolError as exc:
        raise InvalidInputError(str(exc)) from exc


_PAGE = """<!doctype html><meta charset="utf-8"><title>JARVIS</title>
<body style="font:16px system-ui;background:#04070d;color:#e7eef9;display:grid;place-items:center;height:100vh;margin:0">
<div style="max-width:420px;padding:24px;border:1px solid #1f3a5f;border-radius:14px;background:#09111f"><h2 style="margin-top:0">{title}</h2><p>{body}</p></div></body>"""


@router.get("/integrations/google/callback", include_in_schema=False)
async def google_callback(request: Request, code: str = "", state: str = "", error: str = "") -> HTMLResponse:
    if error or not code:
        return HTMLResponse(_PAGE.format(title="Google was not connected", body=html.escape("Access was not granted, so nothing was connected. You can close this window.")), status_code=400)
    try:
        await request.app.state.google.complete(code, state)
    except ToolError as exc:
        return HTMLResponse(_PAGE.format(title="Google was not connected", body=html.escape(str(exc))), status_code=400)
    return HTMLResponse(_PAGE.format(title="Google is connected", body="JARVIS can now read your calendar and unread mail, and add calendar events after you confirm each one. You can close this window."))


@router.delete("/integrations/google")
async def google_disconnect(request: Request) -> dict:
    await request.app.state.google.disconnect()
    return {"disconnected": True}
