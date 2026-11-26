"""Whose fault is a failed row? Benchmarks count only OUR failures.

external = the site was down (5xx, Cloudflare 52x), unreachable, or answered with a bot challenge, seen by the
run itself (solve_script's out["external"], from the site check or first-contact mapping). When explicitly
requested, a plain GET of the task's start URL can classify a row at summary time. Nothing else is external:
a missing map, a refused answer, a script bug, a wrong page, a prompt rule are all ours. A bare 403 without a
challenge page is ours too (a browser may still get in; see atlas.siteprobe).

python -m eval.fault [--probe-live] <results.jsonl> [...]   prints each failed row's fault and a per-file summary
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from atlas import siteprobe  # noqa: E402


def fault_of(task: dict, r: dict, passed, probe_live: bool = True) -> tuple[str | None, str | None]:
    """(None | "ours" | "external", external reason) for one fresh run."""
    if passed is True:
        return None, None
    ext = r.get("external")
    if not ext and probe_live and task.get("start_url"):
        ext = siteprobe.external_reason(siteprobe.probe(task["start_url"]))
    return ("external", ext) if ext else ("ours", None)


def _start_urls() -> dict[str, str]:
    from eval.shape_eval import tasks_for
    return {t["id"]: t.get("start_url") for ph in "ABC" for t in tasks_for(ph, None)}


def classify_rows(rows: list[dict], probe_live: bool = False) -> list[dict]:
    """Fill fault/external on rows written before 21 Nov, without network access unless probe_live is true."""
    todo = [r for r in rows if r.get("correct") is not True and "fault" not in r]
    if not todo:
        for r in rows:
            r.setdefault("fault", None)
        return rows
    urls = _start_urls() if probe_live else {}
    for r in rows:
        if r.get("correct") is True:
            r.setdefault("fault", None)
        elif "fault" not in r:
            r["fault"], r["external"] = fault_of({"start_url": urls.get(r["task_id"])}, r, False, probe_live=probe_live)
            r["fault_by"] = "probe at summary time" if probe_live else "external evidence saved in the row"
    return rows


def main(paths: list[str], probe_live: bool = False) -> None:
    for p in paths:
        rows = [json.loads(line) for line in Path(p).read_text(encoding="utf-8").splitlines() if line.strip()]
        classify_rows(rows, probe_live=probe_live)
        bad = [r for r in rows if r.get("correct") is not True]
        ext = [r for r in bad if r["fault"] == "external"]
        print(f"{Path(p).name}: {len(rows)} rows, pass {len(rows) - len(bad)}, ours failed {len(bad) - len(ext)}, "
              f"external {len(ext)}; pass excluding external {len(rows) - len(bad)}/{len(rows) - len(ext)}")
        for r in bad:
            print(f"   {r['fault']:<8} {r['phase']} {r['task_id']:<42} {r.get('external') or (r.get('errors') or [''])[-1][:90]}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--probe-live", action="store_true", help="probe start URLs whose rows have no saved external evidence")
    ap.add_argument("paths", nargs="+")
    args = ap.parse_args()
    main(args.paths, probe_live=args.probe_live)
