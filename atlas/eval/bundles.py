"""Failure bundles: one small JSON file per FAILED eval task, so a failure can be read (or handed to a fixer)
without re-running it. Passing tasks write nothing.

    <out_dir>/<run_id>/<task_dir>/bundle.json     (run_id sanitised; task_dir = 60-char safe prefix + "-" +
                                                   10 hex of sha1(task_id); the full task_id is in bundle.json)

The writer only OBSERVES: it never changes a row, a grade or a pass/fail decision, makes no model or network
call, and never raises (a failed write is a warning on stderr). Schema and caps: docs/FAILURE_BUNDLES.md.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import functools
import hashlib
import json
import re
import subprocess
import sys
import urllib.parse
from pathlib import Path

from atlas import auth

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
_CAPS = {"traceback": CAP_TRACEBACK}  # generated_script: elide_helpers + truncate_middle(CAP_SCRIPT)


def truncate(text, cap: int = CAP_TEXT):
    """Cap a text value at `cap` chars with a visible marker; None stays None, non-strings are str()'d."""
    if text is None:
        return None
    s = text if isinstance(text, str) else str(text)
    if len(s) <= cap:
        return s
    return s[:cap] + f"...[truncated {len(s) - cap} chars]"


def truncate_middle(text, cap: int = CAP_SCRIPT):
    """Like truncate, but keep the head AND the tail around the marker (so the end of run() survives)."""
    if text is None:
        return None
    s = text if isinstance(text, str) else str(text)
    if len(s) <= cap:
        return s
    head = cap // 2
    return s[:head] + f"\n...[truncated {len(s) - cap} chars]...\n" + s[len(s) - (cap - head):]


_HELPERS_RE = re.compile(r"^# --- Atlas runtime helpers\b.*?^# --- end helpers ---[ \t]*$", re.M | re.S)


def elide_helpers(src):
    """Replace the inlined runtime-helpers block of a generated script with a one-line note, keeping the header
    comments before it and the task-specific code after it. Unchanged if the markers are absent."""
    if not isinstance(src, str):
        return src
    m = _HELPERS_RE.search(src)
    if not m:
        return src
    return src[:m.start()] + f"# [atlas runtime helpers elided: {m.end() - m.start()} chars]" + src[m.end():]


def safe_id(s, max_len: int = 120) -> str:
    """Filesystem-safe name: [A-Za-z0-9._-] only, no leading dots, never empty, bounded length."""
    out = re.sub(r"[^A-Za-z0-9._-]+", "_", str(s or "")).strip("._") or "unnamed"
    return out[:max_len]


def task_dir(task_id) -> str:
    """Bundle directory name: a readable 60-char safe prefix + "-" + 10 hex of sha1(full task_id), so long ids that
    share a prefix never collide and paths stay short on Windows."""
    return f"{safe_id(task_id, 60)}-{hashlib.sha1(str(task_id).encode('utf-8')).hexdigest()[:10]}"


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
    if b["generated_script"] is not None:
        b["generated_script"] = truncate_middle(elide_helpers(b["generated_script"]), CAP_SCRIPT)
    for k in ("prompt", "site", "status", "saved_shape", "failing_step", "error",
              "traceback", "screenshot", "final_answer", "started_at", "finished_at"):
        if b[k] is not None:
            b[k] = truncate(b[k], _CAPS.get(k, CAP_TEXT))
    b["saved_shape"] = b["saved_shape"] or "none"
    b["git_sha"] = b["git_sha"] or git_sha()
    for k in ("verifier", "atlas_spend", "extra", "map_version", "duration_s"):
        b[k] = _small(b[k])
    return b


def bundle_path(out_dir, run_id: str, task_id: str) -> Path:
    return Path(out_dir) / safe_id(run_id) / task_dir(task_id) / "bundle.json"


def write_bundle(run_id: str, eval_name: str, task_id: str, out_dir=DEFAULT_DIR, **fields) -> Path | None:
    """Write one failure bundle; returns its path, or None (with a stderr warning) if anything went wrong.
    Never raises."""
    try:
        b = build_bundle(run_id, eval_name, task_id, **fields)
        b = auth.redact_data(b, auth.secret_values(str(b.get("site") or "")))
        text = json.dumps(b, sort_keys=True, indent=2, ensure_ascii=False, default=str)
        if len(text.encode("utf-8")) > MAX_BYTES:  # belt and braces: shrink the two big fields hard
            b["generated_script"] = truncate_middle(b["generated_script"], 1000)
            for k in ("traceback", "extra"):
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


def _task_site_key(task: dict) -> str | None:
    """The map key a task ran under, deriving the host from start_url when the row has no explicit site."""
    site = task.get("site")
    if not site:
        try:
            site = urllib.parse.urlsplit(task.get("start_url") or "").netloc
        except (TypeError, ValueError):
            site = ""
    if not site:
        return None
    return auth.keyed(site, task.get("auth_state")) if task.get("auth_state") else site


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
            prompt=task.get("task") or task.get("description"),
            site=_task_site_key(task),
            status=status,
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


# --- run index + narration CLI ------------------------------------------------------------------------------

