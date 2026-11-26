"""spider arm of the Atlas vs spider benchmark (see README.md). Run inside a nobelsu/spider checkout's venv:

    cd <spider checkout> && uv run python <this file> [--repeats 3]

No model and no API key: the flows under flows/ were written by hand (spider's "a person records the action once"),
`flowmap map --no-llm` turns them into cards, and each task is one action call with hand-picked arguments.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent


def norm(s) -> str:
    return " ".join(str(s).lower().replace("’", "'").split())


def pick(data, how: str):
    if not data:
        return None
    if how == "count":
        return len(data)
    return data[0].get(how.split(":", 1)[1])


async def run(args) -> list[dict]:
    from spider.mappers.flowmap.cli import _runtime

    rows = []
    work = Path(args.work)
    work.mkdir(parents=True, exist_ok=True)
    db = work / "spider.db"
    env = {k: v for k, v in os.environ.items() if not k.startswith("ANTHROPIC_")}
    for domain in ("bookshop.test", "books.toscrape.com"):
        t0 = time.perf_counter()
        p = subprocess.run([sys.executable, "-m", "spider.mappers.flowmap", "map", domain, "--no-llm", "--pause", "0.5",
                            "--db", str(db), "--flows", str(HERE / "flows"), "--captures", str(work / "captures")],
                           env=env, capture_output=True, text=True)
        rows.append({"kind": "map", "site": domain, "wall_s": round(time.perf_counter() - t0, 2), "llm_calls": 0,
                     "usd": 0.0, "ok": p.returncode == 0, "actions": p.stdout.count('"status": "SUCCESS"')})
    registry, _, make_executor = _runtime(str(db))
    ex = make_executor()
    tasks = json.loads((HERE / "tasks.json").read_text(encoding="utf-8"))
    for phase, n in (("first", 1), ("repeat", args.repeats)):
        for i in range(n):
            for t in tasks:
                s = t["spider"]
                t0 = time.perf_counter()
                env_ = await ex.run(registry.get(s["domain"]), s["action"], s["args"])
                wall = time.perf_counter() - t0
                d = env_.model_dump(mode="json")
                ans = pick(d.get("data"), s["pick"])
                rows.append({"kind": "task", "phase": phase, "round": i, "task_id": t["id"], "site": s["domain"],
                             "action": s["action"], "args": s["args"], "status": d["status"], "tier": d["meta"]["tier"],
                             "answer": ans, "truth": t["truth"], "correct": norm(t["truth"]) in norm(ans),
                             "llm_calls": 0, "usd": 0.0, "wall_s": round(wall, 3), "rows_returned": len(d.get("data") or []),
                             "first_row": (d.get("data") or [None])[0]})
    return rows


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--work", default="/tmp/atlas-vs-spider")
    rows = asyncio.run(run(ap.parse_args()))
    out = HERE / "results" / "spider.jsonl"
    out.parent.mkdir(exist_ok=True)
    out.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    for r in rows:
        print(json.dumps(r, ensure_ascii=False))


if __name__ == "__main__":
    main()
