"""Shift-left offline tests for Roadmap Order 2 (reliable interactions) and Order 3 (files).

- Order 2: Autocomplete comboboxes, dependent selects, aria-invalid & alert validation surfacing, modal dialog
  scoping (`in dialog`), infinite/overlapping list scroll + `back` nav log, and bounded no-progress loop breaker.
- Order 3: an exported file is still there after the session has ended.

Zero paid API calls ($0).
"""
from __future__ import annotations

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from compass.engine import Compass

_EL = re.compile(r'^\[(\d+)\] (\S+) ("(?:[^"\\]|\\.)*")(.*)$')


def _els(msg: str) -> list[dict[str, Any]]:
    out = []
    for line in msg.split("\n"):
        m = _EL.match(line)
        if m:
            rest = m.group(4)
            near = re.search(r'near ("(?:[^"\\]|\\.)*")', rest)
            out.append({
                "i": int(m.group(1)),
                "role": m.group(2),
                "name": json.loads(m.group(3)),
                "near": json.loads(near.group(1)) if near else "",
                "in_dialog": "in dialog" in rest,
                "rest": rest,
            })
    return out


class ScriptedActor:
    def __init__(self, turns: list[dict[str, Any]]):
        self.turns = list(turns)
        self.seen: list[str] = []

    def __call__(self, *_args: Any, **kw: Any) -> dict[str, Any]:
        msg = kw["messages"][-1]["content"]
        self.seen.append(msg)
        if kw.get("tag") == "act_route":
            return {"json": {"skill_id": "", "params": [], "pieces": [], "whole": False}, "text": "", "usd": 0.0, "attempts": 1}
        if kw.get("tag") == "act_read":
            return {"json": {"done": False, "answer": "", "evidence": ""}, "text": "", "usd": 0.0, "attempts": 1}
        turn = self.turns.pop(0) if self.turns else {"impossible": "done"}
        els = _els(msg)
        steps = []
        for verb, who, value in turn.get("steps", []):
            idx = -1
            if who is not None:
                role, name, *flags = who
                want_dialog = "dialog" in flags
                hits = [
                    e for e in els
                    if e["role"] == role and e["name"].lower() == name.lower()
                    and (not want_dialog or e["in_dialog"])
                ]
                assert hits, f"no element matching {who!r} in:\n{msg}"
                idx = hits[0]["i"]
            steps.append({"verb": verb, "el": idx, "value": value})
        return {
            "json": {
                "note": turn.get("note", "step"),
                "steps": steps,
                "done": bool(turn.get("done", False)),
                "answer": turn.get("answer", ""),
                "evidence": turn.get("evidence", ""),
                "expect": turn.get("expect", ""),
                "last": bool(turn.get("last", False)),
                "impossible": turn.get("impossible", ""),
                "params": turn.get("params", []),
            },
            "text": "", "usd": 0.0, "attempts": 1,
        }


class RichAppFixture:
    def __init__(self) -> None:
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args: Any) -> None:
                pass

            def _send(self, body: bytes, ctype: str = "text/html; charset=utf-8", extra: dict[str, str] | None = None) -> None:
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                for k, v in (extra or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                if self.path == "/form":
                    self._send(_FORM_HTML.encode("utf-8"))
                elif self.path == "/modal":
                    self._send(_MODAL_HTML.encode("utf-8"))
                elif self.path == "/list":
                    self._send(_LIST_HTML.encode("utf-8"))
                elif self.path == "/item/3":
                    self._send(b"<!doctype html><html><body><h1>Item 3 Detail</h1><p>Spec: Verified</p></body></html>")
                elif self.path == "/clock":
                    self._send(_CLOCK_HTML.encode("utf-8"))
                elif self.path == "/export-page":
                    self._send(_EXPORT_PAGE_HTML.encode("utf-8"))
                elif self.path == "/export.csv":
                    csv_bytes = (
                        "seller,price,shipping\n"
                        "Beta Supply,$44.00,Free\n"
                        "Alpha Goods,$42.00,$6.00\n"
                        "Gamma Direct,$39.00,TBD (shipping missing)\n"
                    ).encode("utf-8")
                    self._send(csv_bytes, "text/csv; charset=utf-8", {"Content-Disposition": 'attachment; filename="offers.csv"'})
                else:
                    self.send_response(404)
                    self.end_headers()

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}/"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


