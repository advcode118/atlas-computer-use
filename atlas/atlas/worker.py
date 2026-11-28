"""Warm script worker: one long-lived process holds one Chromium; stateless scripts run in fresh contexts.

Why: a cold run starts Python, imports Playwright and launches Chromium for every script (about 1.5-2.5 s of a
2.7 s replay on dev3, 20 Nov). Isolation kept: model code still runs in a separate process from the harness
(this one), each stateless task gets a new context (cookies, storage, cache), and the harness kills and respawns
this process on a timeout or crash. Scripts saved before run_in_browser existed fall back to the cold subprocess
path. A request with a session_id instead reuses one context/page so cookies, storage and DOM state persist.

Protocol (one JSON object per line): request {"path", "env": {...}, "session_id": null|str}  ->
reply {"ok": true, "result": {...}}; {"op": "close_session", "session_id": str} -> {"ok": true, "closed": bool};
{"op": "list_sessions"} -> {"ok": true, "sessions": [...]}. Anything the script prints is captured; ATLAS_OBS
lines are parsed as in the cold path.
"""
from __future__ import annotations

import contextlib
import importlib.util
import inspect
import io
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

MAX_SESSIONS = 16


def _load_trusted_rt():
    path = Path(__file__).with_name("rt.py")
    spec = importlib.util.spec_from_file_location("atlas_trusted_rt", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _accepts_session(fn) -> bool:
    try:
        params = inspect.signature(fn).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(p.name == "session_ctx" or p.kind is inspect.Parameter.VAR_KEYWORD for p in params)


def _page_closed(page) -> bool:
    try:
        return page.is_closed()
    except Exception:  # noqa: BLE001
        return True


def _close_context(ctx) -> None:
    with contextlib.suppress(Exception):
        ctx.close()


def _new_session(browser, trusted_rt) -> tuple[Any, Any]:
    ss = os.environ.get("ATLAS_STORAGE_STATE")
    ctx = browser.new_context(user_agent=trusted_rt.UA, **({"storage_state": ss} if ss else {}))
    try:
        return ctx, ctx.new_page()
    except Exception:
        _close_context(ctx)
        raise


def _serve() -> None:
    from playwright.sync_api import sync_playwright
    proto = sys.stdout
    sys.stdout = sys.stderr  # nothing but replies goes to the protocol stream
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        trusted_rt = _load_trusted_rt()
        sessions: dict[str, tuple[Any, Any]] = {}
        proto.write(json.dumps({"ready": True}) + "\n")
        proto.flush()
        try:
            for line in sys.stdin:
                req = json.loads(line)
                if req.get("op") == "close_session":
                    session_id = str(req.get("session_id") or "")
                    pair = sessions.pop(session_id, None)
                    if pair:
                        _close_context(pair[0])
                    proto.write(json.dumps({"ok": True, "closed": bool(pair)}) + "\n")
                    proto.flush()
                    continue
                if req.get("op") == "list_sessions":
                    proto.write(json.dumps({"ok": True, "sessions": list(sessions.keys())}) + "\n")
                    proto.flush()
                    continue

                t0 = time.perf_counter()
                reply = {"ok": False}
                saved = {k: os.environ.get(k) for k in req.get("env", {})}
                session_id = str(req.get("session_id") or "") or None
                try:
                    for k, v in req.get("env", {}).items():  # None: unset for this run (no value left from an earlier one)
                        if v is None:
                            os.environ.pop(k, None)
                        else:
                            os.environ[k] = v
                    src = open(req["path"], encoding="utf-8").read()
                    ns = {"__name__": "atlas_script", "__file__": req["path"]}
                    buf = io.StringIO()
                    with contextlib.redirect_stdout(buf):
                        exec(compile(src, req["path"], "exec"), ns)  # noqa: S102 - guarded model code, see scriptgen.guard
                        if "run_in_browser" not in ns:
                            reply = {"ok": False, "cold": True}
                        else:
                            runner = ns.get("_run_obs") or ns["run"]
                            if session_id:
                                pair = sessions.get(session_id)
                                if pair and not _page_closed(pair[1]):
                                    ctx, page = pair
                                else:
                                    if pair:
                                        sessions.pop(session_id, None)
                                        _close_context(pair[0])
                                    while len(sessions) >= MAX_SESSIONS:
                                        oldest, old_pair = next(iter(sessions.items()))
                                        sessions.pop(oldest, None)
                                        _close_context(old_pair[0])
                                    ctx, page = _new_session(browser, trusted_rt)
                                    sessions[session_id] = (ctx, page)
                                run_in_browser = ns["run_in_browser"]
                                if _accepts_session(run_in_browser):
                                    res = run_in_browser(browser, runner, session_ctx=ctx, session_page=page,
                                                         keep_open=True)
                                else:
                                    res = trusted_rt.run_in_browser(browser, runner, session_ctx=ctx,
                                                                    session_page=page, keep_open=True)
                                res["session_id"] = session_id
                                if _page_closed(page):
                                    sessions.pop(session_id, None)
                                    _close_context(ctx)
                                    res["session_alive"] = False
                                reply = {"ok": True, "result": res}
                            else:
                                res = ns["run_in_browser"](browser, runner)
                                reply = {"ok": True, "result": res}
                    obs = next((line_out for line_out in buf.getvalue().splitlines()
                                if line_out.startswith("ATLAS_OBS ")), None)
                    if obs and reply.get("ok"):
                        o = json.loads(obs[len("ATLAS_OBS "):])
                        reply["result"]["final_links"], reply["result"]["final_controls"] = o.get("links"), o.get("controls")
                except Exception as e:  # noqa: BLE001
                    reply = {"ok": False, "error": f"{type(e).__name__}: {str(e)[:300]}"}
                finally:
                    for k, v in saved.items():
                        if v is None:
                            os.environ.pop(k, None)
                        else:
                            os.environ[k] = v
                if reply.get("ok"):
                    reply["result"]["run_s"] = round(time.perf_counter() - t0, 2)
                proto.write(json.dumps(reply) + "\n")
                proto.flush()
                if not browser.is_connected():
                    break
        finally:
            for ctx, _page in sessions.values():
                _close_context(ctx)
            sessions.clear()
            with contextlib.suppress(Exception):
                browser.close()


if __name__ == "__main__":
    _serve()
