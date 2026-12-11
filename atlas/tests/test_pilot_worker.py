"""The process a model-written program runs in: what it can do, and what it must not reach."""
import ast
import datetime
import subprocess
import sys
from pathlib import Path

import pytest

from atlas.compass import progrun, progworker
from atlas.compass.pageweb import Page


class FakeWeb:
    def __init__(self):
        self.opened = []

    def get_many(self, urls, render=False, wait_for=""):
        pages = [Page(u, u, 200, "text/html", f"<title>T</title><p>{u}</p>") for u in urls]
        self.opened += pages
        return pages


def test_a_program_reads_pages_and_returns_plain_data():
    run = progrun.run("def solve(web):\n    p = web.get('https://a.example/x')\n    print(p.title)\n"
                      "    return {'t': p.title, 'd': datetime.datetime.strptime('1 May 2020', '%d %B %Y').date()}", FakeWeb())
    assert (run.has_value, run.value, run.printed) == (True, {"t": "T", "d": "2020-05-01"}, "T\n"), run.error


def test_plain_tuple_becomes_a_list_set_order_is_stable_and_none_stays_none():
    assert progworker.plain(("a", 1, None)) == ["a", 1, None]
    assert type(progworker.plain(())) is list
    assert progworker.plain(None) is None
    # {10, 2} and {2, 10} do not iterate the same way; the answer must not keep that order.
    assert progworker.plain({10, 2}) == progworker.plain({2, 10}) == [2, 10]
    assert progworker.plain(set("bac")) == progworker.plain(set("cab")) == ["a", "b", "c"]
    assert progworker.plain(frozenset((3, 1))) == [1, 3]


def test_plain_does_not_return_a_page_or_a_custom_instance():
    class Box:
        def __str__(self):
            return "looks like data"

    class Count(int):
        pass

    page = Page("https://a.example/x", "https://a.example/x", 200, "text/html", "<title>T</title><p>x</p>")
    with pytest.raises(TypeError, match="not an answer"):
        progworker.plain(page)
    with pytest.raises(TypeError, match="not an answer"):
        progworker.plain(Box())
    with pytest.raises(TypeError, match="not an answer"):
        progworker.plain({"page": page})
    with pytest.raises(TypeError, match="not an answer"):
        progworker.plain(map(int, [1]))
    assert progworker.plain(Count(4)) == 4 and type(progworker.plain(Count(4))) is int
    assert progworker.plain(datetime.date(2020, 5, 1)) == "2020-05-01"


def test_a_program_that_returns_a_page_is_not_an_answer():
    run = progrun.run("def solve(web):\n    return web.get('https://a.example/x')", FakeWeb())
    assert not run.has_value and "not an answer" in run.error, run.error


def test_an_error_names_the_line():
    run = progrun.run("def solve(web):\n    x = []\n    return x[3]", FakeWeb())
    assert run.error == "IndexError: list index out of range at line 3: return x[3]" and not run.has_value


def test_a_program_that_swallows_every_error_is_still_stopped():
    run = progrun.run("while True:\n    try:\n        pass\n    except Exception:\n        pass", FakeWeb(), timeout_s=1.5)
    assert "ran longer" in run.error and run.seconds < 5


@pytest.mark.parametrize("code", [
    "import os", "x = ().__class__", "print(json.JSONEncoder().iterencode([]).gi_frame)", "open('x')",
    "print('{0.__class__}'.format(1))", "class A: pass",
])
def test_programs_are_filtered_first(code):
    assert progrun.run(code, FakeWeb()).error


ESCAPES = {
    "read a file": "open(r'{file}').read()",
    "list a folder": "__import__('os').listdir('.')",
    "start a process": "__import__('subprocess').run(['whoami'])",
    "shell": "__import__('os').system('whoami')",
    "connect out": "__import__('socket').create_connection(('1.1.1.1', 53), 2)",
    "load native code": "__import__('ctypes').CDLL('evil')",
    "read frames": "__import__('sys')._getframe()",
}


@pytest.mark.parametrize("name", ESCAPES)
def test_the_locked_process_refuses_even_code_with_every_builtin(name):
    """The filter is switched off here and the program gets real builtins: the process itself must hold."""
    code = "result = " + ESCAPES[name].format(file=Path(__file__))
    harness = (
        "import sys, builtins; sys.path.insert(0, {root!r})\n"
        "from atlas.compass import pagedoc, progworker\n"
        "import os, subprocess, socket, ctypes\n"
        "progworker._lock_down()\n"
        "try:\n    exec({code!r}, {{'__builtins__': builtins}})\n"
        "except PermissionError as e:\n    print('refused')\n"
        "else:\n    print('ESCAPED')\n"
    ).format(root=str(Path(progworker.__file__).parents[2]), code=code)
    out = subprocess.run([sys.executable, "-c", harness], capture_output=True, text=True, timeout=60)
    assert out.stdout.strip() == "refused", out.stdout + out.stderr[-500:]


def test_the_worker_sees_no_secrets(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-secret")
    monkeypatch.setenv("ATLAS_PLAN_CACHE_DIR", "x")
    seen = {}
    monkeypatch.setattr(progrun.subprocess, "Popen", lambda *a, **k: seen.update(k) or (_ for _ in ()).throw(OSError()))
    with pytest.raises(OSError):
        progrun._Worker()
    assert "sk-test-secret" not in str(seen["env"]) and not any(k.startswith("ATLAS_") for k in seen["env"])


def test_one_program_cannot_change_the_next():
    progrun.run("json.loads = None", FakeWeb())
    assert progrun.run("def solve(web):\n    return json.loads('[1]')", FakeWeb()).value == [1]


def test_check_accepts_ordinary_programs():
    assert isinstance(progrun.check("def solve(web):\n    return sorted(re.findall('a', 'aa'))"), ast.Module)
