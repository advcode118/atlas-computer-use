"""Offline tests for Compass MCP read-only batching and mega-bench MCP error handling."""
from __future__ import annotations

import asyncio
import copy
import json
import sys
import threading
import time
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

MEGA_DIR = Path(__file__).resolve().parents[1] / "eval" / "mega_bench"
if str(MEGA_DIR) not in sys.path:
    sys.path.insert(0, str(MEGA_DIR))

import runners  # noqa: E402

from atlas.compass.mcp_server import create_mcp_server  # noqa: E402
from atlas.compass.mcp_session import CompassMCPPolicy, CompassSessionManager, _ManagedSession  # noqa: E402
from atlas.compass.models import CompassAction  # noqa: E402


def test_mcp_server_registers_read_only_batch_tool():
    server = create_mcp_server(manager=CompassSessionManager(CompassMCPPolicy(allowed_hosts=["example.com"])))
    names = {tool.name for tool in server._tool_manager.list_tools()}
    assert "compass_run_batch" in names


def test_execute_batch_rejects_mutating_steps_before_engine_execution():
    manager = CompassSessionManager(CompassMCPPolicy(allowed_hosts=["example.com"]))
    sess = _ManagedSession("s", object(), "goal", {}, time.monotonic())
    manager._sessions["s"] = sess
    out = manager.execute_batch("s", [{
        "type": "run_step", "id": "w", "site": "example.com", "task": "write",
        "effect_class": "write_uncommitted",
    }])
    assert out["ok"] is False
    assert out["status"] == "invalid_action"
    assert "read-only" in out["error"]


def test_withheld_abstain_restores_caller_reason_without_server_error():
    payload = {
        "status": "abstained", "result": None,
        "error": "abstain result withheld: literal payload is ungrounded",
        "reason": "abstain result withheld: literal payload is ungrounded",
    }
    restored = CompassSessionManager._restore_withheld_abstain_reason(
        {"type": "abstain", "result": {"x": 1}, "reason": "evidence was unverified"}, payload)
    assert restored["status"] == "abstained"
    assert restored["caller_reason"] == "evidence was unverified"
    assert restored["reason"].startswith("evidence was unverified")
    assert "withheld" in restored["reason"]
    assert restored["error"] is None
    assert restored["result_withheld"] is True


class _ValidationEngine:
    def __init__(self):
        self._interactive_state = {"allowed_hosts": ["a.example", "b.example"]}
        self._used_action_ids = set()

    def _validated_incoming_action(self, raw, batch_actions=()):
        action = CompassAction.from_dict(raw)
        if any(existing.id == action.id for existing in batch_actions) or action.id in self._used_action_ids:
            raise ValueError("duplicate action id")
        return action

    @staticmethod
    def _interactive_host_policy_error(action, allowed_hosts):
        return None


def test_concurrent_read_only_actions_are_coalesced_into_one_batch():
    manager = CompassSessionManager(CompassMCPPolicy(allowed_hosts=["a.example", "b.example"]))
    sess = _ManagedSession("s", _ValidationEngine(), "goal", {}, time.monotonic())
    manager._sessions["s"] = sess
    manager._shape_payload = lambda payload, sess, extra=None: payload  # type: ignore[method-assign]
    batch_sizes: list[int] = []

    def fake_execute(self, sess, actions):
        batch_sizes.append(len(actions))
        time.sleep(0.05)
        return [{
            "ok": True, "status": "ok", "terminal": False, "closed": False,
            "action": {"id": action.id, "type": action.type, "status": "ok"},
            "untrusted_data": {"action_output": {"host": action.site}},
        } for action in actions]

    original = CompassSessionManager._execute_validated_readonly_actions
    CompassSessionManager._execute_validated_readonly_actions = fake_execute
    barrier = threading.Barrier(2)
    responses = []
    threads = []
    try:
        def call(host, step):
            barrier.wait()
            responses.append(manager.execute_action("s", {
                "type": "run_step", "id": step, "site": host, "task": "read title",
                "effect_class": "read_only",
            }))

        threads = [threading.Thread(target=call, args=(host, f"r{index}"))
                   for index, host in enumerate(("a.example", "b.example"))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=2.0)
    finally:
        CompassSessionManager._execute_validated_readonly_actions = original

    assert all(not thread.is_alive() for thread in threads)
    assert batch_sizes == [2]
    assert len(responses) == 2
    assert all(response["ok"] is True for response in responses)


def test_flatten_exceptions_unwraps_nested_groups():
    inner = ExceptionGroup("inner", [TimeoutError("too slow")])
    outer = ExceptionGroup("outer", [inner, RuntimeError("other")])
    leaves = runners._flatten_exceptions(outer)
    assert any(isinstance(leaf, TimeoutError) for leaf in leaves)
    assert any(isinstance(leaf, RuntimeError) for leaf in leaves)
    status, error = runners._flattened_status_error(outer)
    assert status == "timeout"
    assert "TimeoutError: too slow" in error
    assert "ExceptionGroup" not in error


@pytest.mark.parametrize(("leaf", "status"), [
    (TimeoutError("deadline"), "timeout"),
    (runners.BudgetCapHit("cap"), "budget_blocked"),
])
def test_mcp_wrapper_returns_clean_status_for_exception_group_leaf(monkeypatch: pytest.MonkeyPatch, leaf, status):
    async def raise_group(**kwargs):
        raise ExceptionGroup("taskgroup", [leaf])

    monkeypatch.setattr(runners, "_run_mcp_session_async_impl", raise_group)
    res = asyncio.run(runners._run_mcp_session_async(
        command="fake", args=[], env={}, system_prompt="s", user_prompt="u",
        max_turns=1, timeout_s=1.0, host_usd_cap=1.0,
    ))
    assert res["status"] == status
    assert type(leaf).__name__ in res["error"]
    assert "ExceptionGroup" not in res["error"]


