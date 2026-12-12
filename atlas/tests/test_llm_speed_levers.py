import json

import pytest

from atlas import llm


_ENV_NAMES = [
    "ATLAS_OPENAI_SERVICE_TIER",
    "ATLAS_OPENAI_SERVICE_TIER_PLAN",
    "ATLAS_OPENAI_SERVICE_TIER_PLANNER",
    "ATLAS_OPENAI_SERVICE_TIER_SCRIPT",
    "ATLAS_OPENAI_SERVICE_TIER_WRITE",
    "ATLAS_OPENAI_SERVICE_TIER_WRITER",
    "ATLAS_OPENAI_SERVICE_TIER_VERIFY",
    "ATLAS_OPENAI_SERVICE_TIER_VERIFIER",
    "ATLAS_OPENAI_PROMPT_CACHE_KEY",
    "ATLAS_OPENAI_PROMPT_CACHE_TTL",
    "ATLAS_OPENAI_PROMPT_CACHE_EXPLICIT",
    "ATLAS_OPENAI_PROMPT_CACHE_MODE",
    "ATLAS_OPENAI_PROMPT_CACHE_MODE_PLAN",
    "ATLAS_OPENAI_PROMPT_CACHE_MODE_PLANNER",
    "ATLAS_OPENAI_PROMPT_CACHE_MODE_SCRIPT",
    "ATLAS_OPENAI_PROMPT_CACHE_MODE_WRITE",
    "ATLAS_OPENAI_PROMPT_CACHE_MODE_WRITER",
    "ATLAS_OPENAI_PROMPT_CACHE_MODE_VERIFY",
    "ATLAS_OPENAI_PROMPT_CACHE_MODE_VERIFIER",
    "ATLAS_OPENAI_STREAM",
]


@pytest.fixture(autouse=True)
def isolated_openai(monkeypatch, tmp_path):
    for name in _ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(llm, "LEDGER", tmp_path / "ledger.json")
    monkeypatch.setattr(llm, "CAP_USD", 100.0)
    monkeypatch.setattr(llm, "_key", lambda: "sk-test")
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)


def _usage(inp=100, out=10, cached=0, write=0, write30=0, write12=0):
    details = {"cached_tokens": cached, "cache_write_tokens": write}
    if write or write30 or write12:
        details["cache_write_tokens_details"] = {"ttl_30m_tokens": write30, "ttl_12h_tokens": write12}
    return {"input_tokens": inp, "output_tokens": out, "input_tokens_details": details,
            "output_tokens_details": {"reasoning_tokens": 0}}


def _payload(usage=None, text='{"ok": true}', tier="default", output=True):
    return {
        "status": "completed",
        "service_tier": tier,
        "usage": usage if usage is not None else _usage(),
        "output": ([{"type": "message", "content": [{"type": "output_text", "text": text}]}] if output else []),
    }


class _Resp:
    status_code = 200
    text = ""

    def __init__(self, payload=None, lines=()):
        self.payload = payload
        self.lines = list(lines)

    def json(self):
        return self.payload

    def iter_lines(self):
        return iter(self.lines)


def _post_capture(monkeypatch, response):
    calls = []

    def post(url, **kwargs):
        calls.append((url, kwargs))
        return response

    monkeypatch.setattr(llm.httpx, "post", post)
    return calls


def _ledger(tmp_path):
    return json.loads((tmp_path / "ledger.json").read_text())


def test_flag_off_request_body_is_byte_identical(monkeypatch):
    calls = _post_capture(monkeypatch, _Resp(_payload()))
    llm.call("gpt-6.1-sol", "sys", "json", max_out=25, retries=0)
    expected = {
        "model": "gpt-6.1-sol",
        "instructions": "sys",
        "input": [{"role": "user", "content": "json"}],
        "max_output_tokens": 25,
        "reasoning": {"effort": "medium"},
        "store": False,
        "text": {"format": {"type": "json_object"}},
    }
    body = calls[0][1]["json"]
    assert list(body) == list(expected)
    assert json.dumps(body, ensure_ascii=False, sort_keys=False) == json.dumps(expected, ensure_ascii=False, sort_keys=False)


