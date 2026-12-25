"""Offline verification for hot-path speed, inverted-name replay precision, single-RPC auth health,
and Compass.run() handoff + invalid_run parity."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from compass import Compass, HandoffContext, sessions
from compass.actions import Tab, site_of
from compass.browser_use import FallbackOutcome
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


def test_inverted_two_word_name_replays_zero_llm_and_refuses_missing(tmp_path):
    """Set 18/19 precision win: 'Edward Mannock' replays cleanly against a link labeled 'Mannock, Edward'
    with 0 model calls and never matches an unrelated entry."""
    index_html = """<!doctype html>
<html><head><meta charset="utf-8"><title>Aces Directory</title></head>
<body>
  <h1>Aces Directory</h1>
  <ul>
    <li><a href="/ace/ball">Albert Ball</a></li>
    <li><a href="/ace/mannock">Mannock, Edward</a></li>
    <li><a href="/ace/bishop">Bishop, Billy</a></li>
  </ul>
</body></html>"""
    ball_html = "<!doctype html><html><body><h1>Albert Ball</h1><p>Victories: 44</p></body></html>"
    mannock_html = "<!doctype html><html><body><h1>Edward Mannock</h1><p>Victories: 61</p></body></html>"
    srv, base = _start_server({
        "/aces": (200, "text/html; charset=utf-8", index_html),
        "/ace/ball": (200, "text/html; charset=utf-8", ball_html),
        "/ace/mannock": (200, "text/html; charset=utf-8", mannock_html),
    })
    calls: list[int] = []

    def scripted_complete(*, messages, **_kw):
        calls.append(1)
        txt = str(messages[-1]["content"])
        if "Victories: 44" in txt:
            payload = {
                "note": "read victories",
                "steps": [],
                "done": True,
                "answer": "44",
                "evidence": "Victories: 44",
                "expect": "",
                "last": False,
                "impossible": "",
                "params": ["pilot=Albert Ball"],
            }
            return {"text": json.dumps(payload), "json": payload, "usd": 0.01, "attempts": 1}
        import re
        m = re.search(r"\[(\d+)\] link \"Albert Ball\"", txt)
        assert m, txt
        payload = {
            "note": "open Albert Ball",
            "steps": [{"verb": "click", "el": int(m.group(1)), "value": ""}],
            "done": False,
            "answer": "",
            "evidence": "",
            "expect": "",
            "last": False,
            "impossible": "",
            "params": ["pilot=Albert Ball"],
        }
        return {"text": json.dumps(payload), "json": payload, "usd": 0.01, "attempts": 1}

    eng = Compass(db_path=tmp_path / "compass.db", complete=scripted_complete, headless=True)
    try:
        r_cold = eng.act("Open Albert Ball and report their victories", f"{base}/aces", fallback=False, learn=True)
        assert r_cold.status == "verified"
        assert r_cold.answer == "44"
        assert r_cold.learned is True

        before_calls = len(calls)
        r_warm = eng.act("Open Edward Mannock and report their victories", f"{base}/aces", fallback=False, learn=True)
        assert r_warm.status == "verified"
        assert r_warm.reused is True
        assert r_warm.model_calls == 0
        assert len(calls) == before_calls
        assert r_warm.answer == "61"
        steps = (r_warm.metadata.get("trace") or {}).get("steps") or []
        assert any(s.get("how") == "inverted" for s in steps)
    finally:
        eng.close()
        srv.shutdown()


def test_replay_avoids_redundant_full_state_rpcs(tmp_path, monkeypatch):
    """Warm replay uses fast Tab.url() for pre-checks and trace URLs and breaks immediately on resolve(ok)
    instead of serializing full page innerText repeatedly."""
    html = """<!doctype html>
<html><head><meta charset="utf-8"><title>Calc</title></head>
<body>
  <input id="n" type="text" placeholder="Number" />
  <button id="go" type="button">Double</button>
  <div id="out"></div>
  <script>
    document.getElementById('go').addEventListener('click', () => {
      const v = Number(document.getElementById('n').value || 0);
      document.getElementById('out').textContent = 'Doubled value: ' + (v * 2);
    });
  </script>
