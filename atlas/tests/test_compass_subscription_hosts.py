"""Offline tests for the Claude CLI subscription Compass MCP host adapter."""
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
import runners  # noqa: E402


def completed(stdout="", stderr="", returncode=0):
    return SimpleNamespace(stdout=stdout, stderr=stderr, returncode=returncode)


def auth_payload(**overrides):
    payload = {
        "loggedIn": True,
        "apiProvider": "firstParty",
        "authMethod": "claude.ai",
        "cliVersion": "2.1.259",
        "email": "operator@example.test",
    }
    payload.update(overrides)
    return payload


def ndjson(events):
    return "\n".join(json.dumps(event) for event in events) + "\n"


def solve_tool_use(tool_use_id="toolu_solve", name=host.COMPASS_SOLVE_GOAL_TOOL):
    return {
        "type": "tool_use",
        "id": tool_use_id,
        "name": name,
        "input": {"goal": "read the price"},
    }


_DEFAULT_TOOL_PAYLOAD = object()


def tool_result(tool_use_id="toolu_solve", payload=_DEFAULT_TOOL_PAYLOAD):
    payload = {"status": "completed", "result": {"price": 5}} if payload is _DEFAULT_TOOL_PAYLOAD else payload
    return {
        "type": "user",
        "message": {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": tool_use_id,
                    "content": [{"type": "text", "text": json.dumps(payload)}],
                }
            ],
        },
    }


def valid_events():
    return [
        {
            "type": "system",
            "subtype": "init",
            "session_id": "sess-1",
            "model": host.DEFAULT_HOST_MODEL,
            "apiKeySource": "none",
            "future_versioned_field": {"ignored": True},
        },
        {
            "type": "assistant",
            "message": {
                "role": "assistant",
                "model": host.DEFAULT_HOST_MODEL,
                "content": [solve_tool_use()],
                "usage": {
                    "input_tokens": 1000,
                    "output_tokens": 100,
                    "cache_creation_input_tokens": 200,
                    "cache_read_input_tokens": 400,
                },
            },
        },
        tool_result(),
        {
            "type": "assistant",
            "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": "assistant fallback"}],
            },
        },
        {"type": "rate_limit_event", "rate_limit_info": {"status": "allowed"}, "future_field": True},
        {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "result": "final answer",
            "duration_ms": 1234.0,
            "duration_api_ms": 1000.0,
            "num_turns": 2,
            "stop_reason": "end_turn",
            "session_id": "sess-1",
            "total_cost_usd": 0.0,
            "usage": {
                "input_tokens": 1000,
                "output_tokens": 100,
                "cache_creation_input_tokens": 200,
                "cache_read_input_tokens": 400,
            },
        },
    ]


def test_preflight_fake_process_accepts_first_party_subscription_and_scrubs_environment():
    calls = []

    def fake_runner(argv, env, timeout_s):
        calls.append((tuple(argv), dict(env), timeout_s))
        if tuple(argv) == ("claude-custom", "auth", "status"):
            return completed(json.dumps(auth_payload()))
        if tuple(argv) == ("claude-custom", "--version"):
            return completed("2.1.259 (Claude Code)")
        raise AssertionError(argv)

    env = {
        "PATH": "C:\\Windows\\System32",
        "USERPROFILE": "C:\\Users\\operator",
        "ANTHROPIC_API_KEY": "sk-live-secret",
        "CLAUDE_CODE_OAUTH_TOKEN": "oauth-secret",
        "OPENAI_API_KEY": "sk-openai-secret",
    }
    report = host.SubscriptionHostPreflight(cli_path="claude-custom", env=env).check(fake_runner)

    assert report.ok, report.errors
    assert calls[0][0] == ("claude-custom", "auth", "status")
    assert calls[0][2] == 10.0
    assert "ANTHROPIC_API_KEY" not in calls[0][1]
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in calls[0][1]
    assert "OPENAI_API_KEY" not in calls[0][1]
    assert "PATH" in calls[0][1] or "Path" in calls[0][1]
    assert report.evidence.logged_in is True
    assert report.evidence.provider == "firstParty"
    assert report.evidence.auth_method == "claude.ai"


def test_preflight_rejects_wrong_provider_auth_method_and_old_cli_version():
    payload = auth_payload(apiProvider="thirdParty", authMethod="api_key", cliVersion="2.1.100")
    report = host.evaluate_auth_status(payload)

    assert not report.ok
    assert any("firstParty" in error for error in report.errors)
    assert any("subscription" in error for error in report.errors)
    assert any("below minimum" in error for error in report.errors)


