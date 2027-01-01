"""OpenAI Responses client and hard-capped spend ledger for Compass v1.

Supports:
- Standard OPENAI_API_KEY env var (for end users) or local ~/.cu-optimisation/openai.key fallback.
- Optional hard-capped file-locked JSON spend ledger (enforced pre-call via worst-case reservation
  and settled post-call from exact API usage) for BOTH Compass calls and Browser Use fallback calls.
- Never uses the Anthropic API or prints API keys.
"""
from __future__ import annotations

import atexit
import contextlib
import contextvars
import functools
import json
import os
import queue
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import httpx

OPENAI_RESPONSES_URL = "https://api.openai.com/v1/responses"
DEFAULT_KEY_FILE = Path.home() / ".cu-optimisation" / "openai.key"
# Open models, named "maker/model", are served by Nebius over the same Responses API.
NEBIUS_BASE_URL = "https://api.tokenfactory.nebius.com/v1"
NEBIUS_KEY_FILE = Path.home() / ".cu-optimisation" / "nebius.key"

# USD per 1M tokens (Standard tier).
PRICES: dict[str, dict[str, float]] = {
    "gpt-6.1-sol": {"in": 2.0, "cached": 0.10, "out": 10.0},
    "gpt-6.2-sol": {"in": 2.0, "cached": 0.10, "out": 10.0},
    "gpt-6-luna": {"in": 0.10, "cached": 0.01, "out": 0.50},
    "gpt-6.2-astra": {"in": 8.0, "cached": 0.40, "out": 40.0},
    "gpt-5": {"in": 1.25, "cached": 0.125, "out": 10.0},
    "gpt-5-mini": {"in": 0.25, "cached": 0.025, "out": 2.0},
    "gpt-4.1": {"in": 2.0, "cached": 0.50, "out": 8.0},
    "gpt-4.1-mini": {"in": 0.40, "cached": 0.10, "out": 1.60},
    "gpt-4o": {"in": 2.50, "cached": 1.25, "out": 10.0},
    "gpt-4o-mini": {"in": 0.15, "cached": 0.075, "out": 0.60},
    # Nebius, from its /v1/models?verbose=true on 30 Dec 2026
    "zai-org/glm-5.4": {"in": 1.40, "cached": 0.26, "out": 4.40},
    "zai-org/glm-5.3": {"in": 1.40, "cached": 0.26, "out": 4.40},
    "zai-org/glm-5.3-flash": {"in": 0.15, "cached": 0.03, "out": 0.50},
    "moonshotai/kimi-k3.1-pro": {"in": 2.0, "cached": 0.20, "out": 10.0},
    "moonshotai/kimi-k3": {"in": 3.0, "cached": 0.30, "out": 15.0},
    "deepseek-ai/deepseek-v4-pro-0813": {"in": 1.32, "cached": 0.04, "out": 3.96},
    "deepseek-ai/deepseek-v4.1-flash-1214": {"in": 0.30, "cached": 0.006, "out": 1.20},
    "deepseek-ai/deepseek-v4.1-flash-1017": {"in": 0.30, "cached": 0.006, "out": 1.20},
    "deepseek-ai/deepseek-v4.1-flash-1017-fast": {"in": 0.60, "cached": 0.012, "out": 2.40},
    "meta-models/muse-spark-open": {"in": 1.25, "cached": 0.15, "out": 4.25},
    "qwen/qwen3.8-27b": {"in": 0.45, "cached": 0.10, "out": 3.0},
    "qwen/qwen3-30b-a3b-instruct-2507": {"in": 0.10, "cached": 0.10, "out": 0.30},
    "reflection/beam": {"in": 0.25, "cached": 0.05, "out": 1.0},
    "thinkingmachines/inkling-2-small": {"in": 0.30, "cached": 0.06, "out": 1.0},
    "nvidia/nemotron-3.5-super-vl": {"in": 0.30, "cached": 0.06, "out": 0.90},
    "nvidia/nemotron-3_5-lightning": {"in": 0.06, "cached": 0.03, "out": 0.24},
}

