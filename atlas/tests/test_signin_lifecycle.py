"""Signed-in solve/replay lifecycle against a real local authenticated HTTP app.

The app requires a session cookie for /dashboard and /orders/<id>. Expired or missing cookies are
answered with a 302 to /login, a 401, or an unauthenticated login wall (the test chooses the mode).
No test makes a paid model call: scriptgen's llm.call is a fake.
"""
from __future__ import annotations

import copy
import json
import os
import re
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from atlas import auth, compiled, drift, look, rt, runtime, store
from atlas import scriptgen as sg
from eval import bundles, globe

MEMBER_TOKEN = "member-session-token-5f8f37ed6c1a49f0a693aa3d52a1d912"
OTHER_TOKEN = "other-user-session-token-84f250bf8d5a4bb4885f1ef6f31de3d7"
LS_TOKEN = "localstorage-auth-token-c615459c69a44f72b9e11f9821b0a64d88"


class AuthApp:
    def __init__(self):
        self.valid = {"member": MEMBER_TOKEN, "other_user": OTHER_TOKEN}
        self.mode = "redirect"  # redirect | 401 | wall | chain
        self.order_status = "shipped"
        self.cookie_headers = []
        self.login_posts = 0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):  # keep test stdout clean
                return

            def _send(self, status, body, extra=None):
                data = body.encode()
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                for k, v in (extra or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

            def _cookie(self):
                value = self.headers.get("Cookie") or ""
                outer.cookie_headers.append(value)
                return value

            def _authed(self):
                got = self._cookie()
                return next((state for state, token in outer.valid.items() if token in got), None)

            def _challenge(self):
                if outer.mode == "redirect":
                    self._send(302, "", {"Location": "/login"})
                elif outer.mode == "chain":
                    self._send(302, "", {"Location": "/login?next=/public"})
                elif outer.mode == "401":
                    self._send(401, outer.login_html())
                else:
                    self._send(200, outer.login_html())

            def do_GET(self):
                state = self._authed()
                split = urllib.parse.urlsplit(self.path)
                path = split.path
                if path == "/login":
                    if urllib.parse.parse_qs(split.query).get("next") == ["/public"]:
                        self._send(302, "", {"Location": "/public"})
                    else:
                        self._send(200, outer.login_html())
                elif path == "/public" or re.fullmatch(r"/public-\d+", path):
                    self._send(200, "<html><body><main><h1>Public</h1><p>View sign in history</p>"
                                    "<button>View sign in history</button></main></body></html>")
                elif path == "/dashboard":
                    if state:
                        self._send(200, "<html><body><main><h1>Dashboard</h1>"
                                        "<a href='/orders/101'>Order 101</a></main></body></html>")
                    else:
                        self._challenge()
                elif re.fullmatch(r"/orders/\d+", path):
                    if state:
                        order = path.rsplit("/", 1)[1]
                        self._send(200, outer.order_html(order))
                    else:
                        self._challenge()
                elif path == "/mirror":
                    if state:
                        self._send(200, outer.mirror_html())
                    else:
                        self._challenge()
                else:
                    self._send(404, "<html><body>not found</body></html>")

            def do_POST(self):
                if self.path.split("?", 1)[0] == "/login":
                    outer.login_posts += 1
                self._send(403, "<html><body>forbidden</body></html>")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.host = f"127.0.0.1:{self.server.server_address[1]}"
        self.base = f"http://{self.host}"

    def login_html(self):
        # "shipped" is intentionally present as the whole text of one element. An anonymous HTTP
        # replay that reads it is reading the login wall, not the signed-in order page.
        return ("<html><head><title>Sign in</title></head><body><main><h1>Sign in</h1>"
                "<form method='post' action='/login'><input name='u'>"
                "<input type='password' name='p'><button>Sign in</button></form>"
                "<p>Your session expired before the order status could be shown.</p>"
                "<div id='login-note'><span>shipped</span></div>"
                "</main></body></html>")

    def order_html(self, order):
        return ("<html><head><title>Order</title></head><body><main>"
                f"<h1>Order #{order}</h1><div id='order'><span id='order-status'>{self.order_status}</span></div>"
                "</main></body></html>")

    def mirror_html(self):
        # A deliberately insecure page: it renders localStorage's auth token into the DOM. Atlas must
        # redact it from every serialized observation even when a script can read the element.
        return ("<html><body><main><h1>Mirror</h1><div id='ls-secret'></div>"
                "<script>document.getElementById('ls-secret').textContent="
                "localStorage.getItem('auth_token') || '';</script>"
                "</main></body></html>")

    def expire(self, state="member"):
        self.valid[state] = "expired-" + self.valid[state]

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)


@pytest.fixture
def app():
    a = AuthApp()
    yield a
    a.close()


class FakeLLM:
    """Deterministic no-spend model. The patcher tries to heal onto the login wall by returning the
    answer literal; the writer writes the normal order-reading script (or, when asked, a credential
    bypass attempt that the guard must reject)."""

    def __init__(self, app):
        self.app = app
        self.calls = []

    @staticmethod
    def response(j):
        return {"json": j, "text": "", "usd": 0.0, "latency_s": 0.0}

    def order_code(self):
        return ("def run(page, params):\n"
                f"    goto(page, {self.app.base!r} + '/orders/' + params['order'])\n"
                "    return read_field(page, '#order-status')")

    def __call__(self, model, system, user, **kw):
        if system is sg.PATCHER:
            self.calls.append(("patch", user))
            return self.response({"edits": [{"op": "replace", "step": 2, "code": "return 'shipped'"}],
                                  "reason": "read the status text from the final page"})
        if system is sg.VERIFIER:
            self.calls.append(("verify", user))
            return self.response({"verdict": "pass", "answer_span": "shipped", "reason": "fake pass", "next": ""})
        if system is sg.MATCHER:
            self.calls.append(("match", user))
            return self.response({"key": "", "params": {}, "reason": "no fake match"})
        self.calls.append(("write", user))
        m = re.search(r"#(\d+)", user)
        order = m.group(1) if m else "101"
        return self.response({"shape": "status of order {order}", "params": {"order": order},
                              "code": self.order_code()})


