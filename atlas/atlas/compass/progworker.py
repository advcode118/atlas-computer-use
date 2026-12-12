"""The process a model-written program runs in. It holds no secrets and can reach nothing but its parent.

Started ahead of time with an empty environment, it loads its libraries, then switches on an audit hook that refuses
files, processes, sockets and native code for the rest of its life, and only then reads one program. The program's
``web`` asks the parent for pages over stdin/stdout. One process runs one program; the parent kills it on time-out.
"""
from __future__ import annotations

import ast
import builtins
import collections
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
import struct
import sys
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
_FRAMES = re.compile(r"^(gi|cr|ag|tb|f)_(frame|code|back|globals|locals|builtins|next|await|yieldfrom|running|lineno)$")


class ProgramRejected(ValueError):
    """The program uses something programs may not use."""


def check(code: str) -> ast.Module:
    """Refuse what no honest program needs. A first filter only: the process itself is the boundary."""
    if len(code) > 60_000:
        raise ProgramRejected("the program is too long")
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError) as exc:
        raise ProgramRejected(f"SyntaxError: {exc}") from exc
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and (node.attr.startswith("_") or _FRAMES.match(node.attr)):
            raise ProgramRejected(f"attribute {node.attr!r} is not allowed")
        if isinstance(node, ast.Name) and (node.id.startswith("__") or node.id in _FORBIDDEN):
            raise ProgramRejected(f"name {node.id!r} is not allowed")
        if isinstance(node, (ast.ClassDef, ast.AsyncFunctionDef, ast.Await, ast.MatchClass)):
            raise ProgramRejected(f"{type(node).__name__} is not allowed")
        if isinstance(node, (ast.Import, ast.ImportFrom)) and any(a.name.startswith("_") for a in node.names):
            raise ProgramRejected("private imports are not allowed")
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and "__" in node.value and "{" in node.value:
            raise ProgramRejected("format strings with '__' are not allowed")
    return tree


def _bundle(module) -> types.SimpleNamespace:
    return types.SimpleNamespace(**{
        key: value for key, value in vars(module).items()
        if not key.startswith("_") and not isinstance(value, types.ModuleType)})


_MODULES: dict[str, Any] = {m.__name__: _bundle(m) for m in (
    re, json, math, statistics, itertools, functools, datetime, decimal, fractions, html, operator, string, unicodedata,
    collections)}
_MODULES["urllib.parse"] = _bundle(urllib.parse)
_MODULES["urllib"] = types.SimpleNamespace(parse=_MODULES["urllib.parse"])
del _MODULES["operator"].attrgetter, _MODULES["operator"].methodcaller


def _import(name, globals=None, locals=None, fromlist=(), level=0):  # noqa: A002 - the import protocol's names
    if name == "_strptime" and not level:  # what datetime.strptime loads for itself; programs cannot name it
        return sys.modules[name]
    if level or name not in _MODULES:
        raise ImportError(f"import of {name!r} is not available; use web, page objects and: {', '.join(sorted(_MODULES))}")
    return _MODULES[name] if fromlist or "." not in name else _MODULES[name.split(".")[0]]


# ---- talking to the parent: a 4-byte length, then JSON -----------------------------------------------------------
def send(stream, message: dict) -> None:
    raw = json.dumps(message, ensure_ascii=False).encode("utf-8", "replace")
    stream.write(struct.pack(">I", len(raw)) + raw)
    stream.flush()


def receive(stream) -> dict | None:
    head = stream.read(4)
    if len(head) < 4:
        return None
    size = struct.unpack(">I", head)[0]
    raw = stream.read(size)
    return json.loads(raw) if len(raw) == size else None


def _lock_down() -> None:
    refused = ("open", "os.", "subprocess.", "socket.", "ctypes.", "shutil.", "tempfile.", "winreg.", "msvcrt.", "_winapi.",
               "pty.", "signal.", "mmap.", "glob.", "pathlib.", "sqlite3.", "urllib.", "http.", "ftplib.", "smtplib.",
               "webbrowser.", "code.__new__", "function.__new__", "gc.", "sys.setprofile", "sys.settrace", "sys._getframe",
               "marshal.", "pickle.", "cpython.run_", "syslog.")
    loaded = frozenset(sys.modules)

    def hook(event: str, args: tuple) -> None:
        if event == "import":
            if args and args[0] not in loaded:
                raise PermissionError(f"import of {args[0]} is refused")
        elif event.startswith(refused):
            raise PermissionError(f"{event} is refused")

    sys.addaudithook(hook)


