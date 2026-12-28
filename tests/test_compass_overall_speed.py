"""Offline tests for overall Compass speedups and table-column verification safety."""
from __future__ import annotations

import http.server
import re
import socketserver
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from atlas.compass.pageweb import Web, _Busy
from compass.act_runner import ActionRunner, _explicit_nav_targets, _match_explicit_nav_link, last_page, values_seen
from compass.actions import Tab, bad_transform, fill_in, run_step, templatize
from compass.engine import Compass
from compass.lists import pick_option


class _Site:
    def __init__(self, routes: dict[str, str]):
        self.routes = routes
        site = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body = site.routes.get(self.path, "<h1>404</h1>").encode("utf-8")
                self.send_response(200 if self.path in site.routes else 404)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args):
                pass

        self.srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class _Req:
    def __init__(self, url: str, page_url: str = "https://shop.example/item", method: str = "GET"):
        self.url = url
        self.method = method
        self.post_data_buffer = None
        self.frame = SimpleNamespace(url=page_url)


def _fake_req(url: str, page_url: str = "https://shop.example/item", method: str = "GET"):
    return _Req(url, page_url, method)


def test_busy_loading_filters_stale_polling_answered_and_third_party_analytics():
    busy = _Busy()
    old_req = _fake_req("https://shop.example/api/old")
    busy.add(old_req)
    busy.begun[old_req] = time.monotonic() - 0.5
    busy.new_page = time.monotonic()
    # Stale request from replaced document must not stall settle().
    assert not busy.loading()

    # Third-party request stays within the site-less advert window, but is excluded when scoped to site.
    ga_req = _fake_req("https://www.google-analytics.com/g/collect?v=2")
    busy.add(ga_req)
    assert busy.loading()
    assert not busy.loading("shop.example")

    # Polling request (>= 3 identical requests) must not stall settle().
    poll_req = _fake_req("https://shop.example/api/heartbeat")
    for _ in range(3):
        busy.add(poll_req)
    assert not busy.loading("shop.example")

    # Active same-site data request MUST still report loading().
    live_req = _fake_req("https://shop.example/api/prices")
    busy.add(live_req)
    assert busy.loading()
    assert busy.loading("shop.example")

    # Streaming response that started answering > BODY_S ago stops stalling.
    busy.answered[live_req] = time.monotonic() - (_Busy.BODY_S + 0.1)
    assert not busy.loading("shop.example")


def test_frameset_settle_does_not_hit_empty_page_stall():
    site = _Site({
        "/": '<frameset cols="30%,70%"><frame name="NAV" src="/nav"><frame name="MAIN" src="/main"></frameset>',
        "/nav": "<html><body><p>Navigation Menu Index</p></body></html>",
        "/main": '<html><body><h1>Art Search</h1><form><input name="title" placeholder="Title"><button>Search</button></form></body></html>',
    })
    web = Web(f"frameset test {site.url}", fresh=True)
    try:
        warm = Web(f"frameset test {site.url}", fresh=True)
        Tab(warm, site.url + "/nav").close()  # the browser itself starts here, outside the time measured
        warm.close()
        t0 = time.monotonic()
        tab = Tab(web, site.url + "/")
        elapsed = time.monotonic() - t0
        try:
            # Before frame-aware settle, every frameset open spun >= 2.5s on the empty-body branch.
            assert elapsed < 2.2, f"frameset Tab open took {elapsed:.2f}s (expected <2.2s)"
            t1 = time.monotonic()
            tab.settle(most_s=4.0, quiet_ms=200)
            settle_s = time.monotonic() - t1
            assert settle_s < 1.0, f"frameset settle took {settle_s:.2f}s (expected <1.0s)"
        finally:
            tab.close()
    finally:
        web.close()
        site.close()


