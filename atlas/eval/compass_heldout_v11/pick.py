"""Check the authors' files and lock 30 families, without anyone on Compass reading them.

python pick.py <v11-out> <dropped.json>      dropped.json: {"A3": "reason", ...} from the key checkers

Whether an agent could solve a question plays no part. A family is left out only for a reason in dropped.json (a key that
cannot be settled, a blocked page, data that moves) or a malformed entry, and the reason is written next to the set.
Families are taken in turn from each author, in file order. Prints ids and counts only.
"""
from __future__ import annotations

import json
import re
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
WANT = {"hard": 11, "plain": 17, "absent": 2}
PARTS = "ABCDE"
CHECKS = {"int_exact", "number_close", "bool_exact", "is_null", "exact_ci", "ordered_list_ci", "ordered_int_list"}


def problems(family: dict) -> list[str]:
    bad = []
    base, sibling = family["base"], family["sibling"]
    for name, q in (("base", base), ("sibling", sibling)):
        bad += [f"{name}: unknown check {c['type']}" for c in q["checks"].values() if c["type"] not in CHECKS]
        bad += [f"{name}: key {k} is not in the question" for k in q["checks"] if k not in q["goal"]]
        for pattern in q.get("required_url_patterns") or []:
            try:
                re.compile(pattern)
            except re.error:
                bad.append(f"{name}: broken address pattern")
    bad += [f"reworded: key {k} is not in the question" for k in base["checks"] if k not in family["reworded"]["goal"]]
    if set(base["checks"]) != set(sibling["checks"]):
        bad.append("base and sibling ask for different keys")
    elif family["kind"] != "absent":
        same = sum(base["checks"][k] == sibling["checks"][k] for k in base["checks"])
        if 2 * same > len(base["checks"]):
            bad.append("more than half of the sibling's values equal the base's")
    if " ".join(base["goal"].split()).lower() == " ".join(family["reworded"]["goal"].split()).lower():
        bad.append("reworded is not reworded")
    return bad


def pick(parts: dict[str, list[dict]], dropped: dict[str, str]) -> tuple[list[dict], dict[str, str]]:
    out_of_play = dict(dropped)
    for families in parts.values():
        for family in families:
            if family["id"] not in out_of_play and (bad := problems(family)):
                out_of_play[family["id"]] = "; ".join(bad)
    queue = [families[i] for i in range(max(map(len, parts.values()))) for families in parts.values() if i < len(families)]
    queue = [f for f in queue if f["id"] not in out_of_play]
    left, chosen = Counter(WANT), []
    for family in queue:
        if left[family["kind"]] > 0:
            left[family["kind"]] -= 1
            chosen.append(family)
    for family in queue:  # a kind that runs short is filled from what is left, hard first
        if len(chosen) < sum(WANT.values()) and family not in chosen and family["kind"] == "hard":
            chosen.append(family)
    for family in queue:
        if len(chosen) < sum(WANT.values()) and family not in chosen:
            chosen.append(family)
    if len(chosen) < sum(WANT.values()):
        raise SystemExit(f"only {len(chosen)} families are usable")
    order = {f["id"]: i for i, f in enumerate(queue)}
    return sorted(chosen, key=lambda f: order[f["id"]]), out_of_play


def main(argv: list[str]) -> int:
    parts = {p: json.loads((Path(argv[0]) / p / f"{p}.json").read_text(encoding="utf-8"))["families"] for p in PARTS}
    chosen, out_of_play = pick(parts, json.loads(Path(argv[1]).read_text(encoding="utf-8")))
    (HERE / "compass_heldout_v11.json").write_text(
        json.dumps({"suite_id": "compass_heldout_v11", "families": chosen}, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    (HERE / "dropped.json").write_text(json.dumps(out_of_play, indent=2) + "\n", encoding="utf-8", newline="\n")
    from suite import FROZEN, GRADER, MANIFEST, SUITE, sha
    MANIFEST.write_text("".join(f"{sha(p)}  {p.name}\n" for p in (SUITE, GRADER, FROZEN)), encoding="utf-8", newline="\n")
    print("candidates", {p: len(f) for p, f in parts.items()}, "dropped", sorted(out_of_play))
    print("locked", len(chosen), dict(Counter(f["kind"] for f in chosen)), [f["id"] for f in chosen])
    print("traits", dict(Counter(t for f in chosen for t in f.get("traits") or [])))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
