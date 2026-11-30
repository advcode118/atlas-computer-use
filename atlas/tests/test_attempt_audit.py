"""Audit completeness across attempts: a lost request log stays lost after a later repair (fail closed)."""
from concurrent.futures import Future

import httpx
import pytest

from atlas import contract, store
from atlas import scriptgen as sg
from atlas.contract import receipt_from_solve

from test_contract_requests import SITE, TwoAttemptWorld

TASK = {"id": "t", "site": SITE, "start_url": f"https://{SITE}/", "task": "What is the total on the service page?"}
FINAL = {"requests": [["GET", f"https://{SITE}/total", True, False]], "visited_urls": [f"https://{SITE}/total"]}


def _world(monkeypatch, tmp_path, runs):
    world = TwoAttemptWorld(monkeypatch, tmp_path, runs)
    monkeypatch.setattr(sg.siteprobe, "probe", lambda url: {})
    monkeypatch.setattr(sg.siteprobe, "external_reason", lambda probe: None)
    return world


def _assert_fail_closed(out, receipt):
    assert out["requests_truncated"] is True
    assert receipt.evidence["requests_truncated"] is True
    assert contract.REQUEST_AUDIT_TRUNCATED in receipt.errors  # the triager turns this into failed, unverified


@pytest.mark.parametrize("lost", [
    {"answer": None, "error": "TIMEOUT after 90s", "requests_lost": True},  # runtime worker timeout/kill dict
    {"answer": None, "error": "worker crashed", "requests": None},  # any attempt result without a request list
])
def test_lost_attempt_log_fails_closed_despite_a_successful_repair(monkeypatch, tmp_path, lost):
    world = _world(monkeypatch, tmp_path, [lost, FINAL])
    out = sg.solve_script(TASK, "fake")
    assert world.executed == 2 and not out["verified"] and out["answer"] is None, out.get("errors")
    _assert_fail_closed(out, receipt_from_solve(TASK, out))


def test_exception_mid_attempt_marks_the_log_lost(monkeypatch, tmp_path):
    _world(monkeypatch, tmp_path, [FINAL])

    def crash(path, **kw):
        raise RuntimeError("browser died after navigating")

    monkeypatch.setattr(sg, "execute", crash)
    task = {**TASK, "task": "Save the service setting", "kind": "mutate", "effect_class": "session_write"}
    out = sg.solve_script(task, "fake")
    _assert_fail_closed(out, receipt_from_solve(task, out))


def test_exception_on_a_retryable_attempt_still_raises(monkeypatch, tmp_path):
    _world(monkeypatch, tmp_path, [FINAL])
    monkeypatch.setattr(sg, "execute", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("boom")))
    with pytest.raises(RuntimeError):
        sg.solve_script(TASK, "fake")


class FakePool:
    """Speculative submissions return a Future the test controls instead of running a browser."""

    def __init__(self, started_result=None):
        self.started_result = started_result
        self.calls = 0

    def submit(self, fn, *a, **kw):
        self.calls += 1
        f = Future()
        if self.started_result is not None:  # the run already started (and finished): cancel() cannot stop it
            f.set_running_or_notify_cancel()
            f.set_result(self.started_result)
        return f


def _spec_world(monkeypatch, tmp_path, pool):
    world = _world(monkeypatch, tmp_path, [FINAL, FINAL])
    world.verdicts = ["pass", "pass"]
    shape_path = tmp_path / "shape.py"
    shape_path.write_text("def run(page, params):\n    return None\n", encoding="utf-8")
    shape = {"key": "k1", "path": str(shape_path), "shape": "a total", "fixed": {}, "answer_sig": {}}
    monkeypatch.setenv("ATLAS_SPEC", "1")
    monkeypatch.setenv("ATLAS_INTENT", "0")
    monkeypatch.setattr(store, "shapes_for", lambda site: [shape])
    monkeypatch.setattr(store, "indexed_task", lambda site, text: None)
    monkeypatch.setattr(store, "verified_script", lambda site, text: None)
    monkeypatch.setattr(sg, "template_fill", lambda text, shapes: (None, {}))
    monkeypatch.setattr(sg, "spec_guess", lambda text, shapes: (shape, {}))
    monkeypatch.setattr(sg, "_match", lambda task, shapes, model, spend: (None, {}, "no match"))
    monkeypatch.setattr(sg, "_pool", lambda: pool)
    return world


def test_cancelled_before_start_speculative_run_is_not_lost(monkeypatch, tmp_path):
    pool = FakePool()
    world = _spec_world(monkeypatch, tmp_path, pool)
    out = sg.solve_script(TASK, "fake", reuse=True)
    assert pool.calls == 1 and out["spec"]["run_used"] is False and out["verified"], out.get("errors")
    assert world.executed == 1  # only the written script ran
    assert "requests_truncated" not in out
    assert "requests_truncated" not in receipt_from_solve(TASK, out).evidence


