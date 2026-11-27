"""Warm script worker: one long-lived process holds one Chromium; each script runs in a fresh browser context.

Why: a cold run starts Python, imports Playwright and launches Chromium for every script (about 1.5-2.5 s of a
2.7 s replay on dev3, 20 Nov). Isolation kept: model code still runs in a separate process from the harness
(this one), each task gets a new context (cookies, storage, cache), and the harness kills and respawns this
process on a timeout or crash. Scripts saved before run_in_browser existed fall back to the cold subprocess path.

Protocol (one JSON object per line): request {"path", "env": {...}}  ->  reply {"ok": true, "result": {...}}.
Anything the script prints is captured; only the last ATLAS_OBS line tagged with this run's sentinel is trusted.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import time


def _observation_from_stdout(stdout: str, sentinel: str) -> dict | None:
    if not sentinel:
        return None
    prefix = f"ATLAS_OBS {sentinel} "
    for ln in reversed(stdout.splitlines()):
        if not ln.startswith(prefix):
            continue
        try:
            o = json.loads(ln[len(prefix):])
        except json.JSONDecodeError:
            continue
        return o if isinstance(o, dict) else None
    return None


def _serve() -> None:
    from playwright.sync_api import sync_playwright
    proto = sys.stdout
    sys.stdout = sys.stderr  # nothing but replies goes to the protocol stream
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        proto.write(json.dumps({"ready": True}) + "\n")
        proto.flush()
        for line in sys.stdin:
            req = json.loads(line)
            t0 = time.perf_counter()
            reply = {"ok": False}
            env = req.get("env", {})
            obs_sentinel = env.get("ATLAS_OBS_SENTINEL") or ""
            saved = {k: os.environ.get(k) for k in env}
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
                        res = ns["run_in_browser"](browser, runner)
                        reply = {"ok": True, "result": res}
                o = _observation_from_stdout(buf.getvalue(), obs_sentinel)
                if o is not None and reply.get("ok"):
                    reply["result"]["final_links"], reply["result"]["final_controls"] = o.get("links"), o.get("controls")
                    reply["result"]["password_input"] = o.get("password_input") if "password_input" in o else None
                elif reply.get("ok"):
                    reply["result"]["password_input"] = None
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