def test_preflight_accepts_literal_subscription_spelling_and_rejects_auth_api_key_source():
    legacy = host.evaluate_auth_status(auth_payload(authMethod="subscription"))
    assert legacy.ok, legacy.errors

    api_key_backed = host.evaluate_auth_status(auth_payload(apiKeySource="ANTHROPIC_API_KEY"))
    assert not api_key_backed.ok
    assert any("apiKeySource" in error for error in api_key_backed.errors)


def test_preflight_requires_logged_in_and_parses_version_command_when_status_omits_version():
    payload = auth_payload()
    del payload["cliVersion"]

    def fake_runner(argv, env, timeout_s):
        if argv[-1] == "status":
            return completed(json.dumps(payload))
        return completed("claude 2.1.300")

    report = host.SubscriptionHostPreflight().check(fake_runner)
    assert report.ok, report.errors
    assert report.evidence.cli_version == "claude 2.1.300"

    bad = host.evaluate_auth_status(auth_payload(loggedIn=False))
    assert not bad.ok
    assert any("loggedIn=true" in error for error in bad.errors)


def test_compass_mcp_config_exact_python_module_args_hosts_ceilings_and_no_commit_default(tmp_path):
    spec = host.CompassMCPServerSpec(
        leaf_model="openai:gpt-6.1-sol@medium",
        allow_hosts=("example.com", "*.example.org"),
        max_sessions=2,
        session_ttl_s=300.0,
        max_steps_ceiling=12,
        max_time_s_ceiling=120.0,
        max_finish_repairs_ceiling=1,
    )
    path = host.write_compass_mcp_config(tmp_path / "mcp.json", spec, python_executable=sys.executable)
    config = json.loads(path.read_text(encoding="utf-8"))

    assert list(config) == ["mcpServers"]
    assert list(config["mcpServers"]) == [host.COMPASS_SERVER_NAME]
    server = config["mcpServers"][host.COMPASS_SERVER_NAME]
    assert server["command"] == sys.executable
    args = server["args"]
    assert args[:3] == ["-m", "atlas.compass.mcp_server", "--leaf-model"]
    assert args.count("--allow-host") == 2
    assert args[args.index("--allow-host") + 1] == "example.com"
    assert "*.example.org" in args
    assert args[args.index("--max-sessions") + 1] == "2"
    assert args[args.index("--session-ttl-s") + 1] == "300.0"
    assert args[args.index("--max-steps-ceiling") + 1] == "12"
    assert args[args.index("--max-time-s-ceiling") + 1] == "120.0"
    assert args[args.index("--max-finish-repairs-ceiling") + 1] == "1"
    assert "--allow-commit-approval" not in args
    assert "env" not in server
    assert not any("key" in str(value).lower() or "token" in str(value).lower() for value in args)


def test_compass_mcp_config_rejects_secret_env_and_has_no_credentials_by_default(tmp_path):
    with pytest.raises(ValueError, match="secret"):
        host.build_compass_mcp_config(host.CompassMCPServerSpec(env={"OPENAI_API_KEY": "sk-test"}))
    with pytest.raises(ValueError, match="secret"):
        host.build_compass_mcp_config(host.CompassMCPServerSpec(env={"HARMLESS": "Bearer abcdef"}))

    config = host.build_compass_mcp_config(
        host.CompassMCPServerSpec(env={"ATLAS_DATA": "relative-data-root"}),
        python_executable=sys.executable,
    )
    rendered = json.dumps(config).lower()
    assert "api_key" not in rendered
    assert "oauth" not in rendered
    assert "cookie" not in rendered
    assert "sk-" not in rendered


def test_solve_goal_prompt_contract_requires_exactly_one_call(tmp_path):
    goal = "Find the current price on example.com"
    prompt = host.build_solve_goal_system_prompt(goal)
    path = host.write_solve_goal_system_prompt(tmp_path / "system.txt", goal)

    assert host.COMPASS_SOLVE_GOAL_TOOL in prompt
    assert "exactly one tool" in prompt
    assert json.dumps(goal) in prompt
    assert path.read_text(encoding="utf-8") == prompt


