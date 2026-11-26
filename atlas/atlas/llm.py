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

    def __init__(self, ledger=None):
        self.ledger = ledger

    def __enter__(self):
        self._t.acquire()
        try:
            ledger = self.ledger() if callable(self.ledger) else (self.ledger or LEDGER)
            ledger.parent.mkdir(parents=True, exist_ok=True)
            self.path = str(ledger) + ".lock"
            t0 = time.time()
            while True:
                try:
                    self.fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                    return self
                except FileExistsError:
                    try:
                        if time.time() - os.path.getmtime(self.path) > 60:
                            os.remove(self.path)
                    except OSError:
                        pass
                    if time.time() - t0 > 120:
                        raise TimeoutError("ledger lock")
                    time.sleep(0.05)
        except BaseException:
            self._t.release()
            raise

    def __exit__(self, *a):
        try:
            os.close(self.fd)
            try:
                os.remove(self.path)
            except FileNotFoundError:
                pass
        finally:
            self._t.release()


_lock = _Lock()
_claude_lock = _Lock(lambda: CLAUDE_LEDGER)


class BudgetExceeded(RuntimeError):
    pass


def _key() -> str:
    key = KEY_FILE.read_text().strip()
    if not key:
        raise RuntimeError(f"empty OpenAI key file {KEY_FILE}")
    return key


def _load() -> dict:
    if LEDGER.exists():
        return json.loads(LEDGER.read_text())
    return {"cap_usd": CAP_USD, "prices": PRICES, "calls": []}


def _write_ledger(led: dict) -> None:
    LEDGER.parent.mkdir(parents=True, exist_ok=True)
    tmp = LEDGER.with_name(f"{LEDGER.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex}.tmp")
    tmp.write_text(json.dumps(led, indent=1))
    tmp.replace(LEDGER)


def _reserve(model: str, worst: float, tag: str, effort: str) -> str:
    """Write a worst-case reservation before the HTTP call, while holding the ledger lock."""
    reservation = uuid.uuid4().hex
    with _lock:
        led = _load()
        total = round(sum(c["usd"] for c in led["calls"]), 6)
        if total + worst > CAP_USD:
            raise BudgetExceeded(f"spent/reserved ${total:.4f}; worst case ${worst:.4f} would pass cap ${CAP_USD}")
        led["calls"].append({"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "model": model, "tag": tag,
                             "effort": effort, "usd": worst, "status": "reserved",
                             "reservation": reservation})
        _write_ledger(led)
    return reservation


def _finish_reservation(reservation: str, entry: dict | None, failed: bool = False) -> None:
    """Reconcile one reservation with its actual cost, or keep its worst case as a conservative failure cost."""
    with _lock:
        led = _load()
        for i in range(len(led["calls"]) - 1, -1, -1):
            if led["calls"][i].get("reservation") == reservation:
                if entry is not None:
                    entry.pop("reservation", None)
                    led["calls"][i] = entry
                elif failed:
                    led["calls"][i]["status"] = "failed"
                else:
                    del led["calls"][i]
                break
        _write_ledger(led)


def spent() -> float:
    return round(sum(c["usd"] for c in _load()["calls"]), 6)


def cost(model: str, usage: dict) -> float:
    p = PRICES[model]
    inp = usage.get("input_tokens", 0)
    cached = (usage.get("input_tokens_details") or {}).get("cached_tokens", 0) or 0
    out = usage.get("output_tokens", 0)
    return ((inp - cached) * p["in"] + cached * p["cached"] + out * p["out"]) / 1e6


def _input_token_upper_bound(system: str, user: str) -> int:
    """UTF-8 bytes are a hard upper bound on BPE tokens; include request framing overhead."""
    return max(1, len(system.encode("utf-8")) + len(user.encode("utf-8")) + 512)


def _usage_is_accounted(usage: dict) -> bool:
    return bool((usage.get("input_tokens") or 0) > 0 and (usage.get("output_tokens") or 0) > 0)


