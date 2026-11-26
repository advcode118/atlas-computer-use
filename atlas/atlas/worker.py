"""Warm script worker: one long-lived process holds one Chromium; each script runs in a fresh browser context.

Why: a cold run starts Python, imports Playwright and launches Chromium for every script (about 1.5-2.5 s of a
2.7 s replay on dev3, 20 Nov). Isolation kept: model code still runs in a separate process from the harness
(this one), each task gets a new context (cookies, storage, cache), and the harness kills and respawns this
process on a timeout or crash.

Trust boundary: only the script's `run` callable is taken from the generated file. The browser runner and all
final-page evidence come from the trusted rt.py beside this file, never from names defined by the script.

Protocol (one JSON object per line): request {"path", "env": {...}}  ->  reply {"ok": true, "result": {...}}.
Anything the script prints is captured at both the Python and file-descriptor level while it executes.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import time
from pathlib import Path

MANAGED_ENV = ("ATLAS_STORAGE_STATE", "ATLAS_SIMULATE", "ATLAS_BLOCK_MEDIA", "ATLAS_CONTACT", "ATLAS_PARAMS",
               "ATLAS_RESULT_TOKEN", "ATLAS_TRUSTED_TASK", "ATLAS_ACTION_TIMEOUT_MS")


def _load_trusted_rt():
    """Load rt.py as a trusted module beside worker.py, even under python -I (no package/sys.path help)."""
    path = Path(__file__).resolve().with_name("rt.py")
    spec = importlib.util.spec_from_file_location("atlas_trusted_rt", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load trusted runtime {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


TRUSTED_RT = _load_trusted_rt()


@contextlib.contextmanager
def _captured_stdout():
    """Capture print() output and low-level writes to fd 1 while generated code executes."""
    buf = io.StringIO()
    saved_fd = None
    capture = None
    try:
        saved_fd = os.dup(1)
        capture = tempfile.TemporaryFile(mode="w+b")
        os.dup2(capture.fileno(), 1)
    except OSError:
        if saved_fd is not None:
            with contextlib.suppress(OSError):
                os.close(saved_fd)
        saved_fd, capture = None, None
    try:
        with contextlib.redirect_stdout(buf):
            yield buf
    finally:
        if saved_fd is not None:
            with contextlib.suppress(OSError):
                os.dup2(saved_fd, 1)
            with contextlib.suppress(OSError):
                os.close(saved_fd)
        if capture is not None:
            with contextlib.suppress(OSError):
                capture.close()


def _serve() -> None:
    from playwright.sync_api import sync_playwright
    proto = sys.stdout
    sys.stdout = sys.stderr  # nothing but replies goes to the protocol stream
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        proto.write(json.dumps({"ready": True}) + "\n")
        proto.flush()
        base_env = {k: os.environ.get(k) for k in MANAGED_ENV}
        for line in sys.stdin:
            req = json.loads(line)
            t0 = time.perf_counter()
            reply = {"ok": False}
            try:
                # Start every task from the worker's boot-time state: absent env keys are explicitly unset,
                # so a value from the previous task can never leak into this one.
                for k in MANAGED_ENV:
                    if base_env.get(k) is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = base_env[k]
                os.environ.update({k: v for k, v in req.get("env", {}).items() if v is not None})
                # The result token is for the trusted emitting shim only. Generated code neither needs it
                # nor may know it in the warm worker.
                os.environ.pop("ATLAS_RESULT_TOKEN", None)
                src = open(req["path"], encoding="utf-8").read()
                ns = {"__name__": "atlas_script", "__file__": req["path"]}
                with _captured_stdout():
                    exec(compile(src, req["path"], "exec"), ns)  # noqa: S102 - guarded model code, see scriptgen.guard
                    for helper_name, helper in vars(TRUSTED_RT).items():
                        if callable(helper) and getattr(helper, "__module__", None) == TRUSTED_RT.__name__:
                            ns[helper_name] = helper
                    run = ns.get("run")
                    if not callable(run):
                        reply = {"ok": False, "cold": True}
                    else:
                        # Never ns["run_in_browser"], ns["run_and_observe"], ns["_observe"] or ns["main"]:
                        # those names are model-controllable in a saved file. Only run(page[, params]) crosses
                        # the trust boundary; trusted rt owns execution and every piece of final-page evidence.
                        res = TRUSTED_RT.run_and_observe(browser, run)
                        if not isinstance(res, dict):
                            raise RuntimeError("trusted runner returned a non-dict result")
                        reply = {"ok": True, "result": res}
            except Exception as e:  # noqa: BLE001
                reply = {"ok": False, "error": f"{type(e).__name__}: {str(e)[:300]}"}
            finally:
                for k in MANAGED_ENV:
                    if base_env.get(k) is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = base_env[k]
            if reply.get("ok"):
                reply["result"]["run_s"] = round(time.perf_counter() - t0, 2)
            proto.write(json.dumps(reply) + "\n")
            proto.flush()
            if not browser.is_connected():
                break


if __name__ == "__main__":
    _serve()
