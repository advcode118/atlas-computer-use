"""Network effect-guard enforcement against localhost fixtures only."""
import http.server
import threading
import uuid
from pathlib import Path
from textwrap import dedent, indent
from types import SimpleNamespace
from urllib.parse import urlsplit

import httpx
import pytest

from atlas import compiled, contract, runtime
from atlas import scriptgen as sg
from atlas.contract import ExecutionReceipt
from atlas.triager.engine import triage

from test_contract_requests import SITE, TwoAttemptWorld

ATLAS = Path(__file__).resolve().parents[1]
RT_SOURCE = (ATLAS / "atlas" / "rt.py").read_text(encoding="utf-8")


class EffectPages(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _hit(self):
        with self.server.lock:
            self.server.hits.append((self.command, urlsplit(self.path).path))

    def _send(self, body, content_type="text/html; charset=utf-8", status=200):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._hit()
        path = urlsplit(self.path).path
        if path == "/asset.js":
            return self._send("window.crossAssetLoaded = 1;", "application/javascript")
        if path == "/search":
            return self._send("<html><body><main><h1>Search results</h1><p>result for query</p></main></body></html>")
        if path in ("/write", "/cart", "/checkout", "/logout"):
            return self._send(f"<html><body><main><h1>GET {path}</h1></main></body></html>")
        cross = getattr(self.server, "cross_base", "")
        html = f"""<html><head><script src="{cross}/asset.js"></script></head><body><main>
<h1>Effect fixture</h1>
<form method="post" action="/write"><button id="post-write" type="submit">write</button></form>
<form method="post" action="/search-post"><button id="post-search" type="submit">post search</button></form>
<form method="get" action="/search"><input name="q" value="atlas"><button id="get-search" type="submit">get search</button></form>
<form method="post" action="/cart"><button id="add-cart" type="submit">add cart</button></form>
<form method="post" action="/checkout"><button id="checkout" type="submit">checkout</button></form>
<button id="fetch-post">fetch post</button>
<button id="cross-post">cross post</button>
<button id="beacon-post">beacon</button>
<script>
document.getElementById('fetch-post').addEventListener('click', () =>
  fetch('/write', {{method: 'POST', body: 'x'}}).catch(() => {{}}));
document.getElementById('cross-post').addEventListener('click', () =>
  fetch({(cross + '/write')!r}, {{method: 'POST', body: 'x', mode: 'no-cors'}}).catch(() => {{}}));
document.getElementById('beacon-post').addEventListener('click', () =>
  navigator.sendBeacon({(cross + '/beacon')!r}, 'x'));
</script>
</main></body></html>"""
        return self._send(html)

    def do_POST(self):
        self._hit()
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        body = self.rfile.read(length) if length else b""
        path = urlsplit(self.path).path
        with self.server.lock:
            self.server.posts.append((path, body))
        return self._send(f"<html><body><main><h1>Posted {path}</h1><p>stored</p></main></body></html>")


def _server():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), EffectPages)
    server.hits = []
    server.posts = []
    server.lock = threading.Lock()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def _posts(server, path=None):
    with server.lock:
        rows = list(server.posts)
    return [row for row in rows if path is None or row[0] == path]


def _hits(server, method=None, path=None):
    with server.lock:
        rows = list(server.hits)
    return [row for row in rows if (method is None or row[0] == method) and (path is None or row[1] == path)]


@pytest.fixture
def effect_servers():
    main, main_thread = _server()
    cross, cross_thread = _server()
    main.cross_base = f"http://127.0.0.1:{cross.server_port}"
    try:
        yield SimpleNamespace(base=f"http://127.0.0.1:{main.server_port}", cross_base=main.cross_base,
                              main=main, cross=cross)
    finally:
        for server, thread in ((main, main_thread), (cross, cross_thread)):
            server.shutdown()
            server.server_close()
            thread.join()


def write_script(tmp_path, name, body):
    path = tmp_path / name
    source = RT_SOURCE + "\n\ndef run(page):\n" + indent(dedent(body).strip(), "    ") + "\n"
    path.write_text(source, encoding="utf-8")
    return str(path)


