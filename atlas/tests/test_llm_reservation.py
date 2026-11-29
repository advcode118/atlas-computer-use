import json
import threading
import time

import httpx
import pytest

from atlas import llm


class Resp:
    status_code = 200
    text = ""

    def __init__(self, usage):
        self.usage = usage

    def json(self):
        return {"status": "completed", "usage": self.usage,
                "output": [{"type": "message", "content": [{"type": "output_text", "text": '{"ok": true}'}]}]}


def setup_ledger(monkeypatch, tmp_path, cap=100.0):
    monkeypatch.setattr(llm, "LEDGER", tmp_path / "ledger.json")
    monkeypatch.setattr(llm, "CAP_USD", cap)
    monkeypatch.setattr(llm, "_key", lambda: "key")
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)


def test_concurrent_threads_cannot_exceed_cap(monkeypatch, tmp_path):
    user = "json"
    worst = (llm._input_token_upper_bound("", user) * llm.PRICES["gpt-6-luna"]["in"]
             + llm.PRICES["gpt-6-luna"]["out"]) / 1e6
    setup_ledger(monkeypatch, tmp_path, cap=worst * 2.05)
    usage = {"input_tokens": llm._input_token_upper_bound("", user), "output_tokens": 1,
             "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 0}}

    def post(*a, **k):
        time.sleep(0.02)
        return Resp(usage)

    monkeypatch.setattr(llm.httpx, "post", post)
    results = []

    def worker():
        try:
            results.append(("ok", llm.call("gpt-6-luna", "", user, max_out=1, retries=0)))
        except llm.BudgetExceeded as e:
            results.append(("budget", e))

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert [kind for kind, _ in results].count("ok") == 2
    assert [kind for kind, _ in results].count("budget") == 4
    led = json.loads((tmp_path / "ledger.json").read_text())
    assert led["reservations"] == {}
    assert round(sum(c["usd"] for c in led["calls"]), 8) <= worst * 2.05


def test_network_failure_releases_reservation(monkeypatch, tmp_path):
    setup_ledger(monkeypatch, tmp_path)

    def post(*a, **k):
        raise httpx.ConnectError("no connection")

    monkeypatch.setattr(llm.httpx, "post", post)
    with pytest.raises(RuntimeError, match="failed after retries"):
        llm.call("gpt-6-luna", "", "json", max_out=1, retries=0)
    led = json.loads((tmp_path / "ledger.json").read_text())
    assert led["reservations"] == {} and led["calls"] == []
    assert llm.spent() == 0.0 and llm.reserved() == 0.0


def test_json_schema_is_included_in_worst_case_reservation(monkeypatch, tmp_path):
    setup_ledger(monkeypatch, tmp_path)
    seen = []

    def post(*a, **k):
        led = json.loads((tmp_path / "ledger.json").read_text())
        seen.append(next(iter(led["reservations"].values()))["usd"])
        return Resp({"input_tokens": 0, "output_tokens": 0})

    monkeypatch.setattr(llm.httpx, "post", post)
    llm.call("gpt-6-luna", "", "json", max_out=1, retries=0)
    schema = {"type": "object", "properties": {"x": {"type": "string", "description": "long" * 100}}}
    llm.call("gpt-6-luna", "", "json", max_out=1, retries=0, json_schema=schema)
    assert seen[1] > seen[0]


def test_stale_reservation_is_released(monkeypatch, tmp_path):
    setup_ledger(monkeypatch, tmp_path)
    old = time.time() - llm.STALE_RESERVATION_S - 5
    (tmp_path / "ledger.json").write_text(json.dumps({
        "cap_usd": 100.0, "prices": llm.PRICES, "calls": [],
        "reservations": {"old": {"created_epoch": old, "usd": 1.0, "status": "reserved"}},
    }))
    assert llm.reserved() == 0.0
    assert json.loads((tmp_path / "ledger.json").read_text())["reservations"] == {}


def test_timeout_is_passed_to_httpx(monkeypatch, tmp_path):
    setup_ledger(monkeypatch, tmp_path)
    seen = []

    def post(*a, **k):
        seen.append(k["timeout"])
        return Resp({"input_tokens": 1, "output_tokens": 1})

    monkeypatch.setattr(llm.httpx, "post", post)
    llm.call("gpt-6-luna", "", "json", max_out=1, retries=0, timeout=7.5)
    assert seen == [7.5]


def test_success_settles_reservation_to_actual_cost(monkeypatch, tmp_path):
    setup_ledger(monkeypatch, tmp_path)

    def post(*a, **k):
        return Resp({"input_tokens": 1, "output_tokens": 1})

    monkeypatch.setattr(llm.httpx, "post", post)
    out = llm.call("gpt-6-luna", "", "json", max_out=6000, retries=0)
    actual = llm.cost("gpt-6-luna", out["usage"])
    led = json.loads((tmp_path / "ledger.json").read_text())
    assert led["reservations"] == {}
    assert led["calls"][0]["usd"] == round(actual, 6)
    assert llm.spent() == round(actual, 6)
    worst = (llm._input_token_upper_bound("", "json") * llm.PRICES["gpt-6-luna"]["in"]
             + 6000 * llm.PRICES["gpt-6-luna"]["out"]) / 1e6
    assert actual < worst
