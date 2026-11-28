"""Persistent browser sessions and deterministic argmin/argmax runtime operations. Local fixtures only."""
import contextlib
import http.server
import json
import threading
from pathlib import Path
from textwrap import dedent, indent
from types import SimpleNamespace

import pytest

from atlas import rt, runtime

ATLAS = Path(__file__).resolve().parents[1]
RT_SOURCE = (ATLAS / "atlas" / "rt.py").read_text(encoding="utf-8")


class SessionHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_html(self, html, status=200, cookie=False):
        body = html.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        if cookie:
            self.send_header("Set-Cookie", "fixture_cookie=base; Path=/")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/start":
            html = """<html><body><main><h1>Session fixture</h1>
<div id="dom-state">initial</div>
<button id="mark" onclick="document.getElementById('dom-state').textContent='dom-ready'">mark</button>
</main></body></html>"""
            self.send_html(html, cookie=True)
        elif self.path == "/long":
            padding = "x" * 201000
            html = f"<html><body><main><h1>Long</h1><p>{padding}</p><span>needle record</span><b>42</b></main></body></html>"
            self.send_html(html)
        else:
            self.send_html("missing", 404)


@pytest.fixture
def session_server():
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), SessionHandler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        yield SimpleNamespace(url=f"http://127.0.0.1:{server.server_port}")
        server.shutdown()
        thread.join()


def write_run_script(tmp_path, name, body):
    path = tmp_path / name
    source = RT_SOURCE + "\n\ndef run(page):\n" + indent(dedent(body).strip(), "    ") + "\n"
    path.write_text(source, encoding="utf-8")
    return str(path)


def test_argmin_argmax_are_deterministic_and_require_verified_labels():
    entries = [
        {"label": "Alpha", "quote": "£10.00", "label_verified": True},
        {"label": "Beta", "quote": "£10.00", "label_verified": True},
        {"label": "Gamma", "quote": "£20.00", "label_verified": True},
    ]
    assert rt._compute_operation("argmin", entries, unit="£") == ("Alpha", {"label": "Alpha", "value": "10"})
    assert rt._compute_operation("argmax", entries, unit="£") == ("Gamma", {"label": "Gamma", "value": "20"})
    tied_high = [
        {"label": "First high", "quote": "£20.00", "label_verified": True},
        {"label": "Second high", "quote": "£20.00", "label_verified": True},
    ]
    assert rt._compute_operation("argmax", tied_high, unit="£")[0] == "First high"
    with pytest.raises(ValueError, match="COMPUTATION_LABEL_UNVERIFIED"):
        rt._compute_operation("argmin", [{"label": "Unverified", "quote": "£1.00", "label_verified": False}])
    with pytest.raises(ValueError, match="COMPUTATION_LABEL_UNVERIFIED"):
        rt._compute_operation("argmax", [{"label": "Unverified", "quote": "£1.00"}])


def test_list_of_record_answers_is_handled_for_answer_around_lookup(session_server):
    pw = pytest.importorskip("playwright.sync_api")

    def run(page):
        page.goto(session_server.url + "/long", wait_until="domcontentloaded")
        return [{"name": "needle record", "price": "42"}, {"name": 7, "price": None}]

    with pw.sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        out = rt.run_in_browser(browser, run)
        browser.close()
    assert out["error"] is None
    assert out["answer"][0]["name"] == "needle record"
    assert out["session_alive"] is False
    assert "needle record" in out["full_text"]


