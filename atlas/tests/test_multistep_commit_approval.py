"""Multi-step wizard commits: intermediate navigation is allowed, irreversible commits require a
single-use approval bound to the exact live page state. Fully offline against a local HTTP server."""
import contextlib
import hashlib
import http.server
import json
import threading
import urllib.parse
from collections import Counter

import pytest

from atlas import compiled, rt, scriptgen, store


class _WizardState:
    def __init__(self):
        self.price = "$49.99"
        self._posts = Counter()
        self._lock = threading.Lock()

    def post(self, path):
        with self._lock:
            self._posts[path] += 1

    def posts(self, path):
        with self._lock:
            return self._posts[path]


def _page_html(title, body):
    return (f"<!doctype html><html><head><title>{title}</title></head><body><main>{body}</main></body></html>"
            .encode())


def _handler(state):
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def send_html(self, html, status=200):
            self.send_response(status)
            self.send_header("content-type", "text/html; charset=utf-8")
            self.send_header("cache-control", "no-store")
            self.end_headers()
            self.wfile.write(html)

        def step1(self):
            self.send_html(_page_html("Step 1", """
<h1>Step 1: Traveller</h1>
<form method="post" action="/step1">
  <label>Name <input id="name" name="name"></label>
  <button type="submit">Next</button>
</form>"""))

        def step2(self):
            self.send_html(_page_html("Step 2", """
<h1>Step 2: Seat</h1>
<form method="post" action="/step2">
  <label>Seat <select id="seat" name="seat">
    <option value="aisle">Aisle</option><option value="window">Window</option>
  </select></label>
  <button type="submit">Continue</button>
</form>"""))

        def details_saved(self):
            self.send_html(_page_html("Details saved", """
<h1>Details saved</h1>
<p>Your traveller and seat choices are ready.</p>
<a href="/review">Review Order</a>"""))

        def review(self):
            self.send_html(_page_html("Review Order", f"""
<h1>Review Order</h1>
<p>Flight LF123, one window seat.</p>
<p>Total: <strong>{state.price}</strong></p>
<label>Recipient <input id="recipient" name="recipient" value="Ada Lovelace" readonly></label>
<form method="post" action="/purchase">
  <input type="hidden" name="offer" value="LF123">
  <button id="purchase" type="submit">Purchase Flight</button>
</form>
<form method="post" action="/purchase">
  <button id="delete" type="submit">Delete Booking</button>
</form>"""))

        def success(self):
            self.send_html(_page_html("Purchase complete", """
<h1>Purchase complete</h1><p id="status">PAID</p>"""))

        def route_get(self):
            path = urllib.parse.urlsplit(self.path).path
            if path == "/":
                self.step1()
            elif path == "/step2":
                self.step2()
            elif path == "/review":
                self.review()
            elif path == "/success":
                self.success()
            else:
                self.send_html(_page_html("Missing", "<h1>Missing</h1>"), 404)

        def do_GET(self):
            self.route_get()

        def do_POST(self):
            path = urllib.parse.urlsplit(self.path).path
            length = int(self.headers.get("content-length") or 0)
            self.rfile.read(length)
            state.post(path)
            if path == "/step1":
                self.step2()
            elif path == "/step2":
                self.details_saved()
            elif path == "/purchase":
                self.success()
            else:
                self.send_html(_page_html("Missing", "<h1>Missing</h1>"), 404)

    return Handler


@pytest.fixture()
def wizard_server():
    state = _WizardState()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _handler(state))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    state.base = f"http://127.0.0.1:{server.server_port}"
    yield state
    server.shutdown()
    thread.join()
    server.server_close()


@pytest.fixture(scope="module")
def browser():
    pw = pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as p:
        b = p.chromium.launch(headless=True)
        yield b
        b.close()


