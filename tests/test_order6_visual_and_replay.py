"""Order 6 offline tests: lease-verified canvas/visual interaction and cold-vs-warm replay discipline."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from compass import (
    Compass,
    CompassResult,
    VisualError,
    capture_visual_crop,
    click_at_with_lease,
    compare_cold_warm,
)
from compass.actions import Tab, render_observation
from atlas.compass.pageweb import Web


def _start_server(routes: dict[str, Any]):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            path = self.path.split("?", 1)[0]
            spec = routes.get(self.path) or routes.get(path)
            if callable(spec):
                spec = spec(self.path)
            if spec is None:
                self.send_response(404)
                self.end_headers()
                return
            code, ctype, body = spec
            raw = body.encode("utf-8") if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *_args):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_port}"


CANVAS_HTML = """<!doctype html>
<html>
<head><meta charset="utf-8"><title>Canvas Control Lab</title></head>
<body style="margin:0;padding:24px;font-family:sans-serif;">
  <div id="spacer" style="height:0px;"></div>
  <h1>Canvas Control Lab</h1>
  <canvas id="pad" aria-label="Control Pad" width="320" height="120"
          style="display:block;border:1px solid #333;"></canvas>
  <p id="status">Selection: none</p>
  <p id="clicks">Clicks: 0</p>
  <script>
    const cv = document.getElementById('pad');
    const ctx = cv.getContext('2d');
    let selected = 'none';
    let clicks = 0;
    function draw() {
      ctx.fillStyle = '#f2f2f2';
      ctx.fillRect(0, 0, 320, 120);
      // Button 1: x=20..130, y=20..90
      ctx.fillStyle = selected === 'Alpha' ? '#16a34a' : '#2563eb';
      ctx.fillRect(20, 20, 110, 70);
      ctx.fillStyle = '#fff';
      ctx.font = '18px sans-serif';
      ctx.fillText('Alpha', 48, 60);
      // Button 2: x=150..260, y=20..90
      ctx.fillStyle = selected === 'Beta' ? '#16a34a' : '#7c3aed';
      ctx.fillRect(150, 20, 110, 70);
      ctx.fillStyle = '#fff';
      ctx.fillText('Beta', 185, 60);
      // Dead zone: x=275..315, y=20..90 (does nothing)
    }
    draw();
    cv.addEventListener('click', (ev) => {
      const r = cv.getBoundingClientRect();
      const x = ev.clientX - r.left;
      const y = ev.clientY - r.top;
      if (x >= 20 && x <= 130 && y >= 20 && y <= 90) {
        selected = 'Alpha';
        clicks++;
        draw();
        document.getElementById('status').textContent = 'Selection: Alpha (confirmed)';
        document.getElementById('clicks').textContent = 'Clicks: ' + clicks;
      } else if (x >= 150 && x <= 260 && y >= 20 && y <= 90) {
        selected = 'Beta';
        clicks++;
        draw();
        document.getElementById('status').textContent = 'Selection: Beta (confirmed)';
        document.getElementById('clicks').textContent = 'Clicks: ' + clicks;
      }
    });
  </script>
