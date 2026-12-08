"""Provider routing for the Atlas compass.

The compass uses one small response shape whether a model came through a
subscription CLI or through the hard-capped OpenAI API path in ``atlas.llm``.
Only the providers implemented here are routable; in particular the Devin CLI
is restricted to standard-speed SWE-2.1 models.
"""
from __future__ import annotations

import atexit
import io
import json
import math
import os
import re
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from . import llm


ProviderUnavailable = llm.ProviderUnavailable


class ToolUseDetected(ProviderUnavailable):
    """A CLI planner used or attempted a tool despite the no-tool boundary."""


class _CliTimedOut(ProviderUnavailable):
    """A subprocess hit its per-attempt timeout after the process had started."""

    def __init__(self, message: str):
        super().__init__(message)
        self.stdout = ""
        self.stderr = ""
        self.partial_stdout = ""
        self.partial_stderr = ""
        self.attempts = 1
        self.unaudited = True
        self.retryable = False


@dataclass(frozen=True)
class ModelSpec:
    provider: str
    model: str
    effort: str | None = None


@dataclass
class LLMResponse:
    text: str
    json: Any | None
    provider: str
    billing_mode: str
    model: str
    latency_s: float
    usd: float | None
    tokens: dict[str, int] | None
    raw: Any = None
    fallback_from: str | None = None
    # requests that may have reached the provider (retries included) and worst-case dollars still held unreconciled
    attempts: int = 1
    usd_held: float = 0.0
    first_attempt_unaudited: bool = False


@dataclass
class ProviderResult(LLMResponse):
    pass

_PROVIDER_NAMES = {
    "claude": "claude",
    "claude_cli": "claude",
    "devin": "devin",
    "devin_cli": "devin",
    "antigravity": "antigravity",
    "agy": "antigravity",
    "cursor": "cursor",
    "cursor_cli": "cursor",
    "cursor-agent": "cursor",
    "openai": "openai",
    "openai_api": "openai",
    "anthropic": "anthropic",
    "anthropic_api": "anthropic",
}

_ALIASES = {
    "opus": ModelSpec("claude", "claude-opus-5-5"),
    "sonnet": ModelSpec("claude", "claude-sonnet-5-5"),
    "opus-api": ModelSpec("anthropic", "claude-opus-5-5"),
    "sonnet-api": ModelSpec("anthropic", "claude-sonnet-5-5"),
    "swe-2.1": ModelSpec("devin", "swe-2-1-xhigh"),
    "neon": ModelSpec("antigravity", "gemini-4-neon"),
    "hydrogen": ModelSpec("antigravity", "gemini-4-hydrogen"),
    "sol": ModelSpec("openai", "gpt-6.1-sol", "medium"),
    "luna": ModelSpec("openai", "gpt-6-luna", "medium"),
}

CLAUDE_MODELS = frozenset({"claude-opus-5-5", "claude-sonnet-5-5"})
DEVIN_MODELS = frozenset({"swe-2-1-medium", "swe-2-1-high", "swe-2-1-xhigh"})
ANTIGRAVITY_MODELS = frozenset({"gemini-4-neon", "gemini-4-hydrogen"})
CURSOR_MODELS = frozenset({"gemini-4-neon", "gemini-4-hydrogen"})
OPENAI_MODELS = frozenset(llm.PRICES)
ANTHROPIC_API_MODELS = frozenset({"claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"})
ANTHROPIC_API_PRICES = {
    "claude-opus-5-5": {"in": 4.0, "cache_write": 5.0, "cache_read": 0.20, "out": 20.0},
    "claude-sonnet-5-5": {"in": 2.0, "cache_write": 2.5, "cache_read": 0.10, "out": 10.0},
    "claude-haiku-5-5": {"in": 1.0, "cache_write": 1.25, "cache_read": 0.05, "out": 5.0},
}
ANTHROPIC_KEY_FILE = Path(
    os.environ.get("ATLAS_ANTHROPIC_KEY_FILE", Path.home() / ".cu-optimisation" / "anthropic.key")
)
ANTHROPIC_LEDGER = Path(
    os.environ.get("ATLAS_ANTHROPIC_LEDGER", Path.home() / ".cu-optimisation" / "anthropic-api-spend-atlas.json")
)
DEFAULT_ANTHROPIC_CAP_USD = 35.0
ANTHROPIC_CAP_USD = DEFAULT_ANTHROPIC_CAP_USD
ANTHROPIC_DEFAULT_MAX_OUTPUT_TOKENS = 4096
ANTHROPIC_MAX_OUTPUT_TOKENS = 128000
_DEVIN_BASE_MODELS = frozenset({"swe-2-1", "swe-2.1"})
_DEVIN_EFFORTS = frozenset({"medium", "high", "xhigh"})
_ANTIGRAVITY_EFFORTS = frozenset({"low", "medium", "high", "xhigh"})
_CURSOR_EFFORTS = frozenset({"low", "medium", "high", "xhigh"})
_ANTHROPIC_API_EFFORTS = frozenset({"low", "medium", "high"})


def _canonical_provider(value: str) -> str:
    provider = _PROVIDER_NAMES.get(value.strip().lower())
    if provider is None:
        raise ValueError(f"unsupported provider {value!r}")
    return provider


def _infer_provider(model: str) -> str | None:
    m = model.lower()
    if m in CLAUDE_MODELS or m.startswith("claude-"):
        return "claude"
    if m in DEVIN_MODELS or m in _DEVIN_BASE_MODELS or m.startswith("swe-2-1"):
        return "devin"
    if m in ANTIGRAVITY_MODELS or m.startswith("gemini-4-"):
        return "antigravity"
    if m in OPENAI_MODELS or m.startswith("gpt-"):
        return "openai"
    return None


def _devin_model_id(spec: ModelSpec) -> str:
    """Return the CLI model id, enforcing the SWE-2.1 standard-speed hard rule."""
    model = spec.model.lower()
    effort = (spec.effort or "").lower() or None
    if "lightning" in model or effort in {"fast", "ultrafast", "lightning"}:
        raise ValueError("devin backend allows only standard-speed swe-2-1-medium/high/xhigh, never ultrafast")
    if model in _DEVIN_BASE_MODELS:
        if effort in _DEVIN_EFFORTS:
            return f"swe-2-1-{effort}"
        raise ValueError("devin backend requires swe-2-1-medium, swe-2-1-high, or swe-2-1-xhigh")
    if model not in DEVIN_MODELS:
        raise ValueError(f"devin backend allows only {sorted(DEVIN_MODELS)}; got {spec.model!r}")
    encoded_effort = model.rsplit("-", 1)[-1]
    if effort and effort != encoded_effort:
        raise ValueError("devin effort is already encoded in the SWE-2.1 model id")
    return model


def _antigravity_model_id(spec: ModelSpec) -> str:
    effort = (spec.effort or "medium").lower()
    if effort not in _ANTIGRAVITY_EFFORTS:
        raise ValueError(f"unsupported antigravity effort {spec.effort!r}")
    return f"{spec.model}-{effort}"


def _cursor_model_id(spec: ModelSpec) -> str:
    effort = (spec.effort or "medium").lower()
    if effort not in _CURSOR_EFFORTS:
        raise ValueError(f"unsupported cursor effort {spec.effort!r}")
    return f"{spec.model}-{effort}"


def _validate(spec: ModelSpec) -> None:
    if spec.provider == "devin":
        _devin_model_id(spec)
    elif spec.provider == "claude":
        if spec.model not in CLAUDE_MODELS:
            raise ValueError(f"claude backend supports only {sorted(CLAUDE_MODELS)}; got {spec.model!r}")
    elif spec.provider == "antigravity":
        if spec.model not in ANTIGRAVITY_MODELS:
            raise ValueError(f"antigravity backend supports only {sorted(ANTIGRAVITY_MODELS)}; got {spec.model!r}")
        _antigravity_model_id(spec)
    elif spec.provider == "cursor":
        if spec.model not in CURSOR_MODELS:
            raise ValueError(f"cursor backend supports only {sorted(CURSOR_MODELS)}; got {spec.model!r}")
        _cursor_model_id(spec)
    elif spec.provider == "openai":
        if spec.model not in OPENAI_MODELS:
            raise ValueError(f"openai backend does not know priced model {spec.model!r}")
    elif spec.provider == "anthropic":
        if spec.model not in ANTHROPIC_API_MODELS:
            raise ValueError(f"anthropic backend supports only {sorted(ANTHROPIC_API_MODELS)}; got {spec.model!r}")
        if spec.effort is not None and spec.effort not in _ANTHROPIC_API_EFFORTS:
            raise ValueError(f"unsupported anthropic effort {spec.effort!r}")
    else:
        raise ValueError(f"unsupported provider {spec.provider!r}")


def parse_model_spec(s: str | ModelSpec) -> ModelSpec:
    """Parse ``[provider:]model[@effort]`` and expand pinned bare aliases."""
    if isinstance(s, ModelSpec):
        _validate(s)
        return s
    if not isinstance(s, str) or not s.strip():
        raise ValueError("model specification must be a non-empty string")
    text = s.strip()
    effort = None
    if "@" in text:
        text, effort = text.rsplit("@", 1)
        effort = effort.strip().lower() or None
        if effort is None:
            raise ValueError(f"missing effort in model specification {s!r}")
    provider = None
    model = text.strip().lower()
    if ":" in model:
        provider_text, model = model.split(":", 1)
        provider = _canonical_provider(provider_text)
        model = model.strip().lower()
    if not model:
        raise ValueError(f"missing model in model specification {s!r}")

    alias = _ALIASES.get(model)
    if alias is not None and (provider is None or provider == alias.provider):
        provider = alias.provider
        model = alias.model
        effort = effort or alias.effort
    elif provider is None:
        provider = _infer_provider(model)
    if provider is None:
        raise ValueError(f"cannot infer a provider for model {model!r}; use provider:model")
    spec = ModelSpec(provider=provider, model=model, effort=effort)
    _validate(spec)
    return spec


def _spec_text(spec: ModelSpec) -> str:
    out = f"{spec.provider}:{spec.model}"
    if spec.effort:
        out += f"@{spec.effort}"
    return out


def _extract_json(text: str) -> Any | None:
    """Extract the first JSON object or array, including one inside a code fence."""
    if not text:
        return None
    decoder = json.JSONDecoder()

    def scan(candidate: str) -> Any | None:
        for i, ch in enumerate(candidate):
            if ch not in "{[":
                continue
            try:
                value, _ = decoder.raw_decode(candidate[i:])
            except json.JSONDecodeError:
                continue
            if isinstance(value, (dict, list)):
                return value
        return None

    stripped = text.strip()
    got = scan(stripped)
    if got is not None:
        return got
    if "\\'" in stripped:
        return scan(stripped.replace("\\'", "'"))
    return None


def _token_counts(usage: Any, *, input_includes_cached: bool = True) -> dict[str, int] | None:
    if not isinstance(usage, dict):
        return None

    def integer(*names: str) -> int:
        for name in names:
            value = usage.get(name)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                return int(value)
        return 0

    inp = integer("input_tokens", "prompt_tokens", "total_prompt_tokens", "inputTokens")
    out = integer("output_tokens", "completion_tokens", "total_completion_tokens", "outputTokens")
    cached = integer("cached_tokens", "cache_read_tokens", "cache_read_input_tokens", "total_cached_tokens", "cacheReadTokens")
    input_details = usage.get("input_tokens_details")
    if not cached and isinstance(input_details, dict):
        value = input_details.get("cached_tokens")
        cached = int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0
    thinking = integer("thinking_tokens", "reasoning_tokens", "thinkingTokens")
    output_details = usage.get("output_tokens_details")
    if not thinking and isinstance(output_details, dict):
        value = output_details.get("reasoning_tokens")
        thinking = int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0
    cache_creation = integer("cache_creation_input_tokens", "cache_creation_tokens", "cacheWriteTokens")
    total = integer("total_tokens", "totalTokens") or inp + out + (0 if input_includes_cached else cached + cache_creation)
    if not any((inp, out, cached, cache_creation, thinking, total)):
        return None
    tokens = {"input": inp, "output": out, "cached": cached, "total": total}
    if cache_creation:
        tokens["cache_creation"] = cache_creation
    if thinking:
        tokens["thinking"] = thinking
    return tokens


def _combined_prompt(system: str, prompt: str, json_schema: dict | None) -> str:
    requirement = "Answer with one JSON object only. Do not use tools, prose, markdown, or code fences."
    if json_schema is not None:
        requirement = (
            "Answer with one JSON object only, valid against this JSON schema. Do not use tools, prose, "
            "markdown, or code fences. Schema: " + json.dumps(json_schema, separators=(",", ":"), ensure_ascii=False)
        )
    return (
        "SYSTEM INSTRUCTIONS\n" + system.strip()
        + "\n\nUSER REQUEST\n" + prompt.strip()
        + "\n\nOUTPUT REQUIREMENT\n" + requirement
    )


def _strip_ansi(text: str) -> str:
    return re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text or "")


_SECRET_ENV_MARKERS = (
    "API_KEY", "AUTH_TOKEN", "OAUTH_TOKEN", "ACCESS_TOKEN", "ACCESS_KEY", "SECRET_KEY",
    "SESSION_TOKEN", "PRIVATE_KEY", "APPLICATION_CREDENTIALS", "CREDENTIALS",
)
_CREDENTIAL_ENV_NAMES = {
    "OPENAI_KEY", "GOOGLE_CREDENTIALS", "GOOGLE_SERVICE_ACCOUNT", "GCLOUD_SERVICE_KEY",
    "SERVICE_ACCOUNT_KEY", "AZURE_OPENAI_KEY",
}


def _scrubbed_env(environ: dict[str, str] | None = None) -> dict[str, str]:
    source = os.environ if environ is None else environ
    clean = {}
    for key, value in source.items():
        normalized = key.upper().replace("-", "_")
        if normalized in _CREDENTIAL_ENV_NAMES or any(marker in normalized for marker in _SECRET_ENV_MARKERS):
            continue
        clean[key] = value
    return clean