def test_service_tier_fast_request_and_fast_pricing(monkeypatch, tmp_path):
    monkeypatch.setenv("ATLAS_OPENAI_SERVICE_TIER", "fast")
    calls = _post_capture(monkeypatch, _Resp(_payload(_usage(inp=100, out=10), tier="fast")))
    out = llm.call("gpt-6.1-sol", "sys", "json", max_out=25, retries=0)
    assert calls[0][1]["json"]["service_tier"] == "fast"
    # (100 uncached input * $2 + 10 output * $10) / 1M, doubled for Fast.
    assert out["usd"] == pytest.approx(0.0006)
    entry = _ledger(tmp_path)["calls"][0]
    assert entry["service_tier"] == "fast"
    assert entry["usd"] == round(out["usd"], 6)


def test_service_tier_priority_uses_fast_price_and_stage_override_wins(monkeypatch, tmp_path):
    monkeypatch.setenv("ATLAS_OPENAI_SERVICE_TIER", "flex")
    monkeypatch.setenv("ATLAS_OPENAI_SERVICE_TIER_PLANNER", "priority")
    calls = _post_capture(monkeypatch, _Resp(_payload(_usage(inp=100, out=10), tier="priority")))
    out = llm.call("gpt-6.1-sol", "sys", "json", max_out=25, retries=0, tag="plan:task-1")
    assert calls[0][1]["json"]["service_tier"] == "priority"
    assert out["usd"] == pytest.approx(0.0006)
    assert _ledger(tmp_path)["calls"][0]["service_tier"] == "priority"


def test_service_tier_flex_uses_half_price_for_supported_model(monkeypatch):
    monkeypatch.setenv("ATLAS_OPENAI_SERVICE_TIER", "flex")
    calls = _post_capture(monkeypatch, _Resp(_payload(_usage(inp=100, out=10), tier="flex")))
    out = llm.call("gpt-6-luna", "sys", "json", max_out=25, retries=0)
    assert calls[0][1]["json"]["service_tier"] == "flex"
    # (100 input * $0.10 + 10 output * $0.50) / 1M, halved for Flex.
    assert out["usd"] == pytest.approx(0.0000075)


def test_service_tier_flex_is_rejected_for_gpt_6_2_sol(monkeypatch):
    monkeypatch.setenv("ATLAS_OPENAI_SERVICE_TIER", "flex")
    with pytest.raises(ValueError, match="Flex"):
        llm.call("gpt-6.2-sol", "sys", "json", retries=0)


def test_fast_reservation_covers_fast_output_and_input_rates(monkeypatch, tmp_path):
    monkeypatch.setenv("ATLAS_OPENAI_SERVICE_TIER", "fast")
    seen = []

    def post(url, **kwargs):
        led = _ledger(tmp_path)
        seen.append(next(iter(led["reservations"].values()))["usd"])
        return _Resp(_payload())

    monkeypatch.setattr(llm.httpx, "post", post)
    user = "json"
    max_out = 25
    llm.call("gpt-6.1-sol", "sys", user, max_out=max_out, retries=0)
    est = llm._input_token_upper_bound("sys", user)
    assert est < 1024
    expected = (est * 2.0 * 2.0 + max_out * 10.0 * 2.0) / 1e6
    assert seen == [pytest.approx(expected)]


def test_verifier_calls_default_to_cache_off_without_changing_prompt_roles(monkeypatch):
    calls = _post_capture(monkeypatch, _Resp(_payload()))
    system = "verifier system"
    user = "json evidence"
    llm.call("gpt-6.1-sol", system, user, max_out=25, retries=0, tag="verify:leaf-1")
    body = calls[0][1]["json"]
    assert body["instructions"] == system
    assert body["input"] == [{"role": "user", "content": user}]
    assert body["prompt_cache_options"] == {"mode": "explicit"}
    assert "prompt_cache_breakpoint" not in json.dumps(body)