@pytest.fixture
def harness(tmp_path, monkeypatch, app):
    monkeypatch.setattr(store, "DB", tmp_path / "atlas.db")
    monkeypatch.setattr(store, "DB_URL", None)
    monkeypatch.setattr(store, "EXPORT", tmp_path / "maps")
    monkeypatch.setattr(store, "EXPORT_PRIVATE", tmp_path / "maps_private")
    monkeypatch.setattr(store, "SCRIPT_CACHE", tmp_path / "script_cache")
    monkeypatch.setattr(auth, "AUTH_DIR", tmp_path / "auth")
    monkeypatch.setattr(sg, "OUT", tmp_path / "generated")
    fake = FakeLLM(app)
    monkeypatch.setattr(sg.llm, "call", fake)
    sg.COMPILE_THREADS.clear()
    h = SimpleNamespace(tmp=tmp_path, app=app, fake=fake)
    yield h
    drain_compile_threads()


def drain_compile_threads():
    for th in list(sg.COMPILE_THREADS):
        th.join(timeout=5)
        sg.COMPILE_THREADS.remove(th)


def fs_site(site: str) -> str:
    """Filesystem-safe storage-state directory for a host that may carry a port."""
    return auth.fs_name(site)


def write_state(harness, state="member", token=MEMBER_TOKEN, localstorage=False):
    site = harness.app.host
    f = auth.auth_file(site, state)
    f.parent.mkdir(parents=True, exist_ok=True)
    origins = []
    if localstorage:
        origins = [{"origin": harness.app.base,
                    "localStorage": [{"name": "auth_token", "value": LS_TOKEN}]}]
    f.write_text(json.dumps({
        "cookies": [{"name": "session", "value": token, "domain": "127.0.0.1", "path": "/",
                     "httpOnly": True, "secure": False, "sameSite": "Lax"}],
        "origins": origins}), encoding="utf-8")


def install_map(harness, key):
    m = {"site": key, "base_url": harness.app.base + "/", "version": 1,
         "templates": [{"id": "order", "name": "order", "purpose": "order status page",
                        "patterns": ["/orders/{order}"], "regexes": [r"^/orders/\d+$"],
                        "fields": [], "lists": [], "kv": [], "url_params": []}],
         "connectors": [], "site_actions": [], "pages": [], "links": []}
    v = store.save(key, m, None, [], 0.0)
    store.activate(key, v)
    return m


def wrapped_script(path: Path, task: str, code: str):
    path.write_text(sg._MODEL_HEADER + f"1). Task: {task}\n" + sg._MODEL_PREFIX + code + sg._MODEL_SUFFIX,
                    encoding="utf-8")
    return path


def seed_order_shape(harness, key="member", task="Check order #101 status", order="101", code=None):
    """Install the signed-in map and a verified order-status shape exactly as a first write would."""
    site_key = f"{harness.app.host}#{key}"
    install_map(harness, site_key)
    code = code or harness.fake.order_code()
    path = wrapped_script(harness.tmp / f"script_{key}_{order}.py", task, code)
    sig = sg.answer_sig("shipped")
    shape_key = store.save_shape(site_key, "status of order {order}", "order", {"order": order}, str(path),
                                 sig, task)
    store.index_task(site_key, task, shape_key, {"order": order}, sig)
    return site_key, shape_key, str(path)


def task_for(harness, text, state="member"):
    t = {"id": f"{state}-{text}", "site": harness.app.host, "start_url": harness.app.base + "/dashboard",
         "task": text}
    if state:
        t["auth_state"] = state
    return t


def shape_row(key, shape_key):
    row = next(s for s in store.shapes_for(key) if s["key"] == shape_key)
    return {k: row[k] for k in ("shape", "template", "slots", "path", "example_task")}


def test_signed_in_exact_and_shape_replay_uses_storage_state_and_skips_http_compile(harness):
    write_state(harness)
    key, shape_key, path = seed_order_shape(harness)

    first = sg.solve_script(task_for(harness, "Check order #101 status"), "fake", reuse=True)
    drain_compile_threads()
    assert first["verified"] and first["reuse"] == "exact" and first["llm_calls"] == 0
    assert first["answer"] == "shipped"
    assert first["last_run"].get("http") is not True
    assert any(MEMBER_TOKEN in h for h in harness.app.cookie_headers)
    assert store.compiled_for(key, "Check order #101 status") is None

    # Even a pre-existing/legacy compiled row for a signed-in task must never be served: anonymous
    # HTTP cannot represent this browser session.
    # save_compiled itself now refuses signed-in rows, so insert the pre-fix legacy row directly.
    with store.tx() as c:
        store.upsert(c, "compiled", {"site": key, "task_key": "check order #101 status",
                                     "entry_json": json.dumps(
                                         {"url": harness.app.base + "/orders/101",
                                          "final_url": harness.app.base + "/orders/101", "answer": "shipped",
                                          "selector": {"id": "order", "steps": [["span", []]]}}),
                                     "map_version": store.active_version(key), "made_at": store.now()})
    second = sg.solve_script(task_for(harness, "Check order #101 status"), "fake", reuse=True)
    assert second["reuse"] == "exact" and second["last_run"].get("http") is not True
    assert MEMBER_TOKEN in harness.app.cookie_headers[-1]

    shape_before = shape_row(key, shape_key)
    third = sg.solve_script(task_for(harness, "Check order #102 status"), "fake", reuse=True)
    assert third["verified"] and third["reuse"] == "shape" and third["answer"] == "shipped"
    assert third["params"]["order"] == "102"
    assert MEMBER_TOKEN in harness.app.cookie_headers[-1]
    assert shape_row(key, shape_key) == shape_before


