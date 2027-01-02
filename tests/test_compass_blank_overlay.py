"""A blank layer with no text and no controls over a target: wait briefly for it to clear, never force through, and say what can be done if it stays."""
from __future__ import annotations

import time

import pytest

from benchmarks.actions_v1 import fixture
from tests.test_compass_actions import Actor, _eng
from tests.test_compass_several import shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")

# Mirrors a modal loading veil: a full-viewport fixed backdrop plus a spinner dialog whose titlebar/close button is hidden.
_LOADING_PAGE = """
<h1>Resource Data</h1>
<a id="next" href="#done" onclick="event.preventDefault();document.getElementById('out').textContent='Output: 261'">Go to system info</a>
<p id="out">Waiting for selection</p>
<div id="veil" style="position:fixed;inset:0;background:rgba(0,0,0,0.3);z-index:100"></div>
<div id="spinner" role="dialog" aria-modal="true" style="position:fixed;top:40%;left:45%;width:120px;height:120px;z-index:101">
  <div style="display:none"><span>&nbsp;</span><button type="button" title="Close">Close</button></div>
  <div style="width:100px;height:100px"></div>
</div>
<script>setTimeout(() => { document.getElementById('veil').remove(); document.getElementById('spinner').remove(); }, __MS__);</script>
"""


def test_transient_blank_loading_layer_is_waited_for_and_replays(tmp_path, shop, monkeypatch):  # noqa: F811
    """A blank loading veil that clears after ~2.4 s (past the 1.5 s click timeout) succeeds without failing or getting stuck."""
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/pv-start", ("Start", (
        '<h1>Start</h1><label for="z">Zip</label><input id="z" type="text">'
        '<a id="go" href="/pv-next">GO</a>')))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/pv-next", ("Next", _LOADING_PAGE.replace("__MS__", "2400")))

    turns = [
        {"steps": [("fill", ("textbox", "Zip"), "33131"), ("click", ("link", "GO"), "")]},
        {"steps": [("click", ("link", "Go to system info"), "")],
         "expect": "Output: {answer}", "answer": "261", "params": {"zip": "33131"}},
        # If the click fails with "covered by 'a box': close that first", mimic m10_pvwatts_05 trying to close a nonexistent box.
        {"steps": [("click", None, "Close"), ("click", ("link", "Go to system info"), "")]},
        {"steps": [("click", None, "Close")]},
    ]
    actor = Actor(turns)
    eng = _eng(tmp_path, actor)
    try:
        r1 = eng.act(f"On {shop.url}/pv-start enter zip 33131, go to system info and tell me the output",
                     f"{shop.url}/pv-start", fallback=False)
        assert r1.ok and r1.answer == "261" and actor.calls == 2, (r1.status, r1.reason, actor.calls, r1.metadata)

        r2 = eng.act(f"On {shop.url}/pv-start enter zip 80202, go to system info and tell me the output",
                     f"{shop.url}/pv-start", fallback=False)
        assert r2.ok and r2.answer == "261" and r2.model_calls == 0, (r2.status, r2.reason, r2.metadata)
    finally:
        eng.close()


def test_persistent_blank_layer_fails_after_bounded_wait_with_actionable_message(tmp_path, shop, monkeypatch):  # noqa: F811
    """A blank layer that does not go away by itself is never clicked through, fails bounded, and tells the model what it can do."""
    body = """
    <h1>Tool</h1>
    <a id="next" href="#done" onclick="event.preventDefault();document.getElementById('out').textContent='Ready: 99'">Continue</a>
    <p id="out">Pending</p>
    <div id="veil" style="position:fixed;inset:0;background:rgba(0,0,0,0.3);z-index:100"></div>
    <script>document.addEventListener('keydown', e => { if (e.key === 'Escape') { const v = document.getElementById('veil'); if (v) v.remove(); } });</script>
    """
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/pv-stuck", ("Tool", body))

    actor = Actor([
        {"steps": [("click", ("link", "Continue"), "")]},
        {"steps": [("press", None, "Escape"), ("click", ("link", "Continue"), "")],
         "expect": "Ready: {answer}", "answer": "99"},
    ])
    eng = _eng(tmp_path, actor)
    try:
        t0 = time.monotonic()
        r = eng.act(f"On {shop.url}/pv-stuck click Continue and tell me the number", f"{shop.url}/pv-stuck", fallback=False)
        elapsed = time.monotonic() - t0
        assert r.ok and r.answer == "99" and actor.calls == 2, (r.status, r.reason, r.metadata)
        assert elapsed < 12, f"waited too long: {elapsed:.2f}s"
        seen = actor.seen[1]
        assert "covered by" in seen and "close that first" not in seen, seen
        assert "wait" in seen.lower() and "escape" in seen.lower(), seen
    finally:
        eng.close()


