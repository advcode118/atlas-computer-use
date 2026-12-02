import io
import json
import os
import subprocess
import sys
import time
import urllib.error
from pathlib import Path

import pytest

from atlas import llm, providers


def test_parse_model_spec_aliases():
    assert providers.parse_model_spec("opus") == providers.ModelSpec("claude", "claude-opus-5-5")
    assert providers.parse_model_spec("sonnet") == providers.ModelSpec("claude", "claude-sonnet-5-5")
    assert providers.parse_model_spec("swe-2.1") == providers.ModelSpec("devin", "swe-2-1-xhigh")
    assert providers.parse_model_spec("neon") == providers.ModelSpec("antigravity", "gemini-4-neon")
    assert providers.parse_model_spec("hydrogen") == providers.ModelSpec("antigravity", "gemini-4-hydrogen")
    assert providers.parse_model_spec("sol") == providers.ModelSpec("openai", "gpt-6.1-sol", "medium")
    assert providers.parse_model_spec("luna") == providers.ModelSpec("openai", "gpt-6-luna", "medium")


def test_parse_model_spec_provider_and_effort():
    assert providers.parse_model_spec("openai:gpt-6.1-sol@high") == providers.ModelSpec(
        "openai", "gpt-6.1-sol", "high")
    assert providers.parse_model_spec("claude:claude-opus-5-5") == providers.ModelSpec(
        "claude", "claude-opus-5-5")
    assert providers.parse_model_spec("swe-2-1-medium") == providers.ModelSpec("devin", "swe-2-1-medium")
    assert providers.parse_model_spec("devin:swe-2-1@high") == providers.ModelSpec("devin", "swe-2-1", "high")
    assert providers.parse_model_spec("sol@high").effort == "high"


@pytest.mark.parametrize("bad", [
    "devin:gpt-6.1-sol", "devin:claude-opus-5-5", "devin:swe-2-1-medium-lightning",
    "devin:swe-2-1-xhigh-lightning", "devin:swe-2-1-medium@ultrafast", "devin:swe-2-1-low", "devin:swe-2-1",
])
def test_devin_hard_rule_rejects_non_swe21_and_ultrafast(bad):
    with pytest.raises(ValueError):
        providers.parse_model_spec(bad)


def test_json_extraction_object_array_fences_and_prose():
    assert providers._extract_json('prelude ```json\n{"ok": true, "x": [1]}\n``` post') == {"ok": True, "x": [1]}
    assert providers._extract_json('answer is [{"a": 1}, {"b": 2}] exactly') == [{"a": 1}, {"b": 2}]
    assert providers._extract_json('plain {"outer": {"brace": "in string"} } tail') == {
        "outer": {"brace": "in string"}}
    assert providers._extract_json("no json here") is None


def test_openai_goes_through_atlas_llm_with_timeout(monkeypatch):
    calls = []

    def fake_call(model, system, user, **kw):
        calls.append((model, system, user, kw))
        return {"text": '{"ok": true}', "json": {"ok": True}, "usd": 0.001, "latency_s": 0.25,
                "usage": {"input_tokens": 10, "output_tokens": 2,
                          "input_tokens_details": {"cached_tokens": 3}}}

    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}}
    monkeypatch.setattr(llm, "call", fake_call)
    r = providers.complete("sol", "system", "user", json_schema=schema, timeout_s=7)
    assert r.provider == "openai" and r.billing_mode == "api" and r.model == "gpt-6.1-sol"
    assert r.json == {"ok": True}
    assert r.usd == 0.001 and r.tokens == {"input": 10, "output": 2, "cached": 3, "total": 12}
    assert calls[0][3]["effort"] == "medium" and calls[0][3]["json_schema"] is schema
    assert calls[0][3]["timeout"] == 7


class _FakeProcess:
    stdout = ""
    stderr = ""
    returncode = 0

    def __init__(self, argv, **kwargs):
        self.argv = argv
        self.kwargs = kwargs
        self.pid = 4321
        self.killed = False
        self.input = None
        self.timeout = None

    def communicate(self, input=None, timeout=None):
        self.input = input
        self.timeout = timeout
        return self.stdout, self.stderr

    def kill(self):
        self.killed = True


def _isolate_llm(monkeypatch, tmp_path):
    monkeypatch.setattr(llm, "LEDGER", tmp_path / "openai-ledger.json")
    monkeypatch.setattr(llm, "CLAUDE_LEDGER", tmp_path / "claude-ledger.json")
    monkeypatch.setattr(llm, "CLAUDE_CAP_USD", 100.0)
    monkeypatch.setattr(llm, "CLAUDE_MAX_CALLS", 0)
    monkeypatch.setattr(llm, "_auth_ok", [])
    monkeypatch.setattr(llm, "_overhead", {"s": 0.0})


def _claude_stream(result='{"ok": true}', key_source="none"):
    return "\n".join(json.dumps(e) for e in [
        {"type": "system", "subtype": "init", "apiKeySource": key_source, "model": "claude-opus-5-5"},
        {"type": "rate_limit_event", "rate_limit_info": {"unifiedWindows": {
            "five_hour": {"utilization": 0.2}, "seven_day": {"utilization": 0.4}}}},
        {"type": "result", "is_error": False, "result": result, "total_cost_usd": 0.0125,
         "usage": {"input_tokens": 20, "output_tokens": 4, "cache_read_input_tokens": 5},
         "duration_ms": 900, "duration_api_ms": 800, "modelUsage": {"claude-opus-5-5": {}}},
    ]) + "\n"


def test_claude_stream_json_subscription_verification_and_tmp_cwd(monkeypatch, tmp_path):
    _isolate_llm(monkeypatch, tmp_path)
    monkeypatch.setattr(providers.shutil, "which", lambda name: f"/fake/{name}")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "secret")
    runs = []

    class ClaudeProcess(_FakeProcess):
        def communicate(self, input=None, timeout=None):
            super().communicate(input, timeout)
            runs.append((self.argv, self.kwargs, input, timeout, Path(self.kwargs["cwd"]).iterdir()))
            if self.argv[1:] == ["auth", "status"]:
                return json.dumps({"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty"}), ""
            return _claude_stream(), ""

    monkeypatch.setattr(providers.subprocess, "Popen", ClaudeProcess)
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}}
    r = providers.complete("opus", "system text", "user text", json_schema=schema, timeout_s=7)

    assert r.provider == "claude" and r.billing_mode == "subscription" and r.model == "claude-opus-5-5"
    assert r.json == {"ok": True} and r.usd == 0.0125
    assert r.tokens == {"input": 20, "output": 4, "cached": 5, "total": 29}
    cli_calls = [x for x in runs if x[0][1:] != ["auth", "status"]]
    assert len(cli_calls) == 1
    argv, kwargs, prompt, timeout, _ = cli_calls[0]
    assert argv[argv.index("--output-format") + 1] == "stream-json"
    assert "--verbose" in argv and argv[argv.index("--tools") + 1] == ""
    assert kwargs["cwd"] != str(Path.home()) and "computeruseoptimisation" not in kwargs["cwd"]
    assert "ANTHROPIC_API_KEY" not in kwargs["env"] and 0 < timeout <= 7
    log = json.loads((tmp_path / "claude-ledger.json").read_text())["log"][0]
    assert log["api_key_source"] == "none"
    assert log["utilization"] == {"five_hour": 0.2, "seven_day": 0.4}


def test_claude_fails_closed_when_response_does_not_verify_subscription(monkeypatch, tmp_path):
    _isolate_llm(monkeypatch, tmp_path)
    monkeypatch.setattr(providers.shutil, "which", lambda name: f"/fake/{name}")

    class ClaudeProcess(_FakeProcess):
        def communicate(self, input=None, timeout=None):
            if self.argv[1:] == ["auth", "status"]:
                return json.dumps({"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty"}), ""
            return _claude_stream(key_source="ANTHROPIC_API_KEY"), ""

    monkeypatch.setattr(providers.subprocess, "Popen", ClaudeProcess)
    with pytest.raises(providers.ProviderUnavailable, match="subscription billing"):
        providers.complete("opus", "system", "user")
    ledger = json.loads((tmp_path / "claude-ledger.json").read_text())
    assert ledger["usd"] == 0.0 and ledger["calls"] == 0
    assert [r["status"] for r in ledger["reservations"].values()] == ["unreconciled"]


def test_devin_cli_isolation_atif_and_unverified_billing(monkeypatch):
    monkeypatch.setattr(providers.shutil, "which", lambda name: f"/fake/{name}")
    monkeypatch.setenv("OPENAI_API_KEY", "secret")
    monkeypatch.setenv("GEMINI_API_KEY", "secret")
    made = []

    class DevinProcess(_FakeProcess):
        def communicate(self, input=None, timeout=None):
            super().communicate(input, timeout)
            export_path = Path(self.argv[self.argv.index("--export") + 1])
            export_path.write_text(json.dumps({
                "schema_version": "ATIF-v1.7",
                "steps": [{"step_id": 1, "source": "user", "message": "prompt"},
                          {"step_id": 2, "source": "agent", "message": 'done\n```json\n{"ok": true}\n```',
                           "tool_calls": []}],
                "final_metrics": {"total_prompt_tokens": 100, "total_completion_tokens": 5,
                                  "total_cached_tokens": 60, "total_steps": 2},
            }), encoding="utf-8")
            self.prompt_text = Path(self.argv[self.argv.index("--prompt-file") + 1]).read_text(encoding="utf-8")
            self.config = json.loads(Path(self.argv[self.argv.index("--config") + 1]).read_text(encoding="utf-8"))
            return '{"ok": false, "note": "stdout is not audited"}', ""

    def popen(argv, **kwargs):
        proc = DevinProcess(argv, **kwargs)
        made.append(proc)
        return proc

    monkeypatch.setattr(providers.subprocess, "Popen", popen)
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}}
    r = providers.complete("devin:swe-2-1-medium", "system text", "user text", json_schema=schema, timeout_s=9)

    assert r.provider == "devin" and r.billing_mode == "subscription_unverified" and r.model == "swe-2-1-medium"
    assert r.json == {"ok": True} and r.usd is None  # unverified billing is unknown cost, never zero
    assert r.tokens == {"input": 100, "output": 5, "cached": 60, "total": 105}
    proc = made[0]
    argv = proc.argv
    assert argv[argv.index("--model") + 1] == "swe-2-1-medium"
    assert argv[argv.index("--process-model") + 1] == "in-process"
    assert argv[argv.index("--permission-mode") + 1] == "auto"
    assert argv[argv.index("--respect-workspace-trust") + 1] == "false"
    assert Path(proc.kwargs["cwd"]).name == "empty-cwd"
    assert "OPENAI_API_KEY" not in proc.kwargs["env"] and "GEMINI_API_KEY" not in proc.kwargs["env"]
    assert "read" in proc.config["disabled_tools"] and "exec" in proc.config["disabled_tools"]
    assert "mcp__*" in proc.config["permissions"]["deny"]
    assert "Read(/**)" in proc.config["permissions"]["deny"]
    assert proc.config["subagents_enabled"] is False
    assert proc.config["read_config_from"]["cloud"] is False
    assert proc.config["auto_update"] is False and proc.config["otel"]["enabled"] is False
    assert proc.prompt_text.startswith("/ask SYSTEM INSTRUCTIONS\nsystem text")
    assert r.attempts == 1 and r.raw["process_model"] == "in-process" and r.raw["ask_mode"] is True


def test_devin_atif_tool_call_fails_closed(monkeypatch):
    monkeypatch.setattr(providers.shutil, "which", lambda name: f"/fake/{name}")

    class DevinProcess(_FakeProcess):
        def communicate(self, input=None, timeout=None):
            export_path = Path(self.argv[self.argv.index("--export") + 1])
            export_path.write_text(json.dumps({
                "schema_version": "ATIF-v1.7",
                "steps": [
                    {"step_id": 1, "source": "user", "message": "prompt"},
                    {"step_id": 2, "source": "agent", "message": "reading",
                     "tool_calls": [{"tool_call_id": "c1", "function_name": "read",
                                     "arguments": {"file_path": "atlas/eval/answers.json"}}]},
                    {"step_id": 3, "source": "agent", "observation": {"results": [
                        {"source_call_id": "c1", "content": "secret"}]}},
                ],
            }), encoding="utf-8")
            return '{"ok": true}', ""

    monkeypatch.setattr(providers.subprocess, "Popen", lambda argv, **kwargs: DevinProcess(argv, **kwargs))
    with pytest.raises(providers.ToolUseDetected, match="read"):
        providers.complete("devin:swe-2-1-medium", "system", "user")


def test_devin_missing_atif_fails_closed(monkeypatch):
    monkeypatch.setattr(providers.shutil, "which", lambda name: f"/fake/{name}")
    monkeypatch.setattr(providers.subprocess, "Popen", lambda argv, **kwargs: _FakeProcess(argv, **kwargs))
    with pytest.raises(providers.ToolUseDetected, match="cannot prove no tool use"):
        providers.complete("devin:swe-2-1-medium", "system", "user")


def _agy_stream(result_obj, *, permission="strict", extra_init=None, extra_events=(), answer_steps=None):
    init = {"model": "gemini-4-neon-high", "permission_mode": permission}
    if extra_init:
        init.update(extra_init)
    if answer_steps is None:
        response = result_obj.get("response") or ""
        answer_steps = [{"event": "step_update", "step_update": {
            "step_index": 1, "state": "DONE", "step_type": "agent_response", "text_delta": response}}] if response else []
    events = [{"event": "init", "init": init},
              {"event": "step_update", "step_update": {"step_index": 0, "state": "DONE", "step_type": "user_input"}},
              *extra_events, *answer_steps, {"event": "result", "result": result_obj}]
    return "\n".join(json.dumps(e) for e in events) + "\n"


def test_antigravity_stream_json_isolation_and_unverified_billing(monkeypatch):
    monkeypatch.setattr(providers.shutil, "which", lambda name: f"/fake/{name}")
    monkeypatch.setenv("GOOGLE_API_KEY", "secret")
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", "secret")
    made = []

    class AgyProcess(_FakeProcess):
        def communicate(self, input=None, timeout=None):
            super().communicate(input, timeout)
            result = {"status": "SUCCESS", "response": "answer ```json\n{\"ok\": true}\n```",
                      "duration_seconds": 0.5,
                      "usage": {"input_tokens": 11, "output_tokens": 3, "cache_read_tokens": 4,
                                "thinking_tokens": 2, "total_tokens": 20}}
            return _agy_stream(result), ""

    def popen(argv, **kwargs):
        proc = AgyProcess(argv, **kwargs)
        made.append(proc)
        return proc

    monkeypatch.setattr(providers.subprocess, "Popen", popen)
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}}
    r = providers.complete("neon@high", "system text", "user text", json_schema=schema, timeout_s=8)

    assert r.provider == "antigravity" and r.billing_mode == "subscription_unverified"
    assert r.model == "gemini-4-neon-high" and r.json == {"ok": True} and r.usd is None
    assert r.tokens == {"input": 11, "output": 3, "cached": 4, "thinking": 2, "total": 20}
    proc = made[0]
    argv = proc.argv
    assert argv[-1] == "-p=" and "--sandbox" in argv
    assert argv[argv.index("--model") + 1] == "gemini-4-neon-high"
    assert argv[argv.index("--print-timeout") + 1] == "8s"
    settings = json.loads(argv[argv.index("--settings") + 1])
    assert settings["toolPermission"] == "strict" and settings["allowNonWorkspaceAccess"] is False
    assert settings["useG1Credits"] is False and settings["modelProvider"] == ""
    assert {"read_file(*)", "write_file(*)", "command(*)", "mcp(*)"}.issubset(set(settings["permissions"]["deny"]))
    assert Path(proc.kwargs["cwd"]).name == "empty-cwd"
    assert "GOOGLE_API_KEY" not in proc.kwargs["env"] and "GOOGLE_APPLICATION_CREDENTIALS" not in proc.kwargs["env"]
    wire = json.loads(proc.input)
    text = wire["message"]["content"][0]["text"]
    assert "system text" in text and "user text" in text and "Schema:" in text


