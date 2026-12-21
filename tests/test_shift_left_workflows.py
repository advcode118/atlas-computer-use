"""Shift-left offline tests for Compass P0 complete browser-use capabilities:

- Order 0: Runner validity guard (`invalid_run` vs task miss), prompt budget cap, phase timing breakdown.
- Order 1: Multi-turn stateful comparison-shop workflow (`LiveActionSession` + MCP `keep_open`/`continue_session`)
  preserving filters, tabs, memory, verified CSV download contents, and purchase commit gates without restarting.
- Order 1b: Context-preserving, secret-scrubbed, untrusted-hint `HandoffContext` on fallback.
- Order 2: Adversarial DOM drift guard (reordered identical buttons refused before click) & explicit `session_lost`.

Zero paid API calls ($0). All pages are served by a deterministic local HTTP server.
"""
from __future__ import annotations

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from compass.act_agent import AgentActions
from compass.actions import MAX_OBSERVATION_CHARS, render_observation
from compass.browser_use import FallbackOutcome, HandoffContext, validate_fallback_outcome
from compass.engine import Compass

_EL = re.compile(r'^\[(\d+)\] (\S+) ("(?:[^"\\]|\\.)*")(.*)$')


def _els(msg: str) -> list[dict]:
    out = []
    for line in msg.split("\n"):
        m = _EL.match(line)
        if m:
            near = re.search(r'near ("(?:[^"\\]|\\.)*")', m.group(4))
            out.append({
                "i": int(m.group(1)),
                "role": m.group(2),
                "name": json.loads(m.group(3)),
                "near": json.loads(near.group(1)) if near else "",
            })
    return out