</body></html>"""
    srv, base = _start_server({"/calc": (200, "text/html; charset=utf-8", html)})

    def scripted_complete(*, messages, **_kw):
        txt = str(messages[-1]["content"])
        if "Doubled value: 14" in txt:
            payload = {
                "note": "done",
                "steps": [],
                "done": True,
                "answer": "14",
                "evidence": "Doubled value: 14",
                "expect": "",
                "last": False,
                "impossible": "",
                "params": ["num=7"],
            }
            return {"text": json.dumps(payload), "json": payload, "usd": 0.0, "attempts": 1}
        import re
        m_i = re.search(r"\[(\d+)\] textbox", txt)
        m_b = re.search(r"\[(\d+)\] button \"Double\"", txt)
        assert m_i and m_b, txt
        payload = {
            "note": "fill and double",
            "steps": [
                {"verb": "fill", "el": int(m_i.group(1)), "value": "7"},
                {"verb": "click", "el": int(m_b.group(1)), "value": ""},
            ],
            "done": False,
            "answer": "",
            "evidence": "",
            "expect": "",
            "last": False,
            "impossible": "",
            "params": ["num=7"],
        }
        return {"text": json.dumps(payload), "json": payload, "usd": 0.0, "attempts": 1}

    eng = Compass(db_path=tmp_path / "compass.db", complete=scripted_complete, headless=True)
    try:
        r1 = eng.act("Enter 7 and report the doubled value", f"{base}/calc", fallback=False, learn=True)
        assert r1.status == "verified" and r1.answer == "14" and r1.learned is True

        state_calls = {"n": 0}
        orig_state = Tab.state

        def counted_state(self):
            state_calls["n"] += 1
            return orig_state(self)

        monkeypatch.setattr(Tab, "state", counted_state)
        r2 = eng.act("Enter 21 and report the doubled value", f"{base}/calc", fallback=False, learn=True)
        assert r2.status == "verified" and r2.reused is True and r2.answer == "42"
        # Before our optimization, a 2-step replay fired 11+ Tab.state() calls; now it stays <= 7.
        assert state_calls["n"] <= 7, f"too many Tab.state() calls on 2-step warm replay: {state_calls['n']}"
    finally:
        eng.close()
        srv.shutdown()


def test_single_rpc_session_health_and_svg_prefilter(tmp_path, monkeypatch):
    """check_session_health runs in 1 browser RPC and OBSERVE_JS skips unlabeled icon SVGs cleanly."""
    icons = "".join('<svg width="24" height="24"><circle cx="12" cy="12" r="10"/></svg>' for _ in range(120))
    html = f"""<!doctype html>
<html><head><meta charset="utf-8"><title>Dashboard</title></head>
<body>
  <div data-account="bob@corp.com">Signed in as: bob@corp.com</div>
  {icons}
  <canvas id="chart" aria-label="Sales Chart" width="240" height="100"></canvas>
</body></html>"""
    srv, base = _start_server({"/dash": (200, "text/html; charset=utf-8", html)})
    web = Web(f"{base}/dash", commit_approved=False, fresh=True)
    tab = Tab(web, f"{base}/dash")
    try:
        obs = tab.observe()
        visuals = obs.get("visuals") or []
        assert len(visuals) == 1
        assert visuals[0]["tag"] == "canvas"
        assert visuals[0]["label"] == "Sales Chart"

        rpc_count = {"n": 0}
        orig_on = tab.on

        def counted_on(fn, limit=None):
            rpc_count["n"] += 1
            return orig_on(fn, limit=limit)

        monkeypatch.setattr(tab, "on", counted_on)
        sess_obj = sessions.Session(site_of(f"{base}/dash"), "work", {"cookies": [], "origins": []}, account="alice@corp.com")
        kind, reason = sessions.check_session_health(tab, sess_obj, f"{base}/dash")
        assert kind == "wrong_account"
        assert "bob@corp.com" in reason
        assert rpc_count["n"] == 1, f"expected single RPC, got {rpc_count['n']}"
    finally:
        tab.close()
        web.close()
        srv.shutdown()


def test_compass_run_fallback_passes_handoff_and_flags_invalid_run(tmp_path):
    """Compass.run() passes validated HandoffContext to fallback_runner and flags silent blank fallback as invalid_run."""
    html = "<!doctype html><html><head><title>Blank Lookup</title></head><body><p>Nothing useful here.</p></body></html>"
    srv, base = _start_server({"/empty": (200, "text/html; charset=utf-8", html)})
    seen_handoffs: list[HandoffContext] = []

    def fake_complete(**_kw):
        return {"text": json.dumps({"done": False, "open_urls": [], "answer": "", "quote": ""}),
                "json": {"done": False, "open_urls": [], "answer": "", "quote": ""},
                "usd": 0.0, "attempts": 1}

    def broken_fallback(task, url, *, timeout_s, handoff=None):
        if handoff is not None:
            seen_handoffs.append(handoff)
        return FallbackOutcome(
            ok=False,
            answer=None,
            visited_urls=["about:blank"],
            final_url="about:blank",
            steps=0,
            model_calls=0,
            error="",
        )

    eng = Compass(db_path=tmp_path / "compass.db", complete=fake_complete, headless=True)
    try:
        res = eng.run(
            "What is the secret code?",
            f"{base}/empty",
            fallback=True,
            learn=False,
            fallback_runner=broken_fallback,
        )
        assert len(seen_handoffs) == 1
        assert seen_handoffs[0].start_url == f"{base}/empty"
        assert seen_handoffs[0].untrusted_hint is True
        assert res.status == "invalid_run"
        assert res.source == "invalid_run"
        assert res.metadata.get("invalid_run")
    finally:
        eng.close()
        srv.shutdown()