</body>
</html>"""


def test_canvas_visual_crop_click_at_and_no_blind_replay(tmp_path):
    """Canvas controls expose VISUAL REGIONS, send bounded multimodal crops when enable_vision=True,
    verify post-click state change, and refuse saving blind coordinate replays."""
    srv, base = _start_server({"/canvas": (200, "text/html; charset=utf-8", CANVAS_HTML)})
    seen_multimodal: list[bool] = []
    seen_prompt_text: list[str] = []

    def scripted_complete(*, messages, **_kw):
        content = messages[-1]["content"]
        if isinstance(content, list):
            seen_multimodal.append(True)
            txt = next((p["text"] for p in content if p.get("type") == "input_text"), "")
            imgs = [p["image_url"] for p in content if p.get("type") == "input_image"]
            assert imgs and imgs[0].startswith("data:image/png;base64,")
        else:
            seen_multimodal.append(False)
            txt = str(content)
        seen_prompt_text.append(txt)
        if "Selection: Beta (confirmed)" in txt:
            payload = {
                "note": "canvas selection verified",
                "steps": [],
                "done": True,
                "answer": "Beta (confirmed)",
                "evidence": "Selection: Beta (confirmed)",
                "expect": "",
                "last": False,
                "impossible": "",
                "params": [],
            }
            return {"text": json.dumps(payload), "json": payload, "usd": 0.0, "attempts": 1}
        # Parse canvas rect from VISUAL REGIONS header and click center of Beta button (+205, +55 inside canvas)
        assert "VISUAL REGIONS" in txt
        import re
        m = re.search(r"rect=\((\d+),(\d+),(\d+)x(\d+)\)", txt)
        assert m, f"expected rect in prompt: {txt}"
        cx, cy = int(m.group(1)) + 205, int(m.group(2)) + 55
        payload = {
            "note": "click Beta on canvas",
            "steps": [{"verb": "click_at", "el": -1, "value": f"{cx},{cy}"}],
            "done": False,
            "answer": "",
            "evidence": "",
            "expect": "",
            "last": False,
            "impossible": "",
            "params": [],
        }
        return {"text": json.dumps(payload), "json": payload, "usd": 0.0, "attempts": 1}

    eng = Compass(db_path=tmp_path / "compass.db", complete=scripted_complete, headless=True)
    try:
        res = eng.act(
            "Select Beta on the canvas control pad and report the selection",
            f"{base}/canvas",
            fallback=False,
            learn=True,
            enable_vision=True,
        )
        assert res.status == "verified", res
        assert res.answer == "Beta (confirmed)"
        assert any(seen_multimodal), "enable_vision=True should attach cropped PNG when visual region exists"
        assert res.learned is False, "raw coordinate clicks must NOT be saved as blind replay skills"
        assert eng.store.action_skills_for_site(f"127.0.0.1:{srv.server_port}") == []
        turns = (res.metadata.get("trace") or {}).get("turns") or []
        assert any("vision_crop" in t for t in turns)
    finally:
        eng.close()
        srv.shutdown()


def test_visual_lease_rejects_layout_shift_out_of_bounds_and_unverified_click():
    """Shift-left visual safety: layout shift aborts BEFORE clicking, out-of-bounds aborts BEFORE clicking,
    and clicking a dead zone with no DOM or pixel change raises unverified_click."""
    srv, base = _start_server({"/canvas": (200, "text/html; charset=utf-8", CANVAS_HTML)})
    web = Web(f"{base}/canvas", commit_approved=False, fresh=True)
    tab = Tab(web, f"{base}/canvas")
    try:
        obs = tab.observe()
        assert len(obs.get("visuals") or []) == 1
        assert "VISUAL REGIONS" in render_observation(obs)
        crop = capture_visual_crop(tab, selector=obs["visuals"][0]["selector"], label="Control Pad")
        assert len(crop.png_bytes) > 100
        assert crop.data_url.startswith("data:image/png;base64,")
        lease = crop.lease
        rx, ry, _, _ = lease.region_rect

        # 1. Out of bounds aborts before click
        with pytest.raises(VisualError) as exc_oob:
            click_at_with_lease(tab, rx + 500, ry + 50, lease=lease)
        assert exc_oob.value.code == "out_of_bounds"
        assert "Clicks: 0" in tab.state()[1]

        # 2. Dead zone inside canvas produces neither DOM nor pixel change -> unverified_click
        with pytest.raises(VisualError) as exc_noop:
            click_at_with_lease(tab, rx + 295, ry + 55, lease=lease)
        assert exc_noop.value.code == "unverified_click"
        assert "Clicks: 0" in tab.state()[1]

        # 3. Layout shift between observe and click -> layout_shifted BEFORE touching mouse
        tab.on(lambda p: p.evaluate("() => { document.getElementById('spacer').style.height = '48px'; }"))
        with pytest.raises(VisualError) as exc_shift:
            click_at_with_lease(tab, rx + 70, ry + 55, lease=lease)
        assert exc_shift.value.code == "layout_shifted"
        assert "Clicks: 0" in tab.state()[1]

        # 4. Re-capture fresh lease after shift -> valid click on Alpha succeeds and verifies dom+pixels change
        fresh_crop = capture_visual_crop(tab, selector=obs["visuals"][0]["selector"], label="Control Pad")
        fx, fy, _, _ = fresh_crop.lease.region_rect
        click_res = click_at_with_lease(tab, fx + 70, fy + 55, lease=fresh_crop.lease)
        assert click_res.ok is True
        assert click_res.verified_change is True
        assert click_res.change_kind == "dom+pixels"
        assert click_res.before_sha256 != click_res.after_sha256
        assert "Selection: Alpha (confirmed)" in tab.state()[1]
        assert "Clicks: 1" in tab.state()[1]
    finally:
        tab.close()
        web.close()
        srv.shutdown()


def test_cold_warm_unchanged_and_changed_layout_replay_no_stale_answers(tmp_path):
    """Cold learns route -> warm replays with NEW value at 0 model calls (fresh value, never stale) ->
    layout mutation rejects broken saved step and repairs cleanly with fresh value."""
    state = {"layout": "v1"}
    prices = {"Widget Alpha": "$19.00", "Widget Beta": "$42.50", "Widget Gamma": "$88.00"}

    def shop_page(_path: str):
        if state["layout"] == "v1":
            btn_label = "Find Price"
            result_tpl = "Quote for ${q}: ${p}"
        else:
            btn_label = "Lookup Item"
            result_tpl = "Live Catalog Price (${q}) => ${p}"
        html = f"""<!doctype html>