def test_verifier_cache_mode_override_restores_implicit_legacy(monkeypatch):
    monkeypatch.setenv("ATLAS_OPENAI_PROMPT_CACHE_MODE_VERIFIER", "legacy")
    calls = _post_capture(monkeypatch, _Resp(_payload()))
    llm.call("gpt-6.1-sol", "sys", "json", max_out=25, retries=0, tag="verify:leaf-1")
    body = calls[0][1]["json"]
    assert body["instructions"] == "sys"
    assert "prompt_cache_options" not in body


def test_stage_system_cache_mode_uses_explicit_system_breakpoint(monkeypatch):
    monkeypatch.setenv("ATLAS_OPENAI_PROMPT_CACHE_MODE_WRITER", "system")
    calls = _post_capture(monkeypatch, _Resp(_payload()))
    llm.call("gpt-6.1-sol", "writer system", "json context", max_out=25, retries=0, tag="script:leaf-1")
    body = calls[0][1]["json"]
    assert "instructions" not in body
    assert body["input"][0]["role"] == "developer"
    assert body["input"][0]["content"][0]["prompt_cache_breakpoint"] == {"mode": "explicit"}
    assert body["input"][1] == {"role": "user", "content": "json context"}
    assert body["prompt_cache_options"] == {"mode": "explicit"}


def test_pilot_conversations_mark_the_system_text_the_opening_and_the_last_message(monkeypatch):
    calls = _post_capture(monkeypatch, _Resp(_payload()))
    mark = {"mode": "explicit"}
    talk = [{"role": "user", "content": "opening"}, {"role": "assistant", "content": "code"}, {"role": "user", "content": "output"}]
    for messages in (talk[:1], talk):
        llm.call("gpt-6.1-sol", "pilot system", messages, max_out=25, retries=0, tag="pilot", json_mode=False)
    first, later = (c[1]["json"]["input"] for c in calls)
    assert first[0] == {"role": "developer", "content": [
        {"type": "input_text", "text": "pilot system", "prompt_cache_breakpoint": mark}]}
    assert first[1] == {"role": "user", "content": [
        {"type": "input_text", "text": "opening", "prompt_cache_breakpoint": mark}]}
    assert later[:2] == first  # a later turn repeats the marked opening word for word, so it is read from cache
    assert later[2] == talk[1]
    assert later[3]["content"][0]["prompt_cache_breakpoint"] == mark
    assert talk[0] == {"role": "user", "content": "opening"}  # the caller's messages are left alone


def test_pilot_reservation_covers_cache_writes_of_the_whole_conversation():
    assert llm._worst_case_usd("gpt-6.1-sol", 10_000, 0, "", "", cache_mode="turns") == pytest.approx(10_000 * 2.5 / 1e6)


def test_cache_off_reservation_does_not_charge_cache_write_rates(monkeypatch, tmp_path):
    seen = []

    def post(url, **kwargs):
        led = _ledger(tmp_path)
        seen.append(next(iter(led["reservations"].values()))["usd"])
        return _Resp(_payload())

    monkeypatch.setattr(llm.httpx, "post", post)
    system = "s" * 1100
    user = "json evidence"
    max_out = 25
    llm.call("gpt-6.1-sol", system, user, max_out=max_out, retries=0, tag="verify:leaf-1")
    est = llm._input_token_upper_bound(system, user)
    expected = (est * 2.0 + max_out * 10.0) / 1e6
    assert seen == [pytest.approx(expected)]