def test_persistent_session_preserves_state_isolates_sessions_and_close_destroys_it(tmp_path, session_server):
    step_one = write_run_script(tmp_path, "step_one.py", f"""
        goto(page, {session_server.url + '/start'!r})
        page.click('#mark')
        page.evaluate("() => localStorage.setItem('session_marker', 'alpha')")
        page.evaluate("() => document.cookie = 'manual=one; path=/'")
        return 'step-one'
    """)
    read_state = write_run_script(tmp_path, "read_state.py", """
        return {
            'url': page.url,
            'dom': page.locator('#dom-state').inner_text(),
            'storage': page.evaluate("() => localStorage.getItem('session_marker')"),
            'cookies': page.evaluate("() => document.cookie"),
        }
    """)
    fresh_read = write_run_script(tmp_path, "fresh_read.py", f"""
        goto(page, {session_server.url + '/start'!r})
        return {{
            'url': page.url,
            'dom': page.locator('#dom-state').inner_text(),
            'storage': page.evaluate("() => localStorage.getItem('session_marker')"),
            'cookies': page.evaluate("() => document.cookie"),
        }}
    """)

    first = runtime.run_script(step_one, session_id="main-session")
    assert first["error"] is None and first["answer"] == "step-one"
    assert first["session_alive"] is True and first["session_id"] == "main-session"

    chained = runtime.run_script(read_state, session_id="main-session")
    assert chained["error"] is None and chained["session_alive"] is True
    assert chained["answer"]["url"] == session_server.url + "/start"
    assert chained["answer"]["dom"] == "dom-ready"
    assert chained["answer"]["storage"] == "alpha"
    assert "manual=one" in chained["answer"]["cookies"]
    assert "fixture_cookie=base" in chained["answer"]["cookies"]

    isolated = runtime.run_script(fresh_read, session_id="other-session")
    assert isolated["error"] is None and isolated["answer"]["dom"] == "initial"
    assert isolated["answer"]["storage"] is None
    assert "manual=one" not in isolated["answer"]["cookies"]

    assert runtime.close_session("main-session") is True
    assert runtime.close_session("main-session") is False
    destroyed = runtime.run_script(fresh_read, session_id="main-session")
    assert destroyed["answer"] is None
    assert destroyed["error"] == "SESSION_LOST: session 'main-session' was closed or lost"
    assert runtime.close_session("other-session") is True


def test_session_identity_mismatch_fails_closed_and_leaves_bound_session_intact(tmp_path, session_server, monkeypatch):
    def write_state(name, value):
        path = tmp_path / name
        state = {"cookies": [{"name": "auth", "value": value, "domain": "127.0.0.1", "path": "/",
                              "expires": -1, "httpOnly": False, "secure": False, "sameSite": "Lax"}],
                 "origins": []}
        path.write_text(json.dumps(state), encoding="utf-8")
        return path

    state_paths = {"example.test#alpha": write_state("alpha-state.json", "alpha"),
                   "example.test#beta": write_state("beta-state.json", "beta")}

    @contextlib.contextmanager
    def fake_state_file(key):
        yield str(state_paths[key])

    monkeypatch.setattr(runtime.auth, "state_file", fake_state_file)
    first = write_run_script(tmp_path, "identity_first.py", f"""
        goto(page, {session_server.url + '/start'!r})
        page.evaluate("() => localStorage.setItem('identity_marker', 'alpha')")
        return 'alpha-session'
    """)
    mismatched_script = write_run_script(tmp_path, "identity_mismatch.py", f"""
        goto(page, {session_server.url + '/start'!r})
        page.evaluate("() => localStorage.setItem('identity_marker', 'beta')")
        return {{'cookies': page.evaluate("() => document.cookie")}}
    """)
    read_identity = write_run_script(tmp_path, "identity_read.py", """
        return {
            'storage': page.evaluate("() => localStorage.getItem('identity_marker')"),
            'cookies': page.evaluate("() => document.cookie"),
        }
    """)

    session_id = "identity-bound-session"
    try:
        bound = runtime.run_script(first, key="example.test#alpha", session_id=session_id)
        assert bound["error"] is None and bound["answer"] == "alpha-session"

        mismatched = runtime.run_script(mismatched_script, key="example.test#beta", session_id=session_id)
        assert mismatched["answer"] is None
        assert mismatched["error"] == "SESSION_IDENTITY_MISMATCH: session_id is bound to a different auth identity"

        original = runtime.run_script(read_identity, key="example.test#alpha", session_id=session_id)
        assert original["error"] is None
        assert original["answer"]["storage"] == "alpha"
        assert "auth=alpha" in original["answer"]["cookies"]
        assert "auth=beta" not in original["answer"]["cookies"]
    finally:
        runtime.close_session(session_id)


