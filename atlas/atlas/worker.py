"""Warm script worker: one long-lived process holds one Chromium; stateless scripts run in fresh contexts.

Why: a cold run starts Python, imports Playwright and launches Chromium for every script (about 1.5-2.5 s of a
2.7 s replay on dev3, 20 Nov). Isolation kept: model code still runs in a separate process from the harness
(this one), each stateless task gets a new context (cookies, storage, cache), and the harness kills and respawns
this process on a timeout or crash. A request with a session_id instead reuses one context/page so cookies,
storage and DOM state persist.

A session_id is a workflow-continuity handle within one trusted caller. It is not a multi-tenant OS isolation
boundary, and it must never be reused to cross authenticated identities: the runtime binds each session_id to a
session_identity derived from the caller's auth key and storage-state fingerprint. A mismatch fails closed without
running the script, leaving the existing session intact and never exposing its cookies or page state.

Protocol (one JSON object per line): request {"path", "env": {...}, "session_id": null|str,
"session_identity": str} -> reply {"ok": true, "result": {...}}; {"op": "close_session", "session_id": str} ->
{"ok": true, "closed": bool}; {"op": "list_sessions"} -> {"ok": true, "sessions": [...]}. Anything the script
prints is captured; ATLAS_OBS lines are parsed as in the cold path.
"""
from __future__ import annotations

import contextlib
import gc
import importlib.util
import io
import json
import os
import sys
import threading
import time
import urllib.parse
from collections import deque
from pathlib import Path
from typing import Any

MAX_SESSIONS = 16
CLOSED_SESSION_IDS_LIMIT = 1024


def _install_local_contract() -> None:
    root = Path(__file__).resolve().parent
    package_spec = importlib.util.spec_from_file_location(
        "atlas", root / "__init__.py", submodule_search_locations=[str(root)])
    if package_spec is None or package_spec.loader is None:
        raise RuntimeError("cannot load trusted atlas package")
    package = importlib.util.module_from_spec(package_spec)
    sys.modules["atlas"] = package
    package_spec.loader.exec_module(package)
    contract_path = root / "contract.py"
    contract_spec = importlib.util.spec_from_file_location("atlas.contract", contract_path)
    if contract_spec is None or contract_spec.loader is None:
        raise RuntimeError(f"cannot load trusted contract helpers from {contract_path}")
    contract = importlib.util.module_from_spec(contract_spec)
    sys.modules["atlas.contract"] = contract
    contract_spec.loader.exec_module(contract)


