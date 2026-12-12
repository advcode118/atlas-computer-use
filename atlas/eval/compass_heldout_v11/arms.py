"""The two rival arms for v11. Same prompts, tools, model and limits as v8 to v10, with three repairs:

- every page an arm opened counts, also when a script opened it, and an error page never counts (`compass/pagelog.py`);
- the step limit is 60 instead of 24, so the 300 s wall limit is the one that binds;
- the whole conversation is saved, so any later re-scoring is free.

A run that is cut off keeps its trace: `trace` is filled while the arm works.
"""
from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import json
import re
import sys
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ATLAS_ROOT = HERE.parents[1]
for p in (str(ATLAS_ROOT.parent), str(ATLAS_ROOT), str(HERE.parent / "compass")):
    if p not in sys.path:
        sys.path.insert(0, p)


def load_module(name: str, path: Path):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


v10 = load_module("hv10_run_baselines", HERE.parent / "compass_heldout_v10" / "run_baselines.py")
import pagelog  # noqa: E402

MAX_STEPS = 60
SNAPSHOT_CUT = 16000


def _plain(value: Any) -> Any:
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


async def playwright_mcp(task: dict, client: Any, spend: Any, trace: dict, max_wall_s: float) -> str:
    from bench.harness import PlaywrightMCPClient, playwright_mcp_args

    log = trace["log"]
    t0 = time.perf_counter()
    mcp = PlaywrightMCPClient(argv=log.mcp_args(playwright_mcp_args(headless=True, snapshot_mode="full")))
    reply_text = ""
    try:
        try:
            await mcp.start()
        finally:
            trace["startup_s"] = time.perf_counter() - t0
        tools = mcp.tools_for_claude()
        messages: list[dict[str, Any]] = [{"role": "user", "content": task["goal"]}]
        trace["messages"] = messages
        for _ in range(MAX_STEPS):
            if time.perf_counter() - t0 > max_wall_s:
                return f"TIMEOUT after {max_wall_s}s"
            spend.check_budget(0.05)
            reply, _ms = await client.create_message(messages=messages, tools=tools, system=v10.BASELINE_SYSTEM, max_tokens=4096)
            spend.record("playwright_mcp", task["id"], client.model, reply["usage"])
            content = reply.get("content") or []
            messages.append({"role": "assistant", "content": content})
            uses = [b for b in content if isinstance(b, dict) and b.get("type") == "tool_use"]
            texts = [b.get("text") or "" for b in content if isinstance(b, dict) and b.get("type") == "text"]
            if texts:
                reply_text = "\n".join(texts).strip()
            if not uses:
                return reply_text
            results = []
            for use in uses:
                name, given = str(use.get("name") or ""), use.get("input") if isinstance(use.get("input"), dict) else {}
                if name == "browser_navigate" and isinstance(given.get("url"), str):
                    trace["visited"].append(given["url"])
                trace["code"].append(json.dumps(given, ensure_ascii=False))
                try:
                    out, _ms = await asyncio.wait_for(mcp.call_tool(name, given), timeout=45.0)
                    out = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False)
                except Exception as exc:  # noqa: BLE001
                    out = f"ERROR: {type(exc).__name__}: {exc}"
                trace["visited"] += [m.strip() for m in re.findall(r"Page URL:\s*(https?://[^\s\n]+)", out)]
                trace["texts"].append(out[:350_000])
                for saved in re.findall(r"\((\.playwright-mcp[/\\][^\s)]+\.yml)\)", out):
                    with contextlib.suppress(OSError):
                        trace["texts"].append(Path(saved).read_text(encoding="utf-8", errors="replace")[:350_000])
                cut = out if len(out) <= SNAPSHOT_CUT else out[:11000] + f"\n... [truncated {len(out)} chars] ...\n" + out[-4000:]
                results.append({"type": "tool_result", "tool_use_id": use.get("id") or "", "content": cut})
            messages.append({"role": "user", "content": results})
        return reply_text
    finally:
        with contextlib.suppress(Exception):
            await asyncio.wait_for(mcp.stop(), 20)


