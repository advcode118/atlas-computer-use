"""Opt-in public diagnostic. No sealed inputs, saved answers or release verdicts.

Run ``python tools/compass_revisits.py visit DAY.json`` on distinct UTC days,
then ``python tools/compass_revisits.py report DAY1.json DAY2.json``. The
reference values below are for grading only, never supplied to the reader.
Only correct answers succeed. Wrong answers and abstentions both fail the task.
The separate ``fallback --live DAY.json`` mode uses isolated Browser Use with a
local model, never the model-free ``visit`` series or a paid provider.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import statistics
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from bs4 import BeautifulSoup

from atlas.compass import table_evidence
from atlas.compass.layout_store import LayoutStore
from atlas.compass.memory_store import MemoryStore
from atlas.compass.private_traces import PrivateTraces
from atlas.compass.verified_mcp import VerifiedTools
from atlas.compass.volatility import volatility
from eval import live_agent_bench as pilot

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


def _reference(case, html: bytes) -> str | None:
    """Host-only grading of the exact response, not a second, possibly changed feed."""
    url, key, value, field, truth = case
    soup = BeautifulSoup(html, "lxml")
    matches = []
    if url == FEED:
        for row in soup.select("tr.athing"):
            rank = row.select_one(".rank")
            titles = row.select(".titleline > a")
            if rank and rank.get_text(strip=True) == value + "." and len(titles) == 1:
                matches.append(titles[0].get_text(strip=True))
    else:
        for table in soup.find_all("table"):
            rows = table.find_all("tr")
            if not rows:
                continue
            headers = [cell.get_text(strip=True) for cell in rows[0].find_all("th")]
            if headers.count(key) != 1 or headers.count(field) != 1:
                continue
            for row in rows[1:]:
                cells = [cell.get_text(strip=True) for cell in row.find_all(["td", "th"])]
                if len(cells) == len(headers) and cells[headers.index(key)] == value:
                    matches.append(cells[headers.index(field)])
    if len(matches) == 1 and matches[0] and (truth is None or matches[0] == truth):
        return matches[0]
    return None


def _grade_fallback(case, reply, server):
    stats, result = reply.get("stats", {}), reply.get("result", {})
    if result.get("status") != "claim" or not result.get("value"):
        return "abstained"
    counts = server.counts
    if (not stats.get("fallback") or stats.get("agent_status") != "completed"
            or stats.get("verified") != 0 or stats.get("learning_submitted") != 0
            or counts["documents"] != 1 or not counts["python_actions"] or counts["planner_calls"]
            or server.events != [("get", case[0])] + [("agent", None)] * counts["calls"]
            or result.get("url") != case[0]):
        return "unverified"
    expected = _reference(case, server.lookup_html)
    if not expected:
        return "unverified"
    if result["value"] != expected:
        return "wrong"
    if not result.get("visible") or not any(expected in text for text in server.lookup_observations):
        return "unverified"
    return "correct"


def fallback_visit() -> dict:
    day = datetime.now(timezone.utc).date()
    model = pilot.local_model(False)
    rows = {}
    for case_id, case in CASES.items():
        url, key, value, field, _ = case
        task = f"On {url}, what is the {field} for {key} = {value}?"
        started = time.monotonic()
        with pilot.isolated(url, model, False, 8, 2048) as (proc, server):
            version = pilot.receive(proc, "READY ")
            server.lookup, server.planning, server.events = True, False, []
            server.lookup_observations = []
            print(json.dumps(["lookup", task, "ultrafast", False]), file=proc.stdin, flush=True)
            reply = json.loads(pilot.receive(proc, "ROW "))
            row = {"outcome": _grade_fallback(case, reply, server),
                   "fallback": reply.get("stats", {}).get("fallback", False),
                   "agent_status": reply.get("stats", {}).get("agent_status"),
                   "agent_ms": reply.get("stats", {}).get("ms"),
                   "handoff_ms": reply.get("stats", {}).get("handed_off_ms"),
                   "trace": [kind for kind, _ in server.events], "counts": dict(server.counts)}
            if "error" in reply:
                row["error"] = reply["error"]
            server.lookup_html = None
            server.lookup_observations.clear()
        row["seconds"] = round(time.monotonic() - started, 6)
        rows[case_id] = row
    if datetime.now(timezone.utc).date() != day:
        raise ValueError("visit crossed midnight; repeat on a single UTC day")
    return {"day": day.isoformat(), "sample": SAMPLE, "mode": "fallback", "model": model,
            "browser_use": version, "rows": rows}


def _score(group: Counter) -> dict:
    total = group.total()
    failed = total - group["correct"]
    return {
        "total": total, "correct": group["correct"], "failed": failed,
        "success_rate": group["correct"] / total if total else None,
        "failure_rate": failed / total if total else None,
        "wrong": group["wrong"], "abstained": group["abstained"], "unverified": group["unverified"],
        "wrong_rate": group["wrong"] / total if total else None,
        "abstain_rate": group["abstained"] / total if total else None,
    }


def summarize(visits: list[dict]) -> dict:
    modes = {run.get("mode", "native") for run in visits}
    if modes not in ({"native"}, {"fallback"}):
        raise ValueError("report model-free and fallback visits separately")
    fallback = modes == {"fallback"}
    counts = {level: Counter() for level in ("low", "medium", "high")}
    days = set()
    for run in visits:
        day = datetime.strptime(run["day"], "%Y-%m-%d").date()
        if day in days or run["sample"] != SAMPLE or run["rows"].keys() != CASES.keys():
            raise ValueError("require distinct UTC days and the identical complete public sample")
        days.add(day)
        for case_id, row in run["rows"].items():
            outcome = row["outcome"]
            if outcome not in {"correct", "wrong", "abstained"} and not (fallback and outcome == "unverified"):
                raise ValueError("incomplete grading")
            if fallback and outcome == "correct" and row.get("fallback") is not True:
                raise ValueError("missing browser handoff")
            counts[volatility(CASES[case_id][0])][outcome] += 1
    report = {"overall": _score(sum(counts.values(), Counter())), "mode": "fallback" if fallback else "native",
              "days": sorted(d.isoformat() for d in days), "separate_days": len(days) >= 2,
              "by_class": {level: _score(group) for level, group in counts.items()}, "release_evidence": False}
    if fallback:
        rows = [row for run in visits for row in run["rows"].values()]
        seconds = sorted(row["seconds"] for row in rows)
        report.update(handoffs=sum(row["fallback"] for row in rows), native_hits=0,
                      mean_seconds=statistics.mean(seconds), p90_seconds=seconds[math.ceil(.9 * len(rows)) - 1])
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("visit").add_argument("output", type=Path)
    fallback = commands.add_parser("fallback")
    fallback.add_argument("--live", action="store_true", required=True)
    fallback.add_argument("output", type=Path)
    commands.add_parser("report").add_argument("inputs", nargs="+", type=Path)
    args = parser.parse_args()
    if args.command in {"visit", "fallback"}:
        if args.output.exists():
            parser.error("choose a new output for this day")
        runs = [visit() if args.command == "visit" else fallback_visit()]
        with args.output.open("x", encoding="utf-8") as stream:
            json.dump(runs[0], stream, indent=2)
    else:
        runs = [json.loads(path.read_text(encoding="utf-8")) for path in args.inputs]
    print(json.dumps(summarize(runs), indent=2))


if __name__ == "__main__":
    main()
