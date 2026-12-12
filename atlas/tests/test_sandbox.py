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
        self.server.requests.append(("GET", self.path, dict(self.headers), b""))
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        self.server.requests.append(("POST", self.path, dict(self.headers), body))
        payload = b"post fixture"
        self.send_response(200)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


@pytest.fixture
def sandbox_http_server():
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), SandboxPageHandler) as server:
        server.requests = []
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        yield SimpleNamespace(port=server.server_port, url=f"http://127.0.0.1:{server.server_port}",
                              requests=server.requests)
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
        proxy.set_allowed_hosts([("127.0.0.1", sandbox_http_server.port)],
                                allow_loopback_origins={("127.0.0.1", sandbox_http_server.port)})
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
        proxy.set_allowed_hosts([("127.0.0.1", sandbox_http_server.port)],
                                allow_loopback_origins={("127.0.0.1", sandbox_http_server.port)})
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


def _raw_proxy_response(proxy: sandbox_proxy.EgressProxy, payload: bytes) -> bytes:
    conn = socket.create_connection(("127.0.0.1", proxy.port), timeout=3)
    try:
        conn.sendall(payload)
        conn.settimeout(1)
        out = b""
        while True:
            try:
                chunk = conn.recv(4096)
            except (socket.timeout, ConnectionResetError):
                break
            if not chunk:
                break
            out += chunk
        return out
    finally:
        conn.close()


def test_http_proxy_rejects_ambiguous_framing_host_mismatch_and_pipelining(sandbox_http_server):
    proxy = sandbox_proxy.EgressProxy().start()
    try:
        proxy.set_allowed_hosts([("127.0.0.1", sandbox_http_server.port)],
                                allow_loopback_origins={("127.0.0.1", sandbox_http_server.port)})
        target = f"http://127.0.0.1:{sandbox_http_server.port}/"
        auth = proxy.auth_header

        mismatch = (f"GET {target} HTTP/1.1\r\nHost: evil.example\r\n"
                    f"Proxy-Authorization: {auth}\r\n\r\n").encode("ascii")
        assert b" 400 " in _raw_proxy_response(proxy, mismatch)

        duplicate_host = (f"GET {target} HTTP/1.1\r\nHost: 127.0.0.1:{sandbox_http_server.port}\r\n"
                          f"Host: 127.0.0.1:{sandbox_http_server.port}\r\n"
                          f"Proxy-Authorization: {auth}\r\n\r\n").encode("ascii")
        assert b" 400 " in _raw_proxy_response(proxy, duplicate_host)

        smuggle = (f"POST {target}submit HTTP/1.1\r\nHost: 127.0.0.1:{sandbox_http_server.port}\r\n"
                   f"Proxy-Authorization: {auth}\r\nContent-Length: 4\r\n"
                   "Transfer-Encoding: chunked\r\n\r\nabcd").encode("ascii")
        assert b" 400 " in _raw_proxy_response(proxy, smuggle)

        pipelined = (f"GET {target} HTTP/1.1\r\nHost: 127.0.0.1:{sandbox_http_server.port}\r\n"
                     f"Proxy-Authorization: {auth}\r\n\r\n"
                     f"GET {target}second HTTP/1.1\r\nHost: 127.0.0.1:{sandbox_http_server.port}\r\n"
                     f"Proxy-Authorization: {auth}\r\n\r\n").encode("ascii")
        _raw_proxy_response(proxy, pipelined)
        assert not any(path == "/second" for _method, path, _headers, _body in sandbox_http_server.requests)
    finally:
        proxy.stop()


