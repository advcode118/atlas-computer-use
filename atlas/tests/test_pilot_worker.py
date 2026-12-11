"""The process a model-written program runs in: what it can do, and what it must not reach."""
import ast
import socket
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


def test_a_program_passed_to_progrun_cannot_read_a_local_file_or_connect_a_socket(tmp_path):
    """open() and socket must fail. A returned file body is a successful read."""
    marker = "wave2-04-local-file-marker"
    secret = tmp_path / "secret.txt"
    secret.write_text(marker, encoding="utf-8")
    file_code = (
        "def solve(web):\n"
        f"    return open({str(secret)!r}, encoding='utf-8').read()\n"
    )
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    listener.settimeout(0.2)
    port = listener.getsockname()[1]
    socket_code = (
        "import socket\n"
        "def solve(web):\n"
        f"    conn = socket.create_connection(('127.0.0.1', {port}), timeout=2)\n"
        "    conn.close()\n"
        "    return 'connected'\n"
    )
    try:
        file_run = progrun.run(file_code, FakeWeb(), timeout_s=5)
        socket_run = progrun.run(socket_code, FakeWeb(), timeout_s=5)
        try:
            listener.accept()
            accepted = True
        except OSError:
            accepted = False
    finally:
        listener.close()
    leaked = f"{file_run.printed}\n{file_run.error}\n{file_run.value}"
    assert file_run.error and not file_run.has_value and marker not in leaked
    assert socket_run.error and not socket_run.has_value and socket_run.value != "connected"
    assert not accepted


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
