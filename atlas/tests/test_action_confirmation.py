"""Offline human-confirmed action tests: exact mutation counts on a local server, real Chromium, no model spend."""
import http.server
import json
import threading
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import sync_playwright

from atlas import compiled, rt, runtime, scriptgen, store
from atlas.approval import approve_action


class ActionHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def html(self, body, status=200):
        data = ("<html><head><title>Action shop</title></head><body><main>" + body + "</main></body></html>").encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = urlsplit(self.path).path
        if path in ("/add_to_cart", "/cart/add", "/logout"):
            self.server.counts[path] = self.server.counts.get(path, 0) + 1
        if path == "/":
            self.html("""
<h1>Shop</h1><div id='count'>0</div>
<button id='add1' onclick="fetch('/cart/add?id=1',{method:'POST'}).then(()=>count.textContent=+count.textContent+1)">Add to cart</button>
<button id='add2' onclick="fetch('/cart/add?id=2',{method:'POST'}).then(()=>count.textContent=+count.textContent+1)">Add to cart</button>
""")
        elif path == "/cart":
            self.html("""
<h1>Cart</h1><form method='post' action='/cart/update'><input type='hidden' name='csrf' value='csrf-secret'><input name='qty' value='1'>
<button id='update' type='submit'>Update cart</button></form>
""")
        elif path == "/post-form":
            self.html("""
<h1>Filter</h1><form method='post' action='/filter.aspx'><input id='fq' name='q' value='boots'>
<button id='apply' type='submit'>Apply filter</button></form>
""")
        elif path == "/dependent-select":
            self.html("""
<h1>Quotes</h1><form method='post' action='/filter.aspx'><select id='author' name='author' onchange='this.form.submit()'>
<option value=''>Choose</option><option value='einstein'>Albert Einstein</option><option value='neruda'>Pablo Neruda</option>
</select></form>
""")
        elif path == "/login":
            invalid = parse_qs(urlsplit(self.path).query).get("invalid") == ["1"]
            notice = "<p id='login-message'>Your password is invalid!</p>" if invalid else ""
            self.html(f"""
<h1>Sign in</h1>{notice}<form method='post' action='/login'>
<input id='user' name='username' value=''><input id='password' type='password' name='password' value=''>
<button id='login-button' type='submit'>Log in</button></form>
""")
        elif path == "/checkout":
            self.html("""
<h1>Review</h1><button id='checkout'>Checkout</button><button id='pay'>Pay Now</button>
<button id='purchase'>Purchase Flight</button><button id='order'>Place Order</button>
""")
        elif path == "/search":
            q = parse_qs(urlsplit(self.path).query).get("q", [""])[0]
            self.html(f"""
<h1>Search</h1><form method='GET' action='/search'><input id='sq' name='q' value='{q}'>
<button id='search-button' type='submit'>Search</button></form><p id='results'>Results for {q}</p>
""")
        elif path == "/drift":
            self.html("""
<h1>Drifting shop</h1><button id='add1' onclick="fetch('/cart/add?id=1',{method:'POST'})">Add to cart</button>
""")
        else:
            self.html("<h1>missing</h1>", status=404)

    def do_POST(self):
        path = urlsplit(self.path).path
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        self.server.counts[path] = self.server.counts.get(path, 0) + 1
        if path == "/cart/add":
            self.html("<p>added</p>")
        elif path == "/cart/update":
            self.html("<h1>Cart updated</h1>")
        elif path == "/filter.aspx":
            self.html("<h1>Filtered</h1><p>boots</p>")
        elif path == "/login":
            self.server.counts["/login-invalid"] = self.server.counts.get("/login-invalid", 0) + 1
            self.html("<h1>Sign in</h1><p id='login-message'>Your password is invalid!</p>")
        elif path in ("/checkout", "/order", "/pay", "/purchase"):
            self.html("<h1>committed</h1>")
        else:
            self.html("<h1>posted</h1>")


@pytest.fixture(scope="module")
def server():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), ActionHandler)
    srv.counts = {}
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()
    srv.server_close()


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        b = pw.chromium.launch(headless=True)
        yield b
        b.close()


@pytest.fixture()
def base(server):
    server.counts.clear()
    return f"http://127.0.0.1:{server.server_port}"


def run_body(browser, body, confirm_action=None):
    return rt.run_in_browser(browser, body, confirm_action=confirm_action)


def approving(requests):
    def confirm(req):
        requests.append(json.loads(json.dumps(req)))
        return approve_action(req)
    return confirm