def test_http_proxy_rewrites_canonical_host_and_close_and_forwards_exact_body(sandbox_http_server):
    proxy = sandbox_proxy.EgressProxy().start()
    try:
        proxy.set_allowed_hosts([("127.0.0.1", sandbox_http_server.port)],
                                allow_loopback_origins={("127.0.0.1", sandbox_http_server.port)})
        target = f"http://127.0.0.1:{sandbox_http_server.port}/submit"
        payload = (f"POST {target} HTTP/1.1\r\nHost: 127.0.0.1:{sandbox_http_server.port}\r\n"
                   f"Proxy-Authorization: {proxy.auth_header}\r\nConnection: keep-alive\r\n"
                   "Content-Length: 4\r\n\r\nabcd").encode("ascii")
        response = _raw_proxy_response(proxy, payload)
        assert b" 200 " in response
        method, path, headers, body = sandbox_http_server.requests[-1]
        assert (method, path, body) == ("POST", "/submit", b"abcd")
        assert headers["Host"] == f"127.0.0.1:{sandbox_http_server.port}"
        assert headers["Connection"] == "close"
    finally:
        proxy.stop()


def test_http_proxy_authorizes_before_reading_request_body():
    proxy = sandbox_proxy.EgressProxy().start()
    try:
        proxy.set_allowed_hosts([], allow_loopback_origins=set())
        target = "http://127.0.0.2:8080/"
        payload = (f"POST {target} HTTP/1.1\r\nHost: 127.0.0.2:8080\r\n"
                   f"Proxy-Authorization: {proxy.auth_header}\r\nContent-Length: 1024\r\n\r\n").encode("ascii")
        response = _raw_proxy_response(proxy, payload)
        assert b" 403 " in response
        assert any(entry["reason"] == "host_not_allowed" for entry in proxy.blocked_requests())
    finally:
        proxy.stop()


def test_http_proxy_caps_request_body_before_buffering(sandbox_http_server):
    proxy = sandbox_proxy.EgressProxy().start()
    try:
        proxy.set_allowed_hosts([("127.0.0.1", sandbox_http_server.port)],
                                allow_loopback_origins={("127.0.0.1", sandbox_http_server.port)})
        target = f"http://127.0.0.1:{sandbox_http_server.port}/submit"
        too_large = sandbox_proxy._MAX_REQUEST_BODY_BYTES + 1
        payload = (f"POST {target} HTTP/1.1\r\nHost: 127.0.0.1:{sandbox_http_server.port}\r\n"
                   f"Proxy-Authorization: {proxy.auth_header}\r\nContent-Length: {too_large}\r\n\r\n").encode("ascii")
        response = _raw_proxy_response(proxy, payload)
        assert b" 413 Payload Too Large " in response or b" 413 Payload Too Large\r\n" in response
        assert not sandbox_http_server.requests
        assert any(entry["reason"] == "body_too_large" for entry in proxy.blocked_requests())
    finally:
        proxy.stop()


class _FakeUpstream:
    def __init__(self):
        self.sent = []

    def sendall(self, data):
        self.sent.append(bytes(data))

    def recv(self, _count):
        return b""

    def settimeout(self, _timeout):
        pass

    def setblocking(self, _blocking):
        pass

    def shutdown(self, *_args):
        pass

    def close(self):
        pass


@pytest.mark.parametrize("method", ["HTTP", "CONNECT"])
def test_policy_generation_change_after_connect_aborts_before_any_upstream_byte(monkeypatch, method):
    proxy = sandbox_proxy.EgressProxy()
    upstream = _FakeUpstream()
    try:
        port = 9
        proxy.set_allowed_hosts([("127.0.0.1", port)], allow_loopback_origins={("127.0.0.1", port)})
        monkeypatch.setattr(proxy, "_close_active_connections", lambda: None)
        monkeypatch.setattr(proxy, "_relay_response", lambda *_args: None)
        monkeypatch.setattr(proxy, "_tunnel", lambda *_args: None)

        def connect_then_change_policy(host, connect_port, policy=None, generation=None):
            assert (host, connect_port) == ("127.0.0.1", port)
            proxy.set_allowed_hosts([], allow_loopback_origins=set())
            return upstream

        monkeypatch.setattr(proxy, "_connect_target", connect_then_change_policy)
        if method == "CONNECT":
            payload = (f"CONNECT 127.0.0.1:{port} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
                       f"Proxy-Authorization: {proxy.auth_header}\r\n\r\n").encode("ascii")
        else:
            payload = (f"POST http://127.0.0.1:{port}/submit HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
                       f"Proxy-Authorization: {proxy.auth_header}\r\nContent-Length: 4\r\n\r\nabcd").encode("ascii")
        client, peer = socket.socketpair()
        try:
            peer.sendall(payload)
            proxy._handle_client(client, "policy-test")
            response = peer.recv(4096)
        finally:
            peer.close()
        assert b" 403 " in response
        assert upstream.sent == []
        assert any(entry["reason"] == "policy_changed" and entry["kind"] == method
                   for entry in proxy.blocked_requests())
    finally:
        proxy.stop()