def test_started_speculative_run_joins_the_audit(monkeypatch, tmp_path):
    spec_post = ["POST", f"https://{SITE}/spec-write", False, False]
    pool = FakePool(started_result={"answer": None, "requests": [spec_post]})
    _spec_world(monkeypatch, tmp_path, pool)
    out = sg.solve_script(TASK, "fake", reuse=True)
    assert out["verified"], out.get("errors")
    assert spec_post in out["requests_all"] and "requests_truncated" not in out
    receipt = receipt_from_solve(TASK, out)
    assert {"kind": "http_write", "method": "POST", "url": f"https://{SITE}/spec-write"} in receipt.side_effects


def test_started_speculative_run_without_a_log_is_lost(monkeypatch, tmp_path):
    pool = FakePool(started_result={"answer": None, "error": "TIMEOUT after 90s", "requests_lost": True})
    _spec_world(monkeypatch, tmp_path, pool)
    out = sg.solve_script(TASK, "fake", reuse=True)
    assert not out["verified"] and out["answer"] is None, out.get("errors")
    _assert_fail_closed(out, receipt_from_solve(TASK, out))


def _http_world(monkeypatch, handler, cx):
    """Real compiled.replay over an httpx MockTransport: the audit sees what was actually put on the wire."""
    monkeypatch.setattr(sg, "exact_binding_sha", lambda ix: "sha")
    monkeypatch.setattr(store, "compiled_for", lambda *a, **kw: cx)
    monkeypatch.setattr(sg.compiled, "WIDE_ON", lambda: True)
    monkeypatch.setattr(sg.compiled, "_TRANSPORT", httpx.MockTransport(handler))
    seen = []
    out = {"errors": []}
    got = sg._http_replay(TASK, SITE, {}, {"answer_sig": {}}, out, lambda *a: None, audit=seen.append)
    return got, out, seen


def _html(body: str) -> httpx.Response:
    return httpx.Response(200, html=f"<html><body>{body}</body></html>")


def test_compiled_replay_audits_redirect_hops_it_actually_sent(monkeypatch):
    search, moved, final = (f"https://{SITE}/search?q=total", f"https://{SITE}/results?q=total",
                            f"https://{SITE}/total")
    pages = {search: httpx.Response(302, headers={"location": moved}),
             moved: _html(f'<a href="{final}">total</a>'),
             final: httpx.Response(404, text="gone")}  # not HTML: the replay reads no answer
    cx = {"url": final, "hops": [search], "uses": 0}
    got, out, seen = _http_world(monkeypatch, lambda req: pages[str(req.url)], cx)
    assert got is None and out["errors"][0].startswith("http replay refused")  # refused: the browser path follows
    assert seen and seen[0]["requests"] == [["GET", search, True, False], ["GET", moved, True, False],
                                            ["GET", final, True, False]]


def test_compiled_replay_failure_does_not_invent_unreached_hops(monkeypatch):
    search, final = f"https://{SITE}/search?q=total", f"https://{SITE}/total"

    def handler(req):
        raise httpx.ConnectError("refused", request=req)
    cx = {"url": final, "hops": [search], "uses": 0}
    got, out, seen = _http_world(monkeypatch, handler, cx)
    assert got is None and "fetch: ConnectError" in out["errors"][0]
    # The failed send to the first hop is recorded; the final page was never reached, so it is not.
    assert seen[0]["requests"] == [["GET", search, True, False]]


def test_compiled_replay_without_a_log_leaves_the_audit_incomplete(monkeypatch):
    cx = {"url": f"https://{SITE}/total", "uses": 0}
    monkeypatch.setattr(sg, "exact_binding_sha", lambda ix: "sha")
    monkeypatch.setattr(store, "compiled_for", lambda *a, **kw: cx)
    monkeypatch.setattr(sg.compiled, "replay", lambda entry: {"answer": None, "error": "selector matched 0 elements"})
    seen = []
    sg._http_replay(TASK, SITE, {}, {"answer_sig": {}}, {"errors": []}, lambda *a: None, audit=seen.append)
    assert "requests" not in seen[0]  # nothing synthesized from the configured URL


def test_normal_two_attempt_log_is_complete(monkeypatch, tmp_path):
    first = {"requests": [["GET", f"https://{SITE}/hop", True, False]]}
    _world(monkeypatch, tmp_path, [first, FINAL])
    out = sg.solve_script(TASK, "fake")
    receipt = receipt_from_solve(TASK, out)
    assert out["verified"] and "requests_truncated" not in out
    assert "requests_truncated" not in receipt.evidence
    assert receipt.evidence["requests"] == [{"method": "GET", "url": f"https://{SITE}/hop"},
                                            {"method": "GET", "url": f"https://{SITE}/total"}]
