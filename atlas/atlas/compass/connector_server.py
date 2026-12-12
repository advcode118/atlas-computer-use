"""Remote Compass connector: streamable HTTP, bearer auth, no model calls.

An MCP client does the reasoning. These tools open pages, replay saved skills, and
read the local memory store. The process exits if COMPASS_MCP_TOKEN is empty.
"""
from __future__ import annotations

import os
import secrets
import time
from collections import deque
from pathlib import Path
from typing import Annotated, Any

from pydantic import Field

from .connector import Connector, PlaywrightPort
from .memory_store import MemoryStore

try:  # MCP 2.x
    from mcp.server.mcpserver import MCPServer as _ServerClass
except ImportError:  # pragma: no cover - MCP 1.x
    from mcp.server.fastmcp import FastMCP as _ServerClass  # type: ignore[no-redef]


class RateLimiter:
    """A fixed window per bearer token. The token itself is the key and is not logged."""

    def __init__(self, per_minute: int):
        self.per_minute = per_minute
        self._hits: dict[str, deque[float]] = {}

    def allow(self, token: str) -> bool:
        now = time.monotonic()
        hits = self._hits.setdefault(token, deque())
        while hits and now - hits[0] > 60:
            hits.popleft()
        if len(hits) >= self.per_minute:
            return False
        hits.append(now)
        return True


class BearerGate:
    """Reject missing or wrong bearer tokens before the MCP app sees the request."""

    def __init__(self, app: Any, token: str, limiter: RateLimiter):
        self.app = app
        self._token = token
        self._limiter = limiter

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        header = ""
        for key, value in scope.get("headers") or []:
            if key.lower() == b"authorization":
                header = value.decode("latin1")
                break
        supplied = header[7:].strip() if header.lower().startswith("bearer ") else ""
        if not supplied or len(supplied) != len(self._token) or not secrets.compare_digest(supplied, self._token):
            await _http(send, 401, b'{"ok":false,"error":"unauthorized"}', b"Bearer")
            return
        if not self._limiter.allow(supplied):
            await _http(send, 429, b'{"ok":false,"error":"rate limit"}', b"")
            return
        await self.app(scope, receive, send)


