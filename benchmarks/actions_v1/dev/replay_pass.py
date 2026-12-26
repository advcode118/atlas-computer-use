"""Time one real act_each batch with a previously demonstrated route and no model.

Run from each checkout using the same absolute driver path, panel and closed
SQLite store. The panel is a JSON array of [name, URL, task template, items].
Alternate checkout order per index. Grade the resulting files separately.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

ROOT = Path.cwd()
sys.path[:0] = [str(ROOT), str(ROOT / "atlas")]

from atlas.compass import pageweb  # noqa: E402
from compass import engine  # noqa: E402


def git(*args: str) -> str:
    return subprocess.check_output(["git", *args], text=True).strip()


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("panel", type=Path)
    parser.add_argument("index", type=int)
    parser.add_argument("store", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if not all(Path(m.__file__).resolve().is_relative_to(ROOT) for m in (engine, pageweb)):
        parser.error("imports must come from the checkout being measured")
    if git("status", "--porcelain") or Path(str(args.store) + "-wal").exists():
        parser.error("use a clean checkout and a closed, checkpointed demo database")
    name, url, task, items = json.loads(args.panel.read_bytes())[args.index]
    config = dict(name=name, revision=git("rev-parse", "HEAD"), tree=git("rev-parse", "HEAD^{tree}"), dirty=False,
                  driver=digest(Path(__file__)), panel=digest(args.panel), store=digest(args.store), at_once=3,
                  model=None, learn=False, max_time_s=35, total_s=100, warmup="3 browsers, no site visit")
    attempts = []

    def unavailable(**kw):
        attempts.append(kw["tag"])
        raise RuntimeError("no model available in the replay benchmark")

    with args.output.open("x", encoding="utf-8") as out, tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        db = shutil.copyfile(args.store, Path(tmp) / "routes.sqlite")
        with closing(engine.Compass(db_path=db, complete=unavailable)) as eng:
            browsers = [pageweb.BrowserThread.shared() for _ in range(config["at_once"])]
            try:
                for future in [b.submit(lambda browser: browser.version) for b in browsers]:
                    future.result(timeout=30)
            finally:
                for b in browsers:
                    b.done()
            started = time.perf_counter()
            got = eng.act_each(task, items, url, at_once=config["at_once"], learn=False,
                               max_time_s=config["max_time_s"], total_s=config["total_s"])
            wall = time.perf_counter() - started
            rows = [dict(item=r.metadata["thing"], answer=r.answer, status=r.status, source=r.source,
                         shared=bool(r.metadata.get("shared_page")), error=r.metadata.get("trace", {}).get("shared_page_error"),
                         evidence=r.to_dict()["evidence"]) for r in got]
            json.dump(dict(**config, wall=wall, attempts=attempts, rows=rows), out, indent=2)
            print(name, config["revision"][:8], round(wall, 3), "shared", sum(r["shared"] for r in rows),
                  "unverified", sum(not r.ok for r in got), "model requests declined", len(attempts))


if __name__ == "__main__":
    main()
