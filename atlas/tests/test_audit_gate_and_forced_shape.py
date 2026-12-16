"""N2: an incomplete request audit is never persisted as verified. N3: a forced shape_id constrains exact reuse."""
import json

import pytest

from atlas import contract
from atlas import scriptgen as sg
from atlas import store
from test_shape_target_binding import ALICE_URL, _index_alice_exact, _person_res, _save_alice_shape, _solver_world

TASK = {"id": "alice", "site": "people.test", "start_url": ALICE_URL, "task": "When was alice born?"}


def _truncated(res):
    return {**res, "requests_truncated": True}


def _llm(calls, answer="1970"):
    def call(model, system, user, **kw):
        calls.append(system)
        if system == sg.VERIFIER:
            payload = {"verdict": "pass", "answer_span": answer, "reason": "ok", "next": ""}
        elif system == sg.WRITER:
            payload = {"shape": "when was {person} born?", "params": {"person": "alice"},
                       "code": f"def run(page, params):\n    person = params['person']\n    return '{answer}'"}
        else:
            raise AssertionError(f"unexpected model prompt: {system[:80]}")
        return {"json": payload, "text": json.dumps(payload), "usd": 0.0, "latency_s": 0.0}
    return call


def _uses(site, key):
    return next((s["uses"] for s in store.shapes_for(site) if s["key"] == key), None)


def test_truncated_audit_on_a_fresh_write_saves_no_shape_binding_or_signature(monkeypatch, tmp_path):
    site = _solver_world(monkeypatch, tmp_path)
    monkeypatch.setattr(sg, "execute", lambda *a, **k: _truncated(_person_res("alice", "1970")))
    monkeypatch.setattr(sg.llm, "call", _llm([]))
    out = sg.solve_script(dict(TASK), "model", reuse=True, legacy=False)

    assert out["verified"] is False and out.get("answer") is None
    assert any(contract.REQUEST_AUDIT_TRUNCATED in e for e in out["errors"])
    assert store.shapes_for(site) == []
    assert store.indexed_task(site, TASK["task"], start_url=TASK["start_url"]) is None
    assert store.shape_bindings(site) == []
    receipt = contract.receipt_from_solve(contract.StepSpec.from_task(dict(TASK)), out, site=site)
    assert receipt.status != "ok" and receipt.verified is False


def test_lost_request_log_is_an_incomplete_audit_too(monkeypatch, tmp_path):
    site = _solver_world(monkeypatch, tmp_path)
    res = _person_res("alice", "1970")
    res.pop("requests")
    monkeypatch.setattr(sg, "execute", lambda *a, **k: dict(res))
    monkeypatch.setattr(sg.llm, "call", _llm([]))
    out = sg.solve_script(dict(TASK), "model", reuse=True, legacy=False)
    assert out["verified"] is False
    assert store.shapes_for(site) == [] and store.indexed_task(site, TASK["task"], start_url=TASK["start_url"]) is None


def test_truncated_audit_on_an_exact_replay_is_not_accepted_or_credited(monkeypatch, tmp_path):
    site = _solver_world(monkeypatch, tmp_path)
    key = _save_alice_shape(tmp_path, site)
    _index_alice_exact(site, key)
    before = _uses(site, key)
    calls = []
    monkeypatch.setattr(sg, "execute", lambda *a, **k: _truncated(_person_res("alice", "1970")))
    monkeypatch.setattr(sg.llm, "call", _llm(calls))
    out = sg.solve_script(dict(TASK), "model", reuse=True, legacy=False)

    assert out["verified"] is False and out.get("answer") is None
    assert _uses(site, key) == before
    assert any(contract.REQUEST_AUDIT_TRUNCATED in e for e in out["errors"])


def test_complete_audit_still_saves_and_replays_zero_call(monkeypatch, tmp_path):
    site = _solver_world(monkeypatch, tmp_path)
    monkeypatch.setattr(sg, "execute", lambda *a, **k: _person_res("alice", "1970"))
    monkeypatch.setattr(sg.llm, "call", _llm([]))
    out = sg.solve_script(dict(TASK), "model", reuse=True, legacy=False)
    assert out["verified"] is True and store.indexed_task(site, TASK["task"], start_url=TASK["start_url"]) is not None

    monkeypatch.setattr(sg.llm, "call", lambda *a, **k: pytest.fail("exact replay should be zero-call"))
    again = sg.solve_script(dict(TASK), "model", reuse=True, legacy=False)
    assert again["verified"] is True and again["reuse"] == "exact" and again["llm_calls"] == 0


