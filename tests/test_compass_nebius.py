"""Open models ("maker/model") go to Nebius with the Nebius key; everything else goes to OpenAI as before."""
import json
import time

import httpx
import pytest

from compass import spend


@pytest.fixture
def sent(monkeypatch, tmp_path):
    got: list[dict] = []

    class Client:
        def post(self, url, content, headers, timeout):
            got.append({"url": url, "key": headers["Authorization"], "body": json.loads(content)})
            return httpx.Response(200, json={"output_text": "ok", "usage": {"input_tokens": 1000, "output_tokens": 100}})

    monkeypatch.setattr(spend, "_http_client", Client)
    monkeypatch.setenv("OPENAI_API_KEY", "openai-key")
    monkeypatch.setenv("NEBIUS_API_KEY", "nebius-key")
    monkeypatch.setattr(spend, "NEBIUS_KEY_FILE", tmp_path / "none")
    return got


def ask(model, **kw):
    return spend.responses_call(model, "s", [{"role": "user", "content": "hi"}], cache_system_only=True, **kw)


def test_each_provider_gets_its_own_key(sent):
    r = ask("zai-org/GLM-5.4")
    ask("gpt-6.2-sol")
    assert [(x["url"], x["key"]) for x in sent] == [("https://api.tokenfactory.nebius.com/v1/responses", "Bearer nebius-key"),
                                                    ("https://api.openai.com/v1/responses", "Bearer openai-key")]
    assert sent[0]["body"]["instructions"] == "s" and "prompt_cache_options" not in sent[0]["body"]
    assert "prompt_cache_options" in sent[1]["body"]
    assert r["usd"] == pytest.approx((1000 * 1.4 + 100 * 4.4) / 1e6)


def test_the_openai_key_is_never_used_for_nebius(sent, monkeypatch):
    monkeypatch.delenv("NEBIUS_API_KEY")
    with pytest.raises(spend.AuthenticationError, match="NEBIUS_API_KEY"):
        ask("zai-org/GLM-5.4")
    assert not sent
    ask("zai-org/GLM-5.4", api_key="given")
    assert sent[0]["key"] == "Bearer given"


def test_openai_only_surcharges_are_not_added_to_nebius_prices():
    assert spend.price_usd("zai-org/GLM-5.4", 1_000_000, 0, 0, 500_000) == pytest.approx(1.40)
    assert spend.price_usd("gpt-6.2-sol", 1_000_000, 0) == pytest.approx(4.0)


class Stalls:
    """Each request takes as long as ``waits`` says, then answers with its number, or fails when that is an exception."""

    def __init__(self, *waits):
        self.waits, self.n = waits, 0

    def post(self, *a, **k):
        self.n += 1
        n, wait = self.n, self.waits[self.n - 1]
        if isinstance(wait, Exception):
            raise wait
        if isinstance(wait, tuple):  # (seconds, status), or (seconds, what is raised)
            time.sleep(wait[0])
            if isinstance(wait[1], Exception):
                raise wait[1]
            return httpx.Response(wait[1], text="<html>")
        time.sleep(wait)
        return httpx.Response(200, json={"output_text": str(n), "usage": {"input_tokens": 1000, "output_tokens": 100}})


@pytest.mark.parametrize("waits, answer, requests", [((0,), "1", 1), ((1.5, 0), "2", 2), ((0.5, 1.5), "1", 2), ((0.5, httpx.ReadTimeout("x")), "1", 2), (((0.5, 200), 0.9), "2", 2),
                                                      (((0.5, 500), 0.9), "2", 2)])
def test_a_stalled_open_model_is_asked_a_second_time_and_the_first_reply_counts(monkeypatch, sent, tmp_path, waits, answer, requests):
    http = Stalls(*waits)
    monkeypatch.setattr(spend, "_http_client", lambda: http)
    ledger = spend.SpendLedger(tmp_path / "l.json", cap_usd=1.0)
    began = time.monotonic()
    scope = spend.SpendScope()
    token = spend.ACTIVE_SCOPE.set(scope)
    r = ask("deepseek-ai/DeepSeek-V4.1-Flash-1214", timeout=0.2, ledger=ledger)
    spend.ACTIVE_SCOPE.reset(token)
    assert scope.calls == r["attempts"] == requests and scope.usd == pytest.approx(r["usd"])
    data = json.loads((tmp_path / "l.json").read_text())
    assert r["text"] == answer and http.n == requests and time.monotonic() - began < 1.2
    assert not data["reservations"] and data["spent_usd"] == pytest.approx(r["usd"], abs=2e-6)  # the one not waited for is paid as well