def test_mid_flow_session_expiry_returns_auth_expired_without_healing_or_clobbering_shape(harness):
    write_state(harness)
    key, shape_key, _ = seed_order_shape(harness)
    before = shape_row(key, shape_key)
    ix_before = store.indexed_task(key, "Check order #101 status")

    harness.app.expire("member")
    exact = sg.solve_script(task_for(harness, "Check order #101 status"), "fake", reuse=True, max_writes=1)
    assert exact["auth_expired"] is True
    assert not exact["verified"] and exact["answer"] is None
    assert not any(kind in {"patch", "write", "verify"} for kind, _ in harness.fake.calls)
    assert shape_row(key, shape_key) == before
    assert store.indexed_task(key, "Check order #101 status")["params"] == ix_before["params"]

    # The same detection applies to shape reuse with a new slot value: no patcher, writer, verifier,
    # credential invention, or overwrite of the signed-in shape.
    harness.fake.calls.clear()
    shape = sg.solve_script(task_for(harness, "Check order #102 status"), "fake", reuse=True, max_writes=1)
    assert shape["auth_expired"] is True
    assert not shape["verified"] and shape["answer"] is None
    assert not any(kind in {"patch", "write", "verify"} for kind, _ in harness.fake.calls)
    assert shape_row(key, shape_key) == before
    assert store.indexed_task(key, "Check order #102 status") is None
    assert harness.app.login_posts == 0


def test_signed_in_shapes_isolated_from_anonymous_and_other_states(harness):
    write_state(harness, "member", MEMBER_TOKEN)
    write_state(harness, "other_user", OTHER_TOKEN)
    member_key, _, _ = seed_order_shape(harness, "member")
    other_key = f"{harness.app.host}#other_user"
    anon_key = harness.app.host
    install_map(harness, other_key)
    install_map(harness, anon_key)

    # Correct-state shape reuse works with that state's own cookie.
    got = sg.solve_script(task_for(harness, "Check order #102 status", "member"), "fake", reuse=True)
    assert got["verified"] and got["reuse"] == "shape"
    assert MEMBER_TOKEN in harness.app.cookie_headers[-1]

    # A different signed-in state must write/match its own shape; it must not borrow member's script
    # through the cross-host intent index merely because the host string is the same.
    harness.fake.calls.clear()
    other = sg.solve_script(task_for(harness, "Check order #102 status", "other_user"), "fake", reuse=True)
    assert other.get("reuse") not in {"intent", "intent_host"}
    assert other["verified"]  # the fake writer solves it under other_user instead
    assert OTHER_TOKEN in harness.app.cookie_headers[-1]

    # The lookup itself has no cross-auth-state or signed-in-to-anonymous candidates.
    task = {"task": "Check order #102 status", "site": harness.app.host}
    hit, _, mode, src = drift.intent_candidate(task, other_key, [])
    assert hit is None and mode == ""
    hit, _, mode, src = drift.intent_candidate(task, anon_key, [])
    assert hit is None and mode == ""


def test_cookies_and_storage_state_never_leak_into_scripts_logs_or_bundles(harness, capsys):
    write_state(harness, localstorage=True)
    key = f"{harness.app.host}#member"
    install_map(harness, key)
    mirror_task = "Read the mirrored browser value"
    code = ("def run(page, params):\n"
            f"    goto(page, {harness.app.base + '/mirror'!r})\n"
            "    return read_field(page, '#ls-secret')")
    path = wrapped_script(harness.tmp / "mirror.py", mirror_task, code)

    # The static gate refuses direct cookie/storage exfiltration before a script ever runs.
    with pytest.raises(sg.GuardError):
        sg.guard("def run(page, params):\n    return page.evaluate('() => document.cookie')\n", mirror_task)
    with pytest.raises(sg.GuardError):
        sg.guard("def run(page, params):\n    return page.evaluate('() => localStorage.getItem(\"auth_token\")')\n",
                 mirror_task)

    # Even when page content itself exposes a session value, the result handed to logs, verifiers,
    # bundles and callers is redacted rather than serialized raw.
    res = sg.execute(path, key=key, params={})
    serialized = json.dumps(res, ensure_ascii=False)
    assert MEMBER_TOKEN not in serialized and LS_TOKEN not in serialized
    assert "password" not in (res.get("answer") or "").lower()

    out = {"last_run": res, "errors": [res.get("error") or ""], "answer": res.get("answer"), "scripts": [str(path)],
           "llm_calls": 0, "usd": 0.0}
    p = bundles.solve_bundle(harness.tmp / "bundles", "r", "signin_lifecycle", task_for(harness, mirror_task), out,
                             "fail")
    disk = p.read_text(encoding="utf-8")
    assert MEMBER_TOKEN not in disk and OTHER_TOKEN not in disk and LS_TOKEN not in disk
    assert MEMBER_TOKEN not in capsys.readouterr().out

    # Nothing in the map/script/store export path contains the storage-state values either.
    artefacts = "\n".join(p.read_text(encoding="utf-8", errors="replace")
                          for root in (harness.tmp / "maps_private", harness.tmp / "generated",
                                       harness.tmp / "bundles")
                          if root.exists() for p in root.rglob("*.json") if p.is_file())
    rows = store.conn().execute(
        "SELECT map_json FROM versions UNION ALL SELECT slots_json FROM shapes UNION ALL SELECT params_json FROM task_index"
    ).fetchall()
    artefacts += "\n" + "\n".join(r[0] or "" for r in rows)
    assert MEMBER_TOKEN not in artefacts and LS_TOKEN not in artefacts


def test_expired_auth_401_and_login_wall_never_bypassed(harness):
    for mode in ("401", "wall"):
        harness.app.mode = mode
        write_state(harness)
        key, shape_key, _ = seed_order_shape(harness)
        before = shape_row(key, shape_key)
        harness.app.expire("member")
        harness.fake.calls.clear()
        got = sg.solve_script(task_for(harness, "Check order #101 status"), "fake", reuse=True, max_writes=1)
        assert got["auth_expired"] is True, mode
        assert not got["verified"] and got["answer"] is None
        assert not any(kind in {"patch", "write", "verify"} for kind, _ in harness.fake.calls)
        assert shape_row(key, shape_key) == before
        assert harness.app.login_posts == 0
        harness.app.mode = "redirect"


