"""Transport, receipt and MCP boundary tests. No browser, resolver, or network connection."""
import argparse
import io
import json
import subprocess
import time
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import anyio
import pytest
from mcp import types
from mcp.shared.message import SessionMessage
from playwright import sync_api

from atlas import compiled, contract, crawl, rt, runtime, scriptgen, siteprobe, verify, worker
from atlas.compass import mcp_server, mcp_session
from atlas.compass.models import CompassResult, receipt_public_dict


class Request:
    def __init__(self, method="GET", url="https://one.test/data"):
        self.method, self.url = method, url
        self.resource_type, self.post_data = "fetch", ""

    def is_navigation_request(self):
        return False


def test_occurrences_and_dispositions_survive_browser_to_public_audit():
    out = {}
    audit = rt._BrowserRequestAudit(out, {}, [])
    for method, disposition in (("GET", "sent"), ("GET", "sent"), ("POST", "local_abort"), ("PUT", None)):
        r = Request(method)
        audit.observe(r)
        if disposition == "sent":
            audit.response(SimpleNamespace(request=r))
        elif disposition == "local_abort":
            route = Mock(request=r)
            rt._abort_route(SimpleNamespace(_atlas_request_audit=audit), route)
            route.abort.assert_called_once()
    other = Request()
    audit.response(SimpleNamespace(request=other))  # belongs to a previous step
    rec = contract.receipt_from_solve({"task": "Inspect", "site": "one.test"}, out)
    pub = receipt_public_dict(rec)
    rows = pub["requests"]
    assert [r["disposition"] for r in rows] == ["sent", "sent", "local_abort", "indeterminate"]
    assert len({r["occurrence_id"] for r in rows}) == 4
    assert all(r["navigation"] is False for r in rows)
    assert [(e["method"], e["disposition"]) for e in rec.side_effects] == [("PUT", "indeterminate")]
    trusted, detail = mcp_session._commit_safety_audit(CompassResult(status="abstained", receipts=[pub]))
    assert trusted["http_request_count"] == 2 and trusted["local_abort_count"] == 1
    assert trusted["indeterminate_request_count"] == 1 and trusted["audit_status"] == "unknown"
    assert trusted["write_request_count"] == trusted["write_side_effect_count"] == 0
    assert len(detail["http_requests"]) == 4 and not detail["write_side_effects"]


def test_identical_legacy_attempts_are_not_deduplicated_but_last_run_is_a_projection():
    def attempt():
        return {"requests": [["POST", "https://one.test/save", False, False]]}
    rec = contract.receipt_from_solve({"task": "Inspect", "site": "one.test"},
                                      {"attempts": [attempt(), attempt()], "last_run": attempt()})
    rows = receipt_public_dict(rec)["requests"]
    assert len(rows) == 2 and rows[0] == rows[1]


def test_new_context_locks_proxy_to_http_authorities_and_blocks_service_workers(monkeypatch):
    deny = Mock()
    deny.getsockname.return_value = ("127.0.0.1", 32123)
    monkeypatch.setattr(rt.socket, "socket", lambda *args: deny)
    monkeypatch.setenv("ATLAS_PARAMS", json.dumps({"__atlas_allowed_hosts": ["one.test", "*.one.test:8443"]}))
    browser = Mock()
    ctx, _ = worker._new_session(browser)
    opts = browser.new_context.call_args.kwargs
    assert opts["service_workers"] == "block"
    assert opts["proxy"]["server"] == "http://127.0.0.1:32123"
    assert set(opts["proxy"]["bypass"].split(",")) == {
        "<-loopback>", "http://one.test:80", "https://one.test:443",
        "http://*.one.test:8443", "https://*.one.test:8443"}
    assert rt._chromium_direct_rules(["*", "<local>", ".one.test", "ok.test,evil.test"]) == "<-loopback>"
    assert ctx._atlas_transport_hosts == {"one.test", "*.one.test:8443"}
    ctx.add_init_script.assert_called_once_with(rt._WORKER_GUARD_JS)
    methods = [call[0] for call in ctx.method_calls]
    assert methods.index("add_init_script") < methods.index("new_page")
    ctx.on.call_args.args[1](ctx)
    deny.close.assert_called_once()


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "[::1]"])
def test_proxy_removes_implicit_loopback_and_allows_only_explicit_authority(host):
    url = f"http://{host}:8123/"
    assert rt._chromium_direct_rules(()) == "<-loopback>"
    assert not rt._browser_url_allowed_by_host_policy(url, ())

    grant = (f"{host}:8123",)
    assert rt._chromium_direct_rules(grant).split(",") == [
        "<-loopback>", f"http://{host}:8123", f"https://{host}:8123",
    ]
    assert rt._browser_url_allowed_by_host_policy(url, grant)
    assert not rt._browser_url_allowed_by_host_policy(f"http://{host}:8124/", grant)
    for other in {"localhost", "127.0.0.1", "127.0.0.2", "[::1]"} - {host}:
        assert not rt._browser_url_allowed_by_host_policy(f"http://{other}:8123/", grant)
    assert rt._chromium_direct_rules(("[::1%25eth0]:8123",)) == "<-loopback>"


