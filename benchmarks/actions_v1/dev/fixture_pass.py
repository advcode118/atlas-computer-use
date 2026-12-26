"""Time the actions_v1 local forms in Chromium with scripted model turns ($0).

Run the same driver from each checkout root, even if the older one lacks it:
    python /path/to/fixture_pass.py bench/runs/forms-base
Use branch_check on the two result directories with
    --families d1_fixture_login,d2_fixture_cart,d3_fixture_settings
Calls count simulated turns. This measures browser and replay overhead, not model speed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from itertools import groupby
from pathlib import Path

ROOT = Path.cwd()
sys.path[:0] = [str(ROOT), str(ROOT / "atlas")]

from benchmarks.actions_v1.compare import summary  # noqa: E402
from benchmarks.actions_v1.run import TASKS, Compass, ShopFixture, grade  # noqa: E402
from compass.engine import start  # noqa: E402
from tests.test_compass_actions import Actor, _login_turns  # noqa: E402


def turns(family: str, index: int) -> list[dict]:
    if family == "d1_fixture_login":
        return _login_turns(*(("alice", "orchid-42") if index < 2 else ("bob", "maple-17")))
    if family == "d2_fixture_cart":
        item = ("Steel Bottle", "Steel Bottle", "Rain Jacket", "Head Torch")[index]
        return [{"steps": [("click", ("button", "Add to cart", item), "")],
                 "expect": "Cart total: {answer}", "answer": "$0.00", "params": {"item": item}}]
    if family == "d3_fixture_settings":
        theme = ("Dark", "Dark", "High contrast", "Light")[index]
        message = f"Settings saved. Theme: {theme}, newsletter: on."
        return [{"steps": [("choose", ("combobox", "Theme"), theme),
                           ("check", ("checkbox", "Email me the newsletter"), ""),
                           ("click", ("button", "Save settings"), "")],
                 "expect": message, "answer": message, "params": {"theme": theme}}]
    raise ValueError(f"No offline script for {family}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    output = parser.parse_args().output
    tasks = [t for t in json.loads(TASKS.read_text(encoding="utf-8"))["dev"] if t["start_url"].startswith("{FIXTURE}/")]
    if not tasks or TASKS.resolve().parents[2] != ROOT.resolve():
        parser.error("Run from the root of the Compass checkout to measure")
    output.mkdir(parents=True, exist_ok=False)
    metadata = {
        "revision": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        "panel_sha256": hashlib.sha256(json.dumps(tasks, sort_keys=True).encode()).hexdigest(),
        "model": "scripted", "workers": 1, "max_time_s": 65, "fallback": False,
    }
    (output / "config.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    start()
    rows = []
    with (output / "rows.jsonl").open("x", encoding="utf-8") as log:
        for family, group in groupby(tasks, key=lambda t: t["family"]):
            actor = Actor([])
            with closing(ShopFixture()) as shop, tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td, closing(
                Compass(db_path=Path(td) / "store.sqlite", complete=actor, model="scripted")
            ) as engine:
                for i, task in enumerate(group):
                    actor.turns = turns(family, i)
                    goal, url = (task[k].replace("{FIXTURE}", shop.url) for k in ("task", "start_url"))
                    before = time.monotonic()
                    result = engine.act(goal, url, commit_approved=True, fallback=False, max_time_s=65)
                    elapsed = time.monotonic() - before
                    row = {k: task[k] for k in ("id", "role", "family", "expected")}
                    row.update(arm="compass", model="scripted", s=round(elapsed, 4), calls=result.model_calls, usd=0,
                               steps=len(result.metadata.get("trace", {}).get("steps", [])), source=result.source,
                               status=result.status, answer=result.answer, grade=grade(result.answer, task["expected"], result.status))
                    print(json.dumps(row), file=log, flush=True)
                    rows.append(row)
    print(json.dumps({**summary(rows), "simulated_calls": sum(r["calls"] for r in rows), "steps": sum(r["steps"] for r in rows)}))
    return int(any(r["grade"] != "correct" for r in rows))


if __name__ == "__main__":
    raise SystemExit(main())
