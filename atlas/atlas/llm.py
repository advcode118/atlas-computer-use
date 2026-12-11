"""OpenAI Responses calls with a hard-capped spend ledger.

The ledger refuses a call before sending it if the call's worst case (all input uncached plus the full output
allowance) would take total spend past the cap. Spend is written after every call, under a file lock.
"""
from __future__ import annotations

import atexit
import contextlib
import json
import math
import os
import re
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path

import httpx

_ORIG_HTTPX_POST = httpx.post
_HTTP_CLIENT_LOCK = threading.Lock()
_HTTP_CLIENT: httpx.Client | None = None
_HTTP_CLIENT_LIMITS = httpx.Limits(max_keepalive_connections=16, max_connections=32, keepalive_expiry=15.0)


def _http_client() -> httpx.Client:
    """Thread-safe lazily initialized keep-alive HTTP client for sequential Responses calls."""
    global _HTTP_CLIENT
    client = _HTTP_CLIENT
    if client is not None and not client.is_closed:
        return client
    with _HTTP_CLIENT_LOCK:
        if _HTTP_CLIENT is None or _HTTP_CLIENT.is_closed:
            _HTTP_CLIENT = httpx.Client(limits=_HTTP_CLIENT_LIMITS)
        return _HTTP_CLIENT


def _close_http_client() -> None:
    global _HTTP_CLIENT
    with _HTTP_CLIENT_LOCK:
        client, _HTTP_CLIENT = _HTTP_CLIENT, None
    if client is not None:
        with contextlib.suppress(Exception):
            client.close()


atexit.register(_close_http_client)


def _http_post(url: str, *, json: dict, timeout: float, headers: dict[str, str]) -> httpx.Response:
    if httpx.post is not _ORIG_HTTPX_POST:
        return httpx.post(url, json=json, timeout=timeout, headers=headers)
    return _http_client().post(url, json=json, timeout=timeout, headers=headers)


class _StreamedHTTPResponse:
    """Small response-shaped wrapper for a fully consumed Responses SSE stream."""

    def __init__(self, status_code: int, data: dict | None, text: str = ""):
        self.status_code = status_code
        self._data = data
        self.text = text

    def json(self) -> dict:
        if self._data is None:
            raise ValueError("stream error response has no JSON body")
        return self._data


def _response_text(r) -> str:
    try:
        return r.text
    except httpx.ResponseNotRead:
        r.read()
        return r.text


def _sse_events(lines):
    """Yield ``(event_name, data)`` pairs from server-sent-event lines."""

    def flush(event_name: str, data_lines: list[str]):
        if data_lines:
            return event_name, "\n".join(data_lines)
        return None

    event_name = ""
    data_lines: list[str] = []
    for raw in lines:
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", "replace")
        line = str(raw).rstrip("\r")
        if not line:
            item = flush(event_name, data_lines)
            if item is not None:
                yield item
            event_name, data_lines = "", []
        elif line.startswith(":"):
            continue
        elif line.startswith("event:"):
            event_name = line[len("event:"):].strip()
        elif line.startswith("data:"):
            data = line[len("data:"):]
            data_lines.append(data[1:] if data.startswith(" ") else data)
    item = flush(event_name, data_lines)
    if item is not None:
        yield item


def _consume_stream_response(r, on_text_delta: Callable[[str], None] | None) -> _StreamedHTTPResponse:
    """Consume one Responses SSE stream and fold it back into the ordinary response object shape."""
    if r.status_code != 200:
        return _StreamedHTTPResponse(r.status_code, None, _response_text(r))
    final: dict | None = None
    deltas: list[str] = []
    done_texts: list[str] = []
    malformed = 0
    for event_name, raw_data in _sse_events(r.iter_lines()):
        if raw_data == "[DONE]":
            break
        try:
            event = json.loads(raw_data)
        except (TypeError, ValueError):
            malformed += 1
            continue
        if not isinstance(event, dict):
            malformed += 1
            continue
        event_type = event.get("type") or event_name
        if event_type == "response.output_text.delta":
            delta = event.get("delta")
            if isinstance(delta, str) and delta:
                deltas.append(delta)
                if on_text_delta is not None:
                    with contextlib.suppress(Exception):
                        on_text_delta(delta)
        elif event_type == "response.output_text.done":
            text = event.get("text")
            if isinstance(text, str):
                done_texts.append(text)
        elif event_type in ("response.completed", "response.failed", "response.incomplete"):
            response = event.get("response")
            if isinstance(response, dict):
                final = response
    if final is None:
        final = {"status": None, "usage": None, "output": []}
    if malformed and isinstance(final, dict):
        final.setdefault("stream_malformed_events", malformed)
    if isinstance(final, dict) and not final.get("output"):
        text = "".join(done_texts) if done_texts else "".join(deltas)
        if text:
            final["output"] = [{"type": "message", "content": [{"type": "output_text", "text": text}]}]
    return _StreamedHTTPResponse(r.status_code, final if isinstance(final, dict) else {}, "")


def _http_stream_post(url: str, *, json: dict, timeout: float, headers: dict[str, str],
                      on_text_delta: Callable[[str], None] | None = None) -> _StreamedHTTPResponse:
    """POST with ``stream=True`` transport semantics while preserving the monkeypatched-httpx.post test seam."""
    if httpx.post is not _ORIG_HTTPX_POST:
        return _consume_stream_response(httpx.post(url, json=json, timeout=timeout, headers=headers), on_text_delta)
    with _http_client().stream("POST", url, json=json, timeout=timeout, headers=headers) as r:
        return _consume_stream_response(r, on_text_delta)

KEY_FILE = Path(os.environ.get("ATLAS_OPENAI_KEY_FILE", Path.home() / ".cu-optimisation" / "openai.key"))
LEDGER = Path(os.environ.get("ATLAS_LEDGER", Path.home() / ".cu-optimisation" / "openai-spend-atlas.json"))
CAP_USD = float(os.environ.get("ATLAS_CAP_USD", "15.0"))

# USD per million tokens, Standard tier (developers.openai.com/api/docs/pricing, read 8 Dec 2026).
# ``tier_multipliers`` multiply every token-class rate.  Fast/priority is 2x Standard; Flex is 0.5x
# where OpenAI still supports it (not gpt-6.2-sol).  Cache-write rates are total rates, not surcharges.
PRICES = {
    "gpt-6.1-sol": {
        "in": 2.0, "cached": 0.10, "out": 10.0, "cache_write_30m": 2.50, "cache_write_12h": 5.0,
        "tier_multipliers": {"auto": 1.0, "default": 1.0, "fast": 2.0, "priority": 2.0, "flex": 0.5},
    },
    "gpt-6.2-sol": {
        "in": 2.0, "cached": 0.10, "out": 10.0, "cache_write_30m": 2.50, "cache_write_12h": 5.0,
        "tier_multipliers": {"auto": 1.0, "default": 1.0, "fast": 2.0, "priority": 2.0},
    },
    "gpt-6-luna": {
        "in": 0.10, "cached": 0.01, "out": 0.50, "cache_write_30m": 0.125, "cache_write_12h": 0.25,
        "tier_multipliers": {"auto": 1.0, "default": 1.0, "fast": 2.0, "priority": 2.0, "flex": 0.5},
    },
}