def _complete_wizard(page, base, target="Purchase Flight", twice=False):
    rt.goto(page, base + "/")
    page.fill("#name", "Ada Lovelace")
    page.get_by_role("button", name="Next").click()
    page.select_option("#seat", "window")
    page.get_by_role("button", name="Continue").click()
    page.get_by_role("link", name="Review Order").click()
    page.get_by_role("button", name=target).click()
    with contextlib.suppress(Exception):
        page.wait_for_load_state("networkidle", timeout=5000)
    if twice:
        rt.goto(page, base + "/review")
        page.get_by_role("button", name="Purchase Flight").click()
        with contextlib.suppress(Exception):
            page.wait_for_load_state("networkidle", timeout=5000)
    return page.locator("body").inner_text()


def _run_wizard(browser, server, **kwargs):
    return rt.run_in_browser(browser, lambda page: _complete_wizard(page, server.base, **kwargs))


def _pending(browser, server):
    out = _run_wizard(browser, server)
    assert out["error"] and out["error"].startswith("COMMIT_BLOCKED")
    return out["pending_approval"]


def test_multistep_wizard_reaches_review_and_blocks_purchase_flight(browser, wizard_server):
    out = _run_wizard(browser, wizard_server)

    assert wizard_server.posts("/step1") == 1
    assert wizard_server.posts("/step2") == 1
    assert wizard_server.posts("/purchase") == 0
    assert out["answer"] is None
    assert out["error"].startswith("COMMIT_BLOCKED")
    pending = out["pending_approval"]
    assert pending["action_kind"] == "purchase"
    assert pending["target_label"] == "Purchase Flight"
    assert pending["url"] == wizard_server.base + "/review"
    assert re_full_sha256(pending["page_state_sha"])
    assert "Purchase Flight" in pending["summary"] and wizard_server.price in pending["summary"]


def re_full_sha256(value):
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def test_state_bound_approval_allows_exact_matching_commit(browser, wizard_server):
    pending = _pending(browser, wizard_server)
    token = rt.approve_commit(pending)

    out = rt.run_in_browser(browser, lambda page: _complete_wizard(page, wizard_server.base), approval=token)

    assert out["error"] is None
    assert wizard_server.posts("/purchase") == 1
    assert "PAID" in (out["answer"] or "") or "PAID" in (out.get("final_text") or "")


def test_state_bound_approval_rejects_price_or_state_change(browser, wizard_server):
    pending = _pending(browser, wizard_server)
    token = rt.approve_commit(pending)
    wizard_server.price = "$149.99"

    out = rt.run_in_browser(browser, lambda page: _complete_wizard(page, wizard_server.base), approval=token)

    assert out["answer"] is None
    assert out["error"].startswith("APPROVAL_STATE_MISMATCH")
    assert wizard_server.posts("/purchase") == 0


def test_state_bound_approval_rejects_wrong_target_or_second_commit(browser, wizard_server):
    pending = _pending(browser, wizard_server)

    wrong = rt.run_in_browser(browser, lambda page: _complete_wizard(page, wizard_server.base, target="Delete Booking"),
                              approval=rt.approve_commit(pending))
    assert wrong["error"].startswith("APPROVAL_STATE_MISMATCH")
    assert wizard_server.posts("/purchase") == 0

    twice = rt.run_in_browser(browser, lambda page: _complete_wizard(page, wizard_server.base, twice=True),
                              approval=rt.approve_commit(pending))
    assert twice["answer"] is None
    assert "COMMIT_BLOCKED" in twice["error"] or "APPROVAL" in twice["error"]
    assert wizard_server.posts("/purchase") == 1

    token = rt.approve_commit(pending)
    first = rt.run_in_browser(browser, lambda page: _complete_wizard(page, wizard_server.base), approval=token)
    assert first["error"] is None and wizard_server.posts("/purchase") == 2
    again = rt.run_in_browser(browser, lambda page: _complete_wizard(page, wizard_server.base), approval=token)
    assert again["error"].startswith("APPROVAL_TOKEN_USED")
    assert wizard_server.posts("/purchase") == 2


