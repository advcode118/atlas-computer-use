"""Terminal browser/worker infrastructure failures are not script-quality failures."""
import json

import pytest

from atlas import contract
from atlas import scriptgen as sg
from atlas import store
from test_shape_target_binding import ALICE_URL, _index_alice_exact, _save_alice_shape, _solver_world

TASK = {"id": "alice", "site": "people.test", "start_url": ALICE_URL, "task": "When was alice born?"}


def _infra_result():
    return {"answer": None, "error": "INFRA_BROWSER_CRASH: target crashed", "final_url": ALICE_URL,
            "final_text": "", "final_links": [], "requests": [], "run_s": 0.01,
            "infra_error": True, "infra_kind": "target_crashed", "infra_restarts": 3}


def test_infra_failure_is_terminal_and_receipt_failed(monkeypatch, tmp_path):
    site = _solver_world(monkeypatch, tmp_path)
    calls = []

    def llm(model, system, user, **kw):
        calls.append(system)
        payload = {"shape": "when was {person} born?", "params": {"person": "alice"},
                   "code": "def run(page, params):\n    return '1970'"}
        return {"json": payload, "text": json.dumps(payload), "usd": 0.0, "latency_s": 0.0}

    monkeypatch.setattr(sg.llm, "call", llm)
    monkeypatch.setattr(sg, "execute", lambda *a, **k: dict(_infra_result()))
    out = sg.solve_script(dict(TASK), "model", reuse=True, legacy=False)

    assert out["verified"] is False and out["answer"] is None
    assert out["infra_error"] is True and out["infra_kind"] == "target_crashed" and out["infra_restarts"] == 3
    assert len(calls) == 1  # the write that produced the run; no verifier, patch, or rewrite followed
    assert any("infrastructure failure (target_crashed)" in e and "target crashed" in e for e in out["errors"])
    receipt = contract.receipt_from_solve(contract.StepSpec.from_task(dict(TASK)), out, site=site)
    assert receipt.status == "failed" and receipt.verified is False
    assert receipt.evidence["infra_kind"] == "target_crashed" and receipt.evidence["infra_restarts"] == 3
    assert any("infrastructure failure" in e for e in receipt.errors)


def test_infra_failure_does_not_poison_shape_track_record(monkeypatch, tmp_path):
    site = _solver_world(monkeypatch, tmp_path)
    key = _save_alice_shape(tmp_path, site)
    _index_alice_exact(site, key)
    monkeypatch.setattr(sg, "execute", lambda *a, **k: dict(_infra_result()))
    monkeypatch.setattr(sg.llm, "call", lambda *a, **k: pytest.fail("infra failure must not repair or rewrite"))

    out = sg.solve_script(dict(TASK), "model", reuse=True, legacy=False)

    row = next(s for s in store.shapes_for(site) if s["key"] == key)
    assert out["infra_error"] is True and out["verified"] is False
    assert row["fails"] == 0 and row["uses"] == 0
    assert not out.get("patched")


def test_receipt_maps_infra_fields_even_without_scriptgen_error_text():
    out = {"answer": None, "ok_run": False, "verified": False, "shots": 1, "errors": [], "requests": [],
           "infra_error": True, "infra_kind": "worker_crashed", "infra_restarts": 2,
           "last_run": {"error": "INFRA_WORKER_CRASH: worker crashed", "final_url": ALICE_URL, "requests": []}}
    receipt = contract.receipt_from_solve(dict(TASK), out)
    assert receipt.status == "failed"
    assert receipt.evidence["infra_kind"] == "worker_crashed" and receipt.evidence["infra_restarts"] == 2
    assert receipt.errors[0].startswith("infrastructure failure (worker_crashed)")
