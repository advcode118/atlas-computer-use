"""Tests for structural excerpt retrieval, safe observation compaction, 1-param table replay, and trailing scroll pruning."""
from __future__ import annotations

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from atlas.compass.pageweb import Web
from compass.actions import MORE_CHARS, Tab, acting_params, excerpt, render_observation, task_words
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


def test_task_words_and_excerpt_retrieve_exact_identifiers_and_real_top_header():
    # Header words ("Country", "Capital", "Currency") are intentionally absent from task_words
    # so only _find_header_above (with full more=MORE_CHARS) can retrieve the top header row,
    # and must NOT mistake preceding data row "France | Paris | Euro" for the header.
    words = task_words("Find Germany on this table")
    filler = "\n".join(f"Paragraph {i}: introductory background notes." for i in range(80))
    table = (
        "Country\tCapital\tCurrency\n"
        "France\tParis\tEuro\n"
        "Spain\tMadrid\tEuro\n"
        "Italy\tRome\tEuro\n"
        "Germany\tBerlin\tEuro\n"
    )
    page = filler + "\n\n" + table
    out = excerpt(page, words, most=1000, more=MORE_CHARS)
    assert "Germany Berlin Euro" in out
    assert "Country Capital Currency" in out

    id_words = task_words("What is the default value for --flag-095 and item_095?")
    assert "--flag-095" in id_words
    assert "item_095" in id_words


def test_excerpt_identifier_focus_crossing_line_and_linear_time():
    # 1. Exact identifier focus beats earlier ordinary word "item" on a single long line.
    words = task_words("What is the setting for --item-250?")
    long_line = " ".join(f"--item-{i:03d}=val_{i:03d}" for i in range(1, 301))
    filler = "\n".join(f"Filler line {i} unrelated." for i in range(60))
    out = excerpt(filler + "\n" + long_line, words, most=800, more=900)
    assert "--item-250=val_250" in out

    # 2. Line crossing the `most` boundary keeps facts past the cutoff.
    cross_line = ("Intro text " * 25) + "MARKER_999=42"
    out_cross = excerpt(cross_line + "\nTail line", task_words("Find MARKER_999"), most=120, more=800)
    assert "MARKER_999=42" in out_cross

    # 3. Three-char exact/plural matching avoids anchoring on "feedback".
    fee_words = task_words("What is the fee for Widget?")
    fee_line = ("Feedback " * 80) + "Fee: $19.50 " + ("extra " * 120)
    out_fee = excerpt(filler + "\n" + fee_line, fee_words, most=800, more=900)
    assert "Fee: $19.50" in out_fee

    # 4. Linear O(N) scanning on a 100k-char uninterrupted alphanumeric line.
    blob = "a" * 100_000
    t0 = time.monotonic()
    excerpt(filler + "\n" + blob + "\n--item-250=found", words, most=800, more=900)
    assert time.monotonic() - t0 < 0.5


