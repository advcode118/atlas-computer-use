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

    def __init__(self, ledger=None):
        self.ledger = ledger
        self._t = threading.RLock()

    def __enter__(self):
        self._t.acquire()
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
                    if time.time() - os.path.getmtime(self.path) > 60:  # stale lock from a killed process
                        os.remove(self.path)
                except OSError:
                    pass
                if time.time() - t0 > 120:
                    raise TimeoutError("ledger lock")
                time.sleep(0.05)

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
CLAUDE_MODELS = {"claude-opus": "opus", "claude-sonnet": "sonnet", "claude-sonnet-5-5": "sonnet"}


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
        raise RuntimeError(f"unreadable Claude spend ledger {CLAUDE_LEDGER}: {e}") from e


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
                               error: str = "", latency: float | None = None) -> None:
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
        _write_claude_ledger(led)


def claude_spent() -> float:
    return float(_claude_load()["usd"])


def claude_call(model: str, system: str, user: str, *, tag: str = "", json_mode: bool = True, timeout: int = 300) -> dict:
    import shutil
    import subprocess
    if model not in CLAUDE_MODELS:
        raise ValueError(f"unknown model {model}")
    prompt = user + (chr(10) * 2 + "Answer with one JSON object only, no prose, no code fences." if json_mode else "")
    estimate = max(0.0, CLAUDE_RESERVE_USD)
    reservation, budget = _claude_reserve(model, tag, estimate)
    exe = shutil.which("claude")
    if not exe:
        _claude_finish_reservation(reservation, None, release=True, error="claude CLI not found")
        raise RuntimeError("claude CLI not found")
    cli_budget = int(budget * 10000) / 10000.0  # floor (never round upward past the reserved budget)
    t0 = time.perf_counter()
    try:
        p = subprocess.run([exe, "-p", "--model", CLAUDE_MODELS[model], "--max-budget-usd", f"{cli_budget:.4f}",
                            "--tools", "", "--output-format", "json",
                            "--no-session-persistence", "--strict-mcp-config", "--setting-sources", "",
                            "--system-prompt", system], input=prompt, capture_output=True, text=True, encoding="utf-8",
                           timeout=timeout, cwd=str(Path.home()))
    except FileNotFoundError as e:
        _claude_finish_reservation(reservation, None, release=True, error="claude CLI not found")
        raise RuntimeError("claude CLI not found") from e
    except (PermissionError, UnicodeError) as e:
        _claude_finish_reservation(reservation, None, release=True, error=str(e)[:200])
        raise RuntimeError(f"claude CLI could not be started: {e}") from e
    except subprocess.TimeoutExpired as e:
        _claude_finish_reservation(reservation, None, error=f"timeout after {timeout}s")
        raise RuntimeError(f"claude CLI timed out after {timeout}s") from e
    except Exception as e:
        _claude_finish_reservation(reservation, None, error=f"{type(e).__name__}: {str(e)[:200]}")
        raise RuntimeError(f"claude CLI invocation failed: {e}") from e
    dt = time.perf_counter() - t0
    try:
        env = json.loads(p.stdout)
        if not isinstance(env, dict):
            raise ValueError("CLI JSON envelope is not an object")
    except Exception as e:
        _claude_finish_reservation(reservation, None, error=(p.stderr or p.stdout)[-300:], latency=dt)
        raise RuntimeError(f"claude CLI failed: {(p.stderr or p.stdout)[-300:]}") from e
    text = env.get("result") or ""
    reported = env.get("total_cost_usd")
    try:
        usd = max(0.0, float(reported)) if reported is not None else None
    except (TypeError, ValueError):
        usd = None
    if usd is None:
        usd = budget
        _claude_finish_reservation(reservation, None, error="Claude CLI did not report its cost", latency=dt)
    else:
        _claude_finish_reservation(reservation, usd, latency=dt)
    js = parse_json(text) if json_mode or (text or "").strip().startswith("{") else None
    return {"text": text, "json": js, "usd": usd, "latency_s": round(dt, 3), "usage": env.get("usage"), "model": model,
            "billing": "claude-cli"}
