"""Tests for PR 3: pipelining LLM thinking with settle/miss waiting, read-only observation, and fast-path tab setup."""
from __future__ import annotations

import threading
import time
from unittest.mock import patch

from atlas.compass.pageweb import BrowserSession, Web
from compass.actions import Tab
from compass.engine import Compass
from tests.test_compass_actions import shop  # noqa: F401
from tests.test_compass_several import page  # noqa: F401


def _eng(tmp_path, complete) -> Compass:
    return Compass(
        db_path=tmp_path / "compass.sqlite",
        complete=complete,
        api_key="test-key",
        headless=True,
    )


def test_tab_init_skips_throwaway_snapshot_and_adopt_fast_paths(tmp_path, shop, page):  # noqa: F811
    """Tab.__init__ passes snapshot=False (avoiding throwaway HTML serialization), while Web.browser() keeps snapshot=True;
    Tab._adopt() returns False without hitting the browser thread when _pending is empty."""
    page("/hello", "<h1>Hello</h1><p>World</p>")
    url = f"{shop.url}/hello"

    web_direct = Web(url, commit_approved=False, deadline=time.monotonic() + 30.0, fresh=True)
    try:
        sess = BrowserSession(web_direct, url, settle=False)
        try:
            assert len(web_direct.opened) == 1
        finally:
            sess.close()
    finally:
        web_direct.close()

    web_tab = Web(url, commit_approved=False, deadline=time.monotonic() + 30.0, fresh=True)
    try:
        tab = Tab(web_tab, url)
        try:
            assert web_tab.opened == []  # Tab.__init__ skipped throwaway _snapshot()!
            with patch.object(tab.session, "_run", side_effect=AssertionError("should not hop to browser thread")):
                assert tab._adopt() is False
        finally:
            tab.close()
    finally:
        web_tab.close()


def test_observe_readonly_never_mutates_dom_marks_or_leases(tmp_path, shop, page):  # noqa: F811
    """observe_readonly() produces matching observation structure without touching data-compass-i/v or _visual_leases."""
    page(
        "/ro",
        "<h1>RO</h1><a href='/a'>Alpha</a><canvas aria-label='Chart' width='120' height='80'></canvas>",
    )
    url = f"{shop.url}/ro"
    web = Web(url, commit_approved=False, deadline=time.monotonic() + 30.0, fresh=True)
    try:
        tab = Tab(web, url)
        try:
            # Before any mutating observe(), DOM has zero data-compass-i / data-compass-v marks
            ro = tab.observe_readonly()
            assert any(e["name"] == "Alpha" for e in ro["els"])
            assert tab._visual_leases == []
            marked_i = tab.on(lambda t: t.evaluate("() => document.querySelectorAll('[data-compass-i]').length"))
            marked_v = tab.on(lambda t: t.evaluate("() => document.querySelectorAll('[data-compass-v]').length"))
            assert marked_i == 0 and marked_v == 0

            # Authoritative observe() DOES mark DOM and record leases
            obs = tab.observe()
            assert any(e["name"] == "Alpha" for e in obs["els"])
            marked_i2 = tab.on(lambda t: t.evaluate("() => document.querySelectorAll('[data-compass-i]').length"))
            assert marked_i2 > 0
            assert len(tab._visual_leases) == 1
        finally:
            tab.close()
    finally:
        web.close()


def test_opening_plan_is_rechecked_and_both_calls_are_metered(tmp_path, shop, page):  # noqa: F811
    page("/quote", "<h1>Today's book price</h1><p id=p>Price: $31</p><script>void 0</script>")
    url = f"{shop.url}/quote"
    observed = []
    original = Tab._observe_on

    def change_after_snapshot(tab, browser, *, mark=True):
        snap = original(tab, browser, mark=mark)
        if not mark:
            browser.evaluate("document.getElementById('p').innerText = 'Price: $99'")
        return snap

    def complete(**kw):
        price = "$99" if "Price: $99" in kw["messages"][0]["content"] else "$31"
        observed.append(price)
        return {"json": {"then": {"answer": price, "evidence": f"Price: {price}", "params": []}}, "usd": 0.01}

    eng = _eng(tmp_path, complete)
    try:
        with patch.object(Tab, "_observe_on", change_after_snapshot):
            result = eng.act("What is today's book price?", url, fallback=False)
        assert result.ok and result.answer == "$99" and "$99" in result.evidence[0].snippet
        assert sorted(observed) == ["$31", "$99"] and result.model_calls == 2 and result.usd == 0.02
        assert not result.metadata["trace"]["turns"][0].get("spec_hit")
        observed.clear()
        result = eng.act("What is today's book price?", url, fallback=False)
        assert result.ok and result.answer == "$31" and not observed
    finally:
        eng.close()