class _Lock:
    """Cross-process + cross-thread lock for one ledger file (lock file created with O_EXCL).

    The ledger path is resolved when the lock is taken, so tests/embedders can patch the module path and each
    ledger family (OpenAI vs Claude) serializes on its own lock file rather than whichever OpenAI ledger a
    process happens to use.
    """

    _t = threading.RLock()  # in-process serialization is tiny compared with the cross-process lock file

    def __init__(self, ledger_name: str = "LEDGER"):
        self.ledger_name = ledger_name

    def _ledger(self) -> Path:
        return Path(globals()[self.ledger_name])

    def __enter__(self):
        self._t.acquire()
        try:
            ledger = self._ledger()
            # A fresh machine (or CI runner) has no ledger folder yet; os.open below would raise FileNotFoundError.
            ledger.parent.mkdir(parents=True, exist_ok=True)
            path = str(ledger) + ".lock"
            t0 = time.time()
            while True:
                try:
                    self.fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                    return self
                except FileExistsError:
                    try:
                        if time.time() - os.path.getmtime(path) > 60:  # stale lock from a killed process
                            os.remove(path)
                    except OSError:
                        pass
                    if time.time() - t0 > 120:
                        raise TimeoutError("ledger lock")
                    time.sleep(0.05)
        except BaseException:
            # Never leave the thread lock held when the lock file can't be taken, or every later call deadlocks.
            self._t.release()
            raise

    def __exit__(self, *a):
        os.close(self.fd)
        os.remove(str(self._ledger()) + ".lock")
        self._t.release()


_lock = _Lock("LEDGER")


class ProviderUnavailable(Exception):
    """The model provider could not be reached or its local CLI never initialized."""


class BudgetExceeded(RuntimeError):
    pass


WINDOWS_PROCESS_INIT_FAILURES = frozenset({
    0xC000007B,  # STATUS_INVALID_IMAGE_FORMAT
    0xC0000135,  # STATUS_DLL_NOT_FOUND
    0xC0000139,  # STATUS_ENTRYPOINT_NOT_FOUND
    0xC0000142,  # STATUS_DLL_INIT_FAILED
    0xC0000143,  # STATUS_MISSING_SYSTEMFILE
    0xC0000145,  # STATUS_APP_INIT_FAILURE
})
CLAUDE_PROCESS_INIT_RETRY_DELAY_S = 3.0


def windows_process_init_failure(returncode, stdout: str = "", stderr: str = "", duration_s: float = 0.0) -> bool:
    """The narrow empty-output fast-fail signature of a Windows process that never reached user code."""
    try:
        rc = int(returncode)
    except (TypeError, ValueError):
        return False
    unsigned = rc & 0xFFFFFFFF
    return (unsigned == 0xC0000142 and not str(stdout or "").strip()
            and not str(stderr or "").strip() and float(duration_s or 0.0) < 2.0)


_QUOTA_CODES = ("project_spend_limit_exceeded", "insufficient_quota", "billing_hard_limit_reached")


def _key() -> str:
    return KEY_FILE.read_text().strip()


def _load() -> dict:
    if LEDGER.exists():
        return json.loads(LEDGER.read_text())
    return {"cap_usd": CAP_USD, "prices": PRICES, "calls": [], "reservations": {}}


def _write_ledger(led: dict) -> None:
    LEDGER.parent.mkdir(parents=True, exist_ok=True)
    tmp = LEDGER.with_name(f"{LEDGER.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex}.tmp")
    tmp.write_text(json.dumps(led, indent=1), encoding="utf-8")
    tmp.replace(LEDGER)


def _reservation_map(led: dict) -> dict:
    reservations = led.setdefault("reservations", {})
    if not isinstance(reservations, dict):
        raise RuntimeError(f"OpenAI spend ledger {LEDGER} has a malformed reservations object")
    return reservations


def _ledger_totals(led: dict) -> tuple[float, float]:
    calls = led.setdefault("calls", [])
    if not isinstance(calls, list):
        raise RuntimeError(f"OpenAI spend ledger {LEDGER} has a malformed calls object")
    spent_total = sum(float(c.get("usd") or 0.0) for c in calls if isinstance(c, dict))
    reserved_total = sum(float(r.get("usd") or 0.0) for r in _reservation_map(led).values() if isinstance(r, dict))
    return spent_total, reserved_total


def spent() -> float:
    with _lock:
        spent_total, _ = _ledger_totals(_load())
        return round(spent_total, 6)


def reserved() -> float:
    with _lock:
        _, reserved_total = _ledger_totals(_load())
        return round(reserved_total, 6)


def _reserve(model: str, worst: float, tag: str, effort: str) -> str:
    reservation_id = uuid.uuid4().hex
    with _lock:
        led = _load()
        spent_total, reserved_total = _ledger_totals(led)
        total = spent_total + reserved_total
        if total + worst > CAP_USD:
            raise BudgetExceeded(
                f"spent/reserved ${total:.4f}; worst case ${worst:.4f} would pass cap ${CAP_USD}"
            )
        _reservation_map(led)[reservation_id] = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "created_epoch": time.time(), "model": model,
            "tag": tag, "effort": effort, "usd": worst, "status": "reserved",
        }
        _write_ledger(led)
    return reservation_id


def _finish_reservation(reservation_id: str, entry: dict | None) -> None:
    """Settle a reservation: record the actual call, or release it after a known-unbilled failure."""
    with _lock:
        led = _load()
        _reservation_map(led).pop(reservation_id, None)
        if entry is not None:
            led.setdefault("calls", []).append(entry)
        _write_ledger(led)


def _mark_unreconciled(reservation_id: str, reason: str) -> None:
    """Keep an ambiguous charge reserved at its worst case.

    A read timeout, a reset after the request was sent, a 5xx or a malformed 200 can all follow a request the
    provider accepted and billed.  The worst-case reservation therefore stays on the ledger and keeps counting
    against the cap until someone reconciles it by hand with ``reconcile_reservation``.  There is no age-based
    release, and a crash between reserve and settle leaves the reservation in place for the same reason.
    """
    with _lock:
        led = _load()
        reservation = _reservation_map(led).get(reservation_id)
        if isinstance(reservation, dict):
            reservation["status"] = "unreconciled"
            reservation["reason"] = reason[:300]
            reservation["unreconciled_ts"] = time.strftime("%Y-%m-%dT%H:%M:%S")
            _write_ledger(led)


def reconcile_reservation(reservation_id: str, actual_usd: float) -> None:
    """Manual reconciliation: replace a held reservation with the actual charge from the provider's billing."""
    try:
        actual = float(actual_usd)
    except (TypeError, ValueError) as e:
        raise ValueError("actual_usd must be a finite, non-negative number") from e
    if isinstance(actual_usd, bool) or not math.isfinite(actual) or actual < 0:
        raise ValueError("actual_usd must be a finite, non-negative number")
    with _lock:
        led = _load()
        reservation = _reservation_map(led).pop(reservation_id, None)
        if not isinstance(reservation, dict):
            raise KeyError(reservation_id)
        led.setdefault("calls", []).append({
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "model": reservation.get("model"), "tag": reservation.get("tag"),
            "effort": reservation.get("effort"), "usd": round(actual, 6), "status": "reconciled",
            "reconciled_from": reservation_id, "reserved_usd": reservation.get("usd"),
        })
        _write_ledger(led)