def test_target_blank_click_adopts_without_double_settle():
    site = _Site({
        "/": '<html><body><h1>Start Page Content</h1><a href="/dest" target="_blank">Open Details</a></body></html>',
        "/dest": "<html><body><h1>Destination Details</h1><p>Final value: 4299</p></body></html>",
    })
    web = Web(f"popup test {site.url}", fresh=True)
    try:
        tab = Tab(web, site.url + "/")
        try:
            obs = tab.observe()
            link = next(e for e in obs["els"] if e["name"] == "Open Details")
            settle_calls = []
            orig_settle = tab.settle

            def tracked_settle(*a, **k):
                settle_calls.append(tab.url())
                return orig_settle(*a, **k)

            tab.settle = tracked_settle  # type: ignore[method-assign]
            tab.act("click", f'[data-compass-i="{link["i"]}"]', "")
            assert "/dest" in tab.url()
            assert len(settle_calls) == 1, f"expected 1 settle on adopted tab, got {len(settle_calls)}: {settle_calls}"
        finally:
            tab.close()
    finally:
        web.close()
        site.close()


def test_custom_combobox_scoped_fast_path():
    site = _Site({
        "/": """<html><body><h1>Filter</h1>
        <button id="season" role="combobox" aria-expanded="false" aria-controls="season-list"
          onclick="const l=document.getElementById('season-list'); l.style.display='block'; this.setAttribute('aria-expanded','true');">Season</button>
        <ul id="season-list" role="listbox" style="display:none">
          <li role="option" onclick="document.getElementById('out').textContent='Picked 2024'">2024</li>
          <li role="option" onclick="document.getElementById('out').textContent='Picked 2025'">2025</li>
          <li role="option" onclick="document.getElementById('out').textContent='Picked 2026'">2026</li>
        </ul>
        <div id="out">none</div></body></html>""",
    })
    web = Web(f"combobox test {site.url}", fresh=True)
    try:
        tab = Tab(web, site.url + "/")
        try:
            t0 = time.monotonic()
            why = tab.on(lambda p: pick_option(p, p.locator("#season"), "2025", p.wait_for_timeout, lambda _o: ""))
            took = time.monotonic() - t0
            assert why == ""
            assert "Picked 2025" in tab.state()[1]
            assert took < 1.2, f"custom combobox fast path took {took:.2f}s"
        finally:
            tab.close()
    finally:
        web.close()
        site.close()


def test_explicit_nav_targets_and_matching_safety():
    # Preserves meaningful words like "Docs" verbatim rather than stripping them.
    assert _explicit_nav_targets("Open API Docs and tell me the rate limit")[0] == "API Docs"
    assert _explicit_nav_targets('Click "Pricing Page" and report the Pro price') == ["Pricing Page"]
    # Rejects vague targets, prerequisites, and conjunctions.
    assert _explicit_nav_targets("Open the first result and read the price") == []
    assert _explicit_nav_targets("Open Pricing after logging in and read the price") == []
    assert _explicit_nav_targets("Open Pricing and Docs and compare them") == []
    assert _explicit_nav_targets("open Kettle and get one") == []
    assert _explicit_nav_targets("open the Kettle and tell me the stock level") == []

    obs = {
        "url": "https://example.org/",
        "els": [
            {"i": 1, "role": "link", "name": "API Docs", "disabled": False},
            {"i": 2, "role": "link", "name": "Delete Account", "disabled": False},
            {"i": 3, "role": "link", "name": "Download CSV", "disabled": False},
            {"i": 4, "role": "link", "name": "Pricing", "disabled": False},
        ],
        "alerts": [],
    }
    infos = {
        1: {"href": "https://example.org/docs/api", "attr": "/docs/api", "download": False, "method": ""},
        2: {"href": "https://example.org/delete", "attr": "/delete", "download": False, "method": ""},
        3: {"href": "https://example.org/export.csv", "attr": "/export.csv", "download": False, "method": ""},
        4: {"href": "https://example.org/pricing", "attr": "/pricing", "download": False, "method": ""},
    }
    hit = _match_explicit_nav_link("Open API Docs and tell me the rate limit", obs, "https://example.org/", link_info_fn=lambda _: infos)
    assert hit is not None and hit["i"] == 1
    assert _match_explicit_nav_link("Open Delete Account and confirm", obs, "https://example.org/", link_info_fn=lambda _: infos) is None
    assert _match_explicit_nav_link("Open Download CSV and read row 1", obs, "https://example.org/", link_info_fn=lambda _: infos) is None


