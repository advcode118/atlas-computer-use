import pytest

from atlas import llm


class _Resp:
    def __init__(self, status, text):
        self.status_code = status
        self.text = text


def _setup(monkeypatch, tmp_path, resp):
    calls = []
    monkeypatch.setattr(llm, "LEDGER", tmp_path / "ledger.json")
    monkeypatch.setattr(llm, "CAP_USD", 100.0)
    monkeypatch.setattr(llm, "_key", lambda: "k")
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    monkeypatch.setattr(llm.httpx, "post", lambda *a, **k: calls.append(1) or resp)
    return calls


def test_provider_spend_limit_stops_without_retry(monkeypatch, tmp_path):
    body = '{"error": {"code": "project_spend_limit_exceeded", "message": "limit"}}'
    calls = _setup(monkeypatch, tmp_path, _Resp(429, body))
    with pytest.raises(llm.BudgetExceeded):
        llm.call("gpt-6.1-sol", "s", "u json", retries=2)
    assert len(calls) == 1


def test_plain_rate_limit_still_retries(monkeypatch, tmp_path):
    calls = _setup(monkeypatch, tmp_path, _Resp(429, '{"error": {"code": "rate_limit_exceeded"}}'))
    with pytest.raises(RuntimeError) as e:
        llm.call("gpt-6.1-sol", "s", "u json", retries=2)
    assert not isinstance(e.value, llm.BudgetExceeded)
    assert len(calls) == 3