# Failures raised before any request bytes reach the provider: nothing can have been billed.
_UNSENT_ERRORS = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.UnsupportedProtocol)


def _tier_multiplier(model: str, service_tier: str | None) -> float:
    tier = (service_tier or "default").strip().lower()
    multiplier = (PRICES[model].get("tier_multipliers") or {}).get(tier)
    if multiplier is None:
        raise ValueError(f"unknown or unpriced OpenAI service tier {tier!r} for {model}")
    return float(multiplier)


def _cache_write_counts(usage: dict) -> tuple[int, int, int]:
    """Return ``(write_total, ttl_30m, ttl_12h)``; unapportioned writes conservatively count as 12h."""
    details = usage.get("input_tokens_details") or {}
    write_total = int(details.get("cache_write_tokens") or 0)
    write_details = details.get("cache_write_tokens_details") or {}
    ttl_30m = write_details.get("ttl_30m_tokens")
    ttl_12h = write_details.get("ttl_12h_tokens")
    if _count(ttl_30m) is not None and _count(ttl_12h) is not None and ttl_30m + ttl_12h == write_total:
        return write_total, int(ttl_30m), int(ttl_12h)
    return write_total, 0, write_total


def cost(model: str, usage: dict, service_tier: str | None = None) -> float:
    p = PRICES[model]
    multiplier = _tier_multiplier(model, service_tier)
    inp = usage.get("input_tokens", 0)
    details = usage.get("input_tokens_details") or {}
    cached = details.get("cached_tokens", 0) or 0
    write_total, write_30m, write_12h = _cache_write_counts(usage)
    ordinary = inp - cached - write_total
    out = usage.get("output_tokens", 0)
    return (
        ordinary * p["in"]
        + cached * p["cached"]
        + write_30m * p["cache_write_30m"]
        + write_12h * p["cache_write_12h"]
        + out * p["out"]
    ) * multiplier / 1e6


def _input_token_upper_bound(system: str, user: str, schema_text: str = "") -> int:
    return max(1, len(system.encode("utf-8")) + len(user.encode("utf-8")) + len(schema_text.encode("utf-8")) + 512)


class CallFailed(RuntimeError):
    """An OpenAI call that produced no usable reply after every allowed attempt.

    Fields, so a caller can count what this call may have spent even though it raised:

    - ``attempts``: requests that may have reached the provider, including ones that later timed out, were reset,
      or got a 5xx.  Requests refused before any bytes were sent (connect errors) are not counted.
    - ``usd_settled``: dollars settled on the ledger as known charges for those attempts.
    - ``usd_reserved``: worst-case dollars still held on the ledger as ``unreconciled`` reservations for attempts
      whose charge is unknown (timeouts, resets, 5xx, malformed or usage-less 200s).  Treat it as possible spend.
    """

    def __init__(self, message: str, *, attempts: int = 0, usd_settled: float = 0.0, usd_reserved: float = 0.0):
        super().__init__(message)
        self.attempts = attempts
        self.usd_settled = usd_settled
        self.usd_reserved = usd_reserved


class CallTimedOut(CallFailed):
    """The call ran out of time (its own ``deadline``, or an HTTP timeout after a request was sent).

    It carries the same ``attempts`` / ``usd_settled`` / ``usd_reserved`` fields as ``CallFailed``.
    """