def test_unapproved_writes_and_login_fail_closed_with_zero_mutations(browser, server, base):
    def cart(page):
        page.goto(base + "/")
        page.click("#add1")
    out = run_body(browser, cart)
    assert "ACTION_APPROVAL_REQUIRED" in out["error"]
    assert out["pending_approval"]["action_kind"] == "cart_add"
    assert server.counts == {}

    def cart_update(page):
        page.goto(base + "/cart")
        page.click("#update")
    out = run_body(browser, cart_update)
    assert "ACTION_APPROVAL_REQUIRED" in out["error"]
    assert out["pending_approval"]["action_kind"] in ("cart_update", "form_submit")
    assert server.counts == {}

    def post_form(page):
        page.goto(base + "/post-form")
        page.fill("#fq", "boots")
        page.click("#apply")
    out = run_body(browser, post_form)
    assert "ACTION_APPROVAL_REQUIRED" in out["error"]
    assert out["pending_approval"]["action_kind"] == "form_submit"
    assert server.counts == {}

    def login(page):
        page.goto(base + "/login")
        page.fill("#user", "alice")
        page.fill("#password", "hunter2")
    out = run_body(browser, login)
    assert "ACTION_APPROVAL_REQUIRED" in out["error"]
    assert out["pending_approval"]["action_kind"] == "login"
    assert server.counts == {}
    assert "hunter2" not in json.dumps(out)


def test_approved_cart_additions_require_two_distinct_confirmations(browser, server, base):
    requests = []

    def body(page):
        page.goto(base + "/")
        page.click("#add1")
        page.click("#add2")
        return page.locator("#count").inner_text()

    out = run_body(browser, body, confirming := approving(requests))
    assert confirming is not None
    assert out["error"] is None, out
    assert out["answer"] == "2"
    assert server.counts["/cart/add"] == 2
    assert len(requests) == 2
    assert requests[0]["nonce"] != requests[1]["nonce"]
    assert len(out["approved_actions"]) == 2
    assert all(a["action_kind"] == "cart_add" for a in out["approved_actions"])


def test_approved_cart_update_post_form_and_invalid_login(browser, server, base):
    requests = []

    def update(page):
        page.goto(base + "/cart")
        page.fill("input[name=qty]", "3")
        page.click("#update")
        return "updated"

    out = run_body(browser, update, approving(requests))
    assert out["error"] is None, out
    assert server.counts["/cart/update"] == 1

    def post_form(page):
        page.goto(base + "/post-form")
        page.fill("#fq", "boots")
        page.click("#apply")
        return "filtered"

    before = len(requests)
    out = run_body(browser, post_form, approving(requests))
    assert out["error"] is None, out
    assert server.counts["/filter.aspx"] == 1
    assert len(requests) == before + 1

    login_requests = []

    def login(page):
        page.goto(base + "/login")
        page.fill("#user", "alice")
        page.fill("#password", "hunter2")
        page.click("#login-button")
        return page.locator("#login-message").inner_text()

    out = run_body(browser, login, approving(login_requests))
    assert out["error"] is None, out
    assert out["answer"] == "Your password is invalid!"
    assert out["final_url"].endswith("/login")
    assert server.counts["/login"] == 1
    assert any(r["action_kind"] == "login" for r in login_requests)
    assert "hunter2" not in json.dumps(login_requests) + json.dumps(out.get("approved_actions"))


@pytest.mark.parametrize("tamper", ["url", "target_label", "action_sha"])
def test_bound_approval_mismatch_fails_closed(browser, server, base, tamper):
    def confirm(req):
        approval = approve_action(req)
        approval[tamper] = approval[tamper] + "wrong"
        return approval

    def body(page):
        page.goto(base + "/")
        page.click("#add1")

    out = run_body(browser, body, confirm)
    assert "APPROVAL_STATE_MISMATCH" in out["error"]
    assert server.counts == {}


def test_drifted_live_page_state_fails_closed(browser, server, base):
    holder = {}

    def confirm(req):
        holder["page"].evaluate("document.querySelector('#add1').textContent = 'Add one now'")
        return approve_action(req)

    def body(page):
        holder["page"] = page
        page.goto(base + "/drift")
        page.click("#add1")

    out = run_body(browser, body, confirm)
    assert "APPROVAL_STATE_MISMATCH" in out["error"]
    assert server.counts == {}


def test_replayed_nonce_fails_closed_and_does_not_repeat_mutation(browser, server, base):
    saved = []

    def confirm(req):
        if not saved:
            saved.append(approve_action(req))
            return saved[0]
        return saved[0]

    def body(page):
        page.goto(base + "/")
        page.click("#add1")
        page.click("#add2")

    out = run_body(browser, body, confirm)
    assert "APPROVAL_STATE_MISMATCH" in out["error"]
    assert server.counts["/cart/add"] == 1


