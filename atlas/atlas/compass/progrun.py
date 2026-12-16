"""Run a model-written program in its own locked process and serve it the pages it asks for.

The program never runs here. ``progworker`` is started ahead of time with no secrets in its environment and refuses
files, processes and sockets; this side opens pages for it through ``Web`` (which checks addresses and stops anything
unapproved), enforces the time limit by killing the process, and reads back plain JSON.
"""
from __future__ import annotations

import ast
import atexit
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from .. import sandbox
from .pagedoc import NeedsApproval
from .progworker import ProgramRejected, check, receive, send

__all__ = ["ProgramRejected", "Run", "check", "run", "typed_in", "warm_up"]
SPARES = 4
_ROOT = Path(__file__).resolve().parents[2]
_START = ("import sys; sys.path[:0] = {paths!r}; import runpy; "
          "runpy.run_module('atlas.compass.progworker', run_name='__main__', alter_sys=False)")


class _Worker:
    def __init__(self):
        scratch = Path(tempfile.gettempdir()) / "atlas-pilot-worker"
        scratch.mkdir(parents=True, exist_ok=True)
        env = {k: v for k, v in sandbox.scrub_worker_env(scratch_dir=scratch).items() if not k.startswith("ATLAS_")}
        env["PYTHONIOENCODING"] = "utf-8"
        paths = [str(_ROOT), *(p for p in sys.path if p and "site-packages" in p)]
        self.job = None
        extra: dict[str, Any] = {}
        if sys.platform == "win32":
            extra["creationflags"] = subprocess.CREATE_NO_WINDOW
        elif os.name == "posix":
            extra["preexec_fn"] = sandbox.posix_resource_limits
        self.process = subprocess.Popen([sys.executable, "-I", "-c", _START.format(paths=paths)], stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd=scratch, env=env, **extra)
        if sys.platform == "win32":
            self.job = sandbox.create_windows_job(max_mem_mb=1536, max_processes=2)
            self.job.assign_pid(self.process.pid)

    def stop(self) -> None:
        try:
            self.process.kill()
        except OSError:
            pass
        for stream in (self.process.stdin, self.process.stdout):
            try:
                stream.close()
            except (OSError, ValueError):
                pass
        if self.job is not None:
            self.job.close()
        threading.Thread(target=self.process.wait, daemon=True).start()


_spares: list[_Worker] = []
_spares_lock = threading.Lock()


def _refill() -> None:
    while True:
        with _spares_lock:
            if len(_spares) >= SPARES:
                return
        worker = _Worker()
        with _spares_lock:
            _spares.append(worker)


def warm_up() -> None:
    """Keep a few locked processes ready, so a run does not wait for one to start."""
    threading.Thread(target=_refill, daemon=True, name="atlas-pilot-spares").start()


def _take() -> _Worker:
    with _spares_lock:
        worker = next((w for w in _spares if w.process.poll() is None), None)
        if worker is not None:
            _spares.remove(worker)
    warm_up()
    return worker or _Worker()


@atexit.register
def _stop_spares() -> None:
    with _spares_lock:
        while _spares:
            _spares.pop().stop()


class Run:
    """What one run of a program gave: printed text, an error if any, and the value ``solve`` returned."""

    def __init__(self):
        self.printed, self.error, self.value, self.has_value, self.seconds = "", "", None, False, 0.0
        self.needs_approval = False
        self.pages: list = []


def run(code: str, web, *, timeout_s: float = 60.0, call: str = "solve", params: dict[str, Any] | None = None) -> Run:
    """Run ``code``; when it defines ``solve(web[, params])`` call it and keep its return value."""
    out = Run()
    started = time.monotonic()
    try:
        check(code)
    except ProgramRejected as exc:
        out.error = str(exc)
        return out
    worker = _take()
    timer = threading.Timer(max(0.1, timeout_s), worker.process.kill)
    timer.daemon = True
    timer.start()
    final = None
    try:
        final = _serve(worker, web, code, call, params)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        out.error = f"the program's process stopped: {type(exc).__name__}: {exc}"
    finally:
        timer.cancel()
        worker.stop()
    out.seconds = time.monotonic() - started
    if final is None:
        if out.seconds >= timeout_s - 0.05:
            out.error = f"TimeoutError: the program ran longer than {timeout_s:.0f} s"
        else:
            out.error = out.error or "the program's process stopped (out of memory or refused)"
        return out
    out.printed, out.error, out.value = str(final["printed"]), str(final["error"]), final["value"]
    out.has_value = bool(final["has_value"]) and not out.error
    out.needs_approval = final["kind"] == "NeedsApproval" or bool(getattr(web, "refused", ()))
    if out.needs_approval and not out.error:
        refused = getattr(web, "refused", ())
        out.error = f"this step sends data and needs the user's approval: {refused[-1]}" if refused else "NeedsApproval"
        out.has_value = False
    return out