def test_antigravity_tool_step_fails_closed(monkeypatch):
    monkeypatch.setattr(providers.shutil, "which", lambda name: f"/fake/{name}")
    result = {"status": "SUCCESS", "response": '{"ok": true}'}
    tool_step = {"event": "step_update", "step_update": {"step_index": 1, "state": "DONE", "step_type": "tool",
                 "tool_name": "view_file", "tool_info": {"name": "view_file", "parameters": {"path": "answers.json"}}}}

    class AgyProcess(_FakeProcess):
        def communicate(self, input=None, timeout=None):
            return _agy_stream(result, extra_events=[tool_step]), ""

    monkeypatch.setattr(providers.subprocess, "Popen", lambda argv, **kwargs: AgyProcess(argv, **kwargs))
    with pytest.raises(providers.ToolUseDetected, match="view_file"):
        providers.complete("neon", "system", "user")


def test_antigravity_api_key_identity_fails_closed(monkeypatch):
    monkeypatch.setattr(providers.shutil, "which", lambda name: f"/fake/{name}")
    result = {"status": "SUCCESS", "response": '{"ok": true}'}

    class AgyProcess(_FakeProcess):
        def communicate(self, input=None, timeout=None):
            return _agy_stream(result, extra_init={"auth_method": "gemini-api-key"}), ""

    monkeypatch.setattr(providers.subprocess, "Popen", lambda argv, **kwargs: AgyProcess(argv, **kwargs))
    with pytest.raises(providers.ProviderUnavailable, match="subscription billing"):
        providers.complete("neon", "system", "user")


def test_antigravity_non_strict_stream_fails_closed(monkeypatch):
    monkeypatch.setattr(providers.shutil, "which", lambda name: f"/fake/{name}")
    result = {"status": "SUCCESS", "response": '{"ok": true}'}

    class AgyProcess(_FakeProcess):
        def communicate(self, input=None, timeout=None):
            return _agy_stream(result, permission="request-review"), ""

    monkeypatch.setattr(providers.subprocess, "Popen", lambda argv, **kwargs: AgyProcess(argv, **kwargs))
    with pytest.raises(providers.ProviderUnavailable, match="strict permissions"):
        providers.complete("neon", "system", "user")


def test_antigravity_rate_limit_is_provider_unavailable(monkeypatch):
    monkeypatch.setattr(providers.shutil, "which", lambda name: f"/fake/{name}")

    class RateLimited(_FakeProcess):
        def communicate(self, input=None, timeout=None):
            result = {"status": "ERROR", "response": "", "error": "rate limited: too many requests"}
            return _agy_stream(result), ""

    monkeypatch.setattr(providers.subprocess, "Popen", lambda argv, **kwargs: RateLimited(argv, **kwargs))
    with pytest.raises(providers.ProviderUnavailable, match="rate limited"):
        providers.complete("neon", "system", "user")


def test_timeout_kills_process_and_raises_unavailable(monkeypatch):
    monkeypatch.setattr(providers.shutil, "which", lambda name: f"/fake/{name}")
    made = []

    class TimeoutProcess(_FakeProcess):
        def communicate(self, input=None, timeout=None):
            raise subprocess.TimeoutExpired(self.argv, timeout)

    def popen(argv, **kwargs):
        proc = TimeoutProcess(argv, **kwargs)
        made.append(proc)
        return proc

    monkeypatch.setattr(providers.subprocess, "Popen", popen)
    monkeypatch.setattr(providers, "_kill_process_tree", lambda proc: proc.kill())
    with pytest.raises(providers.ProviderUnavailable, match="timed out"):
        providers.complete("devin:swe-2-1-medium", "system", "user", timeout_s=0.01)
    assert made[0].killed


def _ok_devin_export():
    return {"schema_version": "ATIF-v1.7", "steps": [
        {"step_id": 1, "source": "user", "message": "prompt"},
        {"step_id": 2, "source": "agent", "message": '{"ok": true}', "tool_calls": []},
    ], "final_metrics": {"total_steps": 2}}


def test_devin_timeout_retries_once_inside_the_deadline(monkeypatch):
    monkeypatch.setattr(providers.shutil, "which", lambda name: f"/fake/{name}")
    monkeypatch.setattr(providers, "_kill_process_tree", lambda proc: proc.kill())
    made = []

    class FlakyProcess(_FakeProcess):
        def communicate(self, input=None, timeout=None):
            self.timeouts = getattr(self, "timeouts", []) + [timeout]
            if self.index == 1:
                Path(self.argv[self.argv.index("--export") + 1]).write_text(
                    json.dumps(_ok_devin_export()), encoding="utf-8")
                raise subprocess.TimeoutExpired(self.argv, timeout)
            Path(self.argv[self.argv.index("--export") + 1]).write_text(
                json.dumps(_ok_devin_export()), encoding="utf-8")
            return "", ""

    def popen(argv, **kwargs):
        proc = FlakyProcess(argv, **kwargs)
        proc.index = len(made) + 1
        made.append(proc)
        return proc

    monkeypatch.setattr(providers.subprocess, "Popen", popen)
    r = providers.complete("devin:swe-2-1-medium", "system", "user", timeout_s=30)
    assert r.json == {"ok": True} and r.attempts == 2
    assert len(made) == 2 and made[0].killed
    assert made[0].timeouts[0] == pytest.approx(30 * providers._DEVIN_FIRST_ATTEMPT_FRACTION)
    assert made[1].timeouts[0] > made[0].timeouts[0] and made[1].timeouts[0] <= 30
    assert [x["result"] for x in r.raw["attempts_meta"]] == ["timeout", "finished"]


def test_devin_retried_attempt_is_still_atif_audited(monkeypatch):
    monkeypatch.setattr(providers.shutil, "which", lambda name: f"/fake/{name}")
    monkeypatch.setattr(providers, "_kill_process_tree", lambda proc: proc.kill())
    export = _ok_devin_export()
    export["steps"][1]["tool_calls"] = [{"function_name": "read", "arguments": {}}]
    made = []

    class FlakyProcess(_FakeProcess):
        def communicate(self, input=None, timeout=None):
            self.calls = getattr(self, "calls", 0) + 1
            if len(made) == 1 and self.calls == 1:
                Path(self.argv[self.argv.index("--export") + 1]).write_text(
                    json.dumps(_ok_devin_export()), encoding="utf-8")
                raise subprocess.TimeoutExpired(self.argv, timeout)
            if len(made) == 1:
                return "", ""  # the post-kill cleanup wait writes nothing
            Path(self.argv[self.argv.index("--export") + 1]).write_text(json.dumps(export), encoding="utf-8")
            return '{"ok": true}', ""

    def popen(argv, **kwargs):
        proc = FlakyProcess(argv, **kwargs)
        made.append(proc)
        return proc

    monkeypatch.setattr(providers.subprocess, "Popen", popen)
    with pytest.raises(providers.ToolUseDetected, match="read") as raised:
        providers.complete("devin:swe-2-1-medium", "system", "user", timeout_s=30)
    assert len(made) == 2 and raised.value.attempts == 2


def test_devin_first_timeout_export_with_tool_use_blocks_the_retry(monkeypatch):
    monkeypatch.setattr(providers.shutil, "which", lambda name: f"/fake/{name}")
    monkeypatch.setattr(providers, "_kill_process_tree", lambda proc: proc.kill())
    bad = _ok_devin_export()
    bad["steps"][1]["tool_calls"] = [{"function_name": "read", "arguments": {}}]
    made = []

    class FlakyProcess(_FakeProcess):
        def communicate(self, input=None, timeout=None):
            self.calls = getattr(self, "calls", 0) + 1
            if len(made) == 1 and self.calls == 1:
                Path(self.argv[self.argv.index("--export") + 1]).write_text(json.dumps(bad), encoding="utf-8")
                raise subprocess.TimeoutExpired(self.argv, timeout)
            return "", ""

    def popen(argv, **kwargs):
        proc = FlakyProcess(argv, **kwargs)
        made.append(proc)
        return proc

    monkeypatch.setattr(providers.subprocess, "Popen", popen)
    with pytest.raises(providers.ToolUseDetected, match="first attempt.*read"):
        providers.complete("devin:swe-2-1-medium", "system", "user", timeout_s=30)
    assert len(made) == 1


def test_devin_timeout_retry_without_first_export_is_marked_unaudited(monkeypatch):
    monkeypatch.setattr(providers.shutil, "which", lambda name: f"/fake/{name}")
    monkeypatch.setattr(providers, "_kill_process_tree", lambda proc: proc.kill())
    made = []

    class FlakyProcess(_FakeProcess):
        def communicate(self, input=None, timeout=None):
            self.calls = getattr(self, "calls", 0) + 1
            if len(made) == 1 and self.calls == 1:
                raise subprocess.TimeoutExpired(self.argv, timeout)
            if len(made) == 1:
                return "", ""
            Path(self.argv[self.argv.index("--export") + 1]).write_text(
                json.dumps(_ok_devin_export()), encoding="utf-8")
            return "", ""

    def popen(argv, **kwargs):
        proc = FlakyProcess(argv, **kwargs)
        made.append(proc)
        return proc

    monkeypatch.setattr(providers.subprocess, "Popen", popen)
    with pytest.raises(providers.ProviderUnavailable, match="without an auditable export") as raised:
        providers.complete("devin:swe-2-1-medium", "system", "user", timeout_s=30)
    assert len(made) == 1
    assert raised.value.attempts == 1
    assert raised.value.unaudited is True
    assert raised.value.retryable is False
    assert raised.value.first_attempt_unaudited is True


def test_devin_structurally_empty_first_export_is_marked_unaudited(monkeypatch):
    monkeypatch.setattr(providers.shutil, "which", lambda name: f"/fake/{name}")
    monkeypatch.setattr(providers, "_kill_process_tree", lambda proc: proc.kill())
    made = []

    class FlakyProcess(_FakeProcess):
        def communicate(self, input=None, timeout=None):
            self.calls = getattr(self, "calls", 0) + 1
            if len(made) == 1 and self.calls == 1:
                empty = {"schema_version": "ATIF-v1.7", "steps": []}
                Path(self.argv[self.argv.index("--export") + 1]).write_text(json.dumps(empty), encoding="utf-8")
                raise subprocess.TimeoutExpired(self.argv, timeout)
            if len(made) == 1:
                return "", ""
            Path(self.argv[self.argv.index("--export") + 1]).write_text(
                json.dumps(_ok_devin_export()), encoding="utf-8")
            return "", ""

    def popen(argv, **kwargs):
        proc = FlakyProcess(argv, **kwargs)
        made.append(proc)
        return proc

    monkeypatch.setattr(providers.subprocess, "Popen", popen)
    with pytest.raises(providers.ProviderUnavailable, match="without an auditable export") as raised:
        providers.complete("devin:swe-2-1-medium", "system", "user", timeout_s=30)
    assert len(made) == 1
    assert raised.value.attempts == 1
    assert raised.value.unaudited is True
    assert raised.value.retryable is False
    assert raised.value.first_attempt_unaudited is True


def test_devin_timeout_does_not_retry_without_enough_deadline(monkeypatch):
    monkeypatch.setattr(providers.shutil, "which", lambda name: f"/fake/{name}")
    monkeypatch.setattr(providers, "_kill_process_tree", lambda proc: proc.kill())
    made = []

    class TimeoutProcess(_FakeProcess):
        def communicate(self, input=None, timeout=None):
            raise subprocess.TimeoutExpired(self.argv, timeout)

    def popen(argv, **kwargs):
        proc = TimeoutProcess(argv, **kwargs)
        made.append(proc)
        return proc

    monkeypatch.setattr(providers.subprocess, "Popen", popen)
    with pytest.raises(providers.ProviderUnavailable, match="timed out") as raised:
        providers.complete("devin:swe-2-1-medium", "system", "user", timeout_s=5)
    assert len(made) == 1 and raised.value.attempts == 1


def test_devin_timeout_retries_at_most_once(monkeypatch):
    monkeypatch.setattr(providers.shutil, "which", lambda name: f"/fake/{name}")
    monkeypatch.setattr(providers, "_kill_process_tree", lambda proc: proc.kill())
    made = []

    class TimeoutProcess(_FakeProcess):
        def communicate(self, input=None, timeout=None):
            self.calls = getattr(self, "calls", 0) + 1
            if self.calls == 1:
                Path(self.argv[self.argv.index("--export") + 1]).write_text(
                    json.dumps(_ok_devin_export()), encoding="utf-8")
            raise subprocess.TimeoutExpired(self.argv, timeout)

    def popen(argv, **kwargs):
        proc = TimeoutProcess(argv, **kwargs)
        made.append(proc)
        return proc

    monkeypatch.setattr(providers.subprocess, "Popen", popen)
    with pytest.raises(providers.ProviderUnavailable, match="timed out") as raised:
        providers.complete("devin:swe-2-1-medium", "system", "user", timeout_s=30)
    assert len(made) == 2 and raised.value.attempts == 2


def test_devin_warm_flag_and_ask_opt_out_change_only_the_requested_knobs(monkeypatch):
    monkeypatch.setattr(providers.shutil, "which", lambda name: f"/fake/{name}")
    monkeypatch.setenv("ATLAS_DEVIN_WARM", "1")
    monkeypatch.setenv("ATLAS_DEVIN_ASK", "0")
    made = []

    class DevinProcess(_FakeProcess):
        def communicate(self, input=None, timeout=None):
            Path(self.argv[self.argv.index("--export") + 1]).write_text(
                json.dumps(_ok_devin_export()), encoding="utf-8")
            self.prompt_text = Path(self.argv[self.argv.index("--prompt-file") + 1]).read_text(encoding="utf-8")
            return "", ""

    def popen(argv, **kwargs):
        proc = DevinProcess(argv, **kwargs)
        made.append(proc)
        return proc

    monkeypatch.setattr(providers.subprocess, "Popen", popen)
    r = providers.complete("devin:swe-2-1-medium", "system", "user")
    argv = made[0].argv
    assert argv[argv.index("--process-model") + 1] == "daemon"
    assert not made[0].prompt_text.startswith("/ask ")
    assert r.raw["process_model"] == "daemon" and r.raw["ask_mode"] is False


def _pid_running(pid: int) -> bool:
    if os.name == "nt":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}"], capture_output=True,
                             text=True, check=False).stdout
        return any(line.split()[1:2] == [str(pid)] for line in out.splitlines() if line.split())
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def test_kill_process_tree_replies_no_live_children(tmp_path):
    child_code = "import time; time.sleep(60)"
    parent_code = (
        "import subprocess,sys,time,pathlib;"
        f"p=subprocess.Popen([sys.executable,'-c',{child_code!r}]);"
        "pathlib.Path(sys.argv[1]).write_text(str(p.pid));time.sleep(60)"
    )
    kwargs = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if os.name != "nt":
        kwargs["start_new_session"] = True
    parent = subprocess.Popen([sys.executable, "-c", parent_code, str(tmp_path / "child.pid")], **kwargs)
    pid_file = tmp_path / "child.pid"
    for _ in range(100):
        if pid_file.exists():
            break
        time.sleep(0.02)
    assert pid_file.exists()
    child_pid = int(pid_file.read_text())
    providers._kill_process_tree(parent)
    parent.wait(timeout=5)
    for _ in range(100):
        if not _pid_running(child_pid):
            break
        time.sleep(0.02)
    assert not _pid_running(child_pid)


def test_claude_usage_limit_can_use_explicit_fallback(monkeypatch):
    def rate_limited(spec, system, prompt, schema, timeout_s):
        raise providers.ProviderUnavailable("claude CLI error (429): usage limit reached")

    def fallback(spec, system, prompt, schema, timeout_s):
        return providers.LLMResponse('{"ok": true}', {"ok": True}, "openai", "api", spec.model, 0.1, 0.0, None)

    monkeypatch.setattr(providers, "_complete_claude", rate_limited)
    monkeypatch.setattr(providers, "_complete_openai", fallback)
    r = providers.complete("opus", "system", "user", fallback="sol")
    assert r.json == {"ok": True} and r.fallback_from == "claude:claude-opus-5-5"