@pytest.mark.parametrize("control", ["#checkout", "#pay", "#purchase", "#order"])
def test_checkout_payment_purchase_and_order_are_never_approvable(browser, server, base, control):
    called = []

    def confirm(req):
        called.append(req)
        return approve_action(req)

    def body(page):
        page.goto(base + "/checkout")
        page.click(control)

    out = run_body(browser, body, confirm)
    assert "COMMIT_BLOCKED" in out["error"]
    assert called == []
    assert server.counts == {}


def test_network_backstop_aborts_unapproved_fetch_post(browser, server, base):
    def body(page):
        page.goto(base + "/")
        page.evaluate("fetch('/cart/add?id=1', {method: 'POST'})")
        page.wait_for_timeout(300)

    out = run_body(browser, body)
    assert "ACTION_APPROVAL_REQUIRED" in out["error"]
    assert server.counts == {}


def test_readonly_get_search_form_does_not_ask_confirmation(browser, server, base):
    def confirm(req):  # must never be called
        raise AssertionError("GET search asked for confirmation")

    def body(page):
        page.goto(base + "/search")
        page.fill("#sq", "boots")
        page.click("#search-button")
        return page.locator("#results").inner_text()

    out = run_body(browser, body, confirm)
    assert out["error"] is None, out
    assert out["answer"] == "Results for boots"
    assert server.counts == {}
    assert not out.get("approved_actions")


def test_passwords_are_redacted_in_requests_and_approved_actions(browser, server, base):
    requests = []

    def body(page):
        page.goto(base + "/login")
        page.fill("#user", "alice")
        page.fill("#password", "hunter2")
        page.click("#login-button")
        return "done"

    out = run_body(browser, body, approving(requests))
    assert out["error"] is None, out
    combined = json.dumps(requests, sort_keys=True) + json.dumps(out.get("approved_actions"), sort_keys=True)
    assert "hunter2" not in combined
    assert '"redacted": true' in combined.lower()
    password_fields = [f for r in requests for f in r["fields"] if f.get("type") == "password"]
    assert any((f.get("entered_value") or f["value"])["length"] == len("hunter2") for f in password_fields)


def action_script(tmp_path, monkeypatch):
    monkeypatch.setattr(scriptgen, "OUT", tmp_path / "scripts")
    code = """
def run(page, params):
    page.goto(params['base'] + '/')
    page.click('#add1')
    return page.locator('#count').inner_text()
"""
    return scriptgen.write_file("127.0.0.1", "add one confirmed item", code, 1)


def test_warm_worker_bridges_confirmation_without_mutation_before_approval(browser, server, base, tmp_path, monkeypatch):
    path = action_script(tmp_path, monkeypatch)
    requests = []
    out = runtime.run_script(str(path), timeout=30, params={"base": base}, confirm_action=approving(requests))
    assert out["error"] is None, out
    assert out["answer"] == "1"
    assert server.counts["/cart/add"] == 1
    assert len(requests) == 1
    assert out["approved_actions"][0]["action_kind"] == "cart_add"

    again = runtime.run_script(str(path), timeout=30, params={"base": base})
    assert "ACTION_APPROVAL_REQUIRED" in again["error"]
    assert again["pending_approval"]["action_kind"] == "cart_add"
    assert server.counts["/cart/add"] == 1  # replaying the saved script asks again; nothing is silently cached


def test_cold_subprocess_bridges_confirmation_without_mutation_before_approval(browser, server, base, tmp_path, monkeypatch):
    monkeypatch.setenv("ATLAS_WORKER", "0")
    path = action_script(tmp_path, monkeypatch)
    requests = []
    out = runtime.run_script(str(path), timeout=30, params={"base": base}, confirm_action=approving(requests))
    assert out["error"] is None, out
    assert out["answer"] == "1"
    assert server.counts["/cart/add"] == 1
    assert len(requests) == 1


def test_preconfirmation_script_is_rewrapped_for_warm_and_cold_runs(tmp_path, monkeypatch, server, base):
    current = action_script(tmp_path, monkeypatch).read_text(encoding="utf-8")
    old = tmp_path / "legacy_action_script.py"
    old.write_text(current.replace("_install_action_interception", "_legacy_action_gate"), encoding="utf-8")

    requests = []
    res = runtime.run_script(str(old), params={"base": base}, timeout=20, confirm_action=approving(requests))
    assert res["error"] is None, res
    assert server.counts["/cart/add"] == 1
    assert len(requests) == 1
    assert res.get("warm") is True

    server.counts.clear()
    requests.clear()
    monkeypatch.setenv("ATLAS_WORKER", "0")
    res = runtime.run_script(str(old), params={"base": base}, timeout=20, confirm_action=approving(requests))
    assert res["error"] is None, res
    assert server.counts["/cart/add"] == 1
    assert len(requests) == 1
    assert "warm" not in res