def _count(value) -> int | None:
    """A token count: a finite, non-negative integer (a float with an integral value is accepted)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or value < 0 or value != int(value):
        return None
    return int(value)


def valid_usage(usage) -> bool:
    """True when ``usage`` has finite, non-negative input/output token counts we can price.

    Optional detail counts (cached, cache writes, reasoning) must be valid too when present.  Cached-read plus
    cache-write tokens cannot exceed input, and a write-lifetime breakdown must sum to the write total.
    """
    if not isinstance(usage, dict):
        return False
    inp, out = _count(usage.get("input_tokens")), _count(usage.get("output_tokens"))
    if inp is None or out is None:
        return False
    for details_key, key in (("input_tokens_details", "cached_tokens"), ("output_tokens_details", "reasoning_tokens")):
        details = usage.get(details_key)
        if details is None:
            continue
        if not isinstance(details, dict):
            return False
        if details.get(key) is not None and _count(details.get(key)) is None:
            return False
    input_details = usage.get("input_tokens_details") or {}
    if not isinstance(input_details, dict):
        return False
    write_total = input_details.get("cache_write_tokens")
    if write_total is not None and _count(write_total) is None:
        return False
    write_total = _count(write_total or 0)
    write_details = input_details.get("cache_write_tokens_details")
    if write_details is not None:
        if not isinstance(write_details, dict):
            return False
        ttl_30m = _count(write_details.get("ttl_30m_tokens"))
        ttl_12h = _count(write_details.get("ttl_12h_tokens"))
        if ttl_30m is None or ttl_12h is None or ttl_30m + ttl_12h != write_total:
            return False
    cached = _count(input_details.get("cached_tokens") or 0)
    return cached is not None and write_total is not None and cached + write_total <= inp


def _deadline_value(deadline: float | Callable[[], float | None] | None) -> float | None:
    return deadline() if callable(deadline) else deadline


_SERVICE_TIER_VALUES = {"auto", "default", "flex", "fast", "priority"}
_STAGE_ALIASES = {
    "PLAN": ("PLAN", "PLANNER"),
    "SCRIPT": ("SCRIPT", "WRITE", "WRITER"),
    "WRITE": ("WRITE", "WRITER", "SCRIPT"),
    "VERIFY": ("VERIFY", "VERIFIER"),
    "PATCH": ("PATCH", "REPAIR", "WRITER"),
    "REPAIR": ("REPAIR", "PATCH", "WRITER"),
    "MATCH": ("MATCH", "MATCHER"),
}


def _stage_env_names(tag: str) -> list[str]:
    """Env-var suffixes for a ledger tag: exact stage first, then stage-family aliases."""
    raw = re.sub(r"[^A-Z0-9]+", "_", (tag or "").split(":", 1)[0].strip().upper()).strip("_")
    if not raw:
        return []
    base = raw.split("_", 1)[0]
    names = [raw]
    alias_keys = [base]
    if base not in _STAGE_ALIASES:
        alias_keys.extend(token for token in reversed(raw.split("_")) if token in _STAGE_ALIASES)
    for key in alias_keys:
        for alias in _STAGE_ALIASES.get(key, (key,)):
            if alias not in names:
                names.append(alias)
    return names


def _service_tier_config(model: str, tag: str) -> str:
    """Opt-in Responses ``service_tier``; a stage-specific env var beats the global one."""
    value = ""
    for stage in _stage_env_names(tag):
        value = (os.environ.get(f"ATLAS_OPENAI_SERVICE_TIER_{stage}") or "").strip().lower()
        if value:
            break
    if not value:
        value = (os.environ.get("ATLAS_OPENAI_SERVICE_TIER") or "").strip().lower()
    if not value:
        return ""
    if value not in _SERVICE_TIER_VALUES:
        raise ValueError(
            f"unsupported ATLAS_OPENAI_SERVICE_TIER {value!r}; expected one of {sorted(_SERVICE_TIER_VALUES)}"
        )
    if value == "flex" and "flex" not in (PRICES[model].get("tier_multipliers") or {}):
        raise ValueError(f"OpenAI Flex processing is not priced/available for {model}")
    return value


_PROMPT_CACHE_MODE_VALUES = {"legacy", "system", "turns", "off"}


def _prompt_cache_config(tag: str) -> tuple[str, str, str]:
    """Prompt-cache mode for one tagged call.

    ``legacy`` is OpenAI implicit caching (the old default). ``system`` uses an explicit
    breakpoint on a leading developer-message system prompt, so dynamic user evidence is not
    written to cache. ``turns`` also marks the opening, the previous turn and the last message of a conversation, so
    callers that start from the same opening share it; it is the default for the pilot's solvers.
    ``off`` is explicit mode without breakpoints: no cache reads or writes.
    Verifier calls default to ``off`` because the large evidence payload is almost never a
    repeated prefix; in the v6 cold ledger it had zero cached tokens while every call paid
    the cache-write rate. Operators can opt back in with a mode override.
    """
    key = (os.environ.get("ATLAS_OPENAI_PROMPT_CACHE_KEY") or "").strip()
    ttl = (os.environ.get("ATLAS_OPENAI_PROMPT_CACHE_TTL") or "").strip().lower()
    if ttl and ttl not in ("30m", "12h"):
        raise ValueError("ATLAS_OPENAI_PROMPT_CACHE_TTL must be '30m' or '12h'")
    explicit = os.environ.get("ATLAS_OPENAI_PROMPT_CACHE_EXPLICIT") == "1"
    stage_names = _stage_env_names(tag)
    mode = ""
    mode_env = "ATLAS_OPENAI_PROMPT_CACHE_MODE"
    for stage in stage_names:
        candidate_env = f"ATLAS_OPENAI_PROMPT_CACHE_MODE_{stage}"
        mode = (os.environ.get(candidate_env) or "").strip().lower()
        if mode:
            mode_env = candidate_env
            break
    if not mode:
        mode = (os.environ.get(mode_env) or "").strip().lower()
    if mode and mode not in _PROMPT_CACHE_MODE_VALUES:
        raise ValueError(f"{mode_env} must be one of {sorted(_PROMPT_CACHE_MODE_VALUES)}")
    if explicit:
        return key, ttl, "system"
    if mode:
        return key, ttl, mode
    if any(stage in {"VERIFY", "VERIFIER"} for stage in stage_names):
        return key, ttl, "off"
    if "PILOT_ROUTE" in stage_names:
        return key, ttl, "system"
    if "PILOT" in stage_names:
        return key, ttl, "turns"
    return key, ttl, "legacy"


def _breakpointed(message: dict) -> dict:
    """The message with a prompt-cache breakpoint at its end."""
    return {**message, "content": [{"type": "input_text", "text": str(message["content"]),
                                    "prompt_cache_breakpoint": {"mode": "explicit"}}]}


def _worst_case_usd(model: str, est_in: int, max_out: int, service_tier: str, cache_ttl: str,
                    cache_mode: str = "legacy", system_est_in: int = 0) -> float:
    """Reservation worst case for this request's tier and cache-write exposure."""
    p = PRICES[model]
    multiplier = _tier_multiplier(model, service_tier or "default")
    input_cost = est_in * p["in"]
    if cache_mode != "off" and est_in >= 1024:
        write_rate = p["cache_write_12h" if cache_ttl == "12h" else "cache_write_30m"]
        if cache_mode == "system":
            # Only the stable system prefix is breakpointed in system mode.  The rest of the
            # input remains ordinary uncached input even if it is large or unique.
            write_tokens = min(est_in, max(0, int(system_est_in)))
            input_cost += write_tokens * max(0.0, write_rate - p["in"])
        else:
            # GPT-5.6+ implicit caching can write cacheable prefixes of at least 1,024 tokens.
            # A write replaces the uncached-input rate rather than adding to it.
            input_cost = est_in * max(p["in"], write_rate)
    return (input_cost * multiplier + max_out * p["out"] * multiplier) / 1e6