def test_strict_crawl_checks_subresources_and_their_redirects_before_follow():
    page = Mock()
    check = Mock(return_value=True)
    guard = crawl.DocumentNavigationGuard(page, check, strict=True, envelope=("one.test",))
    page.context.route_web_socket.call_args.args[1](ws := Mock())
    ws.close.assert_called_once()
    ws.connect_to_server.assert_not_called()
    route = Mock(request=Request("GET", "https://outside.test/img"))
    guard._route(route)
    route.abort.assert_called_once()
    route.fallback.assert_not_called()
    session = guard._cdp_session
    assert session.send.call_args.args == ("Fetch.enable", {"patterns": [{"urlPattern": "*", "requestStage": "Response"}]})
    paused = session.on.call_args.args[1]
    event = {"requestId": "r1", "request": {"url": "https://one.test/assets", "method": "GET"},
             "responseStatusCode": 302, "responseHeaders": [{"name": "Location", "value": "//outside.test/a"}],
             "resourceType": "XHR"}
    paused(event)
    assert session.send.call_args.args[0] == "Fetch.failRequest"
    event["responseHeaders"][0]["value"] = "/permitted"
    paused(event)
    assert session.send.call_args.args[0] == "Fetch.continueRequest"


def test_persistent_write_route_denies_idle_and_fails_closed_without_socket_interception(monkeypatch):
    ctx = Mock(spec=["route", "route_web_socket", "on", "remove_listener", "expose_function", "add_init_script",
                     "pages", "new_cdp_session", "set_offline"])
    page = Mock()
    page.is_closed.return_value = False
    ctx._atlas_worker_guard = True
    ctx.pages, page.workers = [page], []
    ctx.expose_function.side_effect = RuntimeError("stop before run")
    monkeypatch.setenv("ATLAS_PARAMS", "{}")
    monkeypatch.setenv("ATLAS_BLOCK_MEDIA", "0")
    monkeypatch.delenv("ATLAS_ALLOWED_HOSTS", raising=False)
    with pytest.raises(RuntimeError, match="stop before run"):
        rt.run_in_browser(None, Mock(), session_ctx=ctx, session_page=page, keep_open=True)
    route_write = next(c.args[1] for c in ctx.route.call_args_list if c.args[1].__name__ == "_write_budget")
    route = Mock(request=Request("POST", "https://another.test/save"))
    route_write(route)
    route.abort.assert_called_once()
    route.fallback.assert_not_called()
    ctx.set_offline.assert_called_once_with(True)
    ctx.route_web_socket.side_effect = RuntimeError("no socket interception")
    ctx._atlas_websockets_blocked = False
    runner = Mock()
    with pytest.raises(RuntimeError, match="no socket interception"):
        rt.run_in_browser(None, runner, session_ctx=ctx, session_page=page, keep_open=True)
    runner.assert_not_called()