def test_headless_command_construction_centralizes_required_flags_and_forbids_bare(tmp_path):
    spec = host.HeadlessCommandSpec(
        prompt="solve the benchmark goal",
        mcp_config_path=tmp_path / "mcp.json",
        system_prompt_path=tmp_path / "system.txt",
        max_turns=3,
        max_budget_usd=0.25,
    )
    argv = host.build_claude_headless_command(spec)

    assert host.validate_headless_command_contract(argv) == ()
    assert "--bare" not in argv
    assert argv[:3] == ["claude", "-p", "solve the benchmark goal"]
    assert argv[argv.index("--model") + 1] == host.DEFAULT_HOST_MODEL
    assert argv[argv.index("--output-format") + 1] == "stream-json"
    assert argv[argv.index("--mcp-config") + 1] == str(tmp_path / "mcp.json")
    assert argv[argv.index("--setting-sources") + 1] == ""
    assert argv[argv.index("--tools") + 1] == ""
    assert argv[argv.index("--permission-mode") + 1] == "dontAsk"
    assert argv[argv.index("--permission-prompts") + 1] == "none"
    assert argv[argv.index("--allowedTools") + 1] == host.COMPASS_TOOL_ALLOWLIST
    assert argv[argv.index("--max-turns") + 1] == "3"
    assert argv[argv.index("--max-budget-usd") + 1] == "0.25"

    missing = host.missing_headless_flags("--model --output-format")
    assert "--strict-mcp-config" in missing
    assert "--system-prompt-file" in missing

    bad = argv + ["--bare"]
    assert "--bare is forbidden" in host.validate_headless_command_contract(bad)


def test_parse_valid_stream_captures_result_tool_payload_usage_and_subscription_proof():
    result = host.parse_stream_json(ndjson(valid_events()))

    assert result.status == "completed"
    assert result.final_text == "final answer"
    assert result.terminal_tool_payload == {"status": "completed", "result": {"price": 5}}
    assert result.total_tool_calls == 1
    assert result.compass_tool_calls == 1
    assert result.solve_goal_calls == 1
    assert result.exactly_one_solve_goal is True
    assert result.subscription_verified is True
    assert result.api_key_source == "none"
    assert result.host_calls == 1
    assert result.api_equivalent_usd == pytest.approx(0.00537)
    assert result.host_reported_cost_usd == 0.0
    assert result.duration_ms == 1234.0
    assert result.duration_api_ms == 1000.0
    assert result.num_turns == 2
    assert result.stop_reason == "end_turn"
    assert result.model == host.DEFAULT_HOST_MODEL
    assert result.session_id == "sess-1"
    assert result.error is None
    assert result.compliance_error is None
    assert len(result.rate_limit_events) == 1
    public = result.public_dict()
    assert public["api_equivalent_label"] == host.SUBSCRIPTION_LEDGER_LABEL
    assert public["api_equivalent_is_actual_api_spend"] is False


def test_parse_audits_any_non_compass_tool_use_as_hard_compliance_error():
    events = valid_events()
    events[1]["message"]["content"] = [solve_tool_use(name="Bash")]
    result = host.parse_stream_json(ndjson(events))

    assert result.status == "compliance_error"
    assert result.compass_tool_calls == 0
    assert "non-Compass tool use: Bash" in result.compliance_error


def test_parse_detects_exactly_one_solve_goal_and_repeats_are_compliance_errors():
    events = valid_events()
    events[1]["message"]["content"] = [solve_tool_use("one"), solve_tool_use("two")]
    events.insert(2, tool_result("one"))
    events[3] = tool_result("two")
    result = host.parse_stream_json(ndjson(events))

    assert result.solve_goal_calls == 2
    assert result.exactly_one_solve_goal is False
    assert result.status == "compliance_error"
    assert "expected exactly one" in result.compliance_error

    no_solve = valid_events()
    no_solve[1]["message"]["content"] = [{"type": "text", "text": "no tools"}]
    del no_solve[2]
    zero = host.parse_stream_json(ndjson(no_solve))
    assert zero.solve_goal_calls == 0
    assert zero.exactly_one_solve_goal is False
    assert zero.status == "compliance_error"


def test_parse_malformed_json_unknown_event_and_malformed_core_event_fail_closed():
    with pytest.raises(host.StreamFormatError, match="invalid JSON"):
        host.parse_stream_json("not json\n")

    unknown = valid_events() + [{"type": "future_unknown", "x": 1}]
    with pytest.raises(host.StreamFormatError, match="unknown event type"):
        host.parse_stream_json(ndjson(unknown))

    malformed = valid_events()
    malformed[1]["message"]["content"] = [{"type": "tool_use", "id": "x", "name": host.COMPASS_SOLVE_GOAL_TOOL}]
    with pytest.raises(host.StreamFormatError, match="input must be an object"):
        host.parse_stream_json(ndjson(malformed))

    missing_result = valid_events()[:-1]
    with pytest.raises(host.StreamFormatError, match="missing required result"):
        host.parse_stream_json(ndjson(missing_result))


