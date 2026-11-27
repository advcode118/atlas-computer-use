"""Summary tables for the 60-task run: python report_large.py > results_large/summary.md"""
import json
import statistics as st
from pathlib import Path

RES = Path(__file__).resolve().parent / "results_large"
HEAD = "| | correct | mean s | median s | p90 s | calls/task | $/task | $ total |\n|---|---|---|---|---|---|---|---|"


def load(name):
    return [json.loads(x) for x in (RES / name).read_text(encoding="utf-8").splitlines() if x.strip()]


def line(label, rows):
    w = sorted(r["wall_s"] for r in rows)
    p90 = w[min(len(w) - 1, int(0.9 * len(w)))]
    return (f"| {label} | {sum(r['correct'] for r in rows)}/{len(rows)} | {st.mean(w):.1f} | {st.median(w):.1f} "
            f"| {p90:.1f} | {st.mean(r['llm_calls'] for r in rows):.1f} | {st.mean(r['usd'] for r in rows):.3f} "
            f"| {sum(r['usd'] for r in rows):.2f} |")


def cell(rows):
    secs = " / ".join(f"{r['wall_s']:.0f}" for r in rows)
    return f"{sum(r['correct'] for r in rows)}/{len(rows)} | {secs} | {sum(r['usd'] for r in rows):.3f}"


def main():
    a, s = load("atlas.jsonl"), load("spider.jsonl")
    print("## Overall\n\n" + HEAD)
    print(line("Atlas", a))
    print(line("spider", s))
    print("\n## By kind\n\n" + HEAD)
    for k in ("read", "form", "action"):
        print(line(f"Atlas, {k}", [r for r in a if r["kind"] == k]))
        print(line(f"spider, {k}", [r for r in s if r["kind"] == k]))
    print("\n## By task shape (3 values each; seconds are per task)\n")
    print("| shape | kind | site | Atlas | Atlas s | Atlas $ | spider | spider s | spider $ |")
    print("|---|---|---|---|---|---|---|---|---|")
    for sh in dict.fromkeys(r["shape"] for r in a):
        x, y = [r for r in a if r["shape"] == sh], [r for r in s if r["shape"] == sh]
        print(f"| {sh} | {x[0]['kind']} | {x[0]['site']} | {cell(x)} | {cell(y)} |")


if __name__ == "__main__":
    main()
