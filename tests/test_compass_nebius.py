"""Open models ("maker/model") go to Nebius with the Nebius key; everything else goes to OpenAI as before."""
import json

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
