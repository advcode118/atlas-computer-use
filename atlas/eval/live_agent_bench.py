"""Linux development pilot: PYTHONPATH=atlas python -m eval.live_agent_bench --live --output FILE.

Requires bubblewrap, PLAYWRIGHT_BROWSERS_PATH, a venv and local llama.cpp
on port 18937. Only the host holds the grader and can reach the internet.
"""
from __future__ import annotations

import argparse
import json
import math
import signal
import socketserver
import statistics
import subprocess
import sys
import sysconfig
import tempfile
import threading
import time
from collections import Counter
from contextlib import contextmanager, suppress
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
from playwright.sync_api import sync_playwright

from atlas.compass.discovery import public_link
from atlas.compass.pageweb import _http_client
from eval.real_web_bench import FAMILIES, grade

SITES = ("cairo_docs", "python_stdlib_docs")


class Gateway(BaseHTTPRequestHandler):
    """No general proxy: only live public HTML and local chat completions."""

    def log_message(self, *args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def reply(self, body, mime, status=200):
        with suppress(BrokenPipeError, ConnectionResetError):
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    def do_GET(self):
        parts = urlsplit(self.path)
        if parts.path == "/idle":
            return self.reply(b"", "text/plain")
        url = parse_qs(parts.query).get("url", [""])[0]
        if parts.path != "/document" or not public_link(self.server.root, url):
            return self.send_error(403)
        counts = self.server.counts
        counts["requests"] += 1
        if counts["requests"] > 12:
            return self.send_error(429)
        try:
            # Construct a new request, never using the client's cookie jar.
            client = _http_client()
            req = httpx.Request("GET", url, headers={"Accept": "text/html"})
            response = client.send(req, stream=True, follow_redirects=False)
            try:
                mime = response.headers.get("content-type", "")
                if (response.status_code != 200 or str(response.url) != url or "refresh" in response.headers
                        or mime.split(";")[0].strip().lower() != "text/html"):
                    counts["refused"] += 1
                    return self.send_error(403)
                body = bytearray()
                for chunk in response.iter_bytes():
                    body.extend(chunk)
                    if len(body) > 2_000_000:
                        return self.send_error(413)
                counts["documents"] += 1
                return self.reply(body, mime)
            finally:
                response.close()
                client.cookies.clear()
        except Exception as exc:
            counts[type(exc).__name__] += 1
            return self.send_error(502)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        counts = self.server.counts
        if self.path != "/v1/chat/completions" or not 0 < length <= 4_000_000 or counts["calls"] >= 8:
            return self.send_error(403)
        payload = json.loads(self.rfile.read(length))
        counts["calls"] += 1
        # Do not forward arbitrary model options or URLs from the sandbox.
        params = {key: payload[key] for key in ("tools", "tool_choice") if key in payload}
        if not isinstance(params.get("tool_choice", "auto"), str):
            counts["unsupported_tool_choice"] += 1
            return self.send_error(400, "llama.cpp requires a string tool_choice")
        messages = payload["messages"]
        for message in messages:
            if isinstance(message.get("content"), list):
                message["content"] = "\n".join(p["text"] for p in message["content"] if p["type"] == "text")
        with httpx.Client(trust_env=False, timeout=85) as client:
            response = client.post("http://127.0.0.1:18937/v1/chat/completions",
                                   json=dict(model="Qwen3-1.7B", messages=messages, temperature=0,
                                             cache_prompt=True, max_tokens=256, **params))
        if response.status_code == 200:
            counts["tokens"] += response.json()["usage"]["total_tokens"]
            for call in response.json()["choices"][0]["message"].get("tool_calls", []):
                if call["function"]["name"] == "python":
                    counts["python_actions"] += 1
        else:
            counts[f"model_http_{response.status_code}"] += 1
        self.reply(response.content, "application/json", response.status_code)


def command(gate, start):
    with sync_playwright() as pw:
        browsers = Path(pw.chromium.executable_path).parents[2]
    here = Path(__file__).resolve()
    return [
        "bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--clearenv",
        "--ro-bind", "/usr", "/usr", "--symlink", "usr/bin", "/bin",
        "--symlink", "usr/lib", "/lib", "--symlink", "usr/lib64", "/lib64",
        "--ro-bind", "/etc/fonts", "/etc/fonts", "--ro-bind", "/etc/ssl/certs", "/etc/ssl/certs",
        "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--tmpfs", "/dev/shm",
        "--ro-bind", sysconfig.get_path("purelib"), "/packages",
        "--ro-bind", str(browsers), "/browsers", "--ro-bind", str(here.parents[1] / "atlas"), "/src/atlas",
        "--ro-bind", str(here.with_name("live_agent_worker.py")), "/src/run.py",
        "--ro-bind", gate, "/run/compass.sock", "--chdir", "/tmp", "--setenv", "HOME", "/tmp",
        "--setenv", "PATH", "/usr/bin", "--setenv", "PYTHONPATH", "/packages:/src",
        "--setenv", "PLAYWRIGHT_BROWSERS_PATH", "/browsers", "--setenv", "ANONYMIZED_TELEMETRY", "false",
        "--setenv", "BH_TELEMETRY", "0", "--setenv", "BROWSER_USE_LOGGING_LEVEL", "error",
        "/usr/bin/python3", "-Bu", "/src/run.py", start,
    ]


@contextmanager
def isolated(start):
    with tempfile.TemporaryDirectory() as directory:
        gate = directory + "/agent.sock"
        with socketserver.UnixStreamServer(gate, Gateway) as server:
            server.root = start
            server.counts = Counter()
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                with subprocess.Popen(command(gate, start), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      text=True, encoding="utf8") as proc:
                    try:
                        yield proc, server
                    finally:
                        proc.stdin.close()
                        try:
                            proc.wait(timeout=10)
                        except subprocess.TimeoutExpired:
                            proc.kill()
            finally:
                server.shutdown()


def receive(proc, prefix):
    def expired(*_):
        proc.kill()
        raise TimeoutError("Isolated browser worker did not respond")

    previous = signal.signal(signal.SIGALRM, expired)
    signal.alarm(180)
    try:
        for line in proc.stdout:
            if line.startswith(prefix):
                return line[len(prefix):].strip()
        raise RuntimeError(f"Worker exited before {prefix}")
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


def summarize(rows):
    data = {}
    for arm in ("browser_use", "compass"):
        items = [row[arm] for row in rows]
        times = sorted(x["ms"] for x in items)
        data[arm] = {"mean_ms": round(statistics.mean(times), 2), "p90_ms": times[math.ceil(.9 * len(times)) - 1],
                     "outcomes": dict(Counter(x["outcome"] for x in items)),
                     **{k: sum(x.get(k, 0) for x in items) for k in ("calls", "tokens", "documents", "verified")}}
    paired = [r for r in rows if r["browser_use"]["outcome"] == r["compass"]["outcome"] == "fresh"]
    data["paired_fresh"] = len(paired)
    if paired:
        data["paired_speedup"] = round(sum(r["browser_use"]["ms"] for r in paired)
                                       / sum(r["compass"]["ms"] for r in paired), 3)
    return data


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists() or sys.prefix == sys.base_prefix:
        parser.error("Use a venv and a new output file")
    rows = []
    report = {"development_only": True, "model": "Qwen3-1.7B-Q8_0", "sites": SITES, "rows": rows,
              "model_profile": "browser_use.llm.compatible_profile",
              "mode": "Browser Use Agent, initial AX text, same-tab anonymous public HTML, six steps, shared llama.cpp KV"}
    for family in FAMILIES:
        if family.name not in SITES:
            continue
        with isolated(family.start) as (proc, server):
            report["browser_use_version"] = receive(proc, "READY ")
            for i, (subject, expected, evidence) in enumerate(family.subjects[:2]):
                task = family.prompt.format(subject)
                row = {"site": family.name, "visit": i + 1}
                arms = ("browser_use", "compass")
                for arm in arms if (i + SITES.index(family.name)) % 2 == 0 else reversed(arms):
                    server.counts = Counter()
                    began = time.monotonic()
                    print(json.dumps([arm, task]), file=proc.stdin, flush=True)
                    reply = json.loads(receive(proc, "ROW "))
                    stats = reply.get("stats", {"ms": round((time.monotonic() - began) * 1000, 2)})
                    # A cancelled Agent can leave llama.cpp finishing its request.
                    # This single-threaded gateway responds only after prior work.
                    with httpx.Client(transport=httpx.HTTPTransport(uds=server.server_address), timeout=100) as gate:
                        gate.get("http://local/idle").raise_for_status()
                    stats["total_elapsed_ms"] = round((time.monotonic() - began) * 1000, 2)
                    stats.update(server.counts)
                    stats["outcome"] = grade(reply.get("result", reply), expected, evidence)
                    if reply.get("error"):
                        stats["error"] = reply["error"]
                    row[arm] = stats
                    print(family.name, i, arm, stats, flush=True)
                rows.append(row)
    report["summary"] = summarize(rows)
    with args.output.open("x", encoding="utf8") as output:
        json.dump(report, output, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