def test_opening_plan_matches_only_on_a_public_read(tmp_path, shop, page):  # noqa: F811
    page("/price", "<h1>Today's book price</h1><p>Price: $31</p><script>void 0</script>")
    url = f"{shop.url}/price"

    def complete(**kw):
        return {"json": {"then": {"answer": "$31", "evidence": "Price: $31", "params": []}}}

    eng = _eng(tmp_path, complete)
    try:
        for approved in (False, True):
            result = eng.act("What is today's book price?", url, fallback=False, learn=False, commit_approved=approved)
            assert result.ok and result.model_calls == 1
            assert bool(result.metadata["trace"]["turns"][0].get("spec_hit")) == (not approved)
    finally:
        eng.close()


def test_pipelined_next_turn_overlaps_settle_wait_and_hits_on_unchanged_page(tmp_path, shop, page):  # noqa: F811
    """When a page is readable at 0.25s while a slow background XHR keeps settle() waiting ~1.2s, turn 2's LLM call
    overlaps with settle() and reuses the speculative reply (spec_hit=True)."""
    import http.server
    import socketserver

    class SlowHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/slow-api":
                time.sleep(1.1)
                body = b'{"ok":true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Access-Control-Allow-Origin", "*")
            elif self.path == "/item":
                body = b"<!doctype html><html><body><h1>Kettle</h1><p>Price: $31.00</p><script>fetch('/slow-api');</script></body></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
            else:
                body = b"<!doctype html><html><body><h1>Start</h1><a href='/item'>Open Kettle</a></body></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), SlowHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    url = f"http://127.0.0.1:{port}/start"

    calls = 0

    def complete(**kw):
        nonlocal calls
        calls += 1
        prompt = kw["messages"][0]["content"]
        if calls == 1:
            line = next(x for x in prompt.split("\n") if '"Open Kettle"' in x)
            el_id = int(line[1:line.index("]")])
            return {
                "json": {
                    "note": "Click Open Kettle",
                    "then": {"steps": [{"verb": "click", "el": el_id, "value": ""}], "expect": "", "answer": "", "last": False, "params": []},
                },
                "attempts": 1, "usd": 0.0,
            }
        # Simulate a slow ~0.8s LLM call on turn 2: pipelined during settle() so it finishes before/as settle() ends!
        time.sleep(0.8)
        assert "Price: $31.00" in prompt
        return {
            "json": {"note": "Read price", "then": {"answer": "$31.00", "evidence": "Price: $31.00", "params": []}},
            "attempts": 1, "usd": 0.0,
        }

    eng = _eng(tmp_path, complete)
    try:
        r = eng.act(f"On {url} open Kettle and read its price", url, fallback=False)
        assert r.ok and r.answer == "$31.00", r
        turns = r.metadata["trace"]["turns"]
        assert any(t.get("spec_hit") for t in turns), turns
        assert calls == 2  # Zero wasted calls!
        hit_turn = next(t for t in turns if t.get("spec_hit"))
        assert hit_turn["s"] < 0.5, hit_turn
    finally:
        eng.close()
        srv.shutdown()
        srv.server_close()


