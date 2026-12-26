"""Compare two saved Compass runs offline. Exit 0: no flags (not a win), 1: review, 2: invalid input."""
from __future__ import annotations

import argparse
import json
import math
from collections import defaultdict
from pathlib import Path

from benchmarks.actions_v1.compare import external, summary
from benchmarks.actions_v1.run import TASKS, grade


def load(folder: Path, tasks: list[dict]) -> dict[str, dict]:
    # Families can interleave across workers, but changing order inside a family changes learned state.
    expected = defaultdict(list)
    for task in tasks:
        expected[task["family"]].append((task["id"], task["role"], task["expected"]))
    rows = {}
    seen = defaultdict(list)
    for line in (folder / "rows.jsonl").read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        key = row["id"]
        if row["arm"] != "compass" or key in rows:
            raise ValueError(f"{folder}: expected unique Compass rows, check {key}")
        if type(row["calls"]) is not int or any(not math.isfinite(row[k]) or row[k] < 0 for k in ("s", "usd", "calls")):
            raise ValueError(f"{folder}: invalid timing or accounting for {key}")
        seen[row["family"]].append((key, row["role"], row["expected"]))
        row["grade"] = grade(row["answer"], row["expected"], row["status"])
        rows[key] = row
    if not rows or seen != expected:
        raise ValueError(f"{folder}: incomplete or mismatched panel; check families, order, roles and keys")
    return rows


def metrics(rows: list[dict]) -> dict:
    stats = summary(rows)
    stats["calls"] = sum(r["calls"] for r in rows)
    stats["usd_per_correct"] = round(sum(r["usd"] for r in rows) / stats["right"], 6) if stats["right"] else None
    return stats


def compare(base: Path, candidate: Path, tasks: list[dict], *, aggregate: bool = False) -> dict:
    a, b = load(base, tasks), load(candidate, tasks)
    excluded = [k for k in a if external(a[k]) or external(b[k])]
    keys = sorted(a.keys() - set(excluded))
    if not keys:
        raise ValueError("no comparable pairs after external exclusions")
    gains = [k for k in keys if a[k]["grade"] != "correct" and b[k]["grade"] == "correct"]
    losses = [k for k in keys if a[k]["grade"] == "correct" and b[k]["grade"] != "correct"]
    # An outage on the other arm must not hide a new wrong answer.
    wrong = [k for k in a if a[k]["grade"] != "wrong" and b[k]["grade"] == "wrong"]
    changes = {
        "excluded": excluded,
        "gains": gains,
        "losses": losses,
        "new_wrong": wrong,
        "families_with_gains": sorted({a[k]["family"] for k in gains}),
        "families_with_losses": sorted({a[k]["family"] for k in losses}),
    }
    runs = {"base": a, "candidate": b}
    result = {
        "development_only": True,
        "pairs": len(keys),
        **{name: len(ids) if aggregate else ids for name, ids in changes.items()},
        "zero_call_runs": [name for name, rows in runs.items() if not any(r["calls"] for r in rows.values())],
        "recorded_usd_including_exclusions": {
            name: round(sum(r["usd"] for r in rows.values()), 6) for name, rows in runs.items()
        },
    }
    groups = defaultdict(list)
    for k in keys:
        role = a[k]["role"]
        groups[{"learn": "first_visit", "related": "related"}.get(role, "repeats")].append(k)
    for name, ids in {"all": keys, **groups}.items():
        result[name] = {"base": metrics([a[k] for k in ids]), "candidate": metrics([b[k] for k in ids])}
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--retired", type=Path, help="Already retired tasks_vN.json instead of the dev panel")
    parser.add_argument("--families", help="Exact comma-separated family names selected before both runs")
    parser.add_argument("--aggregate", action="store_true", help="Show counts instead of task and family IDs")
    args = parser.parse_args()
    try:
        panel = json.loads((args.retired or TASKS).read_text(encoding="utf-8"))
        tasks = panel["blind" if args.retired else "dev"]
        if args.families:
            names = set(args.families.split(","))
            if names - {t["family"] for t in tasks}:
                raise ValueError("unknown family in --families")
            tasks = [t for t in tasks if t["family"] in names]
        result = compare(args.base, args.candidate, tasks, aggregate=args.aggregate)
    except (KeyError, OSError, TypeError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2))
    return int(any(result[k] for k in ("new_wrong", "losses", "excluded", "zero_call_runs")))


if __name__ == "__main__":
    raise SystemExit(main())