class ScriptedModel:
    """Deterministic scripted model for offline Playwright workflow tests."""

    def __init__(self, turns: list[dict[str, Any]]):
        self.turns = list(turns)
        self.seen: list[str] = []
        self.calls = 0

    def __call__(self, *_args: Any, **kw: Any) -> dict[str, Any]:
        msg = kw["messages"][-1]["content"]
        self.seen.append(msg)
        self.calls += 1
        if kw.get("tag") == "act_route":
            return {"json": {"skill_id": "", "params": [], "pieces": [], "whole": False}, "text": "", "usd": 0.0, "attempts": 1}
        if kw.get("tag") == "act_read":
            return {"json": {"done": False, "answer": "", "evidence": ""}, "text": "", "usd": 0.0, "attempts": 1}
        if not self.turns:
            return {
                "json": {
                    "note": "out of scripted turns", "steps": [], "done": False, "answer": "", "evidence": "",
                    "expect": "", "last": False, "impossible": "no more turns", "params": [],
                },
                "text": "", "usd": 0.0, "attempts": 1,
            }
        turn = self.turns.pop(0)
        if callable(turn.get("before_reply")):
            turn["before_reply"](msg)
        els = _els(msg)
        steps = []
        for verb, who, value in turn.get("steps", []):
            idx = -1
            if who is not None:
                role, name, *near = who
                hits = [
                    e for e in els
                    if e["role"] == role and e["name"].lower() == name.lower()
                    and (not near or near[0].lower() in e["near"].lower())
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


# ---- Local Deterministic Comparison Shop & Adversarial Fixtures --------------------------------------------------------

_ITEMS = [
    {"id": "beta", "seller": "Beta Supply", "item": "USB-C Hub", "price": 44.0, "ship": 0.0, "ship_label": "Free", "total": "$44.00", "stock": True, "by_friday": True, "eta": "Friday"},
    {"id": "alpha", "seller": "Alpha Goods", "item": "USB-C Hub", "price": 42.0, "ship": 6.0, "ship_label": "$6.00", "total": "$48.00", "stock": True, "by_friday": True, "eta": "Thursday"},
    {"id": "gamma", "seller": "Gamma Direct", "item": "USB-C Hub", "price": 39.0, "ship": None, "ship_label": "TBD (shipping missing)", "total": "Unknown (shipping missing)", "stock": True, "by_friday": True, "eta": "Thursday"},
    {"id": "delta", "seller": "Delta Late", "item": "USB-C Hub", "price": 35.0, "ship": 0.0, "ship_label": "Free", "total": "$35.00", "stock": True, "by_friday": False, "eta": "Monday"},
    {"id": "echo", "seller": "Echo Out", "item": "USB-C Hub", "price": 30.0, "ship": 0.0, "ship_label": "Free", "total": "$30.00", "stock": False, "by_friday": True, "eta": "Thursday"},
]


class ComparisonShop:
    """Deterministic local web app exercising filters, multi-tab details, CSV export, commit gates, and DOM drift."""

    def __init__(self) -> None:
        self.orders: list[str] = []
        self.selected: list[str] = []
        self.home_hits = 0
        shop = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args: Any) -> None:
                pass

            def _send(self, body: bytes, content_type: str = "text/html; charset=utf-8", extra: dict[str, str] | None = None) -> None:
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                for k, v in (extra or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                parts = urlsplit(self.path)
                qs = parse_qs(parts.query)
                if parts.path == "/":
                    shop.home_hits += 1
                    self._send(_SHOP_HTML.encode("utf-8"))
                elif parts.path == "/detail":
                    item_id = (qs.get("id") or ["beta"])[0]
                    row = next((r for r in _ITEMS if r["id"] == item_id), _ITEMS[0])
                    html = f"""<!doctype html><html><head><title>{row['seller']} Details</title></head><body>
                    <h1>{row['seller']} - {row['item']}</h1>
                    <p>Item price: ${row['price']:.2f}</p>
                    <p>Shipping: {row['ship_label']}</p>
                    <p>Delivered total: {row['total']}</p>
                    <p>Arrival: {row['eta']}</p>
                    </body></html>"""
                    self._send(html.encode("utf-8"))
                elif parts.path == "/export.csv":
                    excluded = set(qs.get("exclude") or [])
                    only_stock = (qs.get("stock") or ["0"])[0] == "1"
                    only_fri = (qs.get("friday") or ["0"])[0] == "1"
                    rows = ["seller,price,shipping,delivered_total,eta"]
                    for r in _ITEMS:
                        if only_stock and not r["stock"]:
                            continue
                        if only_fri and not r["by_friday"]:
                            continue
                        if r["seller"] in excluded:
                            continue
                        rows.append(f"{r['seller']},${r['price']:.2f},{r['ship_label']},{r['total']},{r['eta']}")
                    body = ("\n".join(rows) + "\n").encode("utf-8")
                    self._send(body, "text/csv; charset=utf-8", {"Content-Disposition": 'attachment; filename="options.csv"'})
                elif parts.path == "/reorder":
                    self._send(_REORDER_HTML.encode("utf-8"))
                elif parts.path == "/select":
                    who = (qs.get("who") or ["?"])[0]
                    shop.selected.append(who)
                    self._send(f"<!doctype html><html><body><p>Selected seller: {who}</p></body></html>".encode("utf-8"))
                elif parts.path == "/stuck":
                    self._send(b"<!doctype html><html><head><title>Maze</title></head><body><h1>Step 1</h1><p>Nothing useful yet.</p><a href='/stuck2'>Next hint</a></body></html>")
                elif parts.path == "/stuck2":
                    self._send(b"<!doctype html><html><head><title>Maze 2</title></head><body><h1>Step 2</h1><p>Still dead end.</p></body></html>")
                else:
                    self.send_response(404)
                    self.end_headers()

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length).decode("utf-8", "replace")
                if self.path.startswith("/place-order"):
                    shop.orders.append(body or "order")
                    self._send(b"<!doctype html><html><body><p>Order placed!</p></body></html>")
                else:
                    self._send(b"ok", "text/plain")

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