def _install_fake_mcp(monkeypatch: pytest.MonkeyPatch, session_type):
    class FakeParams:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    class FakeStdio:
        def __init__(self, params):
            self.params = params

        async def __aenter__(self):
            return ("read", "write")

        async def __aexit__(self, *args):
            return False

    mcp_mod = ModuleType("mcp")
    client_mod = ModuleType("mcp.client")
    stdio_mod = ModuleType("mcp.client.stdio")
    mcp_mod.ClientSession = session_type
    mcp_mod.StdioServerParameters = FakeParams
    stdio_mod.stdio_client = lambda params: FakeStdio(params)
    client_mod.stdio = stdio_mod
    mcp_mod.client = client_mod
    monkeypatch.setitem(sys.modules, "mcp", mcp_mod)
    monkeypatch.setitem(sys.modules, "mcp.client", client_mod)
    monkeypatch.setitem(sys.modules, "mcp.client.stdio", stdio_mod)


def test_independent_compass_reads_execute_concurrently_with_native_read_timeout(monkeypatch: pytest.MonkeyPatch):
    active = 0
    max_active = 0
    timeout_types = []

    class FakeSession:
        def __init__(self, read, write):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def initialize(self):
            return None

        async def list_tools(self):
            return SimpleNamespace(tools=[])

        async def call_tool(self, name, arguments, read_timeout_seconds=None):
            nonlocal active, max_active
            timeout_types.append(type(read_timeout_seconds))
            active += 1
            max_active = max(max_active, active)
            await asyncio.sleep(0.03)
            active -= 1
            payload = {"ok": True, "status": "ok", "untrusted_data": {"action_output": {"host": arguments.get("site")}}}
            return SimpleNamespace(
                content=[SimpleNamespace(text=json.dumps(payload))],
                structured_content=payload,
                is_error=False,
            )

    _install_fake_mcp(monkeypatch, FakeSession)
    monkeypatch.setattr(runners.providers, "_anthropic_key", lambda: "test-key")
    calls = 0

    def fake_anthropic(**kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            content = [
                {"type": "tool_use", "id": "one", "name": "compass_run_step",
                 "input": {"session_id": "s", "site": "a.example", "task": "read a", "effect_class": "read_only"}},
                {"type": "tool_use", "id": "two", "name": "compass_run_step",
                 "input": {"session_id": "s", "site": "b.example", "task": "read b", "effect_class": "read_only"}},
            ]
        else:
            content = [{"type": "text", "text": "done"}]
        return {"content": content}, 0.0, {
            "input_tokens": 1, "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": 0, "output_tokens": 1,
        }

    monkeypatch.setattr(runners, "_anthropic_messages_call", fake_anthropic)
    started = time.perf_counter()
    res = asyncio.run(runners._run_mcp_session_async_impl(
        command="fake", args=[], env={}, system_prompt="s", user_prompt="u",
        max_turns=2, timeout_s=20.0, host_usd_cap=1.0,
    ))
    elapsed = time.perf_counter() - started
    assert res["status"] == "completed"
    assert max_active == 2
    assert elapsed < 0.055
    assert timeout_types == [float, float]
    assert any(call.get("parallel_batch_size") == 2 for call in res["tool_calls"])


def test_direct_stdio_initialization_timeout_has_zero_dispatches(monkeypatch: pytest.MonkeyPatch):
    class HangingInitializeSession:
        def __init__(self, read, write):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def initialize(self):
            await asyncio.sleep(1.0)

        async def list_tools(self):
            raise AssertionError("initialization must complete first")

        async def call_tool(self, *args, **kwargs):
            raise AssertionError("tool dispatched before initialization")

    _install_fake_mcp(monkeypatch, HangingInitializeSession)
    res = asyncio.run(runners._run_compass_solve_direct_async(
        command="fake", args=[], env={}, solve_input={"goal": "read"}, timeout_s=0.05,
    ))
    assert res["status"] == "timeout"
    assert res["tool_calls"] == []
    assert res["tool_dispatch_possible"] is False


def test_direct_stdio_explicit_null_trusted_terminal_is_not_completion(monkeypatch: pytest.MonkeyPatch):
    payload = {"terminal": True, "status": "completed", "trusted": {"terminal": None, "status": "completed"}}

    class NullTerminalSession:
        def __init__(self, read, write):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def initialize(self):
            return None

        async def list_tools(self):
            return SimpleNamespace(tools=[SimpleNamespace(name="compass_solve_goal")])

        async def call_tool(self, *args, **kwargs):
            return SimpleNamespace(
                content=[SimpleNamespace(text=json.dumps(payload))],
                structured_content=copy.deepcopy(payload),
                is_error=False,
            )

    _install_fake_mcp(monkeypatch, NullTerminalSession)
    res = asyncio.run(runners._run_compass_solve_direct_async(
        command="fake", args=[], env={}, solve_input={"goal": "read"}, timeout_s=1.0,
    ))
    assert res["status"] == "incomplete"
    assert res["terminal_tool"] is None
