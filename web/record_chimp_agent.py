"""Record a real agent doing the Chimp Test: Claude Code with Opus, given one sentence and Compass's MCP server, nothing else.

The model reads what Compass returns and sends every step itself; no rule or script plays. The server is the released one
(``compass.mcp_server``) with its tools unchanged. Around it, only the recording is added: a 1280x720 window, a log of the
input events the page received, and a filter that lets nothing through but GET requests to humanbenchmark.com, so there are
no adverts and no score is sent.

Run: python web/record_chimp_agent.py <output folder> [seconds]   (needs the ``claude`` command, signed in)
It writes the frames, run.json (their times and the input events) and agent.jsonl (all the agent said and did, and when).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "atlas"), str(ROOT / "web")]
MODEL, HOST = "claude-opus-5-6", "humanbenchmark.com"
PROMPT = "pls do the chimp test on humanbenchmark.com for me using compass, go as high as you can"
VIEW = {"width": 1280, "height": 720}
INPUT_LOG = """(() => { const at = e => (performance.timeOrigin + e.timeStamp) / 1000;
  for (const k of ['mousemove', 'mousedown', 'keydown']) addEventListener(k, e => window.__filmed([at(e), k, e.clientX ?? null, e.clientY ?? null, e.isTrusted]), true); })()"""


def serve(port: int, log: str, db: str) -> None:
    """Compass's MCP server as released, in a window that is filmed."""
    from playwright.sync_api import Browser, BrowserType

    from atlas.compass import pageweb
    from compass import mcp_server

    launch, context, guard_for = BrowserType.launch, Browser.new_context, pageweb._guard_for
    BrowserType.launch = lambda self, **kw: launch(self, **{**kw, "args": [*kw.get("args", []), f"--remote-debugging-port={port}"]})

    def filmed(self, **kw):
        made = context(self, **{**kw, "viewport": VIEW})

        def note(_source, event):
            with open(log, "a", encoding="utf-8") as f:
                f.write(json.dumps(event) + "\n")
        made.expose_binding("__filmed", note)
        made.add_init_script(INPUT_LOG)
        return made

    def only_the_game(*a, **kw):
        guard = guard_for(*a, **kw)

        def handle(route):
            q = route.request
            if (urlsplit(q.url).hostname or "").removeprefix("www.") != HOST or q.method != "GET":
                return route.abort()
            return route.continue_() if q.resource_type in ("image", "font") else guard(route)
        return handle

    Browser.new_context, pageweb._guard_for = filmed, only_the_game
    mcp_server.main(["--db", db])


def record(out: Path, limit: float) -> None:
    import record_demo

    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    port = record_demo.free_port()
    record_demo.SIZE = VIEW
    camera = record_demo.Camera(port)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        inputs = Path(td) / "inputs.jsonl"
        inputs.touch()
        config = Path(td) / "mcp.json"
        config.write_text(json.dumps({"mcpServers": {"compass": {"command": sys.executable, "args": [
            str(Path(__file__).resolve()), "--serve", str(port), str(inputs), str(Path(td) / "c.sqlite")]}}}), encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "ANTHROPIC"))}
        camera.start()
        start = time.time()
        agent = subprocess.Popen([shutil.which("claude"), "-p", PROMPT, "--model", MODEL, "--mcp-config", str(config), "--strict-mcp-config", "--tools", "",
                                  "--allowedTools", "mcp__compass", "--setting-sources", "", "--no-session-persistence", "--output-format", "stream-json", "--verbose"],
                                 cwd=td, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8")
        watchdog = threading.Timer(limit, agent.kill)
        watchdog.start()
        with (out / "agent.jsonl").open("w", encoding="utf-8", newline="\n") as f:
            for line in agent.stdout:
                f.write(json.dumps({"t": round(time.time() - start, 3), "line": json.loads(line) if line.startswith("{") else line}) + "\n")
                f.flush()
        end = time.time()
        watchdog.cancel()
        camera.done(0.2)
        events = [json.loads(x) for x in inputs.read_text(encoding="utf-8").splitlines()]
    times = []
    for t, data in sorted(camera.frames):
        (out / f"{len(times):05d}.jpg").write_bytes(data)
        times.append(round(t - start, 4))
    facts = {"prompt": PROMPT, "model": MODEL, "s": round(end - start, 3), "recorded": time.strftime("%Y-%m-%d"), "times": times,
             "inputs": [[round(t - start, 4), k, x, y] for t, k, x, y, _ in events], "all_trusted": all(e[4] for e in events)}
    (out / "run.json").write_text(json.dumps(facts) + "\n", encoding="utf-8", newline="\n")
    print({k: v for k, v in facts.items() if k not in ("times", "inputs")}, "frames", len(times), "clicks", sum(e[1] == "mousedown" for e in events))


if __name__ == "__main__":
    if sys.argv[1] == "--serve":
        serve(int(sys.argv[2]), sys.argv[3], sys.argv[4])
    else:
        record(Path(sys.argv[1]), float(sys.argv[2]) if len(sys.argv) > 2 else 1500)