def call(model: str, system: str, user: str | list[dict], *, max_out: int = 6000, effort: str = "medium",
         tag: str = "", json_mode: bool = True, retries: int = 2, json_schema: dict | None = None,
         timeout: float = 240, deadline: float | Callable[[], float | None] | None = None,
         max_attempts: int | None = None, on_text_delta: Callable[[str], None] | None = None) -> dict:
    """One Responses call. Returns {text, json, usd, latency_s, usage, model, status, attempts, usd_reserved}.

    ``deadline`` is an optional absolute ``time.monotonic()`` value.  No attempt, retry or backoff starts past
    it, and each attempt's HTTP timeout is capped at the time left.  ``attempts`` counts every request that may
    have reached the provider; ``usd_reserved`` is the worst case still held unreconciled for this call's
    attempts.  A failure raises ``CallFailed`` (``CallTimedOut`` for a timeout) carrying the same counts.

    ``user`` may be a list of ``{"role", "content"}`` messages (OpenAI models only): a conversation that grows at
    its end reads its earlier messages from the provider's prompt cache.

    A 200 without valid usage cannot be priced: its worst case stays reserved as ``unreconciled``, the reply is
    returned with ``usd`` set to that worst case and ``usage_unverified`` true, and it is never settled at $0.
    """
    if max_attempts is not None:
        if isinstance(max_attempts, bool) or not isinstance(max_attempts, int):
            raise TypeError("max_attempts must be an integer")
        if max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        retries = min(retries, max_attempts - 1)
    messages = None
    if isinstance(user, list):
        if model.startswith(("claude-", "anthropic:")):
            raise TypeError("a list of messages is only supported for OpenAI models")
        messages, user = user, "\n".join(str(m["content"]) for m in user)
    if model.startswith("claude-"):
        return claude_call(model, system, user, tag=tag, json_mode=json_mode, timeout=timeout,
                           json_schema=json_schema, deadline=deadline)
    if model.startswith("anthropic:"):
        from . import providers  # noqa: PLC0415
        left = _deadline_value(deadline)
        rem_timeout = timeout if left is None else max(1.0, min(timeout, left - time.monotonic()))
        if left is not None and left - time.monotonic() <= 0:
            raise CallTimedOut("Anthropic call deadline reached before attempt 1", attempts=0, usd_settled=0.0, usd_reserved=0.0)
        prompt_text = user
        if json_mode and json_schema is None and "json" not in prompt_text.lower():
            prompt_text = prompt_text + "\n\nAnswer with one JSON object."
        provider_model = (
            f"{model}@{effort}"
            if (effort and "@" not in model and effort in providers._ANTHROPIC_API_EFFORTS)
            else model
        )
        t0 = time.perf_counter()
        try:
            resp = providers.complete(
                provider_model, system, prompt_text, json_schema=json_schema, timeout_s=rem_timeout,
                max_output_tokens=max_out, max_attempts=max_attempts,
            )
        except TimeoutError as e:
            raise CallTimedOut(str(e), attempts=1, usd_settled=0.0, usd_reserved=0.0) from e
        except Exception as e:
            if "budget" in str(e).lower() or "cap" in str(e).lower():
                raise BudgetExceeded(str(e)) from e
            raise CallFailed(str(e), attempts=1, usd_settled=0.0, usd_reserved=0.0) from e
        text = resp.text or ""
        parsed = resp.json if isinstance(resp.json, dict) else parse_json(text)
        return {
            "text": text,
            "json": parsed,
            "usd": round(float(resp.usd or 0.0), 6),
            "latency_s": round(float(resp.latency_s or (time.perf_counter() - t0)), 3),
            "usage": dict(resp.tokens or {}),
            "model": model,
            "status": "completed",
            "attempts": int(resp.attempts or 1),
            "usd_reserved": round(float(resp.usd_held or 0.0), 6),
        }
    if model not in PRICES:
        raise ValueError(f"unknown model {model}")
    service_tier = _service_tier_config(model, tag)
    prompt_cache_key, prompt_cache_ttl, prompt_cache_mode = _prompt_cache_config(tag)
    stream = os.environ.get("ATLAS_OPENAI_STREAM") == "1"
    user_content = user
    if json_schema is None and json_mode and "json" not in user.lower():  # the API requires the word in the input
        user_content = user + "\n\nAnswer with one JSON object."
    if prompt_cache_mode in ("system", "turns") and system:
        input_items = [
            {"role": "developer", "content": [{
                "type": "input_text", "text": system,
                "prompt_cache_breakpoint": {"mode": "explicit"},
            }]},
            {"role": "user", "content": user_content},
        ]
        body = {
            "model": model,
            "input": input_items,
            "max_output_tokens": max_out,
            "reasoning": {"effort": effort},
            "store": False,
        }
    else:
        body = {
            "model": model,
            "instructions": system,
            "input": [{"role": "user", "content": user_content}],
            "max_output_tokens": max_out,
            "reasoning": {"effort": effort},
            "store": False,
        }
    if messages is not None:
        if prompt_cache_mode == "turns":
            # The opening, what the previous turn ended with, and the end: four breakpoints with the system text.
            marked = {0, len(messages) - 3, len(messages) - 1}
            messages = [_breakpointed(m) if i in marked else m for i, m in enumerate(messages)]
        body["input"] = [*body["input"][:-1], *messages]
    schema_text = ""
    if json_schema is not None:
        schema_text = json.dumps(json_schema, ensure_ascii=False)
        body["text"] = {"format": {"type": "json_schema", "name": "atlas_response", "schema": json_schema,
                                   "strict": True}}
    elif json_mode:
        body["text"] = {"format": {"type": "json_object"}}
    if service_tier:
        body["service_tier"] = service_tier
    if prompt_cache_key:
        body["prompt_cache_key"] = prompt_cache_key
    prompt_cache_options = {}
    if prompt_cache_mode in ("system", "turns") and system:
        prompt_cache_options["mode"] = "explicit"
    elif prompt_cache_mode == "off":
        prompt_cache_options["mode"] = "explicit"
    if prompt_cache_ttl:
        prompt_cache_options["ttl"] = prompt_cache_ttl
    if prompt_cache_options:
        body["prompt_cache_options"] = prompt_cache_options
    if stream:
        body["stream"] = True
    est_in = _input_token_upper_bound(system, user_content, schema_text)
    system_est_in = len(system.encode("utf-8")) + 512
    worst = _worst_case_usd(model, est_in, max_out, service_tier, prompt_cache_ttl,
                            cache_mode=prompt_cache_mode, system_est_in=system_est_in)
    key = _key()
    last_err: BaseException | None = None
    sent = 0  # requests that may have reached the provider
    held = 0.0  # worst case kept unreconciled for attempts whose charge is unknown

    def failure(message: str, timed_out: bool) -> CallFailed:
        cls = CallTimedOut if timed_out else CallFailed
        return cls(message, attempts=sent, usd_settled=0.0, usd_reserved=round(held, 6))

    def remaining() -> float | None:
        current = _deadline_value(deadline)
        return None if current is None else current - time.monotonic()

    def backoff(seconds: float) -> bool:
        """Sleep before a retry; False when the retry could not start before the deadline."""
        left = remaining()
        if left is not None and left <= seconds:
            return False
        time.sleep(seconds)
        return True

    try:
        for attempt in range(retries + 1):
            left = remaining()
            if left is not None and left <= 0:
                raise failure(f"OpenAI call deadline reached before attempt {attempt + 1}"
                              + (f"; last error: {last_err}" if last_err else ""), True)
            more = attempt < retries
            reservation = _reserve(model, worst, tag, effort)
            # Waiting on the ledger lock can use up the deadline: recheck before sending anything.
            left = remaining()
            if left is not None and left <= 0:
                _finish_reservation(reservation, None)  # nothing was sent for this reservation
                raise failure(f"OpenAI call deadline reached while reserving attempt {attempt + 1}"
                              + (f"; last error: {last_err}" if last_err else ""), True)
            attempt_timeout = timeout if left is None else min(timeout, left)
            t0 = time.perf_counter()
            try:
                if stream:
                    r = _http_stream_post("https://api.openai.com/v1/responses", json=body, timeout=attempt_timeout,
                                          headers={"Authorization": f"Bearer {key}"}, on_text_delta=on_text_delta)
                else:
                    r = _http_post("https://api.openai.com/v1/responses", json=body, timeout=attempt_timeout,
                                   headers={"Authorization": f"Bearer {key}"})
            except _UNSENT_ERRORS as e:
                _close_http_client()
                _finish_reservation(reservation, None)
                last_err = e
                if more and backoff(3 * (attempt + 1)):
                    continue
                break
            except httpx.HTTPError as e:
                # Read timeouts and resets can follow an accepted request; keep the worst case reserved.
                _close_http_client()
                sent += 1
                held += worst
                _mark_unreconciled(reservation, f"{type(e).__name__}: {e}")
                last_err = e
                if more and backoff(3 * (attempt + 1)):
                    continue
                break
            sent += 1
            latency = time.perf_counter() - t0
            if r.status_code == 429 and any(code in r.text for code in _QUOTA_CODES):
                # a provider-side spend or quota limit never clears on retry; stop the run instead of burning reservations
                _finish_reservation(reservation, None)
                raise BudgetExceeded(f"OpenAI provider limit: HTTP 429: {r.text[:300]}")
            if r.status_code == 429:
                # an explicit rate limit is refused before generation
                _finish_reservation(reservation, None)
                last_err = RuntimeError(f"HTTP {r.status_code}: {r.text[:300]}")
                if more and backoff(5 * (attempt + 1)):
                    continue
                break
            if r.status_code in (500, 502, 503, 504):
                # a server error can arrive after generation started, so the charge is unknown
                held += worst
                _mark_unreconciled(reservation, f"HTTP {r.status_code}")
                last_err = RuntimeError(f"HTTP {r.status_code}: {r.text[:300]}")
                if more and backoff(5 * (attempt + 1)):
                    continue
                break
            if r.status_code != 200:
                if 400 <= r.status_code < 500:
                    # auth and validation errors are rejected before generation
                    _finish_reservation(reservation, None)
                else:
                    held += worst
                    _mark_unreconciled(reservation, f"HTTP {r.status_code}")
                raise failure(f"HTTP {r.status_code}: {r.text[:500]}", False)
            try:
                data = r.json()
                usage = data.get("usage")
                text = "".join(
                    part.get("text", "")
                    for item in data.get("output", []) if item.get("type") == "message"
                    for part in item.get("content", []) if part.get("type") in ("output_text", "text")
                )
                entry = None
                usd = worst
                if valid_usage(usage):
                    billed_tier = data.get("service_tier") or service_tier or "default"
                    usd = cost(model, usage, billed_tier)
                    input_details = usage.get("input_tokens_details") or {}
                    write_total, write_30m, write_12h = _cache_write_counts(usage)
                    entry = {
                        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "model": model, "tag": tag, "effort": effort,
                        "service_tier": billed_tier,
                        "input_tokens": usage.get("input_tokens", 0),
                        "cached_tokens": input_details.get("cached_tokens", 0),
                        "cache_write_tokens": write_total,
                        "cache_write_30m_tokens": write_30m,
                        "cache_write_12h_tokens": write_12h,
                        "output_tokens": usage.get("output_tokens", 0),
                        "reasoning_tokens": (usage.get("output_tokens_details") or {}).get("reasoning_tokens", 0),
                        "usd": round(usd, 6), "latency_s": round(latency, 2), "status": data.get("status"),
                    }
            except (AttributeError, TypeError, ValueError, KeyError) as e:
                # a malformed 200 still followed a completed, billable request
                held += worst
                _mark_unreconciled(reservation, f"malformed success: {type(e).__name__}: {e}")
                last_err = e
                if more and backoff(3 * (attempt + 1)):
                    continue
                break
            if entry is None:
                # A billable reply without priceable usage is never settled at $0: the worst case stays held.
                held += worst
                _mark_unreconciled(reservation, f"success without valid usage: {str(usage)[:200]}")
                usage = usage if isinstance(usage, dict) else {}
            else:
                _finish_reservation(reservation, entry)
            parsed = None
            if json_mode or text.strip().startswith("{"):
                parsed = parse_json(text)
            out = {"text": text, "json": parsed, "usd": usd, "latency_s": latency, "usage": usage,
                   "model": model, "status": data.get("status"), "attempts": sent, "usd_reserved": round(held, 6)}
            if entry is None:
                out["usage_unverified"] = True
            return out
    except BudgetExceeded as e:
        # earlier attempts of this call may already hold reservations; let the caller count them
        e.attempts, e.usd_settled, e.usd_reserved = sent, 0.0, round(held, 6)
        raise
    left = remaining()
    timed_out = (isinstance(last_err, httpx.TimeoutException) and not isinstance(last_err, _UNSENT_ERRORS)) or (
        left is not None and left <= 0)
    raise failure(f"OpenAI call failed after retries: {last_err}", timed_out)