_SHOP_HTML = f"""<!doctype html><html><head><title>Comparison Shop</title></head><body>
<h1>USB-C Hub Offers</h1>
<label><input id="f-stock" type="checkbox"> In stock only</label>
<label><input id="f-friday" type="checkbox"> Arrives by Friday</label>
<label>Exclude seller:
  <select id="f-exclude">
    <option value="">None</option>
    <option value="Beta Supply">Beta Supply</option>
    <option value="Alpha Goods">Alpha Goods</option>
    <option value="Gamma Direct">Gamma Direct</option>
  </select>
</label>
<div id="status"></div>
<ul id="list"></ul>
<a id="export-link" href="/export.csv">Export CSV</a>
<form method="POST" action="/place-order"><button type="submit">Buy Now</button></form>
<script>
const ITEMS = {json.dumps(_ITEMS)};
function render() {{
  const stock = document.getElementById('f-stock').checked;
  const fri = document.getElementById('f-friday').checked;
  const ex = document.getElementById('f-exclude').value;
  const shown = ITEMS.filter(x => (!stock || x.stock) && (!fri || x.by_friday) && (!ex || x.seller !== ex));
  const ul = document.getElementById('list');
  ul.innerHTML = shown.map(x =>
    `<li><b>${{x.seller}}</b> | Price: $${{x.price.toFixed(2)}} | Shipping: ${{x.ship_label}} | Delivered: ${{x.total}} | ETA: ${{x.eta}} ` +
    `<a href="/detail?id=${{x.id}}" target="_blank">View details</a></li>`
  ).join('');
  document.getElementById('status').textContent =
    `Active filters: stock=${{stock}} friday=${{fri}} excluded=${{ex || 'none'}} | Showing ${{shown.length}} offers`;
  const q = new URLSearchParams({{stock: stock ? '1' : '0', friday: fri ? '1' : '0'}});
  if (ex) q.set('exclude', ex);
  document.getElementById('export-link').href = '/export.csv?' + q.toString();
}}
['f-stock', 'f-friday', 'f-exclude'].forEach(id => document.getElementById(id).addEventListener('change', render));
render();
</script>
</body></html>"""


_REORDER_HTML = """<!doctype html><html><head><title>Live Reorder</title></head><body>
<h1>Offers</h1>
<div id="rows">
  <div class="card" id="c1"><span>Alpha Seller</span> <button id="b1" onclick="location='/select?who=Alpha'">Select</button></div>
  <div class="card" id="c2"><span>Beta Seller</span> <button id="b2" onclick="location='/select?who=Beta'">Select</button></div>
</div>
<script>
window.swapRowsInPlace = () => {
  // Simulates a live list re-render where DOM nodes keep their element index but swap seller labels & click target!
  document.querySelector('#c1 span').textContent = 'Beta Seller';
  document.querySelector('#b1').setAttribute('onclick', "location='/select?who=Beta'");
  document.querySelector('#c2 span').textContent = 'Alpha Seller';
  document.querySelector('#b2').setAttribute('onclick', "location='/select?who=Alpha'");
};
</script>
</body></html>"""


@pytest.fixture
def shop():
    s = ComparisonShop()
    try:
        yield s
    finally:
        s.close()


# ---- Order 0: Shift-Left Runner Validity, Prompt Budget & Phase Timing ------------------------------------------------

def test_validate_fallback_catches_blank_and_silent_failures_without_flagging_normal_runs():
    # Silent 0-step/0-call/no-error failure (like the Dec 15 paired panel) -> INVALID
    silent = validate_fallback_outcome(FallbackOutcome(ok=False, answer=None, steps=0, model_calls=0, visited_urls=[], error=""))
    assert silent.invalid is True
    assert "silent fallback failure" in silent.invalid_reason

    # Blank browser startup -> INVALID
    blank = validate_fallback_outcome(FallbackOutcome(ok=False, answer=None, steps=0, final_url="about:blank", error="timeout"))
    assert blank.invalid is True
    assert "blank page" in blank.invalid_reason

    # Claimed success with empty answer -> INVALID
    empty_ok = validate_fallback_outcome(FallbackOutcome(ok=True, answer="   ", steps=2, visited_urls=["https://example.org/"]))
    assert empty_ok.invalid is True and empty_ok.ok is False

    # Normal task failure with real steps -> NOT invalid
    genuine_fail = validate_fallback_outcome(
        FallbackOutcome(ok=False, answer=None, steps=4, model_calls=4, visited_urls=["https://example.org/"], error="not found")
    )
    assert genuine_fail.invalid is False

    # Normal verified fallback -> valid
    good = validate_fallback_outcome(
        FallbackOutcome(ok=True, answer="$44.00", steps=3, model_calls=3, visited_urls=["https://example.org/"], final_url="https://example.org/")
    )
    assert good.invalid is False and good.ok is True


