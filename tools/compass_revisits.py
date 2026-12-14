"""Opt-in public diagnostic. No models, sealed inputs, saved answers or release verdicts.

Run ``python tools/compass_revisits.py visit DAY.json`` on distinct UTC days,
then ``python tools/compass_revisits.py report DAY1.json DAY2.json``. The
reference values below are for grading only, never supplied to the reader.
Only correct answers succeed. Wrong answers and abstentions both fail the task.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from atlas.compass import table_evidence
from atlas.compass.layout_store import LayoutStore
from atlas.compass.memory_store import MemoryStore
from atlas.compass.private_traces import PrivateTraces
from atlas.compass.verified_mcp import VerifiedTools
from atlas.compass.volatility import volatility

DOCS = "https://docs.python.org/3/library/http.html"
TABLE = "https://www.w3schools.com/html/html_tables.asp"
FEED = "https://news.ycombinator.com/"
CASES = {
    "http-200": (DOCS, "Code", "200", "Enum Name", "OK"),
    "http-404": (DOCS, "Code", "404", "Enum Name", "NOT_FOUND"),
    "company-1": (TABLE, "Company", "Alfreds Futterkiste", "Country", "Germany"),
    "company-2": (TABLE, "Company", "Ernst Handel", "Country", "Austria"),
    # Never pin changing titles as truth. A feed completion requires live grading.
    "news-1": (FEED, "Rank", "1", "Title", None),
    "news-2": (FEED, "Rank", "2", "Title", None),
}
SAMPLE = hashlib.sha256(json.dumps(CASES, sort_keys=True).encode()).hexdigest()


def visit() -> dict:
    if not table_evidence.RENDERED_PROOF_APPROVED:
        raise RuntimeError("Verifier disabled; use the original pinned build for matched public diagnostics.")
    day = datetime.now(timezone.utc).date()
    owner = "a" * 64
    tools = VerifiedTools(LayoutStore(":memory:", owner), PrivateTraces(owner, local=MemoryStore(":memory:")),
                          urls=frozenset(row[0] for row in CASES.values()), replay=True)
    rows = {}
    try:
        for case_id, (url, key, value, field, truth) in CASES.items():
            goal = f"On {url}, what is the {field} for {key} = {value}?"
            started = time.monotonic()
            result = tools.run_task(goal)
            status = result["status"]
            if status == "unsure":
                outcome = "abstained"
            elif status != "answer" or truth is None:
                raise ValueError(f"{case_id}: unexpected completion needs independent live grading")
            else:
                outcome = "correct" if result["answer"] == truth else "wrong"
            rows[case_id] = {"outcome": outcome, "seconds": round(time.monotonic() - started, 6)}
    finally:
        tools.close()
    if datetime.now(timezone.utc).date() != day:
        raise ValueError("visit crossed midnight; repeat on a single UTC day")
    return {"day": day.isoformat(), "sample": SAMPLE, "rows": rows}


def _score(group: Counter) -> dict:
    total = group.total()
    failed = group["wrong"] + group["abstained"]
    return {
        "total": total, "correct": group["correct"], "failed": failed,
        "success_rate": group["correct"] / total if total else None,
        "failure_rate": failed / total if total else None,
        "wrong": group["wrong"], "abstained": group["abstained"],
        "wrong_rate": group["wrong"] / total if total else None,
        "abstain_rate": group["abstained"] / total if total else None,
    }


def summarize(visits: list[dict]) -> dict:
    counts = {level: Counter() for level in ("low", "medium", "high")}
    days = set()
    for run in visits:
        day = datetime.strptime(run["day"], "%Y-%m-%d").date()
        if day in days or run["sample"] != SAMPLE or run["rows"].keys() != CASES.keys():
            raise ValueError("require distinct UTC days and the identical complete public sample")
        days.add(day)
        for case_id, row in run["rows"].items():
            outcome = row["outcome"]
            if outcome not in {"correct", "wrong", "abstained"}:
                raise ValueError("incomplete grading")
            counts[volatility(CASES[case_id][0])][outcome] += 1
    return {"overall": _score(sum(counts.values(), Counter())),
            "days": sorted(d.isoformat() for d in days), "separate_days": len(days) >= 2,
            "by_class": {level: _score(group) for level, group in counts.items()}, "release_evidence": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("visit").add_argument("output", type=Path)
    commands.add_parser("report").add_argument("inputs", nargs="+", type=Path)
    args = parser.parse_args()
    if args.command == "visit":
        if args.output.exists():
            parser.error("choose a new output for this day")
        runs = [visit()]
        with args.output.open("x", encoding="utf-8") as stream:
            json.dump(runs[0], stream, indent=2)
    else:
        runs = [json.loads(path.read_text(encoding="utf-8")) for path in args.inputs]
    print(json.dumps(summarize(runs), indent=2))


if __name__ == "__main__":
    main()
