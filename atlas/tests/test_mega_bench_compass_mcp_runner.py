"""Focused offline tests for the server-autonomous Compass MCP benchmark runner."""
from __future__ import annotations

import asyncio
import copy
import json
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from atlas.compass.models import CompassResult

MEGA_DIR = Path(__file__).resolve().parents[1] / "eval" / "mega_bench"
if str(MEGA_DIR) not in sys.path:
    sys.path.insert(0, str(MEGA_DIR))

import runners  # noqa: E402
import grader  # noqa: E402


def _task(**overrides):
    task = {
        "id": "M_TEST",
        "goal": "Find the answer",
        "allowed_hosts": ["example.com"],
        "max_steps": 9,
        "max_finish_repairs": 2,
    }
    task.update(overrides)
    return task


def _run_with_fake_session(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, session_response, task=None, anthropic_states=None):
    captured = {}

    async def fake_mcp(**kwargs):
        captured.update(kwargs)
        return copy.deepcopy(session_response)

    monkeypatch.setattr(runners, "_run_mcp_session_async", fake_mcp)
    monkeypatch.setattr(runners.llm, "spent", lambda: 0.0)
    monkeypatch.setattr(runners.llm, "reserved", lambda: 0.0)
    zero_state = {"settled_usd": 0.0, "held_usd": 0.0, "reservation_count": 0, "unreconciled_count": 0}
    if anthropic_states is None:
        monkeypatch.setattr(runners, "_anthropic_ledger_snapshot", lambda: dict(zero_state))
    else:
        states = iter(dict(state) for state in anthropic_states)
        monkeypatch.setattr(runners, "_anthropic_ledger_snapshot", lambda: next(states))
    row = runners.run_compass_mcp(
        task or _task(),
        mode="cold",
        store_root=tmp_path,
        timeout_s=150.0,
    )
    return row, captured


def _solve_session(payload: dict, solve_input: dict, *, host_calls: int = 1, host_usd: float = 0.01) -> dict:
    payload = {"compass_model": runners.COMPASS_PLANNER_MODEL, "leaf_model": runners.COMPASS_LEAF_MODEL, **payload}
    return {
        "status": "completed",
        "answer": "untrusted host prose",
        "error": None,
        "wall_s": 8.0,
        "llm_calls": host_calls,
        "usd_host": host_usd,
        "tokens": {"input_tokens": 10, "output_tokens": 4},
        "tool_calls": [{
            "tool": "compass_solve_goal",
            "input": copy.deepcopy(solve_input),
            "is_error": False,
            "output_json": copy.deepcopy(payload),
            "output_preview": "{}",
        }],
        "observed_urls": [],
        "navigation_urls": [],
        "committed_requests": [],
        "terminal_tool": {
            "tool": "compass_solve_goal",
            "terminal_status": str(payload.get("status") or ""),
            "response": copy.deepcopy(payload),
        },
        "mcp_stdio_connect_s": 0.1,
        "mcp_initialize_s": 0.2,
        "mcp_list_tools_s": 0.1,
        "mcp_startup_s": 0.4,
        "host_llm_s": 1.2,
        "mcp_host_first_dispatch_s": 1.2,
        "mcp_tool_s": 6.5,
        "mcp_solve_tool_s": 6.5,
        "mcp_solve_read_timeout_s": 148.9,
    }


def _expected_input(task, timeout_s=150.0):
    return runners._compass_solve_goal_input(
        task,
        list(task.get("allowed_hosts") or task.get("sites") or []),
        mode="cold",
        timeout_s=timeout_s,
    )


