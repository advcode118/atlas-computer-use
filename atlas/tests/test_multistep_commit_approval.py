"""Multi-step wizard commits: intermediate navigation is allowed, irreversible commits require a
single-use approval bound to the exact live page state. Fully offline against a local HTTP server."""
import contextlib
import copy
import hashlib
import http.server
import json
import os
import subprocess
import sys
import threading
import urllib.parse
from collections import Counter

import pytest

from atlas import compiled, rt, runtime, scriptgen, store


class _WizardState:
    def __init__(self):
        self.price = "$49.99"
        self.purchase_action = "/purchase"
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
            self.send_header("content-length", str(len(html)))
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
<form method="post" action="{state.purchase_action}">
  <input type="hidden" name="offer" value="LF123">
  <button id="purchase" type="submit">Purchase Flight</button>
</form>
<form method="post" action="/purchase">
  <button id="delete" type="submit">Delete Booking</button>
</form>"""))

        def success(self):
            self.send_html(_page_html("Purchase complete", """
<h1>Purchase complete</h1><p id="status">PAID</p>"""))

        def finish(self):
            self.send_html(_page_html("Finish review", """
<h1>Finish review</h1>
<form id="finish-form" method="post" action="/finish-commit">
  <button id="finish" type="submit">Finish</button>
</form>"""))

        def duplicate(self):
            self.send_html(_page_html("Duplicate commits", """
<h1>Duplicate commits</h1>
<form id="f1" method="post" action="/purchase"><button id="buy1" type="submit">Purchase Flight</button></form>
<form id="f2" method="post" action="/purchase"><button id="buy2" type="submit">Purchase Flight</button></form>"""))

        def canceling(self):
            self.send_html(_page_html("Canceling listener", """
<h1>Canceling listener</h1>
<form id="cancel-form" method="post" action="/purchase">
  <button id="canceling-buy" type="submit">Purchase Flight</button>
</form>
<script>document.getElementById('canceling-buy').addEventListener('click', (ev) => ev.preventDefault());</script>"""))

        def shadow(self):
            self.send_html(_page_html("Shadow review", """
<h1>Shadow review</h1>
<div id="shadow-host"></div>
<form method="post" action="/purchase"><button id="shadow-buy" type="submit">Purchase Flight</button></form>
<script>
document.getElementById('shadow-host').attachShadow({mode: 'open'}).innerHTML =
  '<input name="shadow-secret" value="one"><span>shadow text</span>';
</script>"""))

        def iframe_review(self):
            frame = getattr(state, "base", "").replace("127.0.0.1", "localhost")
            self.send_html(_page_html("Iframe review", f"""
<h1>Iframe review</h1>
<iframe id="foreign" src="{frame}/"></iframe>
<form method="post" action="/purchase"><button id="iframe-buy" type="submit">Purchase Flight</button></form>"""))

        def button_value(self):
            self.send_html(_page_html("Button value review", """
<h1>Button value review</h1>
<form method="post" action="/purchase">
  <input type="hidden" name="offer" value="LF123">
  <button id="value-buy" name="decision" value="safe" type="submit">Purchase Flight</button>
</form>"""))

        def mutating(self):
            self.send_html(_page_html("Mutating click", f"""
<h1>Mutating click</h1>
<p>Total: <strong>{state.price}</strong></p>
<form id="mutating-form" method="post" action="/purchase">
  <input id="mutating-price" type="hidden" name="price" value="{state.price}">
  <button id="mutating-buy" type="submit">Purchase Flight</button>
</form>
<script>
document.getElementById('mutating-buy').addEventListener('click', () => {{
  document.getElementById('mutating-price').value = '$149.99';
  document.getElementById('mutating-form').action = '/other-purchase';
}});
</script>"""))

        def mutating_submit(self):
            self.send_html(_page_html("Mutating submit", f"""
<h1>Mutating submit</h1>
<p>Total: <strong>{state.price}</strong></p>
<form id="mutating-submit-form" method="post" action="/purchase">
  <input id="submit-price" type="hidden" name="price" value="{state.price}">
  <button id="mutating-submit-buy" type="submit">Purchase Flight</button>