def test_write_outside_active_page_fails_closed_when_owner_is_popup_or_unknown():
    main_frame = object()
    page, popup = SimpleNamespace(main_frame=main_frame), SimpleNamespace(main_frame=object())
    same = SimpleNamespace(frame=main_frame)
    child = SimpleNamespace(frame=SimpleNamespace(page=page))
    other = SimpleNamespace(frame=SimpleNamespace(page=popup))

    class FrameUnavailable:
        @property
        def frame(self):
            raise RuntimeError("request issued before the frame is created")

    assert rt._write_request_outside_task_page(same, page) is False
    assert rt._write_request_outside_task_page(child, page) is True
    assert rt._write_request_outside_task_page(same, None) is True
    assert rt._write_request_outside_task_page(other, page) is True
    assert rt._write_request_outside_task_page(FrameUnavailable(), page) is True


def test_worker_init_script_disables_constructors_before_document_code():
    # Run only the preload in a fresh JS realm, not in Chromium.
    program = """
const assert = require('node:assert/strict');
const vm = require('node:vm');
const context = vm.createContext({Worker: class {}, SharedWorker: class {}});
vm.runInContext(process.argv[1], context);
for (const name of ['Worker', 'SharedWorker']) {
  assert.throws(() => vm.runInContext(`new ${name}()`, context), {name: 'TypeError'});
  assert.equal(vm.runInContext(`Reflect.defineProperty(globalThis, '${name}', {value: class {}})`, context), false);
}
"""
    subprocess.run(["node", "-e", program, rt._WORKER_GUARD_JS], check=True, capture_output=True, timeout=10)


@pytest.mark.parametrize("expression", [
    """page.evaluate("() => new Worker('a.js')")""",
    """page.locator('iframe').evaluate_all("() => globalThis['SharedWorker']")""",
    """page.wait_for_function("() => !!window.Worker")""",
    """page.workers""", """page.expect_worker()""", """page.on('worker', lambda w: None)""",
])
def test_generated_script_cannot_use_worker_control_channels(expression):
    with pytest.raises(scriptgen.GuardError, match="control channel"):
        scriptgen.guard(f"def run(page):\n    return {expression}")


def test_persistent_worker_guard_precedes_pages_and_cannot_be_retrofitted(monkeypatch):
    monkeypatch.setenv("ATLAS_PARAMS", "{}")
    monkeypatch.delenv("ATLAS_ALLOWED_HOSTS", raising=False)
    browser = Mock()
    ctx, _ = worker._new_session(browser)
    assert [call[0] for call in ctx.method_calls] == ["add_init_script", "new_page"]
    assert ctx._atlas_worker_guard is True
    ctx.reset_mock()
    ctx.add_init_script.side_effect = RuntimeError("init script unavailable")
    with pytest.raises(RuntimeError, match="init script unavailable"):
        worker._new_session(browser)
    ctx.new_page.assert_not_called()
    ctx.close.assert_called_once()
    runner = Mock()
    with pytest.raises(RuntimeError, match="before creating any page"):
        rt.run_in_browser(None, runner, session_ctx=SimpleNamespace(), session_page=Mock(), keep_open=True)
    runner.assert_not_called()


def test_park_all_pages_reuse_sessions_and_reject_late_popup():
    first, popup = Mock(workers=[]), Mock(workers=[])
    ctx = Mock(spec=["pages", "new_cdp_session", "on", "set_offline", "close"])
    ctx.pages = [first, popup]
    events = []
    ctx.set_offline.side_effect = lambda value: events.append(("offline", value))
    ctx.new_cdp_session.side_effect = lambda p: Mock(send=lambda cmd, params: events.append((cmd, p, params["state"])))
    command = "Page.setWebLifecycleState"
    rt._set_session_parked(ctx, True)
    assert events[0] == ("offline", True)
    assert set(events[1:]) == {(command, first, "frozen"), (command, popup, "frozen")}
    events.clear()
    rt._set_session_parked(ctx, False)
    assert events[-1] == ("offline", False)
    assert set(events[:-1]) == {(command, first, "active"), (command, popup, "active")}
    assert ctx.new_cdp_session.call_count == 2
    ctx.pages = [popup]
    rt._set_session_parked(ctx, True)
    assert set(ctx._atlas_lifecycle_sessions) == {popup}
    ctx.on.call_args.args[1](Mock())  # page created after the snapshot may not run while parked
    ctx.close.assert_called_once()


