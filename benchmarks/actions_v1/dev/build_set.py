"""Write tasks_vN.json from a short list of families. Edit FAMILIES, PREFIX and VERSION, then:

    python benchmarks/actions_v1/dev/build_set.py benchmarks/actions_v1/tasks_v18.json
"""
import json
import sys
from collections import Counter

VERSION, PREFIX = 18, "y"
# (family, start address, task with {0} {1}, [(values, expected) x 3], the third one reworded or None, (related task, expected) or None)
FAMILIES: list[tuple] = [
    # ("stadium_capacity", "https://www.stadiumguide.com/", "open the stadiums of {0} and tell me the capacity of {1}",
    #  [(("Wales", "Liberty Stadium"), "20520"), (("Norway", "Brann Stadion"), "17967"), (("Scotland", "Pittodrie Stadium"), "21412")],
    #  "go to the list of stadiums in {0} and report how many people {1} holds", None),
]
out: list[dict] = []
for i, (fam, url, say, rows, reworded, related) in enumerate(FAMILIES, 1):
    name = f"{PREFIX}{i}_{fam}"

    def add(role: str, body: str, expected: str, name: str = name, url: str = url) -> None:
        n = sum(x["family"] == name for x in out) + 1
        out.append({"id": f"{name}_{n:02d}", "family": name, "role": role, "start_url": url, "task": body, "expected": expected})
    first, second, third = [(f"On {url} " + say.format(*v), e) for v, e in rows]
    add("learn", *first)
    add("exact", *first)
    add("sibling", *second)
    if reworded:
        add("reworded", f"Go to {url}, " + reworded.format(*rows[2][0]), third[1])
    else:
        add("sibling", *third)
    if related:
        add("related", f"On {url} " + related[0], related[1])
assert len({x["id"] for x in out}) == len(out)
print(len(FAMILIES), "families", len(out), "tasks", dict(Counter(x["role"] for x in out)))
with open(sys.argv[1], "w", encoding="utf-8", newline="\n") as f:
    json.dump({"version": VERSION, "blind": out}, f, indent=1, ensure_ascii=False)
