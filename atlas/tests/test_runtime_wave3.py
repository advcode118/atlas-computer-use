"""Wave-3 runtime regressions for navigation provenance and worker prewarm lifecycle."""
import threading
import time
from types import SimpleNamespace

from atlas import runtime


def test_runtime_redirect_predecessor_requires_this_terminal_commit_not_prior_same_url_commit():
    home = "https://boost.org/home"
    old = "https://boost.org/old"
    terminal_204 = {"url": home, "status": 204, "redirect_from": old, "redirect_chain": [old, home]}
    out = {
        "final_url": home,
        "visited_urls": [home],
        "document_responses": [
            {"url": home, "status": 200},
            {"url": old, "status": 301, "redirect_to": home},
            terminal_204,
        ],
        "final_document_response": dict(terminal_204),
    }

    runtime._enrich_navigation_provenance(out, ["boost.org"])

    assert out["visited_urls"] == [home]


def test_runtime_committed_redirect_chain_still_promotes_ordered_predecessor():
    old = "https://boost.org/old"
    home = "https://boost.org/home"
    item = "https://boost.org/item"
    out = {
        "final_url": item,
        "visited_urls": [home, item],
        "document_responses": [
            {"url": old, "status": 301, "redirect_to": home},
            {"url": home, "status": 200},
            {"url": item, "status": 200},
        ],
        "final_document_response": {"url": item, "status": 200},
    }

    runtime._enrich_navigation_provenance(out, ["boost.org"])

    assert out["visited_urls"] == [old, home, item]


def test_wait_prewarm_joins_tracked_thread_cleanly(monkeypatch):
    starts = []

    class SlowFakeWorker:
        def __init__(self):
            self.lock = threading.Lock()
            self.p = None
            self.dead = False
            self.generation = 0

        def _start(self):
            starts.append(time.monotonic())
            time.sleep(0.20)
            self.p = SimpleNamespace(poll=lambda: None)
            self.generation += 1

        def kill(self):
            self.dead = True
            self.p = None

    pool = runtime._Pool(factory=SlowFakeWorker)
    monkeypatch.setattr(runtime, "WORKER", pool)
    monkeypatch.setenv("ATLAS_WORKER", "1")
    try:
        runtime.prewarm_worker()
        assert runtime.wait_prewarm(timeout=0.01) is False
        assert runtime.wait_prewarm(timeout=2.0) is True
        assert len(starts) == 1
        assert len(pool.workers) == 1
        assert runtime.wait_prewarm(timeout=0.0) is True
    finally:
        pool.kill()