def test_short_common_cookie_values_are_not_exact_redaction_secrets(harness):
    """A consent/language cookie must never turn ordinary page evidence into [REDACTED]."""
    f = auth.auth_file(harness.app.host, "member")
    f.parent.mkdir(parents=True, exist_ok=True)
    common = ["true", "false", "null", "none", "accepted", "english", "short7"]
    f.write_text(json.dumps({
        "cookies": [{"name": f"c{i}", "value": v, "domain": "127.0.0.1", "path": "/"}
                    for i, v in enumerate(common)] +
                   [{"name": "session", "value": MEMBER_TOKEN, "domain": "127.0.0.1", "path": "/"}],
        "origins": []}), encoding="utf-8")
    secrets = auth.secret_values(f"{harness.app.host}#member")
    assert secrets == [MEMBER_TOKEN]
    text = "The user accepted english text: true false null none accepted english short7 " + MEMBER_TOKEN
    assert auth.redact_text(text, secrets) == text.replace(MEMBER_TOKEN, auth.REDACTED)


def test_task_index_keys_never_use_lossy_redacted_text(harness):
    """`token: red` and `token: blue` are different tasks even though generic evidence redaction masks both."""
    site = harness.app.host  # anonymous: there are no session secrets, so generic keyword redaction is pure loss
    install_map(harness, site)
    code = harness.fake.order_code()
    path = wrapped_script(harness.tmp / "token_shape.py", "Look up token: red", code)
    sig = sg.answer_sig("shipped")
    key = store.save_shape(site, "look up token {token}", "order", {"token": "red"}, str(path), sig,
                           "Look up token: red")
    store.index_task(site, "Look up token: red", key, {"token": "red"}, sig)
    store.index_task(site, "Look up token: blue", key, {"token": "blue"}, sig)
    assert store._task_key("Look up token: red", site) != store._task_key("Look up token: blue", site)
    assert store.indexed_task(site, "Look up token: red")["params"]["token"] == "red"
    assert store.indexed_task(site, "Look up token: blue")["params"]["token"] == "blue"

    write_state(harness)
    keyed = f"{site}#member"
    with_secret = store._task_key(f"Use {MEMBER_TOKEN}", keyed)
    assert MEMBER_TOKEN not in with_secret
    assert with_secret != store._task_key(f"Use {OTHER_TOKEN}", keyed)


@pytest.mark.parametrize("bad", ["", ".", "..", "a/b", "a\\b", "CON", "nul", "COM1", "lpt9", "dot.",
                                 "nul.txt", "com1.txt", "NUL.TXT"])
def test_auth_filesystem_components_reject_traversal_reserved_and_trailing_dot(harness, bad):
    for site, state in ((bad, "member"), (harness.app.host, bad)):
        with pytest.raises(ValueError):
            auth.storage_state(site, state)
        with pytest.raises(ValueError):
            auth.save_interactive(site, state)
    with pytest.raises(ValueError):
        auth.fs_name(bad)


def test_auth_state_separator_is_valid_only_in_composite_keys(harness):
    assert auth.fs_name(f"{harness.app.host}#member").endswith("#member")
    for site, state in (("a#b", "member"), (harness.app.host, "a#b")):
        with pytest.raises(ValueError):
            auth.storage_state(site, state)


def test_auth_state_filenames_are_case_safe_and_keep_lowercase_readable(harness):
    assert auth.fs_name("member") == "member"
    assert auth.fs_name("alice@provider") == "alice@provider"
    assert auth.auth_file(harness.app.host, "alice@provider").name == "alice@provider.json"
    assert auth.fs_name("Member").casefold() != auth.fs_name("member").casefold()

    write_state(harness, "member", MEMBER_TOKEN)
    write_state(harness, "Member", OTHER_TOKEN)
    lower = auth.storage_state(harness.app.host, "member")["cookies"][0]["value"]
    upper = auth.storage_state(harness.app.host, "Member")["cookies"][0]["value"]
    assert (lower, upper) == (MEMBER_TOKEN, OTHER_TOKEN)


def test_expiry_during_patch_repair_is_terminal_no_shape_writer_or_look(harness, monkeypatch):
    write_state(harness)
    key, shape_key, _ = seed_order_shape(harness)
    before = shape_row(key, shape_key)
    harness.app.order_status = "123"  # grounded, but the wrong answer form: a patchable non-auth replay failure
    real_apply_patch = drift.apply_patch

    def expire_while_patching(code, edits):
        harness.app.expire("member")
        return real_apply_patch(code, edits)

    monkeypatch.setattr(drift, "apply_patch", expire_while_patching)
    out = sg.solve_script(task_for(harness, "Check order #101 status"), "fake", reuse=True, max_writes=1)
    assert out["auth_expired"] is True
    assert not out["verified"] and out["answer"] is None
    assert [kind for kind, _ in harness.fake.calls] == ["patch"]
    assert "match" not in out  # the exact replay's terminal auth failure never falls through to shape reuse
    assert shape_row(key, shape_key) == before


def test_login_url_detection_uses_path_query_and_fresh_auth_wall_evidence():
    key = "auth.example#member"
    healthy = {"final_url": "https://auth.example/dashboard", "document_statuses": [200], "final_status": 200,
               "auth_wall": False, "final_text": "View sign in history", "final_controls": ["View sign in history"]}
    assert not auth.expired_run(healthy, key)

    legacy = dict(healthy)
    del legacy["auth_wall"]  # older runtimes have no explicit wall bit: the loose fallback still applies there
    assert auth.expired_run(legacy, key)

    redirected = {**healthy, "final_url": "https://auth.example/public",
                  "document_urls": ["https://auth.example/dashboard", "https://auth.example/login",
                                    "https://auth.example/public"]}
    assert auth.expired_run(redirected, key)