def test_explicit_fallback_runs_once_and_records_primary(monkeypatch):
    calls = []

    def unavailable(spec, system, prompt, schema, timeout_s):
        calls.append(("primary", spec))
        raise providers.ProviderUnavailable("primary rate limited")

    def fallback(spec, system, prompt, schema, timeout_s):
        calls.append(("fallback", spec))
        return providers.LLMResponse('{"ok": true}', {"ok": True}, "openai", "api", spec.model, 0.1, 0.0, None)

    monkeypatch.setattr(providers, "_complete_devin", unavailable)
    monkeypatch.setattr(providers, "_complete_openai", fallback)
    r = providers.complete("devin:swe-2-1-medium", "system", "user", fallback="sol")
    assert r.provider == "openai" and r.fallback_from == "devin:swe-2-1-medium"
    assert [x[0] for x in calls] == ["primary", "fallback"]


def test_fallback_is_not_used_for_non_availability_errors(monkeypatch):
    def broken(spec, system, prompt, schema, timeout_s):
        raise RuntimeError("bad output")

    def fallback(spec, system, prompt, schema, timeout_s):
        raise AssertionError("must not run")

    monkeypatch.setattr(providers, "_complete_devin", broken)
    monkeypatch.setattr(providers, "_complete_openai", fallback)
    with pytest.raises(RuntimeError, match="bad output"):
        providers.complete("devin:swe-2-1-medium", "system", "user", fallback="sol")


def test_available_checks_local_presence(monkeypatch, tmp_path):
    monkeypatch.setattr(providers.shutil, "which", lambda name: "/fake/cli" if name in {"claude", "devin", "agy"} else None)
    assert providers.available("claude") and providers.available("devin") and providers.available("antigravity")
    assert not providers.available("unknown")
    key = tmp_path / "key"
    monkeypatch.setattr(llm, "KEY_FILE", key)
    assert not providers.available("openai")
    key.write_text("not-a-real-key", encoding="utf-8")
    assert providers.available("openai")


def test_antigravity_subagent_step_fails_closed_without_payload():
    events = [{"event": "step_update", "step_update": {"step_index": 2, "state": "DONE", "step_type": "subagent"}}]
    with pytest.raises(providers.ToolUseDetected, match="subagent"):
        providers._assert_agy_tool_free(events)


def _devin_with_export(monkeypatch, export, stdout='{"ok": true}'):
    monkeypatch.setattr(providers.shutil, "which", lambda name: f"/fake/{name}")

    class DevinProcess(_FakeProcess):
        def communicate(self, input=None, timeout=None):
            Path(self.argv[self.argv.index("--export") + 1]).write_text(json.dumps(export), encoding="utf-8")
            return stdout, ""

    monkeypatch.setattr(providers.subprocess, "Popen", lambda argv, **kwargs: DevinProcess(argv, **kwargs))


@pytest.mark.parametrize("steps, match", [
    ([], "no agent step"),
    ([{"step_id": 1, "source": "user", "message": "prompt"}], "no agent step"),
    ([{"step_id": 1, "source": "user", "message": "prompt"}, "garbage"], "malformed ATIF step"),
    ([{"step_id": 1, "source": "agent", "message": '{"ok": true}'},
      {"step_id": 2, "source": "user", "message": "more"}], "did not end with an agent step"),
    ([{"step_id": 1, "source": "user", "message": "prompt"},
      {"step_id": 2, "source": "agent", "message": ""}], "no plain-text message"),
    ([{"step_id": 1, "source": "user", "message": "prompt"},
      {"step_id": 2, "source": "agent", "message": {"blob": 1}}], "no plain-text message"),
])
def test_devin_requires_complete_audited_trajectory(monkeypatch, steps, match):
    _devin_with_export(monkeypatch, {"schema_version": "ATIF-v1.7", "steps": steps})
    with pytest.raises(providers.ToolUseDetected, match=match):
        providers.complete("devin:swe-2-1-medium", "system", "user")


def test_devin_answer_comes_from_final_agent_step_not_stdout(monkeypatch):
    _devin_with_export(monkeypatch, {"schema_version": "ATIF-v1.7", "steps": [
        {"step_id": 1, "source": "user", "message": "prompt"},
        {"step_id": 2, "source": "agent", "message": [{"type": "text", "text": '{"answer": "audited"}'}],
         "tool_calls": []},
    ]}, stdout='{"answer": "stdout-only"}')
    r = providers.complete("devin:swe-2-1-medium", "system", "user")
    assert r.json == {"answer": "audited"} and r.usd is None


def _agy_with_stdout(monkeypatch, stdout):
    monkeypatch.setattr(providers.shutil, "which", lambda name: f"/fake/{name}")

    class AgyProcess(_FakeProcess):
        def communicate(self, input=None, timeout=None):
            return stdout, ""

    monkeypatch.setattr(providers.subprocess, "Popen", lambda argv, **kwargs: AgyProcess(argv, **kwargs))


_OK = {"status": "SUCCESS", "response": '{"ok": true}'}
_STRAY_DELTA = json.dumps({"event": "step_update", "step_update": {
    "step_index": 2, "state": "DONE", "step_type": "agent_response", "text_delta": "x"}})


@pytest.mark.parametrize("stdout, match", [
    (_agy_stream(_OK).replace('{"event": "step_update"', 'not-json {"event": "step_update"', 1), "malformed"),
    (_agy_stream(_OK) + "[1, 2]\n", "malformed"),
    (_agy_stream(_OK).rsplit("\n", 2)[0] + "\n", "terminal result"),
    (_agy_stream(_OK) + _STRAY_DELTA + "\n", "terminal result"),
    (_agy_stream(_OK, extra_events=[{"event": "telemetry"}]), "unaudited event"),
    (_agy_stream(_OK, extra_events=[{"event": "step_update", "step_update": {
        "step_index": 1, "state": "DONE", "step_type": "mystery"}}]), "unaudited step type"),
    (_agy_stream(_OK, answer_steps=[]), "no finished agent_response"),
    (_agy_stream(_OK, answer_steps=[{"event": "step_update", "step_update": {
        "step_index": 1, "state": "DONE", "step_type": "agent_response", "text_delta": '{"ok": false}'}}]),
     "does not match"),
])
def test_antigravity_requires_complete_audited_stream(monkeypatch, stdout, match):
    _agy_with_stdout(monkeypatch, stdout)
    with pytest.raises(providers.ToolUseDetected, match=match):
        providers.complete("neon", "system", "user")


def test_antigravity_answer_is_assembled_from_audited_deltas(monkeypatch):
    steps = [{"event": "step_update", "step_update": {"step_index": 1, "state": "ACTIVE",
                                                      "step_type": "agent_response", "text_delta": '{"ok": '}},
             {"event": "step_update", "step_update": {"step_index": 1, "state": "DONE",
                                                      "step_type": "agent_response", "text_delta": "true}\n"}}]
    _agy_with_stdout(monkeypatch, _agy_stream({"status": "SUCCESS", "response": '{"ok": true}\n'}, answer_steps=steps))
    r = providers.complete("neon", "system", "user")
    assert r.text == '{"ok": true}\n' and r.json == {"ok": True}
    assert r.billing_mode == "subscription_unverified" and r.usd is None


def test_claude_auth_status_is_rechecked_when_cache_is_older_than_ttl(monkeypatch, tmp_path):
    _isolate_llm(monkeypatch, tmp_path)
    monkeypatch.setattr(providers.shutil, "which", lambda name: f"/fake/{name}")
    auth_checks = []

    class ClaudeProcess(_FakeProcess):
        def communicate(self, input=None, timeout=None):
            if self.argv[1:] == ["auth", "status"]:
                auth_checks.append(1)
                return json.dumps({"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty"}), ""
            return _claude_stream(), ""

    monkeypatch.setattr(providers.subprocess, "Popen", ClaudeProcess)
    providers.complete("opus", "system", "user")
    providers.complete("opus", "system", "user")
    assert len(auth_checks) == 1  # fresh cache reused
    llm._auth_ok[-1]["_checked_epoch"] -= llm.AUTH_RECHECK_S + 1
    providers.complete("opus", "system", "user")
    assert len(auth_checks) == 2  # stale cache re-checked
    llm._auth_ok[:] = [{"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty"}]
    providers.complete("opus", "system", "user")
    assert len(auth_checks) == 3  # an unstamped entry is never trusted


def test_claude_logout_after_cache_expiry_fails_closed(monkeypatch, tmp_path):
    _isolate_llm(monkeypatch, tmp_path)
    monkeypatch.setattr(providers.shutil, "which", lambda name: f"/fake/{name}")
    state = {"logged_in": True}

    class ClaudeProcess(_FakeProcess):
        def communicate(self, input=None, timeout=None):
            if self.argv[1:] == ["auth", "status"]:
                return json.dumps({"loggedIn": state["logged_in"], "authMethod": "claude.ai",
                                   "apiProvider": "firstParty"}), ""
            return _claude_stream(), ""

    monkeypatch.setattr(providers.subprocess, "Popen", ClaudeProcess)
    providers.complete("opus", "system", "user")
    state["logged_in"] = False
    llm._auth_ok[-1]["_checked_epoch"] -= llm.AUTH_RECHECK_S + 1
    with pytest.raises(providers.ProviderUnavailable, match="subscription login"):
        providers.complete("opus", "system", "user")


# Shapes captured from real free smoke calls on 29 Nov 2026 (devin swe-2-1-medium, agy gemini-4-neon-medium).
# Message bodies are shortened; the step numbering, sources and event order are as captured.
_CAPTURED_DEVIN_SOURCES = ["system"] * 6 + ["user", "system", "agent"]


def _captured_devin_export(drop_first: int = 0, skip: int | None = None):
    steps = [{"step_id": i, "source": source, "message": f"{source} message {i}"}
             for i, source in enumerate(_CAPTURED_DEVIN_SOURCES, 1)]
    steps[-1].update(message='{"ok": true, "n": 2}', tool_calls=[],
                     metrics={"prompt_tokens": 6320, "completion_tokens": 78})
    if skip is not None:
        steps = [step for step in steps if step["step_id"] != skip]
    steps = steps[drop_first:]
    return {"schema_version": "ATIF-v1.7", "steps": steps,
            "final_metrics": {"total_prompt_tokens": 6320, "total_completion_tokens": 78,
                              "total_cached_tokens": 0, "total_steps": len(_CAPTURED_DEVIN_SOURCES)}}


def test_devin_captured_export_passes_the_audit(monkeypatch):
    _devin_with_export(monkeypatch, _captured_devin_export())
    r = providers.complete("devin:swe-2-1-medium", "system", "user")
    assert r.json == {"ok": True, "n": 2}


@pytest.mark.parametrize("export", [
    _captured_devin_export(drop_first=3),  # export starts at step 4
    _captured_devin_export(skip=5),        # a step id is missing
])
def test_devin_export_with_missing_steps_fails_closed(monkeypatch, export):
    if export["steps"][0]["step_id"] != 1:
        export["final_metrics"].pop("total_steps")  # the id check alone must catch a late start
    _devin_with_export(monkeypatch, export)
    with pytest.raises(providers.ToolUseDetected, match="not contiguous"):
        providers.complete("devin:swe-2-1-medium", "system", "user")


def test_devin_export_step_count_must_match_final_metrics(monkeypatch):
    export = _captured_devin_export()
    export["final_metrics"]["total_steps"] = 12
    _devin_with_export(monkeypatch, export)
    with pytest.raises(providers.ToolUseDetected, match="reports 12 steps"):
        providers.complete("devin:swe-2-1-medium", "system", "user")


def _captured_agy_events(indices=(0, 1, 1)):
    conv = "827b495e-e4df-4da5-95e0-7bb6619fba0e"
    usage = {"input_tokens": 10515, "output_tokens": 44, "thinking_tokens": 32, "cache_read_tokens": 0,
             "total_tokens": 10559}
    steps = [
        {"conversation_id": conv, "step_index": indices[0], "state": "DONE", "step_type": "user_input"},
        {"conversation_id": conv, "step_index": indices[1], "state": "ACTIVE", "step_type": "agent_response",
         "text_delta": '{"ok": true,'},
        {"conversation_id": conv, "step_index": indices[2], "state": "DONE", "step_type": "agent_response",
         "text_delta": ' "n": 2}\n', "duration_seconds": 3.27, "usage": usage},
    ]
    return [
        {"event": "init", "conversation_id": conv,
         "init": {"model": "gemini-4-neon-medium", "permission_mode": "strict"}},
        *({"event": "step_update", "step_update": step} for step in steps),
        {"event": "result", "result": {"conversation_id": conv, "status": "SUCCESS",
                                       "response": '{"ok": true, "n": 2}\n', "num_turns": 1, "usage": usage}},
    ]


def _ndjson(events):
    return "".join(json.dumps(event, separators=(",", ":")) + "\n" for event in events)


def test_antigravity_captured_stream_passes_the_audit(monkeypatch):
    _agy_with_stdout(monkeypatch, _ndjson(_captured_agy_events()))
    r = providers.complete("neon", "system", "user")
    assert r.json == {"ok": True, "n": 2}


@pytest.mark.parametrize("indices", [(3, 4, 4), (0, 2, 2), (0, 1, 0), (0, 1, "1"), (0, 1, True)])
def test_antigravity_non_contiguous_step_indices_fail_closed(monkeypatch, indices):
    _agy_with_stdout(monkeypatch, _ndjson(_captured_agy_events(indices)))
    with pytest.raises(providers.ToolUseDetected, match="not contiguous"):
        providers.complete("neon", "system", "user")


def test_openai_call_gets_an_absolute_deadline_from_timeout(monkeypatch):
    seen = []

    def fake_call(model, system, user, **kw):
        seen.append(kw)
        return {"text": "{}", "json": {}, "usd": 0.0, "latency_s": 0.0, "usage": {}}

    monkeypatch.setattr(llm, "call", fake_call)
    before = providers.time.monotonic()
    providers.complete("sol", "system", "user", timeout_s=30)
    after = providers.time.monotonic()
    assert before + 30 <= seen[0]["deadline"] <= after + 30


def test_openai_rate_limit_keeps_attempt_accounting(monkeypatch):
    def fake_call(model, system, user, **kw):
        raise llm.CallFailed("OpenAI call failed after retries: HTTP 429: rate limit", attempts=3,
                             usd_settled=0.0, usd_reserved=0.25)

    monkeypatch.setattr(llm, "call", fake_call)
    with pytest.raises(providers.ProviderUnavailable) as info:
        providers.complete("sol", "system", "user")
    assert (info.value.attempts, info.value.usd_reserved) == (3, 0.25)


def test_openai_success_after_retries_reports_attempts_and_held_spend(monkeypatch):
    def fake_call(model, system, user, **kw):
        return {"text": "{}", "json": {}, "usd": 0.002, "latency_s": 0.1,
                "usage": {"input_tokens": 1, "output_tokens": 1}, "attempts": 3, "usd_reserved": 0.4}

    monkeypatch.setattr(llm, "call", fake_call)
    r = providers.complete("sol", "system", "user")
    assert (r.attempts, r.usd_held) == (3, 0.4)


def test_llm_response_defaults_to_one_attempt_and_nothing_held():
    r = providers.LLMResponse(text="", json=None, provider="claude", billing_mode="subscription", model="m",
                              latency_s=0.0, usd=None, tokens=None)
    assert (r.attempts, r.usd_held) == (1, 0.0)


def _patch_local_claude(monkeypatch):
    monkeypatch.setattr(providers, "_executable", lambda name: "/fake/claude")
    monkeypatch.setattr(providers, "_claude_subscription_status", lambda exe, cwd: {})