def test_prompt_cache_key_ttl_and_explicit_breakpoint_request(monkeypatch):
    monkeypatch.setenv("ATLAS_OPENAI_PROMPT_CACHE_KEY", "atlas-test:v1")
    monkeypatch.setenv("ATLAS_OPENAI_PROMPT_CACHE_TTL", "12h")
    monkeypatch.setenv("ATLAS_OPENAI_PROMPT_CACHE_EXPLICIT", "1")
    calls = _post_capture(monkeypatch, _Resp(_payload()))
    llm.call("gpt-6.1-sol", "stable system prompt", "json", max_out=25, retries=0)
    body = calls[0][1]["json"]
    assert body["prompt_cache_key"] == "atlas-test:v1"
    assert body["prompt_cache_options"] == {"mode": "explicit", "ttl": "12h"}
    assert "instructions" not in body
    assert body["input"][0]["role"] == "developer"
    block = body["input"][0]["content"][0]
    assert block["type"] == "input_text" and block["text"] == "stable system prompt"
    assert block["prompt_cache_breakpoint"] == {"mode": "explicit"}
    assert body["input"][1] == {"role": "user", "content": "json"}


def test_prompt_cache_ttl_without_explicit_mode_keeps_instructions(monkeypatch):
    monkeypatch.setenv("ATLAS_OPENAI_PROMPT_CACHE_TTL", "30m")
    calls = _post_capture(monkeypatch, _Resp(_payload()))
    llm.call("gpt-6.1-sol", "sys", "json", max_out=25, retries=0)
    body = calls[0][1]["json"]
    assert body["instructions"] == "sys"
    assert body["prompt_cache_options"] == {"ttl": "30m"}
    assert "prompt_cache_key" not in body


def test_cache_write_pricing_by_lifetime_and_tier():
    usage = _usage(inp=12000, out=10, cached=4000, write=7000, write30=3000, write12=4000)
    # Sol standard: 1000 ordinary*$2 + 4000 reads*$0.10 + 3000 30m writes*$2.50
    # + 4000 12h writes*$5 + 10 output*$10, all per million.
    assert llm.cost("gpt-6.1-sol", usage, "default") == pytest.approx(0.03)
    assert llm.cost("gpt-6.1-sol", usage, "fast") == pytest.approx(0.06)
    assert llm.cost("gpt-6.1-sol", usage, "flex") == pytest.approx(0.015)


def test_unapportioned_cache_writes_are_priced_conservatively_as_12h():
    usage = _usage(inp=1000, out=0, cached=0, write=100)
    del usage["input_tokens_details"]["cache_write_tokens_details"]
    assert llm.cost("gpt-6.1-sol", usage) == pytest.approx((900 * 2.0 + 100 * 5.0) / 1e6)


@pytest.mark.parametrize("details", [
    {"cached_tokens": 0, "cache_write_tokens": -1},
    {"cached_tokens": 0, "cache_write_tokens": 10,
     "cache_write_tokens_details": {"ttl_30m_tokens": 4, "ttl_12h_tokens": 4}},
    {"cached_tokens": 95, "cache_write_tokens": 10,
     "cache_write_tokens_details": {"ttl_30m_tokens": 10, "ttl_12h_tokens": 0}},
])
def test_cache_write_usage_shape_is_validated(details):
    assert not llm.valid_usage({"input_tokens": 100, "output_tokens": 1, "input_tokens_details": details})


def test_12h_cache_write_reservation_uses_12h_rate_and_tier(monkeypatch, tmp_path):
    monkeypatch.setenv("ATLAS_OPENAI_SERVICE_TIER", "fast")
    monkeypatch.setenv("ATLAS_OPENAI_PROMPT_CACHE_TTL", "12h")
    seen = []

    def post(url, **kwargs):
        led = _ledger(tmp_path)
        seen.append(next(iter(led["reservations"].values()))["usd"])
        return _Resp(_payload())

    monkeypatch.setattr(llm.httpx, "post", post)
    system = "s" * 1100
    user = "json"
    max_out = 25
    llm.call("gpt-6.1-sol", system, user, max_out=max_out, retries=0)
    est = llm._input_token_upper_bound(system, user)
    expected = (est * 5.0 * 2.0 + max_out * 10.0 * 2.0) / 1e6
    assert seen == [pytest.approx(expected)]