def test_truncated_audit_on_a_legacy_replay_is_not_accepted(monkeypatch, tmp_path):
    site = _solver_world(monkeypatch, tmp_path)
    legacy = tmp_path / "legacy.py"
    legacy.write_text("def run(page, params):\n    return '1970'\n", encoding="utf-8")
    monkeypatch.setattr(store, "verified_script", lambda *a, **k: str(legacy))
    monkeypatch.setattr(sg, "execute", lambda *a, **k: _truncated(_person_res("alice", "1970")))
    monkeypatch.setattr(sg.llm, "call", lambda *a, **k: pytest.fail("an unaudited legacy hit must not verify"))

    out = sg.solve_script(dict(TASK), "model", max_writes=0, reuse=True, legacy=True)

    assert out["verified"] is False and out.get("answer") is None
    assert any(contract.REQUEST_AUDIT_TRUNCATED in e for e in out["errors"])
    assert store.shapes_for(site) == [] and store.indexed_task(site, TASK["task"], start_url=TASK["start_url"]) is None


def test_forced_shape_id_skips_another_shapes_exact_binding(monkeypatch, tmp_path):
    site = _solver_world(monkeypatch, tmp_path)
    key = _save_alice_shape(tmp_path, site)
    _index_alice_exact(site, key)
    monkeypatch.setattr(sg, "execute", lambda *a, **k: _person_res("alice", "1970"))
    calls = []
    monkeypatch.setattr(sg.llm, "call", _llm(calls))
    out = sg.solve_script(dict(TASK), "model", reuse=True, legacy=False, shape_id="someothershape")

    assert out.get("reuse") != "exact"
    assert any("exact replay skipped" in e and "not the forced shape" in e for e in out["errors"])
    assert calls  # no zero-call donor hit: the forced shape had to be solved on its own

    # Since exact keys include the start URL (bafde7e6), the forced-other-shape solve above owns this URL's exact
    # row; the forced shape is then reused through its own shape binding: verifier only, never a new write.
    again = []
    monkeypatch.setattr(sg.llm, "call", _llm(again))
    same = sg.solve_script(dict(TASK), "model", reuse=True, legacy=False, shape_id=key)
    assert same["verified"] is True and same["shape_key"] == key and sg.WRITER not in again


def test_forced_shape_id_is_enforced_before_the_http_exact_lookup(monkeypatch, tmp_path):
    site = _solver_world(monkeypatch, tmp_path)
    key = _save_alice_shape(tmp_path, site)
    _index_alice_exact(site, key)
    monkeypatch.setattr(sg, "HTTP_ON", lambda: True)
    monkeypatch.setattr(store, "compiled_for", lambda *a, **k: {"uses": 1, "url": ALICE_URL})
    monkeypatch.setattr(sg.compiled, "replay", lambda cx: pytest.fail("a donor's compiled replay ran"))
    monkeypatch.setattr(sg, "execute", lambda *a, **k: _person_res("alice", "1970"))
    monkeypatch.setattr(sg.llm, "call", _llm([]))
    out = sg.solve_script(dict(TASK), "model", reuse=True, legacy=False, shape_id="someothershape")
    assert out.get("reuse") not in ("exact", "exact_http")


def test_forced_shape_mismatch_rules():
    ix = {"key": "k1", "shape_code_sha": "abc", "params": {"person": "alice"}, "slots": {"person": "bob"},
          "fixed": {}}
    assert sg.exact_forced_shape_mismatch(ix, "k1") is None
    assert "not the forced shape" in sg.exact_forced_shape_mismatch(ix, "k2")
    assert "code binding" in sg.exact_forced_shape_mismatch({**ix, "shape_code_sha": None}, "k1")
    assert "slot" in sg.exact_forced_shape_mismatch({**ix, "params": {}}, "k1")
