"""Compass v1 MCP server for Claude Code, Cursor, Codex, Grok Bot, and any MCP client.

Model-free by default (zero LLM calls inside the server, no API keys required):
- Exposes PR #205's 9 browser + SQLite skill connector tools (`session_open`, `page_read`,
  `page_act`, `save_skill`, `find_skill`, `run_skill`, `get_site_map`, `report_failure`,
  `trace_get`).
- Also exposes `compass_stats`, plus optional `compass_run` when `--enable-llm` is passed.
- Runs over stdio by default (`compass-mcp`), or streamable HTTP with bearer auth and
  rate limiting (`compass-mcp --http --port 8765`).
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
from typing import Annotated, Any

from pydantic import Field

from atlas.compass.connector import Connector, PlaywrightPort
from atlas.compass.connector_server import BearerGate, RateLimiter
from atlas.compass.memory_store import MemoryStore
from compass.store import CompassStore, default_db_path


def _default_mcp_memory_path(db_path: Path) -> Path:
    return db_path.with_name(f"{db_path.stem}-mcp.sqlite")


def build_mcp(
    connector: Connector,
    store: CompassStore,
    *,
    enable_llm: bool = False,
    model: str = "gpt-6.1-sol",
):
    """Build the FastMCP/MCPServer exposing Compass v1 tools."""
    try:
        from mcp.server.mcpserver import MCPServer

        mcp = MCPServer("Compass")
    except ImportError:
        from mcp.server.fastmcp import FastMCP  # type: ignore[import-not-found]

        mcp = FastMCP("Compass")

    def _safe(fn, *args, **kwargs) -> dict[str, Any]:
        try:
            return fn(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    @mcp.tool(structured_output=True)
    def session_open(url: Annotated[str, Field(description="Public HTTP(S) URL to open in a browser session")]) -> dict[str, Any]:
        """Open a public read-only page and return a compact view with clickable element refs."""
        return _safe(connector.session_open, url)

    @mcp.tool(structured_output=True)
    def page_read(session_id: Annotated[str, Field(description="Active session_id from session_open")]) -> dict[str, Any]:
        """Read the current live state of an open browser session."""
        return _safe(connector.page_read, session_id)

    @mcp.tool(structured_output=True)
    def page_act(
        session_id: Annotated[str, Field(description="Active session_id")],
        action: Annotated[str, Field(description="One of: click, type, select, navigate, wait, close")],
        ref: Annotated[str, Field(description="Element ref like e1 for click/type/select")] = "",
        text: Annotated[str, Field(description="Text to type (password fields are blocked)")] = "",
        url: Annotated[str, Field(description="Destination URL for navigate")] = "",
        option: Annotated[str, Field(description="Option label/value for select")] = "",
    ) -> dict[str, Any]:
        """Perform a safe read-only navigation action on an open session."""
        return _safe(connector.page_act, session_id, action, ref=ref, text=text, url=url, option=option)

    @mcp.tool(structured_output=True)
    def save_skill(
        session_id: Annotated[str, Field(description="Active session_id on the target site")],
        name: Annotated[str, Field(description="Short skill name")],
        intent: Annotated[str, Field(description="What this skill looks up (never store answers)")],
        inputs: Annotated[list[dict[str, Any]], Field(description="Parameter slot definitions")],
        steps: Annotated[list[dict[str, Any]], Field(description="Replayable step list using {{slot}} templates")],
        skill_id: Annotated[str, Field(description="Optional existing skill_id to version")] = "",
    ) -> dict[str, Any]:
        """Save a reusable, versioned site skill to local SQLite memory (stores steps/slots, never answers)."""
        return _safe(connector.save_skill, session_id, name, intent, inputs, steps, skill_id=skill_id)

    @mcp.tool(structured_output=True)
    def find_skill(
        site: Annotated[str, Field(description="Site hostname, e.g. rubygems.org")],
        intent: Annotated[str, Field(description="Task or lookup intent to match")],
    ) -> dict[str, Any]:
        """Find saved reusable skills for a site ranked by relevance."""
        return _safe(connector.find_skill, site, intent)

    @mcp.tool(structured_output=True)
    def run_skill(
        skill_id: Annotated[str, Field(description="skill_id returned by find_skill or save_skill")],
        inputs: Annotated[dict[str, str], Field(description="Slot values for this live lookup")],
    ) -> dict[str, Any]:
        """Replay a saved skill on a fresh live page and return the live-verified answer with evidence, or unsure."""
        return _safe(connector.run_skill, skill_id, inputs)

    @mcp.tool(structured_output=True)
    def get_site_map(site: Annotated[str, Field(description="Site hostname")]) -> dict[str, Any]:
        """Return known page maps, learned skills, and recent failures for a site."""
        return _safe(connector.get_site_map, site)

    @mcp.tool(structured_output=True)
    def report_failure(
        site: Annotated[str, Field(description="Site hostname")],
        intent: Annotated[str, Field(description="Task intent that failed")],
        reason: Annotated[str, Field(description="Concise failure reason")],
    ) -> dict[str, Any]:
        """Record a navigation or extraction failure for a site."""
        return _safe(connector.report_failure, site, intent, reason)

    @mcp.tool(structured_output=True)
    def trace_get(trace_id: Annotated[str, Field(description="Trace ID from a prior run_skill call")]) -> dict[str, Any]:
        """Inspect one recorded execution trace by ID."""
        return _safe(connector.trace_get, trace_id)

    @mcp.tool(structured_output=True)
    def compass_stats() -> dict[str, Any]:
        """Return Compass local reuse hits, learned skills count, and estimated time & cost saved."""
        return {"ok": True, **store.stats()}

    if enable_llm:
        @mcp.tool(structured_output=True)
        def compass_run(
            task: Annotated[str, Field(description="Question or read-only lookup task")],
            start_url: Annotated[str, Field(description="Public starting URL")] = "",
        ) -> dict[str, Any]:
            """Run Compass v1 (replay -> cold skill -> Browser Use fallback) and return verified live answer + evidence."""
            from compass.engine import Compass

            eng = Compass(store=store, model=model)
            res = eng.run(task, start_url)
            return res.to_dict()

    return mcp


def build_http_app(
    connector: Connector,
    store: CompassStore,
    token: str,
    *,
    per_minute: int = 60,
    enable_llm: bool = False,
    model: str = "gpt-6.1-sol",
):
    """Build Starlette streamable-HTTP app with bearer auth & rate limiting (PR #205)."""
    from contextlib import asynccontextmanager

    from starlette.applications import Starlette
    from starlette.responses import JSONResponse
    from starlette.routing import Mount, Route

    if not token:
        raise ValueError("COMPASS_MCP_TOKEN (or --token) is required for HTTP mode")
    mcp = build_mcp(connector, store, enable_llm=enable_llm, model=model)
    mcp_app = mcp.streamable_http_app(streamable_http_path="/mcp", json_response=True, stateless_http=True)
    guarded = BearerGate(mcp_app, token, RateLimiter(per_minute))

    @asynccontextmanager
    async def lifespan(_app):
        async with mcp_app.router.lifespan_context(mcp_app):
            yield

    async def health(_request):
        return JSONResponse({"ok": True, "service": "compass-v1-mcp", "llm_enabled": enable_llm})

    return Starlette(routes=[Route("/health", health), Mount("/", app=guarded)], lifespan=lifespan)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="compass-mcp", description="Compass v1 MCP server (stdio by default, or --http).")
    parser.add_argument("--db", default="", help="Path to local SQLite DB (default: ~/.compass/compass.db)")
    parser.add_argument("--http", action="store_true", help="Serve streamable HTTP instead of stdio")
    parser.add_argument("--host", default=os.environ.get("COMPASS_MCP_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("COMPASS_MCP_PORT", "8765")))
    parser.add_argument("--token", default=os.environ.get("COMPASS_MCP_TOKEN", ""), help="Bearer token for --http mode")
    parser.add_argument("--rate-limit", type=int, default=int(os.environ.get("COMPASS_MCP_RATE_LIMIT", "60")))
    parser.add_argument(
        "--enable-llm",
        action="store_true",
        default=os.environ.get("COMPASS_MCP_ENABLE_LLM", "").lower() in ("1", "true", "yes"),
        help="Also expose compass_run (uses OPENAI_API_KEY). Default is 100%% model-free.",
    )
    parser.add_argument("--model", default=os.environ.get("COMPASS_MODEL", "gpt-6.1-sol"))
    args = parser.parse_args(argv)

    db_path = Path(args.db) if args.db else default_db_path()
    store = CompassStore(db_path)
    mem_store = MemoryStore(_default_mcp_memory_path(db_path))
    pages = PlaywrightPort()
    connector = Connector(mem_store, pages)

    try:
        if args.http:
            import uvicorn

            app = build_http_app(
                connector,
                store,
                args.token,
                per_minute=args.rate_limit,
                enable_llm=args.enable_llm,
                model=args.model,
            )
            uvicorn.run(app, host=args.host, port=args.port)
        else:
            mcp = build_mcp(connector, store, enable_llm=args.enable_llm, model=args.model)
            mcp.run()
    finally:
        pages.close_all()
        store.close()


if __name__ == "__main__":
    main()