def test_runtime_records_login_inside_redirect_chain_even_when_final_page_is_public(harness):
    write_state(harness)
    key = f"{harness.app.host}#member"
    harness.app.mode = "chain"
    harness.app.expire("member")
    code = ("def run(page, params):\n"
            f"    goto(page, {harness.app.base + '/dashboard'!r})\n"
            "    return page_title(page)")
    path = wrapped_script(harness.tmp / "chain.py", "open the dashboard", code)
    res = sg.execute(path, key=key, params={})
    assert res["final_url"].endswith("/public")
    assert any(urllib.parse.urlsplit(u).path == "/login" for u in res.get("document_urls") or [])
    assert res.get("auth_wall") is False
    assert auth.expired_run(res, key)


def test_look_candidate_and_start_url_only_bundle_redact_signed_in_secrets(harness):
    write_state(harness)
    key = f"{harness.app.host}#member"
    install_map(harness, key)

    def prepare(base):
        m = copy.deepcopy(base)
        m["pages"] = [{"url": harness.app.base + "/mirror?x=" + MEMBER_TOKEN,
                       "title": "Mirror " + MEMBER_TOKEN, "h1": "Mirror " + MEMBER_TOKEN,
                       "headings": ["Mirror " + MEMBER_TOKEN]}]
        return m, 1

    assert store.save_look_candidate(key, prepare) == 1
    pending = json.dumps(store.pending_map(key), ensure_ascii=False)
    assert MEMBER_TOKEN not in pending and auth.REDACTED in pending
    exported = (harness.tmp / "maps_private" / auth.fs_name(key) / "v2.json").read_text(encoding="utf-8")
    assert MEMBER_TOKEN not in exported and auth.REDACTED in exported

    start_only = {"id": "start-only", "start_url": harness.app.base + "/dashboard",
                  "task": "Read the mirrored browser value", "auth_state": "member"}  # deliberately no "site"
    out = {"last_run": {"answer": MEMBER_TOKEN, "final_url": harness.app.base + "/mirror"},
           "errors": ["mirror value " + MEMBER_TOKEN], "answer": MEMBER_TOKEN, "scripts": [],
           "llm_calls": 0, "usd": 0.0}
    p = bundles.solve_bundle(harness.tmp / "bundles", "r", "signin_lifecycle", start_only, out, "fail")
    disk = p.read_text(encoding="utf-8")
    assert MEMBER_TOKEN not in disk and auth.REDACTED in disk


def test_direct_compiled_build_never_fetches_for_signed_in_tasks(harness, monkeypatch):
    calls = []

    def fetch(url, timeout=15.0):
        calls.append(url)
        return "<html><body>shipped</body></html>", url, 200

    monkeypatch.setattr(compiled, "fetch", fetch)
    monkeypatch.delenv("ATLAS_STORAGE_STATE", raising=False)
    code = "def run(page, params):\n    goto(page, 'u')\n    return 'shipped'"
    final_url = harness.app.base + "/orders/101"
    for kwargs in ({"site": f"{harness.app.host}#member"},
                   {"site": harness.app.host, "auth_state": "member"},
                   {"auth_state": "member"}):
        entry, why = compiled.build(code, final_url, "shipped", **kwargs)
        assert entry is None and why == "signed-in run"
    assert calls == []


def test_runtime_exact_redaction_preserves_grounding_and_refuses_secret_answers(harness, monkeypatch):
    current = {}
    monkeypatch.setattr(runtime, "_run_script", lambda *args: dict(current))
    final_url = harness.app.base + "/orders/101"
    current.update(answer="Token: blue", error=None, final_url=final_url, final_text="Page Token: red",
                   final_title="Order")
    res = runtime.run_script("unused.py", key=harness.app.host)
    assert res["answer"] == "Token: blue" and res["final_text"] == "Page Token: red"
    why = sg.grounding(res, harness.app.host)
    assert why and "not verbatim" in why  # Token: blue on a Token: red page must not collapse into [REDACTED]

    current.update(answer="Token: red")
    res = runtime.run_script("unused.py", key=harness.app.host)
    assert sg.grounding(res, harness.app.host) is None

    write_state(harness)
    current.update(answer="value " + MEMBER_TOKEN, final_text="value " + MEMBER_TOKEN)
    res = runtime.run_script("unused.py", key=f"{harness.app.host}#member")
    assert res["answer"] is None and "session secret" in res["error"]
    assert MEMBER_TOKEN not in json.dumps(res, ensure_ascii=False)


def test_write_file_preserves_valid_params_python_and_rejects_session_secret_literals(harness):
    write_state(harness)
    key = f"{harness.app.host}#member"
    code = ("def run(page, params):\n"
            "    token = params[\"word\"]\n"
            "    return token")
    path = sg.write_file(key, "Preserve the token parameter", code, 1)
    payload = sg.model_payload(path.read_text(encoding="utf-8"))
    assert payload == code
    compile(payload, str(path), "exec")  # exact redaction must never mutate validated Python into a syntax error
    assert 'token = params["word"]' in payload

    bad = "def run(page, params):\n    return " + repr(MEMBER_TOKEN)
    with pytest.raises(sg.GuardError) as excinfo:
        sg.write_file(key, "Never write secrets", bad, 2)
    assert "session secret" in str(excinfo.value) and MEMBER_TOKEN not in str(excinfo.value)


def test_sticky_auth_expiry_survives_more_than_twenty_later_navigations(harness):
    write_state(harness)
    key = f"{harness.app.host}#member"
    harness.app.mode = "chain"
    harness.app.expire("member")
    lines = ["def run(page, params):", f"    goto(page, {harness.app.base + '/dashboard'!r})"]
    for i in range(25):
        target = f"{harness.app.base}/public-{i}"
        lines.append(f"    goto(page, {target!r})")
    lines.append("    return page_title(page)")
    path = wrapped_script(harness.tmp / "sticky_expiry.py", "open pages", "\n".join(lines))
    res = sg.execute(path, key=key, params={})
    assert res["final_url"].endswith("/public-24")
    assert res.get("document_urls") and len(res["document_urls"]) == 20
    assert not any(urllib.parse.urlsplit(u).path == "/login" for u in res["document_urls"])
    assert res.get("saw_auth_expiry") is True
    assert auth.expired_run(res, key)


