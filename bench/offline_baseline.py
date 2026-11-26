"""Run the checked-in saved-page benchmark under a Linux network guard."""

from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

FIXTURES = Path("tests/fixtures/replay")
CASES = ("wiki-search", "packing")
SYSCALLS = "socket,connect,sendto,sendmsg,sendmmsg,io_uring_setup"


def _run_no_network(command: list[str]) -> str:
    strace = shutil.which("strace")
    if strace is None:
        raise RuntimeError("strace is required to block and audit network calls")
    with tempfile.TemporaryDirectory() as scratch:
        trace = Path(scratch) / "network.trace"
        result = subprocess.run(
            [
                strace, "-ff", "-qq", "-o", str(trace),
                "-e", "signal=none", "-e", f"trace={SYSCALLS}",
                "-e", f"inject={SYSCALLS}:error=EPERM", *command,
            ],
            env={"PATH": os.environ.get("PATH", os.defpath)},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            text=True,
        )
        result.check_returncode()
        traces = list(trace.parent.glob(f"{trace.name}.*"))
        if not traces:
            raise RuntimeError("strace did not produce a network audit")
        for process_trace in traces:
            for call in process_trace.read_text(encoding="utf-8").splitlines():
                if call.endswith("(INJECTED)") and call.startswith(("socket(AF_UNIX,", "io_uring_setup(")):
                    continue
                raise RuntimeError(f"offline replay attempted a network syscall: {call}")
    return result.stdout


def _worker() -> None:
    started = time.perf_counter()
    from bench.offline_replay import replay_manifest

    tasks = []
    for case in CASES:
        path = FIXTURES / f"{case}.json"
        task_id = json.loads(path.read_text(encoding="utf-8"))["task_id"]
        run = replay_manifest(path)
        if run.model_calls or run.input_tokens or run.output_tokens or run.usd:
            raise RuntimeError(f"offline replay reported model usage for {task_id}")
        tasks.append({
            "task_id": task_id,
            "success": run.success,
            "verdict": run.verdict,
            "model_calls": run.model_calls,
            "wall_ms": round(run.wall_ms, 3),
        })
    wall_ms = (time.perf_counter() - started) * 1000
    times = sorted(task["wall_ms"] for task in tasks)
    summary = {
        "passed": sum(task["success"] for task in tasks),
        "total": len(tasks),
        "model_calls_per_task": sum(task["model_calls"] for task in tasks) / len(tasks),
        "wall_ms": round(wall_ms, 3),
        "mean_task_ms": round(statistics.mean(times), 3),
        "p90_task_ms": times[math.ceil(0.9 * len(times)) - 1],
    }
    print(json.dumps({"tasks": tasks, "summary": summary}))


def _compare(current: dict, baseline: dict) -> dict:
    if (
        baseline["schema_version"] != current["schema_version"]
        or [row["task_id"] for row in baseline["tasks"]]
        != [row["task_id"] for row in current["tasks"]]
    ):
        raise RuntimeError("baseline has a different schema or task cohort")
    return {
        "baseline_commit": baseline["source_commit"],
        "summary_delta": {
            key: round(value - baseline["summary"][key], 3)
            for key, value in current["summary"].items()
        },
        "changed_task_outcomes": [
            {
                "task_id": after["task_id"],
                "before": {"success": before["success"], "verdict": before["verdict"]},
                "after": {"success": after["success"], "verdict": after["verdict"]},
            }
            for before, after in zip(baseline["tasks"], current["tasks"])
            if (before["success"], before["verdict"]) != (after["success"], after["verdict"])
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compare", type=Path, help="add deltas against a saved JSON result")
    args = parser.parse_args(argv)
    try:
        if not FIXTURES.is_dir():
            raise RuntimeError("run from the Atlas repository root")
        if shutil.which("node") is None:
            raise RuntimeError("node is required to replay the saved pages")
        commit = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
        replay = json.loads(_run_no_network([
            sys.executable, "-c",
            'import runpy, sys; runpy.run_path(sys.argv[1])["_worker"]()',
            str(Path(__file__).resolve()),
        ]))
        report = {
            "schema_version": 1,
            "source_commit": commit,
            "network_guard": "strace-deny-and-audit",
            "outbound_model_calls": 0,
            **replay,
        }
        if args.compare is not None:
            report["comparison"] = _compare(report, json.loads(args.compare.read_text(encoding="utf-8")))
    except (OSError, RuntimeError, subprocess.CalledProcessError, ValueError, KeyError) as exc:
        parser.exit(2, f"{exc}\n")
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
