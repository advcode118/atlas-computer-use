"""Failure bundles: one small JSON file per FAILED eval task, so a failure can be read (or handed to a fixer)
without re-running it. Passing tasks write nothing.

    <out_dir>/<run_id>/<task_id>/bundle.json      (ids sanitised to filesystem-safe names)

The writer only OBSERVES: it never changes a row, a grade or a pass/fail decision, makes no model or network
call, and never raises (a failed write is a warning on stderr). Schema and caps: docs/FAILURE_BUNDLES.md.
"""
from __future__ import annotations

import datetime as _dt
import functools
import json
import re
import subprocess
import sys
from pathlib import Path

SCHEMA_VERSION = 1
DEFAULT_DIR = Path(__file__).resolve().parent / "bundles"
REPO = Path(__file__).resolve().parents[2]

CAP_SCRIPT = 4000
CAP_TRACEBACK = 4000
CAP_TEXT = 1000
MAX_BYTES = 32 * 1024
PASS_STATUSES = frozenset({"pass", "patched", "drift"})  # globe: drift = a pass on a moved page

FIELDS = ("task_id", "prompt", "site", "eval_name", "run_id", "status", "map_version", "saved_shape",
          "generated_script", "failing_step", "error", "traceback", "screenshot", "final_answer", "verifier",
          "started_at", "finished_at", "duration_s", "git_sha", "atlas_spend", "extra")
_CAPS = {"generated_script": CAP_SCRIPT, "traceback": CAP_TRACEBACK}


def truncate(text, cap: int = CAP_TEXT):
    """Cap a text value at `cap` chars with a visible marker; None stays None, non-strings are str()'d."""
    if text is None:
        return None
    s = text if isinstance(text, str) else str(text)
    if len(s) <= cap:
        return s
    return s[:cap] + f"...[truncated {len(s) - cap} chars]"


def safe_id(s, max_len: int = 120) -> str:
    """Filesystem-safe name: [A-Za-z0-9._-] only, no leading dots, never empty, bounded length."""
    out = re.sub(r"[^A-Za-z0-9._-]+", "_", str(s or "")).strip("._") or "unnamed"
    return out[:max_len]


def utc_now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def default_run_id() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def iso(ts: float | None) -> str | None:
    """Epoch seconds -> ISO8601 UTC."""
    if ts is None:
        return None
    return _dt.datetime.fromtimestamp(ts, _dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@functools.lru_cache(maxsize=1)
def git_sha() -> str | None:
    try:
        p = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=REPO, capture_output=True, text=True,
                           timeout=5)
        return p.stdout.strip() or None if p.returncode == 0 else None
    except Exception:  # noqa: BLE001 - no git, no sha
        return None


def read_script(path) -> str | None:
    """Source text of a saved script (truncated later); None if there is no readable file."""
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace") if path else None
    except Exception:  # noqa: BLE001
        return None


def _small(v, cap: int = CAP_TEXT):
    """Cap strings inside small dicts/lists (verifier, spend, extra) so nested values stay bounded too."""
    if isinstance(v, str):
        return truncate(v, cap)
    if isinstance(v, dict):
        return {str(k): _small(x, cap) for k, x in list(v.items())[:30]}
    if isinstance(v, (list, tuple)):
        return [_small(x, cap) for x in list(v)[:20]]
    if v is None or isinstance(v, (bool, int, float)):
        return v
    return truncate(v, cap)


def build_bundle(run_id: str, eval_name: str, task_id: str, **fields) -> dict:
    b = {k: None for k in FIELDS}
    b.update(schema_version=SCHEMA_VERSION, task_id=str(task_id), eval_name=eval_name, run_id=run_id)
    for k, v in fields.items():
        if k in ("task_id", "eval_name", "run_id"):
            continue
        if k in FIELDS:
            b[k] = v if k != "extra" else {**(b["extra"] or {}), **(v or {})} or None
        else:  # unknown keys are kept, but only under "extra"
            b["extra"] = {**(b["extra"] or {}), k: v}
    for k in ("prompt", "site", "status", "saved_shape", "generated_script", "failing_step", "error",
              "traceback", "screenshot", "final_answer", "started_at", "finished_at"):
        if b[k] is not None:
            b[k] = truncate(b[k], _CAPS.get(k, CAP_TEXT))
    b["saved_shape"] = b["saved_shape"] or "none"
    b["git_sha"] = b["git_sha"] or git_sha()
    for k in ("verifier", "atlas_spend", "extra", "map_version", "duration_s"):
        b[k] = _small(b[k])
    return b


def bundle_path(out_dir, run_id: str, task_id: str) -> Path:
    return Path(out_dir) / safe_id(run_id) / safe_id(task_id) / "bundle.json"


