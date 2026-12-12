"""Summarise results/atlas.jsonl and results/spider.jsonl into results/summary.md: python report.py"""
import json
import statistics
from pathlib import Path

HERE = Path(__file__).resolve().parent


def load(name):
    return [json.loads(x) for x in (HERE / "results" / f"{name}.jsonl").read_text(encoding="utf-8").splitlines()]


def agg(rows):
    w = sorted(r["wall_s"] for r in rows)
    p90 = w[min(len(w) - 1, round(0.9 * (len(w) - 1)))]
    return (f"{sum(r['correct'] for r in rows)}/{len(rows)} | {statistics.mean(w):.1f} | {statistics.median(w):.1f} | "
            f"{p90:.1f} | {sum(r['llm_calls'] for r in rows) / len(rows):.1f} | {sum(r['usd'] for r in rows) / len(rows):.4f} | "
            f"{sum(r['usd'] for r in rows):.3f}")


def main():
    data = {"Atlas": load("atlas"), "spider": load("spider")}
    out = ["| tasks | tool | correct | mean s | median s | p90 s | model calls/task | $/task | $ total |", "|---|---|---|---|---|---|---|---|---|"]
    for label, pick in (("all 12", lambda r: True), ("first of each kind (4)", lambda r: r["task_id"].endswith("_a")),
                        ("same kind, new values (8)", lambda r: not r["task_id"].endswith("_a"))):
        for tool, rows in data.items():
            out.append(f"| {label} | {tool} | {agg([r for r in rows if pick(r)])} |")
    out += ["", "| task | Atlas | s | calls | $ | spider | s | calls | $ |", "|---|---|---|---|---|---|---|---|---|"]
    for a, s in zip(data["Atlas"], data["spider"], strict=True):
        assert a["task_id"] == s["task_id"]
        sa = "correct" if a["correct"] else "no answer" if a["answer"] is None else "wrong"
        ss = "correct" if s["correct"] else "from memory, no data" if s["answer_matches"] else "wrong"
        out.append(f"| {a['task_id']} | {sa} | {a['wall_s']} | {a['llm_calls']} | {a['usd']:.4f} | {ss} | {s['wall_s']} | "
                   f"{s['llm_calls']} | {s['usd']:.4f} |")
    runs = {"last night's run (branch base)": data["Atlas"], "`main` before, 52c8f99": load("atlas_main_before"),
            "`main` after, 3000034": load("atlas_main_after"), "spider (last night)": data["spider"]}
    out += ["", "| run | correct | mean s | median s | p90 s | model calls/task | $/task | $ total |", "|---|---|---|---|---|---|---|---|"]
    out += [f"| {k} | {agg(v)} |" for k, v in runs.items()]
    out += ["", "| task | before | s | calls | $ | after | s | calls | $ |", "|---|---|---|---|---|---|---|---|---|"]
    for b, a in zip(runs["`main` before, 52c8f99"], runs["`main` after, 3000034"], strict=True):
        assert a["task_id"] == b["task_id"]
        cell = " | ".join(f"{'correct' if r['correct'] else 'no answer' if r['answer'] is None else 'wrong'} ({r['path']}) | "
                          f"{r['wall_s']} | {r['llm_calls']} | {r['usd']:.4f}" for r in (b, a))
        out.append(f"| {a['task_id']} | {cell} |")
    (HERE / "results" / "summary.md").write_text("\n".join(out) + "\n", encoding="utf-8")
    print("\n".join(out))


if __name__ == "__main__":
    main()
