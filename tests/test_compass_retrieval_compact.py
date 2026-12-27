"""Tests for structural excerpt retrieval, safe observation compaction, 1-param table replay, and trailing scroll pruning."""
from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from compass.actions import Tab, acting_params, excerpt, render_observation, task_words
from tests.test_compass_actions import Actor, _eng

pytestmark = pytest.mark.filterwarnings("ignore")


def _serve(html_map: dict[str, str]):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            body = html_map.get(self.path, html_map.get("/", "")).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_port}"


def test_task_words_and_excerpt_retrieve_exact_identifiers_and_headers():
    words = task_words("What is the default value for --flag-095 and item_095?")
    assert "--flag-095" in words
    assert "item_095" in words

    filler = "\n".join(f"Section {i}: generic item description without the target." for i in range(180))
    table = (
        "Name\tFlag\tDefault\tStatus\n"
        + "\n".join(f"item_{i:03d}\t--flag-{i:03d}\tval_{i:03d}\tActive" for i in range(120))
    )
    page = filler + "\n\n" + table
    out = excerpt(page, words, most=2000, more=1500)
    assert "item_095" in out
    assert "val_095" in out
    assert "Name Flag Default Status" in out


def test_excerpt_three_char_word_exact_and_long_line_focus():
    words = task_words("What is the fee for Widget?")
    assert "fee" in words
    # Prefix "feedback" must not outrank or anchor ahead of the real "fee" fact on an over-budget line.
    long_line = ("Feedback " * 80) + "Fee: $19.50 " + ("extra " * 120)
    filler = "\n".join(f"Unrelated filler line {i} about feedback policy." for i in range(120))
    page = filler + "\n" + long_line
    out = excerpt(page, words, most=1000, more=900)
    assert "Fee: $19.50" in out


def test_render_observation_compact_strips_chrome_keeps_facts_and_preserves_raw_obs():
    nav_links = [f"Section Link {i}" for i in range(40)]
    chrome_text = "\n".join([*nav_links, "Privacy Policy", "Terms of Service", "Cart: 2 items ($42.00)", "Error: banner"])
    body_text = chrome_text + "\nMain Heading\nProduct Alpha\nPrice: $19.00\n"
    els = [
        {"i": i, "role": "link", "name": name, "href": f"/sec/{i}", "near": "Header Nav", "chrome": True}
        for i, name in enumerate(nav_links)
    ] + [
        {"i": 40, "role": "button", "name": "Submit Order", "near": "Total $19.00", "chrome": False},
        {"i": 41, "role": "textbox", "name": "Coupon", "value": "", "chrome": False},
        {"i": 42, "role": "button", "name": "Close Modal", "in_dialog": True, "chrome": False},
    ]
    obs = {
        "url": "https://example.com/shop",
        "title": "Shop",
        "els": els,
        "text": body_text,
        "chrome_text": chrome_text,
        "words": task_words("What is the price of Product Alpha?"),
    }
    raw_before = obs["text"]
    full = render_observation(obs, compact=False)
    compact = render_observation(obs, compact=True)
    # Raw obs must never be mutated.
    assert obs["text"] == raw_before
    # Compact drops boilerplate chrome & redundant href/near, shrinking significantly.
    assert len(compact) < len(full) * 0.6
    assert "Privacy Policy" not in compact
    # Status/price chrome lines and main body facts are preserved.
    assert "Cart: 2 items ($42.00)" in compact
    assert "Error: banner" in compact
    assert "Price: $19.00" in compact
    # Dialog and main controls keep exact element numbers.
    assert '[40] button "Submit Order"' in compact
    assert '[41] textbox "Coupon"' in compact
    assert '[42] button "Close Modal"' in compact


def test_render_observation_compact_prioritizes_main_and_dialog_controls_under_tight_budget():
    els = [
        {"i": i, "role": "link", "name": f"Nav Item {i}", "href": f"/nav/{i}", "chrome": True}
        for i in range(80)
    ] + [
        {"i": 80, "role": "textbox", "name": "Search query", "chrome": False},
        {"i": 81, "role": "button", "name": "Confirm", "in_dialog": True, "chrome": False},
    ]
    obs = {
        "url": "https://example.com/",
        "title": "Docs",
        "els": els,
        "text": "Welcome\nSearch below.",
        "words": task_words("Search for alpha"),
    }
    compact = render_observation(obs, compact=True, max_total=3200)
    assert '[80] textbox "Search query"' in compact
    assert '[81] button "Confirm"' in compact
    # Kept elements remain in original ascending [i] order.
    assert compact.index("[80]") < compact.index("[81]")