def test_render_observation_compact_strips_edge_chrome_keeps_body_dups_and_disambiguators():
    nav_links = [f"Section Link {i}" for i in range(40)]
    chrome_text = "\n".join([*nav_links, "Privacy Policy", "Terms of Service", "Cart: 2 items ($42.00)", "Error: banner"])
    # "Privacy Policy" also appears inside main content — positional edge stripping must keep the main-body copy!
    body_text = chrome_text + "\nMain Heading\nProduct Alpha\nPrivacy Policy\nPrice: $19.00\nFooter Terms"
    long_a = "/docs/" + ("segment/" * 12) + "billing-guide"
    long_b = "/docs/" + ("segment/" * 12) + "shipping-guide"
    els = [
        {"i": i, "role": "link", "name": name, "href": f"/sec/{i}", "near": "Header Nav", "chrome": True}
        for i, name in enumerate(nav_links)
    ] + [
        {"i": 40, "role": "button", "name": "Submit Order", "near": "Total $19.00", "chrome": False},
        {"i": 41, "role": "textbox", "name": "Coupon", "value": "", "chrome": False},
        {"i": 42, "role": "button", "name": "Close Modal", "in_dialog": True, "chrome": False},
        {"i": 43, "role": "link", "name": "Jump", "href": "#billing", "chrome": False},
        {"i": 44, "role": "link", "name": "Jump", "href": "#shipping", "chrome": False},
        {"i": 45, "role": "link", "name": "Guide", "href": long_a, "chrome": False},
        {"i": 46, "role": "link", "name": "Guide", "href": long_b, "chrome": False},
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
    assert obs["text"] == raw_before
    assert len(compact) < len(full) * 0.7
    # Main-body copy of "Privacy Policy" survives even though it appeared in chrome_text!
    assert "Privacy Policy" in compact
    assert "Cart: 2 items ($42.00)" in compact
    assert "Error: banner" in compact
    assert "Price: $19.00" in compact
    # Duplicate controls keep their #fragment and long distinguishing URL suffixes!
    assert "href=#billing" in compact and "href=#shipping" in compact
    assert "billing-guide" in compact and "shipping-guide" in compact
    assert '[40] button "Submit Order"' in compact
    assert '[42] button "Close Modal"' in compact


def test_header_role_status_preserved_by_observe_chrome_exclusion():
    html = """<!doctype html><html><body>
    <header><nav><a href="/a">A</a> <a href="/b">B</a></nav><span role="status">Offline</span></header>
    <main><h1>Dashboard</h1><p>Welcome to the service dashboard with details.</p></main>
    </body></html>"""
    srv, url = _serve({"/": html})
    web = Web(url + "/", fresh=True)
    try:
        tab = Tab(web, url + "/")
        tab.words = task_words("What is the service status?")
        obs = tab.observe()
        compact = render_observation(obs, compact=True)
        assert "Offline" in compact
        tab.close()
    finally:
        web.close()
        srv.shutdown()


def test_render_observation_compact_enforces_hard_max_total_budget():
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
        "text": "Welcome\n" + ("Body sentence here.\n" * 100),
        "words": task_words("Search for alpha"),
    }
    compact = render_observation(obs, compact=True, max_total=1500)
    assert len(compact) <= 1500
    assert '[80] textbox "Search query"' in compact
    assert '[81] button "Confirm"' in compact
    assert compact.index("[80]") < compact.index("[81]")


