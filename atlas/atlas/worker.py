"""Warm script worker: one long-lived process holds one Chromium; each script runs in a fresh browser context.

Why: a cold run starts Python, imports Playwright and launches Chromium for every script (about 1.5-2.5 s of a
2.7 s replay on dev3, 20 Nov). Isolation kept: model code still runs in a separate process from the harness
(this one), each task gets a new context (cookies, storage, cache), and the harness kills and respawns this
process on a timeout or crash. Scripts saved before run_in_browser existed fall back to the cold subprocess path.

Protocol (one JSON object per line): request {"path", "env": {...}}  ->  reply {"ok": true, "result": {...}}.
Anything the script prints is captured; ATLAS_OBS lines are parsed as in the cold path.
"""
from __future__ import annotations

import contextlib
import inspect
import io
import json
import os
import sys
import time


def _serve() -> None:
    from playwright.sync_api import sync_playwright
    proto = sys.stdout
    sys.stdout = sys.stderr  # nothing but replies goes to the protocol stream
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        proto.write(json.dumps({"ready": True}) + "\n")
        proto.flush()
        used_approval_transports = set()
        for line in sys.stdin:
            req = json.loads(line)
            t0 = time.perf_counter()
            reply = {"ok": False}
            saved = {k: os.environ.get(k) for k in req.get("env", {})}
            try:
                for k, v in req.get("env", {}).items():  # None: unset for this run (no value left from an earlier one)
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v
                approval_payload = None
                if req.get("approval"):
                    approval_payload = json.loads(req["approval"])
                    transport_id = (approval_payload.get("token_id"), approval_payload.get("page_state_sha"))
                    if transport_id in used_approval_transports:
                        raise RuntimeError("APPROVAL_TOKEN_USED: this private approval transport was already used")
                    used_approval_transports.add(transport_id)
                src = open(req["path"], encoding="utf-8").read()
                ns = {"__name__": "atlas_script", "__file__": req["path"]}
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    exec(compile(src, req["path"], "exec"), ns)  # noqa: S102 - guarded model code, see scriptgen.guard
                    if "run_in_browser" not in ns:
                        reply = {"ok": False, "cold": True}
                    else:
                        runner = ns.get("_run_obs") or ns["run"]
                        run_in_browser = ns["run_in_browser"]
                        if approval_payload is None:
                            res = run_in_browser(browser, runner)
                        else:
                            try:
                                params_sig = inspect.signature(run_in_browser).parameters
                            except (TypeError, ValueError):
                                params_sig = {}
                            supported = any(p.name == "_approval_payload" and p.kind in
                                            (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
                                            for p in params_sig.values())
                            if not supported:
                                raise RuntimeError("APPROVAL_UNSUPPORTED_RUNTIME: this script's runtime cannot "
                                                   "receive a private approval transport")
                            res = run_in_browser(browser, runner, _approval_payload=approval_payload)
                        reply = {"ok": True, "result": res}
                obs = next((ln for ln in buf.getvalue().splitlines() if ln.startswith("ATLAS_OBS ")), None)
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


if __name__ == "__main__":
    _serve()
