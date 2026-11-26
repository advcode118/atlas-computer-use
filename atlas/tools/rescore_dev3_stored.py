"""Re-grade stored dev3 baseline/map rows at the old 8,000-character cap and the current cap."""

import argparse
import json
import sys
from pathlib import Path


def capped(row):
    row = json.loads(json.dumps(row))
    if row.get("final_text"):
        row["final_text"] = row["final_text"][:8000]
    if (row.get("last_run") or {}).get("final_text"):
        row["last_run"]["final_text"] = row["last_run"]["final_text"][:8000]
    return row


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("results", nargs="+", type=Path, help="stored baseline/map JSONL files")
    args = parser.parse_args(argv)

    root = Path(__file__).resolve().parents[2]
    sys.path[:0] = [str(root / "atlas"), str(root)]
    from eval import dev3

    dev3.CU_ROOT = root
    tasks = {task["id"]: task for task in dev3.load_tasks()}
    for path in args.results:
        rows = (json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip())
        count = old = new = full = 0
        flips = []
        for row in rows:
            task = tasks.get(row.get("task_id") or row.get("id"))
            if task is None:
                continue
            old_pass = dev3.grade(task, capped(row))["pass"] is True
            new_pass = dev3.grade(task, row)["pass"] is True
            full += len(dev3.observation(row)["final_text"] or "") >= 8000
            old += old_pass
            new += new_pass
            count += 1
            if old_pass != new_pass:
                flips.append((task["id"], old_pass, new_pass))
        print(f"{path.name}: rows {count} old {old} new {new} text-at-cap {full} flips {flips}")


if __name__ == "__main__":
    main()