async def browser_use(task: dict, api_key: str, model: str, spend: Any, trace: dict, max_wall_s: float) -> str:
    import browser_use.repl.session as repl_session
    from bench.browser_use_arm import LOCAL_BROWSER, _chat_model, _reported_answer, load_browser_use

    log = trace["log"]
    t0 = time.perf_counter()
    spend.check_budget(0.10)
    agent_cls, browser_cls, llm_cls = load_browser_use("openai")
    browser = browser_cls(LOCAL_BROWSER, headless=True, keep_alive=True)  # no cloud browser, no captcha service
    llm = _chat_model(llm_cls, model, api_key, "medium")
    live = v10.BrowserUseLiveLedger(spend, task["id"], model)
    real_env, watcher, result = repl_session.worker_env, None, None
    repl_session.worker_env = lambda extra=None: {**real_env(extra), **log.worker_env()}
    try:
        try:
            await browser.start()
        finally:
            trace["startup_s"] = time.perf_counter() - t0
        watcher = asyncio.create_task(log.watch_cdp(browser._local.ws))
        agent = agent_cls(v10.BASELINE_SYSTEM + "\n\nTask:\n" + task["goal"], llm=llm, browser=browser, web_search=False)
        with live, _keep_cells(trace):
            result = await agent.run(max_steps=MAX_STEPS)
        trace["messages"] = [str(m)[:400_000] for m in getattr(result, "messages", None) or []]
        return _reported_answer(result)
    finally:
        repl_session.worker_env = real_env
        if result is not None:
            v10.record_finished_browser_use_usage(result, task["id"], model, spend, live)
        with contextlib.suppress(Exception):
            stop = browser.stop()
            if asyncio.iscoroutine(stop):
                await asyncio.wait_for(stop, 20)
        if watcher:
            trace["watcher_error"] = repr(watcher.exception()) if watcher.done() and not watcher.cancelled() and watcher.exception() else ""
            watcher.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await watcher


@contextlib.contextmanager
def _keep_cells(trace: dict):
    """Copy each code cell and its output into the trace as it happens, so a run cut off at 300 s keeps them."""
    from browser_use.repl.session import Repl

    real = Repl.call

    async def call(self, op, code, timeout):  # noqa: ASYNC109 - the wrapped signature
        trace["code"].append(code)
        reply = await real(self, op, code, timeout)
        if isinstance(reply, dict):
            trace["visited"] += [str(u) for u in (reply.get("stats") or {}).get("urls") or []]
            trace["texts"].append(f"{reply.get('output') or ''}\n{reply.get('value') or ''}\n{reply.get('error') or ''}")
        return reply

    Repl.call = call
    try:
        yield
    finally:
        Repl.call = real


def new_trace() -> dict[str, Any]:
    return {"log": pagelog.PageLog(), "visited": [], "texts": [], "code": [], "messages": [], "startup_s": 0.0}


def run_output(task: dict, reply: str, trace: dict) -> dict[str, Any]:
    """The arm's answer plus what the page log proves. Runs after the clock has stopped."""
    rows = trace["log"].rows()
    proven = pagelog.opened(rows, "\n".join(trace["code"]))
    pagelog.fill_texts(proven, rows)
    visited = pagelog.merge(trace["visited"], proven)
    text = "\n".join([*trace["texts"], *proven["texts"]])
    out = v10._build_run_output(task, final_text_reply=reply, visited_urls=visited, page_text=text,
                                requests_log=[{"method": "GET", "url": u} for u in visited], submitted_write=False)
    out["error_pages"] = proven["errors"]
    out["metadata"]["pages_seen_by_old_runner"] = len(set(trace["visited"]))
    return out


def saved_trace(trace: dict) -> dict[str, Any]:
    pages = [{k: v for k, v in r.items() if k != "text"} for r in trace["log"].rows() if r.get("how") not in ("text", "body")]
    return _plain({"code": trace["code"], "tool_outputs": trace["texts"], "messages": trace["messages"], "page_log": pages,
                   "watcher_error": trace.get("watcher_error", "")})