def test_claude_parallel_calls_reserve_allowance_under_the_cap(monkeypatch, tmp_path):
    import threading

    _isolate_llm(monkeypatch, tmp_path)
    monkeypatch.setattr(llm, "CLAUDE_CAP_USD", 0.75)
    monkeypatch.setenv("ATLAS_CLAUDE_CALL_ALLOWANCE_USD", "0.50")
    _patch_local_claude(monkeypatch)
    entered = threading.Event()
    release = threading.Event()
    box = {}

    def fake_run_cli(argv, **kwargs):
        entered.set()
        assert release.wait(3)
        return 0, _claude_stream(), "", 0.01

    def first_call():
        try:
            box["response"] = providers.complete("opus", "system", "user")
        except Exception as e:  # noqa: BLE001 - asserted in the main thread
            box["error"] = e

    monkeypatch.setattr(providers, "_run_cli", fake_run_cli)
    thread = threading.Thread(target=first_call)
    thread.start()
    assert entered.wait(2)
    with pytest.raises(llm.BudgetExceeded, match="spent/reserved"):
        providers.complete("opus", "system", "user")
    release.set()
    thread.join(3)
    assert not thread.is_alive() and "error" not in box
    ledger = json.loads((tmp_path / "claude-ledger.json").read_text())
    assert ledger["calls"] == 1 and ledger["usd"] == pytest.approx(0.0125)
    assert ledger["reservations"] == {}


def test_claude_failure_before_send_releases_and_after_send_holds_reservation(monkeypatch, tmp_path):
    _isolate_llm(monkeypatch, tmp_path)
    monkeypatch.setattr(llm, "CLAUDE_CAP_USD", 0.60)
    monkeypatch.setenv("ATLAS_CLAUDE_CALL_ALLOWANCE_USD", "0.50")
    monkeypatch.setattr(providers, "_executable", lambda name: "/fake/claude")
    calls = []

    def no_run_cli(argv, **kwargs):
        calls.append(argv)
        raise AssertionError("model CLI must not start")

    monkeypatch.setattr(providers, "_run_cli", no_run_cli)

    def bad_auth(exe, cwd):
        raise providers.ProviderUnavailable("not logged in")

    monkeypatch.setattr(providers, "_claude_subscription_status", bad_auth)
    with pytest.raises(providers.ProviderUnavailable, match="not logged in"):
        providers.complete("opus", "system", "user")
    ledger = json.loads((tmp_path / "claude-ledger.json").read_text())
    assert ledger["usd"] == 0.0 and ledger["reservations"] == {} and calls == []

    _patch_local_claude(monkeypatch)

    def failing_run_cli(argv, **kwargs):
        calls.append(argv)
        return 1, "", "boom", 0.01

    monkeypatch.setattr(providers, "_run_cli", failing_run_cli)
    with pytest.raises(RuntimeError, match="boom") as raised:
        providers.complete("opus", "system", "user")
    assert raised.value.attempts == 1
    assert raised.value.usd_settled == 0.0
    assert raised.value.usd_reserved == pytest.approx(0.5)
    ledger = json.loads((tmp_path / "claude-ledger.json").read_text())
    reservations = list(ledger["reservations"].values())
    assert ledger["usd"] == 0.0 and len(reservations) == 1
    assert reservations[0]["status"] == "unreconciled" and reservations[0]["usd"] == pytest.approx(0.5)
    with pytest.raises(llm.BudgetExceeded, match="spent/reserved"):
        providers.complete("opus", "system", "user")


def test_claude_missing_total_cost_stays_unreconciled_in_provider_route(monkeypatch, tmp_path):
    _isolate_llm(monkeypatch, tmp_path)
    monkeypatch.setenv("ATLAS_CLAUDE_CALL_ALLOWANCE_USD", "0.50")
    _patch_local_claude(monkeypatch)
    events = [json.loads(line) for line in _claude_stream().splitlines()]
    del events[2]["total_cost_usd"]
    stdout = "\n".join(json.dumps(event) for event in events)
    monkeypatch.setattr(providers, "_run_cli", lambda argv, **kwargs: (0, stdout, "", 0.01))

    response = providers.complete("opus", "system", "user")
    assert response.json == {"ok": True}
    assert response.usd is None and response.usd_held == pytest.approx(0.5) and response.attempts == 1
    ledger = json.loads((tmp_path / "claude-ledger.json").read_text())
    reservation = next(iter(ledger["reservations"].values()))
    assert reservation["status"] == "unreconciled" and reservation["usd"] == pytest.approx(0.5)
    assert ledger["calls"] == 0 and ledger["usd"] == 0.0


def test_claude_provider_deadline_is_rechecked_after_auth_and_caps_the_prompt_timeout(monkeypatch, tmp_path):
    _isolate_llm(monkeypatch, tmp_path)
    _patch_local_claude(monkeypatch)
    now = [100.0]

    def slow_auth(exe, cwd):
        now[0] += 8.0
        return {}

    timeouts = []
    monkeypatch.setattr(providers, "_claude_subscription_status", slow_auth)
    monkeypatch.setattr(providers.time, "monotonic", lambda: now[0])

    def fake_run_cli(argv, **kwargs):
        timeouts.append(kwargs["timeout_s"])
        return 0, _claude_stream(), "", 0.01

    monkeypatch.setattr(providers, "_run_cli", fake_run_cli)
    response = providers.complete("opus", "system", "user", timeout_s=10)
    assert response.json == {"ok": True}
    assert timeouts == [pytest.approx(2.0)]