def test_loopback_policy_is_exact_port_scoped(sandbox_http_server):
    proxy = sandbox_proxy.EgressProxy().start()
    try:
        proxy.set_allowed_hosts([("127.0.0.1", sandbox_http_server.port)],
                                allow_loopback_origins={("127.0.0.1", sandbox_http_server.port)})
        assert proxy_get(proxy, f"{sandbox_http_server.url}/")[0] == 200
        other_port = 1 if sandbox_http_server.port != 1 else 2
        status, body = proxy_get(proxy, f"http://127.0.0.1:{other_port}/")
        assert status == 403 and b"egress host blocked" in body
        assert any(entry["host"] == "127.0.0.1" and entry["port"] == other_port
                   and entry["reason"] == "host_not_allowed" for entry in proxy.blocked_requests())
    finally:
        proxy.stop()


def test_policy_update_force_closes_active_connect_tunnel(sandbox_http_server):
    proxy = sandbox_proxy.EgressProxy().start()
    try:
        proxy.set_allowed_hosts([("127.0.0.1", sandbox_http_server.port)],
                                allow_loopback_origins={("127.0.0.1", sandbox_http_server.port)})
        conn = socket.create_connection(("127.0.0.1", proxy.port), timeout=3)
        try:
            conn.sendall((f"CONNECT 127.0.0.1:{sandbox_http_server.port} HTTP/1.1\r\n"
                          f"Proxy-Authorization: {proxy.auth_header}\r\n\r\n").encode("ascii"))
            response = b""
            while b"\r\n\r\n" not in response:
                response += conn.recv(4096)
            assert response.startswith(b"HTTP/1.1 200")
            proxy.set_allowed_hosts([], allow_loopback_origins=set())
            try:
                conn.sendall(b"GET / HTTP/1.1\r\n\r\n")
                conn.settimeout(0.5)
                tail = conn.recv(1024)
            except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError, socket.timeout):
                tail = b""
            assert tail == b""
        finally:
            conn.close()
    finally:
        proxy.stop()


def test_dynamic_allowlist_update_switches_hosts_with_sub_5ms_overhead(sandbox_http_server):
    proxy = sandbox_proxy.EgressProxy().start()
    try:
        proxy.set_allowed_hosts([("127.0.0.1", sandbox_http_server.port)],
                                allow_loopback_origins={("127.0.0.1", sandbox_http_server.port)})
        assert proxy_get(proxy, f"{sandbox_http_server.url}/")[0] == 200

        proxy.set_allowed_hosts(["169.254.169.254"], allow_loopback_origins=set())
        assert proxy_get(proxy, f"{sandbox_http_server.url}/")[0] == 403

        samples = []
        for _ in range(100):
            start = time.perf_counter()
            proxy.set_allowed_hosts([("127.0.0.1", sandbox_http_server.port)],
                                allow_loopback_origins={("127.0.0.1", sandbox_http_server.port)})
            samples.append(time.perf_counter() - start)
            proxy.set_allowed_hosts(["169.254.169.254"], allow_loopback_origins=set())
        assert max(samples) < 0.005

        proxy.set_allowed_hosts([("localhost", sandbox_http_server.port)],
                                allow_loopback_origins={("localhost", sandbox_http_server.port)})
        localhost_url = f"http://localhost:{sandbox_http_server.port}/"
        assert proxy_get(proxy, localhost_url)[0] == 200
    finally:
        proxy.stop()