def _sse(events):
    lines = []
    for name, payload in events:
        lines.extend([f"event: {name}", "data: " + json.dumps(payload), ""])
    lines.extend(["data: [DONE]", ""])
    return lines


def test_streaming_assembles_text_calls_delta_hook_and_prices_completed_response(monkeypatch):
    monkeypatch.setenv("ATLAS_OPENAI_STREAM", "1")
    usage = _usage(inp=1000, out=10, cached=100, write=200, write30=200, write12=0)
    events = [
        ("response.created", {"type": "response.created", "response": {"status": "in_progress"}}),
        ("response.output_text.delta", {"type": "response.output_text.delta", "delta": '{"ok"'}),
        ("response.output_text.delta", {"type": "response.output_text.delta", "delta": ": true}"}),
        ("response.completed", {"type": "response.completed", "response": _payload(usage, tier="fast", output=False)}),
    ]
    calls = _post_capture(monkeypatch, _Resp(lines=_sse(events)))
    deltas = []
    out = llm.call("gpt-6.1-sol", "sys", "json", max_out=25, retries=0, on_text_delta=deltas.append)
    assert calls[0][1]["json"]["stream"] is True
    assert deltas == ['{"ok"', ": true}"]
    assert out["text"] == '{"ok": true}'
    assert out["json"] == {"ok": True}
    assert out["status"] == "completed"
    assert set(out) == {"text", "json", "usd", "latency_s", "usage", "model", "status", "attempts", "usd_reserved"}
    # 700 ordinary*$2 + 100 cached*$0.10 + 200 30m writes*$2.50 + 10 output*$10, times 2 for Fast.
    assert out["usd"] == pytest.approx((700 * 2.0 + 100 * 0.10 + 200 * 2.50 + 10 * 10.0) * 2.0 / 1e6)


def test_streaming_flag_off_does_not_use_sse_path(monkeypatch):
    calls = _post_capture(monkeypatch, _Resp(_payload()))
    out = llm.call("gpt-6.1-sol", "sys", "json", max_out=25, retries=0, on_text_delta=lambda d: None)
    assert "stream" not in calls[0][1]["json"]
    assert out["text"] == '{"ok": true}'


def test_fast_downgraded_to_default_is_billed_at_default(monkeypatch):
    monkeypatch.setenv("ATLAS_OPENAI_SERVICE_TIER", "fast")
    _post_capture(monkeypatch, _Resp(_payload(_usage(inp=100, out=10), tier="default")))
    out = llm.call("gpt-6.1-sol", "sys", "json", max_out=25, retries=0)
    assert out["usd"] == pytest.approx((100 * 2.0 + 10 * 10.0) / 1e6)


def test_streaming_uses_pooled_client_stream_transport(monkeypatch):
    import httpx

    monkeypatch.setenv("ATLAS_OPENAI_STREAM", "1")
    usage = _usage(inp=1, out=1)
    events = [
        ("response.output_text.delta", {"type": "response.output_text.delta", "delta": "x"}),
        ("response.completed", {"type": "response.completed", "response": _payload(usage, output=False)}),
    ]
    sse = "".join(
        f"event: {name}\ndata: {json.dumps(payload)}\n\n" for name, payload in events
    )
    seen_requests = []

    def handler(request):
        seen_requests.append(json.loads(request.read()))
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=sse)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(llm, "_HTTP_CLIENT", client)
    try:
        deltas = []
        out = llm.call("gpt-6-luna", "sys", "json", max_out=1, retries=0, on_text_delta=deltas.append)
        assert seen_requests[0]["stream"] is True
        assert deltas == ["x"]
        assert out["text"] == "x"
        assert out["usage"] == usage
    finally:
        client.close()