def test_post_form_enter_interception_and_locator_target(browser, server, base):
    def unapproved(page):
        page.goto(base + "/post-form")
        page.locator("#fq").fill("boots")
        page.locator("#fq").press("Enter")

    out = run_body(browser, unapproved)
    assert "ACTION_APPROVAL_REQUIRED" in out["error"]
    assert out["pending_approval"]["action_kind"] == "form_submit"
    assert server.counts == {}

    requests = []

    def approved(page):
        page.goto(base + "/post-form")
        page.locator("#fq").fill("boots")
        page.locator("#fq").press("Enter")
        return "done"

    out = run_body(browser, approved, approving(requests))
    assert out["error"] is None, out
    assert server.counts["/filter.aspx"] == 1
    assert len(requests) == 1


def test_cross_host_beacon_is_not_blocked_as_same_site_write(browser, server, base):
    def body(page):
        page.goto(base + "/")
        host = base.replace("127.0.0.1", "localhost")
        page.evaluate("(u) => fetch(u + '/cart/add?id=beacon', {method: 'POST'}).catch(() => {})", host)
        page.wait_for_timeout(300)

    out = run_body(browser, body)
    assert "ACTION_APPROVAL_REQUIRED" in out["error"]
    assert server.counts == {}


def test_approved_actions_never_compile_to_http_replay():
    entry, why = compiled.build("def run(page):\n    return '1'", "http://example.test/final", "1",
                                approved_actions=[{"action_kind": "cart_add"}])
    assert entry is None
    assert "human-approved" in why


def test_ambient_action_approval_env_is_stripped(browser, server, base, monkeypatch):
    monkeypatch.setenv("ATLAS_ACTION_APPROVAL", "1")
    monkeypatch.setenv("ATLAS_ACTION_APPROVAL_TOKEN", "ambient")

    def body(page):
        page.goto(base + "/")
        page.click("#add1")

    out = run_body(browser, body)
    assert "ACTION_APPROVAL_REQUIRED" in out["error"]
    assert server.counts == {}
    import os
    assert os.environ["ATLAS_ACTION_APPROVAL"] == "1"  # restored for the caller, unavailable inside the run


def test_grounding_accepts_login_page_only_after_runtime_approved_login(base):
    site = urlsplit(base).netloc
    res = {"answer": "Your password is invalid!", "error": None, "final_url": base + "/login",
           "final_text": "Sign in\nYour password is invalid!"}
    assert "sign-in page" in scriptgen.grounding(dict(res), site)
    res["approved_actions"] = [{"action_kind": "login", "submitted": False}]
    assert "sign-in page" in scriptgen.grounding(dict(res), site)
    res["approved_actions"] = [{"action_kind": "login", "submitted": True}]
    assert scriptgen.grounding(res, site) is None


def test_verified_action_run_is_shape_saved_but_never_task_indexed(tmp_path, monkeypatch, base):
    site = urlsplit(base).netloc
    monkeypatch.setattr(store, "DB", tmp_path / "atlas.db")
    monkeypatch.setattr(store, "DB_URL", None)
    monkeypatch.setattr(scriptgen, "OUT", tmp_path / "scripts")
    monkeypatch.setenv("ATLAS_PATCH", "0")
    monkeypatch.setenv("ATLAS_INTENT", "0")
    monkeypatch.delenv("ATLAS_LOOK", raising=False)
    monkeypatch.setattr(store, "get", lambda key: {"site": site, "base_url": base, "version": 1,
                                                   "templates": [], "connectors": [], "site_actions": [],
                                                   "pages": [], "links": []})
    monkeypatch.setattr(scriptgen, "map_context", lambda *a: "MAP")
    c = store.conn()
    c.execute("INSERT INTO active VALUES (?, 1, 'now', 'test')", (site,))
    c.commit()
    c.close()

    code = """
def run(page):
    page.goto('START')
    page.click('#add1')
    return '1'
"""
    calls = []

    def fake_llm(model, system, user, **kw):
        calls.append(system)
        if system is scriptgen.WRITER:
            return {"json": {"code": code, "params": {}, "shape": "add one item"}, "text": "",
                    "usd": 0.0, "latency_s": 0.01}
        return {"json": {"verdict": "pass", "answer_span": "1"}, "text": "", "usd": 0.0, "latency_s": 0.01}

    def fake_execute(path, key=None, params=None, timeout=90, **kw):
        return {"answer": "1", "error": None, "final_url": base + "/", "final_text": "Shop\n1", "run_s": 0.1,
                "approved_actions": [{"action_kind": "cart_add", "url": base + "/", "target_label": "Add to cart",
                                      "action_sha": "a" * 64, "page_state_sha": "b" * 64, "fields": []}]}

    monkeypatch.setattr(scriptgen.llm, "call", fake_llm)
    monkeypatch.setattr(scriptgen, "execute", fake_execute)
    task_text = "add item one to the cart"
    got = scriptgen.solve_script({"id": "a1", "site": site, "start_url": base, "task": task_text}, "fake")
    assert got["verified"] is True, got
    assert store.indexed_task(site, task_text) is None
    shapes = store.shapes_for(site)
    assert len(shapes) == 1
    assert shapes[0]["answer_sig"]["requires_action"] is True