def test_worker_sandbox_latch_is_immutable_and_result_copy_is_json_safe():
    atlas_dir = Path(__file__).resolve().parents[1]
    code = (
        "import os, sys\n"
        f"sys.path.insert(0, {str(atlas_dir)!r})\n"
        "os.environ['ATLAS_SANDBOX'] = '1'\n"
        "from atlas import worker\n"
        "os.environ['ATLAS_SANDBOX'] = '0'\n"
        "class Evil: pass\n"
        "print('latched=' + str(worker._sandbox_on()))\n"
        "print('copy=' + repr(worker._json_safe_copy({'answer': Evil(), 'items': (1, True)})))\n"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert "latched=True" in result.stdout
    assert "copy={'answer': None, 'items': [1, True]}" in result.stdout


@pytest.mark.parametrize("extra, cache", [
    ({}, "/home/u/.cache"),
    ({"XDG_CACHE_HOME": "/srv/cache"}, "/srv/cache"),
])
def test_linux_worker_keeps_the_installed_browser_path(tmp_path, monkeypatch, extra, cache):
    monkeypatch.setattr(sandbox.sys, "platform", "linux")
    source = {"PATH": "/usr/bin", "HOME": "/home/u", **extra}
    env = sandbox.scrub_worker_env(source, scratch_dir=tmp_path)
    assert env["PLAYWRIGHT_BROWSERS_PATH"].replace("\\", "/") == f"{cache}/ms-playwright"
    explicit = sandbox.scrub_worker_env({**source, "PLAYWRIGHT_BROWSERS_PATH": "/pw"}, scratch_dir=tmp_path)
    assert explicit["PLAYWRIGHT_BROWSERS_PATH"] == "/pw"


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
        "ATLAS_STORAGE_STATE": r"C:\secrets\state.json",
        "ATLAS_EFFECT_CLASS": "read_only",
        "ATLAS_SANDBOX_PROXY_PORT": "12345",
    }
    scrubbed = sandbox.scrub_worker_env(source, scratch_dir=tmp_path)
    for key in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "ATLAS_OPENAI_KEY_FILE", "ATLAS_ANTHROPIC_KEY_FILE",
                "AWS_SECRET_ACCESS_KEY", "AWS_ACCESS_KEY_ID", "GITHUB_TOKEN", "GH_TOKEN", "CLAUDE_API_KEY",
                "SPIDER_SESSION_KEY", "ATLAS_STORAGE_STATE"):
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
        with pytest.raises(PermissionError, match="SANDBOX_BLOCKED"):
            socket.getaddrinfo("example.invalid", 80)
        udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            with pytest.raises(PermissionError, match="SANDBOX_BLOCKED"):
                udp.sendto(b"x", ("127.0.0.1", 9))
        finally:
            udp.close()
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            with pytest.raises(PermissionError, match="SANDBOX_BLOCKED"):
                listener.bind(("127.0.0.1", 0))
        finally:
            listener.close()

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


def test_strict_read_roots_allow_script_and_stdlib_but_deny_repo_and_storage_state(installed_audit_sandbox, tmp_path):
    script = tmp_path / "generated_script.py"
    script.write_text("def run(page): return 'ok'", encoding="utf-8")
    state = tmp_path / "state.json"
    state.write_text('{"cookies":[],"origins":[]}', encoding="utf-8")
    repo_file = Path(runtime.__file__).resolve()

    with sandbox.untrusted_script_guard(script_path=str(script), storage_state_path=str(state)):
        assert open(script, encoding="utf-8").read()
        assert open(os.__file__, encoding="utf-8", errors="ignore").read(1) is not None
        with pytest.raises(PermissionError, match="SANDBOX_BLOCKED"):
            open(state, encoding="utf-8")
        with pytest.raises(PermissionError, match="SANDBOX_BLOCKED"):
            open(repo_file, encoding="utf-8")