@pytest.mark.parametrize("failure", ["frozen", "active", "worker"])
def test_unsafe_lifecycle_transition_evicts_worker_session(monkeypatch, tmp_path, failure):
    page = Mock(workers=[object()] if failure == "worker" else [])
    page.url = "about:blank"
    ctx = Mock(spec=["pages", "set_offline", "new_cdp_session", "on", "close", "route", "route_web_socket",
                     "expose_function", "add_init_script", "remove_listener"])
    ctx.pages = [page]
    ctx._atlas_worker_guard = True

    def send(command, params):
        if params["state"] == failure:
            raise RuntimeError(f"{failure} failed")
    ctx.new_cdp_session.return_value.send.side_effect = send
    if failure == "active":
        rt._set_session_parked(ctx, True)
    else:
        ctx.expose_function.side_effect = RuntimeError("stop before leaf; exercise finally parking")

    pw = Mock()
    monkeypatch.setattr(sync_api, "sync_playwright", lambda: nullcontext(pw))
    monkeypatch.setattr(worker, "_new_session", lambda browser: (ctx, page))
    monkeypatch.setenv("ATLAS_PARAMS", "{}")
    monkeypatch.setenv("ATLAS_EFFECT_CLASS", "read_only")
    monkeypatch.delenv("ATLAS_ALLOWED_HOSTS", raising=False)
    path = tmp_path / "leaf.py"
    path.write_text("def run(page): pass\n", encoding="ascii")
    request = json.dumps({"session_id": "s", "path": str(path)}) + "\n"
    proto = io.StringIO()
    with monkeypatch.context() as m:
        m.setattr(worker.sys, "stdin", io.StringIO(request * 2))
        m.setattr(worker.sys, "stdout", proto)
        worker._serve()
    _, first, retry = map(json.loads, proto.getvalue().splitlines())
    assert not first["ok"] and ("dedicated worker" if failure == "worker" else f"{failure} failed") in first["error"]
    assert not retry["ok"] and "SESSION_LOST" in retry["error"]
    ctx.close.assert_called_once()
    assert ctx.set_offline.call_args_list and all(c.args == (True,) for c in ctx.set_offline.call_args_list)
    assert "--disable-shared-workers" in pw.chromium.launch.call_args.kwargs["args"]


def test_uncapped_download_keeps_public_cdn_support(monkeypatch):
    monkeypatch.delenv("ATLAS_ALLOWED_HOSTS", raising=False)
    monkeypatch.setenv("ATLAS_PARAMS", json.dumps({"__atlas_allowed_host": "one.test"}))
    assert rt._check_url("https://cdn.test/p.pdf").hostname == "cdn.test"
    with pytest.raises(RuntimeError, match="non-public"):
        rt._public_ip("127.0.0.1")
    monkeypatch.setenv("ATLAS_PARAMS", json.dumps({"__atlas_allowed_hosts": ["one.test"]}))
    with pytest.raises(RuntimeError, match="operator"):
        rt._check_url("https://cdn.test/p.pdf")


def test_json_and_download_helpers_audit_response_and_refuse_off_scope_redirect_before_open(monkeypatch):
    audit = rt._BrowserRequestAudit({}, {}, [])
    monkeypatch.setattr(rt._EFFECT, "request_audit", audit, raising=False)
    monkeypatch.setenv("ATLAS_PARAMS", json.dumps({"__atlas_allowed_hosts": ["one.test"]}))
    opener = Mock()
    monkeypatch.setattr(rt.urllib.request, "build_opener", opener)
    with pytest.raises(RuntimeError, match="operator"):
        rt.http_json("https://two.test/data")
    opener.assert_not_called()
    request = rt.urllib.request.Request("https://one.test/data")
    monkeypatch.setattr(rt.urllib.request.AbstractHTTPHandler, "do_open", Mock(return_value=object()))
    rt._AuditHTTP().do_open(None, request)
    with pytest.raises(RuntimeError, match="operator"):
        rt._SafeRedirect().redirect_request(request, None, 302, "", {}, "https://two.test/redirect")
    assert [(r["url"], r["disposition"]) for r in audit.rows] == [
        ("https://two.test/data", "local_abort"), ("https://one.test/data", "sent"),
        ("https://two.test/redirect", "local_abort")]