def write_bundle(run_id: str, eval_name: str, task_id: str, out_dir=DEFAULT_DIR, **fields) -> Path | None:
    """Write one failure bundle; returns its path, or None (with a stderr warning) if anything went wrong.
    Never raises."""
    try:
        b = build_bundle(run_id, eval_name, task_id, **fields)
        text = json.dumps(b, sort_keys=True, indent=2, ensure_ascii=False, default=str)
        if len(text.encode("utf-8")) > MAX_BYTES:  # belt and braces: shrink the two big fields hard
            for k in ("generated_script", "traceback", "extra"):
                b[k] = truncate(json.dumps(b[k]) if k == "extra" and b[k] else b[k], 1000)
            text = json.dumps(b, sort_keys=True, indent=2, ensure_ascii=False, default=str)
        p = bundle_path(out_dir, run_id, task_id)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text + "\n", encoding="utf-8")
        return p
    except Exception as e:  # noqa: BLE001 - a bundle must never break the eval
        print(f"[bundles] warning: could not write bundle for {task_id!r}: {type(e).__name__}: {e}",
              file=sys.stderr)
        return None


def verifier_of(verdicts) -> dict | None:
    """Last scriptgen verifier verdict ({verdict, reason, answer_span}) as {verdict, why, quote}."""
    v = (verdicts or [None])[-1] if isinstance(verdicts, list) else verdicts
    if not isinstance(v, dict) or not v:
        return None
    return {"verdict": v.get("verdict"), "why": v.get("reason") or v.get("why"),
            "quote": v.get("answer_span") or v.get("quote")}


# --- per-eval adapters (pure reads of what the eval already has) ---------------------------------------------

def globe_rows(rep: dict, out_dir, run_id: str, seen: dict | None = None, started_at: str | None = None,
               finished_at: str | None = None, entry_of=None, version_of=None, eval_name: str = "globe") -> list[Path]:
    """One bundle per sweep row whose status is not pass / patched / drift. seen[(site, task_key)] = last run
    result for that row, if the caller captured it. entry_of(site, task_key) -> store entry, version_of(site) ->
    active map version: both optional, both wrapped so a store error only loses that field."""
    out = []
    for row in rep.get("rows") or []:
        try:
            if row.get("status") in PASS_STATUSES:
                continue
            site, key = row.get("site"), row.get("task_key")
            res = (seen or {}).get((site, key)) or {}
            entry = _try(entry_of, site, key) or {}
            p = write_bundle(
                run_id, eval_name, f"{site}__{key}", out_dir=out_dir,
                prompt=key, site=site, status=row.get("status"),
                map_version=_try(version_of, site), saved_shape=entry.get("key") or key,
                generated_script=read_script(entry.get("path")), failing_step=res.get("step"),
                error=res.get("error") or row.get("why") or None, traceback=res.get("traceback"),
                screenshot=res.get("screenshot"), final_answer=res.get("answer"),
                verifier={"verdict": "fail", "why": row.get("why") or None, "quote": None},
                started_at=res.get("_started_at") or started_at, finished_at=res.get("_finished_at") or finished_at,
                duration_s=row.get("s"), atlas_spend={"llm_calls": 0, "usd": 0.0},
                extra={"drift": row.get("drift"), "final_url": res.get("final_url")})
            if p:
                out.append(p)
        except Exception as e:  # noqa: BLE001
            print(f"[bundles] warning: skipped globe row: {type(e).__name__}: {e}", file=sys.stderr)
    return out


def solve_status(out: dict, correct) -> str:
    if out.get("errors") and not (out.get("last_run") or out.get("answer")):
        return "error"
    if correct is None and not out.get("answer"):
        return "abstain"
    return "fail"


def solve_bundle(out_dir, run_id: str, eval_name: str, task: dict, out: dict, status: str,
                 started_at: str | None = None, finished_at: str | None = None, duration_s=None,
                 **extra) -> Path | None:
    """Bundle for a scriptgen.solve_script result (shape_eval, live_drift). Reads only."""
    try:
        last = out.get("last_run") or {}
        scripts = out.get("scripts") or []
        errs = out.get("errors") or []
        return write_bundle(
            run_id, eval_name, task.get("id") or "task", out_dir=out_dir,
            prompt=task.get("task") or task.get("description"), site=task.get("site"), status=status,
            map_version=out.get("map_version"), saved_shape=out.get("shape_key") or out.get("reuse"),
            generated_script=read_script(scripts[-1]) if scripts else None, failing_step=last.get("step"),
            error=errs[-1] if errs else last.get("error"), traceback=last.get("traceback"),
            screenshot=last.get("screenshot"), final_answer=out.get("answer") or last.get("unverified_answer"),
            verifier=verifier_of(out.get("verdicts")), started_at=started_at, finished_at=finished_at,
            duration_s=duration_s, atlas_spend={"llm_calls": out.get("llm_calls", 0), "usd": out.get("usd", 0.0)},
            extra=extra or None)
    except Exception as e:  # noqa: BLE001
        print(f"[bundles] warning: skipped solve bundle: {type(e).__name__}: {e}", file=sys.stderr)
        return None


def _try(fn, *a):
    if fn is None:
        return None
    try:
        return fn(*a)
    except Exception:  # noqa: BLE001
        return None