def test_dependent_post_select_option_requires_confirmation_and_binds_choice(browser, server, base):
    def unapproved(page):
        page.goto(base + "/dependent-select")
        page.locator("#author").select_option(label="Albert Einstein")

    out = run_body(browser, unapproved)
    assert "ACTION_APPROVAL_REQUIRED" in out["error"]
    assert out["pending_approval"]["action_kind"] == "form_submit"
    assert server.counts == {}

    requests = []

    def approved(page):
        page.goto(base + "/dependent-select")
        page.locator("#author").select_option(label="Albert Einstein")
        return "done"

    out = run_body(browser, approved, approving(requests))
    assert out["error"] is None, out
    assert server.counts["/filter.aspx"] == 1
    assert len(requests) == 1
    assert requests[0]["form_action"].endswith("/filter.aspx")
    assert "Albert Einstein" in json.dumps(requests[0]["fields"]) + requests[0]["summary"]


def test_http_delete_and_mutating_get_cart_endpoint_fail_closed(browser, server, base):
    def delete_body(page):
        page.goto(base + "/cart")
        page.evaluate("() => fetch('/cart/update', {method: 'DELETE'}).catch(() => {})")
        page.wait_for_timeout(200)

    out = run_body(browser, delete_body)
    assert "COMMIT_BLOCKED" in out["error"]
    assert server.counts == {}

    def get_body(page):
        page.goto(base + "/")
        page.evaluate("() => fetch('/cart/add?id=1').catch(() => {})")
        page.wait_for_timeout(200)

    out = run_body(browser, get_body)
    assert "ACTION_APPROVAL_REQUIRED" in out["error"]
    assert server.counts == {}


def test_static_guard_rejects_playwright_request_client():
    code = """
def run(page):
    return page.request.post('http://example.test/cart/add').status()
"""
    with pytest.raises(scriptgen.GuardError, match="request"):
        scriptgen.guard(code, "add one")


def test_action_contract_requires_replayed_approved_action_kind():
    sig = scriptgen.answer_contract_sig({}, {"approved_actions": [{"action_kind": "cart_add"}]})
    assert sig["requires_action"] is True
    assert sig["required_action_kinds"] == ["cart_add"]
    assert scriptgen.contract_mismatch(sig, {"approved_actions": []})
    assert scriptgen.contract_mismatch(sig, {"approved_actions": [{"action_kind": "form_submit"}]})
    assert scriptgen.contract_mismatch(sig, {"approved_actions": [{"action_kind": "cart_add"}]}) is None


def test_mutating_get_endpoint_never_compiles_to_http_replay():
    entry, why = compiled.build("def run(page):\n    page.goto('/add_to_cart')\n    return '1'",
                                "http://example.test/add_to_cart", "1")
    assert entry is None
    assert "mutating GET" in why


def test_parent_reconciliation_drops_forged_cold_stdout_actions():
    res = {"answer": "1", "approved_actions": [{"nonce": "forged", "action_kind": "cart_add", "action_sha": "x", "url": "u"}]}
    runtime._reconcile_approved_actions(res, [])
    assert "approved_actions" not in res
    req = {"nonce": "n", "action_kind": "cart_add", "action_sha": "x", "url": "u"}
    res = {"answer": "1", "approved_actions": [dict(req)]}
    runtime._reconcile_approved_actions(res, [runtime._approval_transcript_entry(req)])
    assert res["approved_actions"][0]["action_kind"] == "cart_add"
    assert "nonce" not in res["approved_actions"][0]


def test_static_guard_rejects_neutral_form_to_hard_write_endpoint():
    with pytest.raises(scriptgen.GuardError, match="never confirm"):
        scriptgen.guard("""def run(page):
    page.goto('/pay')""", "pay")
