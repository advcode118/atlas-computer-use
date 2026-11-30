import pytest

from atlas import contract, store
from atlas import scriptgen as sg
from atlas.contract import receipt_from_solve

SITE = "service.test"
CODE = "def run(page, params):\n    return find_text(page, 'Total 42')"


def _out(**overrides):
    out = {"answer": None, "shots": 1, "errors": ["not verified"], "verified": False, "ok_run": False,
           "llm_calls": 0.0, "usd": 0.0, "latency_s": 0.0, "timing_s": {}}
    out.update(overrides)
    return out


class TwoAttemptWorld:
    """Fake writer/verifier and a fake runner that returns one scripted output per attempt."""

    def __init__(self, monkeypatch, tmp_path, runs):
        monkeypatch.setattr(store, "DB", tmp_path / "t.db")
        monkeypatch.setattr(sg, "OUT", tmp_path / "gen")
        site_map = {"site": SITE, "base_url": f"https://{SITE}/", "version": 1, "templates": [], "connectors": [],
                    "site_actions": [], "pages": [], "links": []}
        monkeypatch.setattr(store, "get", lambda site: site_map)
        monkeypatch.setattr(sg, "map_context", lambda *a: "MAP")
        monkeypatch.setattr(sg, "final_template", lambda m, url: "page")
        monkeypatch.setattr(sg, "_code_of", lambda p: "CODE")
        for key in ("ATLAS_MATCH_BATCH", "ATLAS_SPEC", "ATLAS_SPEC_WRITE", "ATLAS_WRITES_PARALLEL", "ATLAS_LOOK"):
            monkeypatch.delenv(key, raising=False)
        sg.PREMATCHED.clear()
        sg.BACKGROUND.clear()
        self.runs = list(runs)
        self.executed = 0
        self.verdicts = ["fail"] * (len(self.runs) - 1) + ["pass"]
        monkeypatch.setattr(sg.llm, "call", self.call)
        monkeypatch.setattr(sg, "execute", self.execute)

    def call(self, model, system, user, **kw):
        if system is sg.VERIFIER:
            verdict = self.verdicts[min(self.executed, len(self.verdicts)) - 1]
            j = {"verdict": verdict, "answer_span": "Total 42" if verdict == "pass" else "", "reason": "fake",
                 "next": "try again"}
        else:
            j = {"shape": "total on the service page", "params": {}, "code": CODE}
        return {"json": j, "text": "", "usd": 0.0, "latency_s": 0.0}

    def execute(self, path, key=None, params=None, timeout=90):
        res = dict(self.runs[min(self.executed, len(self.runs) - 1)])
        self.executed += 1
        return {"answer": "42", "final_url": f"https://{SITE}/total", "final_text": "Total 42", "error": None,
                "requests": [], "run_s": 0.0, **res}


def _solve_two_attempts(monkeypatch, tmp_path, first, second):
    world = TwoAttemptWorld(monkeypatch, tmp_path, [first, second])
    task = {"id": "t", "site": SITE, "start_url": f"https://{SITE}/", "task": "What is the total on the service page?"}
    out = sg.solve_script(task, "fake")
    assert world.executed == 2, out.get("errors")
    return out, receipt_from_solve(task, out)


def test_solver_accumulates_request_evidence_across_repaired_attempts(monkeypatch, tmp_path):
    first = {"requests": [["POST", f"https://{SITE}/write", False, True],
                          ["GET", f"https://{SITE}/hop", True, False]],
             "redirect_chain": [f"https://{SITE}/start", f"https://{SITE}/hop"]}
    second = {"requests": [["GET", f"https://{SITE}/total", True, False]],
              "redirect_chain": [f"https://{SITE}/total"], "visited_urls": [f"https://{SITE}/total"]}
    out, receipt = _solve_two_attempts(monkeypatch, tmp_path, first, second)

    # production keeps only the final attempt in last_run; the earlier POST must survive anyway
    assert all(req[0] == "GET" for req in out["last_run"]["requests"])
    assert receipt.evidence["requests"] == [
        {"method": "POST", "url": f"https://{SITE}/write"},
        {"method": "GET", "url": f"https://{SITE}/hop"},
        {"method": "GET", "url": f"https://{SITE}/total"},
    ]
    assert receipt.evidence["redirect_chain"] == [f"https://{SITE}/start", f"https://{SITE}/hop",
                                                  f"https://{SITE}/total"]
    assert {"kind": "http_write", "method": "POST", "url": f"https://{SITE}/write"} in receipt.side_effects
    assert "requests_truncated" not in receipt.evidence
    assert all("write" not in url for url in receipt.evidence.get("visited_urls", []))


def test_solver_request_audit_overflow_fails_closed(monkeypatch, tmp_path):
    cap = contract.MAX_REQUEST_EVIDENCE
    first = {"requests": [["GET", f"https://{SITE}/a/{i}", False, False] for i in range(cap - 1)]}
    second = {"requests": [["POST", f"https://{SITE}/late-write/{i}", False, False] for i in range(5)]}
    out, receipt = _solve_two_attempts(monkeypatch, tmp_path, first, second)
    assert out["requests_truncated"] is True
    assert receipt.evidence["requests_truncated"] is True
    assert contract.REQUEST_AUDIT_TRUNCATED in receipt.errors
    assert len(receipt.evidence["requests"]) == cap


@pytest.mark.parametrize("field", ["requests_all", "redirect_chain"])
def test_receipt_overflow_is_flagged_not_dropped(field):
    cap = contract.MAX_REQUEST_EVIDENCE
    if field == "requests_all":
        out = _out(requests_all=[["GET", f"https://{SITE}/r/{i}", False, False] for i in range(cap + 1)])
    else:
        out = _out(last_run={"redirect_chain": [f"https://{SITE}/h/{i}" for i in range(cap + 1)]})
    receipt = receipt_from_solve({"task": "Inspect", "site": SITE}, out)
    assert receipt.evidence["requests_truncated"] is True
    assert contract.REQUEST_AUDIT_TRUNCATED in receipt.errors


def test_receipt_prefers_an_explicit_redirect_chain():
    receipt = receipt_from_solve(
        {"task": "Inspect", "site": "service.test"},
        _out(last_run={
            "requests": [["GET", "https://service.test/navigation", True, False]],
            "redirect_chain": ["https://service.test/start", "https://service.test/final"],
        }),
    )
    assert receipt.evidence["redirect_chain"] == ["https://service.test/start", "https://service.test/final"]


def test_receipt_accepts_aggregate_request_logs_and_caps_them():
    requests = [["POST", f"https://service.test/write/{i}", False, False] for i in range(230)]
    receipt = receipt_from_solve(
        {"task": "Inspect", "site": "service.test"},
        _out(requests_all=requests),
    )
    got = receipt.evidence["requests"]
    assert len(got) == 200
    assert got[0] == {"method": "POST", "url": "https://service.test/write/0"}
    assert got[-1] == {"method": "POST", "url": "https://service.test/write/199"}
    assert all(set(entry) == {"method", "url"} for entry in got)
    assert receipt.evidence["requests_truncated"] is True and contract.REQUEST_AUDIT_TRUNCATED in receipt.errors