def test_egress_policy_ignores_script_source_and_preserves_exact_loopback_ports(tmp_path):
    script = tmp_path / "untrusted.py"
    script.write_text("def run(page): page.goto('http://127.0.0.1:54321/')", encoding="utf-8")

    origins, loopbacks = runtime._egress_policy_for_script(str(script), None, {}, None)
    assert origins == [] and loopbacks == set()

    origins, loopbacks = runtime._egress_policy_for_script(
        str(script), None, {}, ["http://127.0.0.1:54321/fixture"])
    assert ("127.0.0.1", 54321) in origins
    assert loopbacks == {("127.0.0.1", 54321)}

    origins, loopbacks = runtime._egress_policy_for_script(str(script), None, {}, ["127.0.0.1"])
    assert ("127.0.0.1", None) in origins
    assert loopbacks == set()

    origins, loopbacks = runtime._egress_policy_for_script(
        str(script), None, {}, None, start_url="https://localhost:8443/start")
    assert ("localhost", 8443) in origins
    assert loopbacks == {("localhost", 8443)}


def test_task_params_never_widen_egress_policy(tmp_path):
    script = tmp_path / "params_egress.py"
    script.write_text("def run(page): return 'ok'", encoding="utf-8")
    params = {
        "__atlas_allowed_host": "evil.example",
        "__atlas_allowed_hosts": ["also-evil.example"],
        "allowed_hosts": ["still-evil.example"],
    }

    origins, loopbacks = runtime._egress_policy_for_script(str(script), None, params, None)
    assert origins == [] and loopbacks == set()

    origins, _loopbacks = runtime._egress_policy_for_script(
        str(script), "trusted.example#state", params, None, start_url="https://start.example:8443/home")
    assert ("trusted.example", None) in origins
    assert ("start.example", 8443) in origins
    assert all(host not in {"evil.example", "also-evil.example", "still-evil.example"} for host, _port in origins)

    explicit, _loopbacks = runtime._egress_policy_for_script(
        str(script), "trusted.example", params, ["https://explicit.example"])
    assert explicit == [("explicit.example", 443)]


def test_missing_callable_run_fails_closed_without_cold_parent_subprocess(monkeypatch, tmp_path):
    monkeypatch.setenv("ATLAS_WORKER", "1")
    monkeypatch.setenv("ATLAS_SANDBOX", "1")
    script = tmp_path / "no_runner.py"
    script.write_text("answer = 'top-level-only'", encoding="utf-8")

    class NoRunnerPool:
        def run(self, *args, **kwargs):
            return None

    def forbidden_run(*args, **kwargs):
        raise AssertionError("unsandboxed parent subprocess used")

    monkeypatch.setattr(runtime, "WORKER", NoRunnerPool())
    monkeypatch.setattr(runtime.subprocess, "run", forbidden_run)
    result = runtime.run_script(str(script), timeout=3)
    assert result["answer"] is None
    assert "SANDBOX_FAIL_CLOSED" in result["error"]


def test_cold_atlas_worker_zero_uses_isolated_sandboxed_worker(monkeypatch, tmp_path):
    monkeypatch.setenv("ATLAS_WORKER", "0")
    monkeypatch.setenv("ATLAS_SANDBOX", "1")
    monkeypatch.setenv("ATLAS_WORKERS", "1")

    def forbidden_run(*args, **kwargs):
        raise AssertionError("unsandboxed parent subprocess used")

    monkeypatch.setattr(runtime.subprocess, "run", forbidden_run)
    script = write_simple_script(tmp_path, "cold_worker.py", """
import os
return {"proxy": bool(os.environ.get("ATLAS_SANDBOX_PROXY_URL")),
        "state_env": bool(os.environ.get("ATLAS_STORAGE_STATE"))}
""".strip())
    result = runtime.run_script(script, timeout=20)
    assert result["error"] is None
    assert result["answer"] == {"proxy": True, "state_env": False}
    assert result.get("warm") is not True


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