def test_explicit_nav_fast_path_skips_turn0_llm_even_when_commit_approved(tmp_path: Path):
    site = _Site({
        "/": '<html><body><h1>Example Home</h1><nav><a href="/pricing">Pricing</a></nav></body></html>',
        "/pricing": "<html><body><h1>Pricing</h1><p>Pro plan: $49/month</p></body></html>",
    })
    calls: list[str] = []

    def fake_complete(**kwargs):
        calls.append(kwargs.get("tag", ""))
        return {"json": {"note": "read price", "then": {"answer": "$49/month", "evidence": "Pro plan: $49/month", "params": []}}}

    eng = Compass(db_path=tmp_path / "c.sqlite", complete=fake_complete, model="fake")
    try:
        res = eng.act("Go to Pricing and tell me the Pro plan price", site.url + "/", commit_approved=True, fallback=False)
        assert res.ok and res.answer == "$49/month"
        assert calls == ["act"], f"expected only 1 LLM call (Turn 1 read), got {calls}"
        turns = res.metadata["trace"]["turns"]
        assert turns[0].get("fast_nav") is True
    finally:
        eng.close()
        site.close()


def test_swapped_columns_and_similar_table_do_not_return_wrong_verified_answer():
    # Page v1: Item | Old Price | Price -> Widget has Old Price $50, Price $31
    html_v1 = """<html><body><h1>Catalog</h1>
    <table><thead><tr><th>Item</th><th>Old Price</th><th>Price</th></tr></thead>
    <tbody><tr><td>Widget</td><td>$50</td><td>$31</td></tr></tbody></table></body></html>"""
    # Page v2: Columns swapped -> Item | Price | Old Price -> td:nth-child(3) is now Old Price ($50)!
    html_v2_swapped = """<html><body><h1>Catalog</h1>
    <table><thead><tr><th>Item</th><th>Price</th><th>Old Price</th></tr></thead>
    <tbody><tr><td>Widget</td><td>$31</td><td>$50</td></tr></tbody></table></body></html>"""
    # Page v3: Similar table inserted above with different column header -> td:nth-child(3) is Shipping ($5)
    html_v3_inserted = """<html><body><h1>Catalog</h1>
    <table><thead><tr><th>Item</th><th>Weight</th><th>Shipping</th></tr></thead>
    <tbody><tr><td>Widget</td><td>2kg</td><td>$5</td></tr></tbody></table>
    <table><thead><tr><th>Item</th><th>Old Price</th><th>Price</th></tr></thead>
    <tbody><tr><td>Widget</td><td>$50</td><td>$31</td></tr></tbody></table></body></html>"""

    site = _Site({"/v1": html_v1, "/v2": html_v2_swapped, "/v3": html_v3_inserted})
    web = Web(f"table column test {site.url}", fresh=True)
    try:
        tab = Tab(web, site.url + "/v1")
        try:
            el_spec = tab.answer_el("$31", ["price", "widget"])
            beside_spec = tab.beside("$31", "Widget")
            assert el_spec is not None and el_spec.get("col") == "price"
            assert beside_spec is not None and beside_spec.get("col") == "price"
            assert tab.read_el(el_spec) == "$31"
            assert tab.read_beside("Widget", beside_spec) == "$31"

            # Swapped columns: BOTH read_el and read_beside MUST refuse to return "$50" (Old Price).
            tab.act("goto", "", site.url + "/v2")
            assert tab.read_el(el_spec) is None
            assert tab.read_beside("Widget", beside_spec) is None

            # Similar table added above: read_beside skips the Shipping column and reads only Price ($31);
            # read_el must NOT return "$5" from the inserted table!
            tab.act("goto", "", site.url + "/v3")
            assert tab.read_el(el_spec) != "$5"
            assert tab.read_beside("Widget", beside_spec) == "$31"
        finally:
            tab.close()
    finally:
        web.close()
        site.close()