def parse_json(text: str):
    """Pull one JSON object out of a model reply.

    Models sometimes wrap the object in prose or a fence, and sometimes escape an apostrophe as \\'
    (invalid JSON). The MySQL MEDIUMINT miss was that second case: the verifier had said pass, the parser
    returned nothing, and the unreadable reply was counted as a fail.
    """
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*", "", t)
    t = re.sub(r"\s*```$", "", t)
    candidates = [t]
    m = re.search(r"\{.*\}", t, re.S)
    if m:
        candidates.append(m.group(0))
    for cand in list(candidates):
        if "\\'" in cand:
            candidates.append(cand.replace("\\'", "'"))
    for cand in candidates:
        try:
            got = json.loads(cand)
        except Exception:
            continue
        if isinstance(got, (dict, list)):
            return got
    return None


def summary() -> dict:
    led = _load()
    by = {}
    for c in led["calls"]:
        b = by.setdefault(c["model"], {"calls": 0, "usd": 0.0})
        b["calls"] += 1
        b["usd"] = round(b["usd"] + c["usd"], 5)
    unreconciled = [r for r in led.get("reservations", {}).values()
                    if isinstance(r, dict) and r.get("status") == "unreconciled"]
    return {"spent_usd": spent(), "reserved_usd": reserved(), "cap_usd": CAP_USD, "by_model": by,
            "unreconciled": len(unreconciled),
            "unreconciled_usd": round(sum(float(r.get("usd") or 0.0) for r in unreconciled), 6)}


# --- Claude backend (stand-in while the OpenAI org limit blocks calls) -------------------------------------------
# Runs the local `claude` CLI headless with NO tools, no MCP and no settings: a plain model call. Its spend is kept
# in a separate ledger with its own cap and never counts against (or is hidden inside) the OpenAI budget above.
CLAUDE_LEDGER = Path(os.environ.get("ATLAS_CLAUDE_LEDGER", Path.home() / ".cu-optimisation" / "claude-spend-atlas.json"))
# total_cost_usd is the CLI's API-list-price figure. On a subscription nothing is charged, but the cap still bounds
# how much of the plan a run can use.
CLAUDE_CAP_USD = float(os.environ.get("ATLAS_CLAUDE_CAP_USD", "12"))
# Hard stop on the number of CLI calls recorded in the ledger (0 = no limit).
CLAUDE_MAX_CALLS = int(os.environ.get("ATLAS_CLAUDE_MAX_CALLS", "0"))
# Stop before the subscription window runs out: the CLI reports utilization (0-1) per window.
CLAUDE_MAX_UTILIZATION = float(os.environ.get("ATLAS_CLAUDE_MAX_UTILIZATION", "0.9"))
# Pinned ids: an alias such as "sonnet" moves to a newer model without telling us.
CLAUDE_MODELS = {"claude-opus": "claude-opus-5-5", "claude-opus-5-5": "claude-opus-5-5",
                 "claude-sonnet": "claude-sonnet-5-5", "claude-sonnet-5-5": "claude-sonnet-5-5"}
_claude_lock = _Lock("CLAUDE_LEDGER")
# Credentials that make `claude -p` bill the API instead of the subscription. In -p mode an ANTHROPIC_API_KEY in the
# environment is always used when present, ahead of the subscription login.
API_BILLED_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")
SUBSCRIPTION_AUTH = ("oauth_token", "claude.ai", "claudeai", "oauth")
_overhead = {"s": 0.0}
_auth_ok: list = []
# A cached `claude auth status` result is re-checked after this many seconds; the per-response apiKeySource check
# still runs on every call.
AUTH_RECHECK_S = 600.0


class NotSubscription(RuntimeError):
    pass


def claude_env() -> dict:
    """The environment for the claude subprocess: ours minus every credential that would bill the API."""
    return {k: v for k, v in os.environ.items() if k not in API_BILLED_ENV}


def _read_claude_ledger() -> dict:
    """Read the Claude ledger (caller holds _claude_lock, which is not reentrant across its lock file).
    Missing means nothing spent yet; unreadable fails closed."""
    try:
        return json.loads(CLAUDE_LEDGER.read_text())
    except FileNotFoundError:
        return {"usd": 0.0, "calls": 0}
    except Exception as e:  # noqa: BLE001
        raise BudgetExceeded(f"Claude ledger {CLAUDE_LEDGER} unreadable ({type(e).__name__}); refusing to run")


def _write_claude_ledger(led: dict) -> None:
    CLAUDE_LEDGER.parent.mkdir(parents=True, exist_ok=True)
    tmp = CLAUDE_LEDGER.with_name(f"{CLAUDE_LEDGER.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex}.tmp")
    tmp.write_text(json.dumps(led), encoding="utf-8")
    tmp.replace(CLAUDE_LEDGER)