def test_save_shape_redacts_exact_session_values_in_shape_text_and_json_fields(harness):
    write_state(harness)
    key = f"{harness.app.host}#member"
    install_map(harness, key)
    path = wrapped_script(harness.tmp / "shape_secret.py", "safe", harness.fake.order_code())
    shape = f"read {MEMBER_TOKEN} value {{word}}"
    shape_key = store.save_shape(key, shape, "order", {"word": MEMBER_TOKEN}, str(path), {"kind": "text"},
                                 f"Read {MEMBER_TOKEN}", {"fixed": MEMBER_TOKEN})
    row = next(s for s in store.shapes_for(key) if s["key"] == shape_key)
    assert MEMBER_TOKEN not in json.dumps(row, ensure_ascii=False)
    assert row["shape"] == f"read {auth.REDACTED} value {{word}}"
    assert row["slots"]["word"] == auth.REDACTED
    assert row["fixed"]["fixed"] == auth.REDACTED
    assert row["example_task"] == f"Read {auth.REDACTED}"


def test_look_prompt_redacts_exact_session_values_before_navigator_model(harness, monkeypatch):
    write_state(harness)
    key = f"{harness.app.host}#member"
    prompts = []

    def capture(model, system, user, **kw):
        prompts.append(user)
        return {"json": {"action": "done", "target": "", "reason": "captured"}, "usd": 0.0, "latency_s": 0.0}

    monkeypatch.setattr(sg.llm, "call", capture)
    nav = look.Navigator({"task": "inspect the mirror", "id": "look-redact"}, key, "fake", lambda *_: None)
    secret_url = harness.app.base + "/mirror?x=" + MEMBER_TOKEN
    obs = look.Observation(secret_url, 200, "Mirror " + MEMBER_TOKEN, "a11y " + MEMBER_TOKEN,
                           "text " + MEMBER_TOKEN, "excerpt " + MEMBER_TOKEN, [],
                           [{"href": secret_url + "&y=1", "text": "link " + MEMBER_TOKEN, "score": 3,
                             "hidden": False, "index": 0}], False)
    step = nav._call(obs, time.monotonic() + 5, "instruction " + MEMBER_TOKEN)
    assert step and prompts
    assert MEMBER_TOKEN not in prompts[0]
    data = json.loads(prompts[0].split("Current page data (JSON):\n", 1)[1])
    values = [data["url"], data["title"], data["text_excerpt"], data["a11y"],
              data["links"][0]["href"], data["links"][0]["text"]]
    assert all(auth.REDACTED in value for value in values)
    assert obs.url == secret_url  # only the model-facing copy is redacted; navigation state is not mutated


def test_globe_checks_auth_expiry_before_reuse_check(monkeypatch):
    expired = {"final_url": "https://x.example/public", "auth_wall": False, "saw_auth_expiry": True}
    calls = []
    monkeypatch.setattr(globe.store, "get", lambda _site: {})
    monkeypatch.setattr(globe.sg, "reuse_check", lambda *args, **kwargs: calls.append((args, kwargs)) or None)
    assert globe.reuse_why(expired, {}, "x.example#member") == "auth_expired"
    assert calls == []
    healthy = {"final_url": "https://x.example/public", "auth_wall": False}
    assert globe.reuse_why(healthy, {}, "x.example#member") is None
    assert len(calls) == 1


def test_password_form_action_matches_login_path_not_login_hostname():
    pw = pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_content("<form action='https://login.example/account/change-password'>"
                         "<input type='password' name='new'></form>")
        wall = page.evaluate(rt.AUTH_WALL_JS)
        assert wall["password"] is True and wall["login_action"] is False
        assert not bool(wall["password"] and (wall["login_text"] or wall["login_action"]))
        page.set_content("<form action='https://example.com/login'><input type='password' name='p'></form>")
        assert page.evaluate(rt.AUTH_WALL_JS)["login_action"] is True
        browser.close()


def test_atomic_write_uses_exclusive_temp_file_and_replace(tmp_path, monkeypatch):
    target = tmp_path / "v1.json"
    target.write_text("old", encoding="utf-8")
    opened, replaced = [], []
    real_open, real_replace = os.open, os.replace

    def open_spy(path, flags, mode):
        opened.append((Path(path), flags, mode))
        return real_open(path, flags, mode)

    def replace_spy(src, dst):
        replaced.append((Path(src), Path(dst)))
        return real_replace(src, dst)

    monkeypatch.setattr(os, "open", open_spy)
    monkeypatch.setattr(os, "replace", replace_spy)
    store._atomic_write(target, "new")
    assert target.read_text(encoding="utf-8") == "new"
    assert len(opened) == 1 and len(replaced) == 1
    tmp, flags, mode = opened[0]
    assert tmp.parent == tmp_path and tmp.name.startswith(".v1.json.") and tmp.name.endswith(".tmp")
    assert flags & os.O_CREAT and flags & os.O_EXCL and flags & os.O_WRONLY
    assert mode == 0o600
    assert replaced == [(tmp, target)] and not tmp.exists()


def test_save_and_look_candidate_exports_use_atomic_writer(harness, monkeypatch):
    key = f"{harness.app.host}#member"
    calls = []
    real_atomic_write = store._atomic_write

    def spy(path, text):
        calls.append(Path(path))
        return real_atomic_write(path, text)

    monkeypatch.setattr(store, "_atomic_write", spy)
    install_map(harness, key)
    export_dir = harness.tmp / "maps_private" / auth.fs_name(key)
    assert export_dir / "v1.json" in calls
    calls.clear()
    assert store.save_look_candidate(key, lambda current: (current, 1)) == 1
    assert export_dir / "v2.json" in calls