def call(model: str, system: str, user: str, *, max_out: int = 6000, effort: str = "medium",
         tag: str = "", json_mode: bool = True, retries: int = 2) -> dict:
    """One Responses call. Returns {text, json, usd, latency_s, usage, model}."""
    if model.startswith("claude-"):
        return claude_call(model, system, user, tag=tag, json_mode=json_mode)
    if model not in PRICES:
        raise ValueError(f"unknown model {model}")
    if not isinstance(system, str) or not isinstance(user, str):
        raise TypeError("system and user must be strings")
    key = _key()
    body = {
        "model": model,
        "instructions": system,
        "input": [{"role": "user", "content": user}],
        "max_output_tokens": max_out,
        "reasoning": {"effort": effort},
        "store": False,
    }
    if json_mode:
        body["text"] = {"format": {"type": "json_object"}}
        if "json" not in user.lower():  # the API requires the word in the input
            body["input"][0]["content"] = user + "\n\nAnswer with one JSON object."
    json.dumps(body)
    est_in = _input_token_upper_bound(system, body["input"][0]["content"])
    worst = (est_in * PRICES[model]["in"] + max_out * PRICES[model]["out"]) / 1e6
    last_err = None
    for attempt in range(retries + 1):
        reservation = _reserve(model, worst, tag, effort)
        t0 = time.perf_counter()
        try:
            r = httpx.post("https://api.openai.com/v1/responses", json=body, timeout=240,
                           headers={"Authorization": f"Bearer {key}"})
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.UnsupportedProtocol, httpx.InvalidURL) as e:
            _finish_reservation(reservation, None)  # definite pre-send failure: no server-side bill is possible
            last_err = e
            if attempt < retries:
                time.sleep(3 * (attempt + 1))
            continue
        except httpx.HTTPError as e:
            _finish_reservation(reservation, None, failed=True)  # ambiguous after send: keep the conservative charge
            last_err = e
            if attempt < retries:
                time.sleep(3 * (attempt + 1))
            continue
        except (TypeError, ValueError) as e:
            _finish_reservation(reservation, None)
            raise RuntimeError(f"OpenAI request construction failed: {e}") from e
        latency = time.perf_counter() - t0
        if r.status_code in (429, 500, 502, 503, 504):
            _finish_reservation(reservation, None, failed=True)
            last_err = RuntimeError(f"HTTP {r.status_code}: {r.text[:300]}")
            if attempt < retries:
                time.sleep(5 * (attempt + 1))
            continue
        if r.status_code != 200:
            _finish_reservation(reservation, None, failed=True)
            raise RuntimeError(f"HTTP {r.status_code}: {r.text[:500]}")
        try:
            data = r.json()
        except (TypeError, ValueError) as e:
            _finish_reservation(reservation, None, failed=True)
            last_err = e
            if attempt < retries:
                time.sleep(3 * (attempt + 1))
                continue
            break
        usage = data.get("usage") or {}
        usage_accounted = _usage_is_accounted(usage)
        usd = cost(model, usage) if usage_accounted else worst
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
        if not usage_accounted:
            entry["billing"] = "conservative_no_usage"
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
    return {"spent_usd": spent(), "cap_usd": CAP_USD, "by_model": by}


# --- Claude backend (stand-in while the OpenAI org limit blocks calls) -------------------------------------------
# Runs the local `claude` CLI headless with NO tools, no MCP and no settings: a plain model call. Its spend is kept
# in a separate ledger with its own cap and never counts against (or is hidden inside) the OpenAI budget above.
CLAUDE_LEDGER = Path(os.environ.get("ATLAS_CLAUDE_LEDGER", Path.home() / ".cu-optimisation" / "claude-spend-atlas.json"))
CLAUDE_CAP_USD = float(os.environ.get("ATLAS_CLAUDE_CAP_USD", "8"))
CLAUDE_RESERVE_USD = float(os.environ.get("ATLAS_CLAUDE_RESERVE_USD", "1.0"))
CLAUDE_MODELS = {"claude-opus": "opus", "claude-sonnet": "claude-sonnet-5-5", "claude-sonnet-5-5": "claude-sonnet-5-5"}
CLAUDE_MAX_CALLS = int(os.environ.get("ATLAS_CLAUDE_MAX_CALLS", "0"))
CLAUDE_MAX_UTILIZATION = float(os.environ.get("ATLAS_CLAUDE_MAX_UTILIZATION", "0.9"))
API_BILLED_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")
SUBSCRIPTION_AUTH = ("oauth_token", "claude.ai", "claudeai", "oauth")
_overhead = {"s": 0.0}
_auth_ok: list = []


class NotSubscription(RuntimeError):
    pass


def claude_env() -> dict:
    return {k: v for k, v in os.environ.items() if k not in API_BILLED_ENV}


def _claude_load() -> dict:
    if not CLAUDE_LEDGER.exists():
        return {"usd": 0.0, "calls": 0, "reservations": {}, "entries": []}
    try:
        led = json.loads(CLAUDE_LEDGER.read_text())
        if not isinstance(led, dict) or not isinstance(led.get("usd"), (int, float)) or not isinstance(led.get("calls"), int):
            raise ValueError("bad ledger shape")
        reservations = led.setdefault("reservations", {})
        entries = led.setdefault("entries", [])
        if not isinstance(reservations, dict) or not isinstance(entries, list):
            raise ValueError("bad ledger reservations shape")
        return led
    except Exception as e:
        raise BudgetExceeded(f"unreadable Claude spend ledger {CLAUDE_LEDGER}: {e}") from e