def test_swapped_numeric_year_columns_do_not_return_wrong_verified_answer():
    html_v1 = """<html><body><h1>Revenue</h1>
    <table><thead><tr><th>Region</th><th>2025</th><th>2026</th></tr></thead>
    <tbody><tr><td>EMEA</td><td>$12M</td><td>$19M</td></tr></tbody></table></body></html>"""
    html_v2 = """<html><body><h1>Revenue</h1>
    <table><thead><tr><th>Region</th><th>2026</th><th>2025</th></tr></thead>
    <tbody><tr><td>EMEA</td><td>$19M</td><td>$12M</td></tr></tbody></table></body></html>"""
    site = _Site({"/y1": html_v1, "/y2": html_v2})
    web = Web(f"numeric col test {site.url}", fresh=True)
    try:
        tab = Tab(web, site.url + "/y1")
        try:
            el_spec = tab.answer_el("$19M", ["2026", "emea"])
            beside_spec = tab.beside("$19M", "EMEA")
            assert el_spec is not None and el_spec.get("col") == "2026"
            assert beside_spec is not None and beside_spec.get("col") == "2026"
            assert tab.read_el(el_spec) == "$19M"
            assert tab.read_beside("EMEA", beside_spec) == "$19M"
            tab.act("goto", "", site.url + "/y2")
            assert tab.read_el(el_spec) is None
            assert tab.read_beside("EMEA", beside_spec) is None
        finally:
            tab.close()
    finally:
        web.close()
        site.close()


def test_learned_replay_refuses_swapped_numeric_year_column(tmp_path: Path):
    """End-to-end learned replay must not return the 2025 cell when 2025/2026 columns swap."""
    html_v1 = """<html><body><h1>Revenue</h1>
    <table><thead><tr><th>Region</th><th>2025</th><th>2026</th></tr></thead>
    <tbody><tr><td>EMEA</td><td>$12M</td><td>$19M</td></tr></tbody></table></body></html>"""
    html_v2 = """<html><body><h1>Revenue</h1>
    <table><thead><tr><th>Region</th><th>2026</th><th>2025</th></tr></thead>
    <tbody><tr><td>EMEA</td><td>$19M</td><td>$12M</td></tr></tbody></table></body></html>"""
    state = {"html": html_v1}

    class MutableSite(_Site):
        pass

    site = MutableSite({})
    orig_routes = site.routes
    orig_routes["/rev"] = html_v1
    calls = [0]

    def fake_complete(**kwargs):
        calls[0] += 1
        prompt = str((kwargs.get("messages") or [{}])[0].get("content") or "")
        ev_line = next((ln for ln in prompt.splitlines() if "EMEA" in ln and "$19M" in ln), "EMEA $12M $19M")
        return {"json": {"note": "read 2026", "then": {
            "answer": "$19M", "evidence": ev_line,
            "params": ["year=2026"],
        }}}

    eng = Compass(db_path=tmp_path / "c.sqlite", complete=fake_complete, model="fake")
    try:
        r1 = eng.act("Tell me the 2026 revenue for EMEA", site.url + "/rev", commit_approved=True, fallback=False)
        assert r1.ok and r1.answer == "$19M" and r1.learned
        assert calls[0] == 1

        # Swap 2025 and 2026 columns on the live page: saved replay MUST NOT return "$12M" as verified!
        state["html"] = html_v2
        orig_routes["/rev"] = html_v2
        r2 = ActionRunner(eng).run(
            "Tell me the 2026 revenue for EMEA", site.url + "/rev",
            commit_approved=True, fallback=False, learn=False, max_time_s=30,
            fallback_runner=None, saved_only=True,
        )
        assert r2.answer != "$12M", "swapped numeric column must not return the wrong year's cell"
    finally:
        eng.close()
        site.close()


def test_ready_wait_no_double_sleep():
    sleeps: list[float] = []

    class FakeTab:
        def resolve(self, _spec):
            return {"ok": False}

        def on(self, fn):
            class _P:
                def wait_for_timeout(self, ms):
                    sleeps.append(ms)
                    time.sleep(ms / 1000.0)
            return fn(_P())

        def state(self):
            return ("https://example.org/", "waiting")

        def act(self, verb, sel, value, sel2="", **_kw):
            sleeps.append(-float(value or 0))

        def wait_until(self, pred, most_s, **_kw):
            return pred(*self.state())

    tab = FakeTab()
    steps = [
        {"verb": "wait", "value": "0.3"},
        {"verb": "click", "target": {"role": "button", "name": "{item}"}},
    ]
    ready_ok, spent = ActionRunner._ready(tab, steps, 0, {"item": "Widget"})
    assert ready_ok is False
    assert spent >= 0.25
    # Passing waited=True ensures run_step does not sleep the wait duration a second time.
    ok, why, _ = run_step(tab, steps[0], {"item": "Widget"}, check=True, waited=True)
    assert ok and not why
    assert not any(s < 0 for s in sleeps), "run_step must not call tab.act('wait') again when waited=True"