def test_runtime_redaction_uses_storage_snapshot_from_before_execution(harness, monkeypatch):
    write_state(harness)
    key = f"{harness.app.host}#member"

    def fake_run(path, timeout, params, state):
        saved = json.loads(Path(state).read_text(encoding="utf-8"))
        assert saved["cookies"][0]["value"] == MEMBER_TOKEN
        write_state(harness, token=OTHER_TOKEN)  # rotate the on-disk state while this run is executing
        return {"answer": "ok", "error": None, "final_url": harness.app.base + "/orders/101",
                "final_text": "mirror " + MEMBER_TOKEN, "final_title": "Order"}

    monkeypatch.setattr(runtime, "_run_script", fake_run)
    res = runtime.run_script("unused.py", key=key)
    assert MEMBER_TOKEN not in json.dumps(res, ensure_ascii=False)
    assert res["final_text"] == "mirror " + auth.REDACTED


def test_look_navigation_uses_snapshot_secrets_without_reloading_state(harness, monkeypatch):
    write_state(harness)
    key = f"{harness.app.host}#member"
    calls = []
    real_secret_values = auth.secret_values

    def spy(secret_key):
        calls.append(secret_key)
        return real_secret_values(secret_key)

    def done_call(model, system, user, **kw):
        return {"json": {"action": "done", "target": "", "reason": "done"}, "usd": 0.0, "latency_s": 0.0}

    monkeypatch.setattr(auth, "secret_values", spy)
    monkeypatch.setattr(look.llm, "call", done_call)
    nav = look.Navigator({"task": "open the dashboard", "id": "snapshot"}, key, "fake", lambda *_: None)
    nav.navigate(None, harness.app.base + "/dashboard", "script failed")
    assert nav.secrets == [MEMBER_TOKEN]
    assert calls == []


def _fail_writer_response():
    return {"shape": "failing script", "params": {}, "code": "def run(page, params):\n    return 'wrong'"}


def _failed_run(harness):
    return {"answer": "wrong", "error": None, "final_url": harness.app.base + "/dashboard",
            "final_text": "Dashboard", "final_title": "Dashboard", "final_links": [], "final_controls": [],
            "final_status": 200}


def _block_site_probe(monkeypatch):
    monkeypatch.setattr(sg.siteprobe, "probe",
                        lambda url: {"url": url, "status": 200, "title": "", "verdict": "ok", "error": ""})


def test_look_fallback_never_accepts_redacted_or_secret_answer_or_quote(harness, monkeypatch):
    write_state(harness)
    key = f"{harness.app.host}#member"
    install_map(harness, key)
    monkeypatch.setenv("ATLAS_LOOK", "1")
    monkeypatch.setenv("ATLAS_ESCALATION_LOG", str(harness.tmp / "escalations.jsonl"))
    _block_site_probe(monkeypatch)
    monkeypatch.setattr(sg, "execute", lambda *args, **kwargs: dict(_failed_run(harness)))
    monkeypatch.setattr(look, "write_discoveries", lambda *args: 0)
    current = {}
    verify_prompts = []

    def fake_navigate(self, *args, **kwargs):
        self.last = current["obs"]
        self._secrets = [MEMBER_TOKEN]

    def fake_fallback(self):
        return current["obs"].answer_run(current["answer"])

    def fake_llm(model, system, user, **kw):
        if system is sg.WRITER:
            return FakeLLM.response(_fail_writer_response())
        if system is sg.VERIFIER:
            verify_prompts.append(user)
            return FakeLLM.response({"verdict": "pass", "answer_span": current.get("quote", ""),
                                     "reason": "fake pass", "next": ""})
        return FakeLLM.response({})

    monkeypatch.setattr(look.Navigator, "navigate", fake_navigate)
    monkeypatch.setattr(look.Navigator, "fallback", fake_fallback)
    monkeypatch.setattr(sg.llm, "call", fake_llm)

    cases = [
        (auth.REDACTED, "safe value"),
        (MEMBER_TOKEN, "safe value"),
        ("safe value", auth.REDACTED),
        ("safe value", MEMBER_TOKEN),
    ]
    for answer, quote in cases:
        text = f"safe value appears here with {MEMBER_TOKEN} and {auth.REDACTED}"
        current.update(answer=answer, quote=quote,
                       obs=look.Observation(harness.app.base + "/dashboard", 200, "Dashboard", "a11y", text,
                                            text, [], [], False))
        out = sg.solve_script(task_for(harness, "Read the safe value"), "fake", max_writes=1)
        assert not out["verified"] and out["answer"] is None and not out.get("fallback_answer")
        assert any("look fallback" in e and "redacted or contains a session secret" in e for e in out["errors"])
    assert verify_prompts
    assert all(MEMBER_TOKEN not in prompt for prompt in verify_prompts)


def test_repair_writer_and_look_records_redact_exact_session_values(harness, monkeypatch):
    write_state(harness)
    key = f"{harness.app.host}#member"
    install_map(harness, key)
    escalation_log = harness.tmp / "escalations.jsonl"
    monkeypatch.setenv("ATLAS_LOOK", "1")
    monkeypatch.setenv("ATLAS_ESCALATION_LOG", str(escalation_log))
    _block_site_probe(monkeypatch)
    monkeypatch.setattr(sg, "execute", lambda *args, **kwargs: dict(_failed_run(harness)))
    monkeypatch.setattr(look, "write_discoveries", lambda *args: 0)
    writer_prompts = []
    secret_url = harness.app.base + "/mirror/" + MEMBER_TOKEN

    def fake_navigate(self, *args, **kwargs):
        self._secrets = [MEMBER_TOKEN]
        self.steps.append({"action": "goto", "target": secret_url, "reason": "reason " + MEMBER_TOKEN,
                           "ok": True, "url_after": secret_url})

    def fake_llm(model, system, user, **kw):
        if system is sg.WRITER:
            writer_prompts.append(user)
            return FakeLLM.response(_fail_writer_response())
        return FakeLLM.response({"verdict": "fail", "reason": "no fallback", "next": ""})

    monkeypatch.setattr(look.Navigator, "navigate", fake_navigate)
    monkeypatch.setattr(sg.llm, "call", fake_llm)
    task = task_for(harness, "Read the value " + MEMBER_TOKEN)
    task["start_url"] = harness.app.base + "/dashboard?next=" + MEMBER_TOKEN
    out = sg.solve_script(task, "fake", max_writes=2)

    assert len(writer_prompts) == 2
    assert all(MEMBER_TOKEN not in prompt for prompt in writer_prompts)
    assert any(auth.REDACTED in prompt for prompt in writer_prompts)
    assert MEMBER_TOKEN not in json.dumps(out["look"]["steps"], ensure_ascii=False)
    line = escalation_log.read_text(encoding="utf-8").splitlines()[0]
    assert MEMBER_TOKEN not in line
    record = json.loads(line)
    assert record["task"] == "Read the value " + auth.REDACTED
    assert auth.REDACTED in json.dumps(record["steps"], ensure_ascii=False)