def test_claude_provider_deadline_expiry_before_prompt_releases_the_reservation(monkeypatch, tmp_path):
    _isolate_llm(monkeypatch, tmp_path)
    _patch_local_claude(monkeypatch)
    now = [100.0]

    def slow_auth(exe, cwd):
        now[0] += 11.0
        return {}

    monkeypatch.setattr(providers, "_claude_subscription_status", slow_auth)
    monkeypatch.setattr(providers.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(providers, "_run_cli",
                        lambda argv, **kwargs: pytest.fail("model CLI must not start after the deadline"))
    with pytest.raises(llm.CallTimedOut, match="before the prompt"):
        providers.complete("opus", "system", "user", timeout_s=10)
    ledger = json.loads((tmp_path / "claude-ledger.json").read_text())
    assert ledger["reservations"] == {}


def test_claude_process_init_failure_retries_once_and_then_succeeds(monkeypatch, tmp_path):
    _isolate_llm(monkeypatch, tmp_path)
    monkeypatch.setattr(providers.shutil, "which", lambda name: f"/fake/{name}")
    monkeypatch.setattr(providers.time, "sleep", lambda _s: None)
    cli_calls = []

    class FlakyProcess(_FakeProcess):
        def __init__(self, argv, **kwargs):
            super().__init__(argv, **kwargs)
            self.returncode = 0

        def communicate(self, input=None, timeout=None):
            super().communicate(input, timeout)
            if self.argv[1:] == ["auth", "status"]:
                return json.dumps({"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty"}), ""
            cli_calls.append(self.argv)
            if len(cli_calls) == 1:
                self.returncode = 3221225794
                return "", ""
            self.returncode = 0
            return _claude_stream(), ""

    monkeypatch.setattr(providers.subprocess, "Popen", FlakyProcess)
    r = providers.complete("opus", "system", "user", timeout_s=30)
    assert r.json == {"ok": True}
    assert len(cli_calls) == 2
    log = json.loads((tmp_path / "claude-ledger.json").read_text())["log"]
    assert len(log) == 1 and "unreconciled" not in log[0]


def test_claude_ordinary_cli_failure_does_not_retry(monkeypatch, tmp_path):
    _isolate_llm(monkeypatch, tmp_path)
    monkeypatch.setattr(providers.shutil, "which", lambda name: f"/fake/{name}")
    monkeypatch.setattr(providers.time, "sleep", lambda _s: None)
    cli_calls = []

    class FailingProcess(_FakeProcess):
        def communicate(self, input=None, timeout=None):
            super().communicate(input, timeout)
            if self.argv[1:] == ["auth", "status"]:
                return json.dumps({"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty"}), ""
            cli_calls.append(self.argv)
            self.returncode = 2
            return "", "model error"

    monkeypatch.setattr(providers.subprocess, "Popen", FailingProcess)
    with pytest.raises(RuntimeError, match="exit code 2"):
        providers.complete("opus", "system", "user", timeout_s=30)
    assert len(cli_calls) == 1


def _cursor_stream(result='{"ok": true}', key_source="login", extra_events=(), usage=None,
                   assistant_event=None, terminal_update=None, trailing_events=()):
    if usage is None:
        usage = {
            "inputTokens": 120,
            "outputTokens": 15,
            "cacheReadTokens": 40,
            "cacheWriteTokens": 10,
            "thinkingTokens": 7,
            "totalTokens": 135,
        }
    if assistant_event is None:
        assistant_event = {
            "type": "assistant",
            "message": {"role": "assistant", "content": [{"type": "text", "text": result}]},
        }
    terminal = {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "result": result,
        "usage": usage,
    }
    if terminal_update:
        terminal.update(terminal_update)
    events = [
        {"type": "system", "subtype": "init", "apiKeySource": key_source, "model": "Gemini 4 Neon"},
        {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": "hi"}]}},
        *extra_events,
        assistant_event,
        terminal,
        *trailing_events,
    ]
    return "\n".join(json.dumps(event) for event in events) + "\n"


def _cursor_events(**kwargs):
    return [json.loads(line) for line in _cursor_stream(**kwargs).splitlines()]


def _patch_cursor_process(monkeypatch, tmp_path, stdout, stderr="", returncode=0,
                          status_output="logged in as user@example.com\n", status_stderr="", status_returncode=0):
    monkeypatch.delenv("ATLAS_CURSOR_VERSION_DIR", raising=False)
    monkeypatch.delenv("ATLAS_CURSOR_BIN", raising=False)
    exe = tmp_path / "cursor-agent"
    exe.write_text("", encoding="utf-8")
    monkeypatch.setattr(
        providers.shutil, "which",
        lambda name: str(exe) if name == "cursor-agent" else None,
    )
    class CursorCalls(list):
        pass

    calls = CursorCalls()
    calls.status = []

    class CursorProcess(_FakeProcess):
        def communicate(self, input=None, timeout=None):
            super().communicate(input, timeout)
            self.cwd_entries = list(Path(self.kwargs["cwd"]).iterdir())
            if self.argv[-1] == "status":
                self.returncode = status_returncode
                calls.status.append(self)
                return status_output, status_stderr
            self.returncode = returncode
            calls.append(self)
            return stdout, stderr

    monkeypatch.setattr(providers.subprocess, "Popen", CursorProcess)
    return calls


def test_cursor_parse_model_spec_provider_aliases_and_validation():
    assert providers.parse_model_spec("cursor:gemini-4-neon@high") == providers.ModelSpec(
        "cursor", "gemini-4-neon", "high")
    assert providers.parse_model_spec("cursor_cli:gemini-4-hydrogen@low") == providers.ModelSpec(
        "cursor", "gemini-4-hydrogen", "low")
    assert providers.parse_model_spec("cursor-agent:gemini-4-neon") == providers.ModelSpec(
        "cursor", "gemini-4-neon")
    assert providers.parse_model_spec("neon") == providers.ModelSpec("antigravity", "gemini-4-neon")
    assert providers.parse_model_spec("hydrogen") == providers.ModelSpec("antigravity", "gemini-4-hydrogen")
    with pytest.raises(ValueError, match="cursor backend supports only"):
        providers.parse_model_spec("cursor:claude-opus-5-5")
    with pytest.raises(ValueError, match="unsupported cursor effort"):
        providers.parse_model_spec("cursor:gemini-4-neon@max")


def test_cursor_complete_audited_subscription(monkeypatch, tmp_path):
    monkeypatch.setenv("CURSOR_API_KEY", "secret-should-be-scrubbed")
    monkeypatch.setenv("OPENAI_API_KEY", "openai-secret-should-be-scrubbed")
    stdout = _cursor_stream(extra_events=[{"type": "thinking", "text": "step"}])
    calls = _patch_cursor_process(monkeypatch, tmp_path, stdout)

    response = providers.complete("cursor:gemini-4-neon@high", "sys", "usr", timeout_s=30)

    assert response.text == '{"ok": true}'
    assert response.json == {"ok": True}
    assert response.provider == "cursor"
    assert response.billing_mode == "subscription"
    assert response.model == "gemini-4-neon-high"
    assert response.usd == 0.0
    assert response.tokens == {
        "input": 120,
        "output": 15,
        "cached": 40,
        "total": 135,
        "cache_creation": 10,
        "thinking": 7,
    }
    proc = calls[0]
    cwd = proc.kwargs["cwd"]
    assert proc.argv == [
        str((tmp_path / "cursor-agent").resolve()), "-p", "--trust", "--model", "gemini-4-neon-high",
        "--mode", "ask", "--output-format", "stream-json", "--workspace", cwd,
    ]
    assert proc.cwd_entries == []
    assert "CURSOR_API_KEY" not in proc.kwargs["env"]
    assert "OPENAI_API_KEY" not in proc.kwargs["env"]
    assert "SYSTEM INSTRUCTIONS\nsys" in proc.input
    assert "USER REQUEST\nusr" in proc.input
    assert proc.input.endswith("\n")

    assert len(calls.status) == 1
    status = calls.status[0]
    assert status.argv == [str((tmp_path / "cursor-agent").resolve()), "status"]
    assert status.kwargs["cwd"] == cwd
    assert status.cwd_entries == []
    assert "CURSOR_API_KEY" not in status.kwargs["env"]
    assert "OPENAI_API_KEY" not in status.kwargs["env"]
    assert status.kwargs["env"] == proc.kwargs["env"]
    assert not Path(cwd).parent.exists()


@pytest.mark.parametrize(("status_output", "status_returncode"), [
    ("not logged in\n", 0),
    ("status unknown\n", 0),
    ("logged in, but the backend rejected status\n", 1),
])
def test_cursor_preflight_failure_blocks_prompt_dispatch(
    monkeypatch, tmp_path, status_output, status_returncode,
):
    calls = _patch_cursor_process(
        monkeypatch, tmp_path, _cursor_stream(), status_output=status_output,
        status_returncode=status_returncode,
    )
    with pytest.raises(providers.ProviderUnavailable, match="pre-flight login check failed") as raised:
        providers.complete("cursor:gemini-4-neon@medium", "sys", "usr", timeout_s=30)
    assert calls == []
    assert len(calls.status) == 1
    assert raised.value.attempts == 0
    assert raised.value.retryable is False
    status_cwd = Path(calls.status[0].kwargs["cwd"])
    assert not status_cwd.parent.exists()


def test_cursor_rejects_non_login_api_key_source(monkeypatch, tmp_path):
    _patch_cursor_process(monkeypatch, tmp_path, _cursor_stream(key_source="env"))
    with pytest.raises(providers.ProviderUnavailable, match="subscription login"):
        providers.complete("cursor:gemini-4-neon@medium", "sys", "usr", timeout_s=30)


@pytest.mark.parametrize("event_type", ["tool_call", "tool_use", "tool_result", "unexpected"])
def test_cursor_rejects_tool_and_unknown_event_types(monkeypatch, tmp_path, event_type):
    stdout = _cursor_stream(extra_events=[{"type": event_type, "name": "shell"}])
    _patch_cursor_process(monkeypatch, tmp_path, stdout)
    with pytest.raises(providers.ToolUseDetected, match="unaudited event type"):
        providers.complete("cursor:gemini-4-neon@medium", "sys", "usr", timeout_s=30)


@pytest.mark.parametrize("assistant_event", [
    {
        "type": "assistant",
        "message": {
            "role": "assistant",
            "tool_calls": [{"name": "shell"}],
            "content": [{"type": "text", "text": '{"ok": true}'}],
        },
    },
    {
        "type": "assistant",
        "message": {
            "role": "assistant",
            "toolCalls": [{"name": "shell"}],
            "content": [{"type": "text", "text": '{"ok": true}'}],
        },
    },
    {
        "type": "assistant",
        "message": {"role": "assistant", "content": [{"type": "tool_use", "name": "shell"}]},
    },
    {
        "type": "assistant",
        "message": {"role": "assistant", "content": [{"type": "text", "text": {"not": "a string"}}]},
    },
])
def test_cursor_rejects_unaudited_assistant_payloads(monkeypatch, tmp_path, assistant_event):
    _patch_cursor_process(monkeypatch, tmp_path, _cursor_stream(assistant_event=assistant_event))
    with pytest.raises(
        providers.ToolUseDetected,
        match="tool_calls|toolCalls|tool part type|disallowed part type|not a string",
    ):
        providers.complete("cursor:gemini-4-neon@medium", "sys", "usr", timeout_s=30)


def test_cursor_rejects_missing_duplicate_or_nonterminal_result():
    valid = _cursor_events()
    missing = valid[:-1]
    duplicate = valid[:-1] + [valid[-1], valid[-1]]
    nonterminal = valid + [{"type": "thinking", "text": "after the result"}]
    for events in (missing, duplicate, nonterminal):
        with pytest.raises(providers.ToolUseDetected, match="one terminal result"):
            providers._cursor_audited_answer(events)


def test_cursor_init_must_be_first_and_exactly_one():
    valid = _cursor_events()
    missing = valid[1:]
    with pytest.raises(providers.ProviderUnavailable, match="no system init"):
        providers._cursor_audited_answer(missing)

    late = [valid[1], valid[0], *valid[2:]]
    with pytest.raises(providers.ToolUseDetected, match="not the first stream event"):
        providers._cursor_audited_answer(late)

    duplicate = [valid[0], valid[0], *valid[1:]]
    conflicting = [valid[0], dict(valid[0], apiKeySource="env"), *valid[1:]]
    for events in (duplicate, conflicting):
        with pytest.raises(providers.ToolUseDetected, match="exactly one system init"):
            providers._cursor_audited_answer(events)


@pytest.mark.parametrize(
    "part_type",
    ["tool_use", "tool_result", "tool_call", "function_call", "mystery", None, ["tool_use"]],
)
def test_cursor_rejects_tool_and_unknown_content_blocks_in_user_events(part_type):
    events = _cursor_events()
    events[1]["message"]["content"] = [{"type": part_type, "text": "payload"}]
    with pytest.raises(providers.ToolUseDetected, match="tool part type|disallowed part type"):
        providers._cursor_audited_answer(events)


def test_cursor_rejects_tool_result_in_message_on_any_event_type():
    events = _cursor_events()
    events[0]["message"] = {
        "role": "system",
        "content": [{"type": "tool_result", "content": "observation"}],
    }
    with pytest.raises(providers.ToolUseDetected, match="tool_result"):
        providers._cursor_audited_answer(events)


def test_cursor_rejects_nested_content_blocks_anywhere_in_an_event():
    events = _cursor_events()
    events[-1]["metadata"] = {"nested": {"content": [{"type": "tool_result", "content": "observation"}]}}
    with pytest.raises(providers.ToolUseDetected, match="tool_result"):
        providers._cursor_audited_answer(events)


@pytest.mark.parametrize("subtype", [None, "done", "SUCCESS"])
def test_cursor_rejects_null_or_unknown_result_subtype_even_when_text_matches(subtype):
    events = _cursor_events()
    events[-1]["subtype"] = subtype
    with pytest.raises(providers.ToolUseDetected, match="explicitly report success"):
        providers._cursor_audited_answer(events)


def test_cursor_rejects_missing_result_subtype_even_when_text_matches():
    events = _cursor_events()
    del events[-1]["subtype"]
    with pytest.raises(providers.ToolUseDetected, match="explicitly report success"):
        providers._cursor_audited_answer(events)


@pytest.mark.parametrize("value", ["missing", None])
def test_cursor_terminal_result_requires_explicit_false_is_error(value):
    events = _cursor_events()
    if value == "missing":
        del events[-1]["is_error"]
    else:
        events[-1]["is_error"] = value
    with pytest.raises(providers.ToolUseDetected, match="explicitly report success"):
        providers._cursor_audited_answer(events)


def test_cursor_rejects_mismatched_or_empty_result_text(monkeypatch, tmp_path):
    mismatched = _cursor_stream(result='{"a": 1}', terminal_update={"result": '{"a": 2}'})
    _patch_cursor_process(monkeypatch, tmp_path, mismatched)
    with pytest.raises(providers.ToolUseDetected, match="does not match"):
        providers.complete("cursor:gemini-4-neon@medium", "sys", "usr", timeout_s=30)

    empty = _cursor_stream(result="", terminal_update={"result": ""})
    _patch_cursor_process(monkeypatch, tmp_path, empty)
    with pytest.raises(providers.ToolUseDetected, match="no assistant text"):
        providers.complete("cursor:gemini-4-neon@medium", "sys", "usr", timeout_s=30)


@pytest.mark.parametrize(("detail", "expected"), [
    ("HTTP 429 too many requests", providers.ProviderUnavailable),
    ("rate limit reached", providers.ProviderUnavailable),
    ("backend exploded", RuntimeError),
])
def test_cursor_error_events_use_cli_error_routing(monkeypatch, tmp_path, detail, expected):
    stdout = _cursor_stream(result=detail, terminal_update={"is_error": True, "subtype": "error"})
    _patch_cursor_process(monkeypatch, tmp_path, stdout)
    with pytest.raises(expected, match="cursor CLI failed"):
        providers.complete("cursor:gemini-4-neon@medium", "sys", "usr", timeout_s=30)


def test_cursor_rejects_malformed_stream_json(monkeypatch, tmp_path):
    _patch_cursor_process(monkeypatch, tmp_path, '{"type": "system"}\nnot json\n')
    with pytest.raises(providers.ToolUseDetected, match="malformed"):
        providers.complete("cursor:gemini-4-neon@medium", "sys", "usr", timeout_s=30)


def _patch_cursor_timeout(monkeypatch, partial_stdout="", partial_stderr=""):
    monkeypatch.delenv("ATLAS_CURSOR_VERSION_DIR", raising=False)
    monkeypatch.delenv("ATLAS_CURSOR_BIN", raising=False)
    monkeypatch.setattr(providers, "_cursor_command", lambda: ["/fake/cursor-agent"])
    runs = []

    def fake_run_cli(argv, **kwargs):
        runs.append((argv, kwargs))
        if argv[-1] == "status":
            return 0, "logged in as user@example.com\n", "", 0.01
        error = providers._CliTimedOut("cursor CLI timed out after 30s")
        error.stdout = partial_stdout
        error.stderr = partial_stderr
        raise error

    monkeypatch.setattr(providers, "_run_cli", fake_run_cli)
    return runs


def _assert_post_launch_error(error):
    assert error.attempts == 1
    assert error.unaudited is True
    assert error.retryable is False


def test_cursor_timeout_propagates_as_provider_unavailable(monkeypatch):
    runs = _patch_cursor_timeout(monkeypatch)
    with pytest.raises(providers._CliTimedOut, match="timed out") as raised:
        providers.complete("cursor:gemini-4-neon@medium", "sys", "usr", timeout_s=30)
    _assert_post_launch_error(raised.value)
    prompt_runs = [x for x in runs if x[0][-1] != "status"]
    assert len(prompt_runs) == 1
    prompt_cwd = Path(prompt_runs[0][1]["cwd"])
    assert not prompt_cwd.parent.exists()


def test_cursor_timeout_partial_tool_use_is_a_hard_error(monkeypatch):
    partial = _ndjson([
        {"type": "system", "subtype": "init", "apiKeySource": "login"},
        {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": "hi"}]}},
        {"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "tool_use", "name": "shell", "input": {"command": "cat answers"}},
        ]}},
    ]) + '{"type": "assistant"'
    _patch_cursor_timeout(monkeypatch, partial_stdout=partial)
    with pytest.raises(providers.ToolUseDetected, match="partial stream.*not tool-free") as raised:
        providers.complete("cursor:gemini-4-neon@medium", "sys", "usr", timeout_s=30)
    _assert_post_launch_error(raised.value)


def test_cursor_timeout_partial_non_login_init_is_a_hard_error(monkeypatch):
    partial = _ndjson([
        {"type": "system", "subtype": "init", "apiKeySource": "CURSOR_API_KEY"},
        {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": "hi"}]}},
    ])
    _patch_cursor_timeout(monkeypatch, partial_stdout=partial)
    with pytest.raises(providers.ProviderUnavailable, match="non-login apiKeySource") as raised:
        providers.complete("cursor:gemini-4-neon@medium", "sys", "usr", timeout_s=30)
    _assert_post_launch_error(raised.value)


@pytest.mark.parametrize("channel", ["event stdout", "plain stdout", "stderr"])
def test_cursor_timeout_partial_auth_or_quota_error_is_not_hidden(monkeypatch, channel):
    result_event = _ndjson([
        {"type": "system", "subtype": "init", "apiKeySource": "login"},
        {"type": "result", "subtype": "error", "is_error": True,
         "result": "HTTP 429 quota exhausted"},
    ])
    partial_stdout = ""
    partial_stderr = ""
    if channel == "event stdout":
        partial_stdout = result_event
    elif channel == "plain stdout":
        partial_stdout = "HTTP 429 quota exhausted\n"
    else:
        partial_stderr = "HTTP 429 quota exhausted"
    _patch_cursor_timeout(monkeypatch, partial_stdout=partial_stdout, partial_stderr=partial_stderr)
    with pytest.raises(providers.ProviderUnavailable, match="quota|429") as raised:
        providers.complete("cursor:gemini-4-neon@medium", "sys", "usr", timeout_s=30)
    _assert_post_launch_error(raised.value)


def test_run_cli_timeout_preserves_partial_stdout_stderr_and_audit_flags(monkeypatch):
    class TimeoutProcess(_FakeProcess):
        def communicate(self, input=None, timeout=None):
            self.communicate_calls = getattr(self, "communicate_calls", 0) + 1
            if self.communicate_calls == 1:
                raise subprocess.TimeoutExpired(
                    self.argv, timeout, output=b"partial \xff", stderr=b"err \xff",
                )
            return "stdout", "stderr"

    monkeypatch.setattr(providers.subprocess, "Popen", lambda argv, **kwargs: TimeoutProcess(argv, **kwargs))
    monkeypatch.setattr(providers, "_kill_process_tree", lambda proc: proc.kill())
    with pytest.raises(providers._CliTimedOut, match="timed out") as raised:
        providers._run_cli(["fake-cli"], timeout_s=0.01, label="fake CLI")
    error = raised.value
    assert error.stdout == "partial �stdout"
    assert error.stderr == "err �stderr"
    assert error.partial_stdout == error.stdout
    assert error.partial_stderr == error.stderr
    _assert_post_launch_error(error)


def test_claude_timeout_partial_tool_use_is_a_hard_error(monkeypatch, tmp_path):
    _isolate_llm(monkeypatch, tmp_path)
    _patch_local_claude(monkeypatch)
    partial = _ndjson([
        {"type": "system", "subtype": "init", "apiKeySource": "none"},
        {"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "tool_use", "name": "Read", "input": {"file_path": "answers"}},
        ]}},
    ])

    def fake_run_cli(argv, **kwargs):
        error = providers._CliTimedOut("claude CLI timed out after 30s")
        error.stdout = partial
        error.stderr = ""
        raise error

    monkeypatch.setattr(providers, "_run_cli", fake_run_cli)
    with pytest.raises(providers.ToolUseDetected, match="partial stream.*tool use") as raised:
        providers.complete("opus", "system", "user", timeout_s=30)
    _assert_post_launch_error(raised.value)
    ledger = json.loads((tmp_path / "claude-ledger.json").read_text())
    assert [r["status"] for r in ledger["reservations"].values()] == ["unreconciled"]


def test_claude_timeout_partial_api_key_source_is_a_hard_error(monkeypatch, tmp_path):
    _isolate_llm(monkeypatch, tmp_path)
    _patch_local_claude(monkeypatch)
    partial = _ndjson([
        {"type": "system", "subtype": "init", "apiKeySource": "ANTHROPIC_API_KEY"},
    ])

    def fake_run_cli(argv, **kwargs):
        error = providers._CliTimedOut("claude CLI timed out after 30s")
        error.stdout = partial
        error.stderr = ""
        raise error

    monkeypatch.setattr(providers, "_run_cli", fake_run_cli)
    with pytest.raises(providers.ProviderUnavailable, match="subscription billing") as raised:
        providers.complete("opus", "system", "user", timeout_s=30)
    _assert_post_launch_error(raised.value)


def test_cursor_version_dir_override_and_availability(monkeypatch, tmp_path):
    node_name = "node.exe" if os.name == "nt" else "node"
    node = tmp_path / node_name
    index = tmp_path / "index.js"
    node.write_text("", encoding="utf-8")
    index.write_text("", encoding="utf-8")
    monkeypatch.setenv("ATLAS_CURSOR_VERSION_DIR", str(tmp_path))
    monkeypatch.delenv("ATLAS_CURSOR_BIN", raising=False)
    monkeypatch.setattr(providers.shutil, "which", lambda name: None)

    assert providers._cursor_command() == [str(node.resolve()), str(index.resolve())]
    assert providers.available("cursor") is True


