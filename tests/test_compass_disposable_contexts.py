"""Tests for prewarmed disposable isolated contexts, startup warm_up priority, and safe replay settle deduplication."""
from __future__ import annotations

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from atlas.compass.pageweb import BrowserThread, Web
from compass.actions import Tab
from tests.test_compass_actions import Actor, _eng

pytestmark = pytest.mark.filterwarnings("ignore")


def _serve(pages: dict[str, str]):
    state = {"hits": 0, "cookies_seen": []}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            state["hits"] += 1
            state["cookies_seen"].append(self.headers.get("Cookie") or "")
            body = pages.get(self.path, pages.get("/", "")).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            if self.path == "/set-cookie":
                self.send_header("Set-Cookie", "job=first; Path=/")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    srv.daemon_threads = True
    srv.state = state
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_port}"


def test_first_request_uses_launching_browser_without_starting_extra(monkeypatch):
    stop = threading.Event()
    monkeypatch.setattr(BrowserThread, "_pool", [])
    monkeypatch.setattr(BrowserThread, "_loop", lambda self: stop.wait(5))
    try:
        BrowserThread.warm_up()
        first = BrowserThread.shared()
        assert first is BrowserThread._pool[0] and first.load == 1
        second = BrowserThread.shared()
        assert second is not first
        first._jobs.get_nowait()[1].set_result(None)
        assert first.load == second.load == 1
        assert len(BrowserThread._pool) == BrowserThread.WARM_SHARED
    finally:
        stop.set()


def test_disposable_fresh_contexts_are_never_reused_across_jobs():
    pages = {
        "/set-cookie": "<!doctype html><html><body><h1>Job1</h1></body></html>",
        "/check": "<!doctype html><html><body><h1>Job2</h1><p id='c'></p><script>document.getElementById('c').textContent='cookies='+(document.cookie||'none');</script></body></html>",
    }
    srv, url = _serve(pages)
    try:
        BrowserThread.warm_up()
        time.sleep(0.5)
        web1 = Web(url + "/set-cookie", fresh=True)
        tab1 = Tab(web1, url + "/set-cookie")
        tab1.on(lambda p: p.evaluate("localStorage.setItem('leak', '1')"))
        ctx1 = tab1.session._own_context
        assert ctx1 is not None
        tab1.close()
        web1.close()

        time.sleep(0.3)
        srv.state["cookies_seen"].clear()
        web2 = Web(url + "/check", fresh=True)
        tab2 = Tab(web2, url + "/check")
        ctx2 = tab2.session._own_context
        assert ctx2 is not None and ctx2 is not ctx1
        assert tab2.on(lambda p: p.evaluate("localStorage.getItem('leak')")) is None
        assert tab2.on(lambda p: p.evaluate("document.cookie")) == ""
        assert "cookies=none" in tab2.state()[1]
        assert all("job=first" not in c for c in srv.state["cookies_seen"])
        assert sum(b.fresh_spare_hits for b in BrowserThread._pool) >= 1
        tab2.close()
        web2.close()
    finally:
        srv.shutdown()


def test_zero_step_proven_plain_replay_skips_duplicate_settle_while_scripted_keeps_it(tmp_path, monkeypatch):
    pages = {
        "/plain": "<!doctype html><html><body><h1>Plain Docs</h1><p>Version: 4.2.1</p></body></html>",
        "/scripted": "<!doctype html><html><body><h1>Scripted Docs</h1><p id='v'>Version: 4.2.1</p><script>window.__x=1;</script></body></html>",
    }
    srv, url = _serve(pages)
    try:
        settle_calls: list[str] = []
        orig_settle = Tab.settle

        def counting_settle(self, *args, **kwargs):
            settle_calls.append(self.start_url)
            return orig_settle(self, *args, **kwargs)

        monkeypatch.setattr(Tab, "settle", counting_settle)

        # 1. Plain document: learn, then 0-step replay should settle ONLY once (in Tab.__init__).
        eng_plain = _eng(tmp_path / "plain", Actor([{"done": True, "answer": "4.2.1", "evidence": "Version: 4.2.1", "params": {}}]))
        assert eng_plain.act("What is the Version?", url + "/plain", fallback=False).learned
        settle_calls.clear()
        r_plain = eng_plain.act("What is the Version?", url + "/plain", fallback=False)
        assert r_plain.ok and r_plain.answer == "4.2.1" and "replay" in str(r_plain.source)
        assert len(settle_calls) == 1, f"expected 1 settle on plain 0-step replay, got {len(settle_calls)}"
        eng_plain.close()

        # 2. Scripted document: 0-step replay keeps the second settle barrier (never weakens scripted waits).
        eng_scr = _eng(tmp_path / "scripted", Actor([{"done": True, "answer": "4.2.1", "evidence": "Version: 4.2.1", "params": {}}]))
        assert eng_scr.act("What is the Version?", url + "/scripted", fallback=False).learned
        settle_calls.clear()
        r_scr = eng_scr.act("What is the Version?", url + "/scripted", fallback=False)
        assert r_scr.ok and r_scr.answer == "4.2.1" and "replay" in str(r_scr.source)
        assert len(settle_calls) == 2, f"expected 2 settles on scripted 0-step replay, got {len(settle_calls)}"
        eng_scr.close()
    finally:
        srv.shutdown()