def _write_claude_ledger(led: dict) -> None:
    CLAUDE_LEDGER.parent.mkdir(parents=True, exist_ok=True)
    tmp = CLAUDE_LEDGER.with_name(f"{CLAUDE_LEDGER.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex}.tmp")
    tmp.write_text(json.dumps(led))
    tmp.replace(CLAUDE_LEDGER)


def _claude_reserved(led: dict) -> float:
    return sum(float(r.get("usd", CLAUDE_RESERVE_USD)) for r in led.get("reservations", {}).values())


def _claude_reserve(model: str, tag: str, estimate: float) -> tuple[str, float]:
    """Reserve a call's full worst-case estimate only when the remaining cap covers it."""
    reservation = uuid.uuid4().hex
    with _claude_lock:
        led = _claude_load()
        if CLAUDE_MAX_CALLS and led["calls"] + len(led["reservations"]) >= CLAUDE_MAX_CALLS:
            raise BudgetExceeded(f"Claude ledger reached its cap of {CLAUDE_MAX_CALLS} calls")
        total = round(float(led["usd"]) + _claude_reserved(led), 6)
        remaining = round(CLAUDE_CAP_USD - total, 6)
        if estimate <= 0 or remaining < estimate:
            raise BudgetExceeded(
                f"Claude spent/reserved ${total:.4f} + est ${estimate:.4f} > cap ${CLAUDE_CAP_USD}"
            )
        budget = round(estimate, 6)
        led["reservations"][reservation] = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "model": model, "tag": tag,
                                            "usd": budget, "status": "reserved"}
        _write_claude_ledger(led)
    return reservation, budget


def _claude_finish_reservation(reservation: str, actual: float | None, *, release: bool = False,
                               error: str = "", latency: float | None = None, log: dict | None = None) -> None:
    with _claude_lock:
        led = _claude_load()
        res = led["reservations"].pop(reservation, None)
        if res is None:
            _write_claude_ledger(led)
            return
        entry = dict(res)
        if latency is not None:
            entry["latency_s"] = round(latency, 3)
        if release:
            entry.update({"status": "released", "usd": 0.0, "error": error})
        elif actual is None:
            charge = float(res.get("usd", CLAUDE_RESERVE_USD))
            led["usd"] = round(float(led["usd"]) + charge, 6)
            led["calls"] += 1
            entry.update({"status": "failed", "usd": round(charge, 6), "error": error or "ambiguous failure"})
        else:
            charge = max(0.0, float(actual))
            led["usd"] = round(float(led["usd"]) + charge, 6)
            led["calls"] += 1
            entry.update({"status": "completed", "usd": round(charge, 6)})
        led["entries"].append(entry)
        if log is not None:
            led.setdefault("log", []).append(log)
        _write_claude_ledger(led)


def claude_spent() -> float:
    with _claude_lock:
        return float(_claude_load()["usd"])


def claude_calls() -> int:
    with _claude_lock:
        return int(_claude_load()["calls"])


def claude_overhead_s() -> float:
    """Seconds this process spent in claude CLI calls beyond the model's own API time (startup, parsing)."""
    return _overhead["s"]


def require_claude_subscription(exe: str | None = None) -> dict:
    """Refuse to run unless `claude auth status`, under claude_env(), reports a subscription login."""
    import shutil
    import subprocess
    if _auth_ok:
        return _auth_ok[0]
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
    _auth_ok.append(st)
    return st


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