def test_one_param_table_replay_learns_and_replays_without_llm_calls(tmp_path):
    html = """<!doctype html><html><body>
    <h1>Configuration Reference</h1>
    <table>
      <thead><tr><th>Setting</th><th>Default</th><th>Unit</th></tr></thead>
      <tbody>
        <tr><td>max_retries</td><td>5</td><td>attempts</td></tr>
        <tr><td>read_timeout</td><td>30</td><td>seconds</td></tr>
        <tr><td>batch_size</td><td>256</td><td>rows</td></tr>
      </tbody>
    </table>
    </body></html>"""
    srv, url = _serve({"/": html})
    try:
        actor = Actor([
            {"done": True, "answer": "5", "evidence": "max_retries 5 attempts", "params": {"setting": "max_retries"}},
        ])
        eng = _eng(tmp_path, actor)
        r1 = eng.act("What is the Default for max_retries?", url + "/", fallback=False)
        assert r1.ok and r1.answer == "5" and r1.learned
        assert actor.calls == 1

        # Verify acting_params does not treat col_fixed as a parameter name.
        skills = eng.store.all_action_skills()
        assert len(skills) == 1
        cross = skills[0]["answer"].get("cross")
        assert cross == {"row": "setting", "col_fixed": "default"}, cross
        assert "default" not in acting_params(skills[0])

        # Sibling row replays deterministically with 0 model calls!
        actor.turns = [{"done": False, "impossible": "should not ask model"}]
        r2 = eng.act("What is the Default for read_timeout?", url + "/", fallback=False)
        assert r2.ok and r2.answer == "30" and "replay" in str(r2.source)
        assert actor.calls == 1

        r3 = eng.act("What is the Default for batch_size?", url + "/", fallback=False)
        assert r3.ok and r3.answer == "256" and "replay" in str(r3.source)
        assert actor.calls == 1
        eng.close()
    finally:
        srv.shutdown()


def test_one_param_table_cross_rejects_ambiguous_multi_table_disagreement():
    from atlas.compass.pageweb import Web

    html = """<!doctype html><html><body>
    <table><thead><tr><th>Key</th><th>Default</th></tr></thead><tbody><tr><td>alpha</td><td>10</td></tr></tbody></table>
    <table><thead><tr><th>Key</th><th>Default</th></tr></thead><tbody><tr><td>alpha</td><td>20</td></tr></tbody></table>
    </body></html>"""
    srv, url = _serve({"/": html})
    web = Web(url + "/", fresh=True)
    try:
        tab = Tab(web, url + "/")
        assert tab.cross("10", {"key": "alpha"}, "What is the Default for alpha?") is None
        assert tab.read_cross("alpha", "default") is None
        tab.close()
    finally:
        web.close()
        srv.shutdown()


def test_trailing_scroll_pruned_only_when_dom_text_unchanged(tmp_path):
    static_html = (
        "<!doctype html><html><body><h1>Static Manual</h1>"
        + "".join(f"<p>Line {i}: details about item_{i:02d}.</p>" for i in range(60))
        + "<p>Answer code: ZQ-991</p></body></html>"
    )
    lazy_html = """<!doctype html><html><body style="height:2600px">
    <h1>Lazy Page</h1><p>Top text only.</p><p id="lazy"></p>
    <script>
      window.addEventListener('scroll', () => {
        if (window.scrollY > 50) document.getElementById('lazy').textContent = 'Loaded code: LZ-777';
      });
    </script></body></html>"""
    srv, url = _serve({"/static": static_html, "/lazy": lazy_html})
    try:
        # 1. Static page: trailing viewport scroll does not change DOM text -> pruned from learned skill.
        actor1 = Actor([
            {"steps": [("scroll", None, "down")]},
            {"done": True, "answer": "ZQ-991", "evidence": "Answer code: ZQ-991", "params": {}},
        ])
        eng1 = _eng(tmp_path / "static", actor1)
        r1 = eng1.act("What is the answer code?", url + "/static", fallback=False)
        assert r1.ok and r1.answer == "ZQ-991" and r1.learned
        s1 = eng1.store.all_action_skills()[0]
        assert s1["steps"] == [], f"expected trailing no-op scroll pruned, got {s1['steps']}"
        eng1.close()

        # 2. Lazy-load page: scroll causes new DOM text -> scroll MUST be kept!
        actor2 = Actor([
            {"steps": [("scroll", None, "down")]},
            {"done": True, "answer": "LZ-777", "evidence": "Loaded code: LZ-777", "params": {}},
        ])
        eng2 = _eng(tmp_path / "lazy", actor2)
        r2 = eng2.act("What is the loaded code?", url + "/lazy", fallback=False)
        assert r2.ok and r2.answer == "LZ-777" and r2.learned
        s2 = eng2.store.all_action_skills()[0]
        assert len(s2["steps"]) == 1 and s2["steps"][0]["verb"] == "scroll"
        eng2.close()
    finally:
        srv.shutdown()