def _one_line(b: dict) -> str:
    v = b.get("verifier")
    why = b.get("error") or (v.get("why") if isinstance(v, dict) else None) or ""
    line = f"{b.get('site') or '?'} | {b.get('status') or '?'} | {str(why)[:120]}"
    ans = b.get("final_answer")
    return line + (f" | answer: {str(ans)[:60]}" if ans not in (None, "") else "")


def _load_bundle(path: Path):
    """Parse one bundle.json; None on any corrupt file (bad JSON, non-dict)."""
    try:
        b = json.loads(path.read_text(encoding="utf-8"))
        return b if isinstance(b, dict) else None
    except Exception:  # noqa: BLE001 - a corrupt bundle must never break the index
        return None


def build_index(out_dir) -> dict:
    """Scan <out_dir>/<run_id>/<task_dir>/bundle.json into the index dict. Deterministic apart from
    generated_at; corrupt files are skipped and counted under "skipped"."""
    out_dir = Path(out_dir)
    runs: dict[str, list] = {}
    skipped = 0
    for p in sorted(out_dir.glob("*/*/bundle.json")):
        b = _load_bundle(p)
        if b is None:
            skipped += 1
            continue
        entry = {"task_id": str(b.get("task_id") or p.parent.name),
                 "eval_name": b.get("eval_name"), "site": b.get("site"), "status": b.get("status"),
                 "saved_shape": b.get("saved_shape"), "one_line": _one_line(b),
                 "final_url": extra.get("final_url") if isinstance(extra := b.get("extra"), dict) else None,
                 "path": p.relative_to(out_dir).as_posix()}
        runs.setdefault(p.parent.parent.name, []).append(entry)
    return {"schema_version": SCHEMA_VERSION, "generated_at": utc_now(), "skipped": skipped,
            "runs": [{"run_id": rid, "n_bundles": len(bs),
                      "bundles": sorted(bs, key=lambda e: e["task_id"])}
                     for rid, bs in sorted(runs.items(), reverse=True)]}


def _latest_md(idx: dict) -> str:
    lines = ["# Latest failure-bundle run", ""]
    run = idx["runs"][0] if idx["runs"] else None
    if run is None:
        lines.append("_no bundles_")
    else:
        lines += [f"run `{run['run_id']}` — {run['n_bundles']} bundle(s)", ""]
        lines += [f"- `{b['task_id']}` — {b['one_line']}" for b in run["bundles"]]
    return "\n".join(lines) + "\n"


def write_index(out_dir) -> Path:
    """Write <out_dir>/index.json and <out_dir>/LATEST.md; returns the index.json path."""
    out_dir = Path(out_dir)
    idx = build_index(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    p = out_dir / "index.json"
    p.write_text(json.dumps(idx, sort_keys=True, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (out_dir / "LATEST.md").write_text(_latest_md(idx), encoding="utf-8")
    return p


def main(argv=None) -> int:
    """python -m eval.bundles list [--dir DIR] [--run RUN_ID] | show RUN_ID TASK | index [--dir DIR]
    (show's TASK is the full task_id, a bundle directory name, or a unique prefix of one)"""
    ap = argparse.ArgumentParser(prog="eval.bundles", description="read failure bundles: list, show, index")
    sub = ap.add_subparsers(dest="cmd", required=True)
    lp = sub.add_parser("list", help="one line per bundle (newest run unless --run)")
    lp.add_argument("--dir", default=str(DEFAULT_DIR), metavar="DIR")
    lp.add_argument("--run", default=None, metavar="RUN_ID")
    sp = sub.add_parser("show", help="print one bundle's JSON")
    sp.add_argument("run_id")
    sp.add_argument("task_id", help="full task_id, bundle directory name, or a unique prefix of one")
    sp.add_argument("--dir", default=str(DEFAULT_DIR), metavar="DIR")
    ip = sub.add_parser("index", help="write index.json + LATEST.md")
    ip.add_argument("--dir", default=str(DEFAULT_DIR), metavar="DIR")
    args = ap.parse_args(argv)
    out_dir = Path(args.dir)

    if args.cmd == "index":
        p = write_index(out_dir)
        print(f"[bundles] wrote {p} and {out_dir / 'LATEST.md'}")
        return 0
    if args.cmd == "list":
        runs = build_index(out_dir)["runs"]
        if args.run:
            runs = [r for r in runs if r["run_id"] == args.run]
            if not runs:
                print(f"[bundles] no run {args.run!r} under {out_dir}", file=sys.stderr)
                return 1
        if not runs:
            print(f"[bundles] no bundles under {out_dir}")
            return 0
        for b in runs[0]["bundles"]:
            print(f"{b['task_id']}  {b['one_line']}")
        return 0
    p = bundle_path(out_dir, args.run_id, args.task_id)
    if not p.is_file():  # not a full task_id: try it as a directory name or a unique prefix of one
        run_dir = out_dir / safe_id(args.run_id)
        dirs = sorted(d for d in run_dir.iterdir() if (d / "bundle.json").is_file()) if run_dir.is_dir() else []
        hits = [d for d in dirs if d.name == args.task_id] or [d for d in dirs if d.name.startswith(args.task_id)]
        if len(hits) != 1:
            why = "ambiguous prefix: " + ", ".join(d.name for d in hits) if hits else f"no bundle at {p}"
            print(f"[bundles] {why}", file=sys.stderr)
            return 1
        p = hits[0] / "bundle.json"
    sys.stdout.write(p.read_text(encoding="utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