def test_no_second_request_beyond_the_cap_and_none_to_openai(monkeypatch, sent, tmp_path):
    http = Stalls(0.5)
    monkeypatch.setattr(spend, "_http_client", lambda: http)
    model = "deepseek-ai/DeepSeek-V4.1-Flash-1214"
    worst = spend._worst_case_usd(model, 1000, 8000)
    assert ask(model, timeout=0.2, ledger=spend.SpendLedger(tmp_path / "l.json", cap_usd=worst * 1.5))["text"] == "1" and http.n == 1
    http.n = 0
    assert ask("gpt-6.2-sol", timeout=0.2)["text"] == "1" and http.n == 1


@pytest.mark.parametrize("waits", [((0.5, 401), (0.5, 400)), ((0.5, 403), httpx.ReadTimeout("x")), (httpx.ReadTimeout("x"), (0, 401)), ((0.4, 400), (0.5, 401))])
def test_a_refused_key_is_said_whichever_request_it_answers(monkeypatch, sent, waits):
    if isinstance(waits[0], Exception):  # it stalls first
        waits = ((0.5, 400), waits[1])
    monkeypatch.setattr(spend, "_http_client", lambda http=Stalls(*waits): http)
    with pytest.raises(spend.AuthenticationError):
        ask("deepseek-ai/DeepSeek-V4.1-Flash-1214", timeout=0.2)


@pytest.mark.parametrize("fails", ["reserve", "settle"])
def test_a_locked_ledger_loses_no_money(monkeypatch, sent, tmp_path, fails):
    class Ledger(spend.SpendLedger):
        n = 0

        def _once(self, name, *a, **kw):
            if name == fails:
                Ledger.n += 1
                if Ledger.n == (2 if fails == "reserve" else 1):
                    raise TimeoutError("locked")
            return getattr(spend.SpendLedger, name)(self, *a, **kw)

        def reserve(self, *a, **kw):
            return self._once("reserve", *a, **kw)

        def settle(self, *a, **kw):
            return self._once("settle", *a, **kw)

    http = Stalls(0.5)
    monkeypatch.setattr(spend, "_http_client", lambda: http)
    r = ask("deepseek-ai/DeepSeek-V4.1-Flash-1214", timeout=0.2, ledger=Ledger(tmp_path / "l.json", cap_usd=1.0))
    data = json.loads((tmp_path / "l.json").read_text())
    assert r["text"] == "1" and http.n == 1 and not data["reservations"] and data["spent_usd"] == pytest.approx(r["usd"], abs=2e-6) and r["usd"] > 0


@pytest.mark.parametrize("waits, says", [(((0.4, 429), (0.5, 400)), "400"), (((0.4, 500), (0.5, httpx.ReadTimeout("late"))), "late"),
                                         (((0.4, httpx.ReadTimeout("late")), (0.5, httpx.ReadTimeout("late"))), "late")])
def test_when_both_fail_there_is_no_third_request_and_both_are_paid(monkeypatch, sent, tmp_path, waits, says):
    http = Stalls(*waits)
    monkeypatch.setattr(spend, "_http_client", lambda: http)
    scope = spend.SpendScope()
    token = spend.ACTIVE_SCOPE.set(scope)
    with pytest.raises(Exception, match=says):
        ask("deepseek-ai/DeepSeek-V4.1-Flash-1214", timeout=0.2, ledger=spend.SpendLedger(tmp_path / "l.json", cap_usd=1.0))
    spend.ACTIVE_SCOPE.reset(token)
    data = json.loads((tmp_path / "l.json").read_text())
    assert http.n == 2 and not data["reservations"] and data["spent_usd"] == pytest.approx(scope.usd, abs=2e-6)
