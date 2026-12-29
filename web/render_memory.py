"""Make the film of web/record_memory_agent.py's first two chats side by side: memory_film.html drawn frame by frame, with sound.

Both sides start when the message was sent and run on the same clock. What is said under them is the agent's own, from its log;
every number is read from the runs. It stops if a chat did not get all 70 boxes right or the second did not use a saved route.

Run: python web/render_memory.py <folder with the chats> <out.mp4> [--stills <seconds> ...]
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from render_human_benchmark import FPS, render, shoot

OPEN_S, CARD_S, FAST = 5.0, 11.0, 3


def chat(folder: Path) -> dict:
    run = json.loads((folder / "run.json").read_text(encoding="utf-8"))
    said, calls, seen, cost, site, by = [], [], set(), 0.0, None, ""
    for line in (folder / "agent.jsonl").read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        t, m = row["t"], row["line"]
        if not isinstance(m, dict):
            continue
        if m["type"] == "assistant" and m["message"]["id"] not in seen:
            seen.add(m["message"]["id"])
            calls.append(t)
        for c in m["message"]["content"] if m["type"] in ("assistant", "user") else []:
            if c["type"] == "text" and m["type"] == "assistant":
                said.append({"t": t, "text": re.sub(r"\*\*|`", "", c["text"]).strip().split("\n")[0]})
            elif c["type"] == "tool_result":
                text = c["content"] if isinstance(c["content"], str) else "\n".join(x.get("text", "") for x in c["content"])
                site = re.search(r"success rate is 100% \( 70 out of 70 fields\) in (\d+) milliseconds", text) or site
                by = "saved route" if '"by":"saved route"' in text else by
        if m["type"] == "result":
            cost = m["total_cost_usd"]
    if not site:
        raise SystemExit(f"{folder}: not all 70 boxes were right")
    clicks = [e[0] for e in run["inputs"] if e[1] == "mousedown"]
    return {"folder": folder.resolve().as_uri(), "times": run["times"], "inputs": run["inputs"], "moves": [e for e in run["inputs"] if e[2] is not None],
            "rounds": clicks[-10:], "said": said, "calls": calls, "end": said[-1]["t"], "cost": cost, "site": int(site[1]) / 1000, "by": by,
            "result": f"All 70 boxes right. The site's own timer: {int(site[1]) / 1000:.1f} s", "recorded": run["recorded"], "prompt": run["prompt"]}


def plan(folder: Path) -> dict:
    chats = [chat(p.parent) for p in sorted(folder.glob("chat*/run.json"))]
    a, b = chats[:2]
    if b["by"] != "saved route" or a["by"]:
        raise SystemExit("the second chat, and only that, should have used a saved route")
    both = round(b["end"] + 3.5, 3)
    part = lambda x, y, v: {"from": x, "to": y, "speed": v, "d": round((y - x) / v, 3), "label": "Real time" if v == 1 else f"{v} times speed"}  # noqa: E731
    pieces = [part(0, both, 1), part(both, a["end"], FAST), {**part(a["end"], a["end"], 1), "d": 1.6, "label": ""}]
    d = sum(p["d"] for p in pieces)
    y, m, day = a["recorded"].split("-")
    month = "January February March April May June July August September October November December".split()[int(m) - 1]
    s = lambda x: f"{x:.1f} s"  # noqa: E731
    hero = {"start": OPEN_S, "d": d, "pieces": pieces}
    return {"page": "memory_film.html", "prompt": a["prompt"], "data": {"a": a, "b": b}, "tests": [{"id": "a"}, {"id": "b"}],
            "plan": {"heroes": [{**hero, "reveal": a["end"] and pieces[0]["d"] + pieces[1]["d"]}, {**hero, "reveal": b["end"]}],
                     "card": round(OPEN_S + d, 3), "end": round(OPEN_S + d + CARD_S, 3)},
            "end": {"title": f"Same message, new chat: {a['end'] / b['end']:.1f} times faster and {a['cost'] / b['cost']:.1f} times cheaper",
                    "head": ["", "The first time", "The next time"],
                    "rows": [["From the message to the answer", s(a["end"]), s(b["end"])], ["The site's own timer", s(a["site"]), s(b["site"])],
                             ["Boxes filled in right", "70 of 70", "70 of 70"], ["Calls to Opus", str(len(a["calls"])), str(len(b["calls"]))],
                             ["Cost, as Claude Code reports it", f"${a['cost']:.2f}", f"${b['cost']:.2f}"]],
                    "fine": "The boxes move and get new ids every round, so Compass finds each by its label. It types the same ten people again: this is for a job "
                            f"that comes back, not for new data. rpachallenge.com, recorded {int(day)} {month} {y} with a development version of Compass."}}


if __name__ == "__main__":
    folder, out = Path(sys.argv[1]), Path(sys.argv[2])
    film = plan(folder)
    print(film["end"]["title"], film["end"]["rows"], film["plan"])
    if "--stills" in sys.argv:
        shoot((film, [round(float(x) * FPS) for x in sys.argv[sys.argv.index("--stills") + 1:]], str(out)))
    else:
        render(film, out)