def claude_call(model: str, system: str, user: str, *, tag: str = "", json_mode: bool = True, timeout: int = 300) -> dict:
    import shutil
    import subprocess
    if model not in CLAUDE_MODELS:
        raise ValueError(f"unknown model {model}")
    if claude_spent() >= CLAUDE_CAP_USD:
        raise BudgetExceeded(f"Claude ledger ${claude_spent():.4f} reached cap ${CLAUDE_CAP_USD}")
    if _overhead.get("stop"):
        raise BudgetExceeded(_overhead["stop"])
    prompt = user + (chr(10) * 2 + "Answer with one JSON object only, no prose, no code fences." if json_mode else "")
    reservation, budget = _claude_reserve(model, tag, max(0.0, CLAUDE_RESERVE_USD))
    exe = shutil.which("claude")
    try:
        if not exe:
            raise RuntimeError("claude CLI not found")
        require_claude_subscription(exe)
    except Exception as e:
        _claude_finish_reservation(reservation, None, release=True, error=type(e).__name__)
        raise
    cli_budget = int(budget * 10000) / 10000.0
    t0 = time.perf_counter()
    try:
        p = subprocess.run([exe, "-p", "--model", CLAUDE_MODELS[model], "--max-budget-usd", f"{cli_budget:.4f}",
                            "--tools", "", "--output-format", "stream-json", "--verbose", "--no-session-persistence",
                            "--strict-mcp-config", "--setting-sources", "", "--system-prompt", system],
                           input=prompt, capture_output=True, text=True, encoding="utf-8",
                           timeout=timeout, cwd=str(Path.home()), env=claude_env())
    except FileNotFoundError as e:
        _claude_finish_reservation(reservation, None, release=True, error="claude CLI not found")
        raise RuntimeError("claude CLI not found") from e
    except (PermissionError, UnicodeEncodeError) as e:
        _claude_finish_reservation(reservation, None, release=True, error=type(e).__name__)
        raise RuntimeError(f"claude CLI could not be started: {e}") from e
    except Exception as e:
        _claude_finish_reservation(reservation, None, error=type(e).__name__)
        raise RuntimeError(f"claude CLI invocation failed: {e}") from e
    dt = time.perf_counter() - t0
    try:
        env = parse_stream(p.stdout)
    except Exception as e:
        _claude_finish_reservation(reservation, None, error=type(e).__name__, latency=dt)
        raise RuntimeError(f"claude CLI failed: {(p.stderr or p.stdout)[-300:]}") from e
    text = env.get("result") or ""
    reported = env.get("total_cost_usd")
    try:
        actual = max(0.0, float(reported)) if reported is not None else None
    except (TypeError, ValueError):
        actual = None
    key_source = env["_init"].get("apiKeySource")
    if env.get("is_error"):
        # The CLI reports API errors (usage limit, 429, auth) as a normal JSON envelope whose "result" is the error
        # text. Never hand that to callers as model output: a writer would "write" it and the run would record
        # dozens of fake abstains. A usage limit stops the run like the spend cap does.
        msg = f"claude CLI error ({env.get('api_error_status') or env.get('terminal_reason')}): {text[:200]}"
        _claude_finish_reservation(reservation, actual, error="Claude CLI error", latency=dt)
        if env.get("api_error_status") == 429 or "limit" in text.lower():
            raise BudgetExceeded(msg)
        raise RuntimeError(msg)
    if key_source != "none":
        # Fail closed: a subscription login reports apiKeySource "none". A missing init event or field means we
        # can't prove the call stayed off the API, so stop rather than risk billing it.
        _claude_finish_reservation(reservation, actual, error="subscription not confirmed", latency=dt)
        raise NotSubscription(f"claude CLI did not confirm a subscription login (apiKeySource={key_source!r}); stopping")
    used = sorted((env.get("modelUsage") or {}).keys()) or [env["_init"].get("model")]
    api_s = (env.get("duration_api_ms") or 0) / 1000
    overhead = max(0.0, dt - api_s)
    windows = (env["_limits"].get("unifiedWindows") or {})
    util = {k: w.get("utilization") for k, w in windows.items() if isinstance(w, dict)}
    usd = budget if actual is None else actual
    _claude_finish_reservation(reservation, actual, latency=dt, error="Claude CLI did not report its cost", log={
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "tag": tag, "model": model, "model_used": used,
        "api_key_source": key_source, "wall_s": round(dt, 3), "duration_ms": env.get("duration_ms"),
        "duration_api_ms": env.get("duration_api_ms"), "cli_overhead_s": round(overhead, 3),
        "usd_api_equiv": round(usd, 6), "utilization": util})
    with _claude_lock._t:
        _overhead["s"] += overhead
    hot = {k: v for k, v in util.items() if isinstance(v, (int, float)) and v >= CLAUDE_MAX_UTILIZATION}
    js = parse_json(text) if json_mode or (text or "").strip().startswith("{") else None
    out = {"text": text, "json": js, "usd": usd, "latency_s": round(dt, 3), "usage": env.get("usage"), "model": model,
           "billing": "claude-cli-subscription", "model_used": used, "duration_ms": env.get("duration_ms"),
           "duration_api_ms": env.get("duration_api_ms"), "cli_overhead_s": round(overhead, 3)}
    if hot:
        # This reply is good and recorded; the next call would eat the last of the plan's window.
        _overhead.setdefault("stop", f"subscription utilization {hot} >= {CLAUDE_MAX_UTILIZATION}")
    return out