def test_read_only_post_form_is_blocked_before_the_server_and_receipt_records_it(tmp_path, effect_servers):
    script = write_script(tmp_path, "post_form.py", f"""
        goto(page, {effect_servers.base!r})
        page.click('#post-write')
        return 'done'
    """)
    res = runtime.run_script(script, effect_class="read_only")

    assert res["answer"] is None
    assert res["blocked_policy"] is True and res["effect_guard_blocked"] is True
    assert res["error"].startswith("POLICY_BLOCKED: effect guard stopped POST")
    assert _posts(effect_servers.main, "/write") == []
    blocked = res["blocked_requests"]
    assert blocked[0]["method"] == "POST" and blocked[0]["url"].endswith("/write")
    assert "read_only" in blocked[0]["reason"]

    out = {"answer": None, "blocked_policy": True, "errors": [res["error"]], "last_run": res}
    receipt = contract.receipt_from_solve({"task": "read only", "site": urlsplit(effect_servers.base).netloc}, out)
    assert receipt.status == "blocked_policy"
    assert receipt.evidence["blocked_requests"][0]["method"] == "POST"
    assert receipt.evidence["blocked_requests"][0]["url"].endswith("/write")
    assert "read_only" in receipt.evidence["blocked_requests"][0]["reason"]


def test_read_only_fetch_post_is_blocked(tmp_path, effect_servers):
    script = write_script(tmp_path, "fetch_post.py", f"""
        goto(page, {effect_servers.base!r})
        page.click('#fetch-post')
        page.wait_for_timeout(300)
        return 'done'
    """)
    res = runtime.run_script(script, effect_class="read_only")
    assert res["effect_guard_blocked"] is True
    assert _posts(effect_servers.main, "/write") == []
    assert any(row["method"] == "POST" and row["url"].endswith("/write") for row in res["blocked_requests"])


def test_read_only_get_navigation_and_reading_is_allowed(tmp_path, effect_servers):
    script = write_script(tmp_path, "get_read.py", f"""
        goto(page, {effect_servers.base + '/search?q=atlas'!r})
        return page.locator('h1').inner_text()
    """)
    res = runtime.run_script(script, effect_class="read_only")
    assert res["error"] is None
    assert res["answer"] == "Search results"
    assert not res.get("blocked_requests")


def test_get_search_form_still_works_on_a_read_only_step(tmp_path, effect_servers):
    script = write_script(tmp_path, "get_search.py", f"""
        goto(page, {effect_servers.base!r})
        page.click('#get-search')
        page.wait_for_load_state('domcontentloaded')
        return page.locator('h1').inner_text()
    """)
    res = runtime.run_script(script, effect_class="read_only")
    assert res["error"] is None
    assert res["answer"] == "Search results"
    assert "/search?q=atlas" in res["final_url"]


def test_post_search_form_is_the_documented_read_only_false_positive(tmp_path, effect_servers):
    script = write_script(tmp_path, "post_search.py", f"""
        goto(page, {effect_servers.base!r})
        page.click('#post-search')
        return 'done'
    """)
    res = runtime.run_script(script, effect_class="read_only")
    assert res["effect_guard_blocked"] is True
    assert _posts(effect_servers.main, "/search-post") == []
    assert any(row["url"].endswith("/search-post") for row in res["blocked_requests"])


def test_session_write_add_to_cart_post_is_allowed(tmp_path, effect_servers):
    script = write_script(tmp_path, "add_cart.py", f"""
        goto(page, {effect_servers.base!r})
        page.click('#add-cart')
        page.wait_for_load_state('domcontentloaded')
        return page.locator('h1').inner_text()
    """)
    res = runtime.run_script(script, effect_class="session_write")
    assert res["error"] is None
    assert res["answer"] == "Posted /cart"
    assert len(_posts(effect_servers.main, "/cart")) == 1


def test_session_write_checkout_post_is_blocked_without_external_commit_approval(tmp_path, effect_servers):
    script = write_script(tmp_path, "checkout.py", f"""
        goto(page, {effect_servers.base!r})
        page.evaluate("() => fetch('/checkout', {{method: 'POST', body: 'x'}}).catch(() => {{}})")
        page.wait_for_timeout(300)
        return 'done'
    """)
    res = runtime.run_script(script, effect_class="session_write")
    assert res["effect_guard_blocked"] is True
    assert "commit/payment path verb" in res["error"]
    assert _posts(effect_servers.main, "/checkout") == []


