"""Play the connector client on three dev-set tasks, then a sibling of each.

Cold path: open the page, save a skill. Warm path: run_skill with new inputs.
Prints only counts, timings, and whether the live answer is one of the dev-set truths.
No model calls.
"""
from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "atlas"))

from atlas.compass.connector import Connector, PlaywrightPort  # noqa: E402
from atlas.compass.memory_store import MemoryStore  # noqa: E402

TASKS = [
    {
        "name": "tag-count",
        "site": "quotes.toscrape.com",
        "intent": "how many quotes are tagged with a tag on quotes to scrape",
        "open": "https://quotes.toscrape.com/tag/friendship/",
        "steps": [
            {"op": "goto", "url": "https://quotes.toscrape.com/tag/{{tag}}/"},
            {"op": "count", "selector": ".quote"},
        ],
        "inputs": [{"name": "tag"}],
        "cold": {"tag": "friendship"},
        "sibling": {"tag": "simile"},
        "cold_truth": ["5"],
        "sibling_truth": ["3"],
    },
    {
        "name": "author-born",
        "site": "quotes.toscrape.com",
        "intent": "on what date was the author born according to quotes to scrape",
        "open": "https://quotes.toscrape.com/author/Jane-Austen/",
        "steps": [
            {"op": "goto", "url": "https://quotes.toscrape.com/author/{{slug}}/"},
            {"op": "read_match", "pattern": r"Born:\s+([A-Z][a-z]+ \d{1,2}, \d{4})"},
        ],
        "inputs": [{"name": "slug"}],
        "cold": {"slug": "Jane-Austen"},
        "sibling": {"slug": "Albert-Einstein"},
        "cold_truth": ["December 16, 1775", "1775-12-16", "16 December 1775"],
        "sibling_truth": ["March 14, 1879", "1879-03-14", "14 March 1879"],
    },
    {
        "name": "team-wins",
        "site": "www.scrapethissite.com",
        "intent": "how many wins did a hockey team have in a year",
        "open": "https://www.scrapethissite.com/pages/forms/?q=Boston+Bruins",
        "steps": [
            {"op": "goto", "url": "https://www.scrapethissite.com/pages/forms/?q={{team}}"},
            {"op": "read_match", "pattern": r"{{year}}\s+(\d+)"},
        ],
        "inputs": [{"name": "team"}, {"name": "year"}],
        "cold": {"team": "Boston+Bruins", "year": "1990"},
        "sibling": {"team": "New+York+Rangers", "year": "1995"},
        "cold_truth": ["44"],
        "sibling_truth": ["41"],
    },
]


def _hit(result: dict, truths: list[str]) -> bool:
    if result.get("status") != "answer":
        return False
    return str(result.get("answer")) in truths


def main() -> int:
    memory = Path(tempfile.mkdtemp()) / "connector-e2e.sqlite"
    store = MemoryStore(memory)
    pages = PlaywrightPort()
    connector = Connector(store, pages, ttl_s=180)
    report = []
    try:
        for task in TASKS:
            started = time.perf_counter()
            opened = connector.session_open(task["open"])
            saved = {"ok": False}
            if opened.get("ok"):
                saved = connector.save_skill(
                    session_id=opened["session_id"], name=task["name"], intent=task["intent"],
                    inputs=task["inputs"], steps=task["steps"],
                )
            cold = connector.run_skill(saved["skill_id"], task["cold"]) if saved.get("ok") else {"status": "unsure", "reason": opened.get("error") or saved.get("error")}
            cold_s = time.perf_counter() - started
            warm_started = time.perf_counter()
            found = connector.find_skill(task["site"], task["intent"] + " sibling")
            warm = connector.run_skill(saved["skill_id"], task["sibling"]) if saved.get("ok") else {"status": "unsure"}
            warm_s = time.perf_counter() - warm_started
            report.append({
                "name": task["name"],
                "opened": bool(opened.get("ok")),
                "skill_id": saved.get("skill_id", ""),
                "find_top": (found.get("skills") or [{}])[0].get("skill_id", ""),
                "find_hit": bool(found.get("skills")) and found["skills"][0].get("skill_id") == saved.get("skill_id"),
                "cold_status": cold.get("status"),
                "cold_correct": _hit(cold, task["cold_truth"]),
                "cold_s": round(cold_s, 3),
                "sibling_status": warm.get("status"),
                "sibling_correct": _hit(warm, task["sibling_truth"]),
                "sibling_s": round(warm_s, 3),
                "sibling_reason": warm.get("reason", ""),
            })
    finally:
        pages.close_all()
        store.close()
    hits = sum(1 for row in report if row["sibling_correct"])
    summary = {"tasks": len(report), "sibling_correct": hits, "rows": report}
    print(json.dumps(summary, indent=2))
    return 0 if hits == len(report) else 1


if __name__ == "__main__":
    raise SystemExit(main())