def _wizard_script(base):
    return f"""def run(page, params):
    goto(page, {base!r} + '/')
    page.fill('#name', 'Ada Lovelace')
    page.get_by_role('button', name='Next').click()
    page.select_option('#seat', 'window')
    page.get_by_role('button', name='Continue').click()
    page.get_by_role('link', name='Review Order').click()
    commit_with_approval(page, page.get_by_role('button', name='Purchase Flight'))
    page.wait_for_load_state('networkidle', timeout=5000)
    return page.locator('body').inner_text()
"""


def test_approval_token_is_never_persisted_in_script_or_replay(browser, wizard_server, tmp_path, monkeypatch):
    site = "127.0.0.1"
    task = "Complete the flight purchase wizard"
    monkeypatch.setattr(store, "DB", tmp_path / "approval.db")
    monkeypatch.setattr(store, "DB_URL", None)
    monkeypatch.setattr(scriptgen, "OUT", tmp_path / "generated")
    code = _wizard_script(wizard_server.base)
    scriptgen.guard(code, task)
    path = scriptgen.write_file(site, task, code, 1)
    before = hashlib.sha256(path.read_bytes()).hexdigest()

    first = scriptgen.execute(path, key=site, params={})
    assert first["error"].startswith("COMMIT_BLOCKED")
    pending = first["pending_approval"]
    token = rt.approve_commit(pending)
    approved = scriptgen.execute(path, key=site, params={}, approval=token)
    assert approved["error"] is None
    assert wizard_server.posts("/purchase") == 1

    monkeypatch.setenv("ATLAS_WORKER", "0")
    monkeypatch.setenv("ATLAS_APPROVAL_JSON", json.dumps({**pending, "token_id": "forged-transport"}))
    forged = scriptgen.execute(path, key=site, params={})
    assert forged["error"].startswith("COMMIT_BLOCKED")
    assert wizard_server.posts("/purchase") == 1
    monkeypatch.delenv("ATLAS_APPROVAL_JSON")
    cold = scriptgen.execute(path, key=site, params={}, approval=rt.approve_commit(pending))
    assert cold["error"] is None
    assert wizard_server.posts("/purchase") == 2

    key = store.save_shape(site, "complete flight purchase", None, {}, str(path), {}, task)
    store.index_task(site, task, key, {}, {})
    entry, why = compiled.build(scriptgen._code_of(str(path)), approved.get("final_url") or "", "PAID",
                                requests=approved.get("requests"), params={})
    assert entry is None, why
    commit_only = ("def run(page, params):\n"
                   "    commit_with_approval(page, page.get_by_role('button', name='Purchase Flight'))\n")
    entry, why = compiled.build(commit_only, approved.get("final_url") or wizard_server.base + "/success", "PAID", wide=True)
    assert entry is None and "commit_with_approval" in why

    rows = store.conn().execute(
        "SELECT code, path FROM shapes UNION ALL SELECT params_json, shape_key FROM task_index").fetchall()
    blob = path.read_text(encoding="utf-8") + "\n" + json.dumps(rows)
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    assert token.token_id not in blob
    assert pending["page_state_sha"] not in blob
    assert store.conn().execute("SELECT COUNT(*) FROM compiled").fetchone()[0] == 0


def test_static_guard_keeps_plain_commit_clicks_and_helper_shadowing_blocked():
    with pytest.raises(scriptgen.GuardError, match="never confirm"):
        scriptgen.guard("def run(page, params):\n    page.get_by_role('button', name='Purchase Flight').click()\n")
    shadow = ("def run(page, params):\n"
              "    def commit_with_approval(page, target):\n"
              "        return target.click()\n"
              "    commit_with_approval(page, page.get_by_role('button', name='Purchase Flight'))\n")
    with pytest.raises(scriptgen.GuardError):
        scriptgen.guard(shadow)
    scriptgen.guard("def run(page, params):\n"
                    "    commit_with_approval(page, page.get_by_role('button', name='Purchase Flight'))\n")
