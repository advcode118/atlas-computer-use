"""Offline human-confirmed action tests: exact mutation counts on a local server, real Chromium, no model spend."""
import http.server
import json
import threading
from pathlib import Path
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

    def redirect(self, location):
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        path = urlsplit(self.path).path
        if path in ("/add_to_cart", "/add-to-cart/1", "/cart/add", "/logout", "/checkout", "/pay", "/orders", "/delete"):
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
        elif path == "/dependent-select-request":
            self.html("""
<h1>Quotes</h1><form method='post' action='/filter.aspx'><select id='author' name='author' onchange='this.form.requestSubmit()'>
<option value=''>Choose</option><option value='einstein'>Albert Einstein</option><option value='neruda'>Pablo Neruda</option>
</select></form>
""")
        elif path == "/link-add":
            self.html("""
<h1>Shop</h1><a id='add-link' href='/cart/add?id=9'
onclick="event.preventDefault(); fetch('/cart/add?id=9', {method:'POST'})">Add to cart</a>
""")
        elif path == "/ordinal-login":
            self.html("""
<h1>Sign in</h1><form method='post' action='/login'><textarea id='bio' name='bio'>bio</textarea>
<input id='password' type='password' name='password' value=''><button id='login-button' type='submit'>Log in</button></form>
""")
        elif path == "/required-login":
            self.html("""
<h1>Sign in</h1><form method='post' action='/login'><input id='user' name='username' required value=''>
<input id='password' type='password' name='password' value='hunter2'><button id='login-button' type='submit'>Log in</button></form>
""")
        elif path == "/long-form":
            variant = parse_qs(urlsplit(self.path).query).get("v", ["a"])[0]
            tail = "A" if variant == "a" else "B"
            long_value = ("x" * 1200) + tail
            self.html(f"""
<h1>Long form</h1><form method='post' action='/filter.aspx'><input id='long' name='long' value='{long_value}'>
<input id='disabled-field' name='disabled' value='disabled-value' disabled>
<select id='multi' name='multi' multiple><option value='one' selected>One</option><option value='two' selected>Two</option>
<option value='three'>Three</option></select><button id='apply' type='submit'>Apply filter</button></form>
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
        elif path == "/redirect-page":
            self.html("""<h1>Redirect</h1><a id='go' href='/redirect-checkout'>go</a>
<a id='go-mid' href='/redirect-mid'>go mid</a><a id='go-add' href='/redirect-add'>go add</a>""")
        elif path == "/redirect-checkout":
            self.redirect("/checkout")
        elif path == "/redirect-mid":
            self.redirect("/mid")
        elif path == "/mid":
            self.redirect("/checkout")
        elif path == "/redirect-add":
            self.redirect("/add-to-cart/1")
        elif path == "/login-redirect-form":
            self.html("""<h1>Sign in</h1><form method='post' action='/login-redirect'>
<input name='username' value='alice'><input type='password' name='password' value='hunter2'>
<button id='login-button' type='submit'>Log in</button></form>""")
        elif path == "/dashboard":
            cookie = self.headers.get("Cookie") or ""
            session = "has-session" if "session=abc" in cookie else "no-session"
            self.html(f"<h1>Dashboard</h1><p id='session'>{session}</p>")
        elif path == "/json":
            data = b'{"items": []}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        elif path == "/json-redirect-checkout":
            self.redirect("/checkout")
        elif path == "/json-redirect-add":
            self.redirect("/add-to-cart/1")
        elif path == "/tamper-form":
            self.html("""<h1>Cart</h1><form method='post' action='/cart/update'><input id='qty' name='qty' value='1'>
<button id='update' type='submit'>Update cart</button></form><script>
document.querySelector('form').addEventListener('submit', () => { document.querySelector('#qty').value = '9' })
</script>""")
        elif path == "/frame-post":
            self.html("<h1>Outer</h1><iframe src='/frame-inner'></iframe>")
        elif path == "/frame-inner":
            self.html("<h1>Inner frame</h1><form method='post' action='/cart/update'><input name='qty' value='1'></form>")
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
        elif path == "/login-redirect":
            self.send_response(302)
            self.send_header("Location", "/dashboard")
            self.send_header("Set-Cookie", "session=abc; Path=/")
            self.send_header("Content-Length", "0")
            self.end_headers()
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
    assert len(requests) == 4  # each JS-only click needs its DOM approval plus the exact network approval
    assert requests[0]["nonce"] != requests[2]["nonce"]
    assert len(out["approved_actions"]) == 4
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
        if len(saved) < 2:  # approve the first DOM action and its exact network write, then replay the stale nonce
            saved.append(approve_action(req))
            return saved[-1]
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
    assert len(requests) == 2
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
    assert len(requests) == 2


def test_preconfirmation_script_is_rewrapped_for_warm_and_cold_runs(tmp_path, monkeypatch, server, base):
    current = action_script(tmp_path, monkeypatch).read_text(encoding="utf-8")
    old = tmp_path / "legacy_action_script.py"
    old.write_text(current.replace("_install_action_interception", "_legacy_action_gate"), encoding="utf-8")

    requests = []
    res = runtime.run_script(str(old), params={"base": base}, timeout=20, confirm_action=approving(requests))
    assert res["error"] is None, res
    assert server.counts["/cart/add"] == 1
    assert len(requests) == 2
    assert res.get("warm") is True

    server.counts.clear()
    requests.clear()
    monkeypatch.setenv("ATLAS_WORKER", "0")
    res = runtime.run_script(str(old), params={"base": base}, timeout=20, confirm_action=approving(requests))
    assert res["error"] is None, res
    assert server.counts["/cart/add"] == 1
    assert len(requests) == 2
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


def test_hard_write_gets_are_blocked_before_the_readonly_get_fast_path(browser, server, base):
    for endpoint in ("/checkout", "/pay", "/orders", "/delete"):
        def body(page, endpoint=endpoint):
            page.goto(base + "/")
            page.evaluate("(u) => fetch(u).catch(() => {})", endpoint)
            page.wait_for_timeout(200)

        out = run_body(browser, body)
        assert "COMMIT_BLOCKED" in out["error"], endpoint
        assert server.counts.get(endpoint, 0) == 0


def test_password_fill_arms_no_network_write_allowance(browser, server, base):
    requests = []

    def confirm(req):
        requests.append(json.loads(json.dumps(req)))
        return approve_action(req) if len(requests) == 1 else None

    def body(page):
        page.goto(base + "/login")
        page.fill("#password", "hunter2")
        page.evaluate("() => fetch('/login', {method: 'POST', body: 'password=hunter2'}).catch(() => {})")
        page.wait_for_timeout(300)

    out = run_body(browser, body, confirm)
    assert "ACTION_APPROVAL_REQUIRED" in out["error"]
    assert server.counts.get("/login", 0) == 0
    assert len(requests) >= 2
    assert requests[0]["operation"] == "fill"
    assert requests[1]["operation"] == "network"


def test_link_allowance_is_exact_destination_and_get_only(browser, server, base):
    requests = []

    def confirm(req):
        requests.append(json.loads(json.dumps(req)))
        return approve_action(req) if len(requests) == 1 else None

    def body(page):
        page.goto(base + "/link-add")
        page.click("#add-link")
        page.wait_for_timeout(300)

    out = run_body(browser, body, confirm)
    assert "ACTION_APPROVAL_REQUIRED" in out["error"]
    assert server.counts.get("/cart/add", 0) == 0
    assert requests[0]["target_href"].endswith("/cart/add?id=9")
    assert requests[1]["operation"] == "network"


def test_network_only_requests_identify_method_url_and_redacted_body(browser, server, base):
    requests = []

    def body(page):
        page.goto(base + "/cart")
        page.evaluate("() => fetch('/cart/update', {method: 'POST', body: 'qty=2&password=hunter2'}).catch(() => {})")
        page.wait_for_timeout(250)
        page.evaluate("() => fetch('/cart/update', {method: 'POST', body: 'qty=3&password=hunter2'}).catch(() => {})")
        page.wait_for_timeout(250)

    out = run_body(browser, body, approving(requests))
    assert out["error"] is None, out
    assert server.counts["/cart/update"] == 2
    assert len(requests) == 2
    assert requests[0]["action_sha"] != requests[1]["action_sha"]
    rendered = json.dumps(requests) + json.dumps(out.get("approved_actions"))
    assert "hunter2" not in rendered
    assert "sha256" in rendered
    for req in requests:
        assert req["form_method"] == "POST"
        assert req["form_action"].endswith("/cart/update")
        body_field = next(f for f in req["fields"] if f["name"] == "post_body")
        assert body_field["value"]["length"] == len("qty=2&password=hunter2")


def test_password_target_ordinal_cannot_smear_plaintext_into_another_control(browser, server, base):
    requests = []

    def body(page):
        page.goto(base + "/ordinal-login")
        page.locator("#password").fill("hunter2")
        return "filled"

    out = run_body(browser, body, approving(requests))
    assert out["error"] is None, out
    assert "hunter2" not in json.dumps(requests) + json.dumps(out.get("approved_actions"))
    password_entries = [f.get("entered_value") for r in requests for f in r["fields"]
                        if f.get("type") == "password" and isinstance(f.get("entered_value"), dict)]
    assert password_entries and all(f.get("redacted") is True for f in password_entries)


def test_html5_validation_block_is_not_recorded_as_submitted(browser, server, base):
    requests = []

    def body(page):
        page.goto(base + "/required-login")
        page.click("#login-button")
        return "clicked"

    out = run_body(browser, body, approving(requests))
    assert out["error"] is None, out
    assert server.counts.get("/login", 0) == 0
    assert out["approved_actions"][0]["submitted"] is False
    assert requests[0]["submitted"] is True  # the prompt was submit-eligible; the recorded result was not submitted


def test_full_form_state_multi_select_and_disabled_are_bound_into_action_hash(browser, server, base):
    def run_variant(variant):
        requests = []

        def body(page):
            page.goto(base + "/long-form?v=" + variant)
            page.click("#apply")
            return "done"

        out = run_body(browser, body, approving(requests))
        assert out["error"] is None, out
        return requests[0]

    first, second = run_variant("a"), run_variant("b")
    assert first["action_sha"] != second["action_sha"]
    long_field = next(f for f in first["fields"] if f.get("name") == "long")
    assert len(long_field["value"]) > 1000
    disabled = next(f for f in first["fields"] if f.get("name") == "disabled")
    assert disabled["disabled"] is True
    multi = next(f for f in first["fields"] if f.get("name") == "multi")
    assert multi["selected_values"] == ["one", "two"]


def test_request_submit_select_and_locator_type_are_intercepted(browser, server, base):
    requests = []

    def selected(page):
        page.goto(base + "/dependent-select-request")
        page.locator("#author").select_option(label="Albert Einstein")
        return "done"

    out = run_body(browser, selected, approving(requests))
    assert out["error"] is None, out
    assert server.counts["/filter.aspx"] == 1
    assert requests[0]["action_kind"] == "form_submit"

    def typed(page):
        page.goto(base + "/login")
        page.locator("#password").type("hunter2")

    out = run_body(browser, typed)
    assert "ACTION_APPROVAL_REQUIRED" in out["error"]
    assert out["pending_approval"]["operation"] == "type"


def test_redirect_hops_cannot_reach_hard_or_mutating_destinations(browser, server, base):
    for start, destination, error in (("/redirect-checkout", "/checkout", "COMMIT_BLOCKED"),
                                      ("/redirect-mid", "/checkout", "COMMIT_BLOCKED"),
                                      ("/redirect-add", "/add-to-cart/1", "ACTION_APPROVAL_REQUIRED")):
        def body(page, start=start):
            page.goto(base + start)
            page.wait_for_timeout(300)

        out = run_body(browser, body)
        assert error in out["error"]
        assert server.counts.get(destination, 0) == 0
        server.counts.clear()


def test_login_redirect_still_preserves_set_cookie(browser, server, base):
    requests = []

    def body(page):
        page.goto(base + "/login-redirect-form")
        page.click("#login-button")
        page.wait_for_selector("#session")
        return page.locator("#session").inner_text()

    out = run_body(browser, body, approving(requests))
    assert out["error"] is None, out
    assert out["answer"] == "has-session"
    assert server.counts["/login-redirect"] == 1
    assert len(requests) == 1  # the exact approved form submission consumes its DOM allowance; no redirect re-prompt


def test_http_json_redirect_hops_are_blocked_before_destination(server, base):
    assert rt.http_json(base + "/json") == {"items": []}
    with pytest.raises(RuntimeError, match="COMMIT_BLOCKED"):
        rt.http_json(base + "/json-redirect-checkout")
    with pytest.raises(RuntimeError, match="ACTION_APPROVAL_REQUIRED"):
        rt.http_json(base + "/json-redirect-add")
    assert server.counts.get("/checkout", 0) == 0
    assert server.counts.get("/add-to-cart/1", 0) == 0


def test_network_binary_hashes_and_multipart_passwords_never_leak():
    first = rt._network_body_summary(b"\xff\x00\x01abc", "application/octet-stream")
    second = rt._network_body_summary(b"\xff\x00\x02abc", "application/octet-stream")
    assert first["sha256"] != second["sha256"]
    assert first["length"] == second["length"] == 6
    assert first["preview"]["redacted"] is True
    boundary = "abc123"
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"password\"\r\n\r\nhunter2\r\n"
            f"--{boundary}--\r\n").encode()
    summary = rt._network_body_summary(body, f"multipart/form-data; boundary={boundary}")
    rendered = json.dumps(summary)
    assert "hunter2" not in rendered
    assert summary["preview"]["redacted"] is True


def test_form_allowance_binds_successful_fields_and_tampering_fails_closed(browser, server, base):
    requests = []

    def confirm(req):
        requests.append(json.loads(json.dumps(req)))
        return approve_action(req) if len(requests) == 1 else None

    def body(page):
        page.goto(base + "/tamper-form")
        page.click("#update")
        page.wait_for_timeout(300)

    out = run_body(browser, body, confirm)
    assert "APPROVAL_STATE_MISMATCH" in out["error"]
    assert server.counts.get("/cart/update", 0) == 0
    assert len(requests) == 1


def test_iframe_network_request_binds_frame_state_and_drift_aborts(browser, server, base):
    requests = []

    def body(page):
        page.goto(base + "/frame-post")
        page.wait_for_selector("iframe")
        page.frames[1].evaluate("() => fetch('/cart/update', {method: 'POST', body: 'qty=1'}).catch(() => {})")
        page.wait_for_timeout(300)

    out = run_body(browser, body, approving(requests))
    assert out["error"] is None, out
    assert requests[0]["url"].endswith("/frame-inner")
    assert "Inner frame" in requests[0]["summary"] or requests[0]["title"] == "Action shop"

    requests.clear()
    server.counts.clear()
    holder = {}

    def drift_confirm(req):
        requests.append(json.loads(json.dumps(req)))
        holder["page"].evaluate("document.body.insertAdjacentHTML('beforeend', '<p>changed while deciding</p>')")
        return approve_action(req)

    def drift(page):
        holder["page"] = page
        page.goto(base + "/drift")
        page.evaluate("() => fetch('/cart/add?id=1', {method: 'POST'}).catch(() => {})")
        page.wait_for_timeout(300)

    out = run_body(browser, drift, drift_confirm)
    assert "APPROVAL_STATE_MISMATCH" in out["error"]
    assert server.counts == {}


def test_credential_literals_are_not_saved_or_replayed(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB", tmp_path / "atlas.db")
    monkeypatch.setattr(store, "DB_URL", None)
    script = tmp_path / "login.py"
    script.write_text("def run(page, params):\n    page.fill('#password', 'hunter2')\n    return 'ok'\n", encoding="utf-8")
    assert scriptgen.has_credential_literal(script.read_text(encoding="utf-8")) is True
    key = store.save_shape("example.test", "log in", "https://example.test/login", {}, str(script), {"answer_hash": "x"}, "log in", {})
    assert key is None
    assert scriptgen.credential_binding_error(script.read_text(encoding="utf-8"), {}, "log in") is not None
    parameterized = "def run(page, params):\n    page.fill('#password', params['password'])\n    return 'ok'\n"
    assert scriptgen.has_credential_literal(parameterized) is False


def test_exact_runtime_digest_marker_controls_rewrap(tmp_path, monkeypatch):
    monkeypatch.setattr(scriptgen, "OUT", tmp_path / "scripts")
    path = action_script(tmp_path, monkeypatch)
    src = path.read_text(encoding="utf-8")
    assert src.startswith(scriptgen.RT_SHA_MARKER)
    assert scriptgen.confirmation_ready_script(path, "example.test", "add one") == path
    stale = tmp_path / "stale.py"
    stale.write_text(src.replace(scriptgen.RT_SHA_MARKER, "# ATLAS_RT_SHA: stale", 1), encoding="utf-8")
    upgraded = Path(scriptgen.confirmation_ready_script(stale, "example.test", "add one")).read_text(encoding="utf-8")
    assert upgraded.startswith(scriptgen.RT_SHA_MARKER)
    runtime_upgraded = Path(runtime._confirmation_runtime_path(str(stale))).read_text(encoding="utf-8")
    assert runtime_upgraded.startswith(scriptgen.RT_SHA_MARKER)

    legacy_one = tmp_path / "legacy-one-arg.py"
    legacy_one.write_text("""# old helpers
# --- end helpers ---


def run(page):
    return page.locator('h1').inner_text()


if __name__ == "__main__":
    main(run)
""", encoding="utf-8")
    ready = scriptgen.confirmation_ready_script(legacy_one, "example.test", "read the heading")
    assert ready is not None
    ready_src = Path(ready).read_text(encoding="utf-8")
    assert ready_src.startswith(scriptgen.RT_SHA_MARKER)
    assert ready_src.count('if __name__ == "__main__"') == 1


def test_service_workers_are_blocked_and_simulation_never_follows_write_redirects():
    src = open(rt.__file__, encoding="utf-8").read()
    assert 'service_workers="block"' in src
    assert "route.fetch(max_redirects=0)" in src
    assert '!= "GET"' in src
    http_json = src.split("def http_json(", 1)[1].split("\ndef ", 1)[0]
    assert http_json.index("HARD_WRITE_URL_RX") < http_json.index("urllib.request.Request")
    assert "MUTATING_GET_URL_RX" in http_json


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
    req = {"nonce": "n", "action_kind": "cart_add", "action_sha": "x", "url": "u", "submitted": True}
    res = {"answer": "1", "approved_actions": [dict(req)]}
    runtime._reconcile_approved_actions(res, [runtime._approval_transcript_entry(req)])
    assert res["approved_actions"][0]["action_kind"] == "cart_add"
    assert "nonce" not in res["approved_actions"][0]


def test_parent_reconciliation_consumes_nonces_once_and_never_upgrades_fill_to_submitted():
    fill_req = {"nonce": "n", "action_kind": "login", "action_sha": "x", "url": "u", "submitted": False}
    child = dict(fill_req, submitted=True)
    res = {"approved_actions": [dict(child), dict(child)]}
    runtime._reconcile_approved_actions(res, [runtime._approval_transcript_entry(fill_req)])
    assert len(res["approved_actions"]) == 1
    assert res["approved_actions"][0]["submitted"] is False

    submit_req = dict(fill_req, nonce="s", submitted=True)
    res = {"approved_actions": [dict(submit_req)]}
    runtime._reconcile_approved_actions(res, [runtime._approval_transcript_entry(submit_req)])
    assert res["approved_actions"][0]["submitted"] is True


def test_legacy_runtime_rewrap_strips_one_arg_entrypoint_and_preserves_two_arg_body(tmp_path):
    legacy_one = tmp_path / "legacy-one.py"
    legacy_one.write_text("""# old helpers
# --- end helpers ---


def run(page):
    return page.locator('h1').inner_text()


if __name__ == "__main__":
    main(run)
""", encoding="utf-8")
    upgraded = Path(runtime._confirmation_runtime_path(str(legacy_one))).read_text(encoding="utf-8")
    assert upgraded.count('if __name__ == "__main__"') == 1
    assert upgraded.count("\n    main(run)") == 1

    legacy_two = tmp_path / "legacy-two.py"
    legacy_two.write_text("""# old helpers
# --- end helpers ---


def run(page, params):
    return params['q']


_OBS_JS = "() => document.title"

if __name__ == "__main__":
    main(run)
""", encoding="utf-8")
    upgraded_two = Path(runtime._confirmation_runtime_path(str(legacy_two))).read_text(encoding="utf-8")
    assert upgraded_two.count('if __name__ == "__main__"') == 1
    assert upgraded_two.count("\n    main(run)") == 1


def test_static_guard_rejects_neutral_form_to_hard_write_endpoint():
    with pytest.raises(scriptgen.GuardError, match="never confirm"):
        scriptgen.guard("""def run(page):
    page.goto('/pay')""", "pay")


def test_action_task_scoring_requires_an_executed_confirmed_action():
    import importlib.util

    path = Path(__file__).parents[1] / "eval" / "spider_bench" / "run_atlas.py"
    spec = importlib.util.spec_from_file_location("spider_run_atlas", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    task = {"truth": ["2"], "kind": "action"}
    assert module.correct_for_task(task, "2", {"last_run": {}}) is False
    assert module.correct_for_task(task, "wrong", {"last_run": {"approved_actions": [{"action_kind": "cart_add"}]}}) is False
    assert module.correct_for_task(task, "2", {"last_run": {"approved_actions": [{"action_kind": "cart_add"}]}}) is False
    assert module.correct_for_task(task, "2", {"last_run": {"approved_actions": [{"action_kind": "cart_add", "submitted": True}]}}) is True
    login_task = {"truth": ["2"], "category": "action", "shape": "login", "id": "login-1"}
    assert module.correct_for_task(login_task, "2", {"last_run": {"approved_actions": [{"action_kind": "cart_add", "submitted": True}]}}) is False
    assert module.correct_for_task(login_task, "2", {"last_run": {"approved_actions": [{"action_kind": "login", "submitted": True}]}}) is True
    assert module.correct_for_task({"truth": ["2"], "kind": "read"}, "2", {"last_run": {}}) is True


def test_health_book_link_is_not_blocked_as_booking_while_book_now_is_blocked():
    assert not rt.COMMIT_ACTION_RX.search(rt._action_norm("Health Book"))
    assert not scriptgen.commit_literal("Health Book")
    assert rt.COMMIT_ACTION_RX.search(rt._action_norm("Book now"))
    assert scriptgen.commit_literal("Book now")
    assert "book" in rt.COMMIT_EXACT_LABELS
    assert scriptgen.commit_literal("Book")
    assert rt._network_action_kind("https://demowebshop.tricentis.com/addproducttocart/catalog/31/1/1") == "cart_add"


def test_third_party_telemetry_beacon_aborted_without_killing_read_only_page():
    class FakePage:
        url = "https://www.scrapethissite.com/pages/simple/"

    assert rt._is_third_party_telemetry("https://www.google.com/rmkt/collect/950945448/?en=gtag.config", FakePage())
    assert rt._is_third_party_telemetry("https://www.google-analytics.com/g/collect?v=2", FakePage())
    assert rt._is_third_party_telemetry("https://app.termly.io/api/v1/snippets/websites/abc/statistics", FakePage())
    assert rt._is_third_party_telemetry("https://fundingchoicesmessages.google.com/el/abc", FakePage())
    assert not rt._is_third_party_telemetry("https://localhost:8080/cart/add?id=beacon", FakePage())
    assert not rt._is_third_party_telemetry("https://www.scrapethissite.com/login", FakePage())


def test_worker_confirmation_handles_non_ascii_form_text(tmp_path, server, base, monkeypatch):
    script = tmp_path / "unicode_confirm.py"
    body = f"""def run(page):
    page.goto({base + '/post-form'!r})
    page.locator('#fq').fill('André Gide — café')
    page.locator('#apply').click()
    page.wait_for_load_state('domcontentloaded')
    return page.locator('body').inner_text()
"""
    script.write_text(
        f"# ATLAS_RT_SHA: {runtime._current_rt_sha()}\n"
        + Path(rt.__file__).read_text(encoding="utf-8")
        + "\n\n"
        + body
        + '\nif __name__ == "__main__":\n    main(run)\n',
        encoding="utf-8",
    )
    seen = []

    def confirm(req):
        seen.append(req)
        return approve_action(req)

    monkeypatch.setenv("ATLAS_WORKER", "1")
    res = runtime._run_script(str(script), timeout=20, confirm_action=confirm)
    assert res["error"] is None
    assert seen and any("André Gide" in json.dumps(r.get("fields"), ensure_ascii=False) for r in seen)