def test_page_closed_session_is_not_silently_recreated(tmp_path):
    close_page = write_run_script(tmp_path, "close_page.py", """
        page.close()
        return 'closed'
    """)
    simple = write_run_script(tmp_path, "after_close.py", "return 'ran'")
    session_id = "page-closed-session"
    first = runtime.run_script(close_page, session_id=session_id)
    assert first["answer"] == "closed" and first["error"] is None
    assert first["session_alive"] is False

    reused = runtime.run_script(simple, session_id=session_id)
    assert reused["answer"] is None
    assert reused["error"] == f"SESSION_LOST: session {session_id!r} was closed or lost"


def test_legacy_run_in_browser_signature_uses_trusted_runtime_for_sessions(tmp_path):
    legacy = tmp_path / "legacy_script.py"
    legacy.write_text(
        "def run(page):\n"
        "    return 'trusted-runtime'\n\n"
        "def run_in_browser(browser, run):\n"
        "    return {'answer': 'legacy-wrapper', 'error': None}\n",
        encoding="utf-8",
    )
    result = runtime.run_script(str(legacy), session_id="legacy-session")
    assert result["answer"] == "trusted-runtime"
    assert result["error"] is None
    assert result["session_alive"] is True and result["session_id"] == "legacy-session"
    assert runtime.close_session("legacy-session") is True

    stateless = runtime.run_script(str(legacy))
    assert stateless["answer"] == "trusted-runtime"
    assert stateless["error"] is None


def test_session_without_callable_run_never_falls_back_to_cold(tmp_path, monkeypatch):
    no_runner = tmp_path / "no_runner.py"
    no_runner.write_text("print('no callable runner')\n", encoding="utf-8")
    result = runtime.run_script(str(no_runner), session_id="unsupported-script-session")
    assert result["answer"] is None
    assert result["error"] == "SESSION_UNSUPPORTED_SCRIPT: saved script has no callable run()"
    assert runtime.close_session("unsupported-script-session") is False

    def forbidden_cold_dispatch(*args, **kwargs):
        raise AssertionError("cold subprocess dispatch reached")

    monkeypatch.setattr(runtime.WORKER, "run", lambda *args, **kwargs: None)
    monkeypatch.setattr(runtime.subprocess, "run", forbidden_cold_dispatch)
    refused = runtime._run_script(str(no_runner), session_id="no-cold-fallback")
    assert refused["answer"] is None
    assert refused["error"] == "persistent session_id cannot fall back to cold execution"
    assert "wall_s" in refused


def test_effect_class_fail_closed_and_commit_approval(tmp_path, monkeypatch):
    script = write_run_script(tmp_path, "effect.py", "return 'ran'")
    blocked = runtime.run_script(script, effect_class="external_commit", commit_approved=False)
    assert blocked["answer"] is None
    assert blocked["error"] == "COMMIT_BLOCKED: external_commit requires explicit approval"
    approved = runtime.run_script(script, effect_class="external_commit", commit_approved=True)
    assert approved["answer"] == "ran" and approved["error"] is None
    assert "ATLAS_EFFECT_CLASS" in runtime.WORKER_ENV and "ATLAS_COMMIT_APPROVED" in runtime.WORKER_ENV

    monkeypatch.setenv("ATLAS_WORKER", "0")
    refused = runtime.run_script(script, session_id="needs-worker")
    assert refused == {"answer": None, "error": "persistent session_id requires ATLAS_WORKER=1"}