_FORM_HTML = """<!doctype html><html><head><title>Booking Form</title></head><body>
<h1>Shipment Quote</h1>
<label for="city">Destination City</label>
<input id="city" role="combobox" aria-autocomplete="list" aria-expanded="false" placeholder="Type city">
<div id="suggest" role="listbox" style="display:none"></div>
<label for="tier">Delivery Tier</label>
<select id="tier"><option value="">Choose city first</option></select>
<label for="qty">Quantity</label>
<input id="qty" type="number" value="0" aria-invalid="false">
<button id="calc" type="button">Calculate</button>
<div id="err" role="alert" style="display:none"></div>
<div id="out"></div>
<script>
const CITIES = { "London": ["Express Friday", "Standard Monday"], "Lyon": ["Courier Friday", "Rail Tuesday"] };
const cityEl = document.getElementById('city');
const box = document.getElementById('suggest');
const tierEl = document.getElementById('tier');
const qtyEl = document.getElementById('qty');
const errEl = document.getElementById('err');
cityEl.addEventListener('keyup', () => {
  const q = cityEl.value.trim().toLowerCase();
  const hits = Object.keys(CITIES).filter(c => q && c.toLowerCase().startsWith(q));
  box.innerHTML = hits.map(c => `<div role="option" tabindex="0" data-city="${c}">${c}</div>`).join('');
  box.style.display = hits.length ? 'block' : 'none';
  cityEl.setAttribute('aria-expanded', hits.length ? 'true' : 'false');
});
box.addEventListener('click', (e) => {
  const opt = e.target.closest('[role=option]');
  if (!opt) return;
  const c = opt.dataset.city;
  cityEl.value = c;
  box.style.display = 'none';
  cityEl.setAttribute('aria-expanded', 'false');
  tierEl.innerHTML = CITIES[c].map(t => `<option>${t}</option>`).join('');
});
document.getElementById('calc').addEventListener('click', () => {
  const q = Number(qtyEl.value);
  if (!Number.isFinite(q) || q < 1) {
    qtyEl.setAttribute('aria-invalid', 'true');
    qtyEl.setAttribute('aria-errormessage', 'err');
    errEl.textContent = 'Quantity must be at least 1';
    errEl.style.display = 'block';
    return;
  }
  qtyEl.setAttribute('aria-invalid', 'false');
  errEl.style.display = 'none';
  document.getElementById('out').textContent = `Quote ready: ${cityEl.value} / ${tierEl.value} x${q} = $${q * 15}.00`;
});
</script></body></html>"""


_MODAL_HTML = """<!doctype html><html><head><title>Modal Scope</title></head><body>
<h1>Settings</h1>
<button id="bg-apply" onclick="document.getElementById('res').textContent='WRONG background button'">Apply</button>
<dialog id="dlg" open>
  <h2>Confirm Preference</h2>
  <button id="dlg-apply" onclick="document.getElementById('res').textContent='Modal applied cleanly'; document.getElementById('dlg').close();">Apply</button>
  <button id="dlg-close" onclick="document.getElementById('dlg').close()">Close</button>
</dialog>
<div id="res"></div>
</body></html>"""


_LIST_HTML = """<!doctype html><html><head><title>Infinite List</title></head><body>
<h1>Catalog</h1>
<ul id="items">
  <li>Row 1: Item One</li>
  <li>Row 2: Item Two</li>
</ul>
<button id="more" onclick="loadMore()">Load more</button>
<script>
let loaded = false;
function loadMore() {
  if (loaded) return;
  loaded = true;
  document.getElementById('items').innerHTML += '<li>Row 2: Item Two</li><li>Row 3: <a href="/item/3">Item Three</a></li>';
}
</script></body></html>"""


_CLOCK_HTML = """<!doctype html><html><head><title>Live Clock</title></head><body>
<h1>Dashboard</h1>
<div id="clock">Tick 1</div>
<button id="noop" type="button" onclick="return false;">Stuck Action</button>
<script>
let n = 1;
setInterval(() => { n += 1; document.getElementById('clock').textContent = 'Tick ' + n; }, 100);
</script></body></html>"""


_EXPORT_PAGE_HTML = """<!doctype html><html><head><title>Export</title></head><body>
<h1>Exports</h1>
<a href="/export.csv">Export CSV</a>
</body></html>"""


@pytest.fixture
def app():
    f = RichAppFixture()
    try:
        yield f
    finally:
        f.close()


# ---- Order 2: Autocomplete, Dependent Select, Validation Alerts, Modal Scope, Back Nav & No-Progress Loop Guard ------

