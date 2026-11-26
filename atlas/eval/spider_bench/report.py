"""Summarise results/atlas.jsonl and results/spider.jsonl into results/summary.md: python report.py"""
import json
import statistics
from pathlib import Path

HERE = Path(__file__).resolve().parent
SITES = {"bookshop": ("127.0.0.1:8910", "bookshop.test"), "books.toscrape.com": ("books.toscrape.com",) * 2}


def load(name):
    return [json.loads(x) for x in (HERE / "results" / f"{name}.jsonl").read_text(encoding="utf-8").splitlines()]


def cell(rows):
    if not rows:
        return "-"
    ok = sum(r["correct"] for r in rows)
    w = [r["wall_s"] for r in rows]
    calls = sum(r["llm_calls"] for r in rows) / len(rows)
    usd = sum(r["usd"] for r in rows) / len(rows)
    return f"{ok}/{len(rows)} | {statistics.median(w):.2f} | {statistics.mean(w):.2f} | {max(w):.2f} | {calls:.2f} | {usd:.4f}"


def main():
    data = {"Atlas": load("atlas"), "spider": load("spider")}
    out = ["| site | phase | tool | correct | median s | mean s | max s | model calls/task | $/task |", "|---|---|---|---|---|---|---|---|---|"]
    for label, keys in SITES.items():
        for phase in ("first", "repeat"):
            for i, (tool, rows) in enumerate(data.items()):
                sel = [r for r in rows if r["kind"] == "task" and r["phase"] == phase and r["site"] == keys[i]]
                out.append(f"| {label} | {phase} | {tool} | {cell(sel)} |")
    out += ["", "| site | tool | map wall s | model calls | $ | usable |", "|---|---|---|---|---|---|"]
    for tool, rows in data.items():
        for r in rows:
            if r["kind"] == "map":
                out.append(f"| {r['site']} | {tool} | {r['wall_s']} | {r['llm_calls']} | {r['usd']} | {r.get('active', r.get('ok'))} |")
    (HERE / "results" / "summary.md").write_text("\n".join(out) + "\n", encoding="utf-8")
    print("\n".join(out))


if __name__ == "__main__":
    main()
