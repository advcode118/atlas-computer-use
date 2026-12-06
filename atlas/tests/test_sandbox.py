"""Offline behavioral checks for the worker sandbox, egress proxy and warm-pool speedups."""
from __future__ import annotations

import http.client
import http.server
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from atlas import runtime, sandbox, sandbox_proxy


class SandboxPageHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        body = b"<html><body><h1>sandbox fixture</h1><button id='mark'>mark</button></body></html>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def sandbox_http_server():
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), SandboxPageHandler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        yield SimpleNamespace(port=server.server_port, url=f"http://127.0.0.1:{server.server_port}")
        server.shutdown()
        thread.join(timeout=2)


def proxy_get(proxy: sandbox_proxy.EgressProxy, url: str) -> tuple[int, bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", proxy.port, timeout=5)
    try:
        conn.putrequest("GET", url)
        conn.putheader("Proxy-Authorization", proxy.auth_header)
        conn.endheaders()
        response = conn.getresponse()
        return response.status, response.read()
    finally:
        conn.close()


def test_egress_proxy_allows_allowlisted_loopback_and_blocks_disallowed_and_ssrf(sandbox_http_server):
    proxy = sandbox_proxy.EgressProxy().start()
    try:
        proxy.set_allowed_hosts(["127.0.0.1"], allow_loopback=True)
        status, body = proxy_get(proxy, f"{sandbox_http_server.url}/")
        assert status == 200 and b"sandbox fixture" in body

        disallowed_url = f"http://127.0.0.2:{sandbox_http_server.port}/"
        status, body = proxy_get(proxy, disallowed_url)
        assert status == 403 and b"egress host blocked" in body

        proxy.set_allowed_hosts(["169.254.169.254"])
        status, body = proxy_get(proxy, "http://169.254.169.254/latest/meta-data")
        assert status == 403 and b"egress target blocked" in body

        blocked = proxy.blocked_requests()
        assert any(entry["host"] == "127.0.0.2" and entry["reason"] == "host_not_allowed" for entry in blocked)
        assert any(entry["host"] == "169.254.169.254" and entry["reason"] == "ssrf_private_or_metadata"
                   for entry in blocked)
        assert all(entry["kind"] == "HTTP" and entry["seq"] for entry in blocked)
    finally:
        proxy.stop()
    assert not [thread for thread in threading.enumerate() if thread.name.startswith(f"atlas-egress-{proxy.port}")]


def test_connect_tunnel_and_proxy_authentication(sandbox_http_server):
    proxy = sandbox_proxy.EgressProxy().start()
    try:
        proxy.set_allowed_hosts(["127.0.0.1"], allow_loopback=True)
        unauthenticated = socket.create_connection(("127.0.0.1", proxy.port), timeout=3)
        unauthenticated.sendall(f"CONNECT 127.0.0.1:{sandbox_http_server.port} HTTP/1.1\r\n\r\n".encode("ascii"))
        assert b" 407 " in unauthenticated.recv(4096)
        unauthenticated.close()

        conn = socket.create_connection(("127.0.0.1", proxy.port), timeout=3)
        conn.sendall((f"CONNECT 127.0.0.1:{sandbox_http_server.port} HTTP/1.1\r\n"
                      f"Host: 127.0.0.1:{sandbox_http_server.port}\r\n"
                      f"Proxy-Authorization: {proxy.auth_header}\r\n\r\n").encode("ascii"))
        response = b""
        while b"\r\n\r\n" not in response:
            response += conn.recv(4096)
        assert response.startswith(b"HTTP/1.1 200 Connection Established")
        conn.sendall(b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
        body = b""
        while True:
            chunk = conn.recv(4096)
            if not chunk:
                break
            body += chunk
        assert b"sandbox fixture" in body
        conn.close()
    finally:
        proxy.stop()


def test_dynamic_allowlist_update_switches_hosts_with_sub_5ms_overhead(sandbox_http_server):
    proxy = sandbox_proxy.EgressProxy().start()
    try:
        proxy.set_allowed_hosts(["127.0.0.1"], allow_loopback=True)
        assert proxy_get(proxy, f"{sandbox_http_server.url}/")[0] == 200

        proxy.set_allowed_hosts(["169.254.169.254"], allow_loopback=True)
        assert proxy_get(proxy, f"{sandbox_http_server.url}/")[0] == 403

        samples = []
        for _ in range(100):
            start = time.perf_counter()
            proxy.set_allowed_hosts(["127.0.0.1"], allow_loopback=True)
            samples.append(time.perf_counter() - start)
            proxy.set_allowed_hosts(["169.254.169.254"], allow_loopback=True)
        assert max(samples) < 0.005

        proxy.set_allowed_hosts(["localhost"], allow_loopback=True)
        localhost_url = f"http://localhost:{sandbox_http_server.port}/"
        assert proxy_get(proxy, localhost_url)[0] == 200
    finally:
        proxy.stop()


def test_scrub_worker_env_strips_credentials_and_preserves_execution_parameters(tmp_path):
    source = {
        "PATH": r"C:\Windows\System32" if sys.platform == "win32" else "/usr/bin",
        "SYSTEMROOT": r"C:\Windows",
        "PLAYWRIGHT_BROWSERS_PATH": r"C:\pw-browsers",
        "PYTHONIOENCODING": "utf-8",
        "OPENAI_API_KEY": "openai-secret",
        "ANTHROPIC_API_KEY": "anthropic-secret",
        "ATLAS_OPENAI_KEY_FILE": r"C:\secrets\openai.key",
        "ATLAS_ANTHROPIC_KEY_FILE": r"C:\secrets\anthropic.key",
        "AWS_SECRET_ACCESS_KEY": "aws-secret",
        "AWS_ACCESS_KEY_ID": "aws-access",
        "GITHUB_TOKEN": "github-secret",
        "GH_TOKEN": "gh-secret",
        "CLAUDE_API_KEY": "claude-secret",
        "SPIDER_SESSION_KEY": "spider-secret",
        "ATLAS_EFFECT_CLASS": "read_only",
        "ATLAS_SANDBOX_PROXY_PORT": "12345",
    }
    scrubbed = sandbox.scrub_worker_env(source, scratch_dir=tmp_path)
    for key in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "ATLAS_OPENAI_KEY_FILE", "ATLAS_ANTHROPIC_KEY_FILE",
                "AWS_SECRET_ACCESS_KEY", "AWS_ACCESS_KEY_ID", "GITHUB_TOKEN", "GH_TOKEN", "CLAUDE_API_KEY",
                "SPIDER_SESSION_KEY"):
        assert key not in scrubbed
    assert scrubbed["ATLAS_EFFECT_CLASS"] == "read_only"
    assert scrubbed["ATLAS_SANDBOX_PROXY_PORT"] == "12345"
    assert scrubbed["PYTHONIOENCODING"] == "utf-8"
    assert scrubbed["TEMP"] == str((tmp_path / "tmp").resolve())
    assert scrubbed["TMP"] == str((tmp_path / "tmp").resolve())
    if sys.platform == "win32":
        assert scrubbed["SYSTEMROOT"] == r"C:\Windows"


@pytest.fixture(scope="session")
def installed_audit_sandbox(tmp_path_factory):
    scratch = tmp_path_factory.mktemp("atlas-audit-scratch")
    sandbox.install_python_sandbox_hook(scratch_dir=str(scratch), proxy_port=1)
    return scratch


def test_python_audit_hook_blocks_process_network_secret_and_file_escape(installed_audit_sandbox, tmp_path):
    scratch = installed_audit_sandbox
    secret_dir = tmp_path / ".cu-optimisation"
    secret_dir.mkdir()
    secret_file = secret_dir / "openai.key"
    secret_file.write_text("secret", encoding="utf-8")

    with sandbox.untrusted_script_guard():
        with pytest.raises(PermissionError, match="SANDBOX_BLOCKED"):
            subprocess.Popen([sys.executable, "-c", "pass"])
        with pytest.raises(PermissionError, match="SANDBOX_BLOCKED"):
            os.system("echo sandbox-escape")
        with pytest.raises(PermissionError, match="SANDBOX_BLOCKED"):
            open(secret_file, encoding="utf-8")
        with pytest.raises(PermissionError, match="SANDBOX_BLOCKED"):
            os.listdir(secret_dir)
        with pytest.raises(PermissionError, match="SANDBOX_BLOCKED"):
            open(tmp_path / "outside.txt", "w", encoding="utf-8")
        with pytest.raises(PermissionError, match="SANDBOX_BLOCKED"):
            socket.create_connection(("127.0.0.1", 9), timeout=0.2)

        inside = open(scratch / "inside.txt", "w", encoding="utf-8")
        inside.write("allowed")
        inside.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Job Objects are Windows-only")
def test_windows_job_object_assigns_process_and_kill_on_close():
    job = sandbox.create_windows_job(max_mem_mb=512, max_processes=8)
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        job.assign_pid(process.pid)
        assert process.poll() is None
    finally:
        job.close()
    process.wait(timeout=3)
    assert process.returncode is not None


def test_worker_pool_default_limit_is_parallel_and_explicit_one_is_honored(monkeypatch):
    monkeypatch.delenv("ATLAS_WORKERS", raising=False)
    assert runtime._Pool()._limit() >= 2
    monkeypatch.setenv("ATLAS_WORKERS", "1")
    assert runtime._Pool()._limit() == 1


def test_prewarm_worker_is_nonblocking_and_idempotent(monkeypatch):
    starts = []

    class SlowFakeWorker:
        def __init__(self):
            self.lock = threading.Lock()
            self.p = None
            self.dead = False
            self.generation = 0

        def _start(self):
            starts.append(time.monotonic())
            time.sleep(0.25)
            self.p = SimpleNamespace(poll=lambda: None)
            self.dead = False
            self.generation += 1

        def kill(self):
            self.dead = True
            self.p = None

    pool = runtime._Pool(factory=SlowFakeWorker)
    monkeypatch.setattr(runtime, "WORKER", pool)
    monkeypatch.setenv("ATLAS_WORKER", "1")
    start = time.perf_counter()
    runtime.prewarm_worker()
    runtime.prewarm_worker()
    elapsed = time.perf_counter() - start
    assert elapsed < 0.2
    deadline = time.monotonic() + 2
    while not starts and time.monotonic() < deadline:
        time.sleep(0.01)
    deadline = time.monotonic() + 2
    while pool.workers and pool.workers[0].p is None and time.monotonic() < deadline:
        time.sleep(0.01)
    runtime.prewarm_worker()
    assert len(starts) == 1
    assert len(pool.workers) == 1
    pool.kill()


@pytest.fixture
def fresh_worker_pool(monkeypatch):
    monkeypatch.setenv("ATLAS_WORKER", "1")
    monkeypatch.setenv("ATLAS_WORKERS", "1")
    monkeypatch.setenv("ATLAS_SANDBOX", "1")
    pool = runtime._Pool()
    monkeypatch.setattr(runtime, "WORKER", pool)
    yield pool
    pool.kill()


def write_simple_script(tmp_path: Path, name: str, body: str) -> str:
    path = tmp_path / name
    path.write_text("def run(page):\n" + "\n".join("    " + line for line in body.splitlines()) + "\n",
                    encoding="utf-8")
    return str(path)


def test_warm_worker_sandbox_allows_allowlisted_page_and_blocks_disallowed_egress(tmp_path, sandbox_http_server,
                                                                                  fresh_worker_pool):
    base = sandbox_http_server.url + "/"
    bad = f"http://127.0.0.2:{sandbox_http_server.port}/egress"
    script = write_simple_script(tmp_path, "egress_check.py", f"""
page.goto({base!r}, wait_until="domcontentloaded", timeout=5000)
return page.evaluate(\"\"\"async url => {{
  try {{ const r = await fetch(url); return `status:${{r.status}}` }}
  catch (e) {{ return `err:${{e}}` }}
}}\"\"\", {bad!r})
""".strip())

    first = runtime.run_script(script, timeout=10)
    assert first["error"] is None
    assert first["warm"] is True
    assert str(first["answer"]).startswith(("err:", "status:403"))
    assert "127.0.0.2" in first["sandbox_blocked_hosts"]
    assert first["final_url"] == base

    worker_pid = fresh_worker_pool.workers[0].p.pid
    second = runtime.run_script(script, timeout=10)
    assert second["error"] is None
    assert fresh_worker_pool.workers[0].p.pid == worker_pid
    assert "127.0.0.2" in second["sandbox_blocked_hosts"]

    evil = write_simple_script(tmp_path, "evil.py", """
import subprocess
subprocess.Popen([{sys.executable!r}, '-c', 'print(1)'])
return 'escaped'
""".strip().format(sys=sys))
    blocked = runtime.run_script(evil, timeout=10)
    assert blocked["answer"] is None
    assert "SANDBOX_BLOCKED" in blocked["error"]