def test_pipelined_next_turn_discards_speculative_reply_when_price_changes_before_settle(tmp_path, shop, page):  # noqa: F811
    """If an equal-length number swaps ($31.00 -> $99.00) during settle() AFTER the 0.25s snapshot, the speculative reply
    MUST be discarded and the authoritative post-settle price ($99.00) returned."""
    page(
        "/item2",
        "<h1>Kettle</h1><p id='p'>Price: $31.00</p>"
        "<script>"
        "let k=0; const iv=setInterval(()=>{const s=document.createElement('span');s.style.display='none';document.body.appendChild(s);if(++k>12)clearInterval(iv);}, 60);"
        "setTimeout(()=>{document.getElementById('p').innerText='Price: $99.00';}, 450);"
        "</script>",
    )
    page("/start2", "<h1>Start</h1><a href='/item2'>Open Kettle</a>")
    url = f"{shop.url}/start2"

    seen_prices: list[str] = []

    def complete(**kw):
        prompt = kw["messages"][0]["content"]
        if "DONE SO FAR:" not in prompt:
            line = next(x for x in prompt.split("\n") if '"Open Kettle"' in x)
            el_id = int(line[1:line.index("]")])
            return {
                "json": {
                    "note": "Click Open Kettle",
                    "then": {"steps": [{"verb": "click", "el": el_id, "value": ""}], "expect": "", "answer": "", "last": False, "params": []},
                },
                "attempts": 1, "usd": 0.0,
            }
        price = "$99.00" if "$99.00" in prompt else "$31.00"
        seen_prices.append(price)
        return {
            "json": {"note": "Read price", "then": {"answer": price, "evidence": f"Price: {price}", "params": []}},
            "attempts": 1, "usd": 0.0,
        }

    eng = _eng(tmp_path, complete)
    r = eng.act(f"On {url} open Kettle and read its price", url, fallback=False)
    assert r.ok and r.answer == "$99.00", (r, seen_prices)
    turns = r.metadata["trace"]["turns"]
    assert not any(t.get("spec_hit") for t in turns), turns
    assert "$31.00" in seen_prices and "$99.00" in seen_prices  # Speculative $31.00 fired AND was discarded for $99.00!
    eng.close()


def test_pipelined_pick_overlaps_miss_wait_and_deterministic_always_wins(tmp_path, shop, page):  # noqa: F811
    """When a saved target is renamed, _pick_early overlaps _which with run_step()'s miss wait (early=True).
    When the target appears late deterministically, deterministic resolution wins 100% over any speculative pick."""
    page("/goods", "<h1>Goods</h1><a href='/p/kettle'>Kettle</a> <a href='/p/toaster-pro'>Toaster Pro Deluxe</a>")
    page("/p/kettle", "<h1>Kettle</h1><p>Price: $31.00</p>")
    page("/p/toaster-pro", "<h1>Toaster Pro Deluxe</h1><p>Price: $24.00</p>")
    url = f"{shop.url}/goods"

    pick_calls = 0

    def complete(**kw):
        nonlocal pick_calls
        tag = kw.get("tag")
        prompt = kw["messages"][0]["content"]
        if tag == "act_pick":
            pick_calls += 1
            import json
            payload = json.loads(prompt)
            choice = next(c for c in payload["choices"] if "Toaster" in c["name"])
            time.sleep(0.5)
            return {"json": {"el": choice["el"]}, "attempts": 1, "usd": 0.0}
        if "DONE SO FAR:" not in prompt:
            line = next(x for x in prompt.split("\n") if '"Kettle"' in x)
            el_id = int(line[1:line.index("]")])
            return {
                "json": {
                    "note": "Click Kettle",
                    "then": {"steps": [{"verb": "click", "el": el_id, "value": ""}], "expect": "", "answer": "", "last": False, "params": ["product=Kettle"]},
                },
                "attempts": 1, "usd": 0.0,
            }
        return {
            "json": {"note": "Done", "then": {"answer": "$31.00", "evidence": "Price: $31.00", "params": ["product=Kettle"]}},
            "attempts": 1, "usd": 0.0,
        }

    eng = _eng(tmp_path, complete)
    r1 = eng.act(f"On {url} what is the price of Kettle?", url, fallback=False)
    assert r1.ok and r1.answer == "$31.00"

    # Replay for "Toaster": exact link "Toaster" is missing ("Toaster Pro Deluxe" is shown instead) -> _pick_early fires!
    r2 = eng.act(f"On {url} what is the price of Toaster?", url, fallback=False)
    assert r2.ok and r2.answer == "$24.00", r2
    assert pick_calls == 1
    pick_turns = [t for t in r2.metadata["trace"]["turns"] if t.get("pick")]
    assert pick_turns and pick_turns[0].get("early") is True, pick_turns

    # Now test deterministic priority: link "Mixer" appears 500ms AFTER run_step begins (after STILL_S=0.25s on_miss fires!)
    page("/goods-late", "<h1>Goods</h1><a href='/p/wrong'>Mixer Wrong</a>")
    page("/p/mixer", "<h1>Mixer</h1><p>Price: $55.00</p>")
    page("/p/wrong", "<h1>Wrong</h1><p>Price: $999.00</p>")

    from compass.actions import run_step
    web = Web(f"{shop.url}/goods-late", commit_approved=False, deadline=time.monotonic() + 30.0, fresh=True)
    miss_fired = threading.Event()
    try:
        tab = Tab(web, f"{shop.url}/goods-late")
        try:
            tab.on(lambda t: t.evaluate(
                "() => setTimeout(()=>{const a=document.createElement('a');a.href='/p/mixer';a.textContent='Mixer';document.body.appendChild(a);}, 500)"
            ))
            step = {"verb": "click", "target": {"role": "link", "name": "{product}", "near": "", "cands": []}, "value": "", "after": {"url": "/p/mixer"}}
            ok, why, _ = run_step(tab, step, {"product": "Mixer"}, check=True, on_miss=lambda _t, _s: miss_fired.set())
            assert ok and not why
            assert miss_fired.is_set()
            assert "/p/mixer" in tab.url()  # Deterministic match won over "Mixer Wrong"!
        finally:
            tab.close()
    finally:
        web.close()
    eng.close()


