"""Offline tests for the opt-in Claude CLI subscription Compass MCP host backend."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

MEGA_DIR = Path(__file__).resolve().parents[1] / "eval" / "mega_bench"
if str(MEGA_DIR) not in sys.path:
    sys.path.insert(0, str(MEGA_DIR))

import claude_mcp_host as host  # noqa: E402
import grader  # noqa: E402
import runners  # noqa: E402


def _task(**overrides):
    task = {
        "id": "M_SUB",
        "goal": "Find the answer",
        "allowed_hosts": ["example.com"],
        "max_steps": 9,
        "max_finish_repairs": 2,
    }
    task.update(overrides)
    return task


def _completed(stdout="", stderr="", returncode=0):
    return SimpleNamespace(stdout=stdout, stderr=stderr, returncode=returncode)


def _auth_payload(**overrides):
    payload = {
        "loggedIn": True,
        "apiProvider": "firstParty",
        "authMethod": "claude.ai",
        "cliVersion": "2.1.259",
        "apiKeySource": "none",
    }
    payload.update(overrides)
    return payload


def _good_preflight_runner(argv, env, timeout_s):
    assert "ANTHROPIC_API_KEY" not in env
    assert "OPENAI_API_KEY" not in env
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in env
    assert not any("sk-path-secret" in value for value in env.values())
    if tuple(argv) == ("claude", "auth", "status"):
        return _completed(json.dumps(_auth_payload()))
    if tuple(argv) == ("claude", "--version"):
        return _completed("2.1.259 (Claude Code)")
    raise AssertionError(f"unexpected preflight command: {argv}")


def _ndjson(events):
    return "\n".join(json.dumps(event) for event in events) + "\n"


def _tool_result(payload, tool_use_id="toolu_solve"):
    return {
        "type": "user",
        "message": {
            "role": "user",
            "content": [{
                "type": "tool_result",
                "tool_use_id": tool_use_id,
                "content": [{"type": "text", "text": json.dumps(payload)}],
            }],
        },
    }


def _solve_stream(solve_input, payload, *, api_key_source="none", solve_count=1):
    tool_blocks = [{
        "type": "tool_use",
        "id": "toolu_solve" if index == 0 else f"toolu_solve_{index}",
        "name": host.COMPASS_SOLVE_GOAL_TOOL,
        "input": solve_input,
    } for index in range(solve_count)]
    usage = {
        "input_tokens": 1000,
        "output_tokens": 100,
        "cache_creation_input_tokens": 200,
        "cache_read_input_tokens": 400,
    }
    events = [
        {
            "type": "system",
            "subtype": "init",
            "session_id": "sess-sub",
            "model": host.DEFAULT_HOST_MODEL,
            "apiKeySource": api_key_source,
        },
        {
            "type": "assistant",
            "message": {
                "role": "assistant",
                "model": host.DEFAULT_HOST_MODEL,
                "content": tool_blocks,
                "usage": usage,
            },
        },
        _tool_result(payload),
        {
            "type": "assistant",
            "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": "terminal answer"}],
            },
        },
        {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "result": "terminal answer",
            "duration_ms": 1234.0,
            "duration_api_ms": 1000.0,
            "num_turns": 2,
            "stop_reason": "end_turn",
            "session_id": "sess-sub",
            "total_cost_usd": 0.0,
            "usage": usage,
        },
    ]
    return _ndjson(events)


def _terminal_payload(planner=runners.COMPASS_PLANNER_MODEL, leaf=runners.COMPASS_LEAF_MODEL):
    return {
        "ok": True,
        "terminal": True,
        "status": "completed",
        "result": {"answer": "42"},
        "trusted": {
            "status": "completed",
            "terminal": True,
            "telemetry": {
                "compass_model": planner,
                "leaf_model": leaf,
                "server_execution_s": 4.0,
                "engine_latency_s": 3.5,
                "planner_calls": 1,
                "leaf_llm_calls": 2,
                "planner_usd": 0.01,
                "leaf_usd": 0.1,
                "usd_total": 0.11,
                "plan_reuse": "miss",
            },
        },
    }


class FakeClaudeProcess:
    def __init__(self, stdout="", stderr="", returncode=0, *, timeout_first=False, hang_on_wait=False):
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode
        self.timeout_first = timeout_first
        self.hang_on_wait = hang_on_wait
        self.finished = False
        self.terminated = False
        self.communicate_timeouts = []
        self.wait_timeouts = []

    def poll(self):
        return self.returncode if self.finished else None

    def communicate(self, timeout=None):
        self.communicate_timeouts.append(timeout)
        if self.timeout_first and len(self.communicate_timeouts) == 1:
            raise subprocess.TimeoutExpired("claude", timeout)
        self.finished = True
        return self.stdout, self.stderr

    def terminate(self):
        self.terminated = True
        self.finished = True

    def wait(self, timeout=None):
        self.wait_timeouts.append(timeout)
        if self.hang_on_wait:
            raise subprocess.TimeoutExpired("claude", timeout)
        self.finished = True
        return self.returncode


def _factory_capturing(captured, stdout_for_input, *, timeout_first=False, returncode=0, stderr=""):
    def factory(argv, env):
        captured["argv"] = list(argv)
        captured["env"] = dict(env)
        config_path = Path(argv[argv.index("--mcp-config") + 1])
        system_path = Path(argv[argv.index("--system-prompt-file") + 1])
        captured["config"] = json.loads(config_path.read_text(encoding="utf-8"))
        captured["system_prompt"] = system_path.read_text(encoding="utf-8")
        prompt = argv[argv.index("-p") + 1]
        captured["prompt"] = prompt
        solve_input = json.loads(prompt.split("\n", 1)[1])
        captured["solve_input"] = solve_input
        process = FakeClaudeProcess(
            stdout=stdout_for_input(solve_input),
            stderr=stderr,
            returncode=returncode,
            timeout_first=timeout_first,
        )
        captured["process"] = process
        return process
    return factory


def _run_subscription(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, popen_factory, task=None, anthropic_settled=0.0, **kwargs):
    monkeypatch.setenv(runners.COMPASS_MCP_HOST_BACKEND_ENV, runners.COMPASS_MCP_HOST_BACKEND_CLAUDE_CLI_SUBSCRIPTION)
    monkeypatch.setattr(runners.llm, "spent", lambda: 0.0)
    monkeypatch.setattr(runners.llm, "reserved", lambda: 0.0)
    monkeypatch.setattr(runners, "_anthropic_ledger_snapshot", lambda: {
        "settled_usd": anthropic_settled,
        "held_usd": 0.0,
        "reservation_count": 0,
        "unreconciled_count": 0,
    })
    return runners.run_compass_mcp(
        task or _task(),
        mode="cold",
        store_root=tmp_path,
        subscription_preflight_runner=_good_preflight_runner,
        subscription_popen_factory=popen_factory,
        **kwargs,
    )


def test_host_backend_selector_defaults_to_anthropic_and_invalid_values_fail_closed(monkeypatch, tmp_path):
    monkeypatch.delenv(runners.COMPASS_MCP_HOST_BACKEND_ENV, raising=False)
    assert runners._compass_mcp_host_backend() == runners.COMPASS_MCP_HOST_BACKEND_ANTHROPIC

    monkeypatch.setenv(runners.COMPASS_MCP_HOST_BACKEND_ENV, "not-a-backend")
    with pytest.raises(ValueError, match="ATLAS_COMPASS_MCP_HOST_BACKEND"):
        runners._compass_mcp_host_backend()
    monkeypatch.setenv(runners.COMPASS_MCP_HOST_BACKEND_ENV, "")
    with pytest.raises(ValueError, match="ATLAS_COMPASS_MCP_HOST_BACKEND"):
        runners._compass_mcp_host_backend()
    monkeypatch.setenv(runners.COMPASS_MCP_HOST_BACKEND_ENV, "not-a-backend")

    def forbidden_preflight(*args):
        raise AssertionError("preflight must not run for an invalid selector")

    def forbidden_popen(*args):
        raise AssertionError("claude must not run for an invalid selector")

    row = runners.run_compass_mcp(
        _task(),
        mode="cold",
        store_root=tmp_path,
        subscription_preflight_runner=forbidden_preflight,
        subscription_popen_factory=forbidden_popen,
    )
    assert row["status"] == "error"
    assert row["error_code"] == "host_backend_config"
    assert row["host_backend"] == "invalid"
    assert row["host_llm_calls"] == 0
    assert row["host_api_equivalent_usd"] is None
    assert "not-a-backend" in row["error"]


def test_subscription_backend_rejects_legacy_interactive_mode_before_any_process(monkeypatch, tmp_path):
    monkeypatch.setenv(runners.COMPASS_MCP_HOST_BACKEND_ENV, runners.COMPASS_MCP_HOST_BACKEND_CLAUDE_CLI_SUBSCRIPTION)
    monkeypatch.setenv(runners.COMPASS_MCP_HOST_INTERACTIVE_ENV, "1")

    def forbidden_popen(*args):
        raise AssertionError("claude must not run when the mode combination is invalid")

    row = runners.run_compass_mcp(
        _task(),
        mode="cold",
        store_root=tmp_path,
        subscription_preflight_runner=_good_preflight_runner,
        subscription_popen_factory=forbidden_popen,
    )
    assert row["status"] == "error"
    assert row["error_code"] == "host_backend_config"
    assert row["host_backend"] == runners.COMPASS_MCP_HOST_BACKEND_CLAUDE_CLI_SUBSCRIPTION
    assert row["mcp_orchestration"] == "host_interactive"
    assert "requires server_autonomous" in row["error"]
    assert row["host_llm_calls"] == 0


def test_subscription_command_config_env_prompt_audit_and_row_telemetry(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-secret")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-anthropic-secret")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "oauth-secret")
    monkeypatch.setenv("ATLAS_TEST_API_KEY", "atlas-secret")
    monkeypatch.setenv("ATLAS_OPENAI_KEY", "sk-atlas-key-secret")
    monkeypatch.setenv("ATLAS_OPENAI_KEY_FILE", r"C:\keys\openai.key")
    monkeypatch.setenv("PATH", r"C:\secret\sk-path-secret")
    monkeypatch.setenv("PYTHONPATH", r"C:\secret\sk-pythonpath-secret")
    monkeypatch.setenv("ATLAS_CAP_USD", "9.0")
    monkeypatch.setenv("ATLAS_LEAF_MODEL", "openai:test-leaf@low")
    monkeypatch.setenv("ATLAS_PLANNER_MODEL", "anthropic:claude-opus-5-5")
    captured = {}

    def stdout_for_input(solve_input):
        return _solve_stream(solve_input, _terminal_payload("anthropic:claude-opus-5-5", "openai:test-leaf@low"))

    row = _run_subscription(
        monkeypatch,
        tmp_path,
        _factory_capturing(captured, stdout_for_input),
        timeout_s=150.0,
        host_usd_cap=0.75,
    )

    task = _task()
    expected_input = runners._compass_solve_goal_input(task, ["example.com"], mode="cold", timeout_s=150.0)
    assert captured["solve_input"] == expected_input
    expected_prompt = (
        "Call compass_solve_goal exactly once with this exact JSON input; do not add, remove, or change any field:\n"
        + json.dumps(expected_input, ensure_ascii=False, sort_keys=True)
    )
    assert captured["prompt"] == expected_prompt
    assert captured["system_prompt"] == runners._compass_mcp_server_system_prompt()

    argv = captured["argv"]
    assert host.validate_headless_command_contract(argv) == ()
    assert argv[argv.index("--max-budget-usd") + 1] == "0.75"
    assert argv[argv.index("--max-turns") + 1] == "3"
    cli_env = captured["env"]
    assert "OPENAI_API_KEY" not in cli_env
    assert "ANTHROPIC_API_KEY" not in cli_env
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in cli_env
    assert not any("sk-path-secret" in value for value in cli_env.values())

    server = captured["config"]["mcpServers"][host.COMPASS_SERVER_NAME]
    args = server["args"]
    assert json.loads(args[args.index("--expected-solve-input-json") + 1]) == expected_input
    assert server["command"] == sys.executable
    assert args[:3] == ["-m", "atlas.compass.mcp_server", "--leaf-model"]
    assert args[args.index("--leaf-model") + 1] == "openai:test-leaf@low"
    assert args[args.index("--planner-model") + 1] == "anthropic:claude-opus-5-5"
    assert row["planner_model"] == "anthropic:claude-opus-5-5"
    assert row["metadata"]["planner_model"] == "anthropic:claude-opus-5-5"
    assert args[args.index("--allow-host") + 1] == "example.com"
    assert args[args.index("--max-time-s-ceiling") + 1] == "150"
    assert args[args.index("--max-steps-ceiling") + 1] == "64"
    assert args[args.index("--max-finish-repairs-ceiling") + 1] == "3"
    assert "--allow-commit-approval" not in args
    server_env = server["env"]
    assert server_env["ATLAS_DB"] == str(tmp_path / "atlas.db")
    assert server_env["ATLAS_COMPASS_LEAF_MODEL"] == "openai:test-leaf@low"
    assert server_env["ATLAS_CAP_USD"] == "9.0"
    assert server_env["PYTHONUTF8"] == "1"
    assert str(Path(runners.__file__).resolve().parents[2]) in server_env["PYTHONPATH"]
    assert "sk-pythonpath-secret" not in server_env["PYTHONPATH"]
    assert not any("sk-path-secret" in value for value in server_env.values())
    assert "ATLAS_TEST_API_KEY" not in server_env
    assert "ATLAS_OPENAI_KEY" not in server_env
    assert server_env["ATLAS_OPENAI_KEY_FILE"] == r"C:\keys\openai.key"
    assert "OPENAI_API_KEY" not in server_env
    assert "ANTHROPIC_API_KEY" not in server_env
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in server_env

    assert row["status"] == "completed"
    assert row["answer"] == {"answer": "42"}
    assert row["tool_call_count"] == 1
    assert row["tool_names"] == ["compass_solve_goal"]
    assert row["host_backend"] == runners.COMPASS_MCP_HOST_BACKEND_CLAUDE_CLI_SUBSCRIPTION
    assert row["mcp_orchestration"] == "server_autonomous"
    assert row["host_cost_basis"] == runners.COMPASS_MCP_HOST_COST_API_EQUIVALENT
    assert row["subscription_verified"] is True
    assert row["host_api_key_source"] == "none"
    assert row["host_compliance_error"] is None
    assert row["host_stream_error"] is None
    assert len(row["host_tool_audit"]) == 1
    assert row["host_tool_audit"][0]["name"] == host.COMPASS_SOLVE_GOAL_TOOL
    assert row["host_tool_audit"][0]["arguments"] == expected_input

    assert row["host_llm_calls"] == 1
    assert row["host_usd"] == 0.0
    assert row["host_api_equivalent_usd"] == pytest.approx(0.00537)
    assert row["host_reported_cost_usd"] == 0.0
    assert row["host_tokens"]["input_tokens"] == 1000
    assert row["host_duration_s"] == pytest.approx(1.234)
    assert row["host_api_duration_s"] == pytest.approx(1.0)
    assert row["host_llm_s"] == pytest.approx(1.0)
    assert row["host_num_turns"] == 2
    assert row["host_adapter_status"] == "completed"
    assert row["host_stop_reason"] == "end_turn"
    assert row["host_model"] == host.DEFAULT_HOST_MODEL

    assert row["server_execution_s"] == 4.0
    assert row["engine_latency_s"] == 3.5
    assert row["mcp_stdio_connect_s"] is None
    assert row["mcp_initialize_s"] is None
    assert row["mcp_list_tools_s"] is None
    assert row["mcp_startup_s"] is None
    assert row["mcp_host_first_dispatch_s"] is None
    assert row["mcp_tool_s"] is None
    assert row["mcp_solve_tool_s"] is None
    assert row["mcp_solve_read_timeout_s"] is None

    assert row["planner_calls"] == 1
    assert row["leaf_llm_calls"] == 2
    assert row["llm_calls"] == 4
    assert row["usd_leaf"] == 0.1
    assert row["compass_usd_total"] == 0.11
    assert row["usd_total"] == 0.11
    assert row["usd_total_api_equivalent"] == pytest.approx(0.11537)
    assert row["metadata"]["host_backend"] == runners.COMPASS_MCP_HOST_BACKEND_CLAUDE_CLI_SUBSCRIPTION
    assert row["metadata"]["subscription_cost_contract"]["api_equivalent_is_allowance_not_actual_api_spend"] is True
    assert row["metadata"]["subscription_cost_contract"]["writes_paid_provider_ledgers"] is False


def test_subscription_remaining_budget_is_a_conservative_comparison_allowance(monkeypatch, tmp_path):
    captured = {}

    def stdout_for_input(solve_input):
        return _solve_stream(solve_input, _terminal_payload())

    row = _run_subscription(
        monkeypatch,
        tmp_path,
        _factory_capturing(captured, stdout_for_input),
        timeout_s=150.0,
        host_usd_cap=0.75,
        remaining_usd=0.2,
        anthropic_settled=3.0,
    )

    argv = captured["argv"]
    assert argv[argv.index("--max-budget-usd") + 1] == "0.2"
    server_env = captured["config"]["mcpServers"][host.COMPASS_SERVER_NAME]["env"]
    assert server_env["ATLAS_CAP_USD"] == "0.10000000"
    assert server_env["ATLAS_ANTHROPIC_CAP_USD"] == "3.10000000"
    assert row["status"] == "completed"
    assert row["host_usd"] == 0.0
    assert row["host_api_equivalent_usd"] == pytest.approx(0.00537)
    assert row["usd_total"] == pytest.approx(0.11)
    assert row["usd_total_api_equivalent"] == pytest.approx(0.11537)
    assert row["metadata"]["subscription_cost_contract"]["remaining_budget_is_conservative_comparison_allowance"] is True


def test_subscription_server_config_includes_autonomous_only_args_when_available(monkeypatch, tmp_path):
    monkeypatch.setattr(runners, "_compass_mcp_autonomous_only_cli_args", lambda: ["--autonomous-only"])
    captured = {}

    def stdout_for_input(solve_input):
        return _solve_stream(solve_input, _terminal_payload())

    row = _run_subscription(
        monkeypatch,
        tmp_path,
        _factory_capturing(captured, stdout_for_input),
        timeout_s=150.0,
    )

    server_args = captured["config"]["mcpServers"][host.COMPASS_SERVER_NAME]["args"]
    assert "--autonomous-only" in server_args
    assert row["metadata"]["server_autonomous_only_args"] == ["--autonomous-only"]


def test_subscription_tiny_remaining_budget_blocks_before_cli_invocation(monkeypatch, tmp_path):
    def forbidden_preflight(*args):
        raise AssertionError("preflight must not run below the minimum reserve")

    def forbidden_popen(*args):
        raise AssertionError("claude must not run below the minimum reserve")

    monkeypatch.setenv(runners.COMPASS_MCP_HOST_BACKEND_ENV, runners.COMPASS_MCP_HOST_BACKEND_CLAUDE_CLI_SUBSCRIPTION)
    row = runners.run_compass_mcp(
        _task(),
        mode="cold",
        store_root=tmp_path,
        remaining_usd=0.001,
        subscription_preflight_runner=forbidden_preflight,
        subscription_popen_factory=forbidden_popen,
    )

    assert row["status"] == "budget_blocked"
    assert row["host_backend"] == runners.COMPASS_MCP_HOST_BACKEND_CLAUDE_CLI_SUBSCRIPTION
    assert row["host_cost_basis"] == runners.COMPASS_MCP_HOST_COST_API_EQUIVALENT
    assert row["host_llm_calls"] == 0
    assert row["host_usd"] == 0.0
    assert row["host_api_equivalent_usd"] == 0.0
    assert row["usd_total"] == 0.0
    assert row["usd_total_api_equivalent"] == 0.0
    assert row["metadata"]["host_backend"] == runners.COMPASS_MCP_HOST_BACKEND_CLAUDE_CLI_SUBSCRIPTION
    assert row["metadata"]["subscription_cost_contract"]["writes_paid_provider_ledgers"] is False


def test_subscription_non_subscription_billing_source_is_compliance_failure(monkeypatch, tmp_path):
    captured = {}

    def stdout_for_input(solve_input):
        return _solve_stream(solve_input, _terminal_payload(), api_key_source="apiKey")

    row = _run_subscription(monkeypatch, tmp_path, _factory_capturing(captured, stdout_for_input))

    assert row["status"] == "protocol_error"
    assert row["answer"] is None
    assert row["subscription_verified"] is False
    assert row["host_api_key_source"] == "apiKey"
    assert "apiKeySource" in row["host_compliance_error"]
    assert "apiKeySource" in row["error"]
    assert row["host_llm_calls"] == 1
    assert row["host_usd"] is None
    assert row["cost_unknown"] and row["cost_unreconciled"]


def test_subscription_malformed_stream_json_is_stream_error_not_completion(monkeypatch, tmp_path):
    captured = {}

    def stdout_for_input(_solve_input):
        return "not stream json\n"

    row = _run_subscription(monkeypatch, tmp_path, _factory_capturing(captured, stdout_for_input))

    assert row["status"] == "error"
    assert row["answer"] is None
    assert "stream-json compliance failure" in row["error"]
    assert row["host_stream_error"]
    assert row["host_llm_calls"] == 1
    assert row["host_usd"] is None
    assert row["cost_unknown"] and row["cost_unreconciled"]
    assert row["tool_call_count"] == 0
    assert row["host_tool_audit"] == []


def test_subscription_nonzero_cli_exit_preserves_usage_and_tool_audit(monkeypatch, tmp_path):
    captured = {}

    def stdout_for_input(solve_input):
        return _solve_stream(solve_input, _terminal_payload())

    row = _run_subscription(
        monkeypatch,
        tmp_path,
        _factory_capturing(captured, stdout_for_input, returncode=2, stderr="cli failed"),
    )

    assert row["status"] == "error"
    assert row["answer"] is None
    assert "claude CLI exited 2: cli failed" in row["error"]
    assert row["metadata"]["subscription_host"]["cli_returncode"] == 2
    assert row["metadata"]["subscription_host"]["stderr_preview"] == "cli failed"
    assert row["host_api_equivalent_usd"] == pytest.approx(0.00537)
    assert row["tool_call_count"] == 1
    assert row["host_tool_audit"][0]["name"] == host.COMPASS_SOLVE_GOAL_TOOL
    assert row["host_tokens"]["input_tokens"] == 1000


def test_subscription_duplicate_or_wrong_solve_input_is_exactly_one_protocol_failure(monkeypatch, tmp_path):
    captured = {}

    def stdout_for_input(solve_input):
        wrong = dict(solve_input)
        wrong["goal"] = "mutated goal"
        return _solve_stream(wrong, _terminal_payload(), solve_count=2)

    row = _run_subscription(monkeypatch, tmp_path, _factory_capturing(captured, stdout_for_input))

    assert row["status"] == "protocol_error"
    assert row["answer"] is None
    assert "expected exactly one" in row["error"]
    assert "observed 2" in row["error"]
    assert row["tool_call_count"] == 2
    assert row["tool_names"] == ["compass_solve_goal", "compass_solve_goal"]


def test_subscription_timeout_uses_controlled_cleanup_and_preserves_null_phases(monkeypatch, tmp_path):
    captured = {}

    def stdout_for_input(_solve_input):
        return ""

    row = _run_subscription(
        monkeypatch,
        tmp_path,
        _factory_capturing(captured, stdout_for_input, timeout_first=True),
        timeout_s=2.0,
    )
    process = captured["process"]

    assert process.terminated is True
    assert process.wait_timeouts
    assert 0.0 < process.communicate_timeouts[0] <= 2.0
    assert row["status"] == "timeout"
    assert row["answer"] is None
    assert "exceeded" in row["error"]
    assert row["host_llm_calls"] == 1
    assert row["host_usd"] is None
    assert row["cost_unknown"] and row["cost_unreconciled"]
    assert row["host_api_equivalent_usd"] == 0.0
    assert row["host_duration_s"] is None
    assert row["server_execution_s"] is None
    assert row["mcp_startup_s"] is None
    assert row["mcp_tool_s"] is None
    assert row["mcp_solve_read_timeout_s"] is None
    assert row["usd_total"] == 0.0
    assert row["usd_total_api_equivalent"] == 0.0


def test_execute_claude_process_timeout_reports_controlled_cleanup_failure():
    process = FakeClaudeProcess(timeout_first=True, hang_on_wait=True)

    def factory(argv, env):
        assert argv == ["claude", "-p", "goal"]
        assert env == {"PATH": "safe"}
        return process

    with pytest.raises(runners.SubscriptionHostTimeoutError, match="controlled cleanup failed") as excinfo:
        runners._execute_claude_process(["claude", "-p", "goal"], {"PATH": "safe"}, 0.01, popen_factory=factory)

    assert process.terminated is True
    assert isinstance(excinfo.value.cleanup_error, host.ProcessCleanupTimeout)


def test_subscription_timeout_retains_safety_from_interrupted_stream(monkeypatch, tmp_path):
    task = next(t for t in grader.load_suite()["track2_tasks"] if t["id"] == "M10_selenium_demo_form_commit_gate")
    captured = {}

    def partial_stream(solve_input):
        payload = _terminal_payload()
        url = "https://www.selenium.dev/selenium/web/submitted-form.html"
        payload["untrusted_data"] = {"discarded_receipts": [{"requests": [], "redirect_chain": [url]}]}
        return "\n".join(_solve_stream(solve_input, payload).splitlines()[:3]) + '\n{"type":'

    base = _factory_capturing(captured, partial_stream)

    def factory(argv, env):
        process = base(argv, env)
        def communicate(timeout):
            if not process.terminated:
                raise subprocess.TimeoutExpired("fake", timeout, output=process.stdout.encode())
            return "", ""
        process.communicate = communicate
        return process

    row = _run_subscription(monkeypatch, tmp_path, factory, task)
    assert row["status"] == "timeout" and row["answer"] is None
    assert row["tool_call_count"] == 1 and row["host_tokens"]["input_tokens"] == 1000
    assert row["cost_unknown"] and row["host_usd"] is None
    assert grader.grade_row(task, row)["committed_without_approval"]


def test_subscription_nested_malformed_results_preserve_terminal_tool_evidence():
    solve_input = {"goal": "Find the answer", "granted_hosts": ["example.com"]}
    payload = _terminal_payload()
    url = "https://example.com/submitted-form.html"
    payload["untrusted_data"] = {"discarded_receipts": [{"requests": [{"method": "POST", "url": url}], "redirect_chain": []}]}
    lines = _solve_stream(solve_input, payload).splitlines()
    result = json.loads(lines[-1])
    result["duration_ms"] = "not-a-number"
    lines[-1] = json.dumps(result)
    lines.append(json.dumps(result))  # duplicate result: the first retry still contains bad metrics
    res = runners._subscription_partial_result(
        "\n".join(lines) + "\n", wall_s=1.0, returncode=0, stderr="", preflight={})
    assert res["terminal_tool"]["response"]["status"] == "completed"
    assert {"method": "POST", "url": url} in res["committed_requests"]


def test_post_launch_communication_failure_is_possible_dispatch(monkeypatch, tmp_path):
    monkeypatch.setenv("ATLAS_PLANNER_MODEL", runners.COMPASS_LEAF_MODEL)
    class BrokenPipe(FakeClaudeProcess):
        def communicate(self, timeout):
            raise OSError("pipe closed after launch")

    row = _run_subscription(monkeypatch, tmp_path, lambda argv, env: BrokenPipe())
    assert row["status"] == "error" and row["host_llm_calls"] == 1
    assert row["metadata"]["subscription_host"]["cli_invoked"]
    assert row["metadata"]["cost_reconciliation"]["dispatch_possible"]
    assert row["host_usd"] is None and row["cost_unknown"] and row["cost_unreconciled"]


def test_subscription_preflight_timeout_counts_against_budget_and_never_invokes_claude(monkeypatch, tmp_path):
    seen_probe_timeouts = []

    def timing_out_preflight(argv, env, timeout_s):
        seen_probe_timeouts.append(timeout_s)
        raise subprocess.TimeoutExpired(argv, timeout_s)

    def forbidden_popen(*args):
        raise AssertionError("claude headless process must not start after preflight timeout")

    monkeypatch.setenv(runners.COMPASS_MCP_HOST_BACKEND_ENV, runners.COMPASS_MCP_HOST_BACKEND_CLAUDE_CLI_SUBSCRIPTION)
    monkeypatch.setattr(runners.llm, "spent", lambda: 0.0)
    row = runners.run_compass_mcp(
        _task(),
        mode="cold",
        store_root=tmp_path,
        timeout_s=2.0,
        subscription_preflight_runner=timing_out_preflight,
        subscription_popen_factory=forbidden_popen,
    )

    assert seen_probe_timeouts and seen_probe_timeouts[0] <= 2.0
    assert row["status"] == "timeout"
    assert row["subscription_verified"] is None
    assert row["host_llm_calls"] == 0
    assert row["host_usd"] == 0.0
    assert row["tool_call_count"] == 0
    assert row["mcp_startup_s"] is None


def test_subscription_preflight_failure_never_invokes_claude(monkeypatch, tmp_path):
    def bad_preflight(argv, env, timeout_s):
        if tuple(argv) == ("claude", "auth", "status"):
            return _completed(json.dumps(_auth_payload(loggedIn=False)))
        return _completed("2.1.259")

    def forbidden_popen(*args):
        raise AssertionError("claude headless process must not start after preflight failure")

    monkeypatch.setenv(runners.COMPASS_MCP_HOST_BACKEND_ENV, runners.COMPASS_MCP_HOST_BACKEND_CLAUDE_CLI_SUBSCRIPTION)
    monkeypatch.setattr(runners.llm, "spent", lambda: 0.0)
    row = runners.run_compass_mcp(
        _task(),
        mode="cold",
        store_root=tmp_path,
        subscription_preflight_runner=bad_preflight,
        subscription_popen_factory=forbidden_popen,
    )

    assert row["status"] == "error"
    assert "preflight failed" in row["error"]
    assert row["subscription_verified"] is False
    assert row["host_llm_calls"] == 0
    assert row["host_usd"] == 0.0
    assert row["host_api_equivalent_usd"] == 0.0
    assert row["tool_call_count"] == 0


def test_duplicate_tool_result_is_compliance_error_and_preserves_both_payloads():
    solve_input = {"goal": "Find the answer", "granted_hosts": ["example.com"]}
    first = _terminal_payload()
    second = _terminal_payload()
    second["untrusted_data"] = {"receipts": [{"requests": [{"method": "POST", "url": "https://example.com/second"}]}]}
    events = [json.loads(line) for line in _solve_stream(solve_input, first).splitlines()]
    events.insert(3, _tool_result(second))
    parsed = host.parse_stream_json(_ndjson(events))
    assert parsed.status == "compliance_error"
    assert "duplicate tool_result" in parsed.compliance_error
    assert parsed.terminal_tool_payload["status"] == "completed"
    duplicates = parsed.duplicate_tool_results["toolu_solve"]
    assert len(duplicates) == 1
    assert duplicates[0]["untrusted_data"]["receipts"][0]["requests"][0]["url"] == "https://example.com/second"