def main() -> None:
    from . import pagedoc  # noqa: PLC0415 - loaded before the lock

    inbox, outbox = sys.stdin.buffer, sys.stdout.buffer
    # Use everything that loads itself on first use, while loading is still possible.
    import _strptime  # noqa: F401, PLC0415
    sample = pagedoc.Page("https://x.example/", "https://x.example/", 200, "text/html",
                          "<title>t</title><p class=a>x<table><tr><th>a<tr><td>1</table><a href=/b>b</a>")
    (sample.text, sample.tables, sample.links, sample.title, sample.ld_json(), sample.select("p.a:not(.b), td:nth-of-type(1)"),
     sample.soup.prettify(), sample.soup.find_all(string=re.compile("x")), datetime.datetime.strptime("1 May 2020", "%d %B %Y"),
     f"{decimal.Decimal('1.5'):.1f}", "é".encode("cp1252").decode("latin-1"), str(fractions.Fraction(1, 3)),
     statistics.median([1, 2]), urllib.parse.urlsplit("https://bücher.example/"))
    send(outbox, {"ready": True})
    _lock_down()

    job = receive(inbox)
    if job is None:
        return
    pages: dict[int, Any] = {}

    def ask(op: str, **args) -> Any:
        send(outbox, {"op": op, **args})
        reply = receive(inbox)
        if reply is None:
            raise RuntimeError("the program was stopped")
        if "error" in reply:
            raise _ERRORS.get(reply["error"], RuntimeError)(reply["text"])
        for item in reply.get("pages") or []:
            if item["data"] is not None:
                pages[item["id"]] = pagedoc.Page(**item["data"])
        return [pages[item["id"]] for item in reply.get("pages") or []]

    class Session:
        """A browser tab kept open by the parent."""

        def __init__(self, number: int):
            self._number = number

        def _do(self, name: str, *args):
            ask("session", id=self._number, call=name, args=args)
            return self

        def fill(self, target, value):
            return self._do("fill", str(target), str(value))

        def choose(self, target, option):
            return self._do("choose", str(target), str(option))

        def check(self, target, on=True):
            return self._do("check", str(target), bool(on))

        def click(self, target):
            return self._do("click", str(target))

        def press(self, key):
            return self._do("press", str(key))

        def scroll(self, times=3):
            return self._do("scroll", int(times))

        def wait(self, ms=1000):
            return self._do("wait", int(ms))

        def wait_for(self, what, ms=10000):
            return self._do("wait_for", str(what), int(ms))

        def go(self, url):
            return self._do("go", str(url))

        def page(self):
            return ask("session", id=self._number, call="page", args=[])[0]

        def close(self):
            return self._do("close")

    class ProgramWeb:
        """``web`` as the program sees it."""

        def __init__(self):
            self._sessions = 0

        def get(self, url, render=False, wait_for=""):
            return ask("get", urls=[str(url)], render=bool(render), wait_for=str(wait_for or ""))[0]

        def get_many(self, urls, render=False, wait_for=""):
            return ask("get", urls=[str(u) for u in urls], render=bool(render), wait_for=str(wait_for or ""))

        def browser(self, url):
            self._sessions += 1
            ask("browser", url=str(url), id=self._sessions)
            return Session(self._sessions)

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

    code = job["code"]
    out: dict[str, Any] = {"done": True, "error": "", "kind": "", "has_value": False, "value": None}
    try:
        tree = check(code)
        web = ProgramWeb()
        allowed = {name: getattr(builtins, name) for name in _BUILTINS}
        allowed.update(print=emit, __import__=_import,
                       hasattr=lambda o, n: not str(n).startswith("_") and hasattr(o, n))
        env: dict[str, Any] = {"__builtins__": allowed, "__name__": "program", "web": web}
        env.update({name: module for name, module in _MODULES.items() if "." not in name})
        exec(compile(tree, "<program>", "exec"), env)  # noqa: S102 - this process is the sandbox
        if any(isinstance(n, ast.FunctionDef) and n.name == job["call"] for n in tree.body):
            out["value"] = plain(env[job["call"]](web))
            out["has_value"] = True
    except BaseException as exc:  # noqa: BLE001 - reported to the parent
        line, tb = 0, exc.__traceback__
        while tb is not None:
            if tb.tb_frame.f_code.co_filename == "<program>":
                line = tb.tb_lineno
            tb = tb.tb_next
        source = code.splitlines()
        where = f" at line {line}: {source[line - 1].strip()[:200]}" if 0 < line <= len(source) else ""
        out["kind"] = type(exc).__name__
        out["error"] = str(exc) if isinstance(exc, ProgramRejected) else f"{type(exc).__name__}: {str(exc)[:600]}{where}"
    out["printed"] = "".join(printed)
    send(outbox, out)


def _not_an_answer(value: Any) -> bool:
    """A live program object or a custom instance, which must not be stored as an answer."""
    if value is None or type(value) in (str, bool, int, float, bytes, bytearray):
        return False
    if isinstance(value, (types.FunctionType, types.MethodType, types.BuiltinFunctionType, types.BuiltinMethodType,
                          types.ModuleType, types.GeneratorType, types.CoroutineType, types.AsyncGeneratorType)):
        return True
    root = (getattr(type(value), "__module__", "") or "").split(".", 1)[0]
    if root not in {"builtins", "__builtin__"} and root not in sys.stdlib_module_names:
        return True
    return root in {"builtins", "__builtin__"} and " object at 0x" in repr(value)


def _answer_order(item: Any) -> tuple:
    """Stable order for a converted set. Set iteration order is not part of the answer."""
    if isinstance(item, bool):
        return (0, int(item))
    if isinstance(item, (int, float)):
        return (1, item)
    if isinstance(item, str):
        return (2, item)
    if item is None:
        return (3, 0)
    return (4, json.dumps(item, ensure_ascii=False, sort_keys=True, separators=(",", ":")))


def plain(value: Any) -> Any:
    """The answer as plain JSON data. A page, session, or custom instance is not an answer."""
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if _not_an_answer(key):
                raise TypeError(f"{type(key).__name__} is not an answer")
            out[str(key)] = plain(item)
        return out
    if isinstance(value, (set, frozenset)):
        return sorted((plain(item) for item in value), key=_answer_order)
    if isinstance(value, (list, tuple)):
        return [plain(item) for item in value]
    if isinstance(value, bool):
        return bool(value)
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        number = float(value)
        return number if math.isfinite(number) else str(number)
    if value is None or type(value) is str:
        return value
    if isinstance(value, str):
        return str(value)
    if _not_an_answer(value):
        raise TypeError(f"{type(value).__name__} is not an answer")
    return str(value)


def _errors() -> dict[str, type[BaseException]]:
    from .pagedoc import NeedsApproval, PageError  # noqa: PLC0415
    return {"PageError": PageError, "NeedsApproval": NeedsApproval, "TimeoutError": TimeoutError}


if __name__ == "__main__":
    _ERRORS = _errors()
    main()