def create_server(connector: Connector) -> Any:
    """Nine tools. Each one returns a small dict and catches its own failures."""
    server = _ServerClass("compass-connector")

    def session_open(url: Annotated[str, Field(description="http(s) address to open. No checkout or payment URL.")]) -> dict[str, Any]:
        return connector.session_open(url)

    def page_read(session_id: Annotated[str, Field(description="Session id from session_open.")]) -> dict[str, Any]:
        return connector.page_read(session_id)

    def page_act(
        session_id: Annotated[str, Field(description="Session id from session_open.")],
        action: Annotated[str, Field(description="click, type, select, navigate, wait, or close.")],
        ref: Annotated[str, Field(description="Element ref such as e3 from the latest view.")] = "",
        text: Annotated[str, Field(description="Text to type, or text to wait for.")] = "",
        url: Annotated[str, Field(description="Address for navigate.")] = "",
        option: Annotated[str, Field(description="Option label for select.")] = "",
    ) -> dict[str, Any]:
        return connector.page_act(session_id, action, ref=ref, text=text, url=url, option=option)

    def save_skill(
        session_id: Annotated[str, Field(description="Open session whose site owns the skill.")],
        name: Annotated[str, Field(description="Short skill name.")],
        intent: Annotated[str, Field(description="What questions this skill can answer, in words.")],
        inputs: Annotated[list[dict[str, Any]], Field(description="Slots: [{name}]. Steps use {{name}}.")],
        steps: Annotated[list[dict[str, Any]], Field(description="One goto, then click, type, select or wait. Navigation only.")],
        skill_id: Annotated[str, Field(description="Set to append a new version of an existing skill.")] = "",
    ) -> dict[str, Any]:
        return connector.save_skill(session_id=session_id, name=name, intent=intent, inputs=inputs, steps=steps, skill_id=skill_id)

    def find_skill(
        site: Annotated[str, Field(description="Host name, for example quotes.toscrape.com.")],
        intent: Annotated[str, Field(description="The question, including a reworded one.")],
    ) -> dict[str, Any]:
        return connector.find_skill(site, intent)

    def run_skill(
        skill_id: Annotated[str, Field(description="Skill id from find_skill or save_skill.")],
        inputs: Annotated[dict[str, str], Field(description="Slot values for this question. Required for every slot.")],
    ) -> dict[str, Any]:
        return connector.run_skill(skill_id, inputs)

    def get_site_map(site: Annotated[str, Field(description="Host name.")]) -> dict[str, Any]:
        return connector.get_site_map(site)

    def report_failure(
        site: Annotated[str, Field(description="Host name.")],
        intent: Annotated[str, Field(description="Question that failed.")],
        reason: Annotated[str, Field(description="Why the answer was not used.")],
    ) -> dict[str, Any]:
        return connector.report_failure(site, intent, reason)

    def trace_get(trace_id: Annotated[str, Field(description="Trace id from run_skill.")]) -> dict[str, Any]:
        return connector.trace_get(trace_id)

    tools = [
        (session_open, "session_open", "Open a page and return a compact view with element refs. No raw HTML."),
        (page_read, "page_read", "Re-read the open page. Returns the same compact view."),
        (page_act, "page_act", "Click, type, select, navigate, wait, or close. Close ends the session. Refuses purchases and bookings."),
        (save_skill, "save_skill", "Save the steps for this site as a versioned skill. Inputs are {{slots}}. Does not store an answer."),
        (find_skill, "find_skill", "Find saved skills for a site and a question. Does not run them and does not guess an answer."),
        (run_skill, "run_skill", "Navigate with new inputs. On unsure, verify in the returned live session or browse normally."),
        (get_site_map, "get_site_map", "Latest remembered pages, skill names, and up to five recent failures for a site."),
        (report_failure, "report_failure", "Record a known failure or an unsure case for a site."),
        (trace_get, "trace_get", "Fetch one run trace by id. The body is capped."),
    ]
    for fn, name, description in tools:
        try:
            server.add_tool(fn, name=name, description=description, structured_output=True)
        except TypeError:  # pragma: no cover - FastMCP 1.x
            server.add_tool(fn, name=name, description=description)
    return server


def build_app(connector: Connector, token: str, *, per_minute: int = 60):
    """Starlette app: /health is open, /mcp requires the bearer token."""
    from contextlib import asynccontextmanager

    from starlette.applications import Starlette
    from starlette.responses import JSONResponse
    from starlette.routing import Mount, Route

    if not token:
        raise RuntimeError("COMPASS_MCP_TOKEN is empty")
    inner = create_server(connector).streamable_http_app(streamable_http_path="/mcp", json_response=True, stateless_http=True)
    gated = BearerGate(inner, token, RateLimiter(per_minute))

    @asynccontextmanager
    async def lifespan(_app):
        # The MCP session manager starts in the inner app's lifespan. Mounting it
        # does not start that lifespan on its own.
        async with inner.router.lifespan_context(inner):
            yield

    async def health(_request):
        return JSONResponse({"ok": True})

    return Starlette(routes=[Route("/health", health), Mount("/", app=gated)], lifespan=lifespan)


def main() -> None:
    token = os.environ.get("COMPASS_MCP_TOKEN") or ""
    if not token:
        raise SystemExit("COMPASS_MCP_TOKEN is required")
    path = Path(os.environ.get("COMPASS_MCP_MEMORY") or (Path.home() / ".atlas" / "compass-memory.sqlite"))
    store = MemoryStore(path)
    connector = Connector(
        store, PlaywrightPort(),
        ttl_s=float(os.environ.get("COMPASS_MCP_SESSION_TTL_S") or 120),
    )
    app = build_app(connector, token, per_minute=int(os.environ.get("COMPASS_MCP_RATE_PER_MIN") or 60))
    import uvicorn

    uvicorn.run(
        app,
        host=os.environ.get("COMPASS_MCP_HOST") or "127.0.0.1",
        port=int(os.environ.get("COMPASS_MCP_PORT") or 8000),
        log_level="info",
    )


async def _http(send, status: int, body: bytes, challenge: bytes) -> None:
    headers = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]
    if challenge:
        headers.append((b"www-authenticate", challenge))
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


if __name__ == "__main__":  # pragma: no cover
    main()
