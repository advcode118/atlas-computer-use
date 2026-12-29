"""Offline behavioral checks for the worker sandbox, egress proxy and warm-pool speedups."""
from __future__ import annotations

import os
import socket
import subprocess
import sys

import pytest

from atlas import sandbox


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