@pytest.mark.parametrize("worker_enabled", ["0", "1"])
def test_strict_run_cannot_fall_back_to_a_stale_inlined_runtime(monkeypatch, worker_enabled):
    monkeypatch.setenv("ATLAS_WORKER", worker_enabled)
    monkeypatch.setattr(runtime.WORKER, "run", lambda *a, **kw: None)
    monkeypatch.setattr(runtime.subprocess, "run", Mock(side_effect=AssertionError))
    result = runtime._run_script("legacy.py", params={"__atlas_allowed_hosts": []})
    assert result["not_dispatched"] and result["requests"] == [] and "strict host envelope" in result["error"]


def test_held_out_verify_cannot_reload_off_scope_page_or_inherit_unscoped_context(monkeypatch):
    label = {"fields": [], "lists": [], "connectors": [], "kv": []}
    template = {"id": "p", "examples": ["https://two.test/"]}
    new_ctx = Mock(side_effect=RuntimeError("stopped at transport construction"))
    monkeypatch.setattr(verify, "_browser_context", new_ctx)
    with pytest.raises(ValueError, match="outside operator"):
        verify.verify_template(template, label, [], [], browser=Mock(), allowed_hosts=["one.test"])
    new_ctx.assert_not_called()
    template["examples"] = ["https://one.test/"]
    with pytest.raises(RuntimeError, match="transport construction"):
        verify.verify_template(template, label, [], [], browser=Mock(), allowed_hosts=["one.test"])
    assert new_ctx.call_args.args[1] == ("one.test",)


def test_compile_probe_evidence_is_policy_keyed_hop_checked_and_not_a_send(monkeypatch):
    start, final = "https://one.test/start", "https://one.test/final"
    probe = {"url": start, "final_url": final, "status": 200, "verdict": "ok", "redirect_chain": [final],
             "body_text": "<html><body><p id='answer'>Answer</p></body></html>"}
    stamp = time.time()
    siteprobe._CACHE[start] = stamp, probe
    validate = Mock()
    assert siteprobe.cached_compile_probe(start, ["one.test"], validate) is None
    siteprobe._CACHE[siteprobe._cache_key(start, ["one.test"])] = stamp, probe
    assert siteprobe.cached_compile_probe(final, ["one.test"], validate) is None
    validate.assert_not_called()
    monkeypatch.setattr(compiled, "validate_outbound_url", validate)
    monkeypatch.setattr(compiled, "_logged_fetch", lambda *_: pytest.fail("cache reuse made a request"))
    entry, why = compiled.build("def run(page): return 'Answer'", start, "Answer", allowed_hosts=["one.test"])
    assert why == "ok"
    assert [c.args[0] for c in validate.call_args_list] == [start, final]
    assert entry["compile_requests"] == entry["compile_request_audit"] == []
    assert entry["compile_probe_audit"]["redirect_chain"] == [final]
    probe["redirect_chain"] = ["https://www.one.test/intermediate", final]
    entry["compile_probe_audit"]["redirect_chain"] = probe["redirect_chain"]
    assert not scriptgen._compiled_entry_within_operator_hosts(entry, ["one.test"])
    with pytest.raises(ValueError, match="off-scope"):
        def strict(url):
            if not siteprobe.host_allowed(url, ["one.test"]):
                raise ValueError("off-scope")
        siteprobe.cached_compile_probe(start, ["one.test"], strict)