_BILLING_SCOPE_KEYS = {
    "apikeysource", "api_key_source", "credentialsource", "credential_source", "authmethod", "auth_method",
    "billingmode", "billing_mode", "billing", "accounttype", "account_type", "auth", "credentials",
    "credential", "identity",
}


def _billing_evidence(payload: Any) -> list[Any]:
    found = []

    def compact_key(key: Any) -> str:
        return re.sub(r"[^a-z0-9]", "", str(key).lower())

    scope_keys = {compact_key(k) for k in _BILLING_SCOPE_KEYS}

    def walk(value: Any, in_scope: bool = False) -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                child_scope = in_scope or compact_key(key) in scope_keys
                if isinstance(child, (dict, list)):
                    walk(child, child_scope)
                elif child_scope:
                    found.append(child)
        elif isinstance(value, list):
            for child in value:
                walk(child, in_scope)
        elif in_scope:
            found.append(value)

    walk(payload)
    return found


def _subscription_billing_mode(payload: Any, provider: str) -> str:
    evidence = _billing_evidence(payload)
    if not evidence:
        return "subscription_unverified"
    for value in evidence:
        if value is None:
            raise ProviderUnavailable(f"{provider} CLI exposed no verifiable billing identity")
        normalized = re.sub(r"[^a-z0-9]", "", str(value).lower())
        subscription = (
            normalized in {"none", "subscription", "oauth", "googleaccount", "googleoauth"}
            or "subscription" in normalized or "oauth" in normalized or "googleaccount" in normalized
        )
        api_billed = (
            "apikey" in normalized or normalized in {"api", "paidapi", "vertex", "serviceaccount"}
            or "serviceaccount" in normalized or "paid" in normalized
        )
        if api_billed or not subscription:
            raise ProviderUnavailable(
                f"{provider} CLI did not confirm subscription billing (identity={value!r}); refusing the response"
            )
    return "subscription"


def _atif_tool_uses(export: Any) -> list[str]:
    uses = []

    def walk(trajectory: Any, path: str) -> None:
        if not isinstance(trajectory, dict):
            return
        for index, step in enumerate(trajectory.get("steps") or [], 1):
            if not isinstance(step, dict):
                continue
            label = f"{path} step {step.get('step_id', index)}"
            calls = step.get("tool_calls") or []
            if isinstance(calls, dict):
                calls = [calls]
            for call in calls:
                if call:
                    name = call.get("function_name") if isinstance(call, dict) else None
                    uses.append(f"{label} tool_calls {name or 'unknown'}")
            for key in ("tool_call", "toolCall"):
                call = step.get(key)
                if call:
                    name = call.get("function_name") if isinstance(call, dict) else None
                    uses.append(f"{label} {key} {name or 'unknown'}")
            observation = step.get("observation")
            if isinstance(observation, dict) and observation.get("results"):
                uses.append(f"{label} observation results")
        for child_index, child in enumerate(trajectory.get("subagent_trajectories") or [], 1):
            walk(child, f"{path}.subagent{child_index}")

    walk(export, "trajectory")
    return uses


def _is_index(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _assert_atif_steps_contiguous(trajectory: Any, path: str = "trajectory") -> None:
    """Every ATIF trajectory (subagents included) must number its steps 1, 2, 3, ... with no gap.

    An export that starts later (say at step 4) or skips an id has dropped steps, and a dropped step may be
    the tool call the audit is meant to find.
    """
    if not isinstance(trajectory, dict):
        return
    steps = trajectory.get("steps") or []
    if any(not isinstance(step, dict) for step in steps):
        raise ToolUseDetected(f"devin CLI export {path} had a malformed ATIF step; cannot prove no tool use")
    ids = [step.get("step_id") for step in steps]
    if ids != list(range(1, len(ids) + 1)):
        shown = ids[:8] + (["..."] if len(ids) > 8 else [])
        raise ToolUseDetected(f"devin CLI export {path} step ids are not contiguous from 1 ({shown}); "
                              "steps may be missing, cannot prove no tool use")
    metrics = trajectory.get("final_metrics")
    total = metrics.get("total_steps") if isinstance(metrics, dict) else None
    if _is_index(total) and total != len(steps):
        raise ToolUseDetected(f"devin CLI export {path} reports {total} steps but contains {len(steps)}; "
                              "steps may be missing, cannot prove no tool use")
    for child_index, child in enumerate(trajectory.get("subagent_trajectories") or [], 1):
        _assert_atif_steps_contiguous(child, f"{path}.subagent{child_index}")


def _assert_atif_tool_free(export: Any) -> None:
    uses = _atif_tool_uses(export)
    if uses:
        raise ToolUseDetected("devin CLI used tools despite isolation: " + "; ".join(uses[:5]))
    _assert_atif_steps_contiguous(export)


def _agy_tool_uses(events: list[dict[str, Any]]) -> list[str]:
    uses = []
    for event in events:
        if event.get("event") != "step_update" or not isinstance(event.get("step_update"), dict):
            continue
        step = event["step_update"]
        label = f"step {step.get('step_index', '?')}"
        tool_info = step.get("tool_info") if isinstance(step.get("tool_info"), dict) else {}
        if step.get("step_type") == "tool" or step.get("tool_name") or tool_info:
            uses.append(f"{label} tool {step.get('tool_name') or tool_info.get('name') or 'unknown'}")
        if step.get("step_type") == "subagent" or step.get("subagent_info"):
            uses.append(f"{label} subagent")
    return uses


def _assert_agy_steps_contiguous(events: list[dict[str, Any]]) -> None:
    """AGY step indices must start at 0 and only stay the same (another update of the current step) or move to
    the next index.  A stream that starts later, skips an index or goes back has steps we never audited."""
    expected_next = 0
    current = None
    for event in events:
        if event.get("event") != "step_update" or not isinstance(event.get("step_update"), dict):
            continue
        index = event["step_update"].get("step_index")
        if not _is_index(index) or (index != current and index != expected_next):
            raise ToolUseDetected(
                f"antigravity CLI step index {index!r} is not contiguous (expected {current!r} or {expected_next}); "
                "steps may be missing, cannot prove no tool use"
            )
        if index == expected_next:
            current, expected_next = index, index + 1


def _assert_agy_tool_free(events: list[dict[str, Any]]) -> None:
    uses = _agy_tool_uses(events)
    if uses:
        raise ToolUseDetected("antigravity CLI used tools despite isolation: " + "; ".join(uses[:5]))
    _assert_agy_steps_contiguous(events)


@contextmanager
def _workdir(prefix: str):
    """Temporary empty cwd with best-effort cleanup tolerating short Windows file locks."""
    path = tempfile.mkdtemp(prefix=prefix)
    try:
        yield path
    finally:
        for attempt in range(10):
            try:
                shutil.rmtree(path)
                break
            except FileNotFoundError:
                break
            except (OSError, PermissionError):
                if attempt == 9:
                    break
                time.sleep(0.1)


def _kill_process_tree(proc: subprocess.Popen) -> None:
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], check=False,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        proc.kill()
    except (OSError, ProcessLookupError):
        pass


def _timeout_output_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).decode("utf-8", errors="replace")
    return str(value)


def _ensure_error_attempt_floor(error: Exception, attempts: int) -> Exception:
    try:
        current = int(getattr(error, "attempts", 0) or 0)
    except (TypeError, ValueError):
        current = 0
    error.attempts = max(1, attempts, current)
    return error


def _mark_post_launch_error(error: Exception) -> Exception:
    """A post-launch CLI failure is one physical, unaudited attempt and must not be silently retried."""
    _ensure_error_attempt_floor(error, 1)
    error.unaudited = True
    error.retryable = False
    return error


def _validated_max_attempts(max_attempts: int | None) -> int | None:
    if max_attempts is None:
        return None
    if isinstance(max_attempts, bool) or not isinstance(max_attempts, int):
        raise TypeError("max_attempts must be an integer")
    if max_attempts < 1:
        raise ValueError("max_attempts must be at least 1")
    return max_attempts


def _run_cli(argv: list[str], *, input_text: str | None = None, timeout_s: float = 180,
             cwd: str | None = None, env: dict[str, str] | None = None,
             label: str = "CLI") -> tuple[int, str, str, float]:
    """Run a CLI without a shell and kill its whole process tree on timeout."""
    kwargs: dict[str, Any] = {
        "stdin": subprocess.PIPE,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "cwd": cwd,
        "env": env,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        kwargs["start_new_session"] = True
    t0 = time.perf_counter()
    try:
        proc = subprocess.Popen(argv, **kwargs)
    except FileNotFoundError as e:
        err = ProviderUnavailable(f"{label} executable not found")
        err._atlas_pre_send = True
        raise err from e
    except OSError as e:
        err = ProviderUnavailable(f"{label} process could not be created: {e}")
        err._atlas_pre_send = True
        raise err from e
    try:
        stdout, stderr = proc.communicate(input=input_text, timeout=timeout_s)
    except subprocess.TimeoutExpired as e:
        _kill_process_tree(proc)
        remaining_stdout = remaining_stderr = None
        try:
            remaining_stdout, remaining_stderr = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        partial_stdout = getattr(e, "stdout", None)
        if partial_stdout is None:
            partial_stdout = getattr(e, "output", None)

        def combine_output(first: Any, second: Any) -> str:
            first_text = _timeout_output_text(first)
            second_text = _timeout_output_text(second)
            if first_text and second_text:
                if second_text.startswith(first_text):
                    return second_text
                return first_text + second_text
            return first_text or second_text

        stdout_text = combine_output(partial_stdout, remaining_stdout)
        stderr_text = combine_output(getattr(e, "stderr", None), remaining_stderr)
        error = _CliTimedOut(f"{label} timed out after {timeout_s:g}s")
        error.stdout = stdout_text
        error.stderr = stderr_text
        error.partial_stdout = stdout_text
        error.partial_stderr = stderr_text
        _mark_post_launch_error(error)
        raise error from e
    duration = time.perf_counter() - t0
    if llm.windows_process_init_failure(proc.returncode, stdout, stderr, duration):
        err = ProviderUnavailable(
            f"{label} process initialization failed with exit code {proc.returncode}: no error output")
        err._atlas_pre_send = True
        raise err
    return proc.returncode or 0, stdout or "", stderr or "", duration


def _executable(name: str) -> str:
    exe = shutil.which(name)
    if not exe:
        raise ProviderUnavailable(f"{name} CLI not found on PATH")
    return exe


def _is_auth_or_rate_error(message: str) -> bool:
    m = message.lower()
    auth = ("not logged in", "not authenticated", "authentication required", "authentication failed",
            "auth required", "please log in", "login required", "unauthorized", "http 401", " 401")
    rate = ("rate limit", "rate-limit", "rate_limit", "rate_limited", "ratelimit", "too many requests",
            "http 429", " 429", "quota", "resource exhausted", "resource_exhausted", "usage limit")
    return any(x in m for x in auth + rate)


def _cli_error(provider: str, message: str, *, returncode: int | None = None) -> Exception:
    detail = _strip_ansi(" ".join((message or "").split()))[-500:] or "no error output"
    prefix = f"{provider} CLI failed"
    if returncode is not None:
        prefix += f" with exit code {returncode}"
    full = f"{prefix}: {detail}"
    if _is_auth_or_rate_error(full):
        return ProviderUnavailable(full)
    return RuntimeError(full)


def _complete_openai(spec: ModelSpec, system: str, prompt: str, json_schema: dict | None,
                     timeout_s: float, *, max_attempts: int | None = None) -> LLMResponse:
    # The whole call, retries and backoff included, must finish within timeout_s.
    deadline = time.monotonic() + timeout_s
    kwargs: dict[str, Any] = {}
    if max_attempts is not None:
        kwargs["max_attempts"] = max_attempts
    try:
        r = llm.call(spec.model, system, prompt, effort=spec.effort or "medium", json_schema=json_schema, tag="plan:compass",
                     timeout=timeout_s, deadline=deadline, **kwargs)
    except FileNotFoundError as e:
        raise ProviderUnavailable("openai API key file is missing") from e
    except llm.BudgetExceeded:
        raise
    except RuntimeError as e:
        if _is_auth_or_rate_error(str(e)):
            unavailable = ProviderUnavailable(f"openai API unavailable: {e}")
            # keep the spend accounting of llm.CallFailed (attempts, usd_settled, usd_reserved) for the caller
            for name in ("attempts", "usd_settled", "usd_reserved"):
                if hasattr(e, name):
                    setattr(unavailable, name, getattr(e, name))
            raise unavailable from e
        raise
    text = r.get("text") or ""
    usd = r.get("usd")
    return LLMResponse(
        text=text,
        json=_extract_json(text) if _extract_json(text) is not None else r.get("json"),
        provider="openai",
        billing_mode="api",
        model=spec.model,
        latency_s=float(r.get("latency_s") or 0.0),
        usd=None if usd is None else float(usd),
        tokens=_token_counts(r.get("usage")),
        raw=r,
        attempts=int(r.get("attempts") or 1),
        usd_held=float(r.get("usd_reserved") or 0.0),
    )


def _anthropic_key_file() -> Path:
    if "ATLAS_ANTHROPIC_KEY_FILE" in os.environ:
        return Path(os.environ["ATLAS_ANTHROPIC_KEY_FILE"]).expanduser()
    return Path(ANTHROPIC_KEY_FILE).expanduser()


def _valid_anthropic_key_value(key: str) -> str:
    if any(ord(ch) < 32 or ord(ch) == 127 or ord(ch) > 126 for ch in key):
        raise ProviderUnavailable("anthropic API key is malformed")
    return key


def _anthropic_key() -> str:
    explicit_file = "ATLAS_ANTHROPIC_KEY_FILE" in os.environ
    path = _anthropic_key_file()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as e:
        if not explicit_file:
            key = (os.environ.get("ANTHROPIC_API_KEY") or "").strip()
            if key:
                return _valid_anthropic_key_value(key)
        raise ProviderUnavailable(
            "anthropic API key is missing; configure ATLAS_ANTHROPIC_KEY_FILE, "
            "~/.cu-optimisation/anthropic.key, or ANTHROPIC_API_KEY"
        ) from e
    except OSError as e:
        raise ProviderUnavailable("anthropic API key file could not be read") from e
    key = text.strip()
    if key:
        return _valid_anthropic_key_value(key)
    raise ProviderUnavailable("anthropic API key file is empty")


def _resolved_path_identity(path: Path) -> str:
    try:
        resolved = path.expanduser().resolve(strict=False)
    except (OSError, RuntimeError):
        resolved = path.expanduser().absolute()
    return os.path.normcase(str(resolved))


def _ledger_path_candidates(env_name: str, module_path: Path) -> list[Path]:
    candidates = [Path(module_path).expanduser()]
    raw = os.environ.get(env_name)
    if raw is not None and raw.strip():
        candidates.insert(0, Path(raw).expanduser())
    return candidates


def _reject_anthropic_ledger_path_collision(path: Path) -> None:
    anthropic = _resolved_path_identity(path)
    families = (
        ("OpenAI", "ATLAS_LEDGER", Path(llm.LEDGER)),
        ("Claude CLI", "ATLAS_CLAUDE_LEDGER", Path(llm.CLAUDE_LEDGER)),
    )
    for label, env_name, module_path in families:
        for candidate in _ledger_path_candidates(env_name, module_path):
            if _resolved_path_identity(candidate) == anthropic:
                raise llm.BudgetExceeded(
                    f"Anthropic API ledger path collides with the {label} spend ledger; refusing to run"
                )


def _anthropic_ledger_path() -> Path:
    if "ATLAS_ANTHROPIC_LEDGER" in os.environ:
        raw = os.environ["ATLAS_ANTHROPIC_LEDGER"]
        if not raw.strip():
            raise llm.BudgetExceeded("ATLAS_ANTHROPIC_LEDGER must not be empty")
        path = Path(raw).expanduser()
    else:
        path = Path(ANTHROPIC_LEDGER).expanduser()
    _reject_anthropic_ledger_path_collision(path)
    return path


def _anthropic_cap_usd() -> float:
    raw = os.environ.get("ATLAS_ANTHROPIC_CAP_USD")
    if raw is None:
        raw = ANTHROPIC_CAP_USD
    try:
        cap = float(raw)
    except (TypeError, ValueError) as e:
        raise llm.BudgetExceeded(f"ATLAS_ANTHROPIC_CAP_USD {raw!r} is not a number") from e
    if isinstance(raw, bool) or not math.isfinite(cap) or cap < 0:
        raise llm.BudgetExceeded("ATLAS_ANTHROPIC_CAP_USD must be a finite non-negative number")
    return cap


class _AnthropicLedgerLock:
    """OS-owned cross-process + cross-thread lock for the Anthropic ledger, resolved when taken."""

    _t = threading.RLock()
    wait_timeout_s = 10.0

    @staticmethod
    def _lock_fd(fd: int) -> None:
        if os.name == "nt":
            import msvcrt
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    @staticmethod
    def _unlock_fd(fd: int) -> None:
        if os.name == "nt":
            import msvcrt
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_UN)

    def __enter__(self):
        self._t.acquire()
        self.fd = None
        try:
            ledger = _anthropic_ledger_path()
            ledger.parent.mkdir(parents=True, exist_ok=True)
            path = str(ledger) + ".lock"
            flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_BINARY", 0)
            self.fd = os.open(path, flags, 0o666)
            deadline = time.monotonic() + self.wait_timeout_s
            while True:
                try:
                    self._lock_fd(self.fd)
                    return self
                except OSError as e:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("anthropic ledger lock") from e
                    time.sleep(0.05)
        except BaseException:
            if self.fd is not None:
                os.close(self.fd)
                self.fd = None
            self._t.release()
            raise

    def __exit__(self, *a):
        try:
            if self.fd is not None:
                try:
                    self._unlock_fd(self.fd)
                finally:
                    os.close(self.fd)
                    self.fd = None
        finally:
            self._t.release()


