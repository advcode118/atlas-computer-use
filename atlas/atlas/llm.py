"""OpenAI Responses calls with a hard-capped spend ledger.

The ledger refuses a call before sending it if the call's worst case (all input uncached plus the full output
allowance) would take total spend past the cap. Spend is written after every call, under a file lock.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from pathlib import Path

import httpx

KEY_FILE = Path(os.environ.get("ATLAS_OPENAI_KEY_FILE", Path.home() / ".cu-optimisation" / "openai.key"))
LEDGER = Path(os.environ.get("ATLAS_LEDGER", Path.home() / ".cu-optimisation" / "openai-spend-atlas.json"))
CAP_USD = float(os.environ.get("ATLAS_CAP_USD", "15.0"))

# USD per million tokens. gpt-6.2-sol has no public price we could find: assumed 2.5x 6.1-sol (overestimate).
PRICES = {
    "gpt-6.1-sol": {"in": 2.0, "cached": 0.10, "out": 10.0},
    "gpt-6.2-sol": {"in": 5.0, "cached": 0.50, "out": 25.0, "assumed": True},
    "gpt-6-luna": {"in": 0.10, "cached": 0.01, "out": 0.50},
}

class _Lock:
    """Cross-process + cross-thread lock (lock file created with O_EXCL), so parallel runs can't lose ledger
    entries or both pass the cap check."""
    _t = threading.RLock()

    def __enter__(self):
        self._t.acquire()
        try:
            # A fresh machine (or CI runner) has no ledger folder yet; os.open below would raise FileNotFoundError.
            LEDGER.parent.mkdir(parents=True, exist_ok=True)
            path = str(LEDGER) + ".lock"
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
        os.remove(str(LEDGER) + ".lock")
        self._t.release()


_lock = _Lock()


class BudgetExceeded(RuntimeError):
    pass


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
    actual = float(actual_usd)
    if actual < 0:
        raise ValueError("actual_usd must be non-negative")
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


def cost(model: str, usage: dict) -> float:
    p = PRICES[model]
    inp = usage.get("input_tokens", 0)
    cached = (usage.get("input_tokens_details") or {}).get("cached_tokens", 0) or 0
    out = usage.get("output_tokens", 0)
    return ((inp - cached) * p["in"] + cached * p["cached"] + out * p["out"]) / 1e6


def _input_token_upper_bound(system: str, user: str, schema_text: str = "") -> int:
    return max(1, len(system.encode("utf-8")) + len(user.encode("utf-8")) + len(schema_text.encode("utf-8")) + 512)


def call(model: str, system: str, user: str, *, max_out: int = 6000, effort: str = "medium",
         tag: str = "", json_mode: bool = True, retries: int = 2, json_schema: dict | None = None,
         timeout: float = 240) -> dict:
    """One Responses call. Returns {text, json, usd, latency_s, usage, model}."""
    if model.startswith("claude-"):
        return claude_call(model, system, user, tag=tag, json_mode=json_mode, timeout=timeout,
                           json_schema=json_schema)
    if model not in PRICES:
        raise ValueError(f"unknown model {model}")
    body = {
        "model": model,
        "instructions": system,
        "input": [{"role": "user", "content": user}],
        "max_output_tokens": max_out,
        "reasoning": {"effort": effort},
        "store": False,
    }
    schema_text = ""
    if json_schema is not None:
        schema_text = json.dumps(json_schema, ensure_ascii=False)
        body["text"] = {"format": {"type": "json_schema", "name": "atlas_response", "schema": json_schema,
                                   "strict": True}}
    elif json_mode:
        body["text"] = {"format": {"type": "json_object"}}
        if "json" not in user.lower():  # the API requires the word in the input
            body["input"][0]["content"] = user + "\n\nAnswer with one JSON object."
    est_in = _input_token_upper_bound(system, body["input"][0]["content"], schema_text)
    worst = (est_in * PRICES[model]["in"] + max_out * PRICES[model]["out"]) / 1e6
    key = _key()
    last_err = None
    for attempt in range(retries + 1):
        reservation = _reserve(model, worst, tag, effort)
        t0 = time.perf_counter()
        try:
            r = httpx.post("https://api.openai.com/v1/responses", json=body, timeout=timeout,
                           headers={"Authorization": f"Bearer {key}"})
        except _UNSENT_ERRORS as e:
            _finish_reservation(reservation, None)
            last_err = e
            if attempt < retries:
                time.sleep(3 * (attempt + 1))
            continue
        except httpx.HTTPError as e:
            # Read timeouts and resets can follow an accepted request; keep the worst case reserved.
            _mark_unreconciled(reservation, f"{type(e).__name__}: {e}")
            last_err = e
            if attempt < retries:
                time.sleep(3 * (attempt + 1))
            continue
        latency = time.perf_counter() - t0
        if r.status_code == 429 and any(code in r.text for code in _QUOTA_CODES):
            # a provider-side spend or quota limit never clears on retry; stop the run instead of burning reservations
            _finish_reservation(reservation, None)
            raise BudgetExceeded(f"OpenAI provider limit: HTTP 429: {r.text[:300]}")
        if r.status_code == 429:
            # an explicit rate limit is refused before generation
            _finish_reservation(reservation, None)
            last_err = RuntimeError(f"HTTP {r.status_code}: {r.text[:300]}")
            if attempt < retries:
                time.sleep(5 * (attempt + 1))
            continue
        if r.status_code in (500, 502, 503, 504):
            # a server error can arrive after generation started, so the charge is unknown
            _mark_unreconciled(reservation, f"HTTP {r.status_code}")
            last_err = RuntimeError(f"HTTP {r.status_code}: {r.text[:300]}")
            if attempt < retries:
                time.sleep(5 * (attempt + 1))
            continue
        if r.status_code != 200:
            if 400 <= r.status_code < 500:
                # auth and validation errors are rejected before generation
                _finish_reservation(reservation, None)
            else:
                _mark_unreconciled(reservation, f"HTTP {r.status_code}")
            raise RuntimeError(f"HTTP {r.status_code}: {r.text[:500]}")
        try:
            data = r.json()
            usage = data.get("usage") or {}
            usd = cost(model, usage)
            text = "".join(
                part.get("text", "")
                for item in data.get("output", []) if item.get("type") == "message"
                for part in item.get("content", []) if part.get("type") in ("output_text", "text")
            )
            entry = {
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "model": model, "tag": tag, "effort": effort,
                "input_tokens": usage.get("input_tokens", 0),
                "cached_tokens": (usage.get("input_tokens_details") or {}).get("cached_tokens", 0),
                "output_tokens": usage.get("output_tokens", 0),
                "reasoning_tokens": (usage.get("output_tokens_details") or {}).get("reasoning_tokens", 0),
                "usd": round(usd, 6), "latency_s": round(latency, 2), "status": data.get("status"),
            }
        except (AttributeError, TypeError, ValueError, KeyError) as e:
            # a malformed 200 still followed a completed, billable request
            _mark_unreconciled(reservation, f"malformed success: {type(e).__name__}: {e}")
            last_err = e
            if attempt < retries:
                time.sleep(3 * (attempt + 1))
            continue
        _finish_reservation(reservation, entry)
        parsed = None
        if json_mode or text.strip().startswith("{"):
            parsed = parse_json(text)
        return {"text": text, "json": parsed, "usd": usd, "latency_s": latency, "usage": usage,
                "model": model, "status": data.get("status")}
    raise RuntimeError(f"OpenAI call failed after retries: {last_err}")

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
    """Read the Claude ledger (caller holds _lock, which is not reentrant across its lock file).
    Missing means nothing spent yet; unreadable fails closed."""
    try:
        return json.loads(CLAUDE_LEDGER.read_text())
    except FileNotFoundError:
        return {"usd": 0.0, "calls": 0}
    except Exception as e:  # noqa: BLE001
        raise BudgetExceeded(f"Claude ledger {CLAUDE_LEDGER} unreadable ({type(e).__name__}); refusing to run")


def _claude_ledger() -> dict:
    with _lock:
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


def claude_call(model: str, system: str, user: str, *, tag: str = "", json_mode: bool = True, timeout: int = 300,
                json_schema: dict | None = None) -> dict:
    import shutil
    import subprocess
    if model not in CLAUDE_MODELS:
        raise ValueError(f"unknown model {model}")
    if claude_spent() >= CLAUDE_CAP_USD:
        raise BudgetExceeded(f"Claude ledger ${claude_spent():.4f} reached cap ${CLAUDE_CAP_USD}")
    if _overhead.get("stop"):
        raise BudgetExceeded(_overhead["stop"])
    if CLAUDE_MAX_CALLS and claude_calls() >= CLAUDE_MAX_CALLS:
        raise BudgetExceeded(f"Claude ledger reached {claude_calls()} calls (cap {CLAUDE_MAX_CALLS})")
    exe = shutil.which("claude")
    if not exe:
        raise RuntimeError("claude CLI not found")
    require_claude_subscription(exe)
    prompt = user + (chr(10) * 2 + "Answer with one JSON object only, no prose, no code fences." if json_mode else "")
    t0 = time.perf_counter()
    p = subprocess.run([exe, "-p", "--model", CLAUDE_MODELS[model], "--tools", "", "--output-format", "stream-json",
                        "--verbose", "--no-session-persistence", "--strict-mcp-config", "--setting-sources", "",
                        "--system-prompt", system]
                       + (["--json-schema", json.dumps(json_schema, separators=(",", ":"))] if json_schema is not None else []),
                       input=prompt, capture_output=True, text=True, encoding="utf-8",
                       timeout=timeout, cwd=str(Path.home()), env=claude_env())
    dt = time.perf_counter() - t0
    try:
        env = parse_stream(p.stdout)
    except Exception:
        raise RuntimeError(f"claude CLI failed: {(p.stderr or p.stdout)[-300:]}")
    text = env.get("result") or ""
    usd = float(env.get("total_cost_usd") or 0.0)
    if env.get("is_error"):
        # The CLI reports API errors (usage limit, 429, auth) as a normal JSON envelope whose "result" is the error
        # text. Never hand that to callers as model output: a writer would "write" it and the run would record
        # dozens of fake abstains. A usage limit stops the run like the spend cap does.
        msg = f"claude CLI error ({env.get('api_error_status') or env.get('terminal_reason')}): {text[:200]}"
        if env.get("api_error_status") == 429 or "limit" in text.lower():
            raise BudgetExceeded(msg)
        raise RuntimeError(msg)
    key_source = env["_init"].get("apiKeySource")
    if key_source != "none":
        # Fail closed: a subscription login reports apiKeySource "none". A missing init event or field means we
        # can't prove the call stayed off the API, so stop rather than risk billing it.
        raise NotSubscription(f"claude CLI did not confirm a subscription login (apiKeySource={key_source!r}); stopping")
    used = sorted((env.get("modelUsage") or {}).keys()) or [env["_init"].get("model")]
    api_s = (env.get("duration_api_ms") or 0) / 1000
    overhead = max(0.0, dt - api_s)
    windows = (env["_limits"].get("unifiedWindows") or {})
    util = {k: w.get("utilization") for k, w in windows.items() if isinstance(w, dict)}
    with _lock:
        _overhead["s"] += overhead
        led = _read_claude_ledger()
        led.setdefault("usd", 0.0)
        led.setdefault("calls", 0)
        led["usd"] = round(led["usd"] + usd, 6)
        led["calls"] += 1
        led.setdefault("log", []).append({
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "tag": tag, "model": model, "model_used": used,
            "api_key_source": key_source, "wall_s": round(dt, 3), "duration_ms": env.get("duration_ms"),
            "duration_api_ms": env.get("duration_api_ms"), "cli_overhead_s": round(overhead, 3),
            "usd_api_equiv": round(usd, 6), "utilization": util})
        CLAUDE_LEDGER.parent.mkdir(parents=True, exist_ok=True)
        tmp = CLAUDE_LEDGER.with_suffix(".tmp")  # atomic, like the OpenAI ledger: readers never see half a file
        tmp.write_text(json.dumps(led))
        tmp.replace(CLAUDE_LEDGER)
    hot = {k: v for k, v in util.items() if isinstance(v, (int, float)) and v >= CLAUDE_MAX_UTILIZATION}
    js = parse_json(text) if json_mode or (text or "").strip().startswith("{") else None
    out = {"text": text, "json": js, "usd": usd, "latency_s": round(dt, 3), "usage": env.get("usage"), "model": model,
           "billing": "claude-cli-subscription", "model_used": used, "duration_ms": env.get("duration_ms"),
           "duration_api_ms": env.get("duration_api_ms"), "cli_overhead_s": round(overhead, 3)}
    if hot:
        # This reply is good and recorded; the next call would eat the last of the plan's window.
        _overhead.setdefault("stop", f"subscription utilization {hot} >= {CLAUDE_MAX_UTILIZATION}")
    return out
