"""Action-timeout benchmark: the saved model-written shots, run twice through the warm worker, 0 model calls ($0).

  before  ATLAS_ACTION_TIMEOUT_MS=0      Playwright's own default: 30 s for every click / fill / wait
  after   ATLAS_ACTION_TIMEOUT_MS=10000  10 s for actions and waits; navigation (goto, load) keeps 30 s

The scripts are every shot under generated/*/model/ (passing and failing shots alike), re-emitted with the current
runtime helpers (eval/bench_scripts_timeout/). Each round runs both configs per script, the order alternating per
script and round, so site speed drift hits both alike. Reported: exec wall time (atlas.runtime.run_script wall_s,
the harness's `exec` step), and whether answer and error class are the same in both configs.

python -m eval.timeout_bench [--rounds 1] [--sites a,b] [--out eval/results/timeout_bench.jsonl]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from atlas import runtime, wrapper  # noqa: E402
from atlas import scriptgen as sg  # noqa: E402

SCRIPTS = ROOT / "eval" / "bench_scripts_timeout"
CONFIGS = {"before": "0", "after": "10000"}


def prepare(sites: set[str] | None) -> list[Path]:
    sg.OUT = SCRIPTS
    sg.RT = (ROOT / "atlas" / "rt.py").read_text(encoding="utf-8")
    out = []
    for p in sorted((ROOT / "generated").glob("*/model/*.py")):
        site = p.parts[-3]
        if sites and site not in sites:
            continue
        try:
            source = p.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError, ValueError) as e:
            raise ValueError(f"invalid saved model script: SCRIPT_UNREADABLE ({type(e).__name__})") from e
        wrapped = wrapper.split(source)
        if not wrapped.recognised:
            why = wrapped.why or "plain script where a wrapped model-written script was required"
            raise ValueError(f"invalid saved model script wrapper: UNKNOWN_RUNTIME: {why}")
        if wrapped.kind == wrapper.HISTORICAL and not wrapper.enabled():
            raise ValueError("invalid saved model script wrapper: LEGACY_RUNTIME: ATLAS_REWRAP=0 turns rewrapping off")
        task = re.search(r"Task: (.*)", source.splitlines()[0])
        out.append(sg.write_file(site, f"bench {p.stem} {task.group(1) if task else ''}", wrapped.payload, 0))
    return out


def err_class(e: str | None) -> str:
    if not e:
        return ""
    return "timeout" if re.search(r"Timeout \d+ms exceeded|TIMEOUT after", e) else e.split(":")[0]


def stats(xs: list[float]) -> dict:
    xs = sorted(xs)
    return {"n": len(xs), "sum": round(sum(xs), 1), "mean": round(statistics.mean(xs), 2),
            "median": round(statistics.median(xs), 2), "p90": round(xs[int(0.9 * (len(xs) - 1))], 2)} if xs else {}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rounds", type=int, default=1)
    ap.add_argument("--sites", default="")
    ap.add_argument("--out", default=str(ROOT / "eval" / "results" / "timeout_bench.jsonl"))
    a = ap.parse_args()
    scripts = prepare(set(a.sites.split(",")) if a.sites else None)
    os.environ.setdefault("ATLAS_WORKER", "1")
    rows = []
    with open(a.out, "w", encoding="utf-8") as f:
        for r in range(a.rounds):
            for i, s in enumerate(scripts):
                order = list(CONFIGS) if (i + r) % 2 == 0 else list(CONFIGS)[::-1]
                for cfg in order:
                    os.environ["ATLAS_ACTION_TIMEOUT_MS"] = CONFIGS[cfg]
                    t0 = time.perf_counter()
                    res = runtime.run_script(str(s), timeout=90, site=s.parent.parent.name,
                                             require_model_wrapper=True)
                    row = {"round": r, "script": s.parent.parent.name + "/" + s.name, "config": cfg,
                           "wall_s": round(time.perf_counter() - t0, 2), "answer": res.get("answer"),
                           "error": (res.get("error") or "")[:300], "err_class": err_class(res.get("error"))}
                    rows.append(row)
                    f.write(json.dumps(row) + "\n")
                    f.flush()
                    print(f"{r} {cfg:6s} {row['wall_s']:6.2f}s {row['err_class'] or 'ok':10s} {row['script'][:70]}",
                          flush=True)
    report(rows)


def report(rows: list[dict]) -> None:
    by = {(x["round"], x["script"], x["config"]): x for x in rows}
    pairs = [(by[k], by[(k[0], k[1], "after")]) for k in by if k[2] == "before" and (k[0], k[1], "after") in by]
    print("\nconfig  " + json.dumps({c: stats([x["wall_s"] for x in rows if x["config"] == c]) for c in CONFIGS}))
    hit = [p for p in pairs if p[0]["err_class"] == "timeout" or p[1]["err_class"] == "timeout"]
    print("timed-out pairs", len(hit), json.dumps({c: stats([p[j]["wall_s"] for p in hit])
                                                    for j, c in enumerate(CONFIGS)}))
    same_ans = sum(p[0]["answer"] == p[1]["answer"] for p in pairs)
    same_ok = sum((not p[0]["error"]) == (not p[1]["error"]) for p in pairs)
    print(f"same answer {same_ans}/{len(pairs)}; same success/fail {same_ok}/{len(pairs)}")
    for b, af in pairs:
        if b["answer"] != af["answer"] or (not b["error"]) != (not af["error"]):
            print("  DIFF", b["script"], "| before:", b["answer"], b["err_class"], "| after:", af["answer"],
                  af["err_class"], af["error"][:120])


if __name__ == "__main__":
    main()