def test_approved_external_commit_post_is_allowed(tmp_path, effect_servers):
    script = write_script(tmp_path, "approved_commit.py", f"""
        goto(page, {effect_servers.base!r})
        page.evaluate("() => fetch('/checkout', {{method: 'POST', body: 'x'}}).catch(() => {{}})")
        page.wait_for_timeout(300)
        return 'committed'
    """)
    res = runtime.run_script(script, effect_class="external_commit", commit_approved=True)
    assert res["error"] is None
    assert res["answer"] == "committed"
    assert len(_posts(effect_servers.main, "/checkout")) == 1


def test_cross_site_get_is_allowed(tmp_path, effect_servers):
    script = write_script(tmp_path, "cross_get.py", f"""
        goto(page, {effect_servers.base!r})
        page.wait_for_function("() => window.crossAssetLoaded === 1")
        return 'loaded'
    """)
    res = runtime.run_script(script, effect_class="read_only")
    assert res["error"] is None
    assert res["answer"] == "loaded"
    assert len(_hits(effect_servers.cross, "GET", "/asset.js")) == 1


def test_cross_site_non_beacon_post_is_aborted(tmp_path, effect_servers):
    script = write_script(tmp_path, "cross_post.py", f"""
        goto(page, {effect_servers.base!r})
        page.click('#cross-post')
        page.wait_for_timeout(400)
        return 'done'
    """)
    res = runtime.run_script(script, effect_class="read_only")
    assert res["effect_guard_blocked"] is True
    assert _posts(effect_servers.cross, "/write") == []
    assert any(row["url"].startswith(effect_servers.cross_base) for row in res["blocked_requests"])


def test_cross_site_beacon_post_is_recorded_but_not_a_terminal_write(tmp_path, effect_servers):
    script = write_script(tmp_path, "beacon.py", f"""
        goto(page, {effect_servers.base!r})
        page.click('#beacon-post')
        page.wait_for_timeout(400)
        return 'done'
    """)
    res = runtime.run_script(script, effect_class="read_only")
    assert res["error"] is None
    assert res["answer"] == "done"
    assert not res.get("effect_guard_blocked")
    assert _posts(effect_servers.cross, "/beacon") == []
    assert any(row["method"] == "POST" and row["url"].endswith("/beacon") for row in res.get("blocked_requests", []))


def test_guard_is_installed_afresh_for_a_repair_attempt(tmp_path, effect_servers):
    first = write_script(tmp_path, "first_attempt.py", f"""
        goto(page, {effect_servers.base + '/search?q=first'!r})
        raise RuntimeError('first write needs repair')
    """)
    second = write_script(tmp_path, "repair_attempt.py", f"""
        goto(page, {effect_servers.base!r})
        page.click('#post-write')
        return 'done'
    """)
    first_res = runtime.run_script(first, effect_class="read_only")
    second_res = runtime.run_script(second, effect_class="read_only")
    assert "first write needs repair" in first_res["error"]
    assert not first_res.get("effect_guard_blocked")
    assert second_res["effect_guard_blocked"] is True
    assert _posts(effect_servers.main, "/write") == []


def test_guard_is_replaced_per_step_in_a_persistent_session(tmp_path, effect_servers):
    write_step = write_script(tmp_path, "session_cart.py", f"""
        goto(page, {effect_servers.base!r})
        page.click('#add-cart')
        page.wait_for_load_state('domcontentloaded')
        return 'carted'
    """)
    read_step = write_script(tmp_path, "session_read.py", """
        page.evaluate("() => fetch('/write', {method: 'POST', body: 'x'}).catch(() => {})")
        page.wait_for_timeout(300)
        return 'done'
    """)
    session_id = "effect-guard-" + uuid.uuid4().hex
    try:
        first = runtime.run_script(write_step, session_id=session_id, effect_class="session_write")
        second = runtime.run_script(read_step, session_id=session_id, effect_class="read_only")
    finally:
        runtime.close_session(session_id)
    assert first["error"] is None and first["answer"] == "carted"
    assert len(_posts(effect_servers.main, "/cart")) == 1
    assert second["effect_guard_blocked"] is True
    assert _posts(effect_servers.main, "/write") == []


