"""The saved-page baseline reports the existing grade and fails closed on network use."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from bench.offline_baseline import _run_no_network

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(
    not shutil.which("strace") or not shutil.which("node"),
    reason="the offline baseline requires Linux strace and Node",
)


def test_offline_baseline_reports_and_compares_the_fixture_suite():
    result = subprocess.run(
        [
            sys.executable, "-m", "bench.offline_baseline", "--compare",
            "docs/offline-baseline-main.json",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["outbound_model_calls"] == 0
    assert report["summary"]["passed"] == 1
    assert report["summary"]["total"] == 2
    assert report["summary"]["model_calls_per_task"] == 0
    assert {row["task_id"]: row["verdict"] for row in report["tasks"]} == {
        "wv_wikipedia_search": "PASS",
        "fixture_packing_add": "UNKNOWN",
    }
    assert all(row["model_calls"] == 0 and row["wall_ms"] > 0 for row in report["tasks"])
    assert report["summary"]["wall_ms"] >= sum(row["wall_ms"] for row in report["tasks"])
    assert report["comparison"]["summary_delta"]["passed"] == 0
    assert report["comparison"]["changed_task_outcomes"] == []


def test_offline_baseline_blocks_a_descendant_network_attempt(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sentinel-not-a-key")
    code = """
import os
import subprocess
import sys

assert "OPENAI_API_KEY" not in os.environ
subprocess.run([sys.executable, "-c", "import socket; socket.socket()"], capture_output=True)
"""
    with pytest.raises(RuntimeError, match=r"socket\(AF_INET,.*EPERM.*INJECTED"):
        _run_no_network([sys.executable, "-c", code])
