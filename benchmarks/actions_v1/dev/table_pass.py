"""Time whole act_each batches in Chromium ($0), not the individual concurrent jobs.

Run this same file from each checkout root: python /path/to/table_pass.py bench/runs/table-base
The scripted first turn reads the visible row. Each batch has an empty store.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

ROOT = Path.cwd()
sys.path[:0] = [str(ROOT), str(ROOT / "atlas")]

from benchmarks.actions_v1.compare import summary  # noqa: E402
from benchmarks.actions_v1.fixture import EXTRA_PAGES, ShopFixture  # noqa: E402
from compass.engine import Compass, start  # noqa: E402
from tests.test_compass_actions import Actor  # noqa: E402


def scripted(**kw):
    if kw.get("tag") == "act_route":
        return Actor([])(**kw)
    msg = kw["messages"][-1]["content"]
    district = re.search(r"the rate for (Area \d+)", msg, re.I)
    row = re.search(re.escape(district[1]) + r"\s+(\$\d+)\s+East", msg) if district else None
    if not row:
        raise ValueError("no matching row in the observation")
    turn = dict(answer=row[1], evidence=row[0], params={"district": district[1]}, done=True)
    return {**Actor([{"read": turn} if kw.get("tag") == "act_read" else turn])(**kw), "usd": 0}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    output = parser.parse_args().output
    config = {"revision": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
              "dirty": bool(subprocess.check_output(["git", "status", "--porcelain"])),
              "driver_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
              "model": "scripted", "at_once": 3, "unit": "batch", "warmup": "discarded one-item visit"}
    output.mkdir(parents=True, exist_ok=False)
    (output / "config.json").write_text(json.dumps(config, indent=2), encoding="utf-8")
    rates = {f"Area {i}": f"${i + 7}" for i in range(1, 31)}
    body = "<table><tr><th>District</th><th>Rate</th><th>Zone</th></tr>" + "".join(
        f"<tr><td>{name}</td><td>{value}</td><td>East</td></tr>" for name, value in rates.items()) + "</table>"
    EXTRA_PAGES["/plain"] = "Regional freight", body
    EXTRA_PAGES["/scripted"] = "Regional freight", body + "<script>document.querySelector('table').classList.add('ready')</script>"
    start()
    rows = []
    with closing(ShopFixture()) as shop, (output / "rows.jsonl").open("x", encoding="utf-8") as log:
        # start() is asynchronous. Don't charge the entire browser launch to the first size.
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td, closing(
            Compass(db_path=Path(td) / "warm.sqlite", complete=scripted, model="scripted")
        ) as warm:
            if not warm.act("What is the rate for Area 1?", shop.url + "/plain", fallback=False).ok:
                raise RuntimeError("warm-up failed")
        for family in ("plain", "scripted"):
            for n in (1, 12, 30):
                names = list(rates)[:n]
                with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td, closing(
                    Compass(db_path=Path(td) / "store.sqlite", complete=scripted, model="scripted")
                ) as engine:
                    t = time.monotonic()
                    got = engine.act_each("What is the rate for {district}?", names, shop.url + "/" + family, at_once=3)
                    elapsed = time.monotonic() - t
                misses = [{"name": name, "status": r.status, "source": r.source, "answer": r.answer, "reason": r.reason}
                          for r, name in zip(got, names, strict=True)
                          if not (r.ok and r.evidence and r.metadata["thing"] == name and r.answer == rates[name])]
                row = dict(id=f"{family}-{n}", n=n, correct=n - len(misses), misses=misses, grade="wrong" if misses else "correct",
                           calls=sum(r.model_calls for r in got), shared=sum(bool(r.metadata.get("shared_page")) for r in got),
                           shared_errors=[e for r in got if (e := r.metadata.get("trace", {}).get("shared_page_error"))],
                           usd=0, s=round(elapsed, 4))
                print(json.dumps(row), file=log, flush=True)
                rows.append(row)
    print(json.dumps({**summary(rows), "simulated_calls": sum(r["calls"] for r in rows)}))
    return int(any(r["grade"] != "correct" for r in rows))


if __name__ == "__main__":
    raise SystemExit(main())