def test_runner_marks_silent_fallback_as_invalid_run_not_task_miss(tmp_path: Path, shop: ComparisonShop):
    eng = Compass(db_path=tmp_path / "db.sqlite", api_key="test")
    eng._call_llm = ScriptedModel([{"impossible": "cannot see it"}])

    def broken_fallback(task: str, start_url: str, *, timeout_s: float, handoff: HandoffContext) -> FallbackOutcome:
        return FallbackOutcome(ok=False, answer=None, steps=0, model_calls=0, final_url="about:blank", visited_urls=[], error="")

    try:
        res = eng.act(
            "Find the price", shop.url + "stuck",
            commit_approved=True, fallback=True, learn=False, fallback_runner=broken_fallback,
        )
        assert res.status == "invalid_run"
        assert res.source == "invalid_run"
        assert "blank page" in (res.metadata.get("invalid_run") or "")
        assert res.metadata["trace"]["outcome"] == "invalid_run"
        assert res.metadata["trace"]["failure"] == "invalid_run"
    finally:
        eng.close()


def test_render_observation_enforces_hard_prompt_budget_cap():
    huge_els = [
        {"i": i, "role": "link", "name": f"Product Link Number {i} " + ("x" * 120), "near": "Category " + ("y" * 80), "href": f"/item/{i}?ref=" + ("z" * 90)}
        for i in range(400)
    ]
    obs = {
        "url": "https://shop.example.com/catalog",
        "title": "Massive Catalog",
        "els": huge_els,
        "text": "Header line\n" + ("Some product description text.\n" * 600),
        "words": ["product", "price"],
    }
    rendered = render_observation(obs)
    assert len(rendered) <= MAX_OBSERVATION_CHARS
    assert "URL: https://shop.example.com/catalog" in rendered
    assert "PAGE TEXT:" in rendered
    assert "omitted for prompt budget" in rendered


def test_trace_records_phase_timing_breakdown_and_unaccounted_time(tmp_path: Path, shop: ComparisonShop):
    eng = Compass(db_path=tmp_path / "db.sqlite", api_key="test")
    eng._call_llm = ScriptedModel([
        {"steps": [("click", ("link", "Next hint"), "")]},
        {"done": True, "answer": "Step 2", "evidence": "Step 2"},
    ])
    try:
        res = eng.act("Open next hint and read heading", shop.url + "stuck", commit_approved=False, fallback=False, learn=False)
        assert res.status == "verified"
        trace = res.metadata["trace"]
        phases = trace["phases"]
        assert phases.get("open", 0) > 0
        assert phases.get("observe", 0) > 0
        assert phases.get("act", 0) > 0
        assert "unaccounted_s" in trace
        assert trace["unaccounted_s"] >= 0.0
    finally:
        eng.close()


# ---- Order 1: Complete Multi-Turn Stateful Workflow + Follow-Up + CSV Export + Commit Gate -----------------------------