def test_cursor_relative_version_dir_resolves_to_absolute_paths(monkeypatch, tmp_path):
    node_name = "node.exe" if os.name == "nt" else "node"
    root = tmp_path / "cursor-version"
    root.mkdir()
    node = root / node_name
    index = root / "index.js"
    node.write_text("", encoding="utf-8")
    index.write_text("", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ATLAS_CURSOR_VERSION_DIR", "cursor-version")
    monkeypatch.delenv("ATLAS_CURSOR_BIN", raising=False)

    command = providers._cursor_command()
    assert command == [str(node.resolve()), str(index.resolve())]
    assert all(Path(part).is_absolute() for part in command)


def test_cursor_version_dir_missing_files_fails_closed(monkeypatch, tmp_path):
    monkeypatch.setenv("ATLAS_CURSOR_VERSION_DIR", str(tmp_path))
    monkeypatch.delenv("ATLAS_CURSOR_BIN", raising=False)
    monkeypatch.setattr(providers.shutil, "which", lambda name: None)

    with pytest.raises(providers.ProviderUnavailable, match="missing node/index.js"):
        providers._cursor_command()
    assert providers.available("cursor") is False


def test_cursor_version_dir_rejects_a_directory_instead_of_node_file(monkeypatch, tmp_path):
    node_name = "node.exe" if os.name == "nt" else "node"
    (tmp_path / node_name).mkdir()
    (tmp_path / "index.js").write_text("", encoding="utf-8")
    monkeypatch.setenv("ATLAS_CURSOR_VERSION_DIR", str(tmp_path))
    monkeypatch.delenv("ATLAS_CURSOR_BIN", raising=False)

    with pytest.raises(providers.ProviderUnavailable, match="missing node/index.js"):
        providers._cursor_command()
    assert providers.available("cursor") is False


def test_cursor_bin_override_must_resolve_to_a_file(monkeypatch, tmp_path):
    monkeypatch.delenv("ATLAS_CURSOR_VERSION_DIR", raising=False)
    monkeypatch.setenv("ATLAS_CURSOR_BIN", str(tmp_path))
    with pytest.raises(providers.ProviderUnavailable, match="ATLAS_CURSOR_BIN.*not a file"):
        providers._cursor_command()

    exe = tmp_path / "cursor-agent.cmd"
    exe.write_text("", encoding="utf-8")
    monkeypatch.setenv("ATLAS_CURSOR_BIN", str(exe))
    assert providers._cursor_command() == [str(exe.resolve())]


@pytest.mark.parametrize("exe", ["cursor-agent", "cursor-agent.cmd", "cursor-agent.exe"])
def test_cursor_available_with_known_cli_names_on_path(monkeypatch, tmp_path, exe):
    monkeypatch.delenv("ATLAS_CURSOR_VERSION_DIR", raising=False)
    monkeypatch.delenv("ATLAS_CURSOR_BIN", raising=False)
    path = tmp_path / exe
    path.write_text("", encoding="utf-8")
    monkeypatch.setattr(providers.shutil, "which", lambda name: str(path) if name == exe else None)
    assert providers._cursor_command() == [str(path.resolve())]
    assert providers.available("cursor") is True


def test_cursor_path_discovery_rejects_a_directory(monkeypatch, tmp_path):
    monkeypatch.delenv("ATLAS_CURSOR_VERSION_DIR", raising=False)
    monkeypatch.delenv("ATLAS_CURSOR_BIN", raising=False)
    directory = tmp_path / "cursor-agent"
    directory.mkdir()
    monkeypatch.setattr(
        providers.shutil, "which",
        lambda name: str(directory) if name == "cursor-agent" else None,
    )
    with pytest.raises(providers.ProviderUnavailable, match="not a file"):
        providers._cursor_command()
    assert providers.available("cursor") is False


def test_cursor_does_not_use_the_generic_agent_fallback(monkeypatch, tmp_path):
    monkeypatch.delenv("ATLAS_CURSOR_VERSION_DIR", raising=False)
    monkeypatch.delenv("ATLAS_CURSOR_BIN", raising=False)
    agent = tmp_path / "agent"
    agent.write_text("", encoding="utf-8")
    monkeypatch.setattr(providers.shutil, "which", lambda name: str(agent) if name == "agent" else None)
    assert providers.available("cursor") is False
    with pytest.raises(providers.ProviderUnavailable, match="not found on PATH"):
        providers._cursor_command()


def test_cursor_unavailable_without_version_dir_or_cli(monkeypatch):
    monkeypatch.delenv("ATLAS_CURSOR_VERSION_DIR", raising=False)
    monkeypatch.delenv("ATLAS_CURSOR_BIN", raising=False)
    monkeypatch.setattr(providers.shutil, "which", lambda name: None)
    assert providers.available("cursor") is False
    with pytest.raises(providers.ProviderUnavailable, match="not found on PATH"):
        providers._cursor_command()


def _isolate_anthropic(monkeypatch, tmp_path, key="anthropic-test-key"):
    ledger = tmp_path / "anthropic-ledger.json"
    monkeypatch.setattr(providers, "ANTHROPIC_LEDGER", ledger)
    monkeypatch.setattr(providers, "ANTHROPIC_CAP_USD", 35.0)
    monkeypatch.delenv("ATLAS_ANTHROPIC_LEDGER", raising=False)
    monkeypatch.delenv("ATLAS_ANTHROPIC_CAP_USD", raising=False)
    key_file = tmp_path / "anthropic.key"
    if key is not None:
        key_file.write_text(f"  {key}\n", encoding="utf-8")
    monkeypatch.setenv("ATLAS_ANTHROPIC_KEY_FILE", str(key_file))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    return key_file, ledger


def _anthropic_usage(input_tokens=10, cache_write=0, cache_read=0, output_tokens=2):
    return {
        "input_tokens": input_tokens,
        "cache_creation_input_tokens": cache_write,
        "cache_read_input_tokens": cache_read,
        "output_tokens": output_tokens,
    }


def _anthropic_body(text='{"ok": true}', usage=None, content=None, **updates):
    if usage is None:
        usage = _anthropic_usage()
    if content is None:
        content = [{"type": "text", "text": text}]
    body = {
        "type": "message",
        "role": "assistant",
        "model": "claude-sonnet-5-5",
        "id": "msg_test",
        "content": content,
        "usage": usage,
        "stop_reason": "end_turn",
    }
    body.update(updates)
    return body


class _FakeAnthropicResponse:
    def __init__(self, body, status=200):
        self.status = status
        self.body = json.dumps(body).encode("utf-8") if isinstance(body, dict) else body
        self.closed = False

    def getcode(self):
        return self.status

    def read(self):
        return self.body

    def close(self):
        self.closed = True


def _patch_anthropic_transport(monkeypatch, body=None, *, status=200, error=None):
    calls = []

    def fake_urlopen(request, timeout_s):
        calls.append((request, timeout_s))
        if error is not None:
            raise error
        return _FakeAnthropicResponse(body if body is not None else _anthropic_body(), status)

    monkeypatch.setattr(providers, "_anthropic_urlopen", fake_urlopen)
    return calls


def _request_payload_and_headers(request):
    payload = json.loads(request.data.decode("utf-8"))
    headers = {name.lower(): value for name, value in request.header_items()}
    return payload, headers


def _assert_no_tool_keys(value):
    if isinstance(value, dict):
        assert "tools" not in value
        assert "tool_choice" not in value
        for child in value.values():
            _assert_no_tool_keys(child)
    elif isinstance(value, list):
        for child in value:
            _assert_no_tool_keys(child)


def test_anthropic_parse_model_spec_provider_prefixes_aliases_and_haiku():
    assert providers.parse_model_spec("anthropic:claude-opus-5-5") == providers.ModelSpec(
        "anthropic", "claude-opus-5-5")
    assert providers.parse_model_spec("anthropic_api:claude-sonnet-5-5@medium") == providers.ModelSpec(
        "anthropic", "claude-sonnet-5-5", "medium")
    assert providers.parse_model_spec("anthropic:claude-haiku-5-5@low") == providers.ModelSpec(
        "anthropic", "claude-haiku-5-5", "low")
    assert providers.parse_model_spec("opus-api") == providers.ModelSpec("anthropic", "claude-opus-5-5")
    assert providers.parse_model_spec("sonnet-api") == providers.ModelSpec("anthropic", "claude-sonnet-5-5")
    assert providers.parse_model_spec("opus") == providers.ModelSpec("claude", "claude-opus-5-5")
    assert providers.parse_model_spec("sonnet") == providers.ModelSpec("claude", "claude-sonnet-5-5")


@pytest.mark.parametrize("bad", [
    "anthropic:gpt-6.1-sol",
    "anthropic:claude-opus-4-6",
    "anthropic:claude-opus-5-5@xhigh",
    "anthropic:claude-sonnet-5-5@maximum",
    "anthropic_api:claude-haiku-5-5@fast",
])
def test_anthropic_rejects_unknown_models_and_efforts(bad):
    with pytest.raises(ValueError):
        providers.parse_model_spec(bad)


def test_anthropic_direct_model_spec_rejects_invalid_effort():
    with pytest.raises(ValueError, match="unsupported anthropic effort"):
        providers.parse_model_spec(providers.ModelSpec("anthropic", "claude-opus-5-5", "MEDIUM"))
    assert providers.parse_model_spec(providers.ModelSpec("anthropic", "claude-opus-5-5", "high")).effort == "high"


def test_anthropic_key_file_precedence_env_fallback_and_availability(monkeypatch, tmp_path):
    key_file, _ = _isolate_anthropic(monkeypatch, tmp_path, key="file-key")
    default_file = tmp_path / "default-anthropic.key"
    default_file.write_text("default-key\n", encoding="utf-8")
    monkeypatch.setattr(providers, "ANTHROPIC_KEY_FILE", default_file)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "env-key")

    assert providers._anthropic_key() == "file-key"
    assert providers.provider_available("anthropic:claude-opus-5-5") is True
    assert providers.provider_available("sonnet-api") is True
    assert providers.available("anthropic") is True
    assert providers.provider_available("anthropic:not-a-model") is False

    monkeypatch.delenv("ATLAS_ANTHROPIC_KEY_FILE")
    assert providers._anthropic_key() == "default-key"
    default_file.unlink()
    assert providers._anthropic_key() == "env-key"

    key_file.write_text(" \n\t", encoding="utf-8")
    monkeypatch.setenv("ATLAS_ANTHROPIC_KEY_FILE", str(key_file))
    assert providers.provider_available("anthropic:claude-opus-5-5") is False
    assert providers.available("anthropic") is False
    with pytest.raises(providers.ProviderUnavailable, match="empty"):
        providers._anthropic_key()


def test_anthropic_missing_key_fails_closed_before_http(monkeypatch, tmp_path):
    _isolate_anthropic(monkeypatch, tmp_path, key=None)
    calls = _patch_anthropic_transport(monkeypatch)
    with pytest.raises(providers.ProviderUnavailable, match="key is missing"):
        providers.complete("sonnet-api", "system", "prompt")
    assert calls == []


def test_anthropic_malformed_key_fails_closed_without_exposing_it(monkeypatch, tmp_path):
    key_file, _ = _isolate_anthropic(monkeypatch, tmp_path, key=None)
    key_file.write_text("first-line\nsecond-line", encoding="utf-8")
    calls = _patch_anthropic_transport(monkeypatch)
    with pytest.raises(providers.ProviderUnavailable, match="malformed") as raised:
        providers.complete("sonnet-api", "system", "prompt")
    assert "first-line" not in str(raised.value)
    assert "second-line" not in str(raised.value)
    assert providers.provider_available("sonnet-api") is False
    assert calls == []


def test_anthropic_payload_cache_control_headers_zero_tools_and_exact_accounting(monkeypatch, tmp_path):
    key = "sk-ant-test-secret"
    _, ledger = _isolate_anthropic(monkeypatch, tmp_path, key=key)
    usage = _anthropic_usage(input_tokens=1000, cache_write=200, cache_read=300, output_tokens=20)
    body = _anthropic_body(usage=usage)
    calls = _patch_anthropic_transport(monkeypatch, body)

    response = providers.complete(
        "anthropic_api:claude-sonnet-5-5@medium",
        "cache this system prompt",
        "answer the user",
        json_schema={"type": "object"},
        timeout_s=7,
        max_output_tokens=123,
    )

    assert len(calls) == 1
    request, timeout_s = calls[0]
    assert 0 < timeout_s <= 7
    assert request.full_url == "https://api.anthropic.com/v1/messages"
    payload, headers = _request_payload_and_headers(request)
    assert headers["x-api-key"] == key
    assert headers["anthropic-version"] == "2023-06-01"
    assert headers["content-type"] == "application/json"
    assert key not in request.data.decode("utf-8")
    assert payload["model"] == "claude-sonnet-5-5"
    assert payload["max_tokens"] == 123
    assert payload["messages"] == [{"role": "user", "content": "answer the user"}]
    assert payload["system"] == [
        {"type": "text", "text": "cache this system prompt", "cache_control": {"type": "ephemeral"}}
    ]
    assert payload["output_config"] == {"effort": "medium"}
    _assert_no_tool_keys(payload)

    expected_usd = (1000 * 2.0 + 200 * 2.5 + 300 * 0.10 + 20 * 10.0) / 1e6
    assert isinstance(response, providers.ProviderResult)
    assert response.text == '{"ok": true}'
    assert response.json == {"ok": True}
    assert response.provider == "anthropic"
    assert response.billing_mode == "api"
    assert response.model == "claude-sonnet-5-5"
    assert response.usd == pytest.approx(expected_usd)
    assert response.usd_held == 0.0
    assert response.attempts == 1
    assert response.tokens == {"input": 1000, "cache_write": 200, "cache_read": 300, "output": 20}

    saved = json.loads(ledger.read_text(encoding="utf-8"))
    assert saved["reservations"] == {}
    assert len(saved["calls"]) == 1
    call = saved["calls"][0]
    assert call["usd"] == pytest.approx(expected_usd)
    assert call["input_tokens"] == 1000
    assert call["cache_write_tokens"] == 200
    assert call["cache_read_tokens"] == 300
    assert call["output_tokens"] == 20


def test_anthropic_text_blocks_concatenate_and_thinking_is_ignored():
    body = _anthropic_body(content=[
        {"type": "thinking", "thinking": "hidden"},
        {"type": "text", "text": "first"},
        {"type": "text", "text": " second"},
    ])
    assert providers._anthropic_message_text(body) == "first second"


@pytest.mark.parametrize("content", [
    [{"type": "mystery", "text": "x"}],
    [{"type": "text", "text": "   "}],
    [{"type": "text", "text": {"not": "a string"}}],
    ["not-a-dict"],
])
def test_anthropic_strict_response_content_validation_rejects_bad_blocks(content):
    with pytest.raises(RuntimeError):
        providers._anthropic_message_text(_anthropic_body(content=content))
    with pytest.raises(RuntimeError):
        providers._anthropic_message_text(_anthropic_body(type="not-message"))


def test_anthropic_budget_cap_raises_before_http_and_does_not_create_reservation(monkeypatch, tmp_path):
    _, ledger = _isolate_anthropic(monkeypatch, tmp_path)
    monkeypatch.setattr(providers, "ANTHROPIC_CAP_USD", 0.000001)
    calls = _patch_anthropic_transport(monkeypatch)

    with pytest.raises(llm.BudgetExceeded, match="worst case.*would pass cap"):
        providers.complete("opus-api", "system", "prompt")
    assert calls == []
    assert not ledger.exists()


def test_anthropic_tool_use_is_rejected_after_actual_spend_is_reconciled(monkeypatch, tmp_path):
    _, ledger = _isolate_anthropic(monkeypatch, tmp_path)
    usage = _anthropic_usage(input_tokens=100, cache_write=20, cache_read=30, output_tokens=4)
    body = _anthropic_body(
        usage=usage,
        content=[
            {"type": "text", "text": "partial"},
            {"type": "tool_use", "name": "shell", "input": {"command": "bad"}},
        ],
    )
    calls = _patch_anthropic_transport(monkeypatch, body)

    with pytest.raises(providers.ToolUseDetected, match="tool_use") as raised:
        providers.complete("sonnet-api", "system", "prompt")
    assert len(calls) == 1
    expected_usd = (100 * 2.0 + 20 * 2.5 + 30 * 0.10 + 4 * 10.0) / 1e6
    assert raised.value.usd_settled == pytest.approx(expected_usd)
    assert raised.value.usd_held == 0.0
    saved = json.loads(ledger.read_text(encoding="utf-8"))
    assert saved["reservations"] == {}
    assert len(saved["calls"]) == 1
    assert saved["calls"][0]["usd"] == pytest.approx(expected_usd)


def test_anthropic_timeout_holds_worst_case_and_raises_call_timed_out(monkeypatch, tmp_path):
    key = "timeout-secret-key"
    _, ledger = _isolate_anthropic(monkeypatch, tmp_path, key=key)
    system = "system"
    prompt = "prompt"
    est_input = providers._anthropic_input_token_upper_bound(system, prompt)
    worst = providers._anthropic_worst_cost("claude-opus-5-5", est_input, 4096)
    monkeypatch.setattr(providers, "ANTHROPIC_CAP_USD", worst)
    calls = _patch_anthropic_transport(monkeypatch, error=TimeoutError(f"timed out with {key}"))

    with pytest.raises(llm.CallTimedOut, match="worst-case spend is held") as raised:
        providers.complete("opus-api", system, prompt)
    error = raised.value
    assert error.attempts == 1
    assert error.usd_held == pytest.approx(worst)
    assert error.usd_reserved == pytest.approx(worst)
    assert error.retryable is True
    assert key not in str(error)
    assert error.__cause__ is None
    assert error.__suppress_context__ is True
    assert len(calls) == 1

    saved = json.loads(ledger.read_text(encoding="utf-8"))
    assert saved["calls"] == []
    reservation_items = list(saved["reservations"].items())
    assert len(reservation_items) == 1
    reservation_id, reservation = reservation_items[0]
    assert reservation["status"] == "unreconciled"
    assert reservation["usd"] == pytest.approx(worst)

    with pytest.raises(llm.BudgetExceeded, match="spent/reserved"):
        providers.complete("opus-api", system, prompt)
    assert len(calls) == 1

    providers.reconcile_anthropic_reservation(reservation_id, 0.001)
    saved = json.loads(ledger.read_text(encoding="utf-8"))
    assert saved["reservations"] == {}
    assert saved["calls"][0]["status"] == "reconciled"
    assert saved["calls"][0]["usd"] == pytest.approx(0.001)
    assert saved["calls"][0]["reconciled_from"] == reservation_id


