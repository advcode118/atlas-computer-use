import time

import pytest

from atlas import rt, runtime, worker


def test_worker_env_carries_the_action_timeout():
    assert "ATLAS_ACTION_TIMEOUT_MS" in runtime.WORKER_ENV
    assert "ATLAS_ACTION_TIMEOUT_MS" in runtime.CHILD_ENV_KEYS
    assert "ATLAS_ACTION_TIMEOUT_MS" in worker.MANAGED_ENV


def test_a_missing_element_fails_after_the_action_timeout(monkeypatch):
    pw = pytest.importorskip("playwright.sync_api")
    monkeypatch.setenv("ATLAS_ACTION_TIMEOUT_MS", "1000")
    monkeypatch.setenv("ATLAS_BLOCK_MEDIA", "0")

    def run(page):
        page.set_content("<p>hi</p>")
        page.click("#missing")

    with pw.sync_playwright() as p:
        b = p.chromium.launch(headless=True)
        t0 = time.perf_counter()
        out = rt.run_in_browser(b, run)
        b.close()
    assert "Timeout 1000ms exceeded" in out["error"]
    assert time.perf_counter() - t0 < 10