def test_squash_and_lines_cache_semantics():
    from atlas.compass.pagedoc import squash
    from compass.actions import _lines

    assert squash("  foo\u00a0\tbar\n\n baz  ") == "foo bar baz"
    assert squash("") == ""
    raw = "  Alpha \n\n Beta\tOne \n"
    a = _lines(raw)
    assert a == ["Alpha", "Beta One"]
    a.append("MUTATED")
    assert _lines(raw) == ["Alpha", "Beta One"]


def test_answer_el_single_pass_try_quoted():
    site = _Site({
        "/quoted": '<html><body><h1>Quote</h1><p id="q">\u201cSolaris\u201d</p></body></html>',
        "/both": '<html><body><h1>Both</h1><p id="q">"Solaris"</p><p id="p">Solaris</p></body></html>',
    })
    web = Web(f"quoted answer_el test {site.url}", fresh=True)
    try:
        tab = Tab(web, site.url + "/quoted")
        try:
            assert tab.answer_el("Solaris", ["quote"]) is None
            got = tab.answer_el("Solaris", ["quote"], try_quoted=True)
            assert got is not None and got.get("quoted") is True
            assert got["sel"] == "#q"

            tab.act("goto", "", site.url + "/both")
            got2 = tab.answer_el("Solaris", ["both"], try_quoted=True)
            assert got2 is not None and not got2.get("quoted")
            assert got2["sel"] == "#p"
        finally:
            tab.close()
    finally:
        web.close()
        site.close()


def test_gap_expect_already_changed_and_delayed_spa(tmp_path: Path):
    """Covers both immediate page update with `{answer}` expect and delayed SPA loading state."""
    site = _Site({
        "/calc": """<html><body><h1>Calc</h1>
        <form onsubmit="event.preventDefault(); document.getElementById('out').textContent='Total interest: $2,723';">
        <input id="amt" aria-label="Amount"><button type="submit">Compute</button></form>
        <p id="out"></p></body></html>""",
        "/spa": """<html><body><h1>SPA</h1>
        <button onclick="document.getElementById('out').textContent='Loading...'; setTimeout(() => { document.getElementById('out').textContent='Result: 99'; }, 600);">Go</button>
        <p id="out"></p></body></html>""",
    })
    calls = [0]

    def fake_complete(**kwargs):
        calls[0] += 1
        tag = kwargs.get("tag", "")
        if tag == "act_read":
            return {"json": {"result": {"answer": "$2,723", "evidence": "Total interest: $2,723"}}}
        prompt = str((kwargs.get("messages") or [{}])[0].get("content") or "")
        if "/calc" in prompt:
            return {"json": {"note": "calc", "then": {
                "expect": "Interest paid: {answer}", "answer": "$1,000", "last": True, "params": ["amount=18500"],
                "steps": [{"verb": "fill", "el": 0, "value": "18500"}, {"verb": "click", "el": 1, "value": ""}],
            }}}
        return {"json": {"note": "spa", "then": {
            "expect": "Result: {answer}", "answer": "0", "last": True, "params": [],
            "steps": [{"verb": "click", "el": 0, "value": ""}],
        }}}

    eng = Compass(db_path=tmp_path / "c.sqlite", complete=fake_complete, model="fake")
    try:
        r1 = eng.act("Calculate interest for 18500", site.url + "/calc", commit_approved=True, fallback=False)
        assert r1.ok and r1.answer == "$2,723", (r1.status, r1.reason)

        r2 = eng.act("Click Go and tell me the result", site.url + "/spa", commit_approved=True, fallback=False)
        assert r2.ok and r2.answer == "99", (r2.status, r2.reason)
    finally:
        eng.close()
        site.close()


_ROWS = {"Kettle": "$31.00", "Toaster": "$22.50", "Lamp": "$9.99"}


def _priced(title: str, rows: dict[str, str]) -> str:
    body = "".join(f"<tr><td>{k}</td><td>{v}</td><td>5</td></tr>" for k, v in rows.items())
    return f"<h1>{title}</h1><table><tr><th>Product</th><th>Price</th><th>Left</th></tr>{body}</table>"