def test_anthropic_unexpected_transport_error_is_scrubbed_and_held(monkeypatch, tmp_path):
    key = "transport-secret-key"
    _, ledger = _isolate_anthropic(monkeypatch, tmp_path, key=key)
    _patch_anthropic_transport(monkeypatch, error=RuntimeError(f"boom with {key}"))

    with pytest.raises(llm.CallFailed, match="transport failed") as raised:
        providers.complete("sonnet-api", "system", "prompt")
    error = raised.value
    assert key not in str(error)
    assert error.attempts == 1
    assert error.usd_held > 0
    assert error.retryable is False
    saved = json.loads(ledger.read_text(encoding="utf-8"))
    reservation = next(iter(saved["reservations"].values()))
    assert reservation["status"] == "unreconciled"
    assert key not in json.dumps(saved)


def test_anthropic_definitive_pre_send_network_error_releases_reservation(monkeypatch, tmp_path):
    _, ledger = _isolate_anthropic(monkeypatch, tmp_path)
    network_error = urllib.error.URLError(ConnectionRefusedError("connection refused"))
    _patch_anthropic_transport(monkeypatch, error=network_error)

    with pytest.raises(providers.ProviderUnavailable, match="could not be reached") as raised:
        providers.complete("sonnet-api", "system", "prompt")
    assert raised.value.attempts == 0
    assert raised.value.usd_held == 0.0
    assert raised.value.retryable is True
    saved = json.loads(ledger.read_text(encoding="utf-8"))
    assert saved["calls"] == []
    assert saved["reservations"] == {}


@pytest.mark.parametrize("status", [400, 401, 403, 404])
def test_anthropic_definitive_4xx_errors_release_reservation_and_never_expose_key(
    monkeypatch, tmp_path, status,
):
    key = f"secret-key-{status}"
    _, ledger = _isolate_anthropic(monkeypatch, tmp_path, key=key)
    response_body = json.dumps({"error": {"message": f"echoes {key} back"}}).encode("utf-8")
    http_error = urllib.error.HTTPError(
        "https://api.anthropic.com/v1/messages", status, "auth failed", None, io.BytesIO(response_body)
    )
    calls = _patch_anthropic_transport(monkeypatch, error=http_error)

    with pytest.raises(providers.ProviderUnavailable, match=f"HTTP {status}") as raised:
        providers.complete("sonnet-api", "system", "prompt")
    error = raised.value
    assert error.status_code == status
    assert error.retryable is False
    assert key not in str(error)
    assert error.__cause__ is None
    assert error.__suppress_context__ is True
    assert len(calls) == 1
    saved = json.loads(ledger.read_text(encoding="utf-8"))
    assert saved["calls"] == []
    assert saved["reservations"] == {}


def test_anthropic_429_is_rate_limited_and_releases_reservation(monkeypatch, tmp_path):
    _, ledger = _isolate_anthropic(monkeypatch, tmp_path)
    http_error = urllib.error.HTTPError(
        "https://api.anthropic.com/v1/messages", 429, "rate limited", None, io.BytesIO(b"rate limited")
    )
    _patch_anthropic_transport(monkeypatch, error=http_error)

    with pytest.raises(providers.ProviderUnavailable, match="HTTP 429") as raised:
        providers.complete("sonnet-api", "system", "prompt")
    assert raised.value.status_code == 429
    assert raised.value.retryable is True
    saved = json.loads(ledger.read_text(encoding="utf-8"))
    assert saved["calls"] == []
    assert saved["reservations"] == {}


def test_anthropic_529_is_rate_limited_and_holds_the_unknown_charge(monkeypatch, tmp_path):
    _, ledger = _isolate_anthropic(monkeypatch, tmp_path)
    http_error = urllib.error.HTTPError(
        "https://api.anthropic.com/v1/messages", 529, "overloaded", None, io.BytesIO(b"overloaded")
    )
    _patch_anthropic_transport(monkeypatch, error=http_error)

    with pytest.raises(providers.ProviderUnavailable, match="HTTP 529") as raised:
        providers.complete("sonnet-api", "system", "prompt")
    assert raised.value.status_code == 529
    assert raised.value.retryable is True
    assert raised.value.usd_held > 0
    saved = json.loads(ledger.read_text(encoding="utf-8"))
    assert saved["calls"] == []
    reservation = next(iter(saved["reservations"].values()))
    assert reservation["status"] == "unreconciled"
    assert reservation["usd"] == pytest.approx(raised.value.usd_held)


def test_anthropic_tool_use_still_wins_when_usage_is_unpriceable(monkeypatch, tmp_path):
    _, ledger = _isolate_anthropic(monkeypatch, tmp_path)
    usage = _anthropic_usage()
    del usage["output_tokens"]
    body = _anthropic_body(
        usage=usage,
        content=[{"type": "server_tool_use", "name": "web_search", "input": {}}],
    )
    _patch_anthropic_transport(monkeypatch, body)

    with pytest.raises(providers.ToolUseDetected, match="server_tool_use") as raised:
        providers.complete("sonnet-api", "system", "prompt")
    assert raised.value.usd_held > 0
    saved = json.loads(ledger.read_text(encoding="utf-8"))
    assert saved["calls"] == []
    assert next(iter(saved["reservations"].values()))["status"] == "unreconciled"


def test_anthropic_success_without_valid_usage_holds_worst_case(monkeypatch, tmp_path):
    _, ledger = _isolate_anthropic(monkeypatch, tmp_path)
    usage = _anthropic_usage()
    del usage["output_tokens"]
    _patch_anthropic_transport(monkeypatch, _anthropic_body(usage=usage))

    with pytest.raises(RuntimeError, match="without priceable usage") as raised:
        providers.complete("sonnet-api", "system", "prompt")
    assert raised.value.attempts == 1
    assert raised.value.usd_held > 0
    saved = json.loads(ledger.read_text(encoding="utf-8"))
    assert saved["calls"] == []
    reservation = next(iter(saved["reservations"].values()))
    assert reservation["status"] == "unreconciled"
    assert reservation["usd"] == pytest.approx(raised.value.usd_held)


def test_anthropic_parallel_reservations_are_atomic_under_the_cap(monkeypatch, tmp_path):
    import threading

    _, ledger = _isolate_anthropic(monkeypatch, tmp_path)
    system = "system"
    prompt = "prompt"
    est_input = providers._anthropic_input_token_upper_bound(system, prompt)
    worst = providers._anthropic_worst_cost("claude-sonnet-5-5", est_input, 4096)
    monkeypatch.setattr(providers, "ANTHROPIC_CAP_USD", worst * 1.5)
    entered = threading.Event()
    release = threading.Event()
    calls = []
    box = {}

    def fake_urlopen(request, timeout_s):
        calls.append((request, timeout_s))
        entered.set()
        assert release.wait(3)
        return _FakeAnthropicResponse(_anthropic_body())

    def first_call():
        try:
            box["response"] = providers.complete("sonnet-api", system, prompt)
        except BaseException as e:  # noqa: BLE001 - asserted in the main thread
            box["error"] = e

    monkeypatch.setattr(providers, "_anthropic_urlopen", fake_urlopen)
    thread = threading.Thread(target=first_call)
    thread.start()
    assert entered.wait(2)
    with pytest.raises(llm.BudgetExceeded, match="spent/reserved"):
        providers.complete("sonnet-api", system, prompt)
    assert len(calls) == 1
    release.set()
    thread.join(3)
    assert not thread.is_alive()
    assert "error" not in box
    assert box["response"].provider == "anthropic"
    saved = json.loads(ledger.read_text(encoding="utf-8"))
    assert len(saved["calls"]) == 1
    assert saved["reservations"] == {}


@pytest.mark.parametrize("bad_max_output", [0, -1, True, "128", 128001])
def test_anthropic_max_output_tokens_is_a_bounded_int(monkeypatch, tmp_path, bad_max_output):
    _isolate_anthropic(monkeypatch, tmp_path)
    calls = _patch_anthropic_transport(monkeypatch)
    with pytest.raises(ValueError, match="max_output_tokens"):
        providers.complete("sonnet-api", "system", "prompt", max_output_tokens=bad_max_output)
    assert calls == []