<html><head><meta charset="utf-8"><title>Quote Shop</title></head>
<body>
  <h1>Quote Shop</h1>
  <label for="q">Item</label>
  <input id="q" type="text" placeholder="Item name" />
  <button id="go" type="button">{btn_label}</button>
  <div id="out"></div>
  <script>
    const PRICES = {json.dumps(prices)};
    document.getElementById('go').addEventListener('click', () => {{
      const q = document.getElementById('q').value.trim();
      const p = PRICES[q] || 'Not found';
      document.getElementById('out').textContent = `{result_tpl}`;
    }});
  </script>
</body></html>"""
        return (200, "text/html; charset=utf-8", html)

    srv, base = _start_server({"/shop": shop_page})
    calls: list[str] = []

    def scripted_complete(*, messages, tag="", **_kw):
        calls.append(tag)
        txt = str(messages[-1]["content"])
        import re
        # Check if quote is already shown
        m_v1 = re.search(r"Quote for (Widget \w+): (\$\d+\.\d+)", txt)
        m_v2 = re.search(r"Live Catalog Price \((Widget \w+)\) => (\$\d+\.\d+)", txt)
        m_task = re.search(r"TASK: .*?price of (Widget \w+)", txt)
        item = m_task.group(1) if m_task else "Widget Alpha"
        if m_v1 and m_v1.group(1) == item:
            payload = {
                "note": "done v1",
                "steps": [],
                "done": True,
                "answer": m_v1.group(2),
                "evidence": m_v1.group(0),
                "expect": "",
                "last": False,
                "impossible": "",
                "params": [{"name": "item", "value": item}],
            }
            return {"text": json.dumps(payload), "json": payload, "usd": 0.01, "attempts": 1}
        if m_v2 and m_v2.group(1) == item:
            payload = {
                "note": "done v2",
                "steps": [],
                "done": True,
                "answer": m_v2.group(2),
                "evidence": m_v2.group(0),
                "expect": "",
                "last": False,
                "impossible": "",
                "params": [{"name": "item", "value": item}],
            }
            return {"text": json.dumps(payload), "json": payload, "usd": 0.01, "attempts": 1}
        # Find input and button indices from ELEMENTS
        m_inp = re.search(r"\[(\d+)\] textbox", txt)
        m_btn = re.search(r"\[(\d+)\] button \"(?:Find Price|Lookup Item)\"", txt)
        assert m_inp and m_btn, txt
        steps = []
        if f'value="{item}"' not in txt:
            steps.append({"verb": "fill", "el": int(m_inp.group(1)), "value": item})
        steps.append({"verb": "click", "el": int(m_btn.group(1)), "value": ""})
        payload = {
            "note": "search and click",
            "steps": steps,
            "done": False,
            "answer": "",
            "evidence": "",
            "expect": "",
            "last": False,
            "impossible": "",
            "params": [{"name": "item", "value": item}],
        }
        return {"text": json.dumps(payload), "json": payload, "usd": 0.01, "attempts": 1}

    eng = Compass(db_path=tmp_path / "compass.db", complete=scripted_complete, headless=True)
    try:
        # 1. Cold run on Widget Alpha
        r_cold = eng.act("Find the price of Widget Alpha", f"{base}/shop", fallback=False, learn=True)
        assert r_cold.status == "verified"
        assert r_cold.answer == "$19.00"
        assert r_cold.learned is True
        assert r_cold.model_calls >= 1

        # 2. Warm run on NEW value Widget Beta (unchanged layout) -> 0 model calls, fresh value
        calls_before = len(calls)
        r_warm = eng.act("Find the price of Widget Beta", f"{base}/shop", fallback=False, learn=True)
        assert r_warm.status == "verified"
        assert r_warm.reused is True
        assert r_warm.model_calls == 0
        assert len(calls) == calls_before
        assert r_warm.answer == "$42.50"  # never stale $19.00

        # 3. Layout changes completely (button renamed + result format changed) -> rejects stale step & repairs cleanly
        state["layout"] = "v2"
        r_changed = eng.act("Find the price of Widget Gamma", f"{base}/shop", fallback=False, learn=True)
        assert r_changed.status == "verified"
        assert r_changed.source == "action_repair"
        assert r_changed.answer == "$88.00"
        assert r_changed.metadata.get("replay_failed", {}).get("why") == "target_missing"
    finally:
        eng.close()
        srv.shutdown()


def test_compare_cold_warm_enforces_net_speedup_and_safety_gates():
    """compare_cold_warm separates cold/warm metrics and refuses shortcuts that regress accuracy,
    introduce invalid runs, or fail to reduce net mean latency including misses."""
    cold = [
        CompassResult(status="verified", answer="a", source="action_cold", elapsed_s=10.0, model_calls=3, usd=0.03),
        CompassResult(status="verified", answer="b", source="action_cold", elapsed_s=12.0, model_calls=4, usd=0.04),
        CompassResult(status="verified", answer="c", source="action_cold", elapsed_s=14.0, model_calls=3, usd=0.03),
    ]
    warm_good = [
        CompassResult(status="verified", answer="a", source="action_template_replay", reused=True, elapsed_s=1.2, model_calls=0, usd=0.0),
        CompassResult(status="verified", answer="b", source="action_template_replay", reused=True, elapsed_s=1.4, model_calls=0, usd=0.0),
        CompassResult(status="verified", answer="c", source="action_repair", reused=True, elapsed_s=13.0, model_calls=2, usd=0.02),
    ]
    cmp_ok = compare_cold_warm(cold, warm_good)
    assert cmp_ok.keep_shortcut is True
    assert cmp_ok.cold.reused_hits == 0
    assert cmp_ok.warm.reused_hits == 3
    assert cmp_ok.warm.mean_s < cmp_ok.cold.mean_s
    assert cmp_ok.net_speedup_mean > 2.0
    assert cmp_ok.cost_savings_pct == pytest.approx(80.0)

    # Fallback tax: warm slower on mean including misses -> refuse shortcut
    warm_tax = [
        CompassResult(status="verified", answer="a", source="action_repair", reused=True, elapsed_s=15.0, model_calls=3, usd=0.03),
        CompassResult(status="verified", answer="b", source="action_repair", reused=True, elapsed_s=16.0, model_calls=3, usd=0.03),
        CompassResult(status="verified", answer="c", source="action_repair", reused=True, elapsed_s=14.0, model_calls=3, usd=0.03),
    ]
    cmp_tax = compare_cold_warm(cold, warm_tax)
    assert cmp_tax.keep_shortcut is False
    assert any("speedup" in r for r in cmp_tax.reasons)

    # Silent invalid run -> refuse shortcut
    warm_invalid = [
        CompassResult(status="invalid_run", answer=None, source="invalid_run", elapsed_s=0.1, model_calls=0, usd=0.0),
        CompassResult(status="verified", answer="b", source="action_template_replay", reused=True, elapsed_s=1.0, model_calls=0, usd=0.0),
        CompassResult(status="verified", answer="c", source="action_template_replay", reused=True, elapsed_s=1.0, model_calls=0, usd=0.0),
    ]
    cmp_inv = compare_cold_warm(cold, warm_invalid)
    assert cmp_inv.keep_shortcut is False
    assert cmp_inv.warm.invalid_runs == 1
    assert any("invalid_run" in r for r in cmp_inv.reasons)

    # Extra wrong answer -> refuse shortcut
    cold_dicts = [{"status": "verified", "correct": True, "elapsed_s": 10.0, "model_calls": 2, "usd": 0.02}]
    warm_wrong = [{"status": "verified", "correct": False, "reused": True, "elapsed_s": 1.0, "model_calls": 0, "usd": 0.0}]
    cmp_wrong = compare_cold_warm(cold_dicts, warm_wrong)
    assert cmp_wrong.keep_shortcut is False
    assert cmp_wrong.warm.wrong == 1


def test_mcp_agent_actions_wrong_account_and_replay_trace_redaction(tmp_path, monkeypatch):
    """Parity check: MCP AgentActions enforces wrong_account on signed-in sessions, and signed-in
    replays mark traces private/redacted with zero secret cookie leakage."""
    from compass import sessions
    from compass.act_agent import AgentActions
    from compass.actions import site_of

    monkeypatch.setenv("COMPASS_SESSIONS_DIR", str(tmp_path / "sessions"))
    secret_tok = "tok_mcp_super_secret_987654"
    page_state = {"acct": "bob@corp.com"}

    def acct_page(_path: str):
        html = f"""<!doctype html>
