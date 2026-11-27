"""Second visit on dev3: replay each saved verified script. No model calls.

Visit 1 numbers are read from the earlier Opus script run (eval/results/dev3_script_opus.jsonl,
with the MEDIUMINT rerun overlaid). This file only measures visit 2.

A script is keyed to the task text, not the site. Coming back to the same site with a different
task does not replay the other task's script. That case is visit 1 of the other task.
"""
from __future__ import annotations

import json
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from atlas import store  # noqa: E402
from atlas.scriptgen import execute, grounding  # noqa: E402

FIRST = ROOT / "eval" / "results" / "dev3_script_opus.jsonl"
RERUN = ROOT / "eval" / "results" / "dev3_script_opus_rerun.jsonl"
OUT = ROOT / "eval" / "results" / "dev3_replay_visit.jsonl"


def _rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def first_visits() -> dict[str, dict]:
    """Latest write per task. The rerun file replaces the original row for tasks it contains."""
    by = {}
    for row in _rows(FIRST) + _rows(RERUN):
        if row.get("arm") == "script":
            by[row["task_id"]] = row
    return by


def _median(xs: list[float]):
    return statistics.median(xs) if xs else None


def replay_one(task: dict) -> dict:
    site = task["site"]
    path = store.verified_script(site, task["task"])
    t0 = time.perf_counter()
    if not path or not Path(path).exists():
        return {"task_id": task["id"], "site": site, "kind": task["kind"], "visit": 2,
                "replayed": False, "reason": "no saved script for this task",
                "latency_s": round(time.perf_counter() - t0, 3), "llm_calls": 0, "correct": None}
    res = execute(Path(path), key=site, task=task["task"], site=site)
    why = grounding(res, site)
    run = {"answer": res.get("answer"), "scripts": [path], "last_run": res, "llm_calls": 0}
    from eval.dev3 import grade
    g = grade(task, run)
    return {"task_id": task["id"], "site": site, "kind": task["kind"], "visit": 2, "replayed": True,
            "script": path, "latency_s": res.get("wall_s"), "llm_calls": 0, "usd": 0.0,
            "answer": res.get("answer"), "final_url": res.get("final_url"),
            "grounding": why, "grade": g, "correct": g["pass"],
            "reason": why or g.get("reason"),
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S")}


def main() -> None:
    from eval.dev3 import load_tasks

    want = sys.argv[1:] or None
    tasks = load_tasks(want)
    first = first_visits()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    if not want and OUT.exists():
        OUT.unlink()
    rows = []
    for task in tasks:
        row = replay_one(task)
        prev = first.get(task["id"])
        if prev:
            row["visit1_s"] = prev.get("latency_s")
            row["visit1_calls"] = prev.get("llm_calls")
            row["visit1_correct"] = prev.get("correct")
            row["visit1_usd"] = prev.get("usd")
        rows.append(row)
        with OUT.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        mark = {True: "OK ", False: "BAD", None: " --"}[row["correct"]]
        print(f"  {mark} {task['id']:<36} visit2 {row['latency_s']}s  {str(row.get('answer'))[:48]!r}  "
              f"{(row.get('reason') or '')[:70]}", flush=True)
    print(summarize(rows))


def summarize(rows: list[dict]) -> str:
    played = [r for r in rows if r.get("replayed")]
    ok = [r for r in played if r.get("correct") is True]
    bad = [r for r in played if r.get("correct") is False]
    times = [r["latency_s"] for r in played if isinstance(r.get("latency_s"), (int, float))]
    v1 = [r for r in rows if r.get("visit1_correct") is not None]
    v1_ok = [r for r in v1 if r["visit1_correct"]]
    v1_times = [r["visit1_s"] for r in v1_ok if isinstance(r.get("visit1_s"), (int, float))]
    lines = [
        "",
        f"visit 1 (earlier Opus write, graded then): {len(v1_ok)}/{len(v1)} pass, "
        f"median { _median(v1_times) }s",
        f"visit 2 (replay today, 0 model calls): {len(ok)}/{len(played)} pass, "
        f"median {_median(times)}s, mean {round(statistics.mean(times), 2) if times else None}s",
        f"saved script missing: {sum(1 for r in rows if not r.get('replayed'))}",
        f"replay ran but grade failed: {len(bad)}",
    ]
    by_site: dict[str, list] = {}
    for r in rows:
        by_site.setdefault(r["site"], []).append(r)
    multi = {s: ts for s, ts in by_site.items() if len(ts) >= 2}
    lines.append(f"sites with two plans: {len(multi)}")
    return "\n".join(lines)


if __name__ == "__main__":
    main()