def test_stdio_oversize_id_never_dispatched_and_final_sdk_frame_is_checked():
    async def run():
        incoming, reader = anyio.create_memory_object_stream(2)
        writer, outgoing = anyio.create_memory_object_stream(2)
        bounded = mcp_server._FrameWriter(writer)
        admission = mcp_server._FrameReader(reader, bounded)
        for request_id in ("\x00" * 25, "ok"):
            await incoming.send(SessionMessage(types.JSONRPCRequest(jsonrpc="2.0", id=request_id, method="tools/call")))
        assert (await admission.receive()).message.id == "ok"
        rejected = (await outgoing.receive()).message
        assert rejected.id is None and rejected.error.code == -32600
        await bounded.send(SessionMessage(types.JSONRPCResponse(jsonrpc="2.0", id="ok", result={"x": "a" * 65536})))
        error = (await outgoing.receive()).message
        assert error.id == "ok" and len((error.model_dump_json(by_alias=True) + "\n").encode()) < 65536
    anyio.run(run)


def test_pinned_solve_raw_admission_precedes_validation_defaults_and_engine_construction():
    parser = mcp_session.add_policy_arguments(argparse.ArgumentParser())
    text = '{"goal":"read one.test","metadata":{"x":true},"max_time_s":30.0}'
    policy = mcp_session.policy_from_args(parser.parse_args(["--expected-solve-input-json", text]))
    assert policy.autonomous_only
    manager = mcp_session.CompassSessionManager(policy, engine_factory=Mock(side_effect=AssertionError))
    server = mcp_server.create_mcp_server(manager=manager)
    expected = json.loads(text)
    async def run():
        for args in ({**expected, "plan_reuse": True}, {**expected, "metadata": {"x": 1}}, {"goal": expected["goal"]}):
            with pytest.raises(ValueError, match="solve_input_mismatch"):
                await server.call_tool("compass_solve_goal", args)
        manager.solve_goal = Mock(return_value={"ok": True})
        await server.call_tool("compass_solve_goal", {**expected, "max_time_s": 30})
        manager.solve_goal.assert_called_once()
    anyio.run(run)
    with pytest.raises(ValueError, match="conflicts"):
        mcp_server.create_mcp_server(manager=manager, autonomous_only=False)
    for bad in ('{"goal":"a","goal":"b"}', '{"goal":"a","max_steps":true}', '{"goal":"a","extra":1}'):
        with pytest.raises(ValueError):
            mcp_session.CompassMCPPolicy(expected_solve_input_json=bad)


def test_persistent_write_route_checks_page_ownership_before_scope_or_limit_fallthrough(monkeypatch):
    ctx = Mock(spec=["route", "route_web_socket", "on", "remove_listener", "expose_function", "add_init_script",
                     "pages", "new_cdp_session", "set_offline"])
    main_frame = object()
    page = Mock()
    page.context = ctx
    page.main_frame = main_frame
    page.url = "https://example.test/"
    page.is_closed.return_value = False
    page.workers = []
    ctx.pages = [page]
    ctx._atlas_worker_guard = True
    monkeypatch.setenv("ATLAS_PARAMS", "{}")
    monkeypatch.setenv("ATLAS_BLOCK_MEDIA", "0")
    monkeypatch.delenv("ATLAS_ALLOWED_HOSTS", raising=False)
    routes = {}

    def exercise(active_page):
        assert active_page is page
        route_write = next(c.args[1] for c in ctx.route.call_args_list if c.args[1].__name__ == "_write_budget")

        child_request = Request("POST", "https://other.test/save")
        child_request.frame = SimpleNamespace(page=page)  # child of the task page, but not its main frame
        child_route = Mock(request=child_request)
        route_write(child_route)
        routes["child"] = child_route

        main_request = Request("POST", "https://other.test/save")
        main_request.frame = main_frame
        main_route = Mock(request=main_request)
        route_write(main_route)
        routes["main"] = main_route
        return None

    out = rt.run_in_browser(None, exercise, session_ctx=ctx, session_page=page, keep_open=True)
    assert out["error"] is None
    routes["child"].abort.assert_called_once()
    routes["child"].fallback.assert_not_called()
    # No write limit/scope: main-frame ownership passes, then ordinary fallthrough applies.
    routes["main"].fallback.assert_called_once()
    routes["main"].abort.assert_not_called()
