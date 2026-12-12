"""Run Compass, Playwright MCP and Browser Use on v11 in one process: cold, exact repeat, reworded, sibling.

python run.py --out DIR [--dry-run] [--resume]

Within a tier every family is asked to the three arms one after the other, and which arm goes first rotates. Nothing runs
in parallel. A tier starts only when the money left covers it with a margin, so no tier is cut off half way.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

os.environ["ATLAS_COMPASS_ENGINE"] = "pilot"
os.environ["ANONYMIZED_TELEMETRY"] = "false"  # Browser Use would otherwise send the visited addresses to its maker

import arms  # noqa: E402
import suite as locked  # noqa: E402

v10 = arms.v10
compass_eval = arms.load_module("hv11_compass_eval", arms.HERE.parent / "compass" / "run_compass_eval.py")
MODEL, WALL_S, CAP_USD, MARGIN = "gpt-6.1-sol", 300.0, 15.0, 1.25
ARMS = ("compass", "playwright_mcp", "browser_use")


def engine_is_frozen(repo: Path) -> None:
    changed = subprocess.run(["git", "diff", "--name-only", "v11-freeze", "--", "atlas/atlas", "bench"], cwd=repo, capture_output=True, text=True, check=True)
    dirty = subprocess.run(["git", "status", "--porcelain", "-uno"], cwd=repo, capture_output=True, text=True, check=True)
    if changed.stdout.strip() or dirty.stdout.strip():
        raise SystemExit(f"engine or tree changed since v11-freeze:\n{changed.stdout}{dirty.stdout}")


def row_of(arm: str, task: dict, tier: str, out: dict, grade: dict, wall_s: float, startup_s: float, usd: float, calls: int, error: str) -> dict[str, Any]:
    return {"arm": arm, "task_id": task["id"], "kind": task["tier"], "pass": tier, "status": out.get("status"),
            "passed": bool(grade["passed"]), "answer_correct": bool(grade.get("answer_correct")),
            "provenance_ok": bool(grade.get("provenance_ok")), "wrong": bool(grade.get("false_accept")),
            "wall_s": round(wall_s, 3), "startup_s": round(startup_s, 3), "usd": round(usd, 6), "llm_calls": calls, "error": error,
            "grader_reasons": grade.get("reasons") or [], "field_results": grade.get("field_results") or {},
            "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "run_output": out}


def ask_compass(task: dict, tier: str, grade: Any, triage: Any, dry: bool) -> tuple[dict, dict]:
    result, out, verdict, wall_s, error = compass_eval.execute_task(
        task, triage, grade, compass_model=f"openai:{MODEL}", leaf_model=MODEL, dry_run=dry, max_wall_s=WALL_S, hard_max_wall_s=WALL_S)
    numbers = compass_eval.result_metrics(result) if result is not None else {}
    row = row_of("compass", task, tier, out, verdict, wall_s, 0.0, float(numbers.get("usd") or 0), int(numbers.get("model_calls") or 0),
                 f"{type(error).__name__}: {error}" if error else "")
    return row, {}


def ask_rival(arm: str, task: dict, tier: str, grade: Any, spend: Any, client: Any, key: str, dry: bool) -> tuple[dict, dict]:
    trace, error = arms.new_trace(), ""
    before, calls = spend.spent_usd, len(spend.data["calls"])
    began = time.perf_counter()

    async def limited() -> str:
        job = (arms.playwright_mcp(task, client, spend, trace, WALL_S) if arm == "playwright_mcp"
               else arms.browser_use(task, key, MODEL, spend, trace, WALL_S))
        return await asyncio.wait_for(job, timeout=WALL_S)

    if dry:
        reply = json.dumps({k: None if c["type"] == "is_null" else c.get("value") for k, c in task["checks"].items()})
    else:
        try:
            reply = asyncio.run(limited())
        except v10.BudgetStop:
            raise
        except TimeoutError:
            reply = f"TIMEOUT after {WALL_S}s"
        except Exception as exc:  # noqa: BLE001 - a crash is a failed row, the run goes on
            error = f"{type(exc).__name__}: {exc}"
            reply = f"TASK_FAILED: {error}"
    wall_s = min(time.perf_counter() - began, WALL_S) if reply.startswith("TIMEOUT") else time.perf_counter() - began
    out = arms.run_output(task, reply, trace)
    out["reply"] = reply
    row = row_of(arm, task, tier, out, grade(task, out), wall_s, trace["startup_s"], spend.spent_usd - before, len(spend.data["calls"]) - calls, error)
    return row, arms.saved_trace(trace)


def ledger_usd(path: Path) -> float:
    if not path.exists():
        return 0.0
    return sum(float(c.get("usd") or 0) for c in json.loads(path.read_text(encoding="utf-8")).get("calls") or [])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--resume", action="store_true", help="only after a provider outage or a crash of the runner")
    args = ap.parse_args()
    out = Path(args.out).resolve()
    (out / "traces").mkdir(parents=True, exist_ok=True)
    rows_file = out / "rows.jsonl"
    if rows_file.exists() and not args.resume:
        raise SystemExit(f"{rows_file} exists")
    families, grade = locked.load()
    repo = compass_eval.REPO_ROOT
    if not args.dry_run:
        engine_is_frozen(Path(repo))
    done = {(r["arm"], r["task_id"], r["pass"]): r for r in map(json.loads, rows_file.read_bytes().splitlines())} if rows_file.exists() else {}
    ledgers = {"compass": out / "ledger-compass.json", "rivals": out / "ledger-rivals.json"}
    key = "" if args.dry_run else v10._load_openai_key()
    if key:
        os.environ.setdefault("OPENAI_API_KEY", key)
    spend = v10.SpendTracker(ledgers["rivals"], CAP_USD)
    client = None if args.dry_run else v10.OpenAIClient(api_key=key, model=MODEL, effort="medium")
    work = out / "cwd"
    work.mkdir(exist_ok=True)
    os.chdir(work)  # Playwright MCP writes its snapshot files here
    start_note = {
        "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "pid": os.getpid(), "dry_run": args.dry_run,
        "commit": subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip(),
        "suite_sha256": locked.sha(locked.SUITE), "model": MODEL, "resumed_rows": len(done)}
    with (out / "run.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(start_note) + "\n")

    def spent() -> float:
        return ledger_usd(ledgers["compass"]) + ledger_usd(ledgers["rivals"])

    paths = compass_eval.make_run_paths(out / "compass-store")
    with compass_eval.isolated_atlas_environment(paths, ledger=ledgers["compass"], cap_usd=CAP_USD,
                                                 include_runtime=not args.dry_run):
        if not args.dry_run and not args.resume:
            compass_eval.seed_isolated_store(repo, compass_eval.BASELINE_COMMIT)
        triage = compass_eval.fake_triage if args.dry_run else compass_eval.import_real_triage()
        tiers, skipped, dearest = list(locked.TIERS), [], 0.0
        while tiers:
            tier, start = tiers.pop(0), spent()
            # The sibling tier is the real test. If the money left covers one more tier and not two, the reworded one is skipped.
            if tier == "reworded" and start + 2 * MARGIN * dearest > CAP_USD:
                skipped.append(tier)
                continue
            if dearest and start + MARGIN * dearest > CAP_USD:
                skipped.append(tier)
                continue
            for i, family in enumerate(families):
                task = locked.task(family, tier)
                turn = i + locked.TIERS.index(tier)
                for arm in [ARMS[(turn + k) % 3] for k in range(3)]:
                    if (arm, task["id"], tier) in done:
                        continue
                    if not args.dry_run and spent() > CAP_USD - 0.30:
                        raise SystemExit("hard cap reached")
                    if arm == "compass":
                        row, trace = ask_compass(task, tier, grade, triage, args.dry_run)
                    else:
                        row, trace = ask_rival(arm, task, tier, grade, spend, client, key, args.dry_run)
                    with rows_file.open("a", encoding="utf-8") as f:
                        f.write(json.dumps(compass_eval.json_safe(row), ensure_ascii=False) + "\n")
                    if trace:
                        (out / "traces" / f"{tier}-{task['id']}-{arm}.json").write_text(json.dumps(trace, ensure_ascii=False), encoding="utf-8")
                    word = "pass" if row["passed"] else "WRONG" if row["wrong"] else row["status"]
                    print(f"{tier} {task['id']} {arm}: {word} {row['wall_s']:.1f}s ${row['usd']:.4f} total ${spent():.2f}", flush=True)
            cost = spent() - start
            dearest = max(dearest, cost)
            with (out / "spend.log").open("a", encoding="utf-8") as f:
                f.write(f"{datetime.now(timezone.utc).isoformat(timespec='seconds')} {tier} done: ${cost:.4f}, total ${spent():.4f}\n")
        print("finished; skipped tiers:", skipped, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
