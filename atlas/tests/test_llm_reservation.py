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


def test_aged_reservation_is_never_released_and_still_counts(monkeypatch, tmp_path):
    # A reservation left by a crashed process stays on disk and counts against the cap, however old it is.
    setup_ledger(monkeypatch, tmp_path, cap=1.5)
    (tmp_path / "ledger.json").write_text(json.dumps({
        "cap_usd": 1.5, "prices": llm.PRICES, "calls": [],
        "reservations": {"old": {"created_epoch": time.time() - 30 * 86400, "ts": "2026-01-01T00:00:00",
                                 "usd": 1.0, "status": "reserved"}},
    }))
    assert not hasattr(llm, "STALE_RESERVATION_S")
    assert llm.reserved() == 1.0
    assert "old" in json.loads((tmp_path / "ledger.json").read_text())["reservations"]
    with pytest.raises(llm.BudgetExceeded):
        llm._reserve("gpt-6-luna", 0.6, "t", "medium")


def _ledger(tmp_path):
    return json.loads((tmp_path / "ledger.json").read_text())


@pytest.mark.parametrize("exc", [
    httpx.ReadTimeout("read timed out"),
    httpx.RemoteProtocolError("server disconnected"),
    httpx.ReadError("connection reset by peer"),
    httpx.WriteTimeout("write timed out"),
])
def test_ambiguous_transport_failure_keeps_reservation_unreconciled(monkeypatch, tmp_path, exc):
    setup_ledger(monkeypatch, tmp_path)

    def post(*a, **k):
        raise exc

    monkeypatch.setattr(llm.httpx, "post", post)
    with pytest.raises(RuntimeError, match="failed after retries"):
        llm.call("gpt-6-luna", "", "json", max_out=10, retries=1)
    held = list(_ledger(tmp_path)["reservations"].values())
    assert len(held) == 2 and all(r["status"] == "unreconciled" for r in held)
    assert llm.reserved() == round(sum(r["usd"] for r in held), 6) > 0
    assert llm.summary()["unreconciled"] == 2


def test_server_error_and_malformed_success_stay_reserved(monkeypatch, tmp_path):
    setup_ledger(monkeypatch, tmp_path)

    class ServerError:
        status_code = 502
        text = "bad gateway"

    class Malformed(Resp):
        def json(self):
            raise ValueError("not json")

    responses = [ServerError(), Malformed({})]
    monkeypatch.setattr(llm.httpx, "post", lambda *a, **k: responses.pop(0))
    with pytest.raises(RuntimeError, match="failed after retries"):
        llm.call("gpt-6-luna", "", "json", max_out=10, retries=1)
    held = list(_ledger(tmp_path)["reservations"].values())
    assert sorted(r["reason"].split(":")[0] for r in held) == ["HTTP 502", "malformed success"]
    assert _ledger(tmp_path)["calls"] == []


@pytest.mark.parametrize("status, text", [(401, "invalid api key"), (400, "bad request"), (422, "invalid schema"),
                                          (429, "rate limit reached for requests")])
def test_known_unbilled_http_errors_release_immediately(monkeypatch, tmp_path, status, text):
    setup_ledger(monkeypatch, tmp_path)

    class Err:
        status_code = status

    Err.text = text
    monkeypatch.setattr(llm.httpx, "post", lambda *a, **k: Err())
    with pytest.raises(RuntimeError):
        llm.call("gpt-6-luna", "", "json", max_out=10, retries=0)
    assert _ledger(tmp_path)["reservations"] == {} and llm.reserved() == 0.0


def test_crash_between_reserve_and_settle_leaves_reservation_counting(monkeypatch, tmp_path):
    setup_ledger(monkeypatch, tmp_path)

    def post(*a, **k):
        raise KeyboardInterrupt

    monkeypatch.setattr(llm.httpx, "post", post)
    with pytest.raises(KeyboardInterrupt):
        llm.call("gpt-6-luna", "", "json", max_out=10, retries=0)
    held = list(_ledger(tmp_path)["reservations"].values())
    assert len(held) == 1 and llm.reserved() == round(held[0]["usd"], 6) > 0


def test_manual_reconcile_replaces_hold_with_actual_charge(monkeypatch, tmp_path):
    setup_ledger(monkeypatch, tmp_path)
    monkeypatch.setattr(llm.httpx, "post", lambda *a, **k: (_ for _ in ()).throw(httpx.ReadTimeout("t")))
    with pytest.raises(RuntimeError):
        llm.call("gpt-6-luna", "", "json", max_out=10, retries=0)
    rid = next(iter(_ledger(tmp_path)["reservations"]))
    llm.reconcile_reservation(rid, 0.0003)
    assert llm.reserved() == 0.0 and llm.spent() == 0.0003
    assert _ledger(tmp_path)["calls"][0]["reconciled_from"] == rid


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