_anthropic_lock = _AnthropicLedgerLock()


_ANTHROPIC_LEDGER_PROVIDER = "anthropic_api"
_ANTHROPIC_LEDGER_VERSION = 1


def _anthropic_ledger_error(path: Path, detail: str) -> llm.BudgetExceeded:
    return llm.BudgetExceeded(f"Anthropic API ledger {path} {detail}; refusing to run")


def _anthropic_validated_usd(value: Any, path: Path, context: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _anthropic_ledger_error(path, f"has a non-numeric usd in {context}")
    amount = float(value)
    if not math.isfinite(amount) or amount < 0:
        raise _anthropic_ledger_error(path, f"has an invalid usd in {context}")
    return amount


def _validate_anthropic_ledger(led: dict[str, Any], path: Path) -> None:
    if led.get("provider") != _ANTHROPIC_LEDGER_PROVIDER:
        raise _anthropic_ledger_error(path, "has a missing or mismatched provider identity")
    version = led.get("ledger_version")
    if isinstance(version, bool) or version != _ANTHROPIC_LEDGER_VERSION:
        raise _anthropic_ledger_error(path, "has a missing or unsupported ledger version")
    if "log" in led or "usd" in led:
        raise _anthropic_ledger_error(path, "looks like a Claude CLI ledger")
    prices = led.get("prices")
    if isinstance(prices, dict) and any(model in llm.PRICES for model in prices):
        raise _anthropic_ledger_error(path, "looks like an OpenAI ledger")
    _anthropic_validated_usd(led.get("cap_usd"), path, "cap_usd")
    calls = led.get("calls", [])
    if not isinstance(calls, list):
        raise _anthropic_ledger_error(path, "has malformed calls")
    for index, entry in enumerate(calls):
        if not isinstance(entry, dict):
            raise _anthropic_ledger_error(path, f"has a malformed calls entry {index}")
        _anthropic_validated_usd(entry.get("usd"), path, f"calls entry {index}")
    reservations = led.get("reservations", {})
    if not isinstance(reservations, dict):
        raise _anthropic_ledger_error(path, "has malformed reservations")
    for reservation_id, entry in reservations.items():
        if not isinstance(entry, dict):
            raise _anthropic_ledger_error(path, f"has a malformed reservation {reservation_id}")
        _anthropic_validated_usd(entry.get("usd"), path, f"reservation {reservation_id}")


def _new_anthropic_ledger() -> dict[str, Any]:
    return {
        "provider": _ANTHROPIC_LEDGER_PROVIDER,
        "ledger_version": _ANTHROPIC_LEDGER_VERSION,
        "cap_usd": _anthropic_cap_usd(),
        "prices": {model: dict(price) for model, price in ANTHROPIC_API_PRICES.items()},
        "calls": [],
        "reservations": {},
    }


def _read_anthropic_ledger() -> dict[str, Any]:
    path = _anthropic_ledger_path()
    try:
        led = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return _new_anthropic_ledger()
    except Exception as e:
        raise llm.BudgetExceeded(
            f"Anthropic API ledger {path} unreadable ({type(e).__name__}); refusing to run"
        ) from e
    if not isinstance(led, dict):
        raise _anthropic_ledger_error(path, "is malformed")
    _validate_anthropic_ledger(led, path)
    return led


def _write_anthropic_ledger(led: dict[str, Any]) -> None:
    path = _anthropic_ledger_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex}.tmp")
    tmp.write_text(json.dumps(led, indent=1), encoding="utf-8")
    tmp.replace(path)


def _anthropic_reservation_map(led: dict[str, Any]) -> dict[str, Any]:
    reservations = led.setdefault("reservations", {})
    if not isinstance(reservations, dict):
        raise llm.BudgetExceeded(f"Anthropic API ledger {_anthropic_ledger_path()} has malformed reservations")
    return reservations


def _anthropic_ledger_totals(led: dict[str, Any]) -> tuple[float, float]:
    path = _anthropic_ledger_path()
    calls = led.setdefault("calls", [])
    if not isinstance(calls, list):
        raise _anthropic_ledger_error(path, "has malformed calls")
    spent_amounts = []
    for index, entry in enumerate(calls):
        if not isinstance(entry, dict):
            raise _anthropic_ledger_error(path, f"has a malformed calls entry {index}")
        spent_amounts.append(_anthropic_validated_usd(entry.get("usd"), path, f"calls entry {index}"))
    reserved_amounts = []
    for reservation_id, entry in _anthropic_reservation_map(led).items():
        if not isinstance(entry, dict):
            raise _anthropic_ledger_error(path, f"has a malformed reservation {reservation_id}")
        reserved_amounts.append(_anthropic_validated_usd(entry.get("usd"), path, f"reservation {reservation_id}"))
    try:
        spent_total = math.fsum(spent_amounts) if spent_amounts else 0.0
        reserved_total = math.fsum(reserved_amounts) if reserved_amounts else 0.0
    except (OverflowError, ValueError) as e:
        raise _anthropic_ledger_error(path, "has a non-finite or negative total") from e
    if not math.isfinite(spent_total) or spent_total < 0 or not math.isfinite(reserved_total) or reserved_total < 0:
        raise _anthropic_ledger_error(path, "has a non-finite or negative total")
    return spent_total, reserved_total


def _reserve_anthropic_call(model: str, worst: float, effort: str | None) -> str:
    reservation_id = uuid.uuid4().hex
    with _anthropic_lock:
        led = _read_anthropic_ledger()
        spent_total, reserved_total = _anthropic_ledger_totals(led)
        total = spent_total + reserved_total
        cap = _anthropic_cap_usd()
        if not math.isfinite(total) or total < 0 or not math.isfinite(worst) or worst < 0:
            raise llm.BudgetExceeded("Anthropic API ledger total or worst-case cost is invalid; refusing to run")
        if total + worst > cap:
            raise llm.BudgetExceeded(
                f"Anthropic API ledger spent/reserved ${total:.4f}; worst case ${worst:.4f} would pass cap ${cap}"
            )
        _anthropic_reservation_map(led)[reservation_id] = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "created_epoch": time.time(),
            "provider": "anthropic",
            "model": model,
            "effort": effort,
            "usd": worst,
            "status": "reserved",
        }
        _write_anthropic_ledger(led)
    return reservation_id


def _require_anthropic_reservation_state(
    led: dict[str, Any], reservation_id: str, expected: str, action: str,
) -> dict[str, Any]:
    path = _anthropic_ledger_path()
    reservation = _anthropic_reservation_map(led).get(reservation_id)
    if not isinstance(reservation, dict):
        raise _anthropic_ledger_error(path, f"cannot {action} a missing reservation")
    if reservation.get("status") != expected:
        raise _anthropic_ledger_error(path, f"cannot {action} a reservation that is not {expected}")
    return reservation


def _finish_anthropic_reservation(reservation_id: str, entry: dict[str, Any] | None) -> None:
    with _anthropic_lock:
        led = _read_anthropic_ledger()
        _require_anthropic_reservation_state(led, reservation_id, "reserved", "settle or release")
        _anthropic_reservation_map(led).pop(reservation_id)
        if entry is not None:
            led.setdefault("calls", []).append(entry)
        _write_anthropic_ledger(led)