def _load_trusted_rt():
    path = Path(__file__).with_name("rt.py")
    spec = importlib.util.spec_from_file_location("atlas_trusted_rt", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load trusted runtime helpers from {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _load_trusted_sandbox():
    path = Path(__file__).with_name("sandbox.py")
    spec = importlib.util.spec_from_file_location("atlas_trusted_sandbox", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load trusted sandbox helpers from {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_install_local_contract()
TRUSTED_RT = _load_trusted_rt()
TRUSTED_SANDBOX = _load_trusted_sandbox()
_SANDBOX_ON = TRUSTED_SANDBOX.make_sandbox_enabled_latch()


def _sandbox_on() -> bool:
    return _SANDBOX_ON()


def _json_safe_copy(value, depth=0, seen=None):
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if depth > 80:
        return None
    if seen is None:
        seen = set()
    if isinstance(value, dict):
        marker = id(value)
        if marker in seen:
            return None
        seen.add(marker)
        try:
            out = {}
            for key, child in value.items():
                safe_key = key if isinstance(key, str) else str(key)
                out[safe_key] = _json_safe_copy(child, depth + 1, seen)
            return out
        except Exception:  # noqa: BLE001
            return None
        finally:
            seen.discard(marker)
    if isinstance(value, (list, tuple)):
        marker = id(value)
        if marker in seen:
            return None
        seen.add(marker)
        try:
            return [_json_safe_copy(child, depth + 1, seen) for child in value]
        except Exception:  # noqa: BLE001
            return None
        finally:
            seen.discard(marker)
    return None


def _install_python_sandbox() -> None:
    if _sandbox_on():
        TRUSTED_SANDBOX.install_python_sandbox_hook(
            scratch_dir=os.environ.get("ATLAS_WORKER_SCRATCH"),
            proxy_port=os.environ.get("ATLAS_SANDBOX_PROXY_PORT"),
        )


def _untrusted_exec_context(script_path: str | None = None, storage_state_path: str | None = None):
    if _sandbox_on():
        return TRUSTED_SANDBOX.untrusted_script_guard(
            script_path=script_path, storage_state_path=storage_state_path)
    return contextlib.nullcontext()


def _set_network_allowlist_from_env() -> None:
    if not _sandbox_on():
        return
    try:
        hosts = json.loads(os.environ.get("ATLAS_SANDBOX_ALLOWED_HOSTS") or "[]")
    except (TypeError, ValueError):
        hosts = []
    try:
        origins = json.loads(os.environ.get("ATLAS_SANDBOX_ALLOWED_ORIGINS") or "[]")
    except (TypeError, ValueError):
        origins = []
    TRUSTED_SANDBOX.set_network_allowlist(hosts, origins=origins or None)


def launch_chromium(pw, **kwargs):
    """Same as rt.launch_chromium (this file runs standalone, so it cannot import the package)."""
    channel = os.environ.get("ATLAS_BROWSER_CHANNEL", "chromium").strip()
    kwargs.setdefault("headless", True)
    if channel and "channel" not in kwargs:
        try:
            return pw.chromium.launch(channel=channel, **kwargs)
        except Exception:  # noqa: BLE001 - full build not installed: the headless shell still works
            pass
    return pw.chromium.launch(**kwargs)


def _chromium_proxy_kwargs() -> dict:
    proxy_url = os.environ.get("ATLAS_SANDBOX_PROXY_URL")
    if not proxy_url:
        return {}
    try:
        parts = urllib.parse.urlsplit(proxy_url)
        host = parts.hostname or "127.0.0.1"
        port = parts.port or 80
        server = urllib.parse.urlunsplit((parts.scheme or "http", f"{host}:{port}", "", "", ""))
        proxy = {"server": server, "bypass": "<-loopback>"}
        if parts.username:
            proxy["username"] = urllib.parse.unquote(parts.username)
            proxy["password"] = urllib.parse.unquote(parts.password or "")
        return {"proxy": proxy}
    except ValueError:
        return {"proxy": {"server": proxy_url, "bypass": "<-loopback>"}}


def _page_closed(page) -> bool:
    try:
        return page.is_closed()
    except Exception:  # noqa: BLE001
        return True


def _close_context(ctx, guarded: bool = False) -> None:
    guard = _untrusted_exec_context() if guarded else contextlib.nullcontext()
    with guard:
        with contextlib.suppress(Exception):
            ctx.close()


def _load_storage_state(storage_state_path: str):
    if not storage_state_path:
        return None
    with open(storage_state_path, encoding="utf-8") as handle:
        return json.load(handle)


def _remember_closed(closed_sessions: set[str], closed_order: deque[str], session_id: str) -> None:
    if not session_id or session_id in closed_sessions:
        return
    closed_sessions.add(session_id)
    closed_order.append(session_id)
    while len(closed_order) > CLOSED_SESSION_IDS_LIMIT:
        closed_sessions.discard(closed_order.popleft())


def _drop_session(sessions: dict[str, tuple[Any, Any, str]], closed_sessions: set[str],
                  closed_order: deque[str], session_id: str) -> bool:
    entry = sessions.pop(session_id, None)
    if entry:
        _close_context(entry[0], guarded=True)
    _remember_closed(closed_sessions, closed_order, session_id)
    return bool(entry)


def _new_session(browser, storage_state: str | dict | None = None, static_dom: bool = False) -> tuple[Any, Any]:
    ctx = browser.new_context(user_agent=TRUSTED_RT.UA, java_script_enabled=not static_dom,
                              **({"storage_state": storage_state} if storage_state else {}))
    try:
        return ctx, ctx.new_page()
    except Exception:
        _close_context(ctx)
        raise


def _serve() -> None:
    _install_python_sandbox()
    os.environ.pop("ATLAS_STORAGE_STATE", None)
    from playwright.sync_api import sync_playwright
    proto = sys.stdout
    sys.stdout = sys.stderr  # nothing but replies goes to the protocol stream
    with sync_playwright() as pw:
        browser = launch_chromium(pw, **_chromium_proxy_kwargs())
        sessions: dict[str, tuple[Any, Any, str]] = {}
        closed_sessions: set[str] = set()
        closed_order: deque[str] = deque()
        proto.write(json.dumps({"ready": True}) + "\n")
        proto.flush()
        try:
            for line in sys.stdin:
                req = json.loads(line)
                if req.get("op") == "close_session":
                    session_id = str(req.get("session_id") or "")
                    closed = _drop_session(sessions, closed_sessions, closed_order, session_id)
                    proto.write(json.dumps({"ok": True, "closed": closed}) + "\n")
                    proto.flush()
                    continue
                if req.get("op") == "list_sessions":
                    proto.write(json.dumps({"ok": True, "sessions": list(sessions.keys())}) + "\n")
                    proto.flush()
                    continue

                try:
                    browser_connected = browser.is_connected()
                except Exception:  # noqa: BLE001
                    browser_connected = False
                if not browser_connected:
                    proto.write(json.dumps({"ok": False,
                                            "error": "INFRA_BROWSER_DISCONNECTED: browser disconnected before run",
                                            "browser_connected": False, "not_dispatched": True,
                                            "requests": []}) + "\n")
                    proto.flush()
                    break

                t0 = time.perf_counter()
                reply = {"ok": False}
                reply_line = ""
                browser_connected = True
                saved = {}
                session_id = str(req.get("session_id") or "") or None
                session_identity = req.get("session_identity", "")
                entry = None
                try:
                    if session_id:
                        if session_id in closed_sessions:
                            reply = {"ok": False,
                                     "error": f"SESSION_LOST: session {session_id!r} was closed or lost"}
                        elif session_id in sessions:
                            entry = sessions[session_id]
                            if session_identity != entry[2]:
                                reply = {"ok": False,
                                         "error": "SESSION_IDENTITY_MISMATCH: session_id is bound to a different auth identity"}
                            elif _page_closed(entry[1]):
                                _drop_session(sessions, closed_sessions, closed_order, session_id)
                                reply = {"ok": False,
                                         "error": f"SESSION_LOST: session {session_id!r} page closed"}
                        elif len(sessions) >= MAX_SESSIONS:
                            reply = {"ok": False,
                                     "error": f"SESSION_CAPACITY_EXCEEDED: max {MAX_SESSIONS} active sessions reached; "
                                              "close an existing session first"}

                    if not reply.get("error"):
                        saved = {k: os.environ.get(k) for k in req.get("env", {})}
                        for k, v in req.get("env", {}).items():  # None: unset for this run (no value left from an earlier one)
                            if v is None:
                                os.environ.pop(k, None)
                            else:
                                os.environ[k] = v
                        storage_state = os.environ.pop("ATLAS_STORAGE_STATE", "")
                        _set_network_allowlist_from_env()
                        src = open(req["path"], encoding="utf-8").read()
                        storage_state_value = _load_storage_state(storage_state)
                        ns = {"__name__": "atlas_script", "__file__": req["path"]}
                        buf = io.StringIO()
                        threads_before = set(threading.enumerate())
                        reply_line = ""
                        tainted_worker = False
                        with contextlib.redirect_stdout(buf):
                            with _untrusted_exec_context(req["path"], storage_state):
                                res = None
                                runner = None
                                try:
                                    exec(compile(src, req["path"], "exec"), ns)  # noqa: S102 - guarded model code, see scriptgen.guard
                                    trusted_names = {"download_file", "_dl_finish", "_DL_STATE", "record_evidence", "computed_answer"}
                                    for helper_name, helper in vars(TRUSTED_RT).items():
                                        if helper_name in trusted_names or (callable(helper) and
                                                                            getattr(helper, "__module__", None) == TRUSTED_RT.__name__):
                                            ns[helper_name] = helper
                                    runner = ns.get("_run_obs") or ns.get("run")
                                    if not callable(runner):
                                        if session_id:
                                            reply = {"ok": False,
                                                     "error": "SESSION_UNSUPPORTED_SCRIPT: saved script has no callable run()"}
                                        else:
                                            reply = {"ok": False, "cold": True}
                                    else:
                                        if session_id:
                                            if entry is None:
                                                ctx, page = _new_session(browser, storage_state_value)
                                                sessions[session_id] = (ctx, page, session_identity)
                                            else:
                                                ctx, page, _bound_identity = entry
                                            ephemeral_ctx = None
                                        else:
                                            try:
                                                worker_params = json.loads(os.environ.get("ATLAS_PARAMS") or "{}")
                                            except (TypeError, ValueError):
                                                worker_params = {}
                                            static_cfg = worker_params.get("__atlas_static_first") if isinstance(worker_params, dict) else None
                                            static_dom = bool(isinstance(static_cfg, dict) and static_cfg.get("enabled"))
                                            ctx, page = _new_session(browser, storage_state_value, static_dom=static_dom)
                                            ephemeral_ctx = ctx
                                        try:
                                            res = TRUSTED_RT.run_in_browser(
                                                browser, runner, session_ctx=ctx, session_page=page,
                                                keep_open=bool(session_id))
                                        finally:
                                            if ephemeral_ctx is not None:
                                                _close_context(ephemeral_ctx)
                                        if session_id:
                                            res["session_id"] = session_id
                                            page_closed = _page_closed(page)
                                            if page_closed:
                                                _drop_session(sessions, closed_sessions, closed_order, session_id)
                                                res["session_alive"] = False
                                        reply = {"ok": True, "result": _json_safe_copy(res)}
                                except Exception as e:  # noqa: BLE001
                                    reply = {"ok": False, "error": f"{type(e).__name__}: {str(e)[:300]}"}
                                finally:
                                    # Finalize untrusted objects (including __del__) while the sandbox guard is active.
                                    ns.clear()
                                    res = None
                                    runner = None
                                    gc.collect()
                                obs = next((line_out for line_out in buf.getvalue().splitlines()
                                            if line_out.startswith("ATLAS_OBS ")), None)
                                if obs and reply.get("ok"):
                                    o = json.loads(obs[len("ATLAS_OBS "):])
                                    obs_links = o.get("links") or []
                                    page_links = reply["result"].get("final_links") or []
                                    if page_links:
                                        seen = {tuple(x) for x in obs_links if isinstance(x, (list, tuple)) and len(x) == 2}
                                        merged = list(obs_links) + [
                                            x for x in page_links
                                            if not (isinstance(x, (list, tuple)) and len(x) == 2 and tuple(x) in seen)
                                        ]
                                        reply["result"]["final_links"] = merged
                                    else:
                                        reply["result"]["final_links"] = obs_links
                                    reply["result"]["final_controls"] = o.get("controls")
                                if reply.get("ok"):
                                    reply["result"]["run_s"] = round(time.perf_counter() - t0, 2)
                                # Never drop the guard while script-created threads are still alive.
                                current_thread = threading.current_thread()
                                spawned = [t for t in threading.enumerate()
                                           if t not in threads_before and t is not current_thread and t.is_alive()]
                                if spawned:
                                    join_deadline = time.monotonic() + 0.5
                                    for t in spawned:
                                        remaining = join_deadline - time.monotonic()
                                        if remaining <= 0:
                                            break
                                        t.join(timeout=remaining)
                                    surviving = [t for t in spawned if t.is_alive()]
                                    if surviving:
                                        tainted_worker = True
                                        reply = {
                                            "ok": False,
                                            "error": "SANDBOX_UNTRUSTED_THREAD_SURVIVED: script left background thread running",
                                            "browser_connected": False,
                                        }
                                try:
                                    browser_connected = (not tainted_worker) and browser.is_connected()
                                except Exception:  # noqa: BLE001
                                    browser_connected = False
                                if not browser_connected:
                                    reply["browser_connected"] = False
                                reply_line = json.dumps(reply) + "\n"
                                if tainted_worker:
                                    # Emit reply and exit immediately while the guard is still latched so surviving
                                    # untrusted threads can never execute unguarded.
                                    proto.write(reply_line)
                                    proto.flush()
                                    os._exit(0)
                except Exception as e:  # noqa: BLE001
                    reply = {"ok": False, "error": f"{type(e).__name__}: {str(e)[:300]}"}
                    reply_line = ""
                finally:
                    for k, v in saved.items():
                        if v is None:
                            os.environ.pop(k, None)
                        else:
                            os.environ[k] = v
                if not reply_line:
                    if reply.get("ok"):
                        reply["result"]["run_s"] = round(time.perf_counter() - t0, 2)
                    try:
                        browser_connected = browser.is_connected()
                    except Exception:  # noqa: BLE001
                        browser_connected = False
                    if not browser_connected:
                        reply["browser_connected"] = False
                    reply_line = json.dumps(reply) + "\n"
                proto.write(reply_line)
                proto.flush()
                if not browser_connected:
                    break
        finally:
            for ctx, _page, _identity in sessions.values():
                _close_context(ctx, guarded=True)
            sessions.clear()
            with contextlib.suppress(Exception):
                browser.close()


if __name__ == "__main__":
    _serve()
