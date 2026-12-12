"""Rank v11 dev-set reworded and sibling goals against skills saved from each base goal.

Reads goals and hosts only. Does not print goals, checks, or answers.
Usage: python tools/compass_memory_lookup.py path/to/compass_heldout_v11.json
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "atlas"))

from atlas.compass.memory_store import MemoryStore  # noqa: E402


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: python tools/compass_memory_lookup.py SUITE.json", file=sys.stderr)
        return 2
    suite = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    families = suite.get("families") or []
    with tempfile.TemporaryDirectory() as tmp:
        store = MemoryStore(Path(tmp) / "memory.sqlite")
        saved: dict[str, str] = {}
        for family in families:
            site = (family.get("sites") or [""])[0]
            goal = ((family.get("base") or {}).get("goal")) or ""
            if not site or not goal:
                continue
            record = store.save_skill(
                site=site, name=str(family.get("id") or ""), intent=goal,
                inputs=[], steps=[{"op": "goto", "url": "https://example.invalid/"}], check={},
                provenance={"model": "none", "git_commit": "lookup", "run_id": str(family.get("id") or "")},
                content_hash=str(family.get("id") or ""),
            )
            saved[str(family.get("id"))] = record["skill_id"]
        per_site: dict[str, int] = {}
        for family in families:
            site = (family.get("sites") or [""])[0]
            per_site[site] = per_site.get(site, 0) + 1
        counts = {"reworded": [0, 0], "sibling": [0, 0]}
        contested = {"reworded": [0, 0], "sibling": [0, 0]}
        for family in families:
            site = (family.get("sites") or [""])[0]
            skill_id = saved.get(str(family.get("id")))
            if not skill_id:
                continue
            shared = per_site.get(site, 0) > 1
            for tier in ("reworded", "sibling"):
                goal = ((family.get(tier) or {}).get("goal")) or ""
                counts[tier][1] += 1
                if shared:
                    contested[tier][1] += 1
                if not goal:
                    continue
                found = store.find_skills(site, goal, limit=1)
                if found and found[0]["skill_id"] == skill_id:
                    counts[tier][0] += 1
                    if shared:
                        contested[tier][0] += 1
        store.close()
    print(f"families {len(families)} sites {len(per_site)} sites_with_two_skills {sum(1 for n in per_site.values() if n > 1)}")
    for tier, (hits, total) in counts.items():
        rate = (hits / total) if total else 0
        ch, ct = contested[tier]
        print(f"{tier} top1 {hits}/{total} {rate:.3f} contested {ch}/{ct}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
