"""A saved row and fixed column of a table, read again for another row."""
from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from atlas.compass.pageweb import Web
from compass.actions import Tab, acting_params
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