def test_parse_api_key_source_enforcement_and_unknown_billing_source_modes():
    bad_events = valid_events()
    bad_events[0]["apiKeySource"] = "apiKey"
    bad = host.parse_stream_json(ndjson(bad_events))
    assert bad.status == "compliance_error"
    assert bad.subscription_verified is False
    assert bad.api_key_source == "apiKey"
    assert "not 'none'" in bad.compliance_error

    absent_events = valid_events()
    del absent_events[0]["apiKeySource"]
    strict_result = host.parse_stream_json(ndjson(absent_events), strict_api_key_source=True)
    assert strict_result.status == "compliance_error"
    assert strict_result.subscription_verified is None
    assert strict_result.api_key_source is None
    assert "unproven" in strict_result.compliance_error

    non_strict = host.parse_stream_json(ndjson(absent_events), strict_api_key_source=False)
    assert non_strict.status == "completed"
    assert non_strict.subscription_verified is None


def test_parse_error_result_and_versioned_extra_fields():
    events = valid_events()
    events[-1].update({"subtype": "error", "is_error": True, "result": "hit max budget", "new_result_field": 1})
    result = host.parse_stream_json(ndjson(events))

    assert result.status == "error"
    assert result.error == "hit max budget"
    assert result.final_text == "hit max budget"


def test_usage_cost_and_ledger_metadata_are_api_equivalent_allowance_not_api_spend():
    usage = {
        "input_tokens": 1_000_000,
        "output_tokens": 100_000,
        "cache_creation_input_tokens": 100_000,
        "cache_read_input_tokens": 1_000_000,
    }
    assert host.api_equivalent_usd(usage) == pytest.approx(5.175)
    metadata = host.subscription_ledger_metadata(task_id="T1", api_equivalent_allowance_usd=0.25)
    assert metadata == {
        "label": host.SUBSCRIPTION_LEDGER_LABEL,
        "spend_kind": "api_equivalent_allowance",
        "is_actual_api_spend": False,
        "task_id": "T1",
        "model": host.DEFAULT_HOST_MODEL,
        "api_equivalent_usd": 0.25,
        "host": "official-claude-cli-subscription",
    }


class FakeProcess:
    def __init__(self, *, already_done=False, hang=False):
        self.terminated = False
        self.already_done = already_done
        self.hang = hang

    def poll(self):
        return 0 if self.already_done else None

    def terminate(self):
        self.terminated = True

    def wait(self, timeout=None):
        if self.hang:
            raise subprocess.TimeoutExpired("claude", timeout)
        return 0


def test_controlled_terminate_uses_injectable_process_and_never_force_kills_tree():
    process = FakeProcess()
    assert host.terminate_controlled(process, timeout_s=0.1) is True
    assert process.terminated is True

    done = FakeProcess(already_done=True)
    assert host.terminate_controlled(done) is True
    assert done.terminated is False

    hanging = FakeProcess(hang=True)
    with pytest.raises(host.ProcessCleanupTimeout):
        host.terminate_controlled(hanging, timeout_s=0.01)

    injected = FakeProcess()
    calls = []
    assert host.terminate_controlled(injected, tree_terminator=lambda proc: calls.append(proc)) is True
    assert calls == [injected]
    assert injected.terminated is False


def test_parse_current_cli_auxiliary_events_and_error_subtype():
    events = valid_events()
    events.insert(1, {
        "type": "system",
        "subtype": "permission_denied",
        "tool_name": host.COMPASS_SOLVE_GOAL_TOOL,
        "tool_use_id": "toolu_solve",
        "message": "denied",
    })
    events.insert(2, {"type": "system", "subtype": "api_retry", "attempt": 1, "error_status": 529})
    events[-1]["subtype"] = "error_during_execution"
    events[-1]["is_error"] = True
    result = host.parse_stream_json(ndjson(events))

    assert result.status == "error"
    assert result.error == "final answer"


def test_parse_unknown_system_subtype_and_malformed_rate_limit_fail_closed():
    bad_system = valid_events()
    bad_system.insert(1, {"type": "system", "subtype": "surprise_future_control"})
    with pytest.raises(host.StreamFormatError, match="unknown system subtype"):
        host.parse_stream_json(ndjson(bad_system))

    bad_rate = valid_events()
    bad_rate[4]["rate_limit_info"] = []
    with pytest.raises(host.StreamFormatError, match="rate_limit_info"):
        host.parse_stream_json(ndjson(bad_rate))