def test_a_modal_that_says_nothing_is_never_clicked_through(tmp_path, shop, monkeypatch):  # noqa: F811
    """It does not go away, and the model is told."""
    body = """
    <h1>Tool</h1>
    <button id="go" onclick="document.getElementById('out').textContent='Ready: 7'">Run</button>
    <p id="out">Idle</p>
    <div id="veil" style="position:fixed;inset:0;background:rgba(0,0,0,0.4);z-index:100"></div>
    <div role="dialog" aria-modal="true" style="position:fixed;top:40px;left:40px;width:120px;height:80px;background:#fff;z-index:101">
      <button id="x" aria-label="" style="width:24px;height:24px" onclick="document.getElementById('veil').remove();this.parentElement.remove()"></button>
    </div>
    """
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/pv-ctrl", ("Tool", body))

    actor = Actor([
        {"steps": [("click", ("button", "Run"), "")]},
        {"impossible": "blocked by dialog"},
    ])
    eng = _eng(tmp_path, actor)
    try:
        t0 = time.monotonic()
        r = eng.act(f"On {shop.url}/pv-ctrl click Run and tell me the number", f"{shop.url}/pv-ctrl", fallback=False)
        elapsed = time.monotonic() - t0
        assert not r.ok and elapsed < 9, (elapsed, r.status, r.reason)
        assert "covered by a box that says nothing" in actor.seen[1], actor.seen[1]
    finally:
        eng.close()


def test_a_dialog_that_takes_the_place_of_the_blank_layer_is_named(tmp_path, shop, monkeypatch):  # noqa: F811
    """What is said is what lies there at the end of the wait."""
    body = """
    <h1>Tool</h1>
    <button id="go" onclick="document.getElementById('out').textContent='Ready: 5'">Run</button>
    <p id="out">Idle</p>
    <div id="veil" style="position:fixed;inset:0;background:rgba(0,0,0,0.3);z-index:100"></div>
    <script>
      setTimeout(() => {
        const d = document.createElement('div');
        d.setAttribute('role', 'dialog');
        d.setAttribute('aria-modal', 'true');
        d.style.cssText = 'position:fixed;top:40px;left:40px;width:240px;height:100px;background:#fff;z-index:101';
        d.innerHTML = '<p>Confirm location</p><button onclick="document.getElementById(\\'veil\\').remove();this.parentElement.remove()">OK</button>';
        document.body.appendChild(d);
      }, 2200);
    </script>
    """
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/pv-swap", ("Tool", body))

    actor = Actor([
        {"steps": [("click", ("button", "Run"), "")]},
        {"steps": [("click", ("button", "OK"), ""), ("click", ("button", "Run"), "")],
         "expect": "Ready: {answer}", "answer": "5"},
    ])
    eng = _eng(tmp_path, actor)
    try:
        t0 = time.monotonic()
        r = eng.act(f"On {shop.url}/pv-swap click Run and tell me the number", f"{shop.url}/pv-swap", fallback=False)
        elapsed = time.monotonic() - t0
        assert r.ok and r.answer == "5" and elapsed < 12, (elapsed, r.status, r.reason, actor.seen)
        assert "covered by 'Confirm location" in actor.seen[1] and "close that first" in actor.seen[1], actor.seen[1]
    finally:
        eng.close()