@pytest.mark.parametrize("worker_enabled", ["0", "1"])
def test_external_commit_blocks_before_worker_or_cold_dispatch_even_for_legacy_scripts(tmp_path, monkeypatch,
                                                                                       worker_enabled):
    legacy = tmp_path / "legacy_no_guard.py"
    legacy.write_text("def run(page):\n    return 'ran'\n", encoding="utf-8")
    monkeypatch.setenv("ATLAS_WORKER", worker_enabled)

    def forbidden_dispatch(*args, **kwargs):
        raise AssertionError("script dispatch reached")

    monkeypatch.setattr(runtime.WORKER, "run", forbidden_dispatch)
    monkeypatch.setattr(runtime.subprocess, "run", forbidden_dispatch)
    expected = {"answer": None, "error": "COMMIT_BLOCKED: external_commit requires explicit approval",
                "blocked_policy": True, "wall_s": 0.0}
    assert runtime.run_script(str(legacy), effect_class="external_commit", commit_approved=False) == expected
    assert runtime._run_script(str(legacy), effect_class=" External_Commit ", commit_approved=False) == expected


def test_open_session_generates_ids_and_closes_on_exit(monkeypatch):
    closed = []
    monkeypatch.setattr(runtime, "close_session", lambda sid: closed.append(sid) or True)
    with runtime.open_session() as generated:
        assert isinstance(generated, str) and len(generated) == 32
        int(generated, 16)
    assert closed == [generated]
    with runtime.open_session("named") as named:
        assert named == "named"
    assert closed == [generated, "named"]
    with runtime.SessionHandle("direct") as direct:
        assert direct == "direct"
    assert closed == [generated, "named", "direct"]


FAKE_SESSION_WORKER = r'''
import json, os, sys, time
print(json.dumps({"ready": True}), flush=True)
for line in sys.stdin:
    req = json.loads(line)
    if req.get("op") == "close_session":
        print(json.dumps({"ok": True, "closed": True}), flush=True)
        continue
    if req["path"] == "hang":
        time.sleep(60)
    time.sleep(float(req["env"].get("SLEEP") or 0))
    print(json.dumps({"ok": True, "result": {"answer": req["path"], "pid": os.getpid(),
                                             "session_id": req.get("session_id")}}), flush=True)
'''


def fake_pool(tmp_path, monkeypatch, workers):
    script = tmp_path / "fake_session_worker.py"
    script.write_text(FAKE_SESSION_WORKER, encoding="utf-8")
    monkeypatch.setenv("ATLAS_WORKERS", str(workers))
    return runtime._Pool(factory=lambda: runtime._Worker(str(script)))