def _serve(worker: _Worker, web, code: str, call: str, params: dict[str, Any] | None = None) -> dict | None:
    """Answer the program's requests until it is done; None when its process ended without a result."""
    inbox, outbox = worker.process.stdout, worker.process.stdin
    if not (receive(inbox) or {}).get("ready"):
        return None
    send(outbox, {"code": code, "call": call, "params": params})
    sent: dict[int, int] = {}
    sessions: dict[int, Any] = {}

    def packed(pages: list) -> dict:
        items = []
        for page in pages:
            known = id(page) in sent
            number = sent.setdefault(id(page), len(sent))
            items.append({"id": number, "data": None if known else page.packed()})
        return {"pages": items}

    while True:
        message = receive(inbox)
        if message is None or message.get("done"):
            return message
        try:
            if message["op"] == "get":
                reply = packed(web.get_many(message["urls"], render=message["render"], wait_for=message["wait_for"]))
            elif message["op"] == "browser":
                sessions[message["id"]] = web.browser(message["url"])
                reply = {}
            elif message["op"] == "session" and message["call"] in _SESSION_CALLS:
                value = getattr(sessions[message["id"]], message["call"])(*message["args"])
                reply = packed([value]) if message["call"] == "page" else {}
            else:
                reply = {"error": "PageError", "text": "unknown request"}
        except Exception as exc:  # noqa: BLE001 - the program sees the failure and can react
            kind = "NeedsApproval" if isinstance(exc, NeedsApproval) else (
                "TimeoutError" if isinstance(exc, TimeoutError) else "PageError")
            text = str(exc) if kind != "PageError" or type(exc).__name__ == "PageError" else f"{type(exc).__name__}: {exc}"
            reply = {"error": kind, "text": text[:800]}
        send(outbox, reply)


_SESSION_CALLS = frozenset({"fill", "choose", "check", "click", "press", "scroll", "wait", "wait_for", "go", "page", "close"})


def _finite_number(value: Any) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value != value or abs(value) == float("inf"):
        return None
    return value


def _signed_literal(node: ast.AST) -> int | float | None:
    """The number written by a chain of unary plus and minus, such as ``-100``."""
    sign = 1
    current = node
    while isinstance(current, ast.UnaryOp) and isinstance(current.op, (ast.UAdd, ast.USub)):
        if isinstance(current.op, ast.USub):
            sign = -sign
        current = current.operand
    if not isinstance(current, ast.Constant):
        return None
    number = _finite_number(current.value)
    if number is None:
        return None
    return -number if sign < 0 else number


def _number_spelling(text: str) -> float | None:
    """The number a whole literal spells, when the text is that number and nothing else."""
    try:
        number = float(text)
    except (ValueError, OverflowError):
        return None
    if number != number or abs(number) == float("inf"):
        return None
    return float(number)


def _text_literal(node: ast.AST, *, numbers: bool = False) -> str | None:
    """Text written by string literals joined with ``+`` or an f-string. Numbers stay math, not text."""
    if isinstance(node, ast.JoinedStr):
        parts: list[str] = []
        for part in node.values:
            if isinstance(part, ast.FormattedValue):
                if part.format_spec is not None or part.conversion not in (-1, None):
                    return None
                piece = _text_literal(part.value, numbers=True)
            else:
                piece = _text_literal(part)
            if piece is None:
                return None
            parts.append(piece)
        return "".join(parts)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _text_literal(node.left), _text_literal(node.right)
        if left is None or right is None:
            return None
        return left + right
    if isinstance(node, ast.Call) and node.args and not node.keywords:
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr == "join" and isinstance(node.args[0], (ast.List, ast.Tuple)):
            sep = _text_literal(func.value)
            parts = []
            if sep is None:
                return None
            for part in node.args[0].elts:
                piece = _text_literal(part)
                if piece is None:
                    return None
                parts.append(piece)
            return sep.join(parts)
    if isinstance(node, ast.Constant):
        if isinstance(node.value, str):
            return node.value
        if isinstance(node.value, bytes):
            try:
                return node.value.decode()
            except UnicodeDecodeError:
                return None
        if numbers:
            number = _finite_number(node.value)
            if number is not None:
                return str(number)
        return None
    if numbers and isinstance(node, ast.UnaryOp):
        number = _signed_literal(node)
        if number is not None:
            return str(number)
    return None


def typed_in(code: str, value: Any, goal: str, params: dict[str, Any] | None = None) -> list[str]:
    """Answer values that are written out in the program instead of being read from a page.

    A value also named by the goal or supplied in ``params`` is fine (a label to choose between, or a searched term);
    so are true, false, null and small counts.
    """
    literals: set[Any] = set()

    def add_text(text: str) -> None:
        folded = " ".join(text.split()).casefold()
        if not folded:
            return
        literals.add(folded)
        number = _number_spelling(folded)
        if number is not None:
            literals.add(number)

    def add_number(number: Any) -> None:
        number = _finite_number(number)
        if number is None:
            return
        literals.add(float(number))
        if abs(number) > 12:
            add_text(str(number))

    for node in ast.walk(ast.parse(code)):
        if isinstance(node, ast.Constant):
            if isinstance(node.value, str):
                add_text(node.value)
            elif isinstance(node.value, bytes):
                try:
                    add_text(node.value.decode())
                except UnicodeDecodeError:
                    pass
            else:
                add_number(node.value)
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            add_number(_signed_literal(node))
        elif isinstance(node, (ast.BinOp, ast.JoinedStr, ast.Call)):
            folded = _text_literal(node)
            if folded:
                add_text(folded)
    param_text = ""
    if isinstance(params, dict):
        param_text = " " + json.dumps(params, ensure_ascii=False)
    asked = " ".join((goal + param_text).split()).casefold()
    goal_with_params = goal + param_text
    found: list[str] = []

    def walk(item: Any) -> None:
        if isinstance(item, dict):
            for child in item.values():
                walk(child)
        elif isinstance(item, (list, tuple)):
            for child in item:
                walk(child)
        elif isinstance(item, str):
            text = " ".join(item.split()).casefold()
            number = _number_spelling(text)
            spelled = number is not None and abs(number) > 12 and float(number) in literals
            if text not in asked and ((len(text) >= 3 and text in literals) or (len(text) < 3 and spelled)):
                found.append(item)
        elif isinstance(item, (int, float)) and not isinstance(item, bool):
            if abs(item) > 12 and float(item) in literals and not re.search(
                    rf"(?<!\d){re.escape(str(item))}(?!\d)", goal_with_params):
                found.append(str(item))

    walk(value)
    return found
