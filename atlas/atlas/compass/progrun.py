"""Run a model-written program against ``web`` with no way to reach the machine it runs on.

The program is checked before it runs: no private names, no file, process or import access beyond a short list of
pure modules (offered as plain function bundles, so no module can be walked to another). It runs in its own thread
under a time limit, and everything it prints is returned.
"""
from __future__ import annotations

import ast
import builtins
import collections
import ctypes
import datetime
import decimal
import fractions
import functools
import html
import itertools
import json
import math
import operator
import re
import statistics
import string
import threading
import time
import traceback
import types
import unicodedata
import urllib.parse
from typing import Any

PRINT_LIMIT = 14_000
_BUILTINS = ("abs all any bool bytes chr dict divmod enumerate filter float frozenset int isinstance issubclass iter len "
             "list map max min next ord pow range repr reversed round set slice sorted str sum tuple zip hash format "
             "Exception ValueError KeyError IndexError TypeError AssertionError RuntimeError StopIteration "
             "AttributeError ZeroDivisionError LookupError ArithmeticError").split()
_FORBIDDEN = {"eval", "exec", "compile", "open", "input", "globals", "locals", "vars", "dir", "getattr", "setattr",
              "delattr", "breakpoint", "memoryview", "object", "super", "type", "classmethod", "staticmethod"}


class ProgramRejected(ValueError):
    """The program uses something programs may not use."""


def _bundle(module) -> types.SimpleNamespace:
    return types.SimpleNamespace(**{
        key: value for key, value in vars(module).items()
        if not key.startswith("_") and not isinstance(value, types.ModuleType)})


_MODULES: dict[str, Any] = {m.__name__: _bundle(m) for m in (
    re, json, math, statistics, itertools, functools, datetime, decimal, fractions, html, operator, string, unicodedata,
    collections)}
_MODULES["urllib.parse"] = _bundle(urllib.parse)
_MODULES["urllib"] = types.SimpleNamespace(parse=_MODULES["urllib.parse"])
del _MODULES["operator"].attrgetter, _MODULES["operator"].methodcaller  # both reach names the check cannot see


def _import(name, globals=None, locals=None, fromlist=(), level=0):  # noqa: A002 - the import protocol's names
    if level or name not in _MODULES:
        raise ImportError(f"import of {name!r} is not available; use web, page objects and: {', '.join(sorted(_MODULES))}")
    return _MODULES[name] if fromlist or "." not in name else _MODULES[name.split(".")[0]]


def check(code: str) -> ast.Module:
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        raise ProgramRejected(f"SyntaxError: {exc}") from exc
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr.startswith("_"):
            raise ProgramRejected(f"private attribute {node.attr!r} is not allowed")
        if isinstance(node, ast.Name) and (node.id.startswith("__") or node.id in _FORBIDDEN):
            raise ProgramRejected(f"name {node.id!r} is not allowed")
        if isinstance(node, (ast.ClassDef, ast.AsyncFunctionDef, ast.Await, ast.MatchClass)):
            raise ProgramRejected(f"{type(node).__name__} is not allowed")
        if isinstance(node, (ast.Import, ast.ImportFrom)) and any(a.name.startswith("_") for a in node.names):
            raise ProgramRejected("private imports are not allowed")
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and "__" in node.value and "{" in node.value:
            raise ProgramRejected("format strings with '__' are not allowed")
    return tree


class Run:
    """What one run of a program gave: printed text, an error if any, and the value ``solve`` returned."""

    def __init__(self):
        self.printed, self.error, self.value, self.has_value, self.seconds = "", "", None, False, 0.0
        self.exception: BaseException | None = None
        self.pages: list = []


def run(code: str, web, *, timeout_s: float = 60.0, call: str = "solve") -> Run:
    """Run ``code``; when it defines ``solve(web)`` call it and keep its return value."""
    out = Run()
    started = time.monotonic()
    try:
        tree = check(code)
    except ProgramRejected as exc:
        out.error, out.exception = str(exc), exc
        return out
    printed: list[str] = []
    size = 0

    def emit(*args, sep=" ", end="\n", **_):
        nonlocal size
        text = str(sep).join(str(a) for a in args) + str(end)
        if size < PRINT_LIMIT:
            printed.append(text[:PRINT_LIMIT - size])
            if size + len(text) >= PRINT_LIMIT:
                printed.append("\n... [output cut]")
        size += len(text)

    allowed = {name: getattr(builtins, name) for name in _BUILTINS}
    allowed.update(print=emit, __import__=_import, hasattr=lambda o, n: not str(n).startswith("_") and hasattr(o, n))
    env: dict[str, Any] = {"__builtins__": allowed, "__name__": "program", "web": web}
    env.update({name: module for name, module in _MODULES.items() if "." not in name})
    has_solve = any(isinstance(n, ast.FunctionDef) and n.name == call for n in tree.body)

    def work() -> None:
        try:
            exec(compile(tree, "<program>", "exec"), env)  # noqa: S102 - checked above, no machine access in env
            if has_solve:
                out.value = env[call](web)
                out.has_value = True
        except BaseException as exc:  # noqa: BLE001 - reported to the model
            out.exception = exc
            frames = [f for f in traceback.extract_tb(exc.__traceback__) if f.filename == "<program>"]
            where = ""
            if frames:
                source = code.splitlines()
                line = frames[-1].lineno or 0
                where = f" at line {line}: {source[line - 1].strip()[:200] if 0 < line <= len(source) else ''}"
            out.error = f"{type(exc).__name__}: {str(exc)[:600]}{where}"

    thread = threading.Thread(target=work, daemon=True, name="atlas-pilot-program")
    thread.start()
    thread.join(timeout_s)
    if thread.is_alive():
        ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(thread.ident or 0), ctypes.py_object(TimeoutError))
        thread.join(1.0)
        out.error = f"TimeoutError: the program ran longer than {timeout_s:.0f} s"
        out.has_value = False
    out.printed = "".join(printed)
    out.seconds = time.monotonic() - started
    return out


def typed_in(code: str, value: Any, goal: str) -> list[str]:
    """Answer values that are written out in the program instead of being read from a page.

    A value also named by the goal is fine (a label to choose between); so are true, false, null and small counts.
    """
    literals: set[Any] = set()
    for node in ast.walk(ast.parse(code)):
        if isinstance(node, ast.Constant):
            if isinstance(node.value, str):
                literals.add(" ".join(node.value.split()).casefold())
            elif isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
                literals.add(float(node.value))
    asked = " ".join(goal.split()).casefold()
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
            if len(text) >= 3 and text in literals and text not in asked:
                found.append(item)
        elif isinstance(item, (int, float)) and not isinstance(item, bool):
            if abs(item) > 12 and float(item) in literals and not re.search(
                    rf"(?<!\d){re.escape(str(item))}(?!\d)", goal):
                found.append(str(item))

    walk(value)
    return found