def _mark_anthropic_unreconciled(reservation_id: str, reason: str) -> None:
    with _anthropic_lock:
        led = _read_anthropic_ledger()
        reservation = _require_anthropic_reservation_state(led, reservation_id, "reserved", "mark unreconciled")
        reservation["status"] = "unreconciled"
        reservation["reason"] = reason[:300]
        reservation["unreconciled_ts"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        _write_anthropic_ledger(led)


def reconcile_anthropic_reservation(reservation_id: str, actual_usd: float) -> None:
    """Replace a held Anthropic reservation with the actual charge from provider billing evidence."""
    try:
        actual = float(actual_usd)
    except (TypeError, ValueError) as e:
        raise ValueError("actual_usd must be a finite, non-negative number") from e
    if isinstance(actual_usd, bool) or not math.isfinite(actual) or actual < 0:
        raise ValueError("actual_usd must be a finite, non-negative number")
    with _anthropic_lock:
        led = _read_anthropic_ledger()
        reservations = _anthropic_reservation_map(led)
        reservation = reservations.get(reservation_id)
        if not isinstance(reservation, dict):
            raise KeyError(reservation_id)
        if reservation.get("status") != "unreconciled":
            raise _anthropic_ledger_error(
                _anthropic_ledger_path(), "cannot reconcile a reservation that is not unreconciled"
            )
        reservations.pop(reservation_id)
        led.setdefault("calls", []).append({
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "provider": "anthropic",
            "model": reservation.get("model"),
            "effort": reservation.get("effort"),
            "usd": round(actual, 8),
            "status": "reconciled",
            "reconciled_from": reservation_id,
            "reserved_usd": reservation.get("usd"),
        })
        _write_anthropic_ledger(led)


def _anthropic_api_url() -> str:
    return "https://api.anthropic.com/v1/messages"


class _NoAnthropicRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        error = ProviderUnavailable("Anthropic API redirect rejected")
        error.attempts = 1
        error.retryable = False
        error.unaudited = True
        error._atlas_post_send = True
        raise error


def _anthropic_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(_NoAnthropicRedirectHandler())


_ORIGINAL_URLLIB_URLOPEN = urllib.request.urlopen
_ORIGINAL_ANTHROPIC_OPENER = _anthropic_opener

_ORIGINAL_HTTPX_POST = httpx.post
_ANTHROPIC_HTTP_CLIENT = None
_ANTHROPIC_HTTP_CLIENT_LOCK = threading.Lock()


def _anthropic_http_client() -> httpx.Client:
    """Process-wide keep-alive pool for Anthropic API calls (httpx clients are thread-safe)."""
    global _ANTHROPIC_HTTP_CLIENT
    client = _ANTHROPIC_HTTP_CLIENT
    if client is not None and not client.is_closed:
        return client
    with _ANTHROPIC_HTTP_CLIENT_LOCK:
        if _ANTHROPIC_HTTP_CLIENT is None or _ANTHROPIC_HTTP_CLIENT.is_closed:
            _ANTHROPIC_HTTP_CLIENT = httpx.Client(
                timeout=None,
                follow_redirects=False,
                limits=httpx.Limits(max_keepalive_connections=16, max_connections=32),
            )
        return _ANTHROPIC_HTTP_CLIENT


def _close_anthropic_http_client() -> None:
    global _ANTHROPIC_HTTP_CLIENT
    with _ANTHROPIC_HTTP_CLIENT_LOCK:
        client = _ANTHROPIC_HTTP_CLIENT
        _ANTHROPIC_HTTP_CLIENT = None
    if client is not None:
        client.close()


atexit.register(_close_anthropic_http_client)


class _AnthropicHttpxResponse:
    """Tiny urllib-shaped success response adapter for the existing accounting path."""

    def __init__(self, response: Any):
        self._response = response
        self.status = int(getattr(response, "status_code", 0) or 0)
        content = getattr(response, "content", None)
        if content is None:
            read = getattr(response, "read", None)
            content = read() if callable(read) else b""
        self.content = content if isinstance(content, (bytes, bytearray)) else str(content).encode("utf-8")

    def getcode(self) -> int:
        return self.status

    def read(self) -> bytes:
        return bytes(self.content)

    def close(self) -> None:
        close = getattr(self._response, "close", None)
        if callable(close):
            close()


def _anthropic_urlopen(request: urllib.request.Request, timeout_s: float):
    if _anthropic_opener is not _ORIGINAL_ANTHROPIC_OPENER:
        return _anthropic_opener().open(request, timeout=timeout_s)
    if urllib.request.urlopen is not _ORIGINAL_URLLIB_URLOPEN:
        return urllib.request.urlopen(request, timeout=timeout_s)
    headers = dict(request.header_items())
    body = request.data or b""
    if httpx.post is not _ORIGINAL_HTTPX_POST:
        # Tests that monkeypatch the module-level httpx.post seam keep exact control of transport.
        raw_response = httpx.post(request.full_url, content=body, headers=headers, timeout=timeout_s)
    else:
        try:
            raw_response = _anthropic_http_client().post(
                request.full_url, content=body, headers=headers, timeout=timeout_s,
            )
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as e:
            raise urllib.error.URLError(ConnectionRefusedError(str(e))) from e
        except httpx.TimeoutException as e:
            raise socket.timeout(str(e)) from e
        except httpx.HTTPError as e:
            raise urllib.error.URLError(e) from e
    response = _AnthropicHttpxResponse(raw_response)
    if 300 <= response.status < 400:
        error = ProviderUnavailable("Anthropic API redirect rejected")
        error.attempts = 1
        error.retryable = False
        error.unaudited = True
        error._atlas_post_send = True
        raise error
    if response.status >= 400:
        reason = getattr(raw_response, "reason_phrase", "") or "HTTP error"
        raise urllib.error.HTTPError(
            request.full_url, response.status, reason, getattr(raw_response, "headers", None), io.BytesIO(response.read()),
        )
    return response


def _anthropic_bounded_max_output(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("max_output_tokens must be an integer")
    if not 1 <= value <= ANTHROPIC_MAX_OUTPUT_TOKENS:
        raise ValueError(f"max_output_tokens must be between 1 and {ANTHROPIC_MAX_OUTPUT_TOKENS}")
    return value


def _anthropic_input_token_upper_bound(system: str, prompt: str) -> int:
    return max(1, len(system.encode("utf-8")) + len(prompt.encode("utf-8")) + 512)


def _anthropic_price_units(price: float) -> int:
    return int(round(price * 100))


def _anthropic_worst_cost(model: str, est_input_tokens: int, max_output_tokens: int) -> float:
    price = ANTHROPIC_API_PRICES[model]
    units = (
        est_input_tokens * _anthropic_price_units(price["cache_write"])
        + max_output_tokens * _anthropic_price_units(price["out"])
    )
    return units / 1e8


def _anthropic_token_count(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or value < 0 or value != int(value):
        return None
    return int(value)


def _anthropic_usage_counts(usage: Any) -> dict[str, int] | None:
    if not isinstance(usage, dict):
        return None
    keys = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")
    required = {"input_tokens", "output_tokens"}
    counts = {}
    for key in keys:
        if key not in usage:
            if key in required:
                return None
            value = 0
        else:
            value = usage[key]
        count = _anthropic_token_count(value)
        if count is None:
            return None
        counts[key] = count
    return counts


def _anthropic_cost(model: str, counts: dict[str, int]) -> float:
    price = ANTHROPIC_API_PRICES[model]
    units = (
        counts["input_tokens"] * _anthropic_price_units(price["in"])
        + counts["cache_creation_input_tokens"] * _anthropic_price_units(price["cache_write"])
        + counts["cache_read_input_tokens"] * _anthropic_price_units(price["cache_read"])
        + counts["output_tokens"] * _anthropic_price_units(price["out"])
    )
    return units / 1e8


def _anthropic_payload(spec: ModelSpec, system: str, prompt: str, max_output_tokens: int) -> dict[str, Any]:
    payload = {
        "model": spec.model,
        "max_tokens": max_output_tokens,
        "messages": [{"role": "user", "content": prompt}],
    }
    if system:
        payload["system"] = [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]
    if spec.effort:
        payload["output_config"] = {"effort": spec.effort}
    return payload


def _anthropic_scrub(text: Any, key: str) -> str:
    value = text.decode("utf-8", errors="replace") if isinstance(text, (bytes, bytearray)) else str(text or "")
    if key:
        value = value.replace(key, "<redacted>")
    return " ".join(value.split())[:500]


def _anthropic_accounted_error(
    error: Exception,
    *,
    attempts: int = 1,
    usd_settled: float = 0.0,
    usd_held: float = 0.0,
    retryable: bool = False,
    status_code: int | None = None,
) -> Exception:
    error.attempts = attempts
    error.usd_settled = usd_settled
    error.usd_reserved = usd_held
    error.usd_held = usd_held
    error.retryable = retryable
    if status_code is not None:
        error.status_code = status_code
    return error


def _anthropic_timeout_error(worst: float) -> llm.CallTimedOut:
    error = llm.CallTimedOut(
        "anthropic API call timed out; worst-case spend is held because the server may have processed it",
        attempts=1,
        usd_settled=0.0,
        usd_reserved=worst,
    )
    error.usd_held = worst
    error.retryable = True
    return error


def _anthropic_status_error(status: int, detail: str, held: float) -> Exception:
    message = f"anthropic API HTTP {status}: {detail or 'empty error response'}"
    if status in (401, 403):
        error = ProviderUnavailable(message)
        retryable = False
    elif status in (429, 529):
        error = ProviderUnavailable(message)
        retryable = True
    elif 400 <= status < 500:
        error = ProviderUnavailable(message)
        retryable = False
    else:
        error = llm.CallFailed(message, attempts=1, usd_settled=0.0, usd_reserved=held)
        retryable = True
    return _anthropic_accounted_error(
        error, attempts=1, usd_held=held, retryable=retryable, status_code=status
    )


def _anthropic_tool_use_type(body: Any) -> str | None:
    if not isinstance(body, dict) or not isinstance(body.get("content"), list):
        return None
    for block in body["content"]:
        if isinstance(block, dict) and block.get("type") in {"tool_use", "server_tool_use", "mcp_tool_use"}:
            return block["type"]
    return None


_ANTHROPIC_STOP_REASONS = frozenset({
    "end_turn", "max_tokens", "stop_sequence", "tool_use", "pause_turn", "refusal",
})
_ANTHROPIC_TOOL_BLOCK_LABELS = {
    "tool_use": "tool_use",
    "server_tool_use": "server_tool_use",
    "mcp_tool_use": "mcp_tool_use",
}


def _anthropic_stop_reason_value(value: Any) -> str:
    return value if isinstance(value, str) and value in _ANTHROPIC_STOP_REASONS else "other"


def _anthropic_tool_use_error(block_type: Any) -> ToolUseDetected:
    label = _ANTHROPIC_TOOL_BLOCK_LABELS.get(block_type, "tool_use")
    return ToolUseDetected(
        f"anthropic API response contained {label} despite the strictly tool-free request"
    )


def _anthropic_model_matches(returned: Any, requested: str) -> bool:
    return isinstance(returned, str) and (
        returned == requested or re.fullmatch(re.escape(requested) + r"-20\d+", returned) is not None
    )


def _validate_anthropic_envelope(body: dict[str, Any], requested_model: str) -> None:
    if body.get("type") != "message":
        raise RuntimeError("anthropic API response type was not 'message'")
    if body.get("role") != "assistant":
        raise RuntimeError("anthropic API response role was not 'assistant'")
    if not _anthropic_model_matches(body.get("model"), requested_model):
        raise RuntimeError("anthropic API response model did not match the requested model")
    if body.get("stop_reason") == "tool_use":
        raise _anthropic_tool_use_error("tool_use")


def _anthropic_metadata_text(value: Any, key: str) -> str | None:
    if not isinstance(value, str):
        return None
    scrubbed = _anthropic_scrub(value, key)
    return scrubbed[:200] if scrubbed else None


def _anthropic_raw_metadata(body: dict[str, Any], counts: dict[str, int], key: str) -> dict[str, Any]:
    return {
        "id": _anthropic_metadata_text(body.get("id"), key),
        "model": _anthropic_metadata_text(body.get("model"), key),
        "stop_reason": _anthropic_stop_reason_value(body.get("stop_reason")),
        "usage": dict(counts),
    }


def _anthropic_message_text(body: Any) -> str:
    if not isinstance(body, dict):
        raise RuntimeError("anthropic API response was not a JSON object")
    if body.get("type") != "message":
        raise RuntimeError("anthropic API response type was not 'message'")
    content = body.get("content")
    if not isinstance(content, list):
        raise RuntimeError("anthropic API response content was not a list")
    parts = []
    for index, block in enumerate(content):
        if not isinstance(block, dict):
            raise RuntimeError(f"anthropic API content block {index} was not an object")
        block_type = block.get("type")
        if block_type in _ANTHROPIC_TOOL_BLOCK_LABELS:
            raise _anthropic_tool_use_error(block_type)
        if block_type == "text":
            text = block.get("text")
            if not isinstance(text, str):
                raise RuntimeError(f"anthropic API text content block {index} was not a string")
            parts.append(text)
        elif block_type == "thinking":
            continue
        else:
            raise RuntimeError("anthropic API response contained an unsupported content block type")
    text = "".join(parts)
    if not text.strip():
        raise RuntimeError("anthropic API response contained no text")
    return text


def _anthropic_response_failure(message: str, worst: float) -> RuntimeError:
    error = RuntimeError(message)
    return _anthropic_accounted_error(error, attempts=1, usd_held=worst, retryable=False)


def _complete_anthropic(
    spec: ModelSpec,
    system: str,
    prompt: str,
    json_schema: dict | None,
    timeout_s: float,
    *,
    max_output_tokens: int = ANTHROPIC_DEFAULT_MAX_OUTPUT_TOKENS,
    max_attempts: int | None = None,
) -> LLMResponse:
    del json_schema, max_attempts
    max_out = _anthropic_bounded_max_output(max_output_tokens)
    if not math.isfinite(timeout_s) or timeout_s <= 0:
        raise ValueError("timeout_s must be a finite positive number")
    deadline = time.monotonic() + timeout_s
    key = _anthropic_key()
    payload = _anthropic_payload(spec, system, prompt, max_out)
    est_input = _anthropic_input_token_upper_bound(system, prompt)
    worst = _anthropic_worst_cost(spec.model, est_input, max_out)
    reservation_id = _reserve_anthropic_call(spec.model, worst, spec.effort)
    sent = False
    try:
        left = deadline - time.monotonic()
        if left <= 0:
            raise llm.CallTimedOut(
                "anthropic API deadline reached before the request was sent",
                attempts=0,
                usd_settled=0.0,
                usd_reserved=0.0,
            )
        send_timeout = max(0.001, min(timeout_s, left))
        request_body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        request = urllib.request.Request(
            _anthropic_api_url(),
            data=request_body,
            headers={
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            method="POST",
        )
        request.add_unredirected_header("x-api-key", key)
        t0 = time.perf_counter()
        sent = True
        try:
            response = _anthropic_urlopen(request, send_timeout)
            try:
                status = int(response.getcode() or 0)
                raw = response.read()
            finally:
                close = getattr(response, "close", None)
                if callable(close):
                    close()
        except ProviderUnavailable as e:
            if getattr(e, "_atlas_pre_send", False):
                _finish_anthropic_reservation(reservation_id, None)
                reservation_id = None
                e.attempts = 0
                e.usd_settled = 0.0
                e.usd_reserved = 0.0
                e.usd_held = 0.0
                e.retryable = True
            else:
                detail = _anthropic_scrub(e, key)
                _mark_anthropic_unreconciled(reservation_id, f"{type(e).__name__}: {detail[:240]}")
                reservation_id = None
                _ensure_error_attempt_floor(e, 1)
                e.retryable = False
                e.unaudited = True
                e.usd_settled = 0.0
                e.usd_reserved = worst
                e.usd_held = worst
            raise
        except urllib.error.HTTPError as e:
            status = int(e.code or 0)
            try:
                error_raw = e.read()
            except Exception:
                error_raw = b""
            detail = _anthropic_scrub(error_raw, key)
            held = 0.0
            if 400 <= status < 500:
                _finish_anthropic_reservation(reservation_id, None)
            else:
                held = worst
                _mark_anthropic_unreconciled(reservation_id, f"HTTP {status}")
            reservation_id = None
            raise _anthropic_status_error(status, detail, held) from None
        except (TimeoutError, socket.timeout) as e:
            _mark_anthropic_unreconciled(reservation_id, f"{type(e).__name__}: timed out")
            reservation_id = None
            raise _anthropic_timeout_error(worst) from None
        except urllib.error.URLError as e:
            reason = getattr(e, "reason", None)
            detail = _anthropic_scrub(e, key)
            if isinstance(reason, (TimeoutError, socket.timeout)):
                _mark_anthropic_unreconciled(reservation_id, f"{type(reason).__name__}: timed out")
                reservation_id = None
                raise _anthropic_timeout_error(worst) from None
            if isinstance(reason, (ConnectionRefusedError, socket.gaierror)):
                _finish_anthropic_reservation(reservation_id, None)
                reservation_id = None
                error = ProviderUnavailable(f"anthropic API could not be reached before any request was sent: {detail}")
                raise _anthropic_accounted_error(error, attempts=0, retryable=True) from None
            _mark_anthropic_unreconciled(reservation_id, f"{type(e).__name__}: {detail[:240]}")
            reservation_id = None
            error = llm.CallFailed(
                f"anthropic API network failure after the request may have been sent: {detail}",
                attempts=1,
                usd_settled=0.0,
                usd_reserved=worst,
            )
            error.usd_held = worst
            error.retryable = False
            raise error from None
        except (ConnectionRefusedError, socket.gaierror) as e:
            _finish_anthropic_reservation(reservation_id, None)
            reservation_id = None
            detail = _anthropic_scrub(e, key)
            error = ProviderUnavailable(f"anthropic API could not be reached before any request was sent: {detail}")
            raise _anthropic_accounted_error(error, attempts=0, retryable=True) from None
        except Exception as e:
            detail = _anthropic_scrub(e, key)
            _mark_anthropic_unreconciled(reservation_id, f"{type(e).__name__}: {detail[:240]}")
            reservation_id = None
            error = llm.CallFailed(
                f"anthropic API transport failed after the request may have been sent: {detail}",
                attempts=1,
                usd_settled=0.0,
                usd_reserved=worst,
            )
            error.usd_held = worst
            error.retryable = False
            raise error from None
        latency = time.perf_counter() - t0
        if status != 200:
            detail = _anthropic_scrub(raw, key)
            held = 0.0
            if 400 <= status < 500:
                _finish_anthropic_reservation(reservation_id, None)
            else:
                held = worst
                _mark_anthropic_unreconciled(reservation_id, f"HTTP {status}")
            reservation_id = None
            raise _anthropic_status_error(status, detail, held)
        try:
            raw_text = raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else str(raw)
            body = json.loads(raw_text)
        except (UnicodeDecodeError, json.JSONDecodeError) as e:
            _mark_anthropic_unreconciled(reservation_id, f"malformed success JSON: {type(e).__name__}")
            reservation_id = None
            raise _anthropic_response_failure(
                "anthropic API returned malformed success JSON; worst-case spend is held", worst
            ) from e
        if not isinstance(body, dict):
            _mark_anthropic_unreconciled(reservation_id, "malformed success: response was not an object")
            reservation_id = None
            raise _anthropic_response_failure(
                "anthropic API response was not a JSON object; worst-case spend is held", worst
            )
        counts = _anthropic_usage_counts(body.get("usage"))
        if counts is None:
            _mark_anthropic_unreconciled(reservation_id, "success without valid usage")
            reservation_id = None
            tool_type = _anthropic_tool_use_type(body)
            if body.get("stop_reason") == "tool_use" and tool_type is None:
                tool_type = "tool_use"
            if tool_type is not None:
                raise _anthropic_accounted_error(
                    _anthropic_tool_use_error(tool_type), attempts=1, usd_held=worst, retryable=False
                )
            raise _anthropic_response_failure(
                "anthropic API returned success without priceable usage; worst-case spend is held", worst
            )
        usd = _anthropic_cost(spec.model, counts)
        entry = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "provider": "anthropic",
            "model": spec.model,
            "effort": spec.effort,
            "input_tokens": counts["input_tokens"],
            "cache_write_tokens": counts["cache_creation_input_tokens"],
            "cache_read_tokens": counts["cache_read_input_tokens"],
            "output_tokens": counts["output_tokens"],
            "usd": usd,
            "latency_s": round(latency, 3),
            "stop_reason": _anthropic_stop_reason_value(body.get("stop_reason")),
            "reservation_id": reservation_id,
        }
        _finish_anthropic_reservation(reservation_id, entry)
        reservation_id = None
        try:
            _validate_anthropic_envelope(body, spec.model)
            text = _anthropic_message_text(body)
        except Exception as e:
            _anthropic_accounted_error(e, attempts=1, usd_settled=usd, usd_held=0.0, retryable=False)
            raise
        return ProviderResult(
            text=text,
            json=_extract_json(text),
            provider="anthropic",
            billing_mode="api",
            model=spec.model,
            latency_s=round(latency, 3),
            usd=usd,
            tokens={
                "input": counts["input_tokens"],
                "cache_write": counts["cache_creation_input_tokens"],
                "cache_read": counts["cache_read_input_tokens"],
                "output": counts["output_tokens"],
            },
            raw=_anthropic_raw_metadata(body, counts, key),
            attempts=1,
            usd_held=0.0,
        )
    except BaseException as e:
        if reservation_id is not None:
            if sent:
                detail = _anthropic_scrub(e, key)
                _mark_anthropic_unreconciled(reservation_id, f"{type(e).__name__}: {detail[:240]}")
                _ensure_error_attempt_floor(e, 1)
                if not hasattr(e, "usd_settled"):
                    e.usd_settled = 0.0
                if not hasattr(e, "usd_reserved"):
                    e.usd_reserved = worst
                if not hasattr(e, "usd_held"):
                    e.usd_held = worst
            else:
                _finish_anthropic_reservation(reservation_id, None)
        raise


def _claude_subscription_status(exe: str, cwd: str) -> dict[str, Any]:
    cached = llm.cached_claude_auth()
    if cached is not None:
        return cached
    rc, stdout, stderr, _ = _run_cli([exe, "auth", "status"], timeout_s=30,
                                     cwd=cwd, env=llm.claude_env(), label="claude auth")
    if rc != 0:
        raise ProviderUnavailable(f"claude auth status failed: {_strip_ansi(stderr or stdout)[-300:]}")
    try:
        status = json.loads(stdout)
    except json.JSONDecodeError as e:
        raise ProviderUnavailable(f"claude auth status unreadable: {_strip_ansi(stdout or stderr)[-300:]}") from e
    if (not status.get("loggedIn") or status.get("authMethod") not in llm.SUBSCRIPTION_AUTH
            or status.get("apiProvider") != "firstParty"):
        raise ProviderUnavailable(
            f"claude CLI is not on a subscription login (authMethod={status.get('authMethod')!r}, "
            f"apiProvider={status.get('apiProvider')!r})"
        )
    return llm.remember_claude_auth(status)


def _claude_call_allowance() -> float:
    """Bounded API-equivalent allowance reserved for one Claude CLI call before it starts."""
    raw = os.environ.get("ATLAS_CLAUDE_CALL_ALLOWANCE_USD", "0.50")
    try:
        allowance = float(raw)
    except (TypeError, ValueError) as e:
        raise llm.BudgetExceeded(f"ATLAS_CLAUDE_CALL_ALLOWANCE_USD {raw!r} is not a number") from e
    if not math.isfinite(allowance) or allowance <= 0:
        raise llm.BudgetExceeded("ATLAS_CLAUDE_CALL_ALLOWANCE_USD must be a finite positive number")
    return allowance


def _claude_reservations(led: dict[str, Any]) -> dict[str, Any]:
    reservations = led.setdefault("reservations", {})
    if not isinstance(reservations, dict):
        raise llm.BudgetExceeded(f"Claude ledger {llm.CLAUDE_LEDGER} has a malformed reservations object")
    return reservations


def _claude_reserved_total(led: dict[str, Any]) -> float:
    return sum(float(r.get("usd") or 0.0) for r in _claude_reservations(led).values() if isinstance(r, dict))


def _write_claude_ledger(led: dict[str, Any]) -> None:
    llm.CLAUDE_LEDGER.parent.mkdir(parents=True, exist_ok=True)
    tmp = llm.CLAUDE_LEDGER.with_name(
        f"{llm.CLAUDE_LEDGER.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
    )
    tmp.write_text(json.dumps(led), encoding="utf-8")
    tmp.replace(llm.CLAUDE_LEDGER)


def _reserve_claude_call(model: str) -> tuple[str, float]:
    """Atomically admit one call and persist its worst-case allowance before any prompt is sent."""
    allowance = _claude_call_allowance()
    reservation_id = uuid.uuid4().hex
    with llm._claude_lock:
        led = llm._read_claude_ledger()
        spent = float(led.get("usd") or 0.0)
        reserved = _claude_reserved_total(led)
        total = spent + reserved
        if total + allowance > llm.CLAUDE_CAP_USD:
            raise llm.BudgetExceeded(
                f"Claude ledger spent/reserved ${total:.4f}; call allowance ${allowance:.4f} would pass "
                f"cap ${llm.CLAUDE_CAP_USD}"
            )
        stop = llm._overhead.get("stop")
        if stop:
            raise llm.BudgetExceeded(stop)
        calls = int(led.get("calls") or 0)
        if llm.CLAUDE_MAX_CALLS and calls >= llm.CLAUDE_MAX_CALLS:
            raise llm.BudgetExceeded(f"Claude ledger reached {calls} calls (cap {llm.CLAUDE_MAX_CALLS})")
        _claude_reservations(led)[reservation_id] = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "created_epoch": time.time(), "model": model,
            "tag": "providers", "usd": allowance, "status": "reserved",
        }
        _write_claude_ledger(led)
    return reservation_id, allowance


def _release_claude_reservation(reservation_id: str) -> None:
    """Release a reservation whose prompt was never sent to the model."""
    with llm._claude_lock:
        led = llm._read_claude_ledger()
        _claude_reservations(led).pop(reservation_id, None)
        _write_claude_ledger(led)


def _mark_claude_unreconciled(reservation_id: str, reason: str) -> None:
    """Keep a post-send failure's allowance held: subscription usage may already be consumed."""
    with llm._claude_lock:
        led = llm._read_claude_ledger()
        reservation = _claude_reservations(led).get(reservation_id)
        if isinstance(reservation, dict):
            reservation["status"] = "unreconciled"
            reservation["reason"] = reason[:300]
            reservation["unreconciled_ts"] = time.strftime("%Y-%m-%dT%H:%M:%S")
            _write_claude_ledger(led)


def _record_claude_call(model: str, envelope: dict[str, Any], wall_s: float,
                        reservation_id: str | None = None) -> float:
    usd = llm.claude_cost_usd(envelope)
    api_s = (envelope.get("duration_api_ms") or 0) / 1000
    overhead = max(0.0, wall_s - api_s)
    used = sorted((envelope.get("modelUsage") or {}).keys()) or [model]
    limits = envelope.get("_limits") if isinstance(envelope.get("_limits"), dict) else {}
    if not limits and isinstance(envelope.get("rate_limit_info"), dict):
        limits = envelope["rate_limit_info"]
    windows = limits.get("unifiedWindows") or {}
    utilization = {k: w.get("utilization") for k, w in windows.items() if isinstance(w, dict)}
    api_key_source = (envelope.get("_init") or {}).get("apiKeySource") if isinstance(envelope.get("_init"), dict) else None
    with llm._claude_lock:
        llm._overhead["s"] += overhead
        led = llm._read_claude_ledger()
        if reservation_id is not None:
            # Settle the allowance into the CLI-reported API-equivalent usage in the same ledger write.
            _claude_reservations(led).pop(reservation_id, None)
        led.setdefault("usd", 0.0)
        led.setdefault("calls", 0)
        led["usd"] = round(led["usd"] + usd, 6)
        led["calls"] += 1
        led.setdefault("log", []).append({
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "tag": "providers", "model": model,
            "model_used": used, "api_key_source": api_key_source,
            "wall_s": round(wall_s, 3), "duration_ms": envelope.get("duration_ms"),
            "duration_api_ms": envelope.get("duration_api_ms"), "cli_overhead_s": round(overhead, 3),
            "usd_api_equiv": round(usd, 6), "utilization": utilization,
            "reservation_id": reservation_id,
        })
        _write_claude_ledger(led)
    hot = {k: v for k, v in utilization.items() if isinstance(v, (int, float)) and v >= llm.CLAUDE_MAX_UTILIZATION}
    if hot:
        llm._overhead.setdefault("stop", f"subscription utilization {hot} >= {llm.CLAUDE_MAX_UTILIZATION}")
    return usd


def _complete_claude(spec: ModelSpec, system: str, prompt: str, json_schema: dict | None,
                     timeout_s: float, *, max_attempts: int | None = None) -> LLMResponse:
    exe = _executable("claude")
    deadline = time.monotonic() + timeout_s
    reservation_id: str | None = None
    allowance = 0.0
    sent = False
    try:
        reservation_id, allowance = _reserve_claude_call(spec.model)
        user_prompt = prompt + chr(10) + chr(10) + "Answer with one JSON object only, no prose, no code fences."
        with _workdir("atlas-claude-") as td:
            _claude_subscription_status(exe, td)
            argv = [exe, "-p", "--model", spec.model, "--tools", "", "--output-format", "stream-json",
                    "--verbose", "--no-session-persistence", "--strict-mcp-config", "--setting-sources", "",
                    "--max-budget-usd", str(allowance), "--system-prompt", system]
            if spec.effort:
                argv.extend(["--effort", spec.effort])
            if json_schema is not None:
                argv.extend(["--json-schema", json.dumps(json_schema, separators=(",", ":"), ensure_ascii=False)])
            left = deadline - time.monotonic()
            if left <= 0:
                raise llm.CallTimedOut("claude CLI deadline reached before the prompt was sent",
                                       attempts=0, usd_settled=0.0, usd_reserved=0.0)
            send_timeout = max(0.001, min(timeout_s, left))
            sent = True  # after this point a CLI failure can still mean subscription usage was consumed
            t0 = time.perf_counter()
            for process_attempt in range(2):
                try:
                    rc, stdout, stderr, attempt_dt = _run_cli(argv, input_text=user_prompt, timeout_s=send_timeout,
                                                              cwd=td, env=llm.claude_env(), label="claude CLI")
                    break
                except _CliTimedOut as e:
                    _mark_post_launch_error(e)
                    hard_error = _claude_timeout_hard_error(e)
                    if hard_error is not None:
                        raise hard_error from e
                    raise
                except ProviderUnavailable as e:
                    if not getattr(e, "_atlas_pre_send", False):
                        raise
                    left = deadline - time.monotonic()
                    retry_would_exceed = (
                        max_attempts is not None and process_attempt + 2 > max_attempts
                    )
                    if process_attempt or retry_would_exceed or left <= llm.CLAUDE_PROCESS_INIT_RETRY_DELAY_S + 0.05:
                        raise
                    time.sleep(min(llm.CLAUDE_PROCESS_INIT_RETRY_DELAY_S, max(0.0, left - 0.05)))
                    send_timeout = max(0.001, min(timeout_s, deadline - time.monotonic()))
            dt = time.perf_counter() - t0
        if rc != 0:
            raise _cli_error("claude", stderr or stdout, returncode=rc)
        try:
            envelope = llm.parse_stream(stdout)
        except (RuntimeError, TypeError, ValueError) as e:
            raise RuntimeError(
                f"claude CLI returned unreadable stream-json: {_strip_ansi(stdout or stderr)[-300:]}"
            ) from e
        text = envelope.get("result") or ""
        if envelope.get("is_error"):
            detail = (
                f"claude CLI error ({envelope.get('api_error_status') or envelope.get('terminal_reason')}): "
                f"{text[:200]}"
            )
            if envelope.get("api_error_status") == 429 or _is_auth_or_rate_error(detail):
                raise ProviderUnavailable(detail)
            raise RuntimeError(detail)
        init = envelope.get("_init") if isinstance(envelope.get("_init"), dict) else {}
        if init.get("apiKeySource") != "none":
            raise ProviderUnavailable(
                f"claude CLI did not confirm subscription billing per response (apiKeySource={init.get('apiKeySource')!r})"
            )
        cost_error = None
        try:
            llm.claude_cost_usd(envelope)
        except RuntimeError as e:
            cost_error = e
        if cost_error is not None:
            _mark_claude_unreconciled(reservation_id, f"{type(cost_error).__name__}: {str(cost_error)[:240]}")
            usd = None
            usd_held = allowance
        else:
            usd = _record_claude_call(spec.model, envelope, dt, reservation_id=reservation_id)
            usd_held = 0.0
        reservation_id = None  # settled into the actual ledger entry atomically
        return LLMResponse(
            text=text,
            json=_extract_json(text),
            provider="claude",
            billing_mode="subscription",
            model=spec.model,
            latency_s=round(dt, 3),
            usd=usd,
            tokens=_token_counts(envelope.get("usage"), input_includes_cached=False),
            raw=envelope,
            usd_held=usd_held,
        )
        # release before model launch, hold unreconciled after it
    except BaseException as e:
        if reservation_id is not None:
            if sent and not getattr(e, "_atlas_pre_send", False):
                _mark_claude_unreconciled(reservation_id, f"{type(e).__name__}: {str(e)[:240]}")
                try:
                    e.attempts = max(1, int(getattr(e, "attempts", 0) or 0))
                except (TypeError, ValueError):
                    e.attempts = 1
                try:
                    held = float(getattr(e, "usd_reserved", 0.0) or 0.0)
                except (TypeError, ValueError):
                    held = 0.0
                e.usd_reserved = round(max(held, allowance), 6)
                if not hasattr(e, "usd_settled"):
                    e.usd_settled = 0.0
            else:
                _release_claude_reservation(reservation_id)
        raise


def _atif_message_text(message: Any) -> str | None:
    """Plain text of one ATIF message (a string, or a list of text parts); None when it is not plain text."""
    if isinstance(message, str):
        return message
    if isinstance(message, list):
        parts = []
        for part in message:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and part.get("type") in ("text", "output_text") and isinstance(part.get("text"), str):
                parts.append(part["text"])
            else:
                return None
        return "".join(parts)
    return None


def _devin_audited_answer(export: Any) -> str:
    """Return the final agent message from a complete, tool-free ATIF trajectory, or fail closed.

    The answer is taken from the export, never from stdout, so the text we return is exactly the text the
    tool-use audit covered.  A trajectory with malformed steps, no agent step, or an agent step that is not
    the last step cannot prove what produced the answer.
    """
    if not isinstance(export, dict) or not isinstance(export.get("steps"), list):
        raise ToolUseDetected("devin CLI export had no ATIF steps; cannot prove no tool use")
    steps = export["steps"]
    if any(not isinstance(step, dict) for step in steps):
        raise ToolUseDetected("devin CLI export had a malformed ATIF step; cannot prove no tool use")
    _assert_atif_tool_free(export)
    agent_steps = [step for step in steps if step.get("source") == "agent"]
    if not agent_steps:
        raise ToolUseDetected("devin CLI export had no agent step; cannot prove where the answer came from")
    final = steps[-1]
    if final.get("source") != "agent":
        raise ToolUseDetected("devin CLI export did not end with an agent step; trajectory is incomplete")
    text = _atif_message_text(final.get("message"))
    if text is None or not text.strip():
        raise ToolUseDetected("devin CLI final agent step had no plain-text message; cannot audit the answer")
    return text


def _atif_structurally_empty(export: Any) -> bool:
    """A parseable partial export that still cannot evidence an audited final agent answer."""
    if not isinstance(export, dict) or not isinstance(export.get("steps"), list) or not export.get("steps"):
        return True
    steps = [step for step in export["steps"] if isinstance(step, dict)]
    if len(steps) != len(export["steps"]):
        return True
    agent_steps = [step for step in steps if step.get("source") == "agent"]
    if not agent_steps or steps[-1].get("source") != "agent":
        return True
    text = _atif_message_text(steps[-1].get("message"))
    return text is None or not text.strip()


def _devin_export_tokens(export: Any) -> dict[str, int] | None:
    if not isinstance(export, dict):
        return None
    final = export.get("final_metrics")
    if isinstance(final, dict):
        return _token_counts(final)

    totals = {"input": 0, "output": 0, "cached": 0, "total": 0}
    seen = False
    for step in export.get("steps") or []:
        if not isinstance(step, dict):
            continue
        usage = step.get("metrics") if isinstance(step.get("metrics"), dict) else step.get("usage")
        got = _token_counts(usage)
        if not got:
            continue
        seen = True
        for key in totals:
            totals[key] += got.get(key, 0)
    return totals if seen else None


_DEVIN_DISABLED_TOOLS = [
    "read", "edit", "write", "exec", "grep", "glob", "find_file_by_name", "webfetch", "web_search",
    "notebook_read", "notebook_edit", "todo_write", "skill", "ask_user_question", "run_subagent",
    "read_subagent", "mcp_list_servers", "mcp_list_tools", "mcp_call_tool", "mcp_read_resource",
    "request_scope", "get_output", "kill_shell", "write_to_process", "browser_preview", "close_browser_preview",
    "read_page_content",
]


def _devin_config() -> dict[str, Any]:
    return {
        "permission_mode": "auto",
        "disabled_tools": _DEVIN_DISABLED_TOOLS,
        "subagents_enabled": False,
        "auto_update": False,
        "show_hints": False,
        "notify": "never",
        "theme_mode": "nocolor",
        "attribution": False,
        "typewriter": False,
        "disable_osc": True,
        "include_gitignored_files": False,
        "respect_gitignore": False,
        "process_model": "in-process",
        "agent": {"show_history_on_continue": False, "verbosity": 0},
        "otel": {"enabled": False},
        "permissions": {
            "deny": _DEVIN_DISABLED_TOOLS + [
                "mcp__*", "Read(/**)", "Read(**)", "Write(/**)", "Write(**)",
            ],
        },
        "read_config_from": {
            "agents_standard": False, "cursor": False, "windsurf": False, "claude": False,
            "copilot": False, "codex": False, "kiro": False, "opencode": False, "zed": False,
            "cloud": False,
        },
    }


def _empty_child(root: Path) -> str:
    work = root / "empty-cwd"
    work.mkdir()
    return str(work)


_DEVIN_FIRST_ATTEMPT_FRACTION = 0.65
_DEVIN_MIN_RETRY_REMAINING_S = 10.0


def _devin_env_flag(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _devin_first_attempt_timeout(timeout_s: float) -> float:
    first = timeout_s * _DEVIN_FIRST_ATTEMPT_FRACTION
    if timeout_s - first < _DEVIN_MIN_RETRY_REMAINING_S:
        return timeout_s
    return max(0.001, first)


def _complete_devin(spec: ModelSpec, system: str, prompt: str, json_schema: dict | None,
                    timeout_s: float, *, max_attempts: int | None = None) -> LLMResponse:
    model = _devin_model_id(spec)
    exe = _executable("devin")
    combined = _combined_prompt(system, prompt, json_schema)
    ask_mode = _devin_env_flag("ATLAS_DEVIN_ASK", default=True)
    if ask_mode:
        combined = "/ask " + combined
    warm = _devin_env_flag("ATLAS_DEVIN_WARM")
    process_model = "daemon" if warm else "in-process"
    started = time.perf_counter()
    deadline = time.monotonic() + timeout_s
    attempts = 0
    attempt_log = []
    with _workdir("atlas-devin-") as td:
        root = Path(td)
        cwd = _empty_child(root)
        prompt_file = root / "prompt.txt"
        config_file = root / "config.json"
        prompt_file.write_text(combined, encoding="utf-8")
        config_file.write_text(json.dumps(_devin_config(), separators=(",", ":")), encoding="utf-8")
        first_timeout = _devin_first_attempt_timeout(timeout_s)
        rc = stdout = stderr = None
        dt = 0.0
        export_file = None
        first_attempt_unaudited = False
        for attempt in (1, 2):
            left = deadline - time.monotonic()
            if left <= 0:
                break
            attempt_timeout = min(first_timeout if attempt == 1 else left, left)
            export_file = root / f"export-{attempt}.json"
            argv = [
                exe, "--process-model", process_model, "--model", model,
                "--respect-workspace-trust", "false", "--verbosity", "0", "--permission-mode", "auto",
                "--config", str(config_file), "--prompt-file", str(prompt_file),
                "--export", str(export_file), "--print",
            ]
            try:
                rc, stdout, stderr, dt = _run_cli(argv, timeout_s=attempt_timeout, cwd=cwd,
                                                  env=_scrubbed_env(), label="devin CLI")
            except _CliTimedOut as e:
                attempts = attempt
                attempt_log.append({"attempt": attempt, "timeout_s": round(attempt_timeout, 3),
                                    "result": "timeout"})
                if attempt == 1:
                    # A timed-out attempt may already have written a partial export. Audit what exists before
                    # deciding whether a retry is safe; tool use can never be overwritten by a clean retry.
                    first_uses = []
                    try:
                        first_export = json.loads(export_file.read_text(encoding="utf-8"))
                        first_uses = _atif_tool_uses(first_export)
                        if _atif_structurally_empty(first_export):
                            first_attempt_unaudited = True
                        else:
                            try:
                                _assert_atif_tool_free(first_export)
                            except (ToolUseDetected, TypeError, ValueError):
                                first_attempt_unaudited = True
                    except (OSError, json.JSONDecodeError, TypeError):
                        first_attempt_unaudited = True
                    if first_uses:
                        error = ToolUseDetected("devin CLI used tools in its first attempt before timing out: "
                                                + "; ".join(first_uses[:5]))
                        error.attempts = attempt
                        error.unaudited = True
                        error.retryable = False
                        raise error from e
                    if first_attempt_unaudited:
                        error = ProviderUnavailable(
                            "devin CLI first attempt timed out without an auditable export; refusing to retry"
                        )
                        error.attempts = attempt
                        error.unaudited = True
                        error.retryable = False
                        error.first_attempt_unaudited = True
                        raise error from e
                left = deadline - time.monotonic()
                retry_permitted = max_attempts is None or attempt + 1 <= max_attempts
                if attempt == 1 and retry_permitted and left >= _DEVIN_MIN_RETRY_REMAINING_S:
                    continue
                elapsed = time.perf_counter() - started
                error = ProviderUnavailable(
                    f"devin CLI timed out after {elapsed:g}s across {attempts} attempt(s)"
                )
                error.attempts = attempts
                error.unaudited = True
                error.retryable = False
                raise error from e
            attempts = attempt
            attempt_log.append({"attempt": attempt, "timeout_s": round(attempt_timeout, 3),
                                "elapsed_s": round(dt, 3), "result": "finished", "returncode": rc})
            break
        if attempts == 0 or rc is None or export_file is None:
            error = ProviderUnavailable("devin CLI deadline reached before an attempt could finish")
            error.attempts = attempts
            raise error
        try:
            try:
                export = json.loads(export_file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as e:
                raise ToolUseDetected("devin CLI export was missing or unreadable; cannot prove no tool use") from e
            if not isinstance(export, dict) or not isinstance(export.get("steps"), list):
                raise ToolUseDetected("devin CLI export had no ATIF steps; cannot prove no tool use")
            _assert_atif_tool_free(export)
            if rc != 0:
                raise _cli_error("devin", stderr or stdout, returncode=rc)
            text = _devin_audited_answer(export).strip()
            billing_mode = _subscription_billing_mode(export, "devin")
        except Exception as e:
            _ensure_error_attempt_floor(e, attempts)
            raise
        return LLMResponse(
            text=text,
            json=_extract_json(text),
            provider="devin",
            billing_mode=billing_mode,
            model=model,
            latency_s=round(time.perf_counter() - started, 3),
            usd=_subscription_usd(billing_mode),
            tokens=_devin_export_tokens(export),
            raw={"export": export, "stderr": stderr[-1000:], "attempts_meta": attempt_log,
                 "ask_mode": ask_mode, "process_model": process_model,
                 "first_attempt_unaudited": bool(first_attempt_unaudited)},
            attempts=attempts,
            first_attempt_unaudited=first_attempt_unaudited,
        )


def _subscription_usd(billing_mode: str) -> float | None:
    """A verified subscription call costs nothing extra; an unverified one has unknown (None) cost, never 0."""
    return 0.0 if billing_mode == "subscription" else None


class _UnauditableStream(ValueError):
    pass


def _parse_ndjson_events(stdout: str) -> list[dict[str, Any]]:
    """Parse every non-empty stdout line as one JSON object; any other line makes the stream unauditable."""
    events = []
    for number, line in enumerate(stdout.splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError as e:
            raise _UnauditableStream(f"line {number} is not JSON: {line[:120]!r}") from e
        if not isinstance(event, dict):
            raise _UnauditableStream(f"line {number} is not a JSON object")
        events.append(event)
    return events


_AGY_EVENTS = frozenset({"init", "step_update", "result"})
_AGY_STEP_TYPES = frozenset({"user_input", "agent_response"})


def _agy_audited_answer(events: list[dict[str, Any]]) -> tuple[dict[str, Any], str]:
    """Validate a complete, tool-free AGY trajectory and return (result object, audited answer text).

    The stream must contain only known event and step types, end with exactly one terminal result event, and
    include a finished agent_response step.  The answer is the concatenation of the agent_response deltas and
    must match the terminal result, so no unaudited text reaches the caller.
    """
    unknown = sorted({str(e.get("event")) for e in events if e.get("event") not in _AGY_EVENTS})
    if unknown:
        raise ToolUseDetected(f"antigravity CLI emitted unaudited event types {unknown}")
    results = [e for e in events if e.get("event") == "result"]
    if len(results) != 1 or events[-1] is not results[0]:
        raise ToolUseDetected("antigravity CLI stream did not end with one terminal result event")
    deltas: list[str] = []
    finished = False
    for event in events:
        if event.get("event") != "step_update":
            continue
        step = event.get("step_update")
        if not isinstance(step, dict):
            raise ToolUseDetected("antigravity CLI step_update had no step payload")
        step_type = step.get("step_type")
        if step_type not in _AGY_STEP_TYPES:
            raise ToolUseDetected(f"antigravity CLI emitted unaudited step type {step_type!r}")
        if step_type == "agent_response":
            delta = step.get("text_delta", "")
            if not isinstance(delta, str):
                raise ToolUseDetected("antigravity CLI agent_response delta was not text")
            deltas.append(delta)
            finished = finished or step.get("state") == "DONE"
    result = results[0].get("result")
    if not isinstance(result, dict):
        raise ToolUseDetected("antigravity CLI result event had no result object")
    return result, ("".join(deltas) if finished else "")


def _antigravity_settings() -> dict[str, Any]:
    return {
        "agentMode": "plan",
        "toolPermission": "strict",
        "allowNonWorkspaceAccess": False,
        "enableTerminalSandbox": True,
        "useG1Credits": False,
        "modelProvider": "",
        "permissions": {
            "deny": [
                "read_file(*)", "write_file(*)", "command(*)", "read_url(*)", "execute_url(*)",
                "download_url(*)", "mcp(*)",
            ],
        },
    }


def _complete_antigravity(spec: ModelSpec, system: str, prompt: str, json_schema: dict | None,
                          timeout_s: float, *, max_attempts: int | None = None) -> LLMResponse:
    del max_attempts
    exe = _executable("agy")
    cli_model = _antigravity_model_id(spec)
    combined = _combined_prompt(system, prompt, json_schema)
    message = {
        "event": "user",
        "message": {
            "role": "user",
            "content": [{"type": "text", "text": combined}],
        },
    }
    input_text = json.dumps(message, ensure_ascii=False, separators=(",", ":")) + chr(10)
    with _workdir("atlas-agy-") as td:
        cwd = _empty_child(Path(td))
        settings = json.dumps(_antigravity_settings(), separators=(",", ":"), ensure_ascii=False)
        argv = [
            exe, "--input-format", "stream-json", "--output-format", "stream-json",
            "--model", cli_model, "--disable-slash-commands", "--mode", "plan", "--sandbox",
            "--settings", settings, "--print-timeout", f"{timeout_s:g}s",
        ]
        if json_schema is not None:
            argv.extend(["--json-schema", json.dumps(json_schema, separators=(",", ":"), ensure_ascii=False)])
        argv.append("-p=")
        rc, stdout, stderr, dt = _run_cli(argv, input_text=input_text, timeout_s=timeout_s,
                                          cwd=cwd, env=_scrubbed_env(), label="antigravity CLI")
        try:
            events = _parse_ndjson_events(stdout)
        except _UnauditableStream as e:
            if rc != 0:
                raise _cli_error("antigravity", stderr or stdout, returncode=rc) from e
            raise ToolUseDetected(f"antigravity CLI stream was malformed ({e}); cannot prove no tool use") from e
        init_event = next((event for event in events if event.get("event") == "init"), None)
        init = init_event.get("init") if isinstance(init_event, dict) and isinstance(init_event.get("init"), dict) else {}
        if init.get("permission_mode") != "strict":
            raise ProviderUnavailable(
                f"antigravity CLI did not confirm strict permissions (permission_mode={init.get('permission_mode')!r})"
            )
        _assert_agy_tool_free(events)
        if rc != 0:
            raise _cli_error("antigravity", stderr or stdout, returncode=rc)
        result, text = _agy_audited_answer(events)
        status = str(result.get("status") or "").upper()
        error = str(result.get("error") or "")
        if error or (status and status not in {"SUCCESS", "OK", "COMPLETED"}):
            raise _cli_error("antigravity", error or str(result)[:500])
        billing_mode = _subscription_billing_mode({"init": init, "result": result}, "antigravity")
        if not text.strip():
            raise ToolUseDetected("antigravity CLI stream had no finished agent_response; cannot audit the answer")
        reported = result.get("response", result.get("text"))
        if not isinstance(reported, str) or reported.strip() != text.strip():
            raise ToolUseDetected("antigravity CLI result text does not match the audited agent_response")
        return LLMResponse(
            text=text,
            json=_extract_json(text),
            provider="antigravity",
            billing_mode=billing_mode,
            model=cli_model,
            latency_s=round(dt, 3),
            usd=_subscription_usd(billing_mode),
            tokens=_token_counts(result.get("usage")),
            raw=events[-1],
        )


_CURSOR_EVENTS = frozenset({"system", "user", "assistant", "thinking", "result"})
_CURSOR_ALLOWED_PARTS = frozenset({"text", "output_text", "thinking"})
_CLI_TOOL_PART_TYPES = frozenset({"tool_use", "tool_result", "tool_call", "function_call"})
_CLI_TOOL_PAYLOAD_KEYS = frozenset({"tooluse", "toolresult", "toolcall", "toolcalls", "functioncall"})
_CURSOR_EXECUTABLE_NAMES = ("cursor-agent", "cursor-agent.cmd", "cursor-agent.exe", "cursor-agent.bat")


def _compact_key_name(key: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(key).lower())


def _cursor_file(value: str | Path, description: str) -> str:
    try:
        path = Path(value).expanduser().resolve()
    except (OSError, RuntimeError) as e:
        raise ProviderUnavailable(f"{description} could not be resolved: {value}") from e
    if not path.is_file():
        raise ProviderUnavailable(f"{description} is not a file: {path}")
    return str(path)


def _cursor_command() -> list[str]:
    override_bin = (os.environ.get("ATLAS_CURSOR_BIN") or "").strip()
    if override_bin:
        return [_cursor_file(override_bin, "ATLAS_CURSOR_BIN")]
    version_dir = (os.environ.get("ATLAS_CURSOR_VERSION_DIR") or "").strip()
    if version_dir:
        try:
            root = Path(version_dir).expanduser().resolve()
        except (OSError, RuntimeError) as e:
            raise ProviderUnavailable(f"ATLAS_CURSOR_VERSION_DIR could not be resolved: {version_dir}") from e
        node = root / ("node.exe" if os.name == "nt" else "node")
        index = root / "index.js"
        if not (node.is_file() and index.is_file()):
            raise ProviderUnavailable(f"ATLAS_CURSOR_VERSION_DIR missing node/index.js: {root}")
        return [str(node), str(index)]
    for name in _CURSOR_EXECUTABLE_NAMES:
        exe = shutil.which(name)
        if exe:
            return [_cursor_file(exe, f"cursor executable {name!r}")]
    raise ProviderUnavailable("cursor-agent CLI not found on PATH")


def _cursor_preflight_failure(detail: str) -> ProviderUnavailable:
    error = ProviderUnavailable(f"cursor CLI pre-flight login check failed: {detail}")
    error.attempts = 0
    error.unaudited = False
    error.retryable = False
    error._atlas_pre_send = True
    return error


def _verify_cursor_login(cmd: list[str], cwd: str, timeout_s: float) -> None:
    status_timeout = max(0.001, min(30.0, timeout_s))
    try:
        rc, stdout, stderr, _ = _run_cli(
            [*cmd, "status"], timeout_s=status_timeout, cwd=cwd, env=_scrubbed_env(),
            label="cursor CLI status",
        )
    except ProviderUnavailable as e:
        detail = _strip_ansi(str(e))[-300:]
        raise _cursor_preflight_failure(detail) from e
    output = _strip_ansi((stdout or "") + "\n" + (stderr or ""))
    detail = " ".join(output.split())[-300:] or "no status output"
    if rc != 0:
        raise _cursor_preflight_failure(f"status exited with code {rc}: {detail}")
    negative = re.search(r"(?:^|\b)(?:not\s+logged\s+in|no\s+logged\s+in|logged\s+out)(?:\b|$)", output, re.I)
    affirmative = re.search(r"(?:^|\b)logged\s+in\s+as\s+\S+", output, re.I)
    if negative or not affirmative:
        raise _cursor_preflight_failure(f"status did not confirm a subscription login: {detail}")


def _validate_cursor_content_part(part: Any, path: str) -> list[str]:
    if not isinstance(part, dict):
        raise ToolUseDetected(f"cursor CLI content had a non-object part at {path}")
    ptype = part.get("type")
    if isinstance(ptype, str) and ptype in _CLI_TOOL_PART_TYPES:
        raise ToolUseDetected(f"cursor CLI content emitted tool part type {ptype!r} at {path}")
    if not isinstance(ptype, str) or ptype not in _CURSOR_ALLOWED_PARTS:
        raise ToolUseDetected(f"cursor CLI content emitted disallowed part type {ptype!r} at {path}")
    if ptype in ("text", "output_text"):
        value = part.get("text")
        if not isinstance(value, str):
            raise ToolUseDetected(f"cursor CLI text part was not a string at {path}")
        return [value]
    value = part.get("text", "")
    if value is not None and not isinstance(value, str):
        raise ToolUseDetected(f"cursor CLI thinking part was not a string at {path}")
    return []


def _validate_cursor_content(content: Any, path: str) -> list[str]:
    if isinstance(content, str):
        return [content]
    if isinstance(content, dict):
        return _validate_cursor_content_part(content, path)
    if isinstance(content, list):
        texts = []
        for index, part in enumerate(content):
            texts.extend(_validate_cursor_content_part(part, f"{path}[{index}]"))
        return texts
    raise ToolUseDetected(f"cursor CLI content was not text, an object, or a part list at {path}")


def _assert_cursor_payload_auditable(event: dict[str, Any]) -> None:
    def walk(value: Any, path: str) -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                key_text = str(key)
                compact = _compact_key_name(key_text)
                child_path = f"{path}.{key_text}"
                if compact in _CLI_TOOL_PAYLOAD_KEYS and child:
                    raise ToolUseDetected(f"cursor CLI event contained {key_text} at {child_path}")
                if compact == "content":
                    _validate_cursor_content(child, child_path)
                walk(child, child_path)
        elif isinstance(value, list):
            for index, child in enumerate(value):
                walk(child, f"{path}[{index}]")

    walk(event, "event")


def _assert_cursor_event_auditable(event: Any, index: int) -> None:
    if not isinstance(event, dict):
        raise ToolUseDetected(f"cursor CLI event {index} was not a JSON object")
    event_type = event.get("type")
    if not isinstance(event_type, str) or event_type not in _CURSOR_EVENTS:
        raise ToolUseDetected(f"cursor CLI emitted unaudited event type {event_type!r}")
    message = event.get("message")
    if event_type in {"user", "assistant"} or "message" in event:
        if not isinstance(message, dict):
            raise ToolUseDetected(f"cursor CLI {event_type} event {index} had no message object")
    _assert_cursor_payload_auditable(event)
    if isinstance(message, dict):
        if event_type not in {"user", "assistant"}:
            raise ToolUseDetected("cursor CLI emitted a message object outside a user or assistant event")
        role = message.get("role")
        if role == "tool":
            raise ToolUseDetected("cursor CLI emitted a tool message role")
        if not isinstance(role, str) or role not in {"user", "assistant"}:
            raise ToolUseDetected("cursor CLI emitted an unexpected message role")
        if role != event_type:
            raise ToolUseDetected("cursor CLI message role did not match its event type")


def _cursor_content_texts(content: Any) -> list[str]:
    if isinstance(content, str):
        return [content]
    if isinstance(content, dict):
        if content.get("type") in ("text", "output_text") and isinstance(content.get("text"), str):
            return [content["text"]]
        return []
    if isinstance(content, list):
        return [
            part["text"] for part in content
            if isinstance(part, dict) and part.get("type") in ("text", "output_text")
            and isinstance(part.get("text"), str)
        ]
    return []


def _cursor_audited_answer(events: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any], str]:
    """Validate a complete, tool-free Cursor stream-json trajectory and return (init, result, text)."""
    if not events:
        raise ToolUseDetected("cursor CLI emitted no stream-json events; cannot prove no tool use")
    for index, event in enumerate(events):
        _assert_cursor_event_auditable(event, index)
    init_events = [e for e in events if e.get("type") == "system" and e.get("subtype") == "init"]
    if not init_events:
        raise ProviderUnavailable("cursor CLI stream had no system init event; cannot verify subscription login")
    if len(init_events) != 1:
        raise ToolUseDetected("cursor CLI stream did not contain exactly one system init event")
    init = init_events[0]
    if events[0] is not init:
        raise ToolUseDetected("cursor CLI system init event was not the first stream event")
    if init.get("apiKeySource") != "login":
        raise ProviderUnavailable(
            f"cursor CLI did not confirm subscription login (apiKeySource={init.get('apiKeySource')!r})"
        )
    results = [e for e in events if e.get("type") == "result"]
    if len(results) != 1 or events[-1] is not results[0]:
        raise ToolUseDetected("cursor CLI stream did not end with one terminal result event")
    result = results[0]
    subtype = result.get("subtype")
    if subtype == "error" or result.get("is_error") is True:
        detail = str(result.get("result") or result.get("error") or str(result)[:400])
        raise _cli_error("cursor", detail)
    if subtype != "success" or result.get("is_error") is not False:
        raise ToolUseDetected("cursor CLI terminal result did not explicitly report success")
    texts: list[str] = []
    for event in events:
        if event.get("type") != "assistant":
            continue
        message = event["message"]
        if "content" not in message:
            raise ToolUseDetected("cursor CLI assistant event had no content")
        texts.extend(_cursor_content_texts(message.get("content")))
    return init, result, "".join(texts)


def _parse_partial_ndjson_events(stdout: str) -> list[dict[str, Any]]:
    events = []
    for line in (stdout or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict):
            events.append(event)
    return events


def _stream_auth_or_quota_detail(
    events: list[dict[str, Any]], stderr: str = "", stdout: str = "",
) -> str | None:
    details = []
    for event in events:
        subtype = str(event.get("subtype") or "").lower()
        event_type = event.get("type")
        typed_error = isinstance(event_type, str) and event_type in {"result", "error"}
        if typed_error or event.get("is_error") is True or subtype == "error":
            for key in ("result", "error", "message"):
                value = event.get(key)
                if isinstance(value, str):
                    details.append(value)
                elif isinstance(value, dict):
                    details.append(json.dumps(value, ensure_ascii=False))
    for detail in details:
        if _is_auth_or_rate_error(detail):
            return detail
    for line in _timeout_output_text(stdout).splitlines():
        plain = _strip_ansi(line).strip()
        if plain and not plain.startswith("{") and _is_auth_or_rate_error(plain):
            return plain[-500:]
    stripped = _strip_ansi(stderr or "").strip()
    if stripped and _is_auth_or_rate_error(stripped):
        return stripped[-500:]
    return None


def _cursor_timeout_hard_error(timeout: _CliTimedOut) -> Exception | None:
    stdout = getattr(timeout, "stdout", "") or getattr(timeout, "partial_stdout", "") or ""
    stderr = getattr(timeout, "stderr", "") or getattr(timeout, "partial_stderr", "") or ""
    events = _parse_partial_ndjson_events(stdout)
    detail = _stream_auth_or_quota_detail(events, stderr, stdout)
    if detail:
        return _mark_post_launch_error(_cli_error("cursor", detail))
    for event in events:
        if event.get("type") == "system" and event.get("subtype") == "init" and event.get("apiKeySource") != "login":
            error = ProviderUnavailable(
                "cursor CLI partial stream showed a non-login apiKeySource "
                f"({event.get('apiKeySource')!r}) before timing out"
            )
            return _mark_post_launch_error(error)
    try:
        for index, event in enumerate(events):
            _assert_cursor_event_auditable(event, index)
    except ToolUseDetected as e:
        error = ToolUseDetected(f"cursor CLI partial stream before timeout was not tool-free: {e}")
        return _mark_post_launch_error(error)
    return None


def _contains_tool_payload(value: Any) -> bool:
    if isinstance(value, dict):
        for key, child in value.items():
            compact = _compact_key_name(key)
            if compact in _CLI_TOOL_PAYLOAD_KEYS and child:
                return True
            if compact == "type" and isinstance(child, str) and child in _CLI_TOOL_PART_TYPES:
                return True
            if _contains_tool_payload(child):
                return True
    elif isinstance(value, list):
        return any(_contains_tool_payload(child) for child in value)
    return False


def _claude_timeout_hard_error(timeout: _CliTimedOut) -> Exception | None:
    stdout = getattr(timeout, "stdout", "") or getattr(timeout, "partial_stdout", "") or ""
    stderr = getattr(timeout, "stderr", "") or getattr(timeout, "partial_stderr", "") or ""
    events = _parse_partial_ndjson_events(stdout)
    detail = _stream_auth_or_quota_detail(events, stderr, stdout)
    if detail:
        return _mark_post_launch_error(_cli_error("claude", detail))
    for event in events:
        if event.get("type") == "system" and event.get("subtype") == "init":
            key_source = event.get("apiKeySource")
            if key_source is not None and key_source != "none":
                error = ProviderUnavailable(
                    "claude CLI partial stream did not confirm subscription billing "
                    f"(apiKeySource={key_source!r}) before timing out"
                )
                return _mark_post_launch_error(error)
    if any(_contains_tool_payload(event) for event in events):
        error = ToolUseDetected("claude CLI partial stream before timeout revealed tool use")
        return _mark_post_launch_error(error)
    return None


def _complete_cursor(spec: ModelSpec, system: str, prompt: str, json_schema: dict | None,
                     timeout_s: float, *, max_attempts: int | None = None) -> LLMResponse:
    del max_attempts
    if not math.isfinite(timeout_s) or timeout_s <= 0:
        raise ValueError("timeout_s must be a finite positive number")
    deadline = time.monotonic() + timeout_s
    cmd = _cursor_command()
    cli_model = _cursor_model_id(spec)
    combined = _combined_prompt(system, prompt, json_schema) + "\n"
    with _workdir("atlas-cursor-") as td:
        cwd = _empty_child(Path(td))
        preflight_left = deadline - time.monotonic()
        if preflight_left <= 0:
            raise llm.CallTimedOut("cursor CLI deadline reached before login preflight",
                                   attempts=0, usd_settled=0.0, usd_reserved=0.0)
        _verify_cursor_login(cmd, cwd, preflight_left)
        argv = [
            *cmd, "-p", "--trust", "--model", cli_model, "--mode", "ask",
            "--output-format", "stream-json", "--workspace", cwd,
        ]
        left = deadline - time.monotonic()
        if left <= 0:
            raise llm.CallTimedOut("cursor CLI deadline reached before the prompt was sent",
                                   attempts=0, usd_settled=0.0, usd_reserved=0.0)
        send_timeout = max(0.001, min(timeout_s, left))
        try:
            rc, stdout, stderr, dt = _run_cli(argv, input_text=combined, timeout_s=send_timeout,
                                              cwd=cwd, env=_scrubbed_env(), label="cursor CLI")
        except _CliTimedOut as e:
            _mark_post_launch_error(e)
            hard_error = _cursor_timeout_hard_error(e)
            if hard_error is not None:
                raise hard_error from e
            raise
        try:
            try:
                events = _parse_ndjson_events(stdout)
            except _UnauditableStream as e:
                if rc != 0:
                    raise _cli_error("cursor", stderr or stdout, returncode=rc) from e
                raise ToolUseDetected(f"cursor CLI stream was malformed ({e}); cannot prove no tool use") from e
            if rc != 0 and not events:
                raise _cli_error("cursor", stderr or stdout, returncode=rc)
            _init, result, audited_text = _cursor_audited_answer(events)
            if rc != 0:
                raise _cli_error("cursor", stderr or stdout, returncode=rc)
            reported = result.get("result")
            if not audited_text.strip():
                raise ToolUseDetected("cursor CLI stream had no assistant text; cannot audit the answer")
            if not isinstance(reported, str) or reported.strip() != audited_text.strip():
                raise ToolUseDetected("cursor CLI result text does not match the audited assistant message")
        except Exception as e:
            _ensure_error_attempt_floor(e, 1)
            raise
        return LLMResponse(
            text=audited_text.strip(),
            json=_extract_json(audited_text),
            provider="cursor",
            billing_mode="subscription",
            model=cli_model,
            latency_s=round(dt, 3),
            usd=0.0,
            tokens=_token_counts(result.get("usage")),
            raw=result,
            attempts=1,
        )


def available(provider: str) -> bool:
    """Lightweight local availability check: installed CLI, or an OpenAI key file."""
    try:
        name = _canonical_provider(provider)
    except ValueError:
        return False
    if name == "openai":
        try:
            return llm.KEY_FILE.exists() and bool(llm.KEY_FILE.read_text(encoding="utf-8").strip())
        except OSError:
            return False
    if name == "anthropic":
        try:
            _anthropic_key()
        except ProviderUnavailable:
            return False
        return True
    if name == "cursor":
        try:
            _cursor_command()
        except ProviderUnavailable:
            return False
        return True
    exe = {"claude": "claude", "devin": "devin", "antigravity": "agy"}.get(name)
    return bool(exe and shutil.which(exe))


def provider_available(spec: ModelSpec | str) -> bool:
    """Whether a parsed, valid model spec has its local provider credential or CLI available."""
    try:
        parsed = parse_model_spec(spec)
    except (TypeError, ValueError):
        return False
    return available(parsed.provider)


def complete(spec: ModelSpec | str, system: str, prompt: str, json_schema: dict | None = None,
             timeout_s: float = 180, fallback: str | None = None, *,
             max_output_tokens: int = ANTHROPIC_DEFAULT_MAX_OUTPUT_TOKENS,
             max_attempts: int | None = None) -> LLMResponse:
    """Complete one prompt through the requested provider.

    ``fallback`` is explicit and single-shot: only a retryable, audited primary
    ``ProviderUnavailable`` retries on the fallback spec, and the successful
    response records the primary spec in ``fallback_from``.
    """
    max_attempts = _validated_max_attempts(max_attempts)
    parsed = parse_model_spec(spec)
    backends = {
        "openai": _complete_openai,
        "claude": _complete_claude,
        "devin": _complete_devin,
        "antigravity": _complete_antigravity,
        "cursor": _complete_cursor,
    }

    def run(parsed_spec: ModelSpec) -> LLMResponse:
        kwargs: dict[str, Any] = {}
        if max_attempts is not None:
            kwargs["max_attempts"] = max_attempts
        if parsed_spec.provider == "anthropic":
            return _complete_anthropic(
                parsed_spec, system, prompt, json_schema, timeout_s,
                max_output_tokens=max_output_tokens, **kwargs
            )
        return backends[parsed_spec.provider](parsed_spec, system, prompt, json_schema, timeout_s, **kwargs)

    primary_error = None
    try:
        return run(parsed)
    except ToolUseDetected:
        raise
    except llm.BudgetExceeded:
        raise
    except ProviderUnavailable as e:
        if (fallback is None or getattr(e, "unaudited", None) is True
                or getattr(e, "retryable", None) is False):
            raise
        primary_error = e
    fallback_spec = parse_model_spec(fallback)
    response = run(fallback_spec)
    response.fallback_from = _spec_text(parsed)
    try:
        primary_attempts = max(0, int(getattr(primary_error, "attempts", 0) or 0))
    except (TypeError, ValueError):
        primary_attempts = 0
    settled_value = getattr(primary_error, "usd_settled", None)
    if settled_value is None:
        settled_value = getattr(primary_error, "usd", 0.0)
    try:
        primary_usd = float(settled_value or 0.0)
    except (TypeError, ValueError):
        primary_usd = 0.0
    held_value = getattr(primary_error, "usd_reserved", None)
    if held_value is None:
        held_value = getattr(primary_error, "usd_held", 0.0)
    try:
        primary_usd_held = float(held_value or 0.0)
    except (TypeError, ValueError):
        primary_usd_held = 0.0
    if primary_attempts:
        fallback_attempts = int(response.attempts if response.attempts is not None else 1)
        response.attempts = fallback_attempts + primary_attempts
    if primary_usd:
        response.usd = (float(response.usd or 0.0) + primary_usd) if response.usd is not None else primary_usd
    if primary_usd_held:
        response.usd_held = float(response.usd_held or 0.0) + primary_usd_held
    return response


def call(spec: ModelSpec | str, system: str, prompt: str, json_schema: dict | None = None,
         timeout_s: float = 180, fallback: str | None = None, *,
         max_output_tokens: int = ANTHROPIC_DEFAULT_MAX_OUTPUT_TOKENS,
         max_attempts: int | None = None) -> LLMResponse:
    return complete(
        spec, system, prompt, json_schema=json_schema, timeout_s=timeout_s, fallback=fallback,
        max_output_tokens=max_output_tokens, max_attempts=max_attempts,
    )


__all__ = [
    "LLMResponse",
    "ModelSpec",
    "ProviderResult",
    "ProviderUnavailable",
    "ToolUseDetected",
    "available",
    "call",
    "complete",
    "parse_model_spec",
    "provider_available",
    "reconcile_anthropic_reservation",
]
