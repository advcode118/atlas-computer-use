"""Importing the Compass stdio MCP server must not start Chromium or call a model.

``import atlas.compass.mcp_server`` builds tool functions only. A warm browser
(``warm_up`` / ``prewarm_worker`` / a worker or Chromium process) and any LLM
call belong to a later tool invocation, never to import.
"""
from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
import threading
import traceback
from pathlib import Path

_WARM_CALLS = frozenset({
    "warm_up",
    "prewarm_worker",
    "_prewarm_worker_once",
    "launch_chromium",
    "sync_playwright",
})
_LLM_CALLS = frozenset({
    ("call", "llm.py"),
    ("call", "providers.py"),
    ("complete", "providers.py"),
    ("_http_post", "llm.py"),
    ("_http_client", "llm.py"),
    ("_anthropic_http_client", "providers.py"),
})
_BROWSER_MARKERS = ("chromium", "chrome", "ms-playwright", "playwright", "worker.py")
_MAX_VIOLATIONS = 20


def _command_blob(executable, argv) -> str:
    parts = []
    if executable:
        parts.append(str(executable))
    if isinstance(argv, (list, tuple)):
        parts.extend(str(part) for part in argv)
    elif argv:
        parts.append(str(argv))
    return " ".join(parts).lower()


def _is_browser_launch(executable, argv) -> bool:
    blob = _command_blob(executable, argv)
    return any(marker in blob for marker in _BROWSER_MARKERS)


def _atlas_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _run_probe(env_updates: dict[str, str], timeout: float = 90) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    root = str(_atlas_root())
    previous = env.get("PYTHONPATH")
    env["PYTHONPATH"] = root if not previous else root + os.pathsep + previous
    env.update(env_updates)
    return subprocess.run(
        [sys.executable, str(Path(__file__).resolve())],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        cwd=root,
        timeout=timeout,
        check=False,
    )


def _load_report(proc: subprocess.CompletedProcess[str]) -> dict:
    lines = [line for line in (proc.stdout or "").splitlines() if line.startswith("{")]
    if not lines:
        raise AssertionError(f"probe produced no report\nstdout={proc.stdout!r}\nstderr={proc.stderr!r}")
    return json.loads(lines[-1])


def probe() -> int:
    """Import the requested module and report warm-browser or LLM side effects."""
    violations: list[dict] = []

    def add(item: dict) -> None:
        if len(violations) < _MAX_VIOLATIONS:
            violations.append(item)

    def tracer(frame, event, arg):
        if event != "call":
            return tracer
        name = frame.f_code.co_name
        filename = Path(frame.f_code.co_filename).name
        if name in _WARM_CALLS or (name, filename) in _LLM_CALLS:
            add({"kind": "call", "name": name, "file": filename})
        return tracer

    def audit(event, args):
        if event == "subprocess.Popen":
            executable = args[0] if args else None
            argv = args[1] if len(args) > 1 else None
            if _is_browser_launch(executable, argv):
                add({
                    "kind": "process",
                    "name": "Popen",
                    "file": _command_blob(executable, argv)[:300],
                })
        elif event in {"socket.connect", "socket.bind"}:
            add({"kind": "socket", "name": event, "file": repr(args)[:300]})

    trip_path = os.environ.get("ATLAS_PROBE_TRIP_PATH")
    root = str(_atlas_root())
    if root not in sys.path:
        sys.path.insert(0, root)
    if trip_path:
        sys.path.insert(0, trip_path)

    sys.addaudithook(audit)
    sys.settrace(tracer)
    threading.settrace(tracer)
    targets = [part.strip() for part in os.environ.get("ATLAS_PROBE_IMPORT", "atlas.compass.mcp_server").split(",") if part.strip()]
    try:
        imported = None
        for target in targets:
            imported = importlib.import_module(target)
        if targets == ["atlas.compass.mcp_server"] and not callable(getattr(imported, "create_mcp_server", None)):
            add({"kind": "missing", "name": "create_mcp_server", "file": "mcp_server.py"})
        if os.environ.get("ATLAS_PROBE_CHECK_RUNTIME") == "1":
            _check_runtime(add)
    except Exception:
        traceback.print_exc()
        print(json.dumps({"violations": violations, "imported": targets, "error": True}))
        return 2
    finally:
        sys.settrace(None)
    print(json.dumps({"violations": violations, "imported": targets}))
    return 1 if violations else 0


def _check_runtime(add) -> None:
    import atlas.llm as llm
    import atlas.providers as providers
    import atlas.runtime as runtime

    if runtime.WORKER.workers:
        add({"kind": "workers", "name": "WORKER", "file": "runtime.py"})
    thread = runtime._PREWARM_THREAD
    if thread is not None:
        add({"kind": "prewarm_thread", "name": "prewarm_worker", "file": "runtime.py"})
    if llm._HTTP_CLIENT is not None:
        add({"kind": "llm_client", "name": "_http_client", "file": "llm.py"})
    if providers._ANTHROPIC_HTTP_CLIENT is not None:
        add({"kind": "llm_client", "name": "_anthropic_http_client", "file": "providers.py"})
    for thread in threading.enumerate():
        if thread is threading.main_thread():
            continue
        if any(token in thread.name.lower() for token in ("prewarm", "chromium", "playwright", "worker")):
            add({"kind": "thread", "name": thread.name, "file": ""})


def test_stdio_mcp_import_does_not_warm_up_or_call_a_model():
    proc = _run_probe({
        "ATLAS_PROBE_IMPORT": "atlas.compass.mcp_server",
        "ATLAS_PROBE_CHECK_RUNTIME": "1",
    })
    report = _load_report(proc)
    assert proc.returncode == 0, f"{report}\nstderr={proc.stderr!r}"
    assert report["violations"] == []
    assert report["imported"] == ["atlas.compass.mcp_server"]


def test_import_guard_fails_when_warm_up_or_llm_call_runs_at_import(tmp_path):
    (tmp_path / "warm_side.py").write_text(
        "def warm_up():\n    return None\n\nwarm_up()\n",
        encoding="utf-8",
    )
    (tmp_path / "llm.py").write_text(
        "def call(model, system, user, **kwargs):\n    return None\n\ncall('model', 'system', 'user')\n",
        encoding="utf-8",
    )
    assert _is_browser_launch(None, [sys.executable, "-I", r"C:\atlas\atlas\worker.py"])
    assert _is_browser_launch("chromium", ["--headless"])
    assert not _is_browser_launch(sys.executable, ["-c", "print(1)"])

    proc = _run_probe({
        "ATLAS_PROBE_IMPORT": "warm_side,llm",
        "ATLAS_PROBE_CHECK_RUNTIME": "0",
        "ATLAS_PROBE_TRIP_PATH": str(tmp_path),
    })
    report = _load_report(proc)
    assert proc.returncode == 1, f"{report}\nstderr={proc.stderr!r}"
    assert {(item["name"], item["file"]) for item in report["violations"]} == {
        ("warm_up", "warm_side.py"),
        ("call", "llm.py"),
    }


if __name__ == "__main__":
    raise SystemExit(probe())