def test_read_only_state_changing_get_logout_is_blocked(tmp_path, effect_servers):
    script = write_script(tmp_path, "logout_get.py", f"""
        goto(page, {effect_servers.base + '/logout'!r})
        return 'done'
    """)
    res = runtime.run_script(script, effect_class="read_only")
    assert res["effect_guard_blocked"] is True
    assert "state-changing path verb" in res["error"]
    assert _hits(effect_servers.main, "GET", "/logout") == []
    assert any(row["method"] == "GET" and row["url"].endswith("/logout") for row in res["blocked_requests"])


def test_commit_path_matching_uses_whole_path_words():
    assert sg.rt_impl._path_has_verb("https://shop.test/place-order", sg.rt_impl.COMMIT_PATH_VERBS) == "place-order"
    assert sg.rt_impl._path_has_verb("https://shop.test/payment", sg.rt_impl.COMMIT_PATH_VERBS) == "payment"
    assert not sg.rt_impl._path_has_verb("https://shop.test/repay", sg.rt_impl.COMMIT_PATH_VERBS)
    assert not sg.rt_impl._path_has_verb("https://shop.test/checkout-notes", sg.rt_impl.COMMIT_PATH_VERBS)



def test_solver_treats_a_blocked_write_as_terminal_with_no_repair(monkeypatch, tmp_path):
    blocked_url = f"https://{SITE}/write"
    first = {
        "effect_guard_blocked": True,
        "blocked_policy": True,
        "error": f"POLICY_BLOCKED: effect guard stopped POST {blocked_url}",
        "blocked_requests": [{"method": "POST", "url": blocked_url, "reason": "read_only write"}],
        "requests": [["GET", f"https://{SITE}/", True, False]],
    }
    world = TwoAttemptWorld(monkeypatch, tmp_path, [first, {"requests": []}])
    task = {"id": "t", "site": SITE, "start_url": f"https://{SITE}/",
            "task": "What is the total on the service page?"}
    out = sg.solve_script(task, "fake")

    assert world.executed == 1
    assert out["blocked_policy"] is True
    assert out["verified"] is False and out["answer"] is None
    receipt = contract.receipt_from_solve(task, out)
    assert receipt.status == "blocked_policy"
    assert receipt.evidence["blocked_requests"] == [{"method": "POST", "url": blocked_url,
                                                     "reason": "read_only write"}]



def test_compiled_replay_sends_only_get_requests(monkeypatch):
    methods = []

    def handler(request):
        methods.append(request.method)
        return httpx.Response(200, html="<html><body><main><p>answer text</p></main></body></html>")

    monkeypatch.setattr(compiled, "_TRANSPORT", httpx.MockTransport(handler))
    root = compiled.parse("<html><body><main><p>answer text</p></main></body></html>")
    node = next(n for n in compiled.walk(root) if getattr(n, "tag", None) == "p")
    entry = {"url": "https://service.test/answer", "selector": compiled.selector_for(node),
             "answer": "answer text"}
    res = compiled.replay(entry)
    assert res["answer"] == "answer text"
    assert methods == ["GET"]
    assert all(row[0] == "GET" for row in res["requests"])


def test_triager_network_blocked_policy_requires_approval_and_never_completes():
    plan = {"actions": [{"type": "run_step", "id": "read", "task": "read the public status",
                         "site": "one.test", "start_url": "http://one.test/",
                         "task_kind": "extract_value", "effect_class": "read_only"}]}
    calls = []

    def complete(model, system, prompt, json_schema=None, timeout_s=180):
        calls.append(prompt)
        return {"json": plan, "text": "", "usd": 0.0, "latency_s": 0.0,
                "provider": "fake", "billing_mode": "test", "model": "fake"}

    def solve(spec, model, **kwargs):
        return ExecutionReceipt(
            task_id=spec.id, site=spec.site or "", task_kind=spec.task_kind,
            effect_class=spec.effect_class, status="blocked_policy", verified=False,
            output=None, output_type="none", final_url=spec.start_url,
            errors=["POLICY_BLOCKED: effect guard stopped POST http://one.test/write"],
            evidence={"blocked_requests": [{"method": "POST", "url": "http://one.test/write",
                                            "reason": "read_only write"}]},
        )

    result = triage("read the public status", complete=complete, solve_step=solve, max_turns=3)
    assert result.status == "approval_required"
    assert result.metadata["gate"] == "network_effect_guard"
    assert result.traces[0]["status"] == "blocked_policy"
    assert len(calls) == 1