def _claude_call_allowance() -> float:
    raw = os.environ.get("ATLAS_CLAUDE_CALL_ALLOWANCE_USD", "0.50")
    try:
        allowance = float(raw)
    except (TypeError, ValueError) as e:
        raise BudgetExceeded(f"ATLAS_CLAUDE_CALL_ALLOWANCE_USD {raw!r} is not a number") from e
    if not math.isfinite(allowance) or allowance <= 0:
        raise BudgetExceeded("ATLAS_CLAUDE_CALL_ALLOWANCE_USD must be a finite positive number")
    return allowance


def _claude_reservations(led: dict) -> dict:
    reservations = led.setdefault("reservations", {})
    if not isinstance(reservations, dict):
        raise BudgetExceeded(f"Claude ledger {CLAUDE_LEDGER} has a malformed reservations object")
    return reservations


def _claude_reserved_total(led: dict) -> float:
    return sum(float(r.get("usd") or 0.0) for r in _claude_reservations(led).values() if isinstance(r, dict))


def _reserve_claude_call(model: str, tag: str) -> tuple[str, float]:
    """Atomically admit one Claude CLI call and persist its allowance before the prompt is sent."""
    allowance = _claude_call_allowance()
    reservation_id = uuid.uuid4().hex
    with _claude_lock:
        led = _read_claude_ledger()
        spent_total = float(led.get("usd") or 0.0)
        total = spent_total + _claude_reserved_total(led)
        if total + allowance > CLAUDE_CAP_USD:
            raise BudgetExceeded(
                f"Claude ledger spent/reserved ${total:.4f}; call allowance ${allowance:.4f} would pass "
                f"cap ${CLAUDE_CAP_USD}"
            )
        if _overhead.get("stop"):
            raise BudgetExceeded(_overhead["stop"])
        calls = int(led.get("calls") or 0)
        if CLAUDE_MAX_CALLS and calls >= CLAUDE_MAX_CALLS:
            raise BudgetExceeded(f"Claude ledger reached {calls} calls (cap {CLAUDE_MAX_CALLS})")
        _claude_reservations(led)[reservation_id] = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "created_epoch": time.time(), "model": model,
            "tag": tag, "usd": allowance, "status": "reserved",
        }
        _write_claude_ledger(led)
    return reservation_id, allowance


def _release_claude_reservation(reservation_id: str) -> None:
    with _claude_lock:
        led = _read_claude_ledger()
        _claude_reservations(led).pop(reservation_id, None)
        _write_claude_ledger(led)


def _mark_claude_unreconciled(reservation_id: str, reason: str) -> None:
    with _claude_lock:
        led = _read_claude_ledger()
        reservation = _claude_reservations(led).get(reservation_id)
        if isinstance(reservation, dict):
            reservation["status"] = "unreconciled"
            reservation["reason"] = reason[:300]
            reservation["unreconciled_ts"] = time.strftime("%Y-%m-%dT%H:%M:%S")
            _write_claude_ledger(led)


def _claude_ledger() -> dict:
    with _claude_lock:
        return _read_claude_ledger()


def claude_spent() -> float:
    return float(_claude_ledger().get("usd") or 0.0)


def claude_calls() -> int:
    return int(_claude_ledger().get("calls") or 0)


def claude_overhead_s() -> float:
    """Seconds this process spent in claude CLI calls beyond the model's own API time (startup, parsing)."""
    return _overhead["s"]


def cached_claude_auth() -> dict | None:
    """The last subscription auth check if it is younger than AUTH_RECHECK_S; otherwise None (re-check).

    An entry without a check timestamp was not produced by our checker and is treated as stale.
    """
    if _auth_ok:
        status = _auth_ok[-1]
        checked = status.get("_checked_epoch") if isinstance(status, dict) else None
        if (isinstance(checked, (int, float)) and not isinstance(checked, bool)
                and 0 <= time.time() - checked < AUTH_RECHECK_S):
            return status
        _auth_ok.clear()
    return None


def remember_claude_auth(status: dict) -> dict:
    stamped = {**status, "_checked_epoch": time.time()}
    _auth_ok[:] = [stamped]
    return stamped


def require_claude_subscription(exe: str | None = None) -> dict:
    """Refuse to run unless `claude auth status`, under claude_env(), reports a subscription login."""
    import shutil
    import subprocess
    cached = cached_claude_auth()
    if cached is not None:
        return cached
    exe = exe or shutil.which("claude")
    if not exe:
        raise RuntimeError("claude CLI not found")
    p = subprocess.run([exe, "auth", "status"], capture_output=True, text=True, encoding="utf-8", timeout=60,
                       env=claude_env(), cwd=str(Path.home()))
    try:
        st = json.loads(p.stdout)
    except Exception:
        raise NotSubscription(f"claude auth status unreadable: {(p.stderr or p.stdout)[-200:]}")
    if not st.get("loggedIn") or st.get("authMethod") not in SUBSCRIPTION_AUTH or st.get("apiProvider") != "firstParty":
        raise NotSubscription(f"claude CLI is not on a subscription login (authMethod={st.get('authMethod')!r}, "
                              f"apiProvider={st.get('apiProvider')!r}); refusing to bill the API")
    return remember_claude_auth(st)


def parse_stream(stdout: str) -> dict:
    """Fold `--output-format stream-json --verbose` lines into the result envelope plus init and rate-limit facts."""
    env, init, limits = {}, {}, {}
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            e = json.loads(line)
        except Exception:
            continue
        if e.get("type") == "system" and e.get("subtype") == "init":
            init = e
        elif e.get("type") == "rate_limit_event":
            limits = e.get("rate_limit_info") or {}
        elif e.get("type") == "result" or "result" in e and "type" not in e:
            env = e
    if not env:
        raise RuntimeError(f"claude CLI gave no result: {stdout[-300:]}")
    env["_init"], env["_limits"] = init, limits
    return env


def claude_cost_usd(envelope: dict) -> float:
    """The Claude result's explicit API-equivalent cost; missing or invalid cost is never a $0 success."""
    raw = envelope.get("total_cost_usd")
    if raw is None or isinstance(raw, bool):
        raise RuntimeError("claude CLI result is missing a valid total_cost_usd")
    try:
        usd = float(raw)
    except (TypeError, ValueError):
        raise RuntimeError("claude CLI result is missing a valid total_cost_usd") from None
    if not math.isfinite(usd) or usd < 0:
        raise RuntimeError("claude CLI result is missing a valid total_cost_usd")
    return usd