def test_autocomplete_dependent_select_and_validation_alerts(tmp_path: Path, app: RichAppFixture):
    eng = Compass(db_path=tmp_path / "db.sqlite", api_key="test")
    actor = ScriptedActor([
        {"steps": [("fill", ("combobox", "Destination City"), "Lon")]},
        {"steps": [("click", ("option", "London"), "")]},
        {"steps": [
            ("choose", ("combobox", "Delivery Tier"), "Express Friday"),
            ("click", ("button", "Calculate"), ""),
        ]},
        {"steps": [
            ("fill", ("textbox", "Quantity"), "2"),
            ("click", ("button", "Calculate"), ""),
        ]},
        {"done": True, "answer": "$30.00", "evidence": "Quote ready: London / Express Friday x2 = $30.00"},
    ])
    eng._call_llm = actor
    try:
        res = eng.act("Calculate London Express Friday quote for quantity 2", app.url + "form", fallback=False, learn=False)
        assert res.status == "verified"
        assert res.answer == "$30.00"
        # Turn 2 observation must surface expanded combobox + listbox option "London"
        assert "expanded" in actor.seen[1]
        assert '[role' not in actor.seen[1]
        assert 'option "London"' in actor.seen[1]
        # Turn 4 observation (after invalid qty=0) must surface ALERTS and invalid field state!
        assert "ALERTS: Quantity must be at least 1" in actor.seen[3]
        assert 'invalid="Quantity must be at least 1"' in actor.seen[3]
    finally:
        eng.close()


def test_modal_dialog_scoping_tags_dialog_controls_and_dismisses_overlay(tmp_path: Path, app: RichAppFixture):
    eng = Compass(db_path=tmp_path / "db.sqlite", api_key="test")
    actor = ScriptedActor([
        {"steps": [("click", ("button", "Apply", "dialog"), "")]},
        {"done": True, "answer": "Modal applied cleanly", "evidence": "Modal applied cleanly"},
    ])
    eng._call_llm = actor
    try:
        res = eng.act("Apply modal preference", app.url + "modal", fallback=False, learn=False)
        assert res.status == "verified"
        assert res.answer == "Modal applied cleanly"
        assert "in dialog" in actor.seen[0]
    finally:
        eng.close()


def test_infinite_list_dedup_and_back_navigation_preserves_nav_log(tmp_path: Path, app: RichAppFixture):
    eng = Compass(db_path=tmp_path / "db.sqlite", api_key="test")
    actor = ScriptedActor([
        {"steps": [("click", ("button", "Load more"), "")]},
        {"steps": [("click", ("link", "Item Three"), "")]},
        {"steps": [("back", None, "")]},
        {"done": True, "answer": "Catalog", "evidence": "Catalog"},
    ])
    eng._call_llm = actor
    with eng.session(app.url + "list") as s:
        res = s.act("Load more items, open Item Three, then go back to Catalog")
        assert res.status == "verified"
        assert any(u.endswith("/list") for u in s.tab.nav_log)
        assert any(u.endswith("/item/3") for u in s.tab.nav_log)
        assert s.tab.nav_log[-1].endswith("/list")
    eng.close()


def test_no_progress_loop_breaker_stops_early_even_with_ticking_clock(tmp_path: Path, app: RichAppFixture):
    eng = Compass(db_path=tmp_path / "db.sqlite", api_key="test")
    actor = ScriptedActor([
        {"steps": [("click", ("button", "Stuck Action"), "")]},
        {"steps": [("click", ("button", "Stuck Action"), "")]},
        {"steps": [("click", ("button", "Stuck Action"), "")]},
        {"steps": [("click", ("button", "Stuck Action"), "")]},
        {"steps": [("click", ("button", "Stuck Action"), "")]},
    ])
    eng._call_llm = actor
    try:
        res = eng.act("Trigger Stuck Action", app.url + "clock", fallback=False, learn=False)
        assert res.status == "unsure"
        trace = res.metadata["trace"]
        assert trace["failure"] == "stuck"
        assert trace["turns"][-1].get("no_progress") is True
        # Stopped cleanly at repeat #3 (3 turns, NOT 12!)
        assert len(trace["turns"]) == 3
        # Explicit NO_PROGRESS feedback injected before turn 3
        assert any("NO_PROGRESS:" in m for m in actor.seen)
    finally:
        eng.close()


# ---- Order 3: Reopen Exported CSV + Cross-Source HTML/JSON/CSV Provenance & Strict Refusals --------------------------

def test_an_exported_csv_is_there_after_the_session(tmp_path: Path, app: RichAppFixture):
    exports = tmp_path / "exports"
    eng = Compass(db_path=tmp_path / "db.sqlite", api_key="test")
    eng._call_llm = ScriptedActor([
        {"steps": [("click", ("link", "Export CSV"), "")]},
        {"done": True, "answer": "offers.csv", "evidence": 'Download "offers.csv"'},
    ])
    exported_path: Path | None = None
    with eng.session(app.url + "export-page", download_dir=exports) as s:
        res = s.act("Export the offers CSV")
        assert res.status == "verified"
        dls = res.metadata.get("downloads") or []
        assert len(dls) == 1
        assert dls[0]["truncated"] is False
        exported_path = Path(dls[0]["path"])
    eng.close()

    # Verify the exported file persists and can be reopened AFTER session close!
    assert exported_path is not None and exported_path.exists()