def test_anthropic_endpoint_is_not_controlled_by_arbitrary_environment(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://example.invalid/")
    monkeypatch.setenv("ATLAS_ANTHROPIC_BASE_URL", "http://example.invalid/")
    assert providers._anthropic_api_url() == "https://api.anthropic.com/v1/messages"
    monkeypatch.setattr(providers, "_anthropic_api_url", lambda: "http://127.0.0.1:9/v1/messages")
    assert providers._anthropic_api_url() == "http://127.0.0.1:9/v1/messages"



# Astra round-2 provider hardening regressions.


def test_fallback_is_never_used_for_tool_use_budget_unaudited_or_nonretryable(monkeypatch):
    cases = [
        providers.ToolUseDetected("tool use"),
        llm.BudgetExceeded("budget"),
        providers.ProviderUnavailable("timeout"),
        providers.ProviderUnavailable("timeout"),
    ]
    cases[2].unaudited = True
    cases[3].retryable = False
    for error in cases:
        fallback_calls = []

        def primary(spec, system, prompt, schema, timeout_s, error=error):
            raise error

        def fallback(spec, system, prompt, schema, timeout_s):
            fallback_calls.append(1)
            raise AssertionError("fallback must not run")

        monkeypatch.setattr(providers, "_complete_devin", primary)
        monkeypatch.setattr(providers, "_complete_openai", fallback)
        with pytest.raises(type(error)):
            providers.complete("devin:swe-2-1-medium", "system", "user", fallback="sol")
        assert fallback_calls == []


def test_fallback_success_carries_primary_attempts_usd_and_held_spend(monkeypatch):
    def primary(spec, system, prompt, schema, timeout_s):
        error = providers.ProviderUnavailable("primary rate limited")
        error.attempts = 2
        error.usd_settled = 0.125
        error.usd_reserved = 0.3
        raise error

    def fallback(spec, system, prompt, schema, timeout_s):
        response = providers.LLMResponse(
            '{"ok": true}', {"ok": True}, "openai", "api", spec.model, 0.1, 0.25, None,
        )
        response.attempts = 1
        response.usd_held = 0.4
        return response

    monkeypatch.setattr(providers, "_complete_devin", primary)
    monkeypatch.setattr(providers, "_complete_openai", fallback)
    response = providers.complete("devin:swe-2-1-medium", "system", "user", fallback="sol")
    assert response.fallback_from == "devin:swe-2-1-medium"
    assert response.attempts == 3
    assert response.usd == pytest.approx(0.375)
    assert response.usd_held == pytest.approx(0.7)


def test_openai_provider_passes_max_attempts_to_llm_transport(monkeypatch):
    seen = []

    def fake_call(model, system, user, **kw):
        seen.append(kw)
        return {"text": "{}", "json": {}, "usd": 0.0, "latency_s": 0.0, "usage": {}, "attempts": 1}

    monkeypatch.setattr(llm, "call", fake_call)
    providers.complete("sol", "system", "user", max_attempts=2)
    assert seen[0]["max_attempts"] == 2
    providers.call("sol", "system", "user", max_attempts=1)
    assert seen[1]["max_attempts"] == 1


@pytest.mark.parametrize("bad", [0, -1, True, 1.5, "2"])
def test_complete_and_llm_reject_invalid_max_attempts(monkeypatch, tmp_path, bad):
    monkeypatch.setattr(llm, "LEDGER", tmp_path / "ledger.json")
    with pytest.raises((TypeError, ValueError)):
        providers.complete("sol", "system", "user", max_attempts=bad)
    with pytest.raises((TypeError, ValueError)):
        llm.call("gpt-6-luna", "", "json", max_attempts=bad)


def test_llm_max_attempts_caps_openai_internal_retries(monkeypatch, tmp_path):
    monkeypatch.setattr(llm, "LEDGER", tmp_path / "ledger.json")
    monkeypatch.setattr(llm, "CAP_USD", 100.0)
    monkeypatch.setattr(llm, "_key", lambda: "key")
    monkeypatch.setattr(llm.time, "sleep", lambda _s: None)
    posts = []

    class RateLimited:
        status_code = 429
        text = "rate limit"

    monkeypatch.setattr(llm.httpx, "post", lambda *a, **k: posts.append(1) or RateLimited())
    with pytest.raises(llm.CallFailed):
        llm.call("gpt-6-luna", "", "json", retries=5, max_attempts=2, max_out=1)
    assert len(posts) == 2


def test_devin_max_attempts_one_blocks_internal_retry(monkeypatch):
    monkeypatch.setattr(providers.shutil, "which", lambda name: f"/fake/{name}")
    monkeypatch.setattr(providers, "_kill_process_tree", lambda proc: proc.kill())
    made = []

    class TimeoutProcess(_FakeProcess):
        def communicate(self, input=None, timeout=None):
            self.calls = getattr(self, "calls", 0) + 1
            if self.calls == 1:
                Path(self.argv[self.argv.index("--export") + 1]).write_text(
                    json.dumps(_ok_devin_export()), encoding="utf-8")
            raise subprocess.TimeoutExpired(self.argv, timeout)

    def popen(argv, **kwargs):
        proc = TimeoutProcess(argv, **kwargs)
        made.append(proc)
        return proc

    monkeypatch.setattr(providers.subprocess, "Popen", popen)
    with pytest.raises(providers.ProviderUnavailable, match="timed out") as raised:
        providers.complete("devin:swe-2-1-medium", "system", "user", timeout_s=30, max_attempts=1)
    assert len(made) == 1
    assert raised.value.attempts == 1
    assert raised.value.unaudited is True
    assert raised.value.retryable is False


def test_cursor_post_launch_audit_failure_attempt_floor(monkeypatch, tmp_path):
    mismatched = _cursor_stream(result='{"a": 1}', terminal_update={"result": '{"a": 2}'})
    _patch_cursor_process(monkeypatch, tmp_path, mismatched)
    with pytest.raises(providers.ToolUseDetected, match="does not match") as raised:
        providers.complete("cursor:gemini-4-neon@medium", "sys", "usr", timeout_s=30)
    assert raised.value.attempts == 1


def test_devin_post_launch_missing_export_failure_attempt_floor(monkeypatch):
    monkeypatch.setattr(providers.shutil, "which", lambda name: f"/fake/{name}")
    monkeypatch.setattr(providers.subprocess, "Popen", lambda argv, **kwargs: _FakeProcess(argv, **kwargs))
    with pytest.raises(providers.ToolUseDetected, match="cannot prove no tool use") as raised:
        providers.complete("devin:swe-2-1-medium", "system", "user")
    assert raised.value.attempts == 1


def _valid_anthropic_ledger_data():
    return {
        "provider": "anthropic_api",
        "ledger_version": 1,
        "cap_usd": 35.0,
        "prices": {model: dict(price) for model, price in providers.ANTHROPIC_API_PRICES.items()},
        "calls": [],
        "reservations": {},
    }


def _write_valid_anthropic_ledger(path, **updates):
    data = _valid_anthropic_ledger_data()
    data.update(updates)
    path.write_text(json.dumps(data), encoding="utf-8")
    return data


def test_anthropic_new_ledger_is_tagged_with_strict_identity(monkeypatch, tmp_path):
    _, ledger = _isolate_anthropic(monkeypatch, tmp_path)
    _patch_anthropic_transport(monkeypatch, _anthropic_body())
    providers.complete("sonnet-api", "system", "prompt")
    saved = json.loads(ledger.read_text(encoding="utf-8"))
    assert saved["provider"] == "anthropic_api"
    assert saved["ledger_version"] == 1


def test_anthropic_existing_ledger_without_provider_identity_fails_closed(monkeypatch, tmp_path):
    _, ledger = _isolate_anthropic(monkeypatch, tmp_path)
    ledger.write_text(json.dumps({"cap_usd": 35.0, "prices": {}, "calls": [], "reservations": {}}), encoding="utf-8")
    calls = _patch_anthropic_transport(monkeypatch)
    with pytest.raises(llm.BudgetExceeded, match="provider identity"):
        providers.complete("sonnet-api", "system", "prompt")
    assert calls == []


def test_anthropic_rejects_openai_or_claude_shaped_ledgers(monkeypatch, tmp_path):
    _, ledger = _isolate_anthropic(monkeypatch, tmp_path)
    _write_valid_anthropic_ledger(ledger, prices=dict(llm.PRICES))
    with pytest.raises(llm.BudgetExceeded, match="OpenAI"):
        providers.complete("sonnet-api", "system", "prompt")

    _write_valid_anthropic_ledger(ledger, usd=0.0, log=[])
    with pytest.raises(llm.BudgetExceeded, match="Claude CLI"):
        providers.complete("sonnet-api", "system", "prompt")


@pytest.mark.parametrize("family", ["openai", "claude"])
def test_anthropic_ledger_path_collision_with_other_ledgers_fails_closed(monkeypatch, tmp_path, family):
    _, ledger = _isolate_anthropic(monkeypatch, tmp_path)
    if family == "openai":
        monkeypatch.setattr(llm, "LEDGER", ledger)
    else:
        monkeypatch.setattr(llm, "CLAUDE_LEDGER", ledger)
    calls = _patch_anthropic_transport(monkeypatch)
    with pytest.raises(llm.BudgetExceeded, match="collides"):
        providers.complete("sonnet-api", "system", "prompt")
    assert calls == []


@pytest.mark.parametrize("bad_usd", [None, "0.1", True, -0.1, float("nan"), float("inf")])
@pytest.mark.parametrize("collection", ["calls", "reservations"])
def test_anthropic_ledger_rejects_invalid_usd_entries(monkeypatch, tmp_path, collection, bad_usd):
    _, ledger = _isolate_anthropic(monkeypatch, tmp_path)
    if collection == "calls":
        _write_valid_anthropic_ledger(ledger, calls=[{"usd": bad_usd}])
    else:
        _write_valid_anthropic_ledger(ledger, reservations={"rid": {"usd": bad_usd, "status": "reserved"}})
    with pytest.raises(llm.BudgetExceeded, match="usd"):
        providers.complete("sonnet-api", "system", "prompt")


@pytest.mark.parametrize("bad_cap", [None, "35", True, -1.0, float("nan"), float("inf")])
def test_anthropic_ledger_rejects_invalid_cap(monkeypatch, tmp_path, bad_cap):
    _, ledger = _isolate_anthropic(monkeypatch, tmp_path)
    _write_valid_anthropic_ledger(ledger, cap_usd=bad_cap)
    with pytest.raises(llm.BudgetExceeded, match="cap_usd"):
        providers.complete("sonnet-api", "system", "prompt")


def test_anthropic_ledger_rejects_nonfinite_computed_total(monkeypatch, tmp_path):
    _, ledger = _isolate_anthropic(monkeypatch, tmp_path)
    _write_valid_anthropic_ledger(ledger, calls=[{"usd": 1e308}, {"usd": 1e308}])
    with pytest.raises(llm.BudgetExceeded, match="total"):
        providers.complete("sonnet-api", "system", "prompt")


def test_anthropic_os_lock_file_is_never_unlinked(monkeypatch, tmp_path):
    _, ledger = _isolate_anthropic(monkeypatch, tmp_path)
    removals = []
    monkeypatch.setattr(providers.os, "remove", lambda path: removals.append(path))
    with providers._anthropic_lock:
        assert Path(str(ledger) + ".lock").exists()
    assert Path(str(ledger) + ".lock").exists()
    assert removals == []


def test_anthropic_redirect_handler_fails_closed_without_following():
    handler = providers._NoAnthropicRedirectHandler()
    with pytest.raises(providers.ProviderUnavailable, match="redirect rejected") as raised:
        handler.redirect_request(None, None, 302, "found", {}, "https://example.invalid/")
    assert raised.value.attempts == 1
    assert raised.value.retryable is False
    assert raised.value.unaudited is True


def test_anthropic_api_key_is_unredirected_header(monkeypatch, tmp_path):
    key = "sk-ant-unredirected-secret"
    _isolate_anthropic(monkeypatch, tmp_path, key=key)
    calls = _patch_anthropic_transport(monkeypatch, _anthropic_body())
    providers.complete("sonnet-api", "system", "prompt")
    request, _ = calls[0]
    assert {name.lower(): value for name, value in request.unredirected_hdrs.items()}.get("x-api-key") == key


@pytest.mark.parametrize(("update", "match"), [
    ({"role": "user"}, "role"),
    ({"type": "error"}, "type"),
    ({"model": "claude-opus-5-5"}, "model"),
])
def test_anthropic_invalid_200_envelope_is_reconciled_then_rejected(monkeypatch, tmp_path, update, match):
    _, ledger = _isolate_anthropic(monkeypatch, tmp_path)
    body = _anthropic_body(**update)
    _patch_anthropic_transport(monkeypatch, body)
    with pytest.raises(RuntimeError, match=match) as raised:
        providers.complete("sonnet-api", "system", "prompt")
    assert raised.value.attempts == 1
    assert raised.value.usd_settled > 0
    saved = json.loads(ledger.read_text(encoding="utf-8"))
    assert len(saved["calls"]) == 1
    assert saved["reservations"] == {}


def test_anthropic_snapshot_model_suffix_is_accepted(monkeypatch, tmp_path):
    _isolate_anthropic(monkeypatch, tmp_path)
    body = _anthropic_body(model="claude-sonnet-5-5-20261101")
    _patch_anthropic_transport(monkeypatch, body)
    response = providers.complete("sonnet-api", "system", "prompt")
    assert response.json == {"ok": True}


def test_anthropic_stop_reason_tool_use_is_rejected_after_usage_reconciliation(monkeypatch, tmp_path):
    _, ledger = _isolate_anthropic(monkeypatch, tmp_path)
    body = _anthropic_body(stop_reason="tool_use")
    _patch_anthropic_transport(monkeypatch, body)
    with pytest.raises(providers.ToolUseDetected, match="tool_use") as raised:
        providers.complete("sonnet-api", "system", "prompt")
    assert raised.value.attempts == 1
    assert raised.value.usd_settled > 0
    saved = json.loads(ledger.read_text(encoding="utf-8"))
    assert len(saved["calls"]) == 1
    assert saved["reservations"] == {}


def test_anthropic_unknown_stop_reason_is_normalized_and_raw_metadata_is_scrubbed(monkeypatch, tmp_path):
    key = "sk-ant-response-secret"
    _, ledger = _isolate_anthropic(monkeypatch, tmp_path, key=key)
    body = _anthropic_body(stop_reason="unexpected-new-reason", id=f"msg-{key}", text=f"answer {key}")
    _patch_anthropic_transport(monkeypatch, body)
    response = providers.complete("sonnet-api", "system", "prompt")
    assert set(response.raw) == {"id", "model", "stop_reason", "usage"}
    assert "content" not in response.raw and key not in json.dumps(response.raw)
    saved = json.loads(ledger.read_text(encoding="utf-8"))
    assert saved["calls"][0]["stop_reason"] == "other"
    assert key not in json.dumps(saved)


def test_anthropic_validation_error_does_not_expose_response_values_or_key(monkeypatch, tmp_path):
    key = "sk-ant-secret-in-type"
    _isolate_anthropic(monkeypatch, tmp_path, key=key)
    body = _anthropic_body(content=[{"type": f"mystery-{key}", "text": "x"}])
    _patch_anthropic_transport(monkeypatch, body)
    with pytest.raises(RuntimeError, match="unsupported content block") as raised:
        providers.complete("sonnet-api", "system", "prompt")
    assert key not in str(raised.value)
    assert f"mystery-{key}" not in str(raised.value)


@pytest.mark.parametrize(("event_index", "role", "match"), [
    (1, "assistant", "did not match"),
    (2, "user", "did not match"),
    (2, "tool", "tool message role"),
    (2, "system", "unexpected message role"),
])
def test_cursor_message_role_must_match_event_type(event_index, role, match):
    events = _cursor_events()
    events[event_index]["message"]["role"] = role
    with pytest.raises(providers.ToolUseDetected, match=match):
        providers._cursor_audited_answer(events)


@pytest.mark.parametrize("status_output", [
    "logged in\n",
    "no logged in\n",
    "logged out\n",
])
def test_cursor_preflight_requires_affirmative_logged_in_identity(monkeypatch, tmp_path, status_output):
    calls = _patch_cursor_process(monkeypatch, tmp_path, _cursor_stream(), status_output=status_output)
    with pytest.raises(providers.ProviderUnavailable, match="pre-flight login check failed"):
        providers.complete("cursor:gemini-4-neon@medium", "sys", "usr", timeout_s=30)
    assert calls == []


def test_anthropic_manual_reconcile_requires_unreconciled_state(monkeypatch, tmp_path):
    _, ledger = _isolate_anthropic(monkeypatch, tmp_path)
    _write_valid_anthropic_ledger(ledger, reservations={"rid": {"usd": 0.2, "status": "reserved"}})
    with pytest.raises(llm.BudgetExceeded, match="not unreconciled"):
        providers.reconcile_anthropic_reservation("rid", 0.1)
    assert "rid" in json.loads(ledger.read_text(encoding="utf-8"))["reservations"]


def test_anthropic_reservation_release_and_unreconciled_transitions_cannot_repeat(monkeypatch, tmp_path):
    _, ledger = _isolate_anthropic(monkeypatch, tmp_path)
    _write_valid_anthropic_ledger(ledger, reservations={
        "release": {"usd": 0.2, "status": "reserved"},
        "hold": {"usd": 0.3, "status": "reserved"},
    })
    providers._finish_anthropic_reservation("release", None)
    with pytest.raises(llm.BudgetExceeded, match="missing|not reserved"):
        providers._finish_anthropic_reservation("release", None)

    providers._mark_anthropic_unreconciled("hold", "test hold")
    with pytest.raises(llm.BudgetExceeded, match="not reserved"):
        providers._mark_anthropic_unreconciled("hold", "double")


def test_anthropic_double_manual_reconcile_is_rejected(monkeypatch, tmp_path):
    _, ledger = _isolate_anthropic(monkeypatch, tmp_path)
    _write_valid_anthropic_ledger(ledger, reservations={"rid": {"usd": 0.2, "status": "unreconciled"}})
    providers.reconcile_anthropic_reservation("rid", 0.1)
    with pytest.raises(KeyError):
        providers.reconcile_anthropic_reservation("rid", 0.1)
    saved = json.loads(ledger.read_text(encoding="utf-8"))
    assert len(saved["calls"]) == 1


def test_anthropic_deadline_expiry_after_reservation_releases_before_dispatch(monkeypatch, tmp_path):
    _, ledger = _isolate_anthropic(monkeypatch, tmp_path)
    now = [100.0]
    monkeypatch.setattr(providers.time, "monotonic", lambda: now[0])
    original_reserve = providers._reserve_anthropic_call

    def slow_reserve(*args):
        reservation_id = original_reserve(*args)
        now[0] += 11.0
        return reservation_id

    monkeypatch.setattr(providers, "_reserve_anthropic_call", slow_reserve)
    monkeypatch.setattr(providers, "_anthropic_urlopen",
                        lambda *a, **k: pytest.fail("HTTP must not start after the deadline"))
    with pytest.raises(llm.CallTimedOut, match="before the request was sent") as raised:
        providers.complete("sonnet-api", "system", "prompt", timeout_s=10)
    assert raised.value.attempts == 0
    saved = json.loads(ledger.read_text(encoding="utf-8"))
    assert saved["reservations"] == {}


def test_anthropic_dispatch_timeout_uses_only_remaining_deadline(monkeypatch, tmp_path):
    _isolate_anthropic(monkeypatch, tmp_path)
    now = [100.0]
    monkeypatch.setattr(providers.time, "monotonic", lambda: now[0])
    original_reserve = providers._reserve_anthropic_call

    def slow_reserve(*args):
        reservation_id = original_reserve(*args)
        now[0] += 4.0
        return reservation_id

    monkeypatch.setattr(providers, "_reserve_anthropic_call", slow_reserve)
    calls = _patch_anthropic_transport(monkeypatch, _anthropic_body())
    providers.complete("sonnet-api", "system", "prompt", timeout_s=10)
    assert calls[0][1] == pytest.approx(6.0)


def test_cursor_deadline_expiry_after_preflight_blocks_prompt_dispatch(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(providers.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(providers, "_cursor_command", lambda: ["/fake/cursor-agent"])

    def slow_verify(cmd, cwd, timeout_s):
        now[0] += 11.0

    monkeypatch.setattr(providers, "_verify_cursor_login", slow_verify)
    monkeypatch.setattr(providers, "_run_cli",
                        lambda *a, **k: pytest.fail("prompt CLI must not start after the deadline"))
    with pytest.raises(llm.CallTimedOut, match="before the prompt was sent") as raised:
        providers.complete("cursor:gemini-4-neon@medium", "sys", "usr", timeout_s=10)
    assert raised.value.attempts == 0


def test_cursor_prompt_timeout_uses_only_remaining_deadline(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(providers.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(providers, "_cursor_command", lambda: ["/fake/cursor-agent"])

    def slow_verify(cmd, cwd, timeout_s):
        now[0] += 4.0

    monkeypatch.setattr(providers, "_verify_cursor_login", slow_verify)
    timeouts = []

    def fake_run_cli(argv, **kwargs):
        timeouts.append(kwargs["timeout_s"])
        return 0, _cursor_stream(), "", 0.01

    monkeypatch.setattr(providers, "_run_cli", fake_run_cli)
    response = providers.complete("cursor:gemini-4-neon@medium", "sys", "usr", timeout_s=10)
    assert response.json == {"ok": True}
    assert timeouts == [pytest.approx(6.0)]


def test_invalid_anthropic_cap_env_does_not_break_import_or_nonanthropic_use():
    root = Path(__file__).resolve().parents[1]
    env = dict(os.environ)
    env["ATLAS_ANTHROPIC_CAP_USD"] = "not-a-number"
    env["PYTHONPATH"] = str(root) + os.pathsep + env.get("PYTHONPATH", "")
    proc = subprocess.run(
        [sys.executable, "-c", "import atlas.providers as p; print(p.DEFAULT_ANTHROPIC_CAP_USD)"],
        capture_output=True, text=True, env=env, timeout=20,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "35.0"


def test_invalid_anthropic_cap_env_fails_only_when_ledger_is_used(monkeypatch, tmp_path):
    _isolate_anthropic(monkeypatch, tmp_path)
    monkeypatch.setenv("ATLAS_ANTHROPIC_CAP_USD", "not-a-number")
    assert providers.parse_model_spec("sol").provider == "openai"
    with pytest.raises(llm.BudgetExceeded, match="not a number"):
        providers.complete("sonnet-api", "system", "prompt")


def test_anthropic_http_redirect_is_not_followed_and_key_is_not_forwarded(monkeypatch, tmp_path):
    import http.server
    import threading

    key = "sk-ant-redirect-secret"
    _, ledger = _isolate_anthropic(monkeypatch, tmp_path, key=key)
    final_requests = []

    class RedirectHandler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("content-length") or 0)
            self.rfile.read(length)
            if self.path == "/final":
                final_requests.append(dict(self.headers))
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(_anthropic_body()).encode("utf-8"))
            else:
                self.send_response(302)
                self.send_header("location", "/final")
                self.end_headers()

        def log_message(self, fmt, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), RedirectHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setattr(
        providers, "_anthropic_api_url", lambda: f"http://127.0.0.1:{server.server_port}/redirect"
    )
    try:
        with pytest.raises(providers.ProviderUnavailable, match="redirect rejected") as raised:
            providers.complete("sonnet-api", "system", "prompt", timeout_s=5)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    assert final_requests == []
    assert raised.value.attempts == 1
    assert raised.value.retryable is False
    assert raised.value.unaudited is True
    assert raised.value.usd_held > 0
    saved = json.loads(ledger.read_text(encoding="utf-8"))
    reservation = next(iter(saved["reservations"].values()))
    assert reservation["status"] == "unreconciled"