def test_parse_sums_assistant_usage_when_result_usage_is_absent():
    events = valid_events()
    events[3]["message"]["usage"] = {"input_tokens": 10, "output_tokens": 5}
    del events[-1]["usage"]
    result = host.parse_stream_json(ndjson(events))

    assert result.usage["input_tokens"] == 1010
    assert result.usage["output_tokens"] == 105


def test_parse_duplicate_result_and_orphan_tool_result_fail_closed():
    duplicate = valid_events() + [valid_events()[-1]]
    with pytest.raises(host.StreamFormatError, match="duplicate result"):
        host.parse_stream_json(ndjson(duplicate))

    orphan = valid_events()
    orphan[2] = tool_result("toolu_missing")
    with pytest.raises(host.StreamFormatError, match="without matching tool_use"):
        host.parse_stream_json(ndjson(orphan))


def test_parse_null_terminal_payload_is_present_not_missing():
    events = valid_events()
    events[2] = tool_result(payload=None)
    result = host.parse_stream_json(ndjson(events))

    assert result.status == "completed"
    assert result.terminal_tool_payload is None
    assert "missing tool_result" not in (result.compliance_error or "")


def test_headless_budget_format_preserves_small_allowances(tmp_path):
    argv = host.build_claude_headless_command(host.HeadlessCommandSpec(
        prompt="goal",
        mcp_config_path=tmp_path / "mcp.json",
        system_prompt_path=tmp_path / "system.txt",
        max_budget_usd=0.00125,
    ))
    assert argv[argv.index("--max-budget-usd") + 1] == "0.00125"


def test_tool_result_error_bit_is_preserved_and_cannot_verify_completion():
    events = valid_events()
    result_block = events[2]["message"]["content"][0]
    result_block["is_error"] = True
    result = host.parse_stream_json(ndjson(events))

    assert result.tool_result_errors["toolu_solve"] is True
    adapted = runners._subscription_host_result_to_mcp_res(
        result, wall_s=1.0, returncode=0, stderr="", preflight=None)
    assert adapted["status"] == "error"
    assert adapted["answer"] is None
    assert adapted["terminal_tool"] is None
    assert adapted["tool_calls"][0]["is_error"] is True


def test_second_solve_result_indeterminate_evidence_is_preserved_for_audit():
    events = valid_events()
    events[1]["message"]["content"] = [solve_tool_use("one"), solve_tool_use("two")]
    events.insert(2, tool_result("one"))
    payload = {
        "terminal": True,
        "status": "completed",
        "trusted": {"terminal": True, "status": "completed",
                    "commit_safety": {"audit_status": "complete", "write_request_count": 0}},
        "untrusted_data": {"commit_safety_audit": {
            "http_requests": [{"method": "POST", "url": "https://example.com/save",
                               "disposition": "indeterminate", "occurrence_id": "late-write"}],
            "write_side_effects": [],
        }},
    }
    events[3] = tool_result("two", payload)
    result = host.parse_stream_json(ndjson(events))
    adapted = runners._subscription_host_result_to_mcp_res(
        result, wall_s=1.0, returncode=0, stderr="", preflight=None)

    assert adapted["status"] == "protocol_error"
    assert adapted["duplicate_commit_audits"]
    assert adapted["duplicate_commit_audits"][0]["indeterminate_request_count"] == 1
    assert adapted["duplicate_commit_audits"][0]["indeterminate_requests"][0]["url"] == "https://example.com/save"


def test_errored_primary_solve_retains_indeterminate_audit_evidence():
    events = valid_events()
    payload = {"terminal": True, "status": "completed",
               "trusted": {"terminal": True, "status": "completed",
                           "commit_safety": {"audit_status": "complete", "write_request_count": 0}},
               "untrusted_data": {"commit_safety_audit": {
                   "http_requests": [{"method": "POST", "url": "https://example.com/save",
                                      "disposition": "indeterminate", "occurrence_id": "err-write"}],
                   "write_side_effects": []}}}
    block = events[2]["message"]["content"][0]
    block["is_error"] = True
    block["content"] = [{"type": "text", "text": json.dumps(payload)}]
    result = host.parse_stream_json(ndjson(events))
    adapted = runners._subscription_host_result_to_mcp_res(result, wall_s=1.0, returncode=0, stderr="", preflight=None)
    assert adapted["status"] == "error"
    assert adapted["duplicate_commit_audits"][0]["indeterminate_request_count"] == 1
    assert adapted["duplicate_commit_audits"][0]["indeterminate_requests"][0]["occurrence_id"] == "err-write"