LONG_CONTEXT_TOKENS = 272_000
CACHE_WRITE = 1.25  # GPT-6 charges input tokens it writes to the prompt cache at 1.25x the input rate


class BudgetExceeded(RuntimeError):
    """Raised before sending an OpenAI request when total spend + reservation would exceed cap."""


class AuthenticationError(RuntimeError):
    """Raised when the OpenAI API key is invalid or expired (HTTP 401/403)."""


def is_nebius(model: str) -> bool:
    return "/" in (model or "")


def responses_url(model: str) -> str:
    return f"{NEBIUS_BASE_URL}/responses" if is_nebius(model) else OPENAI_RESPONSES_URL


def resolve_key(model: str, api_key: str | None = None) -> str:
    """The key of the provider that serves this model. A saved OpenAI key is never sent to Nebius, or the other way round."""
    if not is_nebius(model):
        return resolve_openai_key(api_key)
    if api_key and api_key.strip():
        return api_key.strip()
    key = os.environ.get("NEBIUS_API_KEY", "").strip()
    if not key and NEBIUS_KEY_FILE.exists():
        key = NEBIUS_KEY_FILE.read_text(encoding="utf-8").strip()
    if not key:
        raise AuthenticationError("NEBIUS_API_KEY is not set, and this model is served by Nebius.")
    return key


def resolve_openai_key(api_key: str | None = None) -> str:
    """Resolve OpenAI API key without ever printing or logging it."""
    if api_key and api_key.strip():
        return api_key.strip()
    env_key = os.environ.get("OPENAI_API_KEY", "").strip()
    if env_key:
        return env_key
    key_file = Path(os.environ.get("COMPASS_OPENAI_KEY_FILE") or os.environ.get("ATLAS_OPENAI_KEY_FILE") or DEFAULT_KEY_FILE)
    if key_file.exists():
        val = key_file.read_text(encoding="utf-8").strip()
        if val:
            return val
    raise AuthenticationError(
        "OPENAI_API_KEY is not set. Export OPENAI_API_KEY in your environment or pass api_key=..."
    )


def _price_entry(model: str) -> dict[str, float]:
    m = (model or "").strip().lower()
    if m in PRICES:
        return PRICES[m]
    for prefix, entry in PRICES.items():
        if m.startswith(prefix):
            return entry
    return PRICES["gpt-6.2-sol"]


def price_usd(
    model: str,
    input_tokens: int,
    output_tokens: int,
    cached_tokens: int = 0,
    cache_write_tokens: int = 0,
) -> float:
    """Compute exact USD cost for one OpenAI call."""
    rates = _price_entry(model)
    inp = max(0, int(input_tokens))
    out = max(0, int(output_tokens))
    cached = min(inp, max(0, int(cached_tokens)))
    uncached = inp - cached
    written = 0 if is_nebius(model) else min(uncached, max(0, int(cache_write_tokens)))
    uncached += written * (CACHE_WRITE - 1)  # type: ignore[assignment]
    long = inp > LONG_CONTEXT_TOKENS and not is_nebius(model)
    mult_in = 2.0 if long else 1.0
    mult_out = 1.5 if long else 1.0
    return (
        (uncached * rates["in"] * mult_in + cached * rates["cached"] * mult_in + out * rates["out"] * mult_out)
        / 1_000_000.0
    )


