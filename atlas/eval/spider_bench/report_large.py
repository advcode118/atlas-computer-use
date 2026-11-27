"""Summary tables for the 60-task run: python report_large.py [results_dir] > results_large/summary.md"""
import json
import statistics as st
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
RES = (Path(sys.argv[1]) if len(sys.argv) > 1 and Path(sys.argv[1]).is_absolute()
       else HERE / (sys.argv[1] if len(sys.argv) > 1 else "results_large"))
HEAD = "| | correct | mean s | median s | p90 s | calls/task | $/task | $ total |\n|---|---|---|---|---|---|---|---|"


def load(name):
    return [json.loads(x) for x in (RES / name).read_text(encoding="utf-8").splitlines() if x.strip()]


def line(label, rows):
    w = sorted(r["wall_s"] for r in rows)
    p90 = w[min(len(w) - 1, int(0.9 * len(w)))]
    return (f"| {label} | {sum(r['correct'] for r in rows)}/{len(rows)} | {st.mean(w):.1f} | {st.median(w):.1f} "
            f"| {p90:.1f} | {st.mean(r['llm_calls'] for r in rows):.1f} | {st.mean(r['usd'] for r in rows):.3f} "
            f"| {sum(r['usd'] for r in rows):.2f} |")


def needs_confirmation(rows):
    """Tasks where spider asked for a write map or returned NEEDS_CONFIRMATION in any recorded pass."""
    return {r["task_id"] for r in rows for t in r["trace"]
            if t["status"] in ("blocked", "NEEDS_CONFIRMATION") or (t["tool"] == "request_map" and t["args"].get("write"))}


def cell(rows, blocked=()):
    scored = [r for r in rows if r["task_id"] not in blocked]
    if rows and not scored:
        return "blocked | - | -"
    rows = scored
    secs = " / ".join(f"{r['wall_s']:.0f}" for r in rows)
    return f"{sum(r['correct'] for r in rows)}/{len(rows)} | {secs} | {sum(r['usd'] for r in rows):.3f}"


def main():
    a = load("atlas.jsonl")
    spider_dir = RES if (RES / "spider.jsonl").exists() else HERE / "results_large"
    s = [json.loads(x) for x in (spider_dir / "spider.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    rerun = ([json.loads(x) for x in (spider_dir / "spider_rerun.jsonl").read_text(encoding="utf-8").splitlines()
              if x.strip()] if (spider_dir / "spider_rerun.jsonl").exists() else [])
    all_acts = {r["task_id"] for r in a if r["kind"] == "action"}
    acts = {r["task_id"] for r in a if r["kind"] == "action" and r.get("blocked")}
    blocked = needs_confirmation(s + rerun) | all_acts
    a, raw = [r for r in a if r["task_id"] not in acts], a
    a2, s2 = ([r for r in rows if r["task_id"] not in blocked] for rows in (a, s))
    print(f"## Like for like: the {len(s2)} tasks spider can do without a person confirming\n\n" + HEAD)
    print(line("Atlas", a2))
    print(line("spider", s2))
    print(f"\nBlocked for spider, not scored in like-for-like: {len(all_acts)} action tasks "
          f"(Atlas scored {len(all_acts) - len(acts)}/{len(all_acts)} with human confirmation), plus "
          f"{len(blocked - all_acts)} form tasks for spider only, whose action spider marked as needing confirmation: "
          + ", ".join(sorted({r["shape"] for r in s if r["task_id"] in blocked - all_acts})) + ".")
    print(f"\n## Atlas on its {len(a)} unblocked tasks\n\n" + HEAD)
    print(line("Atlas", a))
    print("\n## By kind (unblocked tasks only)\n\n" + HEAD)
    for k in ("read", "form"):
        print(line(f"Atlas, {k}", [r for r in a if r["kind"] == k]))
        print(line(f"spider, {k}", [r for r in s2 if r["kind"] == k]))
    atlas_actions = [r for r in a if r["kind"] == "action"]
    if atlas_actions:
        print(line("Atlas, action", atlas_actions))
    else:
        print("| Atlas, action | blocked | - | - | - | - | - | - |")
    print("| spider, action | blocked | - | - | - | - | - | - |")
    print("\n## By task shape (3 values each; seconds are per task)\n")
    print("| shape | kind | site | Atlas | Atlas s | Atlas $ | spider | spider s | spider $ |")
    print("|---|---|---|---|---|---|---|---|---|")
    for sh in dict.fromkeys(r["shape"] for r in raw):
        x, y = [r for r in raw if r["shape"] == sh], [r for r in s if r["shape"] == sh]
        print(f"| {sh} | {x[0]['kind']} | {x[0]['site']} | {cell(x, acts)} | {cell(y, blocked)} |")


if __name__ == "__main__":
    main()