def test_same_session_is_pinned_to_the_same_worker_and_close_uses_it(tmp_path, monkeypatch):
    pool = fake_pool(tmp_path, monkeypatch, 2)
    try:
        out = []

        def run_session(sid):
            out.append((sid, pool.run("slow", {"SLEEP": "0.25"}, 10, session_id=sid)))

        threads = [threading.Thread(target=run_session, args=("s1",)),
                   threading.Thread(target=run_session, args=("s2",))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        results = dict(out)
        assert results["s1"]["session_id"] == "s1" and results["s2"]["session_id"] == "s2"
        assert results["s1"]["pid"] != results["s2"]["pid"]
        owners = {sid: w for sid, w in pool.session_workers.items()}
        assert owners["s1"] is not owners["s2"]

        again = pool.run("again", {}, 10, session_id="s1")
        assert again["pid"] == results["s1"]["pid"]
        assert pool.close_session("s1") is True
        assert "s1" not in pool.session_workers
        assert pool.close_session("s1") is False
    finally:
        pool.kill()


def test_closed_session_stays_closed_across_a_worker_restart(tmp_path, monkeypatch):
    pool = fake_pool(tmp_path, monkeypatch, 1)
    try:
        pool.run("first", {}, 10, session_id="closed-pinned")
        assert pool.close_session("closed-pinned") is True
        worker = pool.workers[0]
        worker.kill()
        recovered = pool.run("stateless", {}, 10)
        assert recovered["answer"] == "stateless"
        reused = pool.run("again", {}, 10, session_id="closed-pinned")
        assert reused == {"answer": None, "error": "SESSION_LOST: session 'closed-pinned' was closed or lost",
                          "session_alive": False}
    finally:
        pool.kill()


def test_worker_restart_drops_session_pins_even_when_a_stateless_run_recovers_it(tmp_path, monkeypatch):
    pool = fake_pool(tmp_path, monkeypatch, 1)
    try:
        pool.run("first", {}, 10, session_id="pinned")
        worker = pool.session_workers["pinned"]
        worker.kill()
        recovered = pool.run("stateless", {}, 10)
        assert recovered["answer"] == "stateless" and worker.generation == 2
        assert "pinned" not in pool.session_workers
        assert "pinned" in pool.dead_sessions
        lost = pool.run("again", {}, 10, session_id="pinned")
        assert lost == {"answer": None, "error": "SESSION_LOST: worker holding session 'pinned' exited",
                        "session_alive": False}
    finally:
        pool.kill()


def test_stateless_and_session_work_do_not_deadlock_one_worker_and_timeout_drops_pin(tmp_path, monkeypatch):
    pool = fake_pool(tmp_path, monkeypatch, 1)
    try:
        first = pool.run("first", {}, 10, session_id="pinned")
        stateless = pool.run("stateless", {}, 10)
        second = pool.run("second", {}, 10, session_id="pinned")
        assert first["pid"] == stateless["pid"] == second["pid"]
        assert pool.session_workers["pinned"] is pool.workers[0]

        timed_out = pool.run("hang", {}, 0.2, session_id="pinned")
        assert timed_out["error"].startswith("TIMEOUT")
        assert "pinned" not in pool.session_workers
        assert "pinned" in pool.dead_sessions
        lost = pool.run("again", {}, 10, session_id="pinned")
        assert lost == {"answer": None, "error": "SESSION_LOST: worker holding session 'pinned' exited",
                        "session_alive": False}
    finally:
        pool.kill()


def test_session_capacity_fails_loudly_without_evicting_live_sessions(tmp_path, monkeypatch):
    pytest.importorskip("playwright.sync_api")
    launcher = tmp_path / "capacity_worker.py"
    launcher.write_text(
        "import sys\n"
        f"sys.path.insert(0, {str(ATLAS)!r})\n"
        "from atlas import worker\n"
        "worker.MAX_SESSIONS = 2\n"
        "worker._serve()\n",
        encoding="utf-8",
    )
    mark = write_run_script(tmp_path, "capacity_mark.py", """
        page.evaluate("() => { window.capacityMarker = 'set' }")
        return 'marked'
    """)
    read_marker = write_run_script(tmp_path, "capacity_read.py", """
        return page.evaluate("() => window.capacityMarker || ''")
    """)
    monkeypatch.setenv("ATLAS_WORKERS", "1")
    pool = runtime._Pool(factory=lambda: runtime._Worker(str(launcher)))
    try:
        for session_id in ("capacity-one", "capacity-two"):
            result = pool.run(mark, {}, 20, session_id=session_id, session_identity="capacity-identity")
            assert result["answer"] == "marked" and result.get("error") is None

        rejected = pool.run(mark, {}, 20, session_id="capacity-three", session_identity="capacity-identity")
        assert rejected == {"answer": None,
                            "error": "SESSION_CAPACITY_EXCEEDED: max 2 active sessions reached; close an existing session first"}

        for session_id in ("capacity-one", "capacity-two"):
            preserved = pool.run(read_marker, {}, 20, session_id=session_id, session_identity="capacity-identity")
            assert preserved["answer"] == "set" and preserved.get("error") is None

        assert pool.close_session("capacity-one") is True
        accepted = pool.run(mark, {}, 20, session_id="capacity-three", session_identity="capacity-identity")
        assert accepted["answer"] == "marked" and accepted.get("error") is None
    finally:
        pool.kill()