def claude_call(model: str, system: str, user: str, *, tag: str = "", json_mode: bool = True, timeout: float = 300,
                json_schema: dict | None = None,
                deadline: float | Callable[[], float | None] | None = None) -> dict:
    import shutil
    import subprocess
    if model not in CLAUDE_MODELS:
        raise ValueError(f"unknown model {model}")
    reservation_id = None
    allowance = 0.0
    sent = False
    try:
        reservation_id, allowance = _reserve_claude_call(model, tag)
        exe = shutil.which("claude")
        if not exe:
            raise RuntimeError("claude CLI not found")
        require_claude_subscription(exe)
        prompt = user + (chr(10) * 2 + "Answer with one JSON object only, no prose, no code fences." if json_mode else "")
        allowance_text = f"{allowance:.6f}".rstrip("0").rstrip(".")
        argv = [exe, "-p", "--model", CLAUDE_MODELS[model], "--tools", "", "--output-format", "stream-json",
                "--verbose", "--no-session-persistence", "--strict-mcp-config", "--setting-sources", "",
                "--max-budget-usd", allowance_text, "--system-prompt", system]
        if json_schema is not None:
            argv.extend(["--json-schema", json.dumps(json_schema, separators=(",", ":"))])
        send_timeout = timeout
        current_deadline = _deadline_value(deadline)
        if current_deadline is not None:
            left = current_deadline - time.monotonic()
            if left <= 0:
                raise CallTimedOut("claude call deadline reached before the prompt was sent",
                                   attempts=0, usd_settled=0.0, usd_reserved=0.0)
            send_timeout = max(0.001, min(timeout, left))
        t0 = time.perf_counter()
        sent = False  # true only once an OS process exists and the prompt may have reached the provider
        process_init_error = None
        p = None
        dt = 0.0
        for process_attempt in range(2):
            attempt_t0 = time.perf_counter()
            current_deadline = _deadline_value(deadline)
            attempt_timeout = send_timeout
            if current_deadline is not None:
                left_now = current_deadline - time.monotonic()
                if left_now <= 0:
                    err = CallTimedOut("claude call deadline reached before the prompt was sent",
                                       attempts=0, usd_settled=0.0, usd_reserved=0.0)
                    err._atlas_pre_send = True
                    raise err
                attempt_timeout = max(0.001, min(send_timeout, left_now))
            proc = None
            try:
                proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, text=True, encoding="utf-8",
                                        cwd=str(Path.home()), env=claude_env())
            except OSError as e:
                # Popen itself raised: the child never existed, so this is a proven creation failure.
                process_init_error = e
            else:
                sent = True  # after launch, I/O or CLI failure can still mean subscription usage was consumed
                try:
                    stdout, stderr = proc.communicate(input=prompt, timeout=attempt_timeout)
                except subprocess.TimeoutExpired as e:
                    with contextlib.suppress(Exception):
                        proc.kill()
                        proc.communicate(timeout=2)
                    raise ProviderUnavailable(f"claude CLI timed out after {attempt_timeout:g}s") from e
                except OSError as e:
                    # This is post-launch I/O (for example a broken pipe), not a process-creation failure. Never
                    # retry it as pre-send: part or all of the prompt may already have been consumed.
                    with contextlib.suppress(Exception):
                        proc.kill()
                    raise ProviderUnavailable(f"claude CLI I/O failed after launch: {e}") from e
                p = subprocess.CompletedProcess(argv, proc.returncode, stdout, stderr)
                dt = time.perf_counter() - t0
                process_init_error = None
                attempt_dt = time.perf_counter() - attempt_t0
                if not windows_process_init_failure(p.returncode, p.stdout, p.stderr, attempt_dt):
                    break
                process_init_error = RuntimeError(
                    f"claude CLI process initialization failed with exit code {p.returncode}")
            current_deadline = _deadline_value(deadline)
            left = (current_deadline - time.monotonic()) if current_deadline is not None else timeout
            if process_attempt or left <= CLAUDE_PROCESS_INIT_RETRY_DELAY_S + 0.05:
                break
            time.sleep(min(CLAUDE_PROCESS_INIT_RETRY_DELAY_S, max(0.0, left - 0.05)))
            current_deadline = _deadline_value(deadline)
            if current_deadline is not None and time.monotonic() >= current_deadline:
                err = CallTimedOut("claude call deadline reached before the prompt was sent",
                                   attempts=0, usd_settled=0.0, usd_reserved=0.0)
                err._atlas_pre_send = True
                raise err
        if process_init_error is not None:
            err = ProviderUnavailable(
                f"claude CLI process initialization failed before the prompt was sent: {process_init_error}")
            err._atlas_pre_send = True
            err.attempts = 0
            err.usd_settled = 0.0
            err.usd_reserved = 0.0
            raise err
        dt = time.perf_counter() - t0
        try:
            env = parse_stream(p.stdout)
        except Exception:
            raise RuntimeError(f"claude CLI failed: {(p.stderr or p.stdout)[-300:]}")
        text = env.get("result") or ""
        if env.get("is_error"):
            # The CLI reports API errors (usage limit, 429, auth) as a normal JSON envelope whose "result" is the
            # error text. Never hand that to callers as model output.
            msg = f"claude CLI error ({env.get('api_error_status') or env.get('terminal_reason')}): {text[:200]}"
            if env.get("api_error_status") == 429 or "limit" in text.lower():
                raise BudgetExceeded(msg)
            raise RuntimeError(msg)
        key_source = env["_init"].get("apiKeySource")
        if key_source != "none":
            raise NotSubscription(
                f"claude CLI did not confirm a subscription login (apiKeySource={key_source!r}); stopping")
        cost_error = None
        try:
            usd = claude_cost_usd(env)
        except RuntimeError as e:
            cost_error = e
            usd = 0.0
        used = sorted((env.get("modelUsage") or {}).keys()) or [env["_init"].get("model")]
        api_s = (env.get("duration_api_ms") or 0) / 1000
        overhead = max(0.0, dt - api_s)
        windows = (env["_limits"].get("unifiedWindows") or {})
        util = {k: w.get("utilization") for k, w in windows.items() if isinstance(w, dict)}
        if cost_error is not None:
            _mark_claude_unreconciled(reservation_id, f"{type(cost_error).__name__}: {str(cost_error)[:240]}")
        else:
            with _claude_lock:
                _overhead["s"] += overhead
                led = _read_claude_ledger()
                _claude_reservations(led).pop(reservation_id, None)  # settle allowance and actual use atomically
                led.setdefault("usd", 0.0)
                led.setdefault("calls", 0)
                led["usd"] = round(led["usd"] + usd, 6)
                led["calls"] += 1
                led.setdefault("log", []).append({
                    "ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "tag": tag, "model": model, "model_used": used,
                    "api_key_source": key_source, "wall_s": round(dt, 3), "duration_ms": env.get("duration_ms"),
                    "duration_api_ms": env.get("duration_api_ms"), "cli_overhead_s": round(overhead, 3),
                    "usd_api_equiv": round(usd, 6), "utilization": util, "reservation_id": reservation_id,
                    "reserved_usd": allowance})
                _write_claude_ledger(led)
        reservation_id = None
        hot = {k: v for k, v in util.items() if isinstance(v, (int, float)) and v >= CLAUDE_MAX_UTILIZATION}
        js = parse_json(text) if json_mode or (text or "").strip().startswith("{") else None
        out = {"text": text, "json": js, "usd": usd, "latency_s": round(dt, 3), "usage": env.get("usage"),
               "model": model, "billing": "claude-cli-subscription", "model_used": used,
               "duration_ms": env.get("duration_ms"), "duration_api_ms": env.get("duration_api_ms"),
               "cli_overhead_s": round(overhead, 3), "attempts": 1,
               "usd_reserved": allowance if cost_error is not None else 0.0}
        if cost_error is not None:
            out["cost_unverified"] = True
        if hot:
            # This reply is good and recorded; the next call would eat the last of the plan's window.
            _overhead.setdefault("stop", f"subscription utilization {hot} >= {CLAUDE_MAX_UTILIZATION}")
        return out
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