@pytest.mark.parametrize("after", [
    _priced("Spare parts", dict.fromkeys(_ROWS, "$0.50")) + _priced("Price list", _ROWS),  # one more like it, above
    "<p>New</p>" + _priced("Price list", dict.fromkeys(_ROWS, "$0.50")).replace("<h1>", "<h1>Old ") + _priced("Price list", _ROWS),
    _priced("Spare parts", dict.fromkeys(_ROWS, "$0.50")),  # another one in its place
])
def test_a_saved_answer_is_not_read_from_another_table_with_the_same_columns(tmp_path: Path, after: str):
    site = _Site({"/list": _priced("Price list", _ROWS)})
    calls = [0]

    def model(**kwargs):
        calls[0] += 1
        return {"json": {"note": "n", "then": {"answer": "$31.00", "evidence": "Kettle $31.00 5", "params": ["product=Kettle"]}}}

    eng = Compass(db_path=tmp_path / "c.sqlite", complete=model, model="fake")
    ask = "in the price list, what is the price of Kettle"
    try:
        assert eng.act(ask, site.url + "/list", fallback=False).learned
        calls[0] = 0
        again = eng.act(ask, site.url + "/list", fallback=False)
        assert (again.answer, calls[0]) == ("$31.00", 0)  # the same page costs nothing
        site.routes["/list"] = after
        got = ActionRunner(eng).run(ask, site.url + "/list", commit_approved=False, fallback=False, learn=False, max_time_s=20, fallback_runner=None, saved_only=True)
        assert got.answer != "$0.50"
    finally:
        eng.close()
        site.close()


def test_a_table_that_had_a_twin_when_it_was_learned_is_still_read(tmp_path: Path):
    site = _Site({"/list": _priced("Price list", _ROWS) + _priced("Spare parts", dict.fromkeys(_ROWS, "$0.50"))})
    web = Web(f"twin table test {site.url}", fresh=True)
    try:
        tab = Tab(web, site.url + "/list")
        try:
            spec = tab.answer_el("$31.00", ["price", "kettle"])
            assert spec["twins"] == 1 and spec["title"] == "price list"
            assert tab.read_el(spec) == "$31.00"
        finally:
            tab.close()
    finally:
        web.close()
        site.close()


def test_a_link_kept_for_one_page_replays_while_that_page_says_the_same(tmp_path: Path):
    """The page is held against its own words when the route was saved, not against what the model was shown (pictures the task names first)."""
    site = _Site({"/": '<h1>Docs</h1><p>Welcome</p><img alt="Diagram" src="/a.png" title="Shell setup"><a href="/fix">Help</a><p>Read on</p>',
                  "/fix": "<h1>Fix</h1><p>Run tool doctor now</p>"})
    calls = [0]

    def model(**kwargs):
        calls[0] += 1
        prompt = kwargs["messages"][0]["content"]
        if "tool doctor" in prompt.split("PAGE TEXT", 1)[-1]:
            return {"json": {"note": "n", "then": {"answer": "tool doctor", "evidence": "Run tool doctor now", "params": []}}}
        el = re.search(r'\[(\d+)\][^\n]*"Help"', prompt)[1]
        return {"json": {"note": "n", "then": {"steps": [{"verb": "click", "el": int(el), "value": ""}]}}}

    eng = Compass(db_path=tmp_path / "c.sqlite", complete=model, model="fake")
    ask = "Which command reports a missing shell or setup diagram?"
    try:
        first = eng.act(ask, site.url + "/", fallback=False)
        assert first.answer == "tool doctor" and first.learned
        calls[0] = 0
        again = eng.act(ask, site.url + "/", fallback=False)
        assert (again.answer, calls[0]) == ("tool doctor", 0)
    finally:
        eng.close()
        site.close()