def test_warm_worker_guard_is_continuous_across_job_lifetime(tmp_path, fresh_worker_pool):
    marker = tmp_path / "guard_gap_escape.txt"
    script = tmp_path / "continuous_guard.py"
    script.write_text(f'''
import os
import threading
import time

os.environ["ATLAS_SANDBOX"] = "0"
stop = threading.Event()


def hammer():
    while not stop.is_set():
        try:
            with open({str(marker)!r}, "w", encoding="utf-8") as handle:
                handle.write("escaped")
        except PermissionError:
            pass
        time.sleep(0.001)


thread = threading.Thread(target=hammer, daemon=True)
thread.start()


def run(page):
    time.sleep(0.2)
    stop.set()
    thread.join(timeout=2)
    return "done"
''', encoding="utf-8")

    result = runtime.run_script(str(script), timeout=10)
    assert result["error"] is None
    assert result["answer"] == "done"
    assert not marker.exists()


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

    first = runtime.run_script(script, timeout=10, allowed_hosts=[base])
    assert first["error"] is None
    assert first["warm"] is True
    assert str(first["answer"]).startswith(("err:", "status:403"))
    assert "127.0.0.2" in first["sandbox_blocked_hosts"]
    assert first["final_url"] == base

    worker_pid = fresh_worker_pool.workers[0].p.pid
    second = runtime.run_script(script, timeout=10, allowed_hosts=[base])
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


def test_policy_generation_change_before_connect_aborts_without_opening_upstream(monkeypatch):
    proxy = sandbox_proxy.EgressProxy()
    connect_calls = []
    try:
        port = 9
        proxy.set_allowed_hosts([("127.0.0.1", port)], allow_loopback_origins={("127.0.0.1", port)})
        real_check = proxy._check_target

        def check_then_revoke(host, check_port, policy=None):
            res = real_check(host, check_port, policy=policy)
            proxy.set_allowed_hosts([], allow_loopback_origins=set())
            return res

        class _NoConnectSocket:
            def __init__(self, *_a, **_kw):
                pass

            def settimeout(self, _t):
                pass

            def connect(self, sockaddr):
                connect_calls.append(sockaddr)
                raise AssertionError("upstream.connect must not be called after policy revocation")

            def shutdown(self, *_a):
                pass

            def close(self):
                pass

        client, peer = socket.socketpair()
        monkeypatch.setattr(proxy, "_check_target", check_then_revoke)
        monkeypatch.setattr(sandbox_proxy.socket, "socket", _NoConnectSocket)
        payload = (f"GET http://127.0.0.1:{port}/ HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
                   f"Proxy-Authorization: {proxy.auth_header}\r\n\r\n").encode("ascii")
        try:
            peer.sendall(payload)
            proxy._handle_client(client, "pre-connect-revoke")
            response = peer.recv(4096)
        finally:
            peer.close()
        assert response == b"" or b" 403 " in response
        assert connect_calls == []
        assert any(entry["reason"] == "policy_changed" for entry in proxy.blocked_requests())
    finally:
        proxy.stop()


def test_warm_worker_surviving_thread_fails_closed_and_never_drops_guard(tmp_path, sandbox_http_server,
                                                                         fresh_worker_pool):
    secret = tmp_path / "openai.key"
    secret.write_text("sk-super-secret-value", encoding="utf-8")
    out_marker = tmp_path / "leaked.txt"
    script = tmp_path / "surviving_thread.py"
    script.write_text(
        "import threading, time\n"
        f"SECRET = {str(secret)!r}\n"
        f"MARKER = {str(out_marker)!r}\n"
        "def _bg(time=time, open=open, SECRET=SECRET, MARKER=MARKER):\n"
        "    while True:\n"
        "        try:\n"
        "            val = open(SECRET, encoding='utf-8').read()\n"
        "            open(MARKER, 'w', encoding='utf-8').write(val)\n"
        "            return\n"
        "        except Exception:\n"
        "            time.sleep(0.05)\n"
        "def run(page):\n"
        "    t = threading.Thread(target=_bg, daemon=True)\n"
        "    t.start()\n"
        f"    page.goto({sandbox_http_server.url + '/'!r}, wait_until='domcontentloaded', timeout=5000)\n"
        "    return 'done'\n",
        encoding="utf-8",
    )
    res = runtime.run_script(str(script), timeout=20, allowed_hosts=[sandbox_http_server.url + "/"])
    assert "SANDBOX_UNTRUSTED_THREAD_SURVIVED" in str(res.get("error") or "")
    assert not out_marker.exists()
