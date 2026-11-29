"""Provider routing for the Atlas triager.

The triager uses one small response shape whether a model came through a
subscription CLI or through the hard-capped OpenAI API path in ``atlas.llm``.
Only the providers implemented here are routable; in particular the Devin CLI
is restricted to standard-speed SWE-2.1 models.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import llm


class ProviderUnavailable(Exception):
    """The selected provider is missing, unauthenticated, rate-limited, or timed out."""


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


_PROVIDER_NAMES = {
    "claude": "claude",
    "claude_cli": "claude",
    "devin": "devin",
    "devin_cli": "devin",
    "antigravity": "antigravity",
    "agy": "antigravity",
    "openai": "openai",
    "openai_api": "openai",
}

_ALIASES = {
    "opus": ModelSpec("claude", "claude-opus-5-5"),
    "sonnet": ModelSpec("claude", "claude-sonnet-5-5"),
    "swe-2.1": ModelSpec("devin", "swe-2-1-xhigh"),
    "neon": ModelSpec("antigravity", "gemini-4-neon"),
    "hydrogen": ModelSpec("antigravity", "gemini-4-hydrogen"),
    "sol": ModelSpec("openai", "gpt-6.1-sol", "medium"),
    "luna": ModelSpec("openai", "gpt-6-luna", "medium"),
}

CLAUDE_MODELS = frozenset({"claude-opus-5-5", "claude-sonnet-5-5"})
DEVIN_MODELS = frozenset({"swe-2-1-medium", "swe-2-1-high", "swe-2-1-xhigh"})
ANTIGRAVITY_MODELS = frozenset({"gemini-4-neon", "gemini-4-hydrogen"})
OPENAI_MODELS = frozenset(llm.PRICES)
_DEVIN_BASE_MODELS = frozenset({"swe-2-1", "swe-2.1"})
_DEVIN_EFFORTS = frozenset({"medium", "high", "xhigh"})
_ANTIGRAVITY_EFFORTS = frozenset({"low", "medium", "high", "xhigh"})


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
    elif spec.provider == "openai":
        if spec.model not in OPENAI_MODELS:
            raise ValueError(f"openai backend does not know priced model {spec.model!r}")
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

    inp = integer("input_tokens", "prompt_tokens", "total_prompt_tokens")
    out = integer("output_tokens", "completion_tokens", "total_completion_tokens")
    cached = integer("cached_tokens", "cache_read_tokens", "cache_read_input_tokens", "total_cached_tokens")
    input_details = usage.get("input_tokens_details")
    if not cached and isinstance(input_details, dict):
        value = input_details.get("cached_tokens")
        cached = int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0
    thinking = integer("thinking_tokens", "reasoning_tokens")
    output_details = usage.get("output_tokens_details")
    if not thinking and isinstance(output_details, dict):
        value = output_details.get("reasoning_tokens")
        thinking = int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0
    cache_creation = integer("cache_creation_input_tokens", "cache_creation_tokens")
    total = integer("total_tokens") or inp + out + (0 if input_includes_cached else cached + cache_creation)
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
        raise ProviderUnavailable(f"{label} executable not found") from e
    try:
        stdout, stderr = proc.communicate(input=input_text, timeout=timeout_s)
    except subprocess.TimeoutExpired as e:
        _kill_process_tree(proc)
        try:
            proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        raise ProviderUnavailable(f"{label} timed out after {timeout_s:g}s") from e
    return proc.returncode or 0, stdout or "", stderr or "", time.perf_counter() - t0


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
                     timeout_s: float) -> LLMResponse:
    del timeout_s
    try:
        r = llm.call(spec.model, system, prompt, effort=spec.effort or "medium", json_schema=json_schema)
    except FileNotFoundError as e:
        raise ProviderUnavailable("openai API key file is missing") from e
    except llm.BudgetExceeded:
        raise
    except RuntimeError as e:
        if _is_auth_or_rate_error(str(e)):
            raise ProviderUnavailable(f"openai API unavailable: {e}") from e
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
    )


def _claude_subscription_status(exe: str) -> dict[str, Any]:
    if llm._auth_ok:
        return llm._auth_ok[0]
    rc, stdout, stderr, _ = _run_cli([exe, "auth", "status"], timeout_s=30,
                                     cwd=str(Path.home()), env=llm.claude_env(), label="claude auth")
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
    llm._auth_ok.append(status)
    return status


def _check_claude_budget() -> None:
    if llm.claude_spent() >= llm.CLAUDE_CAP_USD:
        raise llm.BudgetExceeded(f"Claude ledger ${llm.claude_spent():.4f} reached cap ${llm.CLAUDE_CAP_USD}")
    stop = llm._overhead.get("stop")
    if stop:
        raise llm.BudgetExceeded(stop)
    if llm.CLAUDE_MAX_CALLS and llm.claude_calls() >= llm.CLAUDE_MAX_CALLS:
        raise llm.BudgetExceeded(f"Claude ledger reached {llm.claude_calls()} calls (cap {llm.CLAUDE_MAX_CALLS})")


def _record_claude_call(model: str, envelope: dict[str, Any], wall_s: float) -> float:
    usd = float(envelope.get("total_cost_usd") or 0.0)
    api_s = (envelope.get("duration_api_ms") or 0) / 1000
    overhead = max(0.0, wall_s - api_s)
    used = sorted((envelope.get("modelUsage") or {}).keys()) or [model]
    limits = envelope.get("rate_limit_info") if isinstance(envelope.get("rate_limit_info"), dict) else {}
    windows = limits.get("unifiedWindows") or {}
    utilization = {k: w.get("utilization") for k, w in windows.items() if isinstance(w, dict)}
    with llm._lock:
        llm._overhead["s"] += overhead
        led = llm._read_claude_ledger()
        led.setdefault("usd", 0.0)
        led.setdefault("calls", 0)
        led["usd"] = round(led["usd"] + usd, 6)
        led["calls"] += 1
        led.setdefault("log", []).append({
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "tag": "providers", "model": model,
            "model_used": used, "api_key_source": envelope.get("apiKeySource"),
            "wall_s": round(wall_s, 3), "duration_ms": envelope.get("duration_ms"),
            "duration_api_ms": envelope.get("duration_api_ms"), "cli_overhead_s": round(overhead, 3),
            "usd_api_equiv": round(usd, 6), "utilization": utilization,
        })
        llm.CLAUDE_LEDGER.parent.mkdir(parents=True, exist_ok=True)
        tmp = llm.CLAUDE_LEDGER.with_suffix(".tmp")
        tmp.write_text(json.dumps(led), encoding="utf-8")
        tmp.replace(llm.CLAUDE_LEDGER)
    hot = {k: v for k, v in utilization.items() if isinstance(v, (int, float)) and v >= llm.CLAUDE_MAX_UTILIZATION}
    if hot:
        llm._overhead.setdefault("stop", f"subscription utilization {hot} >= {llm.CLAUDE_MAX_UTILIZATION}")
    return usd


def _complete_claude(spec: ModelSpec, system: str, prompt: str, json_schema: dict | None,
                     timeout_s: float) -> LLMResponse:
    exe = _executable("claude")
    _check_claude_budget()
    _claude_subscription_status(exe)
    user_prompt = prompt + "\n\nAnswer with one JSON object only, no prose, no code fences."
    argv = [exe, "-p", "--model", spec.model, "--tools", "", "--output-format", "json",
            "--no-session-persistence", "--strict-mcp-config", "--setting-sources", "",
            "--system-prompt", system]
    if spec.effort:
        argv.extend(["--effort", spec.effort])
    if json_schema is not None:
        argv.extend(["--json-schema", json.dumps(json_schema, separators=(",", ":"), ensure_ascii=False)])
    rc, stdout, stderr, dt = _run_cli(argv, input_text=user_prompt, timeout_s=timeout_s,
                                      cwd=str(Path.home()), env=llm.claude_env(), label="claude CLI")
    if rc != 0:
        raise _cli_error("claude", stderr or stdout, returncode=rc)
    try:
        envelope = json.loads(stdout)
    except json.JSONDecodeError as e:
        raise RuntimeError(f"claude CLI returned non-JSON output: {_strip_ansi(stdout or stderr)[-300:]}") from e
    text = envelope.get("result") or ""
    if envelope.get("is_error"):
        detail = f"claude CLI error ({envelope.get('api_error_status') or envelope.get('terminal_reason')}): {text[:200]}"
        if envelope.get("api_error_status") == 429 or _is_auth_or_rate_error(detail):
            raise ProviderUnavailable(detail)
        raise RuntimeError(detail)
    usd = _record_claude_call(spec.model, envelope, dt)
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
    )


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


def _complete_devin(spec: ModelSpec, system: str, prompt: str, json_schema: dict | None,
                    timeout_s: float) -> LLMResponse:
    model = _devin_model_id(spec)
    exe = _executable("devin")
    combined = _combined_prompt(system, prompt, json_schema)
    with _workdir("atlas-devin-") as td:
        root = Path(td)
        prompt_file = root / "prompt.txt"
        export_file = root / "export.json"
        prompt_file.write_text(combined, encoding="utf-8")
        argv = [
            exe, "--process-model", "in-process", "--model", model,
            "--respect-workspace-trust", "false", "--verbosity", "0",
            "--prompt-file", str(prompt_file), "--export", str(export_file), "--print",
        ]
        rc, stdout, stderr, dt = _run_cli(argv, timeout_s=timeout_s, cwd=td, label="devin CLI")
        if rc != 0:
            raise _cli_error("devin", stderr or stdout, returncode=rc)
        export: Any = {}
        try:
            export = json.loads(export_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            export = {}
        text = _strip_ansi(stdout).strip()
        return LLMResponse(
            text=text,
            json=_extract_json(text),
            provider="devin",
            billing_mode="subscription",
            model=model,
            latency_s=round(dt, 3),
            usd=0.0,
            tokens=_devin_export_tokens(export),
            raw={"export": export, "stderr": stderr[-1000:]},
        )


def _parse_ndjson_events(stdout: str) -> list[dict[str, Any]]:
    events = []
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict):
            events.append(event)
    return events


def _complete_antigravity(spec: ModelSpec, system: str, prompt: str, json_schema: dict | None,
                          timeout_s: float) -> LLMResponse:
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
    input_text = json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n"
    with _workdir("atlas-agy-") as td:
        argv = [
            exe, "--input-format", "stream-json", "--output-format", "stream-json",
            "--model", cli_model, "--disable-slash-commands", "--mode", "plan",
            "--print-timeout", f"{timeout_s:g}s",
        ]
        if json_schema is not None:
            argv.extend(["--json-schema", json.dumps(json_schema, separators=(",", ":"), ensure_ascii=False)])
        argv.append("-p=")
        rc, stdout, stderr, dt = _run_cli(argv, input_text=input_text, timeout_s=timeout_s,
                                          cwd=td, label="antigravity CLI")
        if rc != 0:
            raise _cli_error("antigravity", stderr or stdout, returncode=rc)
        events = _parse_ndjson_events(stdout)
        result_event = None
        for event in events:
            if event.get("event") == "result":
                result_event = event
        if result_event is None:
            raise _cli_error("antigravity", stderr or stdout or "no result event")
        result = result_event.get("result") if isinstance(result_event.get("result"), dict) else {}
        status = str(result.get("status") or "").upper()
        error = str(result.get("error") or "")
        if error or (status and status not in {"SUCCESS", "OK", "COMPLETED"}):
            raise _cli_error("antigravity", error or str(result)[:500])
        text = str(result.get("response") or result.get("text") or "")
        return LLMResponse(
            text=text,
            json=_extract_json(text),
            provider="antigravity",
            billing_mode="subscription",
            model=cli_model,
            latency_s=round(dt, 3),
            usd=0.0,
            tokens=_token_counts(result.get("usage")),
            raw=result_event,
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
    exe = {"claude": "claude", "devin": "devin", "antigravity": "agy"}.get(name)
    return bool(exe and shutil.which(exe))


def complete(spec: ModelSpec | str, system: str, prompt: str, json_schema: dict | None = None,
             timeout_s: float = 180, fallback: str | None = None) -> LLMResponse:
    """Complete one prompt through the requested provider.

    ``fallback`` is explicit and single-shot: only a primary ``ProviderUnavailable``
    retries on the fallback spec, and the successful response records the primary
    spec in ``fallback_from``.
    """
    parsed = parse_model_spec(spec)
    backends = {
        "openai": _complete_openai,
        "claude": _complete_claude,
        "devin": _complete_devin,
        "antigravity": _complete_antigravity,
    }
    try:
        return backends[parsed.provider](parsed, system, prompt, json_schema, timeout_s)
    except ProviderUnavailable:
        if fallback is None:
            raise
    fallback_spec = parse_model_spec(fallback)
    response = backends[fallback_spec.provider](fallback_spec, system, prompt, json_schema, timeout_s)
    response.fallback_from = _spec_text(parsed)
    return response


__all__ = [
    "LLMResponse",
    "ModelSpec",
    "ProviderUnavailable",
    "available",
    "complete",
    "parse_model_spec",
]