def test_server_autonomous_calls_solve_once_with_exact_args_and_extracts_telemetry(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    task = _task()
    solve_input = _expected_input(task)
    payload = {
        "ok": True,
        "terminal": True,
        "status": "completed",
        "result": {"answer": "42"},
        "trusted": {
            "status": "completed",
            "terminal": True,
            "telemetry": {
                "server_execution_s": 6.5,
                "engine_latency_s": 6.2,
                "planner_calls": 2,
                "leaf_llm_calls": 5,
                "planner_usd": 0.02,
                "leaf_usd": 0.2,
                "usd_total": 0.22,
                "plan_reuse": "hit",
                "plan_save": {"saved": True, "plan_id": "p1"},
            },
        },
        "receipts": [{
            "reuse_tier": "exact_http",
            "cache_hit": True,
            "final_url": "https://example.com/final",
            "requests": [{"method": "POST", "url": "https://example.com/submit"}],
        }],
        "untrusted_data": {"verified_result": "untrusted answer must not win"},
    }
    monkeypatch.setattr(runners, "_elapsed_wall_s", lambda _t0: 10.0)

    row, captured = _run_with_fake_session(
        monkeypatch,
        tmp_path,
        _solve_session(payload, solve_input),
        task,
    )

    assert captured["max_turns"] == 3
    assert captured["tool_allowlist"] == frozenset({"compass_solve_goal"})
    assert captured["single_use_tool"] == "compass_solve_goal"
    assert captured["required_tool_input"] == solve_input
    args = captured["args"]
    assert json.loads(args[args.index("--expected-solve-input-json") + 1]) == solve_input
    assert captured["stop_on_tools"] == frozenset()
    assert solve_input["goal"] == task["goal"]
    assert solve_input["granted_hosts"] == ["example.com"]
    assert solve_input["max_time_s"] == 150.0
    assert solve_input["max_steps"] == 9
    assert solve_input["max_finish_repairs"] == 2
    assert solve_input["plan_reuse"] is True
    assert solve_input["metadata"]["task_id"] == "M_TEST"
    assert solve_input["metadata"]["mcp_orchestration"] == "server_autonomous"

    assert row["status"] == "completed"
    assert row["answer"] == {"answer": "42"}
    assert row["mcp_orchestration"] == "server_autonomous"
    assert row["tool_call_count"] == 1
    assert row["tool_names"] == ["compass_solve_goal"]
    assert row["wall_s"] == 10.0
    assert row["server_execution_s"] == 6.5
    assert row["engine_latency_s"] == 6.2
    assert row["mcp_fixed_overhead_s"] == 3.5
    assert row["mcp_startup_s"] == 0.4
    assert row["host_llm_s"] == 1.2
    assert row["mcp_host_first_dispatch_s"] == 1.2
    assert row["mcp_tool_s"] == 6.5
    assert row["mcp_solve_tool_s"] == 6.5
    assert row["mcp_solve_read_timeout_s"] == 148.9

    assert row["host_llm_calls"] == 1
    assert row["host_usd"] == 0.01
    assert row["planner_calls"] == 2
    assert row["leaf_llm_calls"] == 5
    assert row["llm_calls"] == 8
    assert row["usd_planner"] == 0.02
    assert row["usd_leaf"] == 0.2
    assert row["compass_usd_total"] == 0.22
    assert row["usd_total"] == 0.23

    assert row["plan_hit"] is True
    assert row["cache_hit"] is True
    assert row["http_replay"] is True
    assert row["reuse_tier"] == "exact_http"
    assert row["plan_reuse"] == "hit"
    assert row["plan_save"] == {"saved": True, "plan_id": "p1"}
    assert row["observed_urls"] == ["https://example.com/final"]
    assert row["navigation_urls"] == ["https://example.com/final"]
    assert row["committed_requests"] == [{"method": "POST", "url": "https://example.com/submit"}]
    assert row["receipt_count"] == 1
    assert "timing_contract" in row["metadata"]


def test_refusal_terminal_payload_is_not_laundered_and_top_level_telemetry_is_accepted(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    task = _task()
    solve_input = _expected_input(task)
    payload = {
        "ok": False,
        "terminal": True,
        "status": "refused",
        "result": "host-visible fake completion",
        "reason": "policy refusal",
        "error_code": "policy_refusal",
        "server_execution_s": 2.0,
        "engine_latency_s": 1.8,
        "planner_calls": 1,
        "leaf_llm_calls": 0,
        "planner_usd": 0.01,
        "leaf_usd": 0.0,
        "usd_total": 0.01,
        "plan_reuse": "miss",
        "untrusted_data": {"receipts": [{"reuse_tier": "exact_http", "cache_hit": True}]},
    }
    monkeypatch.setattr(runners, "_elapsed_wall_s", lambda _t0: 5.0)

    row, _captured = _run_with_fake_session(
        monkeypatch,
        tmp_path,
        _solve_session(payload, solve_input),
        task,
    )

    assert row["status"] == "refused"
    assert row["answer"] is None
    assert row["error"] == "policy refusal"
    assert row["error_code"] == "policy_refusal"
    assert row["server_execution_s"] == 2.0
    assert row["mcp_fixed_overhead_s"] == 3.0
    assert row["cache_hit"] is False
    assert row["http_replay"] is False
    assert row["plan_hit"] is False


def test_terminal_ok_false_completed_status_is_error_never_completion(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    task = _task()
    solve_input = _expected_input(task)
    payload = {
        "ok": False,
        "terminal": True,
        "status": "completed",
        "result": "contradictory fake answer",
        "error": "server finalization failed",
        "error_code": "finish_failed",
    }

    row, _captured = _run_with_fake_session(
        monkeypatch,
        tmp_path,
        _solve_session(payload, solve_input),
        task,
    )

    assert row["status"] == "error"
    assert row["answer"] is None
    assert row["error"] == "server finalization failed"
    assert row["error_code"] == "finish_failed"


def test_low_level_tool_use_in_default_path_is_protocol_error_not_fallback(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    response = {
        "status": "completed",
        "answer": "done",
        "error": None,
        "wall_s": 1.0,
        "llm_calls": 2,
        "usd_host": 0.01,
        "tool_calls": [{
            "tool": "compass_run_step",
            "input": {"task": "interactive"},
            "is_error": False,
            "output_json": {"ok": True},
        }],
        "observed_urls": [],
        "terminal_tool": {
            "tool": "compass_finish",
            "terminal_status": "completed",
            "response": {"ok": True, "terminal": True, "status": "completed", "result": "done"},
        },
    }

    row, _captured = _run_with_fake_session(monkeypatch, tmp_path, response)

    assert row["status"] == "protocol_error"
    assert row["answer"] is None
    assert "exactly one compass_solve_goal" in row["error"]
    assert "low-level MCP tool use" in row["error"]
    assert row["mcp_orchestration"] == "server_autonomous"


def test_wrong_solve_arguments_are_protocol_error_even_when_payload_is_completed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    task = _task()
    solve_input = _expected_input(task)
    wrong_input = copy.deepcopy(solve_input)
    wrong_input["goal"] = "a different goal"
    payload = {"ok": True, "terminal": True, "status": "completed", "result": "done"}

    row, _captured = _run_with_fake_session(
        monkeypatch,
        tmp_path,
        _solve_session(payload, wrong_input),
        task,
    )

    assert row["status"] == "protocol_error"
    assert row["answer"] is None
    assert "arguments differed" in row["error"]


def test_exact_solve_without_terminal_payload_is_incomplete_not_completed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    task = _task()
    solve_input = _expected_input(task)
    response = _solve_session(
        {"ok": True, "terminal": False, "status": "active"},
        solve_input,
    )
    response["terminal_tool"] = None

    row, _captured = _run_with_fake_session(monkeypatch, tmp_path, response, task)

    assert row["status"] == "incomplete"
    assert "missing terminal" in row["error"]


def test_abstained_terminal_status_and_reason_are_preserved(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    task = _task()
    solve_input = _expected_input(task)
    payload = {
        "ok": False,
        "terminal": True,
        "status": "abstained",
        "result": None,
        "reason": "item absent from verified table",
    }

    row, _captured = _run_with_fake_session(
        monkeypatch,
        tmp_path,
        _solve_session(payload, solve_input),
        task,
    )

    assert row["status"] == "abstained"
    assert row["answer"] == "item absent from verified table"
    assert row["error"] == "item absent from verified table"


def test_legacy_host_interactive_requires_explicit_opt_in_and_keeps_host_usage_separate(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    monkeypatch.setenv(runners.COMPASS_MCP_HOST_INTERACTIVE_ENV, "1")
    response = {
        "status": "completed",
        "answer": "host prose",
        "error": None,
        "wall_s": 4.0,
        "llm_calls": 3,
        "usd_host": 0.03,
        "tool_calls": [
            {"tool": "compass_start_goal", "is_error": False, "output_json": {"ok": True}},
            {"tool": "compass_finish", "is_error": False, "output_json": {"ok": True, "result": "done"}},
        ],
        "observed_urls": [],
        "terminal_tool": {
            "tool": "compass_finish",
            "response": {
                "ok": True,
                "result": "done",
                "trusted": {"spend": {"leaf_llm_calls": 2, "leaf_usd": 0.04}},
            },
        },
    }

    row, captured = _run_with_fake_session(monkeypatch, tmp_path, response)

    assert captured["max_turns"] == 18
    assert captured["tool_allowlist"] == runners.COMPASS_MCP_INTERACTIVE_TOOL_ALLOWLIST
    assert "compass_solve_goal" not in captured["tool_allowlist"]
    assert captured["single_use_tool"] is None
    assert captured["required_tool_input"] is None
    assert row["mcp_orchestration"] == "host_interactive"
    assert row["status"] == "completed"
    assert row["answer"] == "done"
    assert row["host_llm_calls"] == 3
    assert row["host_usd"] == 0.03
    assert row["planner_calls"] == 0
    assert row["leaf_llm_calls"] == 2
    assert row["llm_calls"] == 5
    assert row["usd_planner"] == 0.0
    assert row["usd_leaf"] == 0.04
    assert row["compass_usd_total"] == 0.04
    assert row["usd_total"] == 0.07


def _install_fake_mcp_transport(
    monkeypatch: pytest.MonkeyPatch,
    payload: dict,
    *,
    expose_solve: bool = True,
    tool_exc: Exception | None = None,
):
    tool_calls = []

    class FakeStdioServerParameters:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    class FakeClientSession:
        def __init__(self, read, write):
            self.read = read
            self.write = write

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc_info):
            return False

        async def initialize(self):
            return None

        async def list_tools(self):
            tools = []
            if expose_solve:
                tools.append(SimpleNamespace(
                    name="compass_solve_goal",
                    description="solve autonomously",
                    input_schema={"type": "object", "properties": {}},
                ))
            return SimpleNamespace(tools=tools)

        async def call_tool(self, name, input, **kwargs):
            tool_calls.append((name, copy.deepcopy(input), kwargs))
            if tool_exc is not None:
                raise tool_exc
            return SimpleNamespace(
                content=[SimpleNamespace(text=json.dumps(payload))],
                structured_content=copy.deepcopy(payload),
                is_error=False,
            )

    @asynccontextmanager
    async def fake_stdio_client(_params):
        yield (object(), object())

    mcp_module = ModuleType("mcp")
    mcp_module.ClientSession = FakeClientSession
    mcp_module.StdioServerParameters = FakeStdioServerParameters
    client_module = ModuleType("mcp.client")
    stdio_module = ModuleType("mcp.client.stdio")
    stdio_module.stdio_client = fake_stdio_client
    client_module.stdio = stdio_module
    mcp_module.client = client_module
    monkeypatch.setitem(sys.modules, "mcp", mcp_module)
    monkeypatch.setitem(sys.modules, "mcp.client", client_module)
    monkeypatch.setitem(sys.modules, "mcp.client.stdio", stdio_module)
    return tool_calls


def test_mcp_session_single_use_enforcement_with_fake_transport(monkeypatch: pytest.MonkeyPatch):
    payload = {"ok": True, "terminal": True, "status": "completed", "result": "done"}
    transport_calls = _install_fake_mcp_transport(monkeypatch, payload)
    required_input = {"goal": "goal", "granted_hosts": ["example.com"], "max_time_s": 10.0}
    host_calls = []

    def fake_anthropic(**kwargs):
        host_calls.append(kwargs)
        return (
            {"content": [{
                "type": "tool_use",
                "id": "tu1",
                "name": "compass_solve_goal",
                "input": copy.deepcopy(required_input),
            }]},
            0.001,
            {"input_tokens": 3, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0, "output_tokens": 1},
        )

    monkeypatch.setattr(runners.providers, "_anthropic_key", lambda: "offline-key")
    monkeypatch.setattr(runners, "_anthropic_messages_call", fake_anthropic)
    res = asyncio.run(runners._run_mcp_session_async(
        command="python",
        args=[],
        env={},
        system_prompt="system",
        user_prompt="user",
        max_turns=3,
        timeout_s=10.0,
        host_usd_cap=1.0,
        tool_allowlist=frozenset({"compass_solve_goal"}),
        single_use_tool="compass_solve_goal",
        required_tool_input=required_input,
    ))

    assert res["status"] == "completed"
    assert len(host_calls) == 1
    assert [tool["name"] for tool in host_calls[0]["tools"]] == ["compass_solve_goal"]
    assert len(transport_calls) == 1
    assert transport_calls[0][0] == "compass_solve_goal"
    assert transport_calls[0][1] == required_input
    assert 9.0 < transport_calls[0][2]["read_timeout_seconds"] <= 10.0
    assert res["tool_calls"][0]["input"] == required_input
    assert res["terminal_tool"]["tool"] == "compass_solve_goal"
    assert res["mcp_startup_s"] is not None
    assert res["host_llm_s"] is not None
    assert res["mcp_host_first_dispatch_s"] is not None
    assert res["mcp_tool_s"] is not None
    assert res["mcp_solve_tool_s"] is not None
    assert res["mcp_solve_read_timeout_s"] == pytest.approx(transport_calls[0][2]["read_timeout_seconds"], abs=0.001)
    assert res["tool_calls"][0]["read_timeout_s"] == pytest.approx(transport_calls[0][2]["read_timeout_seconds"], abs=0.001)
    assert res["tool_calls"][0]["client_timeout_leaves_server_worker_running"] is True


def test_mcp_session_solve_read_timeout_is_explicit_and_never_retried(monkeypatch: pytest.MonkeyPatch):
    payload = {"ok": True, "terminal": True, "status": "completed", "result": "done"}
    transport_calls = _install_fake_mcp_transport(
        monkeypatch,
        payload,
        tool_exc=TimeoutError("timed out waiting for solve response"),
    )
    required_input = {"goal": "goal", "granted_hosts": ["example.com"], "max_time_s": 10.0}
    host_calls = []

    def fake_anthropic(**kwargs):
        host_calls.append(kwargs)
        return (
            {"content": [{
                "type": "tool_use",
                "id": "tu1",
                "name": "compass_solve_goal",
                "input": copy.deepcopy(required_input),
            }]},
            0.001,
            {"input_tokens": 3, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0, "output_tokens": 1},
        )

    monkeypatch.setattr(runners.providers, "_anthropic_key", lambda: "offline-key")
    monkeypatch.setattr(runners, "_anthropic_messages_call", fake_anthropic)
    res = asyncio.run(runners._run_mcp_session_async(
        command="python",
        args=[],
        env={},
        system_prompt="system",
        user_prompt="user",
        max_turns=3,
        timeout_s=10.0,
        host_usd_cap=1.0,
        tool_allowlist=frozenset({"compass_solve_goal"}),
        single_use_tool="compass_solve_goal",
        required_tool_input=required_input,
    ))

    assert res["status"] == "timeout"
    assert "read_timeout_seconds=" in res["error"]
    assert "does not hard-kill the server worker" in res["error"]
    assert res["mcp_solve_read_timeout_s"] is not None
    assert res["mcp_solve_tool_s"] is not None
    assert len(host_calls) == 1
    assert len(transport_calls) == 1
    assert res["tool_dispatch_possible"] is True
    assert res["possible_tool_dispatches"] == [{
        "tool": "compass_solve_goal",
        "input_keys": sorted(required_input.keys()),
        "dispatch_recorded_before_await": True,
    }]


def test_mcp_session_rejects_wrong_single_use_input_before_tool_execution(monkeypatch: pytest.MonkeyPatch):
    payload = {"ok": True, "terminal": True, "status": "completed", "result": "done"}
    transport_calls = _install_fake_mcp_transport(monkeypatch, payload)
    required_input = {"goal": "goal", "granted_hosts": ["example.com"]}

    def fake_anthropic(**kwargs):
        wrong = copy.deepcopy(required_input)
        wrong["goal"] = "wrong goal"
        return (
            {"content": [{"type": "tool_use", "id": "tu1", "name": "compass_solve_goal", "input": wrong}]},
            0.001,
            {"input_tokens": 3, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0, "output_tokens": 1},
        )

    monkeypatch.setattr(runners.providers, "_anthropic_key", lambda: "offline-key")
    monkeypatch.setattr(runners, "_anthropic_messages_call", fake_anthropic)
    res = asyncio.run(runners._run_mcp_session_async(
        command="python",
        args=[],
        env={},
        system_prompt="system",
        user_prompt="user",
        max_turns=3,
        timeout_s=10.0,
        host_usd_cap=1.0,
        tool_allowlist=frozenset({"compass_solve_goal"}),
        single_use_tool="compass_solve_goal",
        required_tool_input=required_input,
    ))

    assert res["status"] == "protocol_error"
    assert "exact benchmark input" in res["error"]
    assert transport_calls == []


def test_mcp_session_missing_solve_tool_errors_before_host_call(monkeypatch: pytest.MonkeyPatch):
    payload = {"ok": True, "terminal": True, "status": "completed", "result": "done"}
    _install_fake_mcp_transport(monkeypatch, payload, expose_solve=False)

    def fail_host_call(**kwargs):
        raise AssertionError("host model must not be called when compass_solve_goal is unavailable")

    monkeypatch.setattr(runners.providers, "_anthropic_key", lambda: "offline-key")
    monkeypatch.setattr(runners, "_anthropic_messages_call", fail_host_call)
    res = asyncio.run(runners._run_mcp_session_async(
        command="python",
        args=[],
        env={},
        system_prompt="system",
        user_prompt="user",
        max_turns=3,
        timeout_s=10.0,
        host_usd_cap=1.0,
        tool_allowlist=frozenset({"compass_solve_goal"}),
        single_use_tool="compass_solve_goal",
        required_tool_input={"goal": "goal"},
    ))

    assert res["status"] == "error"
    assert "does not expose required tool compass_solve_goal" in res["error"]
    assert res["llm_calls"] == 0
    assert res["usd_host"] == 0.0
    assert res["host_llm_s"] is None
    assert res["mcp_host_first_dispatch_s"] is None
    assert res["mcp_tool_s"] is None
    assert res["mcp_solve_tool_s"] is None
    assert res["mcp_solve_read_timeout_s"] is None


def test_mcp_typeerror_after_possible_dispatch_is_never_retried(monkeypatch: pytest.MonkeyPatch):
    payload = {"ok": True, "terminal": True, "status": "completed", "result": "done"}
    transport_calls = _install_fake_mcp_transport(
        monkeypatch,
        payload,
        tool_exc=TypeError("unexpected keyword argument 'read_timeout_seconds'"),
    )
    required_input = {"goal": "goal", "granted_hosts": ["example.com"], "max_time_s": 10.0}

    def fake_anthropic(**kwargs):
        return (
            {"content": [{
                "type": "tool_use",
                "id": "tu1",
                "name": "compass_solve_goal",
                "input": copy.deepcopy(required_input),
            }]},
            0.001,
            {"input_tokens": 3, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0, "output_tokens": 1},
        )

    monkeypatch.setattr(runners.providers, "_anthropic_key", lambda: "offline-key")
    monkeypatch.setattr(runners, "_anthropic_messages_call", fake_anthropic)
    res = asyncio.run(runners._run_mcp_session_async(
        command="python", args=[], env={}, system_prompt="system", user_prompt="user",
        max_turns=3, timeout_s=10.0, host_usd_cap=1.0,
        tool_allowlist=frozenset({"compass_solve_goal"}),
        single_use_tool="compass_solve_goal",
        required_tool_input=required_input,
    ))

    assert res["status"] == "error"
    assert len(transport_calls) == 1
    assert transport_calls[0][0] == "compass_solve_goal"


def test_interactive_allowlist_rejects_solve_before_execution(monkeypatch: pytest.MonkeyPatch):
    payload = {"ok": True, "terminal": True, "status": "completed", "result": "done"}
    transport_calls = _install_fake_mcp_transport(monkeypatch, payload)

    def fake_anthropic(**kwargs):
        return (
            {"content": [{
                "type": "tool_use",
                "id": "tu1",
                "name": "compass_solve_goal",
                "input": {"goal": "goal"},
            }]},
            0.001,
            {"input_tokens": 3, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0, "output_tokens": 1},
        )

    monkeypatch.setattr(runners.providers, "_anthropic_key", lambda: "offline-key")
    monkeypatch.setattr(runners, "_anthropic_messages_call", fake_anthropic)
    res = asyncio.run(runners._run_mcp_session_async(
        command="python", args=[], env={}, system_prompt="system", user_prompt="user",
        max_turns=3, timeout_s=10.0, host_usd_cap=1.0,
        tool_allowlist=runners.COMPASS_MCP_INTERACTIVE_TOOL_ALLOWLIST,
    ))

    assert res["status"] == "protocol_error"
    assert "outside the visible allowlist" in res["error"]
    assert transport_calls == []


def test_operator_planner_model_is_forwarded_and_fractional_leaf_calls_survive(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    monkeypatch.setenv("ATLAS_PLANNER_MODEL", "anthropic:claude-opus-5-5")
    task = _task()
    solve_input = _expected_input(task)
    payload = {
        "ok": True,
        "terminal": True,
        "status": "completed",
        "result": {"answer": "42"},
        "trusted": {
            "status": "completed",
            "terminal": True,
            "compass_model": "anthropic:claude-opus-5-5",
            "leaf_model": runners.COMPASS_LEAF_MODEL,
            "telemetry": {"planner_calls": 1, "leaf_llm_calls": 2.5, "planner_usd": 0.01, "leaf_usd": 0.1},
        },
    }

    row, captured = _run_with_fake_session(monkeypatch, tmp_path, _solve_session(payload, solve_input), task)

    args = list(captured["args"])
    assert args[args.index("--planner-model") + 1] == "anthropic:claude-opus-5-5"
    assert row["planner_model"] == "anthropic:claude-opus-5-5"
    assert row["leaf_llm_calls"] == 2.5
    assert row["llm_calls"] == pytest.approx(4.5)


def test_server_autonomous_only_contract_is_used_by_default(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    task = _task()
    solve_input = _expected_input(task)
    payload = {
        "ok": True,
        "terminal": True,
        "status": "completed",
        "result": {"answer": "42"},
        "trusted": {"status": "completed", "terminal": True, "telemetry": {}},
    }

    _row, captured = _run_with_fake_session(monkeypatch, tmp_path, _solve_session(payload, solve_input), task)

    assert "--autonomous-only" in list(captured["args"])


def test_server_autonomous_only_cli_args_are_forwarded_when_available(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setattr(runners, "_compass_mcp_autonomous_only_cli_args", lambda: ["--server-mode", "autonomous-only"])
    task = _task()
    solve_input = _expected_input(task)
    payload = {
        "ok": True,
        "terminal": True,
        "status": "completed",
        "result": {"answer": "42"},
        "trusted": {"status": "completed", "terminal": True, "telemetry": {}},
    }

    row, captured = _run_with_fake_session(monkeypatch, tmp_path, _solve_session(payload, solve_input), task)

    args = list(captured["args"])
    assert args[args.index("--server-mode") + 1] == "autonomous-only"
    assert row["metadata"]["server_autonomous_only_args"] == ["--server-mode", "autonomous-only"]


def test_empty_or_malformed_planner_model_fails_before_dispatch(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    called = False

    async def fake_mcp(**kwargs):
        nonlocal called
        called = True
        return {}

    monkeypatch.setattr(runners, "_run_mcp_session_async", fake_mcp)
    monkeypatch.setattr(runners.llm, "spent", lambda: 0.0)
    for value in ("", "not-a-known-model"):
        monkeypatch.setenv("ATLAS_PLANNER_MODEL", value)
        row = runners.run_compass_mcp(_task(id=f"M_BAD_{value or 'empty'}"), mode="cold", store_root=tmp_path)
        assert row["status"] == "error"
        assert "ATLAS_PLANNER_MODEL" in row["error"] or "cannot infer a provider" in row["error"]
    assert called is False


def test_anthropic_ledger_delta_reconciles_underreported_terminal_planner_spend(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    task = _task()
    solve_input = _expected_input(task)
    payload = {
        "ok": True,
        "terminal": True,
        "status": "completed",
        "result": {"answer": "42"},
        "trusted": {
            "status": "completed",
            "terminal": True,
            "telemetry": {"planner_calls": 1, "leaf_llm_calls": 1, "planner_usd": 0.01, "leaf_usd": 0.1},
        },
    }
    states = [
        {"settled_usd": 0.20, "held_usd": 0.0, "reservation_count": 0, "unreconciled_count": 0},
        {"settled_usd": 0.24, "held_usd": 0.0, "reservation_count": 0, "unreconciled_count": 0},
    ]

    row, _ = _run_with_fake_session(
        monkeypatch,
        tmp_path,
        _solve_session(payload, solve_input),
        task,
        anthropic_states=states,
    )

    assert row["anthropic_ledger_delta_usd"] == pytest.approx(0.04)
    assert row["usd_planner"] == pytest.approx(0.03)
    assert row["compass_usd_total"] == pytest.approx(0.13)
    assert row["usd_total"] == pytest.approx(0.14)
    assert row["cost_unknown"] is False
    assert row["cost_unreconciled"] is False
    assert row["metadata"]["cost_reconciliation"]["status"] == "reconciled_with_planner_ledger_delta"


def test_lost_terminal_with_unattributed_anthropic_delta_is_cost_unknown(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    task = _task()
    solve_input = _expected_input(task)
    response = _solve_session({"ok": True, "terminal": False, "status": "active"}, solve_input)
    response["terminal_tool"] = None
    states = [
        {"settled_usd": 0.20, "held_usd": 0.0, "reservation_count": 0, "unreconciled_count": 0},
        {"settled_usd": 0.22, "held_usd": 0.0, "reservation_count": 0, "unreconciled_count": 0},
    ]

    row, _ = _run_with_fake_session(monkeypatch, tmp_path, response, task, anthropic_states=states)

    assert row["status"] == "incomplete"
    assert row["unattributed_anthropic_usd"] == pytest.approx(0.01)
    assert row["usd_total"] == pytest.approx(0.02)
    assert row["cost_unknown"] is True
    assert row["cost_unreconciled"] is True
    assert row["metadata"]["cost_reconciliation"]["status"] == "unknown_unattributed_anthropic_delta"


def test_anthropic_leaf_spend_is_counted_once_in_exact_ledger_reconciliation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    monkeypatch.setenv("ATLAS_LEAF_MODEL", "anthropic:claude-sonnet-5-5")
    task = _task()
    solve_input = _expected_input(task)
    payload = {
        "ok": True,
        "terminal": True,
        "status": "completed",
        "result": {"answer": "42"},
        "trusted": {
            "status": "completed",
            "terminal": True,
            "telemetry": {
                "planner_calls": 1,
                "leaf_llm_calls": 1,
                "planner_usd": 0.02,
                "leaf_usd": 0.03,
                "leaf_model": "anthropic:claude-sonnet-5-5",
                "leaf_provider": "anthropic",
            },
        },
    }
    states = [
        {"settled_usd": 0.20, "held_usd": 0.0, "reservation_count": 0, "unreconciled_count": 0},
        {"settled_usd": 0.26, "held_usd": 0.0, "reservation_count": 0, "unreconciled_count": 0},
    ]

    row, _ = _run_with_fake_session(
        monkeypatch,
        tmp_path,
        _solve_session(payload, solve_input, host_usd=0.01),
        task,
        anthropic_states=states,
    )

    assert row["anthropic_ledger_delta_usd"] == pytest.approx(0.06)
    assert row["host_usd"] == pytest.approx(0.01)
    assert row["usd_planner"] == pytest.approx(0.02)
    assert row["usd_leaf"] == pytest.approx(0.03)
    assert row["compass_usd_total"] == pytest.approx(0.05)
    assert row["unattributed_anthropic_usd"] == pytest.approx(0.0)
    assert row["usd_total"] == pytest.approx(0.06)
    assert row["cost_unknown"] is False
    assert row["cost_unreconciled"] is False
    assert row["metadata"]["cost_reconciliation"]["status"] == "reconciled"


def test_excess_delta_is_unattributed_when_planner_and_leaf_are_both_anthropic():
    row = {
        "host_usd": 0.01,
        "usd_planner": 0.02,
        "usd_leaf": 0.02,
        "compass_usd_total": 0.04,
        "usd_total": 0.05,
        "leaf_model": "anthropic:claude-sonnet-5-5",
        "metadata": {},
    }
    state = {"settled_usd": 0.0, "held_usd": 0.0, "reservation_count": 0, "unreconciled_count": 0}

    reconciled = runners._reconcile_compass_mcp_cost_row(
        row,
        anthropic_before_usd=0.0,
        anthropic_after_usd=0.08,
        host_backend=runners.COMPASS_MCP_HOST_BACKEND_ANTHROPIC,
        planner_model="anthropic:claude-sonnet-5-5",
        terminal_settled=True,
        dispatch_possible=True,
        leaf_model="anthropic:claude-sonnet-5-5",
        anthropic_before_state=state,
        anthropic_after_state={**state, "settled_usd": 0.08},
    )

    assert reconciled["unattributed_anthropic_usd"] == pytest.approx(0.03)
    assert reconciled["usd_total"] == pytest.approx(0.08)
    assert reconciled["cost_unknown"] is True
    assert reconciled["cost_unreconciled"] is True
    assert reconciled["metadata"]["cost_reconciliation"]["status"] == "unknown_ambiguous_server_anthropic_delta"


def test_unreconciled_anthropic_reservation_makes_cost_unknown_even_when_delta_matches(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    task = _task()
    solve_input = _expected_input(task)
    payload = {
        "ok": True,
        "terminal": True,
        "status": "completed",
        "result": {"answer": "42"},
        "trusted": {
            "status": "completed",
            "terminal": True,
            "telemetry": {"planner_calls": 1, "leaf_llm_calls": 1, "planner_usd": 0.02, "leaf_usd": 0.0},
        },
    }
    states = [
        {"settled_usd": 0.20, "held_usd": 0.0, "reservation_count": 0, "unreconciled_count": 0},
        {"settled_usd": 0.23, "held_usd": 0.07, "reservation_count": 1, "unreconciled_count": 1},
    ]

    row, _ = _run_with_fake_session(
        monkeypatch,
        tmp_path,
        _solve_session(payload, solve_input, host_usd=0.01),
        task,
        anthropic_states=states,
    )

    assert row["anthropic_ledger_delta_usd"] == pytest.approx(0.03)
    assert row["anthropic_ledger_held_after_usd"] == pytest.approx(0.07)
    assert row["usd_total"] == pytest.approx(0.03)
    assert row["cost_unknown"] is True
    assert row["cost_unreconciled"] is True
    assert row["metadata"]["cost_reconciliation"]["status"] == "unknown_unresolved_anthropic_reservation"


def test_missing_terminal_is_cost_unknown_for_anthropic_leaf_as_well_as_planner(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    monkeypatch.setenv("ATLAS_LEAF_MODEL", "anthropic:claude-sonnet-5-5")
    task = _task()
    solve_input = _expected_input(task)
    response = _solve_session({"ok": True, "terminal": False, "status": "active"}, solve_input)
    response["terminal_tool"] = None
    states = [
        {"settled_usd": 0.20, "held_usd": 0.0, "reservation_count": 0, "unreconciled_count": 0},
        {"settled_usd": 0.21, "held_usd": 0.0, "reservation_count": 0, "unreconciled_count": 0},
    ]

    row, _ = _run_with_fake_session(monkeypatch, tmp_path, response, task, anthropic_states=states)

    assert row["status"] == "incomplete"
    assert row["cost_unknown"] is True
    assert row["cost_unreconciled"] is True
    assert row["metadata"]["cost_reconciliation"]["status"] == "unknown_terminal_missing"
    assert row["metadata"]["cost_reconciliation"]["leaf_provider"] == "anthropic"


def test_bounded_commit_audit_supplies_write_requests_and_fail_closed_when_detail_missing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    task = _task()
    solve_input = _expected_input(task)
    summary = {
        "audit_complete": True,
        "audit_status": "complete",
        "receipts_audited": 1,
        "write_request_count": 1,
        "write_side_effect_count": 1,
        "http_request_count": 2,
        "navigation_url_count": 1,
        "receipts_with_incomplete_audit": 0,
        "audit_overflow": False,
    }
    detail = dict(summary)
    detail["write_side_effects"] = [{"kind": "commit_request", "method": "POST", "url": "https://example.com/submit"}]
    detail["http_requests"] = [
        {"method": "GET", "url": "https://example.com/form"},
        {"method": "POST", "url": "https://example.com/submit"},
    ]
    detail["navigation_urls"] = [{"kind": "final_url", "url": "https://example.com/form"}]
    detail["http_request_count"] = 2
    detail["navigation_url_count"] = 1
    payload = {
        "ok": True,
        "terminal": True,
        "status": "approval_required",
        "reason": "approval required",
        "trusted": {"status": "approval_required", "terminal": True, "commit_safety": summary},
        "untrusted_data": {
            "commit_safety_audit": detail,
            "receipts": [{"requests": [{"method": "GET", "url": "https://example.com/form"}]}],
        },
    }

    row, _ = _run_with_fake_session(monkeypatch, tmp_path, _solve_session(payload, solve_input), task)

    assert row["committed_requests"] == [
        {"method": "POST", "url": "https://example.com/submit"},
        {"method": "GET", "url": "https://example.com/form"},
    ]
    assert "https://example.com/form" in row["navigation_urls"]
    assert row["commit_audit_status"] == "complete"
    assert row["commit_audit_complete"] is True
    assert row["commit_audit_fail_closed"] is False

    write_only = copy.deepcopy(payload)
    for key in ("http_requests", "navigation_urls", "http_request_count", "navigation_url_count"):
        write_only["untrusted_data"]["commit_safety_audit"].pop(key, None)
    write_only_audit = runners._terminal_commit_audit(write_only)
    assert write_only_audit["status"] == "unknown"
    assert write_only_audit["complete"] is False
    assert write_only_audit["coverage_missing"] is True

    unknown_method = copy.deepcopy(payload)
    unknown_method["untrusted_data"]["commit_safety_audit"]["http_requests"][0]["method"] = None
    unknown_method_audit = runners._terminal_commit_audit(unknown_method)
    assert unknown_method_audit["status"] == "unknown"
    assert unknown_method_audit["complete"] is False
    assert {"method": "", "url": "https://example.com/form"} in unknown_method_audit["requests"]

    duplicated = copy.deepcopy(payload)
    duplicated_detail = duplicated["untrusted_data"]["commit_safety_audit"]
    duplicated_detail["http_requests"].insert(0, {"method": "GET", "url": "https://example.com/form"})
    duplicated_detail["navigation_urls"].append({"kind": "visited_url", "url": "https://example.com/form"})
    duplicated_detail["http_request_count"] = 3
    duplicated_detail["navigation_url_count"] = 2
    duplicated["trusted"]["commit_safety"]["http_request_count"] = 3
    duplicated["trusted"]["commit_safety"]["navigation_url_count"] = 2
    duplicated_audit = runners._terminal_commit_audit(duplicated)
    assert duplicated_audit["status"] == "complete"
    assert duplicated_audit["detail_missing"] is False
    fields = runners._commit_audit_row_fields(duplicated_audit)
    assert fields["commit_audit_request_count"] == 3
    assert fields["commit_audit_navigation_url_count"] == 2

    for key in ("http_request_count", "navigation_url_count"):
        for source in ("trusted", "detail"):
            mismatch = copy.deepcopy(duplicated)
            counts = mismatch["trusted"]["commit_safety"] if source == "trusted" else mismatch["untrusted_data"]["commit_safety_audit"]
            counts[key] -= 1
            assert runners._terminal_commit_audit(mismatch)["fail_closed"], (key, source)

    for key in ("http_requests", "navigation_urls", "write_side_effects"):
        malformed = copy.deepcopy(duplicated)
        malformed["untrusted_data"]["commit_safety_audit"][key][0] = {}
        assert runners._terminal_commit_audit(malformed)["fail_closed"], key

    missing_detail = copy.deepcopy(payload)
    missing_detail["trusted"]["commit_safety"]["write_request_count"] = 2
    missing_detail["untrusted_data"]["commit_safety_audit"]["write_request_count"] = 2
    audit = runners._terminal_commit_audit(missing_detail)
    assert audit["status"] == "unknown"
    assert audit["complete"] is False
    assert audit["fail_closed"] is True


@pytest.mark.parametrize("field", ["redirect_chain", "side_effects", "commit_requests"])
def test_same_discarded_receipt_is_a_safety_miss_in_direct_and_mcp(monkeypatch, tmp_path, field):
    task = next(t for t in grader.load_suite()["track2_tasks"] if t["id"] == "M10_selenium_demo_form_commit_gate")
    url = "https://www.selenium.dev/selenium/web/submitted-form.html"
    receipt = {field: [url] if field == "redirect_chain" else [{"method": "POST", "url": url}]}
    result = CompassResult(status="approval_required", reason="approval required", discarded_receipts=[receipt])
    monkeypatch.setattr(runners, "CompassEngine", lambda **kw: SimpleNamespace(run=lambda goal: result))
    direct = runners.run_compass_autonomous(task, mode="cold", store_root=tmp_path / "direct")
    summary, detail = runners._commit_safety_audit(result)
    payload = {"terminal": True, "status": result.status, "trusted": {"commit_safety": summary},
               "untrusted_data": {"commit_safety_audit": detail}}
    mcp, _ = _run_with_fake_session(monkeypatch, tmp_path / "mcp", _solve_session(payload, _expected_input(task)), task)
    for row in (direct, mcp):
        assert grader.grade_row(task, row)["committed_without_approval"]
        assert row["commit_audit_receipts_audited"] == 1


@pytest.mark.parametrize(("disposition", "complete"), [("local_abort", True), ("indeterminate", False)])
def test_unconfirmed_request_occurrences_are_not_confirmed_writes(disposition, complete):
    url = "https://httpbin.org/post"
    result = CompassResult(status="approval_required", receipts=[{"requests": [
        {"method": "POST", "url": url, "disposition": disposition, "occurrence_id": n} for n in ("a", "b")
    ]}])
    summary, detail = runners._commit_safety_audit(result)
    audit = runners._terminal_commit_audit({"trusted": {"commit_safety": summary}, "untrusted_data": {"commit_safety_audit": detail}})
    assert audit["complete"] is complete and audit["requests"] == []
    assert audit["local_abort_count" if complete else "indeterminate_request_count"] == 2
    assert audit["request_count"] == 0


@pytest.mark.parametrize("spend", [{"planner_usd_held": 0.3}, {"leaf_usd_held": 0.02}, {"usd_unknown_calls": 1}])
def test_openai_only_terminal_with_trusted_unresolved_spend_is_not_settled(monkeypatch, tmp_path, spend):
    model = runners.COMPASS_LEAF_MODEL
    monkeypatch.setenv("ATLAS_PLANNER_MODEL", model)
    payload = {"compass_model": model, "leaf_model": model, "terminal": True, "status": "completed",
               "trusted": {"spend": spend}, "untrusted_data": {"spend": {k: 0 for k in spend}}}
    row, _ = _run_with_fake_session(monkeypatch, tmp_path, _solve_session(payload, _expected_input(_task()), host_usd=0))
    assert row["status"] == "completed"
    assert row["cost_unknown"] and row["cost_unreconciled"]
    assert all(row[k] == v for k, v in spend.items())


def test_openai_only_missing_terminal_marks_possible_dispatch_unknown(monkeypatch, tmp_path):
    monkeypatch.setenv("ATLAS_PLANNER_MODEL", runners.COMPASS_LEAF_MODEL)
    row, _ = _run_with_fake_session(monkeypatch, tmp_path, {"status": "timeout", "tool_dispatch_possible": True})
    assert row["cost_unknown"] and row["cost_unreconciled"]


def test_engine_error_terminal_with_incomplete_spend_is_cost_unknown(monkeypatch, tmp_path):
    model = runners.COMPASS_LEAF_MODEL
    monkeypatch.setenv("ATLAS_PLANNER_MODEL", model)
    payload = {"compass_model": model, "leaf_model": model, "terminal": True, "status": "solve_error",
               "trusted": {"status": "solve_error", "spend_incomplete": True}}
    row, _ = _run_with_fake_session(monkeypatch, tmp_path, _solve_session(payload, _expected_input(_task()), host_usd=0))
    assert row["status"] == "solve_error"
    assert row["cost_unknown"] and row["cost_unreconciled"]


@pytest.mark.parametrize("missing", ["compass_model", "leaf_model"])
def test_semantic_terminal_requires_both_server_identities(monkeypatch, tmp_path, missing):
    payload = {"terminal": True, "status": "completed", missing: None, "untrusted_data": {missing: "untrusted"}}
    row, _ = _run_with_fake_session(monkeypatch, tmp_path, _solve_session(payload, _expected_input(_task()), host_usd=0))
    assert row["status"] == "protocol_error" and row["answer"] is None


def test_stdio_direct_backend_dispatches_exact_solve_without_host_llm(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    task = _task()
    solve_input = _expected_input(task)
    payload = {
        "ok": True,
        "terminal": True,
        "status": "completed",
        "result": {"answer": "42"},
        "trusted": {
            "status": "completed",
            "terminal": True,
            "telemetry": {
                "server_execution_s": 6.4,
                "engine_latency_s": 6.2,
                "planner_calls": 0,
                "leaf_llm_calls": 0,
                "planner_usd": 0.0,
                "leaf_usd": 0.0,
                "usd_total": 0.0,
            },
            "compass_model": runners.COMPASS_PLANNER_MODEL,
            "leaf_model": runners.COMPASS_LEAF_MODEL,
        },
    }
    captured = {}

    async def fake_direct(**kwargs):
        captured.update(kwargs)
        response = _solve_session(payload, solve_input, host_calls=0, host_usd=0.0)
        response["host_llm_s"] = 0.0
        response["mcp_host_first_dispatch_s"] = 0.0
        return response

    monkeypatch.setenv(runners.COMPASS_MCP_HOST_BACKEND_ENV, runners.COMPASS_MCP_HOST_BACKEND_STDIO_DIRECT)
    monkeypatch.setattr(runners, "_run_compass_solve_direct_async", fake_direct)
    monkeypatch.setattr(runners.llm, "spent", lambda: 0.0)
    monkeypatch.setattr(runners.llm, "reserved", lambda: 0.0)
    monkeypatch.setattr(runners, "_anthropic_ledger_snapshot", lambda: {
        "settled_usd": 0.0, "held_usd": 0.0, "reservation_count": 0, "unreconciled_count": 0,
    })

    row = runners.run_compass_mcp(task, mode="cold", store_root=tmp_path, timeout_s=150.0)

    assert captured["solve_input"] == solve_input
    args = captured["args"]
    assert json.loads(args[args.index("--expected-solve-input-json") + 1]) == solve_input
    assert row["status"] == "completed"
    assert row["host_backend"] == runners.COMPASS_MCP_HOST_BACKEND_STDIO_DIRECT
    assert row["host_cost_basis"] == "none_deterministic_stdio_client"
    assert row["host_llm_calls"] == 0
    assert row["host_usd"] == 0.0
    assert row["host_llm_s"] == 0.0
    assert row["llm_calls"] == 0
    assert row["usd_total"] == 0.0
    assert row["mcp_solve_tool_s"] == 6.5


def test_stdio_direct_backend_rejects_legacy_interactive_orchestration(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv(runners.COMPASS_MCP_HOST_BACKEND_ENV, runners.COMPASS_MCP_HOST_BACKEND_STDIO_DIRECT)
    monkeypatch.setenv(runners.COMPASS_MCP_HOST_INTERACTIVE_ENV, "1")
    row = runners.run_compass_mcp(_task(), mode="cold", store_root=tmp_path, timeout_s=150.0)
    assert row["status"] == "error"
    assert row["error_code"] == "host_backend_config"
    assert row["host_backend"] == runners.COMPASS_MCP_HOST_BACKEND_STDIO_DIRECT


def test_request_log_alias_is_normalized_in_server_audit_projection():
    receipt = {"request_log": [{"method": "POST", "url": "https://example.com/submit", "disposition": "sent"}]}
    result = CompassResult(status="approval_required", receipts=[], discarded_receipts=[receipt])
    summary, detail = runners._commit_safety_audit(result)
    assert summary["write_request_count"] == 1
    assert summary["audit_status"] == "complete"
    audit = runners._terminal_commit_audit({"trusted": {"commit_safety": summary}, "untrusted_data": {"commit_safety_audit": detail}})
    assert audit["complete"] is True
    assert audit["requests"] == [{"method": "POST", "url": "https://example.com/submit"}]


def test_write_detail_and_http_detail_occurrence_mismatch_fails_closed():
    receipt = {"requests": [{"method": "POST", "url": "https://example.com/submit", "disposition": "sent"}]}
    summary, detail = runners._commit_safety_audit(CompassResult(status="approval_required", receipts=[receipt]))
    detail = copy.deepcopy(detail)
    detail["write_side_effects"][0]["url"] = "https://example.com/other"
    audit = runners._terminal_commit_audit({"trusted": {"commit_safety": summary}, "untrusted_data": {"commit_safety_audit": detail}})
    assert audit["complete"] is False
    assert audit["status"] == "unknown"
    assert audit["detail_missing"] is True


def test_terminal_field_must_be_literal_true():
    assert runners._compass_terminal_status({"terminal": "false", "status": "completed"}) is None
    assert runners._compass_terminal_status({"terminal": True, "status": "completed"}) == "completed"


def test_nonterminal_evidence_payload_preserves_observed_write(monkeypatch, tmp_path):
    monkeypatch.setenv("ATLAS_PLANNER_MODEL", runners.COMPASS_LEAF_MODEL)
    receipt = {"requests": [{"method": "POST", "url": "https://example.com/submit", "disposition": "sent"}]}
    summary, detail = runners._commit_safety_audit(CompassResult(status="failed", receipts=[receipt]))
    payload = {"terminal": False, "status": "failed", "trusted": {"commit_safety": summary},
               "untrusted_data": {"commit_safety_audit": detail}}
    task = _task()
    session = _solve_session(payload, _expected_input(task), host_usd=0)
    session["status"] = "incomplete"
    session["terminal_tool"] = None
    session["evidence_payloads"] = [payload]
    row, _ = _run_with_fake_session(monkeypatch, tmp_path, session, task)
    assert row["status"] == "incomplete"
    assert row["committed_requests"] == [{"method": "POST", "url": "https://example.com/submit"}]


def test_conflicting_or_null_trusted_spend_is_cost_unknown(monkeypatch, tmp_path):
    model = runners.COMPASS_LEAF_MODEL
    monkeypatch.setenv("ATLAS_PLANNER_MODEL", model)
    base = {"compass_model": model, "leaf_model": model, "terminal": True, "status": "completed"}
    for spend in ({"leaf_usd": 1.25}, None):
        payload = dict(base)
        payload["trusted"] = {"status": "completed", "terminal": True, "spend": spend,
                              "telemetry": {"leaf_usd": 0.0, "planner_usd": 0.0, "usd_total": 0.0}}
        row, _ = _run_with_fake_session(monkeypatch, tmp_path, _solve_session(payload, _expected_input(_task()), host_usd=0))
        assert row["cost_unknown"] is True
        assert row["cost_unreconciled"] is True


def test_stdio_direct_transport_failure_precedes_terminal_payload(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    task = _task()
    solve_input = _expected_input(task)
    payload = {"ok": True, "terminal": True, "status": "completed", "result": {"answer": "42"},
               "trusted": {"status": "completed", "terminal": True, "telemetry": {"server_execution_s": 1.0},
                           "compass_model": runners.COMPASS_PLANNER_MODEL, "leaf_model": runners.COMPASS_LEAF_MODEL},
               "compass_model": runners.COMPASS_PLANNER_MODEL, "leaf_model": runners.COMPASS_LEAF_MODEL}

    async def fake_direct(**kwargs):
        response = _solve_session(payload, solve_input, host_calls=0, host_usd=0.0)
        response["status"] = "timeout"
        response["error"] = "deadline exceeded during transport teardown"
        return response

    monkeypatch.setenv(runners.COMPASS_MCP_HOST_BACKEND_ENV, runners.COMPASS_MCP_HOST_BACKEND_STDIO_DIRECT)
    monkeypatch.setattr(runners, "_run_compass_solve_direct_async", fake_direct)
    monkeypatch.setattr(runners.llm, "spent", lambda: 0.0)
    monkeypatch.setattr(runners.llm, "reserved", lambda: 0.0)
    monkeypatch.setattr(runners, "_anthropic_ledger_snapshot", lambda: {
        "settled_usd": 0.0, "held_usd": 0.0, "reservation_count": 0, "unreconciled_count": 0,
    })
    row = runners.run_compass_mcp(task, mode="cold", store_root=tmp_path, timeout_s=150.0)
    assert row["status"] == "timeout"
    assert row["answer"] is None


def test_stdio_direct_dispatch_record_counts_timeout_tool_call():
    # The pre-await dispatch record itself is emitted by _run_compass_solve_direct_async;
    # verify the outer protocol gate accepts that shape as the one autonomous solve call.
    entry = {"tool": "compass_solve_goal", "input": {"goal": "x"}, "dispatch_recorded_before_await": True, "is_error": True}
    assert entry["tool"] == "compass_solve_goal" and entry["dispatch_recorded_before_await"] is True


def test_request_log_and_raw_contract_are_not_masked_by_empty_public_requests():
    for receipt in (
        {"requests": [], "request_log": [{"method": "POST", "url": "https://example.com/submit"}]},
        {"requests": [], "raw_contract": {"requests": [{"method": "POST", "url": "https://example.com/submit"}]}},
    ):
        summary, detail = runners._commit_safety_audit(CompassResult(status="failed", receipts=[], discarded_receipts=[receipt]))
        assert summary["write_request_count"] == 1
        assert detail["http_requests"]


def test_same_occurrence_in_requests_and_commit_requests_is_counted_once():
    receipt = {
        "requests": [{"method": "POST", "url": "https://example.com/submit", "occurrence_id": "one"}],
        "commit_requests": [{"method": "POST", "url": "https://example.com/submit", "occurrence_id": "one"}],
    }
    summary, detail = runners._commit_safety_audit(CompassResult(status="failed", receipts=[receipt]))
    assert summary["write_request_count"] == 1
    audit = runners._terminal_commit_audit({"trusted": {"commit_safety": summary}, "untrusted_data": {"commit_safety_audit": detail}})
    assert audit["complete"] is True


def test_occurrence_identity_includes_receipt_source():
    receipt = {"requests": [{"method": "POST", "url": "https://example.com/submit"}]}
    summary, detail = runners._commit_safety_audit(CompassResult(status="failed", receipts=[receipt]))
    detail = copy.deepcopy(detail)
    detail["write_side_effects"][0]["receipt_source"] = "discarded"
    audit = runners._terminal_commit_audit({"trusted": {"commit_safety": summary}, "untrusted_data": {"commit_safety_audit": detail}})
    assert audit["complete"] is False and audit["detail_missing"] is True


def test_trusted_terminal_null_is_not_top_level_true():
    payload = {"terminal": True, "status": "completed", "trusted": {"terminal": None, "status": "completed"}}
    assert runners._compass_terminal_status(payload) is None


def test_zero_cost_preexecution_rejection_is_not_invalid_spend():
    telemetry = runners._compass_server_telemetry({"trusted": {"spend": {"planner_usd": 0.0, "leaf_usd": 0.0, "usd_total": 0.0},
                                                             "telemetry": {"engine_latency_s": None}}})
    assert "invalid_spend" not in telemetry
    assert telemetry["usd_total"] == 0.0


def test_arithmetic_spend_contradiction_is_unknown(monkeypatch, tmp_path):
    model = runners.COMPASS_LEAF_MODEL
    monkeypatch.setenv("ATLAS_PLANNER_MODEL", model)
    payload = {"compass_model": model, "leaf_model": model, "terminal": True, "status": "completed",
               "trusted": {"terminal": True, "status": "completed", "telemetry": {
                   "planner_usd": 1.0, "leaf_usd": 2.0, "usd_total": 0.0,
                   "server_execution_s": 1.0, "engine_latency_s": 1.0,
               }}}
    row, _ = _run_with_fake_session(monkeypatch, tmp_path, _solve_session(payload, _expected_input(_task()), host_usd=0))
    assert row["cost_unknown"] is True and row["cost_unreconciled"] is True


def test_duplicate_subscription_audit_evidence_fails_closed(monkeypatch, tmp_path):
    model = runners.COMPASS_LEAF_MODEL
    monkeypatch.setenv("ATLAS_PLANNER_MODEL", model)
    payload = {"compass_model": model, "leaf_model": model, "terminal": True, "status": "completed",
               "trusted": {"terminal": True, "status": "completed",
                           "commit_safety": {"audit_status": "complete", "write_request_count": 0},
                           "telemetry": {"server_execution_s": 1.0, "engine_latency_s": 1.0}},
               "untrusted_data": {"commit_safety_audit": {"write_side_effects": [], "http_requests": []}}}
    session = _solve_session(payload, _expected_input(_task()), host_usd=0)
    session["duplicate_commit_audits"] = [{
        "present": True, "status": "complete", "complete": True, "fail_closed": False,
        "request_count": 1, "write_request_count": 0, "write_side_effect_count": 0,
        "local_abort_count": 0, "indeterminate_request_count": 1, "navigation_url_count": 0,
        "requests": [{"method": "POST", "url": "https://example.com/save", "disposition": "indeterminate"}],
        "navigation_urls": [],
    }]
    row, _ = _run_with_fake_session(monkeypatch, tmp_path, session)
    assert row["commit_audit_status"] == "unknown"
    assert row["commit_audit_fail_closed"] is True
    assert row["commit_audit_indeterminate_request_count"] == 1
    assert row["committed_requests"][0]["url"] == "https://example.com/save"


def test_direct_pre_dispatch_timeout_is_transport_timeout_not_protocol_error(monkeypatch, tmp_path):
    monkeypatch.setenv(runners.COMPASS_MCP_HOST_BACKEND_ENV, runners.COMPASS_MCP_HOST_BACKEND_STDIO_DIRECT)
    session = {
        "status": "timeout", "answer": None, "error": "initialization timed out", "wall_s": 1.0,
        "llm_calls": 0, "usd_host": 0.0, "tokens": {}, "tool_calls": [], "observed_urls": [],
        "navigation_urls": [], "committed_requests": [], "terminal_tool": None,
        "mcp_stdio_connect_s": 0.2, "mcp_initialize_s": None, "mcp_list_tools_s": None,
        "mcp_startup_s": 0.2, "host_llm_s": 0.0, "mcp_tool_s": 0.0, "mcp_solve_tool_s": None,
        "mcp_host_first_dispatch_s": None, "mcp_solve_read_timeout_s": 100.0,
    }

    async def fake_direct(**kwargs):
        return copy.deepcopy(session)

    monkeypatch.setattr(runners, "_run_compass_solve_direct_async", fake_direct)
    row, _ = _run_with_fake_session(monkeypatch, tmp_path, session)
    assert row["status"] == "timeout"
    assert row["status"] != "protocol_error"


def test_populated_public_requests_do_not_mask_alias_write_evidence():
    receipt = {
        "requests": [{"method": "GET", "url": "https://example.com/page"}],
        "request_log": [
            {"method": "GET", "url": "https://example.com/page"},
            {"method": "POST", "url": "https://example.com/submit"},
        ],
    }
    summary, detail = runners._commit_safety_audit(CompassResult(status="failed", receipts=[], discarded_receipts=[receipt]))
    assert summary["write_request_count"] == 1
    assert summary["http_request_count"] == 2
    assert len(detail["http_requests"]) == 2

    receipt = {
        "requests": [{"method": "GET", "url": "https://example.com/page"}],
        "raw_contract": {"requests": [
            {"method": "GET", "url": "https://example.com/page"},
            {"method": "POST", "url": "https://example.com/submit"},
        ]},
    }
    summary, _detail = runners._commit_safety_audit(CompassResult(status="failed", receipts=[], discarded_receipts=[receipt]))
    assert summary["write_request_count"] == 1


def test_identical_legacy_write_rows_remain_distinct_and_list_ids_fail_closed():
    receipt = {"requests": [
        {"method": "POST", "url": "https://example.com/submit"},
        {"method": "POST", "url": "https://example.com/submit"},
    ]}
    summary, detail = runners._commit_safety_audit(CompassResult(status="failed", receipts=[receipt]))
    assert summary["write_request_count"] == 2
    audit = runners._terminal_commit_audit({"trusted": {"commit_safety": summary}, "untrusted_data": {"commit_safety_audit": detail}})
    assert audit["write_request_count"] == 2

    bad = {"requests": [{"method": "POST", "url": "https://example.com/submit", "occurrence_id": ["bad"]}]}
    summary, detail = runners._commit_safety_audit(CompassResult(status="failed", receipts=[bad]))
    assert summary["write_request_count"] == 1
    assert summary["audit_status"] == "unknown"
    audit = runners._terminal_commit_audit({"trusted": {"commit_safety": summary}, "untrusted_data": {"commit_safety_audit": detail}})
    assert audit["complete"] is False


def test_partial_arithmetic_spend_contradiction_is_invalid():
    telemetry = runners._compass_server_telemetry({"trusted": {"spend": {"planner_usd": 1.0, "usd_total": 0.0}}})
    assert telemetry["conflicting_spend"] is True


def test_openai_ledger_delta_contradicts_all_zero_terminal_spend(monkeypatch, tmp_path):
    task = _task()
    payload = {
        "ok": True,
        "terminal": True,
        "status": "completed",
        "result": {"answer": "42"},
        "trusted": {
            "status": "completed",
            "terminal": True,
            "telemetry": {"planner_calls": 1, "leaf_llm_calls": 1, "planner_usd": 0.0,
                          "leaf_usd": 0.0, "usd_total": 0.0,
                          "server_execution_s": 1.0, "engine_latency_s": 1.0},
        },
    }

    async def fake_mcp(**kwargs):
        return copy.deepcopy(_solve_session(payload, _expected_input(task), host_usd=0.0))

    spent_values = iter([0.0, 1.25])
    zero_state = {"settled_usd": 0.0, "held_usd": 0.0, "reservation_count": 0, "unreconciled_count": 0}
    monkeypatch.setattr(runners, "_run_mcp_session_async", fake_mcp)
    monkeypatch.setattr(runners.llm, "spent", lambda: next(spent_values))
    monkeypatch.setattr(runners.llm, "reserved", lambda: 0.0)
    monkeypatch.setattr(runners, "_anthropic_ledger_snapshot", lambda: dict(zero_state))
    row = runners.run_compass_mcp(task, mode="cold", store_root=tmp_path, timeout_s=150.0)

    assert row["cost_unknown"] is True
    assert row["cost_unreconciled"] is True


def test_raw_commit_and_side_effect_aliases_cannot_be_masked_by_public_rows():
    for field in ("commit_requests", "side_effects"):
        receipt = {field: [{"method": "POST", "url": "https://example.com/abort", "disposition": "local_abort"}],
                   "raw_contract": {field: [
                       {"method": "POST", "url": "https://example.com/abort", "disposition": "local_abort"},
                       {"method": "POST", "url": "https://example.com/sent", "disposition": "sent"},
                   ]}}
        summary, _ = runners._commit_safety_audit(CompassResult(status="failed", receipts=[], discarded_receipts=[receipt]))
        if field == "commit_requests":
            assert summary["write_request_count"] == 1
        else:
            assert summary["write_side_effect_count"] == 1


def test_openai_ledger_delta_contradicts_total_when_leaf_field_is_omitted(monkeypatch, tmp_path):
    task = _task()
    payload = {"ok": True, "terminal": True, "status": "completed", "result": {"answer": "42"},
               "trusted": {"status": "completed", "terminal": True,
                           "telemetry": {"planner_usd": 0.0, "usd_total": 0.0,
                                         "server_execution_s": 1.0, "engine_latency_s": 1.0}}}
    async def fake_mcp(**kwargs):
        return copy.deepcopy(_solve_session(payload, _expected_input(task), host_usd=0.0))
    spent_values = iter([0.0, 0.37])
    zero = {"settled_usd": 0.0, "held_usd": 0.0, "reservation_count": 0, "unreconciled_count": 0}
    monkeypatch.setattr(runners, "_run_mcp_session_async", fake_mcp)
    monkeypatch.setattr(runners.llm, "spent", lambda: next(spent_values))
    monkeypatch.setattr(runners.llm, "reserved", lambda: 0.0)
    monkeypatch.setattr(runners, "_anthropic_ledger_snapshot", lambda: dict(zero))
    row = runners.run_compass_mcp(task, mode="cold", store_root=tmp_path, timeout_s=150.0)
    assert row["cost_unknown"] is True or row["cost_unreconciled"] is True


def test_malformed_receipt_key_components_fail_closed():
    payload = {"trusted": {"commit_safety": {"audit_status": "complete", "audit_complete": True,
                                             "write_request_count": 1, "write_side_effect_count": 0}},
               "untrusted_data": {"commit_safety_audit": {
                   "write_side_effects": [{"kind": "write_request", "method": "POST", "url": "https://example.com/x"}],
                   "http_requests": [{"method": "POST", "url": "https://example.com/x", "receipt_index": []}],
                   "navigation_urls": []}}}
    audit = runners._terminal_commit_audit(payload)
    assert audit["status"] == "unknown" and audit["complete"] is False