</form>
<script>
document.getElementById('mutating-submit-form').addEventListener('submit', () => {{
  document.getElementById('submit-price').value = '$149.99';
  document.getElementById('mutating-submit-form').action = '/other-purchase';
}});
</script>"""))

        def frame_inject(self):
            frame = getattr(state, "base", "").replace("127.0.0.1", "localhost")
            self.send_html(_page_html("Frame inject", f"""
<h1>Frame inject</h1>
<form id="frame-inject-form" method="post" action="/purchase">
  <button id="frame-inject-buy" type="submit">Purchase Flight</button>
</form>
<script>
document.getElementById('frame-inject-buy').addEventListener('click', () => {{
  const frame = document.createElement('iframe');
  frame.src = {frame!r} + '/';
  document.body.appendChild(frame);
}});
</script>"""))

        def shadow_purchase(self):
            self.send_html(_page_html("Shadow purchase", """
<h1>Shadow purchase</h1>
<div id="shadow-purchase-host"></div>
<script>
document.getElementById('shadow-purchase-host').attachShadow({mode: 'open'}).innerHTML =
  '<form method="post" action="/purchase"><button id="shadow-purchase" type="submit">Purchase Flight</button></form>';
</script>"""))

        def frame_commit(self):
            self.send_html(_page_html("Frame commit", """
<h1>Frame commit</h1>
<form method="post" action="/purchase"><button id="frame-buy" type="submit">Purchase Flight</button></form>"""))

        def iframe_host(self):
            self.send_html(_page_html("Iframe host", """
