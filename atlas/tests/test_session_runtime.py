"""Persistent browser sessions and deterministic argmin/argmax runtime operations. Local fixtures only."""
import contextlib
import http.server
import json
import os
import threading
import time
from pathlib import Path
from textwrap import dedent, indent
from types import SimpleNamespace

import pytest

from atlas import rt, runtime

ATLAS = Path(__file__).resolve().parents[1]
RT_SOURCE = (ATLAS / "atlas" / "rt.py").read_text(encoding="utf-8")
DOWNLOAD_PDF = b"%PDF-1.7\n" + b"x" * 5000 + b"\n%%EOF\n"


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
<input id="secret-hidden" type="hidden" value="v1" />
<div id="toggle" role="switch" aria-checked="false" style="width:40px;height:20px">off</div>
<form id="pw-form"><input id="revealed-pw" type="text" autocomplete="current-password" value="s3cr3t" /></form>
</main></body></html>"""
            self.send_html(html, cookie=True)
        elif self.path == "/long":
            padding = "x" * 201000
            html = f"<html><body><main><h1>Long</h1><p>{padding}</p><span>needle record</span><b>42</b></main></body></html>"
            self.send_html(html)
        elif self.path == "/content-vis":
            html = """<html><body><main><h1>Top</h1>
<div style="height:4000px">spacer</div>
<div id="cv-auto" style="content-visibility:auto;contain-intrinsic-size:100px">offscreen-auto-text</div>
<div id="cv-hidden" style="content-visibility:hidden">truly-hidden-cv</div>
<div id="disp-none" style="display:none">truly-hidden-none</div>
</main></body></html>"""
            self.send_html(html)
        elif self.path == "/download-page":
            self.send_html('<html><body><main><a id="pdf" href="/form.pdf">PDF</a></main></body></html>')
        elif self.path == "/form.pdf":
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.send_header("Content-Length", str(len(DOWNLOAD_PDF)))
            self.end_headers()
            self.wfile.write(DOWNLOAD_PDF)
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


def test_external_commit_rejects_non_boolean_commit_approval(tmp_path, monkeypatch):
    script = write_run_script(tmp_path, "strict_approval.py", "return 'ran'")

    def forbidden_dispatch(*args, **kwargs):
        raise AssertionError("script dispatch reached")

    monkeypatch.setattr(runtime.WORKER, "run", forbidden_dispatch)
    monkeypatch.setattr(runtime.subprocess, "run", forbidden_dispatch)
    expected = {"answer": None, "error": "COMMIT_BLOCKED: external_commit requires explicit approval",
                "blocked_policy": True, "wall_s": 0.0}
    for approved in ("false", "true", 1, None):
        assert runtime.run_script(script, effect_class="external_commit", commit_approved=approved) == expected
        assert runtime._run_script(script, effect_class="external_commit", commit_approved=approved) == expected

    captured = []

    def capture_env(path, env, timeout, **kwargs):
        captured.append(env)
        return {"answer": "ran", "error": None}

    monkeypatch.setattr(runtime.WORKER, "run", capture_env)
    assert runtime.run_script(script, effect_class="read_only", commit_approved="false")["answer"] == "ran"
    assert captured[0]["ATLAS_COMMIT_APPROVED"] == "0"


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
    monkeypatch.setattr(runtime.WORKER, "close_session", lambda sid: closed.append(sid) or True)
    generated_handle = runtime.open_session()
    with generated_handle as generated:
        assert isinstance(generated, str) and len(generated) == 32
        int(generated, 16)
        generated_handle.opened = True
    assert closed == [generated]
    named_handle = runtime.open_session("named")
    with named_handle as named:
        assert named == "named"
        named_handle.opened = True
    assert closed == [generated, "named"]
    direct_handle = runtime.SessionHandle("direct")
    with direct_handle as direct:
        assert direct == "direct"
        direct_handle.opened = True
    assert closed == [generated, "named", "direct"]


def run_on_open_page(url, run):
    pw = pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            ctx = rt._browser_context(browser, guard_workers=True)
            try:
                page = ctx.new_page()
                page.goto(url, wait_until="domcontentloaded")
                return rt.run_in_browser(browser, run, session_ctx=ctx, session_page=page, keep_open=True)
            finally:
                ctx.close()
        finally:
            browser.close()


def test_cookie_setting_get_populates_mutation_receipt(session_server, monkeypatch):
    monkeypatch.delenv("ATLAS_EFFECT_CLASS", raising=False)
    pw = pytest.importorskip("playwright.sync_api")

    def run(page):
        page.goto(session_server.url + "/start", wait_until="domcontentloaded")
        return "done"

    with pw.sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        out = rt.run_in_browser(browser, run)
        browser.close()
    assert out["error"] is None
    assert {"kind": "cookie_change", "names": ["fixture_cookie"]} in out.get("mutations", [])


def test_localstorage_change_populates_mutation_receipt(session_server, monkeypatch):
    monkeypatch.setenv("ATLAS_EFFECT_CLASS", "session_write")

    def run(page):
        page.evaluate("() => localStorage.setItem('mutation_marker', 'set')")
        return "done"

    out = run_on_open_page(session_server.url + "/start", run)
    assert out["error"] is None
    assert {"kind": "storage_change", "scope": "localStorage", "keys": ["mutation_marker"]} in out.get("mutations", [])


def test_dom_only_change_populates_mutation_receipt(session_server, monkeypatch):
    monkeypatch.setenv("ATLAS_EFFECT_CLASS", "session_write")

    def run(page):
        page.click("#mark")
        return "done"

    out = run_on_open_page(session_server.url + "/start", run)
    assert out["error"] is None
    assert out.get("mutations") == [{"kind": "dom_change", "url": session_server.url + "/start"}]


def test_button_state_change_populates_mutation_receipt(session_server, monkeypatch):
    monkeypatch.setenv("ATLAS_EFFECT_CLASS", "session_write")

    def run(page):
        page.evaluate("() => document.getElementById('mark').setAttribute('aria-pressed', 'true')")
        return "done"

    out = run_on_open_page(session_server.url + "/start", run)
    assert out["error"] is None
    assert out.get("mutations") == [{"kind": "dom_change", "url": session_server.url + "/start"}]


def test_hidden_input_ignored_and_aria_switch_and_digest_password_guarded(session_server, monkeypatch):
    monkeypatch.setenv("ATLAS_EFFECT_CLASS", "session_write")

    def mutate_hidden_only(page):
        page.evaluate("() => { document.getElementById('secret-hidden').value = 'v2'; }")
        return "done"

    hidden_out = run_on_open_page(session_server.url + "/start", mutate_hidden_only)
    assert hidden_out["error"] is None
    assert not hidden_out.get("mutations")

    def toggle_aria_switch(page):
        page.evaluate("() => document.getElementById('toggle').setAttribute('aria-checked', 'true')")
        return "done"

    switch_out = run_on_open_page(session_server.url + "/start", toggle_aria_switch)
    assert switch_out["error"] is None
    assert switch_out.get("mutations") == [{"kind": "dom_change", "url": session_server.url + "/start"}]

    digest_js = (ATLAS / "atlas" / "digest.js").read_text(encoding="utf-8")

    def run_digest(page):
        return page.evaluate(digest_js)

    digest_out = run_on_open_page(session_server.url + "/start", run_digest)
    assert digest_out["error"] is None
    forms = digest_out["answer"]["forms"]
    pw_inputs = [inp for f in forms for inp in f["inputs"] if inp["id"] == "revealed-pw"]
    assert pw_inputs and pw_inputs[0]["value"] == ""


def test_page_text_captures_content_visibility_auto_without_leaking_hidden(session_server):
    def check_cv(page):
        before = page.evaluate("() => document.getElementById('cv-auto').style.contentVisibility")
        return before

    out = run_on_open_page(session_server.url + "/content-vis", check_cv)
    assert out["error"] is None
    assert "offscreen-auto-text" in out["final_text"]
    assert "truly-hidden-cv" not in out["final_text"]
    assert "truly-hidden-none" not in out["final_text"]


def test_warm_worker_download_uses_shared_trusted_state_and_cleans_sandbox(tmp_path, session_server, monkeypatch):
    pytest.importorskip("playwright.sync_api")
    launcher = tmp_path / "download_worker.py"
    launcher.write_text(
        "import sys\n"
        f"sys.path.insert(0, {str(ATLAS)!r})\n"
        "from atlas import worker\n"
        "real_public_ip = worker.TRUSTED_RT._public_ip\n"
        "def public_loopback(addr):\n"
        "    if str(addr) == '127.0.0.1':\n"
        "        return None\n"
        "    return real_public_ip(addr)\n"
        "worker.TRUSTED_RT._public_ip = public_loopback\n"
        "worker._serve()\n",
        encoding="utf-8",
    )
    download = write_run_script(tmp_path, "warm_download.py", f"""
        goto(page, {session_server.url + '/download-page'!r})
        meta = download_file(page, '#pdf')
        return {{'meta': meta, 'sandbox': _DL_STATE['dir']}}
    """)
    monkeypatch.setenv("ATLAS_WORKERS", "1")
    pool = runtime._Pool(factory=lambda: runtime._Worker(str(launcher)))
    try:
        result = pool.run(download, {}, 20)
    finally:
        pool.kill()
    assert result["error"] is None
    meta = result["answer"]["meta"]
    assert meta["filename"] == "form.pdf" and meta["file_type"] == "pdf"
    assert meta["size_bytes"] == len(DOWNLOAD_PDF)
    assert result["downloads"] == [meta]
    sandbox = result["answer"]["sandbox"]
    assert sandbox and not os.path.exists(sandbox)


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


def test_same_session_waiting_for_a_busy_worker_is_treated_as_existing(tmp_path, monkeypatch):
    pool = fake_pool(tmp_path, monkeypatch, 1)
    flags = []
    original_run = runtime._Worker.run

    def recording_run(self, *args, **kwargs):
        if kwargs.get("session_id") == "shared":
            flags.append(kwargs.get("existing_session"))
        return original_run(self, *args, **kwargs)

    monkeypatch.setattr(runtime._Worker, "run", recording_run)
    try:
        first_out = []

        def first():
            first_out.append(pool.run("slow", {"SLEEP": "0.25"}, 10, session_id="shared"))

        thread = threading.Thread(target=first)
        thread.start()
        time.sleep(0.05)
        second = pool.run("fast", {}, 10, session_id="shared")
        thread.join()
        assert first_out[0]["answer"] == "slow" and second["answer"] == "fast"
        assert flags == [False, True]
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
                          "session_alive": False, "not_dispatched": True, "requests": []}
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
                        "session_alive": False, "not_dispatched": True, "requests": []}
    finally:
        pool.kill()


def test_worker_run_existing_session_never_restarts_dead_process(tmp_path, monkeypatch):
    pool = fake_pool(tmp_path, monkeypatch, 1)
    try:
        first = pool.run("first", {}, 10, session_id="pinned")
        assert first["answer"] == "first"
        worker = pool.session_workers["pinned"]
        generation = worker.generation
        assert pool.session_generations["pinned"] == generation
        worker.kill()
        lost = worker.run("again", {}, 10, session_id="pinned", existing_session=True)
        assert lost == {"answer": None, "error": "SESSION_LOST: worker holding session 'pinned' exited",
                        "session_alive": False, "not_dispatched": True, "requests": []}
        assert worker.generation == generation and worker.p is None
    finally:
        pool.kill()


def test_worker_death_between_checkout_and_run_fails_closed_without_dispatch(tmp_path, monkeypatch):
    pool = fake_pool(tmp_path, monkeypatch, 1)
    try:
        first = pool.run("first", {}, 10, session_id="race-session")
        assert first["answer"] == "first"
        worker = pool.session_workers["race-session"]
        generation = worker.generation
        original_take_session = pool._take_session
        kill_once = {"done": False}

        def kill_after_checkout(session_id, with_state=False):
            taken = original_take_session(session_id, with_state=with_state)
            w = taken[0] if with_state else taken
            if session_id == "race-session" and not kill_once["done"]:
                kill_once["done"] = True
                w.kill()
            return taken

        monkeypatch.setattr(pool, "_take_session", kill_after_checkout)
        lost = pool.run("second", {}, 10, session_id="race-session")
        assert lost == {"answer": None, "error": "SESSION_LOST: worker holding session 'race-session' exited",
                        "session_alive": False, "not_dispatched": True, "requests": []}
        assert worker.generation == generation
        assert "race-session" not in pool.session_workers
        assert "race-session" not in pool.session_generations
        assert "race-session" in pool.dead_sessions

        recovered = pool.run("stateless", {}, 10)
        assert recovered["answer"] == "stateless"
        reused = pool.run("second", {}, 10, session_id="race-session")
        assert reused == lost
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
                        "session_alive": False, "not_dispatched": True, "requests": []}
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


def test_operator_host_policy_blocks_off_envelope_subresource_write_before_network(session_server, monkeypatch):
    pw = pytest.importorskip("playwright.sync_api")
    port = session_server.url.rsplit(":", 1)[1]
    monkeypatch.setenv("ATLAS_PARAMS", json.dumps({"__atlas_allowed_hosts": [f"127.0.0.1:{port}"]}))

    def run(page):
        page.goto(session_server.url + "/start", wait_until="domcontentloaded")
        page.evaluate("""async () => {
            try { await fetch('http://www.example.test/off-envelope', {method: 'POST', body: 'x'}); } catch (e) {}
        }""")
        return "done"

    with pw.sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        out = rt.run_in_browser(browser, run)
        browser.close()
    assert out["host_policy_blocked"] is True
    assert out["host_policy_blocked_urls"] == ["http://www.example.test/off-envelope"]
    assert out["answer"] is None
    assert "HOST_POLICY_BLOCKED" in out["error"]


def test_session_close_during_dispatch_is_unproven_and_late_open_is_tombstoned(monkeypatch):
    session_id = "race-session"
    handle = runtime.SessionHandle(session_id)
    handle.opened = True
    lock = runtime._session_lifecycle_lock(session_id)
    closed = []
    monkeypatch.setattr(runtime.WORKER, "close_session", lambda sid: closed.append(sid) or True)

    lock.acquire()
    try:
        assert handle.close() is False
        assert closed == []
    finally:
        lock.release()
    assert handle.close() is True
    assert closed == [session_id]
    assert runtime._session_close_tombstoned(session_id) is True


def test_tombstoned_persistent_session_never_dispatches_again(tmp_path, monkeypatch):
    script = tmp_path / "read.py"
    script.write_text("def run(page):\n    return 'ran'\n", encoding="utf-8")
    monkeypatch.setenv("ATLAS_WORKER", "1")
    session_id = "closed-before-dispatch"
    runtime._session_lifecycle_lock(session_id)  # allocate lifecycle state for this regression
    with runtime._SESSION_HANDLES_LOCK:
        runtime._SESSION_CLOSE_TOMBSTONES.add(session_id)

    def forbidden_dispatch(*args, **kwargs):
        raise AssertionError("closed session dispatched")

    monkeypatch.setattr(runtime.WORKER, "run", forbidden_dispatch)
    result = runtime.run_script(str(script), session_id=session_id)
    assert result["not_dispatched"] is True
    assert result["infra_kind"] == "session_closed_before_dispatch"
    assert result["error"] == f"SESSION_LOST: session '{session_id}' was closed or lost"


def test_queued_persistent_session_deadline_expires_before_ipc_dispatch(tmp_path, monkeypatch):
    script = tmp_path / "read.py"
    script.write_text("def run(page):\n    return 'ran'\n", encoding="utf-8")
    monkeypatch.setenv("ATLAS_WORKER", "1")
    session_id = "queued-deadline-session"
    lock = runtime._session_lifecycle_lock(session_id)

    def forbidden_dispatch(*args, **kwargs):
        raise AssertionError("queued request dispatched after its deadline")

    monkeypatch.setattr(runtime.WORKER, "run", forbidden_dispatch)
    lock.acquire()
    try:
        result = runtime.run_script(str(script), timeout=5, session_id=session_id,
                                    deadline=time.monotonic() + 0.005)
    finally:
        lock.release()
    assert result["not_dispatched"] is True
    assert result["infra_kind"] == "session_queue_deadline"
    assert result["requests"] == []


def test_close_requested_during_dispatch_closes_worker_when_dispatch_settles(tmp_path, monkeypatch):
    script = tmp_path / "read.py"
    script.write_text("def run(page):" + chr(10) + "    return 'ran'" + chr(10), encoding="utf-8")
    monkeypatch.setenv("ATLAS_WORKER", "1")
    session_id = "settling-dispatch-session"
    handle = runtime.SessionHandle(session_id)
    closed = []

    def fake_pool_run(*args, **kwargs):
        write_lock = runtime._session_write_lock(session_id)
        write_lock.acquire()
        try:
            assert handle.close() is False  # admitted write owns dispatch ordering; intent is retained
        finally:
            write_lock.release()
        return {"answer": "done", "requests": []}

    monkeypatch.setattr(runtime.WORKER, "run", fake_pool_run)
    monkeypatch.setattr(runtime.WORKER, "close_session", lambda sid: closed.append(sid) or True)
    result = runtime.run_script(str(script), session_id=session_id, timeout=5)
    assert result["answer"] == "done"
    assert closed == [session_id]


def test_worker_lock_wait_deadline_prevents_ipc_write(monkeypatch):
    worker = runtime._Worker()
    writes = []
    worker.p = SimpleNamespace(poll=lambda: None, stdin=SimpleNamespace(write=lambda value: writes.append(value), flush=lambda: None))
    worker.lock.acquire()
    try:
        result = worker.run("x.py", {}, 5, deadline=time.monotonic() + 0.005)
    finally:
        worker.lock.release()
    assert result["not_dispatched"] is True
    assert writes == []


def test_worker_final_dispatch_gate_honors_cancellation_and_post_serialization_deadline(monkeypatch):
    writes = []

    def fake_worker():
        worker = runtime._Worker()
        worker.p = SimpleNamespace(poll=lambda: None, stdin=SimpleNamespace(write=lambda value: writes.append(value), flush=lambda: None))
        worker.q = SimpleNamespace(get=lambda timeout: None)
        return worker

    cancelled = "cancelled-before-ipc"
    with runtime._SESSION_HANDLES_LOCK:
        runtime._SESSION_CLOSE_TOMBSTONES.add(cancelled)
    result = fake_worker().run("x.py", {}, 5, session_id=cancelled, deadline=time.monotonic() + 1)
    assert result["not_dispatched"] is True and writes == []

    worker = fake_worker()
    real_dumps = runtime.json.dumps
    def slow_dumps(value):
        time.sleep(0.01)
        return real_dumps(value)
    monkeypatch.setattr(runtime.json, "dumps", slow_dumps)
    result = worker.run("x.py", {}, 5, deadline=time.monotonic() + 0.005)
    assert result["not_dispatched"] is True
    assert result["infra_kind"] == "worker_queue_deadline"
    assert writes == []


def test_worker_queue_deadline_is_not_classified_as_worker_crash():
    result = {"not_dispatched": True, "infra_error": True, "infra_kind": "worker_queue_deadline"}
    assert runtime._infra_crash_kind(result) is None


def test_close_intent_retained_while_write_lock_busy_and_rejects_later_dispatch(tmp_path, monkeypatch):
    session_id = "close-intent-during-write"
    handle = runtime.SessionHandle(session_id)
    write_lock = runtime._session_write_lock(session_id)
    lifecycle_lock = runtime._session_lifecycle_lock(session_id)
    write_lock.acquire()
    lifecycle_lock.acquire()
    try:
        assert handle.close() is False
    finally:
        lifecycle_lock.release()
        write_lock.release()
    assert runtime._session_close_requested(session_id) is True

    script = tmp_path / "late.py"
    script.write_text("def run(page):" + chr(10) + "    return 'ran'" + chr(10), encoding="utf-8")
    monkeypatch.setenv("ATLAS_WORKER", "1")
    def forbidden_dispatch(*args, **kwargs):
        raise AssertionError("dispatch occurred after retained close intent")
    monkeypatch.setattr(runtime.WORKER, "run", forbidden_dispatch)
    result = runtime.run_script(str(script), session_id=session_id, timeout=5)
    assert result["not_dispatched"] is True
    assert result["infra_kind"] == "session_closed_before_dispatch"


@pytest.mark.parametrize("close_api", ["handle", "global"])
def test_pending_close_cleanup_runs_when_dispatch_raises(tmp_path, monkeypatch, close_api):
    script = tmp_path / "raise_after_write.py"
    script.write_text("def run(page):" + chr(10) + "    return 'ran'" + chr(10), encoding="utf-8")
    monkeypatch.setenv("ATLAS_WORKER", "1")
    session_id = f"exception-close-{close_api}"
    handle = runtime.SessionHandle(session_id)
    closed = []

    def fake_pool_run(*args, **kwargs):
        if close_api == "handle":
            assert handle.close() is False
        else:
            assert runtime.close_session(session_id) is False
        raise KeyError("result")

    monkeypatch.setattr(runtime.WORKER, "run", fake_pool_run)
    monkeypatch.setattr(runtime.WORKER, "close_session", lambda sid: closed.append(sid) or True)
    with pytest.raises(KeyError, match="result"):
        runtime.run_script(str(script), session_id=session_id, timeout=5)
    assert closed == [session_id]


@pytest.mark.parametrize("payload", [
    {"ok": True},
    {"ok": True, "result": None},
    {"ok": True, "result": []},
    [],
    {"ok": "true"},
    {"ok": True, "cold": True},
    {"ok": False, "cold": None},
    {"ok": False, "browser_connected": "yes"},
    {"ok": False, "cold": True, "result": {"requests": [["POST", "fixture"]]}},
    {"ok": True, "result": {"answer": "already ran"}, "not_dispatched": True},
    {"ok": True, "result": {"answer": "done", "requests": [["POST", "fixture"]],
                            "not_dispatched": True}},
    {"ok": False, "error": []},
    {"ok": False},
    {"ok": False, "error": "x", "result": {}},
    {"ok": False, "error": "x", "not_dispatched": True, "browser_connected": False,
     "requests": [["POST", "fixture"]]},
])
def test_malformed_worker_reply_is_protocol_error_not_replay(payload, monkeypatch):
    worker = runtime._Worker()
    worker.p = SimpleNamespace(
        poll=lambda: None,
        stdin=SimpleNamespace(write=lambda value: None, flush=lambda: None),
    )
    worker.q = SimpleNamespace(get=lambda timeout: json.dumps(payload))
    killed = []
    monkeypatch.setattr(worker, "kill", lambda: killed.append(True))
    result = worker.run("x.py", {}, 5)
    assert result["infra_kind"] == "worker_protocol_error"
    assert result["requests_lost"] is True
    assert killed == [True]


def test_valid_cold_worker_reply_is_the_only_replay_sentinel(monkeypatch):
    worker = runtime._Worker()
    worker.p = SimpleNamespace(
        poll=lambda: None,
        stdin=SimpleNamespace(write=lambda value: None, flush=lambda: None),
    )
    worker.q = SimpleNamespace(get=lambda timeout: json.dumps({"ok": False, "cold": True}))
    killed = []
    monkeypatch.setattr(worker, "kill", lambda: killed.append(True))
    assert worker.run("x.py", {}, 5) is None
    assert killed == []



def test_valid_failure_worker_reply_is_not_protocol_error(monkeypatch):
    worker = runtime._Worker()
    worker.p = SimpleNamespace(
        poll=lambda: None,
        stdin=SimpleNamespace(write=lambda value: None, flush=lambda: None),
    )
    worker.q = SimpleNamespace(get=lambda timeout: json.dumps({"ok": False, "error": "script failed"}))
    killed = []
    monkeypatch.setattr(worker, "kill", lambda: killed.append(True))
    result = worker.run("x.py", {}, 5)
    assert result["error"] == "script failed"
    assert "infra_kind" not in result
    assert killed == []


def test_valid_predispatch_disconnect_reply_preserves_not_dispatched(monkeypatch):
    worker = runtime._Worker()
    worker.p = SimpleNamespace(
        poll=lambda: None,
        stdin=SimpleNamespace(write=lambda value: None, flush=lambda: None),
    )
    payload = {"ok": False, "error": "INFRA_BROWSER_DISCONNECTED", "browser_connected": False,
               "not_dispatched": True, "requests": []}
    worker.q = SimpleNamespace(get=lambda timeout: json.dumps(payload))
    killed = []
    monkeypatch.setattr(worker, "kill", lambda: killed.append(True))
    result = worker.run("x.py", {}, 5)
    assert result["not_dispatched"] is True
    assert result["requests"] == []
    assert result["infra_kind"] == "browser_disconnected_before_run"
    assert killed == []



def test_post_run_browser_disconnect_marker_is_valid_metadata(monkeypatch):
    worker = runtime._Worker()
    worker.p = SimpleNamespace(
        poll=lambda: None,
        stdin=SimpleNamespace(write=lambda value: None, flush=lambda: None),
    )
    payload = {"ok": True, "result": {"answer": "done"}, "browser_connected": False}
    worker.q = SimpleNamespace(get=lambda timeout: json.dumps(payload))
    killed = []
    monkeypatch.setattr(worker, "kill", lambda: killed.append(True))
    result = worker.run("x.py", {}, 5)
    assert result["answer"] == "done"
    assert result["browser_connected"] is False
    assert killed == []



def test_duplicate_worker_reply_keys_are_protocol_error(monkeypatch):
    worker = runtime._Worker()
    worker.p = SimpleNamespace(
        poll=lambda: None,
        stdin=SimpleNamespace(write=lambda value: None, flush=lambda: None),
    )
    raw = ('{"ok":false,"error":"INFRA_BROWSER_DISCONNECTED","browser_connected":false,'
           '"not_dispatched":true,"requests":[["POST","fixture"]],"requests":[]}')
    worker.q = SimpleNamespace(get=lambda timeout: raw)
    killed = []
    monkeypatch.setattr(worker, "kill", lambda: killed.append(True))
    result = worker.run("x.py", {}, 5)
    assert result["infra_kind"] == "worker_protocol_error"
    assert result["requests_lost"] is True
    assert killed == [True]