def _worst_case_usd(model: str, body_bytes: int, max_out: int) -> float:
    est_in = max(1000, body_bytes // 2 + 2000)
    return max(0.0 if is_nebius(model) else 0.05, price_usd(model, est_in, max(2048, max_out)))


def _is_reasoning_model(model: str) -> bool:
    m = (model or "").lower()
    return is_nebius(m) or m.startswith(("gpt-6", "gpt-5", "o1", "o3", "o4"))


def _patiently(do: Callable[[], Any], for_s: float = 5.0) -> Any:
    """On Windows another program (a virus scanner, a backup) may hold a file for a moment: try again for a while."""
    end = time.monotonic() + for_s
    while True:
        try:
            return do()
        except PermissionError:
            if time.monotonic() > end:
                raise
            time.sleep(0.02)


class SpendLedger:
    """File-locked JSON spend ledger enforcing a hard USD cap across processes and threads."""

    _tlock = threading.RLock()

    def __init__(self, path: str | Path, cap_usd: float = 100.0):
        self.path = Path(path)
        self.cap_usd = float(cap_usd)

    @contextlib.contextmanager
    def _locked(self):
        with self._tlock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            lock_path = str(self.path) + ".lock"
            t0 = time.monotonic()
            fd = None
            while True:
                try:
                    fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                    break
                except (FileExistsError, PermissionError):  # Windows says "denied" while another process removes the lock
                    try:
                        if time.time() - os.path.getmtime(lock_path) > 60.0:
                            os.remove(lock_path)
                    except OSError:
                        pass
                    if time.monotonic() - t0 > 30.0:
                        raise TimeoutError(f"Timed out waiting for spend ledger lock: {lock_path}")
                    time.sleep(0.02)
            try:
                yield
            finally:
                if fd is not None:
                    with contextlib.suppress(OSError):
                        os.close(fd)
                with contextlib.suppress(OSError):
                    _patiently(lambda: os.remove(lock_path))

    def _read(self) -> dict[str, Any]:
        if self.path.exists():
            return json.loads(_patiently(lambda: self.path.read_text(encoding="utf-8")))
        return {"cap_usd": self.cap_usd, "spent_usd": 0.0, "reservations": {}, "n_calls": 0}

    def _log(self, calls: list[dict[str, Any]]) -> None:
        """The calls stand in a file of their own that is only added to: with them in the ledger, 27,000 calls made every new one 0.25 s slower."""
        with self.path.with_name(self.path.name + ".calls.jsonl").open("a", encoding="utf-8") as f:
            f.write("".join("\n" + json.dumps(c) for c in calls))  # first the line end: the last line may have been cut off

    def _write(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if old := data.pop("calls", None):  # a ledger of version 1.2 or older
            self._log(old)
            data["n_calls"] = len(old) + int(data.get("n_calls") or 0)
        tmp = self.path.with_name(f"{self.path.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        _patiently(lambda: tmp.replace(self.path))

    def summary(self) -> dict[str, Any]:
        with self._locked():
            data = self._read()
            spent = float(data.get("spent_usd") or 0.0)
            reserved = sum(float(v) for v in (data.get("reservations") or {}).values())
            return {
                "path": str(self.path),
                "cap_usd": self.cap_usd,
                "spent_usd": round(spent, 6),
                "reserved_usd": round(reserved, 6),
                "remaining_usd": round(max(0.0, self.cap_usd - spent - reserved), 6),
                "calls": len(data.get("calls") or []) + int(data.get("n_calls") or 0),
            }

    def reserve(self, amount_usd: float) -> str:
        token = uuid.uuid4().hex[:16]
        with self._locked():
            data = self._read()
            spent = float(data.get("spent_usd") or 0.0)
            reservations = dict(data.get("reservations") or {})
            reserved = sum(float(v) for v in reservations.values())
            if spent + reserved + amount_usd > self.cap_usd:
                raise BudgetExceeded(
                    f"OpenAI spend cap exceeded: spent=${spent:.4f} + reserved=${reserved:.4f} + "
                    f"worst_case=${amount_usd:.4f} > cap=${self.cap_usd:.2f}"
                )
            reservations[token] = round(float(amount_usd), 6)
            data["reservations"] = reservations
            data["cap_usd"] = self.cap_usd
            self._write(data)
        return token

    def release(self, token: str) -> None:
        with self._locked():
            data = self._read()
            reservations = dict(data.get("reservations") or {})
            reservations.pop(token, None)
            data["reservations"] = reservations
            self._write(data)

    def settle(
        self,
        token: str,
        *,
        model: str,
        tag: str,
        input_tokens: int,
        cached_tokens: int,
        output_tokens: int,
        usd: float,
    ) -> None:
        with self._locked():
            data = self._read()
            reservations = dict(data.get("reservations") or {})
            reservations.pop(token, None)
            data["reservations"] = reservations
            data["spent_usd"] = round(float(data.get("spent_usd") or 0.0) + float(usd), 6)
            data["n_calls"] = int(data.get("n_calls") or 0) + 1
            data["cap_usd"] = self.cap_usd
            self._write(data)
            call = {"ts": round(time.time(), 2), "model": model, "tag": tag, "in": int(input_tokens), "cached": int(cached_tokens),
                    "out": int(output_tokens), "usd": round(float(usd), 6)}
            with contextlib.suppress(OSError):  # the money is counted above: a paid answer is not lost for a line in the list
                _patiently(lambda: self._log([call]))


@dataclass
class SpendScope:
    """Tracks model calls, tokens, and USD within one Compass or Browser Use task."""

    calls: int = 0
    input_tokens: int = 0
    cached_tokens: int = 0
    output_tokens: int = 0
    usd: float = 0.0
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def add(self, *, input_tokens: int, cached_tokens: int, output_tokens: int, usd: float, calls: int = 1) -> None:
        with self._lock:
            self.calls += int(calls)
            self.input_tokens += int(input_tokens)
            self.cached_tokens += int(cached_tokens)
            self.output_tokens += int(output_tokens)
            self.usd += float(usd)


ACTIVE_SCOPE: contextvars.ContextVar[SpendScope | None] = contextvars.ContextVar("compass_spend_scope", default=None)


def default_ledger() -> SpendLedger | None:
    """Return configured SpendLedger if COMPASS_SPEND_LEDGER env var is set."""
    path = os.environ.get("COMPASS_SPEND_LEDGER", "").strip()
    if not path:
        return None
    cap = float(os.environ.get("COMPASS_SPEND_CAP_USD", "100.0"))
    return SpendLedger(path, cap_usd=cap)


# ---- Keep-alive sync HTTP client for Compass Responses API calls -----------------------------------------------

_HTTP_LOCK = threading.Lock()
_HTTP_CLIENT: httpx.Client | None = None


def _http_client() -> httpx.Client:
    global _HTTP_CLIENT
    c = _HTTP_CLIENT
    if c is not None and not c.is_closed:
        return c
    with _HTTP_LOCK:
        if _HTTP_CLIENT is None or _HTTP_CLIENT.is_closed:
            _HTTP_CLIENT = httpx.Client(
                limits=httpx.Limits(max_keepalive_connections=16, max_connections=32, keepalive_expiry=30.0)
            )
        return _HTTP_CLIENT


STALLED_S = 20.0  # no reply comes later than this, or only after minutes


def _settles_it(reply: httpx.Response | Exception) -> bool:
    """An answer, or a refused key: asking again changes nothing about that."""
    if isinstance(reply, Exception):
        return False
    with contextlib.suppress(ValueError):
        return reply.status_code in (401, 403) or reply.status_code < 400 and isinstance(reply.json(), dict)
    return False


def _or_a_second(post: Callable[[], httpx.Response], after: float, may: Callable[[], bool]) -> httpx.Response:
    """The reply to a request, or to the same one sent again when none came ``after`` some seconds: whichever comes first.
    The first is not given up on: a stalled one often answers just after its limit, and the second may stall as well."""
    got: queue.SimpleQueue[httpx.Response | Exception] = queue.SimpleQueue()

    def send() -> None:
        try:
            got.put(post())
        except Exception as exc:  # noqa: BLE001 - raised below, in the caller's thread
            got.put(exc)

    threading.Thread(target=send, daemon=True).start()
    try:
        reply = got.get(timeout=after)
    except queue.Empty:
        if again := may():
            threading.Thread(target=send, daemon=True).start()
        reply = got.get()
        if again and not _settles_it(reply):
            reply = got.get()
    if isinstance(reply, Exception):
        raise reply
    return reply


@atexit.register
def _close_http() -> None:
    global _HTTP_CLIENT
    with _HTTP_LOCK:
        c, _HTTP_CLIENT = _HTTP_CLIENT, None
    if c is not None:
        with contextlib.suppress(Exception):
            c.close()


def _extract_response_text(data: dict[str, Any]) -> str:
    if isinstance(data.get("output_text"), str) and data["output_text"]:
        return data["output_text"]
    parts: list[str] = []
    for item in data.get("output") or []:
        if not isinstance(item, dict):
            continue
        for c in item.get("content") or []:
            if isinstance(c, dict) and c.get("type") in ("output_text", "text") and isinstance(c.get("text"), str):
                parts.append(c["text"])
    return "\n".join(parts).strip()


def extract_usage(data: dict[str, Any]) -> tuple[int, int, int, int]:
    """Extract (input, cached, output, cache-write tokens) from Responses or Chat Completions JSON."""
    usage = data.get("usage") or {}
    if not isinstance(usage, dict):
        return 0, 0, 0, 0
    inp = int(usage.get("input_tokens") or usage.get("prompt_tokens") or 0)
    out = int(usage.get("output_tokens") or usage.get("completion_tokens") or 0)
    details = usage.get("input_tokens_details") or usage.get("prompt_tokens_details") or {}
    cached = int(details.get("cached_tokens") or 0) if isinstance(details, dict) else 0
    written = int(details.get("cache_write_tokens") or 0) if isinstance(details, dict) else 0
    return inp, cached, out, written


def responses_call(
    model: str,
    system: str,
    messages: list[dict[str, Any]],
    *,
    max_out: int = 8000,
    effort: str = "medium",
    json_schema: dict[str, Any] | None = None,
    schema_name: str = "response",
    tag: str = "compass",
    timeout: float = 90.0,
    api_key: str | None = None,
    ledger: SpendLedger | None = None,
    prompt_cache_key: str | None = None,
    cache_system_only: bool = False,
) -> dict[str, Any]:
    """Send one OpenAI Responses API call with optional spend-ledger enforcement.

    ``cache_system_only``: cache the system text and nothing else. For calls whose other text is never sent again (a page
    as it is right now), which would otherwise pay the cache-write rate for nothing.
    """
    key = resolve_key(model, api_key)
    active_ledger = ledger if ledger is not None else default_ledger()

    payload: dict[str, Any] = {
        "model": model,
        "instructions": system,
        "input": [{"role": m["role"], "content": m["content"]} for m in messages],
        "max_output_tokens": int(max_out),
    }
    if _is_reasoning_model(model) and effort:
        payload["reasoning"] = {"effort": effort}
    if is_nebius(model):
        payload["temperature"] = 0  # left out, the same page gave the same reply three times in 3 cases of 40, not 23, and now and then nonsense
    if prompt_cache_key:
        payload["prompt_cache_key"] = prompt_cache_key
    if cache_system_only and _is_reasoning_model(model) and not is_nebius(model):  # Nebius caches what came first by itself
        payload["input"].insert(0, {"role": "developer", "content": [
            {"type": "input_text", "text": payload.pop("instructions"), "prompt_cache_breakpoint": {"mode": "explicit"}}]})
        payload["prompt_cache_options"] = {"mode": "explicit"}
    if json_schema is not None:
        payload["text"] = {
            "format": {
                "type": "json_schema",
                "name": schema_name,
                "strict": True,
                "schema": json_schema,
            }
        }

    raw_body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    res_token = ""
    worst = _worst_case_usd(model, len(raw_body), max_out)
    lost = 0.0  # calls given up on may still be billed: counted in full
    if active_ledger is not None:
        res_token = active_ledger.reserve(worst)

    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }
    attempts = 0
    last_exc: Exception | None = None
    two = is_nebius(model) and timeout < STALLED_S

    def second() -> bool:
        nonlocal lost, attempts
        token = ""
        try:
            if active_ledger is not None:
                token = active_ledger.reserve(worst)
                active_ledger.settle(token, model=model, tag=tag + "_second", input_tokens=0, cached_tokens=0, output_tokens=0, usd=worst)
        except Exception:  # noqa: BLE001 - over the cap, or the ledger is locked: then the first one is waited for
            with contextlib.suppress(Exception):
                if token:
                    active_ledger.release(token)
            return False
        lost, attempts = lost + worst, attempts + 1  # one of the two is not waited for, and may still be billed
        if (scope := ACTIVE_SCOPE.get()) is not None:
            scope.add(input_tokens=0, cached_tokens=0, output_tokens=0, usd=worst, calls=1)
        return True

    try:
        for attempt in range(3):
            attempts += 1
            try:
                post = functools.partial(
                    _http_client().post,
                    responses_url(model),
                    content=raw_body,
                    headers=headers,
                    timeout=timeout if attempt == 0 and not two else max(timeout, STALLED_S),  # a short limit is for a stalled call, not for a slow day
                )
                resp = _or_a_second(post, timeout, second) if two else post()
            except httpx.HTTPError as exc:
                last_exc = exc
                if isinstance(exc, httpx.ReadTimeout):
                    lost += worst
                    if active_ledger is not None and res_token:
                        active_ledger.settle(res_token, model=model, tag=tag + "_timed_out", input_tokens=0, cached_tokens=0,
                                             output_tokens=0, usd=worst)
                        res_token = ""
                        if attempt < 2 and not two:
                            res_token = active_ledger.reserve(worst)
                    if two:  # both were waited for
                        if (scope := ACTIVE_SCOPE.get()) is not None:
                            scope.add(input_tokens=0, cached_tokens=0, output_tokens=0, usd=worst, calls=1)
                        raise
                if attempt < 2:
                    time.sleep(1.0 * (attempt + 1))
                    continue
                raise
            if resp.status_code in (429, 500, 502, 503, 504, 529) and attempt < 2:
                time.sleep(1.5 * (attempt + 1))
                continue
            if resp.status_code >= 400:
                if active_ledger is not None and res_token:
                    active_ledger.release(res_token)
                    res_token = ""
                if resp.status_code in (401, 403):
                    raise AuthenticationError(f"{'Nebius' if is_nebius(model) else 'OpenAI'} HTTP {resp.status_code}: {resp.text[:400]}")
                raise RuntimeError(f"{'Nebius' if is_nebius(model) else 'OpenAI'} HTTP {resp.status_code}: {resp.text[:400]}")

            data = resp.json()
            text = _extract_response_text(data)
            inp, cached, out, written = extract_usage(data)
            usd = price_usd(model, inp, out, cached, written)
            if active_ledger is not None and res_token:
                active_ledger.settle(
                    res_token,
                    model=model,
                    tag=tag,
                    input_tokens=inp,
                    cached_tokens=cached,
                    output_tokens=out,
                    usd=usd,
                )
                res_token = ""
            scope = ACTIVE_SCOPE.get()
            if scope is not None:
                scope.add(input_tokens=inp, cached_tokens=cached, output_tokens=out, usd=usd, calls=1)

            parsed_json = None
            if json_schema is not None and text:
                with contextlib.suppress(ValueError):
                    parsed_json = json.loads(text)
            return {
                "text": text,
                "json": parsed_json,
                "input_tokens": inp,
                "cached_tokens": cached,
                "output_tokens": out,
                "usd": usd + lost,
                "attempts": attempts,
            }
        raise RuntimeError(f"OpenAI call failed after retries: {last_exc}")
    finally:
        if active_ledger is not None and res_token:
            active_ledger.release(res_token)


# ---- Async httpx transport for Browser Use spend enforcement & exact accounting --------------------------------

class BudgetedOpenAITransport(httpx.AsyncBaseTransport):
    """Wraps httpx.AsyncHTTPTransport to enforce SpendLedger & track exact usage on Browser Use calls."""

    def __init__(self, ledger: SpendLedger | None = None, *, default_model: str = "gpt-6.2-sol", tag: str = "browser_use"):
        self._inner = httpx.AsyncHTTPTransport()
        self._ledger = ledger
        self._default_model = default_model
        self._tag = tag

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        is_api = request.method.upper() == "POST" and any(
            request.url.path.endswith(suffix) for suffix in ("/responses", "/chat/completions")
        )
        if not is_api:
            return await self._inner.handle_async_request(request)

        req_bytes = await request.aread()
        model = self._default_model
        max_out = 16_384
        with contextlib.suppress(Exception):
            body = json.loads(req_bytes.decode("utf-8"))
            if isinstance(body, dict):
                model = str(body.get("model") or model)
                max_out = int(body.get("max_output_tokens") or body.get("max_completion_tokens") or body.get("max_tokens") or max_out)

        res_token = ""
        if self._ledger is not None:
            worst = _worst_case_usd(model, len(req_bytes), max_out)
            res_token = self._ledger.reserve(worst)

        try:
            try:
                raw_resp = await self._inner.handle_async_request(request)
                content = await raw_resp.aread()
            except (httpx.ReadTimeout, httpx.ReadError, httpx.RemoteProtocolError):  # it may still be billed: counted in full
                if self._ledger is not None and res_token:
                    self._ledger.settle(res_token, model=model, tag=self._tag + "_timed_out", input_tokens=0, cached_tokens=0, output_tokens=0, usd=worst)
                    res_token = ""
                raise
            # Strip encoding/length headers since aread() already decompressed content.
            clean_headers = [
                (k, v)
                for k, v in raw_resp.headers.raw
                if k.lower() not in (b"content-encoding", b"content-length", b"transfer-encoding")
            ]
            resp = httpx.Response(
                status_code=raw_resp.status_code,
                headers=clean_headers,
                content=content,
                request=request,
            )
            if 200 <= resp.status_code < 300:
                inp, cached, out, written = _extract_usage_from_bytes(content, resp.headers.get("content-type", ""))
                usd = price_usd(model, inp, out, cached, written)
                if self._ledger is not None and res_token:
                    self._ledger.settle(
                        res_token,
                        model=model,
                        tag=self._tag,
                        input_tokens=inp,
                        cached_tokens=cached,
                        output_tokens=out,
                        usd=usd,
                    )
                    res_token = ""
                scope = ACTIVE_SCOPE.get()
                if scope is not None:
                    scope.add(input_tokens=inp, cached_tokens=cached, output_tokens=out, usd=usd, calls=1)
            else:
                if self._ledger is not None and res_token:
                    self._ledger.release(res_token)
                    res_token = ""
            return resp
        finally:
            if self._ledger is not None and res_token:
                self._ledger.release(res_token)

    async def aclose(self) -> None:
        await self._inner.aclose()


def _extract_usage_from_bytes(content: bytes, content_type: str) -> tuple[int, int, int, int]:
    text = content.decode("utf-8", errors="replace")
    if "text/event-stream" in content_type.lower() or text.lstrip().startswith(("event:", "data:")):
        last_usage = (0, 0, 0, 0)
        for line in text.splitlines():
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if not payload or payload == "[DONE]":
                continue
            with contextlib.suppress(ValueError):
                obj = json.loads(payload)
                if isinstance(obj, dict):
                    if isinstance(obj.get("response"), dict) and obj["response"].get("usage"):
                        last_usage = extract_usage(obj["response"])
                    elif obj.get("usage"):
                        last_usage = extract_usage(obj)
        return last_usage
    with contextlib.suppress(ValueError):
        obj = json.loads(text)
        if isinstance(obj, dict):
            return extract_usage(obj)
    return 0, 0, 0, 0