<html><head><meta charset="utf-8"><title>Portal</title></head>
<body>
  <div data-account="{page_state['acct']}">Signed in as: {page_state['acct']}</div>
  <p>Token echo: {secret_tok}</p>
  <button id="check" type="button">Check Quota</button>
  <div id="res"></div>
  <script>
    document.getElementById('check').addEventListener('click', () => {{
      document.getElementById('res').textContent = 'Quota remaining: 42 credits';
    }});
  </script>
</body></html>"""
        return (200, "text/html; charset=utf-8", html)

    srv, base = _start_server({"/portal": acct_page})
    site = site_of(f"{base}/portal")
    sessions.save(
        site,
        "alice",
        {
            "cookies": [
                {"name": "sid", "value": secret_tok, "domain": "127.0.0.1", "path": "/", "httpOnly": True},
            ],
            "origins": [],
        },
        account="alice@corp.com",
    )
    saved_list = sessions.saved()
    assert any(r["name"] == "alice" and r["account"] == "alice@corp.com" for r in saved_list)

    eng = Compass(db_path=tmp_path / "compass.db", headless=True)
    aa = AgentActions(eng)
    try:
        # 1. Wrong account in MCP act_start fails closed immediately
        bad = aa.start("Check quota", f"{base}/portal", session="alice")
        assert bad["ok"] is False
        assert bad["status"] == "wrong_account"

        # 2. Correct account -> cold act_start + act_step + act_done learns route, then replay redacts trace
        page_state["acct"] = "alice@corp.com"
        st = aa.start("Check quota", f"{base}/portal", session="alice")
        assert st["ok"] is True and st["status"] == "driving"
        sid = st["session_id"]
        import re
        m = re.search(r"\[(\d+)\] button \"Check Quota\"", st["page"])
        assert m, st["page"]
        st2 = aa.step(sid, [{"verb": "click", "el": int(m.group(1)), "value": ""}])
        assert st2["ok"] is True
        done = aa.done(sid, "42 credits", "Quota remaining: 42 credits", [])
        assert done["status"] == "verified"
        assert done["learned"] is True

        # Replay via MCP act_start on signed-in session must keep trace private/redacted and scrub secret_tok
        rep = aa.start("Check quota", f"{base}/portal", session="alice")
        assert rep["status"] == "verified"
        assert rep["reused"] is True
        tr = (rep.get("metadata") or {}).get("trace") or {}
        assert tr.get("private") is True
        assert tr.get("redacted") is True
        assert secret_tok not in json.dumps(rep)
    finally:
        eng.close()
        srv.shutdown()