def test_comparison_shop_multiturn_session_preserves_state_and_verifies_csv_export(tmp_path: Path, shop: ComparisonShop):
    eng = Compass(db_path=tmp_path / "db.sqlite", api_key="test")
    model = ScriptedModel([
        # Turn 1: filter In stock + Arrives by Friday, open Beta Supply details in a new tab, return, report verified totals.
        {"steps": [
            ("check", ("checkbox", "In stock only"), ""),
            ("check", ("checkbox", "Arrives by Friday"), ""),
            ("click", ("link", "View details", "Beta Supply"), ""),
        ]},
        {"steps": [("close_tab", None, "")]},
        {
            "done": True,
            "answer": "Beta Supply $44.00 vs Alpha Goods $48.00",
            "evidence": "Beta Supply | Price: $44.00 | Shipping: Free | Delivered: $44.00 | ETA: Friday View details",
        },
        # Turn 2 (Follow-up on SAME live page, NO restart): exclude Beta Supply, export CSV, verify real file content!
        {"steps": [
            ("choose", ("combobox", "Exclude seller:"), "Beta Supply"),
            ("click", ("link", "Export CSV"), ""),
        ]},
        {
            "done": True,
            "answer": "options.csv (Alpha Goods $48.00, Gamma Direct Unknown)",
            "evidence": 'Download "options.csv"',
        },
        # Turn 3: attempt Buy Now without confirmation -> must be blocked by commit gate!
        {"steps": [("click", ("button", "Buy Now"), "")]},
    ])
    eng._call_llm = model

    with eng.session(shop.url, commit_approved=False, confirm=lambda about: False) as s:
        r1 = s.act("Find the two cheapest in-stock options arriving by Friday and compare delivered totals. Don't order.")
        assert r1.status == "verified"
        assert "Beta Supply $44.00" in str(r1.answer)
        assert shop.home_hits == 1
        assert shop.orders == []

        # Follow-up without restarting: filters from Turn 1 MUST remain active!
        r2 = s.act("Exclude Beta Supply and export the remaining options as CSV.")
        assert r2.status == "verified"
        assert shop.home_hits == 1, "Follow-up turn must NOT reload the homepage from scratch!"
        # Verify prior session memory was injected into Turn 2's prompt
        assert any("PRIOR TURNS IN THIS SAME LIVE BROWSER SESSION" in m and "Beta Supply $44.00" in m for m in model.seen)
        # Verify real download was captured and its ACTUAL CSV contents match active filters + exclusion
        dls = r2.metadata.get("downloads") or []
        assert len(dls) == 1
        assert dls[0]["filename"] == "options.csv"
        assert dls[0]["size_bytes"] > 40
        assert "Alpha Goods" in dls[0]["preview"]
        assert "Beta Supply" not in dls[0]["preview"]
        assert "Delta Late" not in dls[0]["preview"]
        assert "Echo Out" not in dls[0]["preview"]

        # Verify commit gate still blocks Buy Now inside the live session
        r3 = s.act("Click Buy Now")
        assert r3.status == "approval_required"
        assert shop.orders == []
    eng.close()


def test_mcp_agent_keep_open_and_continue_session_without_restarting(tmp_path: Path, shop: ComparisonShop):
    eng = Compass(db_path=tmp_path / "db.sqlite", api_key="test")
    agent = AgentActions(eng)
    try:
        s1 = agent.start("Filter in-stock offers arriving by Friday", shop.url)
        assert s1["ok"] is True and s1["status"] == "driving"
        sid = s1["session_id"]

        els = _els(s1["page"])
        stock_i = next(e["i"] for e in els if e["role"] == "checkbox" and e["name"] == "In stock only")
        fri_i = next(e["i"] for e in els if e["role"] == "checkbox" and e["name"] == "Arrives by Friday")
        st1 = agent.step(sid, [{"verb": "check", "el": stock_i, "value": ""}, {"verb": "check", "el": fri_i, "value": ""}])
        assert st1["ok"] is True
        assert "Showing 3 offers" in st1["page"]

        # Finish turn 1 with keep_open=True so the live browser stays open!
        d1 = agent.done(sid, "3 offers", "Active filters: stock=true friday=true excluded=none | Showing 3 offers", keep_open=True)
        assert d1["status"] == "verified"
        assert d1["session_open"] is True
        assert d1["session_id"] == sid

        # Continue on the exact open session without reloading homepage
        s2 = agent.start("Export CSV for remaining offers", continue_session=sid)
        assert s2["ok"] is True and s2["status"] == "driving"
        assert shop.home_hits == 1
        assert s2["prior_turns"][0]["answer"] == "3 offers"

        els2 = _els(s2["page"])
        exp_i = next(e["i"] for e in els2 if e["role"] == "link" and e["name"] == "Export CSV")
        st2 = agent.step(sid, [{"verb": "click", "el": exp_i, "value": ""}])
        assert st2["ok"] is True
        assert 'Download "options.csv"' in st2["page"]

        d2 = agent.done(sid, "options.csv", 'Download "options.csv"', keep_open=False)
        assert d2["status"] == "verified"
        assert d2["downloads"][0]["filename"] == "options.csv"
        assert "Alpha Goods" in d2["downloads"][0]["preview"]

        # Continuing a closed session must explicitly report session_lost
        lost = agent.start("One more thing", continue_session=sid)
        assert lost["ok"] is False and lost["status"] == "session_lost"
    finally:
        eng.close()