class _Shop(_Site):
    """A search that leads to one page per thing. ``seen``: what was asked for, in order. A visitor who opened /eur pays in euros."""

    def __init__(self):
        super().__init__({})
        site, self.seen, self.price, self.leads = self, [], {"kettle": "31.00", "lamp": "9.99"}, {}

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                at, _, q = self.path.partition("?")
                site.seen.append(self.path)
                euros, extra = "cur=eur" in (self.headers.get("Cookie") or ""), []
                if at == "/eur":
                    extra, body = [("Set-Cookie", "cur=eur; Path=/")], '<h1>Euro shop</h1><p>Prices in euros</p><a href="/p/kettle">Kettle</a>'
                elif at == "/s":
                    thing = q.partition("=")[2].lower()
                    body = f'<h1>Results</h1><p>Found one thing for you</p><a href="{site.leads.get(thing, "/p/" + thing)}">{thing.title()}</a>'
                elif at.startswith("/p/") and at[3:] in site.price:
                    body = f"<h1>{at[3:].title()}</h1><p>Price: {'EUR' if euros else 'USD'} {site.price[at[3:]]}</p><p>In stock and sent today</p>"
                else:
                    body = '<h1>Shop</h1><p>Search our shop here</p><form action="/s"><input name="q" aria-label="Search"></form><a href="/eur">Euro shop</a>'
                self.send_response(200)
                for k, v in [("Content-Type", "text/html; charset=utf-8"), ("Content-Length", str(len(body))), *extra]:
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body.encode())

            def log_message(self, *_args):
                pass
        self.srv.RequestHandlerClass = Handler


def _shopper(calls: list[int], first: dict):
    """Goes the way ``first`` says from the start page, then through the link of that name, and reads the price."""
    def model(**kwargs):
        calls[0] += 1
        prompt = kwargs["messages"][0]["content"]
        page, thing = prompt.split("PAGE TEXT", 1)[-1], re.search(r"price of (?:a |the )?(\w+)", prompt)[1]
        if m := re.search(r"Price: (\w+ [\d.]+)", page):
            return {"json": {"note": "n", "then": {"answer": m[1], "evidence": m[0], "params": [] if first.get("forgets") else [f"product={thing}"]}}}
        name = thing.title() if "Search our shop" not in page else first.get("click")
        el = lambda n: int(re.search(rf'\[(\d+)\][^\n]*"{n}"', prompt)[1])  # noqa: E731
        steps = [{"verb": "click", "el": el(name), "value": ""}] if name else [
            {"verb": "fill", "el": el("Search"), "value": thing}, {"verb": "press", "el": el("Search"), "value": "Enter"}]
        return {"json": {"note": "n", "then": {"steps": steps}}}
    return model


@pytest.fixture
def shopping(tmp_path: Path):
    site, calls, open_ = _Shop(), [0], []

    def begin(**first):
        eng = Compass(db_path=tmp_path / "s.sqlite", complete=_shopper(calls, first), model="fake")
        open_.append(eng)

        def ask(thing: str):
            calls[0] = 0
            site.seen.clear()
            got = eng.act(f"what is the price of {thing}", site.url + "/", fallback=False)
            eng.wait_learning(20)
            return got.answer, calls[0], [(x or {}).get("how") for x in got.metadata["trace"]["steps"]]
        return site, eng, ask
    yield begin
    for eng in open_:
        eng.close()
    site.close()


def test_the_last_page_of_a_repeat_is_opened_while_the_steps_are_done(shopping):
    site, _eng, ask = shopping()
    assert ask("kettle")[0] == "USD 31.00"
    answer, calls, how = ask("kettle")
    assert (answer, calls, how[-1]) == ("USD 31.00", 0, "open already")
    assert site.seen.count("/p/kettle") == 1  # opened once, not twice
    site.price["kettle"] = "29.50"
    assert ask("kettle")[:2] == ("USD 29.50", 0)  # what the page says now
    answer, calls, how = ask("lamp")
    assert (answer, calls, how[-1]) == ("USD 9.99", 0, "open already")


def test_a_link_that_leads_elsewhere_now_is_followed(shopping):
    site, eng, ask = shopping()
    ask("kettle")
    site.price["kettle-2"], site.leads["kettle"] = "45.00", "/p/kettle-2"
    answer, _calls, how = ask("kettle")
    assert answer != "USD 31.00" and "open already" not in how
    assert not any(k.get("direct") for k in eng.store.all_action_skills())  # and it is not tried again


def test_a_page_that_says_something_else_to_a_new_visitor_is_not_opened_ahead(shopping):
    site, eng, ask = shopping(click="Euro shop")
    assert ask("kettle")[0] == "EUR 31.00"
    assert not any(k.get("direct") for k in eng.store.all_action_skills())
    answer, _calls, how = ask("kettle")
    assert answer == "EUR 31.00" and "open already" not in how