@pytest.mark.parametrize("mode", ["redirect", "401", "wall", "chain"])
def test_look_tracks_sticky_auth_expiry_and_refuses_public_fallback(harness, mode):
    write_state(harness)
    key = f"{harness.app.host}#member"
    harness.app.mode = mode
    harness.app.expire("member")
    nav = look.Navigator({"task": "open the dashboard", "id": f"look-{mode}"}, key, "fake", lambda *_: None)
    nav.navigate(None, harness.app.base + "/dashboard", "script failed")
    assert nav.saw_auth_expiry is True
    assert nav.auth_expired is True
    assert nav.fallback() is None


def test_look_auth_expiry_is_terminal_in_solve(harness, monkeypatch):
    write_state(harness)
    key = f"{harness.app.host}#member"
    install_map(harness, key)
    monkeypatch.setenv("ATLAS_LOOK", "1")
    monkeypatch.setenv("ATLAS_ESCALATION_LOG", str(harness.tmp / "escalations.jsonl"))
    _block_site_probe(monkeypatch)
    monkeypatch.setattr(sg, "execute", lambda *args, **kwargs: dict(_failed_run(harness)))
    monkeypatch.setattr(look, "write_discoveries", lambda *args: 0)

    def expired_navigate(self, *args, **kwargs):
        self._secrets = [MEMBER_TOKEN]
        self.saw_auth_expiry = self.auth_expired = True

    def fake_llm(model, system, user, **kw):
        if system is sg.WRITER:
            return FakeLLM.response(_fail_writer_response())
        return FakeLLM.response({"verdict": "fail", "reason": "no", "next": ""})

    monkeypatch.setattr(look.Navigator, "navigate", expired_navigate)
    monkeypatch.setattr(sg.llm, "call", fake_llm)
    out = sg.solve_script(task_for(harness, "Read the safe value"), "fake", max_writes=1)
    assert out["auth_expired"] is True
    assert not out["verified"] and out["answer"] is None and not out.get("fallback_answer")
    assert any("look: auth_expired" in e for e in out["errors"])


def test_store_save_redacts_exact_session_values_in_version_notes(harness):
    write_state(harness)
    key = f"{harness.app.host}#member"
    m = {"site": key, "base_url": harness.app.base + "/", "templates": [], "connectors": [],
         "site_actions": [], "pages": [], "links": []}
    version = store.save(key, m, None, ["uncertain because " + MEMBER_TOKEN], 0.0)
    assert store.notes(key, version) == ["uncertain because " + auth.REDACTED]
    raw = store.conn().execute("SELECT notes_json FROM versions WHERE site=? AND version=?",
                               (key, version)).fetchone()[0]
    assert MEMBER_TOKEN not in raw and auth.REDACTED in raw


def test_globe_heal_marks_auth_expired_rows_and_counts_not_broken(tmp_path, monkeypatch, capsys):
    script = tmp_path / "script.py"
    script.write_text("def run(page, params):\n    return 'x'\n", encoding="utf-8")
    patch_calls = []

    def invoke(run_res, patch_result):
        row = {"site": "x.example#member", "task_key": "task", "status": "broken", "drift": None,
               "why": "stale", "s": 0.0}
        rep = {"rows": [row], "counts": {"pass": 0, "drift": 0, "broken": 1, "healed": 0}, "total": 1}
        entry = {"path": str(script), "params": {}, "key": "shape", "shape": "shape"}
        monkeypatch.setattr(sys, "argv", ["globe", "--heal", "fake", "--json"])
        monkeypatch.setattr(globe.drift, "sweep", lambda run, check, site=None: rep)
        monkeypatch.setattr(globe.store, "indexed_task", lambda site, key: entry)
        monkeypatch.setattr(globe.store, "get", lambda site: {})
        monkeypatch.setattr(globe.sg, "execute", lambda *args, **kwargs: dict(run_res))
        monkeypatch.setattr(globe.sg, "reuse_check", lambda *args, **kwargs: "stale")

        def patcher(*args, **kwargs):
            patch_calls.append(True)
            return patch_result

        monkeypatch.setattr(globe.sg, "patch_repair", patcher)
        assert globe.main() == 0
        return json.loads(capsys.readouterr().out)

    expired = {"answer": None, "error": None, "auth_expired": True, "final_url": "https://x.example/public"}
    got = invoke(expired, None)
    assert got["rows"][0]["status"] == "auth_expired"
    assert got["counts"]["broken"] == 0 and got["counts"]["auth_expired"] == 1
    assert not patch_calls

    healthy = {"answer": "x", "error": None, "final_url": "https://x.example/page", "final_text": "x"}
    got = invoke(healthy, sg.PATCH_AUTH_EXPIRED)
    assert got["rows"][0]["status"] == "auth_expired"
    assert got["counts"]["broken"] == 0 and got["counts"]["auth_expired"] == 1
    assert len(patch_calls) == 1
