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

    def __exit__(self, *a):
        try:
            os.close(self.fd)
            try:
                os.remove(str(LEDGER) + ".lock")
            except FileNotFoundError:
                pass
        finally:
            self._t.release()


_lock = _Lock()


class BudgetExceeded(RuntimeError):
    pass


def _key() -> str:
    return KEY_FILE.read_text().strip()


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


def call(model: str, system: str, user: str, *, max_out: int = 6000, effort: str = "medium",
         tag: str = "", json_mode: bool = True, retries: int = 2) -> dict:
    """One Responses call. Returns {text, json, usd, latency_s, usage, model}."""
    if model.startswith("claude-"):
        return claude_call(model, system, user, tag=tag, json_mode=json_mode)
    if model not in PRICES:
        raise ValueError(f"unknown model {model}")
    est_in = (len(system) + len(user)) / 3.2  # chars per token, deliberately low (overestimates tokens)
    worst = (est_in * PRICES[model]["in"] + max_out * PRICES[model]["out"]) / 1e6
    reservation = _reserve(model, worst, tag, effort)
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
    last_err = None
    for attempt in range(retries + 1):
        t0 = time.perf_counter()
        try:
            r = httpx.post("https://api.openai.com/v1/responses", json=body, timeout=240,
                           headers={"Authorization": f"Bearer {_key()}"})
        except httpx.HTTPError as e:
            last_err = e
            time.sleep(3 * (attempt + 1))
            continue
        latency = time.perf_counter() - t0
        if r.status_code in (429, 500, 502, 503, 504):
            last_err = RuntimeError(f"HTTP {r.status_code}: {r.text[:300]}")
            time.sleep(5 * (attempt + 1))
            continue
        if r.status_code != 200:
            _finish_reservation(reservation, None, failed=True)
            raise RuntimeError(f"HTTP {r.status_code}: {r.text[:500]}")
        data = r.json()
        usage = data.get("usage") or {}
        usd = cost(model, usage)
        text = "".join(
            part.get("text", "")
            for item in data.get("output", []) if item.get("type") == "message"
            for part in item.get("content", []) if part.get("type") in ("output_text", "text")
        )
        _finish_reservation(reservation, {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "model": model, "tag": tag, "effort": effort,
            "input_tokens": usage.get("input_tokens", 0),
            "cached_tokens": (usage.get("input_tokens_details") or {}).get("cached_tokens", 0),
            "output_tokens": usage.get("output_tokens", 0),
            "reasoning_tokens": (usage.get("output_tokens_details") or {}).get("reasoning_tokens", 0),
            "usd": round(usd, 6), "latency_s": round(latency, 2), "status": data.get("status"),
        })
        parsed = None
        if json_mode or text.strip().startswith("{"):
            parsed = parse_json(text)
        return {"text": text, "json": parsed, "usd": usd, "latency_s": latency, "usage": usage,
                "model": model, "status": data.get("status")}
    _finish_reservation(reservation, None, failed=True)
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
CLAUDE_MODELS = {"claude-opus": "opus", "claude-sonnet": "sonnet", "claude-sonnet-5-5": "sonnet"}


def _claude_load() -> dict:
    if not CLAUDE_LEDGER.exists():
        return {"usd": 0.0, "calls": 0}
    try:
        led = json.loads(CLAUDE_LEDGER.read_text())
        if not isinstance(led, dict) or not isinstance(led.get("usd"), (int, float)) or not isinstance(led.get("calls"), int):
            raise ValueError("bad ledger shape")
        return led
    except Exception as e:
        raise RuntimeError(f"unreadable Claude spend ledger {CLAUDE_LEDGER}: {e}") from e


def claude_spent() -> float:
    return float(_claude_load()["usd"])


def claude_call(model: str, system: str, user: str, *, tag: str = "", json_mode: bool = True, timeout: int = 300) -> dict:
    import shutil
    import subprocess
    if model not in CLAUDE_MODELS:
        raise ValueError(f"unknown model {model}")
    prompt = user + (chr(10) * 2 + "Answer with one JSON object only, no prose, no code fences." if json_mode else "")
    # Hold the ledger lock for the whole CLI invocation: the cap check and the spend write are one atomic operation,
    # so concurrent processes cannot both pass the check and then write their costs afterwards.
    with _lock:
        led = _claude_load()
        if float(led["usd"]) >= CLAUDE_CAP_USD:
            raise BudgetExceeded(f"Claude ledger ${float(led['usd']):.4f} reached cap ${CLAUDE_CAP_USD}")
        exe = shutil.which("claude")
        if not exe:
            raise RuntimeError("claude CLI not found")
        t0 = time.perf_counter()
        p = subprocess.run([exe, "-p", "--model", CLAUDE_MODELS[model], "--tools", "", "--output-format", "json",
                            "--no-session-persistence", "--strict-mcp-config", "--setting-sources", "",
                            "--system-prompt", system], input=prompt, capture_output=True, text=True, encoding="utf-8",
                           timeout=timeout, cwd=str(Path.home()))
        dt = time.perf_counter() - t0
        try:
            env = json.loads(p.stdout)
        except Exception:
            raise RuntimeError(f"claude CLI failed: {(p.stderr or p.stdout)[-300:]}")
        text = env.get("result") or ""
        usd = float(env.get("total_cost_usd") or 0.0)
        led["usd"] = round(float(led["usd"]) + usd, 6)
        led["calls"] += 1
        CLAUDE_LEDGER.parent.mkdir(parents=True, exist_ok=True)
        tmp = CLAUDE_LEDGER.with_name(f"{CLAUDE_LEDGER.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex}.tmp")
        tmp.write_text(json.dumps(led))
        tmp.replace(CLAUDE_LEDGER)
    js = parse_json(text) if json_mode or (text or "").strip().startswith("{") else None
    return {"text": text, "json": js, "usd": usd, "latency_s": round(dt, 3), "usage": env.get("usage"), "model": model,
            "billing": "claude-cli"}