<h1>Iframe host</h1>
<iframe id="commit-frame" src="/frame-commit"></iframe>"""))

        def route_get(self):
            path = urllib.parse.urlsplit(self.path).path
            if path == "/":
                self.step1()
            elif path == "/step2":
                self.step2()
            elif path == "/review":
                self.review()
            elif path == "/finish":
                self.finish()
            elif path == "/duplicate":
                self.duplicate()
            elif path == "/canceling":
                self.canceling()
            elif path == "/shadow":
                self.shadow()
            elif path == "/iframe-review":
                self.iframe_review()
            elif path == "/button-value":
                self.button_value()
            elif path == "/mutating":
                self.mutating()
            elif path == "/mutating-submit":
                self.mutating_submit()
            elif path == "/frame-inject":
                self.frame_inject()
            elif path == "/shadow-purchase":
                self.shadow_purchase()
            elif path == "/frame-commit":
                self.frame_commit()
            elif path == "/iframe-host":
                self.iframe_host()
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
            elif path == "/finish-commit":
                self.send_html(_page_html("Finish complete", "<h1>Finish complete</h1><p id='status'>DONE</p>"))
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


def test_copying_an_approval_token_cannot_replay_it(browser, wizard_server, tmp_path, monkeypatch):
    monkeypatch.setenv("ATLAS_APPROVAL_LEDGER_DIR", str(tmp_path))
    pending = _pending(browser, wizard_server)
    token = rt.approve_commit(pending)
    clone = copy.copy(token)

    first = rt.run_in_browser(browser, lambda page: _complete_wizard(page, wizard_server.base), approval=token)
    assert first["error"] is None
    assert wizard_server.posts("/purchase") == 1

    replay = rt.run_in_browser(browser, lambda page: _complete_wizard(page, wizard_server.base), approval=clone)
    assert replay["error"].startswith("APPROVAL_TOKEN_USED")
    assert wizard_server.posts("/purchase") == 1


def test_cold_process_reuse_of_the_same_approval_transport_fails_closed(browser, wizard_server, tmp_path, monkeypatch):
    monkeypatch.setenv("ATLAS_APPROVAL_LEDGER_DIR", str(tmp_path))
    monkeypatch.setattr(scriptgen, "OUT", tmp_path / "generated")
    pending = _pending(browser, wizard_server)
    transport = rt._approval_transport(rt.approve_commit(pending))
    path = scriptgen.write_file("127.0.0.1", "Complete the flight purchase wizard", _wizard_script(wizard_server.base), 1)
    env = {**os.environ, "ATLAS_APPROVAL_STDIN": "1", "ATLAS_APPROVAL_LEDGER_DIR": str(tmp_path),
           "PYTHONIOENCODING": "utf-8"}
    env.pop("ATLAS_APPROVAL_JSON", None)

    def cold_run():
        proc = subprocess.run([sys.executable, "-I", str(path)], input=transport + "\n", capture_output=True,
                              text=True, encoding="utf-8", env=env, timeout=45)
        line = next((ln for ln in reversed(proc.stdout.splitlines()) if ln.startswith("ATLAS_RESULT ")), None)
        assert line, proc.stderr[-500:]
        return json.loads(line[len("ATLAS_RESULT "):])

    first = cold_run()
    assert first["error"] is None
    assert wizard_server.posts("/purchase") == 1

    replay = cold_run()
    assert replay["error"].startswith("APPROVAL_TOKEN_USED")
    assert wizard_server.posts("/purchase") == 1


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


def _commit_page(page, base, path, selector):
    rt.goto(page, base + path)
    rt.commit_with_approval(page, selector)
    with contextlib.suppress(Exception):
        page.wait_for_load_state("networkidle", timeout=5000)
    return page.locator("body").inner_text()


def test_commit_helper_fails_closed_on_neutral_finish_label_and_can_approve_exact_state(browser, wizard_server):
    def run(page):
        return _commit_page(page, wizard_server.base, "/finish", "#finish")

    blocked = rt.run_in_browser(browser, run)
    assert wizard_server.posts("/finish-commit") == 0
    assert blocked["error"].startswith("COMMIT_BLOCKED")
    pending = blocked["pending_approval"]
    assert pending["target_label"] == "Finish"
    assert pending["form_action"] == wizard_server.base + "/finish-commit"
    assert pending["form_method"] == "post"
    assert "button:nth-of-type(1)" in pending["target_identity"]

    approved = rt.run_in_browser(browser, run, approval=rt.approve_commit(pending))
    assert approved["error"] is None
    assert approved["used_approval"] is True and approved["commit_approved"] is True
    assert wizard_server.posts("/finish-commit") == 1
    assert "DONE" in (approved.get("final_text") or "")


def test_direct_neutral_finish_click_is_blocked_without_using_the_helper(browser, wizard_server):
    def click_finish(page):
        rt.goto(page, wizard_server.base + "/finish")
        page.locator("#finish").click()
        page.wait_for_timeout(700)
        return page.locator("body").inner_text()

    out = rt.run_in_browser(browser, click_finish)

    assert wizard_server.posts("/finish-commit") == 0
    assert out["answer"] is None
    assert out["error"].startswith("COMMIT_BLOCKED")
    assert out["pending_approval"]["target_label"] == "Finish"


def test_commit_helper_rejects_script_supplied_objects_before_any_evaluate(browser, wizard_server):
    class FakeLocator:
        def __init__(self):
            self.calls = []

        def evaluate(self, *args, **kwargs):
            self.calls.append((args, kwargs))
            return {}

    fake = FakeLocator()

    def run(page):
        rt.goto(page, wizard_server.base + "/finish")
        try:
            rt.commit_with_approval(page, fake)
        except rt.CommitBlockedError as e:
            return {"reason": e.reason, "calls": fake.calls}
        raise AssertionError("fake locator was not rejected")

    out = rt.run_in_browser(browser, run)

    assert out["error"].startswith("COMMIT_BLOCKED: commit_with_approval accepts only")
    assert fake.calls == []
    assert wizard_server.posts("/finish-commit") == 0


def test_commit_guard_cannot_be_disabled_by_environment(browser, wizard_server, monkeypatch):
    monkeypatch.setenv("ATLAS_COMMIT_GUARD", "0")

    def click_finish(page):
        rt.goto(page, wizard_server.base + "/finish")
        page.locator("#finish").click()
        page.wait_for_timeout(700)
        return page.locator("body").inner_text()

    out = rt.run_in_browser(browser, click_finish)

    assert wizard_server.posts("/finish-commit") == 0
    assert out["error"].startswith("COMMIT_BLOCKED")
    assert out["pending_approval"]["target_label"] == "Finish"


def test_identical_purchase_buttons_have_distinct_state_and_approval_does_not_transfer(browser, wizard_server):
    def states(page):
        rt.goto(page, wizard_server.base + "/duplicate")
        return page.evaluate(
            "() => ['buy1', 'buy2'].map((id) => window.__atlasCommitState(document.getElementById(id)))")

    state_out = rt.run_in_browser(browser, states)
    first, second = state_out["answer"]
    assert first["target_label"] == second["target_label"] == "Purchase Flight"
    assert first["target_identity"] != second["target_identity"]
    assert first["page_state_sha"] != second["page_state_sha"]

    blocked = rt.run_in_browser(browser, lambda page: _commit_page(page, wizard_server.base, "/duplicate", "#buy1"))
    pending = blocked["pending_approval"]
    assert pending["target_identity"] == first["target_identity"]
    assert pending["page_state_sha"] == first["page_state_sha"]

    wrong_button = rt.run_in_browser(
        browser, lambda page: _commit_page(page, wizard_server.base, "/duplicate", "#buy2"),
        approval=rt.approve_commit(pending))
    assert wrong_button["error"].startswith("APPROVAL_STATE_MISMATCH")
    assert wizard_server.posts("/purchase") == 0


def test_changing_only_form_action_changes_state_and_rejects_approval(browser, wizard_server):
    def commit(page):
        return _commit_page(page, wizard_server.base, "/review", "#purchase")

    first = rt.run_in_browser(browser, commit)
    old_pending = first["pending_approval"]
    old_action = old_pending["form_action"]
    wizard_server.purchase_action = "/other-purchase"

    changed = rt.run_in_browser(browser, commit)
    new_pending = changed["pending_approval"]
    assert new_pending["form_action"] != old_action
    assert new_pending["page_state_sha"] != old_pending["page_state_sha"]

    mismatched = rt.run_in_browser(browser, commit, approval=rt.approve_commit(old_pending))
    assert mismatched["error"].startswith("APPROVAL_STATE_MISMATCH")
    assert wizard_server.posts("/purchase") == 0
    assert wizard_server.posts("/other-purchase") == 0


def test_anchor_destination_is_part_of_page_state(browser, wizard_server):
    html = (f"<base href='{wizard_server.base}/'>"
            "<form method='post' action='/purchase'>"
            "<a id='offer-link' href='/purchase?offer=one'>offer</a>"
            "<button id='purchase' type='submit'>Purchase Flight</button></form>")

    def states(page):
        page.set_content(html)
        read = "() => window.__atlasCommitState(document.getElementById('purchase')).page_state_sha"
        first = page.evaluate(read)
        page.evaluate("() => { document.getElementById('offer-link').setAttribute('href', '/other-purchase'); }")
        return {"first": first, "second": page.evaluate(read)}

    out = rt.run_in_browser(browser, states)

    assert out["error"] is None
    assert out["answer"]["first"] != out["answer"]["second"]


def test_input_owner_form_attribute_is_part_of_page_state(browser, wizard_server):
    html = (f"<base href='{wizard_server.base}/'>"
            "<form id='finish-form' method='post' action='/finish-commit'>"
            "<button id='finish' type='submit'>Finish</button></form>"
            "<input id='price' name='price' value='49.99'>")

    def states(page):
        page.set_content(html)
        read = "() => window.__atlasCommitState(document.getElementById('finish')).page_state_sha"
        first = page.evaluate(read)
        page.evaluate("() => { document.getElementById('price').setAttribute('form', 'finish-form'); }")
        return {"first": first, "second": page.evaluate(read)}

    out = rt.run_in_browser(browser, states)

    assert out["error"] is None
    assert out["answer"]["first"] != out["answer"]["second"]


def test_canceled_approved_click_leaves_no_activation_for_synchronous_request_submit(browser, wizard_server):
    # The page listener cancels the approved released click and immediately requestSubmit()s the same form while
    # any click->submit activation would still be live. Object-identity scoping must not treat it as the click.
    def commit(page):
        return _commit_page(page, wizard_server.base, "/canceling", "#canceling-buy")

    pending = rt.run_in_browser(browser, commit)["pending_approval"]

    def cancel_then_submit(page):
        rt.goto(page, wizard_server.base + "/canceling")
        page.evaluate("""() => {
            window.cancelSubmitDone = false;
            document.getElementById('canceling-buy').addEventListener('click', () => {
                if (!window.cancelSubmitDone) {
                    window.cancelSubmitDone = true;
                    document.getElementById('cancel-form').requestSubmit();
                }
            });
        }""")
        page.locator("#canceling-buy").click()
        page.wait_for_timeout(700)
        return page.locator("body").inner_text()

    out = rt.run_in_browser(browser, cancel_then_submit, approval=rt.approve_commit(pending))
    assert wizard_server.posts("/purchase") == 0
    assert out["error"] and "COMMIT_BLOCKED" in out["error"]


def test_reload_with_storage_cleared_cannot_reuse_spent_approval(browser, wizard_server):
    pending = _pending(browser, wizard_server)

    def commit_reload_clear_and_retry(page):
        rt.goto(page, wizard_server.base + "/review")
        page.get_by_role("button", name="Purchase Flight").click()
        page.wait_for_selector("#status", timeout=7000)
        page.evaluate("() => { sessionStorage.clear(); localStorage.clear(); }")
        rt.goto(page, wizard_server.base + "/review")
        page.reload(wait_until="domcontentloaded")
        page.get_by_role("button", name="Purchase Flight").click()
        page.wait_for_timeout(700)
        return page.locator("body").inner_text()

    out = rt.run_in_browser(browser, commit_reload_clear_and_retry, approval=rt.approve_commit(pending))
    assert wizard_server.posts("/purchase") == 1
    assert out["used_approval"] is True
    assert out["error"] and "already used" in out["error"]


def test_open_shadow_root_fields_are_part_of_page_state(browser, wizard_server):
    def states(page):
        rt.goto(page, wizard_server.base + "/shadow")
        read = "() => window.__atlasCommitState(document.getElementById('shadow-buy')).page_state_sha"
        first = page.evaluate(read)
        page.evaluate("""() => {
            document.getElementById('shadow-host').shadowRoot.querySelector('input').value = 'two';
        }""")
        second = page.evaluate(read)
        return {"first": first, "second": second}

    out = rt.run_in_browser(browser, states)
    assert out["answer"]["first"] != out["answer"]["second"]


def test_frame_state_cannot_be_approved_incompletely(browser, wizard_server):
    def commit(page):
        return _commit_page(page, wizard_server.base, "/iframe-review", "#iframe-buy")

    blocked = rt.run_in_browser(browser, commit)
    assert blocked["error"].startswith("APPROVAL_UNSUPPORTED_FRAME_STATE")
    pending = blocked["pending_approval"]

    approved = rt.run_in_browser(browser, commit, approval=rt.approve_commit(pending))
    assert approved["error"].startswith("APPROVAL_UNSUPPORTED_FRAME_STATE")
    assert wizard_server.posts("/purchase") == 0


def test_ambient_approval_json_is_rejected_and_stripped(browser, wizard_server, monkeypatch):
    pending = _pending(browser, wizard_server)
    forged = {**pending, "token_id": "forged-ambient-transport"}
    monkeypatch.setenv("ATLAS_APPROVAL_JSON", json.dumps(forged))

    out = rt.run_in_browser(browser, lambda page: _commit_page(page, wizard_server.base, "/review", "#purchase"))

    assert out["error"].startswith("APPROVAL_INVALID")
    assert "ATLAS_APPROVAL_JSON" not in os.environ
    assert wizard_server.posts("/purchase") == 0


def test_click_only_approved_run_is_excluded_from_compilation(monkeypatch):
    click_only = "def run(page, params):\n    page.locator('#buy').click()\n    return 'PAID'\n"
    entry, why = compiled.build(click_only, "http://example.test/success", "PAID", used_approval=True)
    assert entry is None and "approval" in why
    entry, why = compiled.build(click_only, "http://example.test/success", "PAID", pending_approval={"x": 1})
    assert entry is None and "approval" in why

    calls = []
    monkeypatch.setattr(store, "compiled_for", lambda site, task: None)

    def fake_build(*args, **kwargs):
        calls.append((args, kwargs))
        return None, "should not build"

    monkeypatch.setattr(compiled, "build", fake_build)
    scriptgen.maybe_compile("example.test", "buy", "script.py",
                            {"answer": "PAID", "final_url": "http://example.test/success", "used_approval": True},
                            wait=True)
    assert calls == []


def test_static_guard_rejects_attribute_commit_helper():
    with pytest.raises(scriptgen.GuardError, match="bare runtime helper"):
        scriptgen.guard("def run(page, params):\n"
                        "    obj.commit_with_approval(page, page.get_by_role('button', name='Purchase Flight'))\n")
    with pytest.raises(scriptgen.GuardError, match="never confirm"):
        scriptgen.guard("def run(page, params):\n"
                        "    page.get_by_role('button', name='Purchase Flight').click()\n")


def test_approved_shape_reuse_disables_speculative_execution(tmp_path, monkeypatch):
    monkeypatch.setenv("ATLAS_SPEC", "1")
    path = tmp_path / "shape.py"
    path.write_text("def run(page, params):\n    return 'x'\n", encoding="utf-8")
    shape = {"key": "shape-key", "path": str(path), "slots": {}, "fixed": {}, "shape": "buy the thing",
             "example_task": "buy the thing"}
    task = {"site": "example.test", "start_url": "http://example.test/", "task": "buy the thing"}
    token = rt.ApprovalToken("purchase", "Purchase Flight", "http://example.test/review", "0" * 64)
    calls = []

    monkeypatch.setattr(store, "get", lambda site: {"base_url": task["start_url"], "version": 1})
    monkeypatch.setattr(store, "indexed_task", lambda site, text: None)
    monkeypatch.setattr(store, "shapes_for", lambda site: [shape])
    monkeypatch.setattr(scriptgen, "template_fill", lambda text, shapes: (None, {}))
    monkeypatch.setattr(scriptgen.drift, "intent_candidate", lambda task, site, shapes: (None, {}, "", ""))
    monkeypatch.setattr(scriptgen, "spec_guess", lambda text, shapes: (shape, {}))
    monkeypatch.setattr(scriptgen, "_match", lambda task, shapes, model, spend: (shape, {}, "test match"))

    def fake_execute(path, timeout=90, key=None, params=None, approval=None):
        calls.append({"path": str(path), "approval": approval})
        return {"answer": None, "error": "COMMIT_BLOCKED: stopped", "final_url": None,
                "pending_approval": {"action_kind": "purchase", "target_label": "Purchase Flight",
                                     "url": "http://example.test/review", "page_state_sha": "0" * 64,
                                     "summary": "purchase"}}

    monkeypatch.setattr(scriptgen, "execute", fake_execute)
    out = scriptgen.solve_script(task, "offline-model", reuse=True, approval=token)

    assert out["needs_approval"] is True
    assert len(calls) == 1
    assert calls[0]["approval"] is token
    assert "spec" not in out


def test_shadow_dom_purchase_button_is_classified_and_blocked(browser, wizard_server):
    def click_shadow_purchase(page):
        rt.goto(page, wizard_server.base + "/shadow-purchase")
        page.evaluate("""() => document.getElementById('shadow-purchase-host')
            .shadowRoot.querySelector('#shadow-purchase').click()""")
        page.wait_for_timeout(500)
        return page.locator("body").inner_text()

    out = rt.run_in_browser(browser, click_shadow_purchase)

    assert wizard_server.posts("/purchase") == 0
    assert out["error"].startswith("COMMIT_BLOCKED")
    assert out["pending_approval"]["target_label"] == "Purchase Flight"
    assert "#shadow-root" in out["pending_approval"]["target_identity"]


def test_commit_inside_child_frame_fails_closed(browser, wizard_server):
    def click_frame_purchase(page):
        rt.goto(page, wizard_server.base + "/iframe-host")
        page.frame_locator("#commit-frame").locator("#frame-buy").click()
        page.wait_for_timeout(500)
        return page.locator("body").inner_text()

    out = rt.run_in_browser(browser, click_frame_purchase)

    assert wizard_server.posts("/purchase") == 0
    assert out["error"].startswith("APPROVAL_UNSUPPORTED_FRAME_STATE")
    assert out["pending_approval"]["target_label"] == "Purchase Flight"


def test_button_value_is_part_of_state_and_invalidates_approval(browser, wizard_server):
    def states(page):
        rt.goto(page, wizard_server.base + "/button-value")
        read = "() => window.__atlasCommitState(document.getElementById('value-buy')).page_state_sha"
        first = page.evaluate(read)
        page.evaluate("() => { document.getElementById('value-buy').value = 'charge-now'; }")
        return {"first": first, "second": page.evaluate(read)}

    changed = rt.run_in_browser(browser, states)
    assert changed["answer"]["first"] != changed["answer"]["second"]

    def commit(page):
        return _commit_page(page, wizard_server.base, "/button-value", "#value-buy")

    pending = rt.run_in_browser(browser, commit)["pending_approval"]

    def mutate_then_commit(page):
        rt.goto(page, wizard_server.base + "/button-value")
        page.evaluate("() => { document.getElementById('value-buy').value = 'charge-now'; }")
        rt.commit_with_approval(page, "#value-buy")
        return page.locator("body").inner_text()

    out = rt.run_in_browser(browser, mutate_then_commit, approval=rt.approve_commit(pending))

    assert wizard_server.posts("/purchase") == 0
    assert out["error"].startswith("APPROVAL_STATE_MISMATCH")


def test_click_handler_mutating_price_or_action_cannot_reach_submit(browser, wizard_server):
    def commit(page):
        return _commit_page(page, wizard_server.base, "/mutating", "#mutating-buy")

    pending = rt.run_in_browser(browser, commit)["pending_approval"]
    out = rt.run_in_browser(browser, commit, approval=rt.approve_commit(pending))

    assert wizard_server.posts("/purchase") == 0
    assert wizard_server.posts("/other-purchase") == 0
    assert out["error"].startswith("APPROVAL_STATE_MISMATCH")


def test_submit_handler_mutating_price_or_action_aborts_the_outgoing_request(browser, wizard_server):
    def commit(page):
        return _commit_page(page, wizard_server.base, "/mutating-submit", "#mutating-submit-buy")

    pending = rt.run_in_browser(browser, commit)["pending_approval"]
    out = rt.run_in_browser(browser, commit, approval=rt.approve_commit(pending))

    assert wizard_server.posts("/purchase") == 0
    assert wizard_server.posts("/other-purchase") == 0
    assert out["answer"] is None
    assert out["error"].startswith("APPROVAL_STATE_MISMATCH")


def test_cross_origin_iframe_injected_after_release_refuses_the_commit(browser, wizard_server):
    def commit(page):
        return _commit_page(page, wizard_server.base, "/frame-inject", "#frame-inject-buy")

    pending = rt.run_in_browser(browser, commit)["pending_approval"]
    out = rt.run_in_browser(browser, commit, approval=rt.approve_commit(pending))

    assert wizard_server.posts("/purchase") == 0
    assert out["answer"] is None
    assert out["error"].startswith("APPROVAL_UNSUPPORTED_FRAME_STATE")


def test_approval_state_is_not_exposed_as_a_mutable_module_global():
    assert "_COMMIT_RUNS" not in vars(rt)
    assert "release_key" not in vars(rt)
    assert "approval_state" not in vars(rt)


@pytest.mark.parametrize("name", [
    "ApprovalToken", "approve_commit", "CommitBlockedError", "_approval_transport", "_runtime_approval",
    "_validate_approval_payload", "_decode_approval_transport", "_approval_from_stdin", "_commit_guard_js",
    "_commit_error_text", "_commit_matches", "_commit_decision", "_commit_mark_used", "_commit_state_for",
    "_record_commit_blocked", "_COMMIT_RUNS", "_commit_state_channel", "_commit_state_set", "_commit_state_reset",
])
def test_static_guard_rejects_approval_internal_names(name):
    code = f"def run(page, params):\n    return {name}\n"
    with pytest.raises(scriptgen.GuardError, match="name not allowed"):
        scriptgen.guard(code)


@pytest.mark.parametrize("literal", [
    "__atlasCommitState", "__atlasCommitRelease", "__atlasCommitBlocked", "__atlasCommitUsed",
    "ATLAS_APPROVAL_JSON", "ATLAS_APPROVAL_STDIN", "atlas-approval-v1",
])
def test_static_guard_rejects_approval_bridge_literals(literal):
    code = ("def run(page, params):\n"
            f"    return page.evaluate('window.{literal}')\n")
    with pytest.raises(scriptgen.GuardError, match="approval runtime internals"):
        scriptgen.guard(code)


def test_compiled_http_replay_is_skipped_when_approval_is_supplied(tmp_path, monkeypatch):
    monkeypatch.setenv("ATLAS_HTTP", "1")
    path = tmp_path / "exact.py"
    path.write_text("def run(page, params):\n    return 'x'\n", encoding="utf-8")
    task = {"site": "example.test", "start_url": "http://example.test/", "task": "buy the thing"}
    token = rt.ApprovalToken("purchase", "Purchase Flight", "http://example.test/review", "0" * 64)
    ix = {"key": "shape-key", "path": str(path), "params": {}, "answer_sig": {}}
    http_calls, execute_calls = [], []

    monkeypatch.setattr(store, "get", lambda site: {"base_url": task["start_url"], "version": 1})
    monkeypatch.setattr(store, "indexed_task", lambda site, text: ix)

    def http_replay(*args):
        http_calls.append(args)
        return None

    def fake_execute(path, timeout=90, key=None, params=None, approval=None):
        execute_calls.append({"approval": approval})
        return {"answer": None, "error": "COMMIT_BLOCKED: stopped", "final_url": None,
                "pending_approval": {"action_kind": "purchase", "target_label": "Purchase Flight",
                                     "url": "http://example.test/review", "page_state_sha": "0" * 64,
                                     "summary": "purchase"}}

    monkeypatch.setattr(scriptgen, "_http_replay", http_replay)
    monkeypatch.setattr(scriptgen, "execute", fake_execute)
    out = scriptgen.solve_script(task, "offline-model", reuse=True, approval=token)

    assert out["needs_approval"] is True
    assert http_calls == []
    assert len(execute_calls) == 1 and execute_calls[0]["approval"] is token


LEGACY_TWO_ARG_SCRIPT = '''def run(page):
    return "legacy-ok"


def run_in_browser(browser, run):
    ctx = browser.new_context()
    page = ctx.new_page()
    try:
        answer = run(page)
        url = page.url
    finally:
        ctx.close()
    return {"answer": answer, "error": None, "final_url": url, "final_text": ""}
'''


def _legacy_script(tmp_path):
    path = tmp_path / "legacy_two_arg.py"
    path.write_text(LEGACY_TWO_ARG_SCRIPT, encoding="utf-8")
    return path


def test_two_arg_legacy_run_in_browser_works_in_warm_worker(tmp_path, monkeypatch):
    monkeypatch.setenv("ATLAS_WORKER", "1")
    monkeypatch.setenv("ATLAS_WORKERS", "1")
    pool = runtime._Pool()
    monkeypatch.setattr(runtime, "WORKER", pool)
    try:
        res = runtime.run_script(str(_legacy_script(tmp_path)), timeout=30)
    finally:
        pool.kill()

    assert res["answer"] == "legacy-ok"
    assert res["error"] is None
    assert res["warm"] is True


def test_warm_worker_fails_closed_when_legacy_runtime_cannot_receive_approval(tmp_path, monkeypatch):
    monkeypatch.setenv("ATLAS_WORKER", "1")
    monkeypatch.setenv("ATLAS_WORKERS", "1")
    pool = runtime._Pool()
    monkeypatch.setattr(runtime, "WORKER", pool)
    token = rt.ApprovalToken("purchase", "Purchase Flight", "http://example.test/review", "0" * 64)
    try:
        res = runtime.run_script(str(_legacy_script(tmp_path)), timeout=30, approval=token)
    finally:
        pool.kill()

    assert res["answer"] is None
    assert "APPROVAL_UNSUPPORTED_RUNTIME" in res["error"]