def test_post_fill_speculation_hits_inherits_caller_context_and_invalid_input_stays_quiet(tmp_path, shop, page):  # noqa: F811
    """Post-fill settle speculation does not duplicate history lines (spec_hit=True), runs non-daemon with caller
    contextvars, and observe_readonly() never dispatches DOM 'invalid' events."""
    import contextvars

    page(
        "/form-spec",
        "<h1>Search</h1>"
        "<input id='q' aria-label='Query' required>"
        "<p id='out'></p><p id='inv'>invalid_events=0</p>"
        "<script>"
        "let inv=0; document.getElementById('q').addEventListener('invalid', ()=>{ inv++; document.getElementById('inv').textContent='invalid_events='+inv; });"
        "document.getElementById('q').addEventListener('input', ()=>{ document.getElementById('out').textContent='Found: '+document.getElementById('q').value; });"
        "</script>",
    )
    url = f"{shop.url}/form-spec"
    tag_var: contextvars.ContextVar[str] = contextvars.ContextVar("tag_var", default="unset")
    seen_ctx: list[tuple[str, bool]] = []

    def complete(**kw):
        prompt = kw["messages"][0]["content"]
        seen_ctx.append((tag_var.get(), threading.current_thread().daemon))
        if "DONE SO FAR:" not in prompt:
            line = next(x for x in prompt.split("\n") if '"Query"' in x)
            el_id = int(line[1:line.index("]")])
            return {
                "json": {
                    "note": "Type Kettle",
                    "then": {"steps": [{"verb": "fill", "el": el_id, "value": "Kettle"}], "expect": "", "answer": "", "last": False, "params": []},
                },
                "attempts": 1, "usd": 0.0,
            }
        assert "Found: Kettle" in prompt
        assert "invalid_events=0" in prompt
        # Verify the fill line was NOT duplicated in DONE SO FAR
        assert prompt.count('fill textbox "Query" = "Kettle"') == 1
        return {
            "json": {"note": "Read result", "then": {"answer": "Kettle", "evidence": "Found: Kettle", "params": []}},
            "attempts": 1, "usd": 0.0,
        }

    eng = _eng(tmp_path, complete)
    tok = tag_var.set("caller-scope")
    try:
        r = eng.act(f"On {url} type Kettle into Query and report what is Found", url, fallback=False)
    finally:
        tag_var.reset(tok)
    assert r.ok and r.answer == "Kettle", r
    turns = r.metadata["trace"]["turns"]
    assert any(t.get("spec_hit") for t in turns), turns
    assert all(val == "caller-scope" and not is_daemon for val, is_daemon in seen_ctx), seen_ctx
    eng.close()