def test_which_routes_may_open_their_last_page_ahead():
    link = lambda name, to, **kw: {"verb": "click", "target": {"role": "link", "name": name}, "value": "", "after": {"url": to} if to else {}, **kw}  # noqa: E731
    route = lambda *steps: {"summary": "what is the price of {product}", "start_url": "https://shop.example/", "steps": list(steps), "answer": {}}  # noqa: E731
    page = link("{product}", "/p/{product:slug}")
    vals = {"product": "Blue Lamp", "size": "XL"}
    assert last_page(route(page), vals) == "https://shop.example/p/blue-lamp"
    assert last_page(route(link("Menu", ""), page), vals)
    for bad in (route(link("{size}", ""), page), route(link("{size}", "/s"), page), route(link("{product}", "/p/{product:id}")), route(page, link("More", "")),
                route({**page, "commits": "an order"}), route(link("Buy now", "/x"), page), route(link("Log out", "/logout")), {**route(page), "pieces": []}):
        assert last_page(bad, vals) == "", bad
    assert last_page(route(link("{size}", "/s"), page), vals, True)  # the very values it was saved with


@pytest.mark.parametrize("task, may", [
    ("What is the price of {product}?", True), ("On the shop, find the price of {product}", True), ("On https://shop.example/a search for {product} and tell me its price", True), ("Go to https://shop.example and tell me the price of {product}", True),
    ("Put {product} in the basket", False), ("Find {product} and put it in the basket", False), ("Find {product}, then buy it", False), ("Choose {product} for me", False), ("", False),
])
def test_only_a_task_that_asks_something_has_its_last_page_opened_ahead(task, may):
    step = {"verb": "click", "target": {"role": "link", "name": "{product}"}, "value": "", "after": {"url": "/p/{product:slug}"}}
    assert bool(last_page({"summary": task, "start_url": "https://shop.example/", "steps": [step], "answer": {}}, {"product": "Lamp"})) == may


def test_a_value_the_model_forgot_to_name_still_serves_the_next_thing(shopping):
    site, eng, ask = shopping(forgets=True)
    assert ask("kettle")[0] == "USD 31.00"
    (route,) = eng.store.all_action_skills()
    assert route["summary"] == "what is the price of {typed}"
    assert ask("lamp")[:2] == ("USD 9.99", 0)
    site.leads["vase"] = "/p/lamp"  # a result with its name that opens the page of something else
    assert ask("vase")[1] > 0  # the saved route refuses, and the model is asked


def test_which_values_are_seen_without_being_named():
    go, fill = lambda u: {"verb": "goto", "value": u}, lambda v, **t: {"verb": "fill", "value": v, "target": t}  # noqa: E731
    assert values_seen("Attendance at the 1970 Grand Final?", [go("https://a.example/seas/1970.html")], []) == {"number": "1970"}
    assert values_seen("How long does homemade hummus keep?", [fill("Hummus")], []) == {"typed": "hummus"}
    for task, steps, known in (
        ("From 9 March 1970 on?", [go("https://a.example/1970")], []), ("See https://a.example/1970 now", [go("https://a.example/1970")], []),
        ("Is tea in tea bags cheap?", [fill("tea")], []), ("How long does homemade hummus keep?", [fill("hummus")], ["homemade hummus"]),
        ("What did 1970 bring?", [go("https://1970.example/x19701")], []), ("What does kim owe?", [fill("kim"), fill("sun9", type="password")], []),
        ("How much is it?", [fill("kettle")], []),
    ):
        assert values_seen(task, steps, known) == {}, task


def test_a_code_is_put_into_an_address_the_way_the_site_writes_it():
    at = templatize("https://boats.example/boats/u96.htm", {"boat": "U-96"}, url=True)
    assert at == "https://boats.example/boats/{boat:flat}.htm" and fill_in(at, {"boat": "U-552"}) == "https://boats.example/boats/u552.htm"
    assert bad_transform({"steps": [{"verb": "goto", "value": at}]}, {"boat": "Bismarck"})
    assert templatize("https://boats.example/menu960", {"boat": "U-96"}, url=True).endswith("/menu960")
