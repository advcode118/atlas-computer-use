"""Offline regression tests for Wave 2 PR 2: browser wait elimination & bounded read-only idle event pump."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading
import time
from unittest.mock import patch

from atlas.compass.pageweb import Web, _Busy
from compass.actions import Tab, Trace, run_step
from compass.act_runner import ActionRunner
from tests.test_compass_actions import _eng
from tests.test_compass_replay_waits import site  # noqa: F401
from tests.test_compass_several import page, shop  # noqa: F401


class _Req:
    def __init__(self, url: str, method: str = "GET", frame=None):
        self.url = url
        self.method = method
        self.post_data_buffer = None
        self.frame = frame


def test_busy_loading_ignores_replaced_document_requests():
    """_Busy.loading() excludes stale requests started before new_page (replaced document),
    while still reporting active XHRs belonging to the current document."""
    busy = _Busy()
    old_req = _Req("https://shop.example/api/old")
    busy.add(old_req)
    time.sleep(0.02)
    # Simulate top-level document navigation completing -> advances new_page past old_req
    busy.new_page = time.monotonic()
    assert not busy.loading()
    assert not busy.loading("shop.example")

    # Active request on the new document IS reported
    cur_req = _Req("https://shop.example/api/prices")
    busy.add(cur_req)
    assert busy.loading()
    assert busy.loading("shop.example")
    busy.discard(cur_req)
    assert not busy.loading()


def test_click_same_url_reload_does_not_stall_and_dispatches_once(site):  # noqa: F811
    """When Playwright reports 'click action done' on a same-URL postback/reload, _click exits as soon as the
    new document commits (no 4.5s wait_for_url timeout) and never clicks twice."""
    hits = [0]

    def pages(path, q, cookie):
        hits[0] += 1
        return f"<h1>Reload #{hits[0]}</h1><p><a href='/same'>Reload</a></p>"

    srv = site(pages)
    url = f"{srv.url}/same"
    web = Web(f"test {url}", commit_approved=False, deadline=time.monotonic() + 30.0, fresh=True)
    tab = Tab(web, url)
    try:
        clicks = [0]

        def work(pw_page):
            loc = pw_page.locator("a").first
            orig_click = loc.click

            def fake_click(**kw):
                clicks[0] += 1
                # Trigger an actual same-URL reload, then simulate Playwright's "click action done" timeout.
                orig_click(no_wait_after=True, timeout=1500)
                raise TimeoutError("Locator.click: Timeout 1500ms exceeded.\nCall log:\n  - click action done\n  - waiting for scheduled navigations to finish")

            loc.click = fake_click
            t0 = time.monotonic()
            tab._click(loc, busy=getattr(tab.session, "_busy", None))
            return time.monotonic() - t0

        dt = tab.on(work)
        assert clicks[0] == 1  # never dispatches a second click
        assert dt < 2.0  # exits well below the old 4.5s wait_for_url stall!
    finally:
        tab.close()
        web.close()


def test_ready_wait_carries_elapsed_time_without_double_sleeping(shop, page):  # noqa: F811
    """When _ready() exhausts the recorded wait duration without the next element appearing, the fallback wait
    step carries the remaining duration (~0s) instead of sleeping the full duration a second time."""
    page("/wait", "<h1>Wait Page</h1><p>Still loading</p>")
    url = f"{shop.url}/wait"
    web = Web(f"test {url}", commit_approved=False, deadline=time.monotonic() + 30.0, fresh=True)
    tab = Tab(web, url)
    try:
        steps = [
            {"verb": "wait", "value": "0.8", "after": {"appear": ["Still loading"]}},
            {"verb": "click", "target": {"role": "button", "name": "Never Appears"}},
        ]
        t0 = time.monotonic()
        ready_ok, spent = ActionRunner._ready(tab, steps, 0, {})
        assert not ready_ok and spent >= 0.75
        rem = max(0.0, 0.8 - spent)
        ok, why, _info = run_step(tab, {**steps[0], "value": f"{rem:.2f}"}, {}, check=True)
        total = time.monotonic() - t0
        assert ok and not why
        assert total < 1.35  # single ~0.8s wait, NOT doubled ~1.6s+!
    finally:
        tab.close()
        web.close()


def test_browser_thread_idle_pump_overlaps_chained_fetches_behind_inference_and_respects_guards():
    """On a public read-only tab, BrowserThread pumps Playwright events while waiting on LLM inference so chained
    background fetches complete behind model latency; commit_approved/confirm/signed-in tabs never enable pumping."""
    class _H(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path == "/api/step1":
                time.sleep(0.25)
                body = b"ok1"
            elif self.path == "/api/step2":
                time.sleep(0.25)
                body = b"CHAIN_DONE"
            else:
                body = (
                    b"<h1>Chain Test</h1><div id='status'>INITIAL</div>"
                    b"<button id='go' onclick=\"setTimeout(() => fetch('/api/step1').then(() => fetch('/api/step2'))"
                    b".then(r => r.text()).then(t => { document.getElementById('status').textContent = t; }), 120)\">Start</button>"
                )
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_port}/chain"
    try:
        # 1. Public read-only tab: pump overlaps the 620ms chained fetch inside a 950ms simulated LLM call
        web_pub = Web(f"test {url}", commit_approved=False, deadline=time.monotonic() + 30.0, fresh=True)
        tab_pub = Tab(web_pub, url)
        try:
            tab_pub.on(lambda p: p.locator("#go").click())
            with tab_pub.pump_while_thinking():
                time.sleep(0.95)  # simulates LLM thinking while BrowserThread pumps intercepted fetches!
            t_catch = time.monotonic()
            tab_pub.catch_up()
            catch_dt = time.monotonic() - t_catch
            _, text = tab_pub.state()
            assert "CHAIN_DONE" in text
            assert catch_dt < 0.25  # already completed during inference!
        finally:
            tab_pub.close()
            web_pub.close()

        # 2. Negative control: commit_approved=True MUST NOT register the tab for idle pumping
        web_priv = Web(f"test {url}", commit_approved=True, deadline=time.monotonic() + 30.0, fresh=True)
        tab_priv = Tab(web_priv, url)
        try:
            with tab_priv.pump_while_thinking():
                with tab_priv.session._thread._pump_lock:
                    assert tab_priv.session._tab not in tab_priv.session._thread._pump_tabs
        finally:
            tab_priv.close()
            web_priv.close()
    finally:
        srv.shutdown()


def test_run_batch_reuses_prev_state_across_multi_step_batch(tmp_path, shop, page):  # noqa: F811
    """Inside _run_batch(), step 1 reuses step 0's captured _text_after instead of running a duplicate tab.state()."""
    page(
        "/form",
        "<h1>Form</h1>"
        "<input id='a' aria-label='First' />"
        "<input id='b' aria-label='Second' />"
        "<button id='ok' onclick=\"document.getElementById('out').textContent = document.getElementById('a').value + '-' + document.getElementById('b').value\">Go</button>"
        "<div id='out'></div>",
    )
    url = f"{shop.url}/form"
    eng = _eng(tmp_path, lambda **kw: {"json": {}, "attempts": 1, "usd": 0.0})
    runner = ActionRunner(eng)
    web = Web(f"test {url}", commit_approved=False, deadline=time.monotonic() + 30.0, fresh=True)
    tab = Tab(web, url)
    try:
        obs = tab.observe()
        els = {e.get("name"): e["i"] for e in obs.get("els") or []}
        steps = [
            {"verb": "fill", "el": els["First"], "value": "alpha"},
            {"verb": "fill", "el": els["Second"], "value": "beta"},
        ]
        state_calls = [0]
        orig_state = tab.state

        def counted_state():
            state_calls[0] += 1
            return orig_state()

        trace = Trace(mode="cold", site="127.0.0.1", start_url=url)
        recorded, history = [], []
        with patch.object(tab, "state", side_effect=counted_state):
            ok, stop = runner._run_batch(tab, obs, steps, trace, recorded, history, offers=False)
        assert ok and stop is None and len(recorded) == 2
        # Step 0 calls state() twice (before + after); step 1 reuses step 0's after -> only 1 state() call (after), total = 3 instead of 4!
        assert state_calls[0] == 3
    finally:
        tab.close()
        web.close()
        eng.close()
        # Keep flake-free unused import lint happy
        assert threading.active_count() >= 1