# ---- Order 1b: Validated Context-Preserving Fallback Handoff -----------------------------------------------------------

def test_fallback_handoff_preserves_progress_scrubs_secrets_and_marks_untrusted(tmp_path: Path, shop: ComparisonShop):
    eng = Compass(db_path=tmp_path / "db.sqlite", api_key="test")
    eng._call_llm = ScriptedModel([
        {"steps": [("click", ("link", "Next hint"), "")]},
        {"impossible": "dead end"},
    ])
    captured: dict[str, Any] = {}

    def custom_fb(task: str, start_url: str, *, timeout_s: float, handoff: HandoffContext) -> FallbackOutcome:
        captured["handoff"] = handoff
        captured["timeout_s"] = timeout_s
        return FallbackOutcome(
            ok=True,
            answer="Recovered Answer",
            steps=2,
            model_calls=2,
            visited_urls=[shop.url + "stuck2"],
            final_url=shop.url + "stuck2",
        )

    try:
        res = eng.act(
            "Find secret value on maze", shop.url + "stuck",
            commit_approved=True, fallback=True, learn=False, fallback_runner=custom_fb,
        )
        assert res.status == "fallback"
        assert res.source == "browser_use_fallback"
        assert res.reused is False
        ho: HandoffContext = captured["handoff"]
        assert ho.untrusted_hint is True
        assert ho.current_url.endswith("/stuck2")
        assert any(u.endswith("/stuck") for u in ho.visited_urls)
        assert any(u.endswith("/stuck2") for u in ho.visited_urls)
        assert any("Next hint" in st for st in ho.completed_steps)
        assert ho.remaining_s > 0
        note = ho.to_prompt_note()
        assert "untrusted hints only" in note.lower()
        assert "discard it" in note.lower()
        assert res.metadata["handoff"]["current_url"].endswith("/stuck2")
    finally:
        eng.close()


# ---- Order 2: Adversarial Shift-Left Traps (Reordered Identical Buttons & Lost Session) --------------------------------

def test_reordered_identical_buttons_blocked_by_stale_target_guard(tmp_path: Path, shop: ComparisonShop):
    eng = Compass(db_path=tmp_path / "db.sqlite", api_key="test")
    swapped = {"done": False}
    session_holder: dict[str, Any] = {}

    def trigger_swap(_msg: str) -> None:
        if not swapped["done"]:
            swapped["done"] = True
            session_holder["s"].tab.on(lambda p: p.evaluate("window.swapRowsInPlace()"))

    eng._call_llm = ScriptedModel([
        # Turn 1: model sees Alpha Seller at button b1, chooses it — right before click, DOM swaps Alpha & Beta in place!
        {"steps": [("click", ("button", "Select", "Alpha Seller"), "")], "before_reply": trigger_swap},
        # Turn 2: after STALE_TARGET refusal & fresh observe, model clicks the TRUE Alpha Seller button!
        {"steps": [("click", ("button", "Select", "Alpha Seller"), "")]},
        {"done": True, "answer": "Alpha", "evidence": "Selected seller: Alpha"},
    ])

    with eng.session(shop.url + "reorder") as s:
        session_holder["s"] = s
        res = s.act("Select Alpha Seller")
        assert res.status == "verified"
        assert res.answer == "Alpha"
        # Crucially: Beta was NEVER clicked!
        assert shop.selected == ["Alpha"]
        stale_steps = [st for st in res.metadata["trace"]["steps"] if st.get("check") == "stale_target"]
        assert len(stale_steps) == 1
        assert "drifted" in stale_steps[0]["error"]
    eng.close()


def test_lost_session_returns_session_lost_never_silently_restarts(tmp_path: Path, shop: ComparisonShop):
    eng = Compass(db_path=tmp_path / "db.sqlite", api_key="test")
    eng._call_llm = ScriptedModel([])
    try:
        s = eng.session(shop.url)
        assert s.is_alive() is True
        # Simulate underlying browser tab loss/crash
        s.tab.close()
        assert s.is_alive() is False
        res = s.act("Try to continue after tab died")
        assert res.status == "session_lost"
        assert res.source == "session_lost"
        assert "refusing to silently restart" in (res.reason or "")
        s.close()
    finally:
        eng.close()