def test_one_param_table_replay_learns_replays_and_preserves_table_identity(tmp_path):
    html = """<!doctype html><html><body>
    <h2>Production</h2>
    <table>
      <thead><tr><th>Setting</th><th>Default</th><th>Unit</th></tr></thead>
      <tbody>
        <tr><td>max_retries</td><td>5</td><td>attempts</td></tr>
        <tr><td>read_timeout</td><td>30</td><td>seconds</td></tr>
      </tbody>
    </table>
    <h2>Staging</h2>
    <table>
      <thead><tr><th>Setting</th><th>Default</th><th>Unit</th></tr></thead>
      <tbody>
        <tr><td>staging_only</td><td>999</td><td>seconds</td></tr>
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

        skills = eng.store.all_action_skills()
        assert len(skills) == 1
        cross = skills[0]["answer"].get("cross")
        assert cross["row"] == "setting" and cross["col_fixed"] == "default"
        assert "production" in cross.get("table", "")
        assert "default" not in acting_params(skills[0])

        # Sibling in the SAME Production table replays deterministically with 0 model calls!
        actor.turns = [{"done": False, "impossible": "should not ask model"}]
        r2 = eng.act("What is the Default for read_timeout?", url + "/", fallback=False)
        assert r2.ok and r2.answer == "30" and "replay" in str(r2.source)
        assert actor.calls == 1

        # Item that exists ONLY in the Staging table must NOT be silently read by the Production table route!
        actor.turns = [{"done": False, "impossible": "staging is another table"}]
        r3 = eng.act("What is the Default for staging_only?", url + "/", fallback=False)
        assert not (r3.ok and "replay" in str(r3.source))
        eng.close()
    finally:
        srv.shutdown()


def test_one_param_table_cross_rejects_coincidental_column_and_duplicate_row_value():
    # Counterexample from Astra: Key | Order Date | ETA, Alpha has identical date in both columns.
    # Asking for "delivery date" must NOT learn "order date" just because "date" overlaps!
    html = """<!doctype html><html><body>
    <table>
      <thead><tr><th>Key</th><th>Order Date</th><th>ETA</th></tr></thead>
      <tbody>
        <tr><td>Alpha</td><td>2026-05-01</td><td>2026-05-01</td></tr>
        <tr><td>Beta</td><td>2026-05-01</td><td>2026-05-09</td></tr>
      </tbody>
    </table>
    <table>
      <thead><tr><th>Item</th><th>Order Date</th><th>Notes</th></tr></thead>
      <tbody>
        <tr><td>Gamma</td><td>2026-06-01</td><td>ok</td></tr>
      </tbody>
    </table>
    </body></html>"""
    srv, url = _serve({"/": html})
    web = Web(url + "/", fresh=True)
    try:
        tab = Tab(web, url + "/")
        # Duplicate value in same row -> rejected!
        assert tab.cross("2026-05-01", {"key": "Alpha"}, "What is the delivery date for Alpha?") is None
        # Single-word overlap ("date" vs "Order Date") -> rejected!
        assert tab.cross("2026-06-01", {"item": "Gamma"}, "What is the delivery date for Gamma?") is None
        # Exact column words ("Order Date") -> accepted!
        hit = tab.cross("2026-06-01", {"item": "Gamma"}, "What is the Order Date for Gamma?")
        assert hit is not None and hit["col_fixed"] == "order date"
        tab.close()
    finally:
        web.close()
        srv.shutdown()


def test_trailing_scroll_pruned_only_when_dom_text_and_table_visibility_unchanged(tmp_path):
    static_html = (
        "<!doctype html><html><body><h1>Static Manual</h1>"
        + "".join(f"<p>Line {i}: details about item_{i:02d}.</p>" for i in range(60))
        + "<p>Answer code: ZQ-991</p></body></html>"
    )
    opacity_switch_html = """<!doctype html><html><body style="height:2600px">
    <h1>Opacity Switch</h1>
    <table id="t1" style="opacity:1"><thead><tr><th>Key</th><th>Val</th></tr></thead><tbody><tr><td>Alpha</td><td>10</td></tr></tbody></table>
    <table id="t2" style="opacity:0"><thead><tr><th>Key</th><th>Val</th></tr></thead><tbody><tr><td>Alpha</td><td>20</td></tr></tbody></table>
    <script>
      window.addEventListener('scroll', () => {
        if (window.scrollY > 50) {
          document.getElementById('t1').style.opacity = '0';
          document.getElementById('t2').style.opacity = '1';
        }
      });
    </script></body></html>"""
    srv, url = _serve({"/static": static_html, "/opacity": opacity_switch_html})
    try:
        actor1 = Actor([
            {"steps": [("scroll", None, "down")]},
            {"done": True, "answer": "ZQ-991", "evidence": "Answer code: ZQ-991", "params": {}},
        ])
        eng1 = _eng(tmp_path / "static", actor1)
        r1 = eng1.act("What is the answer code?", url + "/static", fallback=False)
        assert r1.ok and r1.answer == "ZQ-991" and r1.learned
        assert eng1.store.all_action_skills()[0]["steps"] == []
        eng1.close()

        # CSS opacity switch keeps innerText identical, so ONLY table_vis_sig catches it and preserves the scroll!
        actor2 = Actor([
            {"steps": [("scroll", None, "down")]},
            {"done": True, "answer": "20", "evidence": "Alpha 20", "params": {"key": "Alpha"}},
        ])
        eng2 = _eng(tmp_path / "opacity", actor2)
        r2 = eng2.act("What is the Val for Alpha?", url + "/opacity", fallback=False)
        assert r2.ok and r2.answer == "20" and r2.learned
        s2 = eng2.store.all_action_skills()[0]
        assert len(s2["steps"]) == 1 and s2["steps"][0]["verb"] == "scroll"
        eng2.close()
    finally:
        srv.shutdown()
