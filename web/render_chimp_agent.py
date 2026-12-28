"""Make the film of web/record_chimp_agent.py's run: chimp_agent_film.html drawn frame by frame, with sound.

The messages and tool calls beside the browser are the agent's own, from its log, at the time it made them. The score is
read from what Compass returned. The whole run is in the film: parts that are sped up say so, and nothing is cut out.

Run: python web/render_chimp_agent.py <folder with the run> <out.mp4> [--stills <seconds> ...]
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from render_human_benchmark import FPS, render, shoot

OPEN_S, MIDDLE_S, HOLD_S = 3.2, 27.0, 8.0


def read(folder: Path) -> tuple[list[dict], list[dict], list[list[float]], str]:
    """From the agent's log: what it said and did, the boards it met and how each went, when Compass was at work, and the last message."""
    said, boards, busy, asked, final, strikes = [], [], [], 0.0, "", 0
    for line in (folder / "agent.jsonl").read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        t, m = row["t"], row["line"]
        if not isinstance(m, dict):
            continue
        for c in m["message"]["content"] if m["type"] in ("assistant", "user") else []:
            if c["type"] == "text" and m["type"] == "assistant":
                said.append({"t": t, "kind": "say", "text": re.sub(r"\*\*|`", "", c["text"]).strip()})
            elif c["type"] == "tool_use":
                asked, args = t, c["input"]
                text = ", ".join(f"{s['verb']} {s.get('el', '')}" for s in args.get("steps", [])).replace(", click ", ", ") or args.get("start_url") or ""
                said.append({"t": t, "kind": "do", "tool": c["name"].removeprefix("mcp__compass__"), "text": text})
            elif c["type"] == "tool_result":
                busy.append([asked, t])
                text = c["content"] if isinstance(c["content"], str) else "\n".join(x.get("text", "") for x in c["content"])
                numbers = [int(x) for x in re.findall(r'^\[\d+\] button "(\d+)"', text, re.M)]
                if numbers and sorted(numbers) == list(range(1, len(numbers) + 1)):
                    boards.append({"t": t, "kind": "board", "n": len(numbers)})
                elif boards and boards[-1]["kind"] == "board" and (got := re.search(r"STRIKES\W+(\d) of 3", text)):
                    boards.append({"t": t, "kind": "cleared" if int(got[1]) == strikes else "missed", "n": boards[-1]["n"]})
                    strikes = int(got[1])
                elif boards and boards[-1]["kind"] == "board" and (got := re.search(r"Score\W+(\d+)\W+Save your score", text)):  # the end: one more than was cleared
                    boards.append({"t": t, "kind": "cleared" if int(got[1]) > boards[-1]["n"] else "missed", "n": boards[-1]["n"]})
        if m["type"] == "result":
            final = str(m.get("result") or "")
    return said, boards, busy, final


def plan(folder: Path) -> dict:
    run = json.loads((folder / "run.json").read_text(encoding="utf-8"))
    said, boards, busy, final = read(folder)
    parts = said[-1]["text"].split("\n\n")  # the last message is longer than the column: its first two paragraphs, marked as cut
    said[-1]["text"] = "\n\n".join(parts[:2]) + ("\n\n[…]" if len(parts) > 2 else "")
    won, end = [b for b in boards if b["kind"] == "cleared"], run["s"]
    part = lambda a, b, v: {"from": round(a, 3), "to": round(b, 3), "speed": v, "d": round((b - a) / v, 3),  # noqa: E731
                            "label": "Real time" if v == 1 else f"{v} times speed"}
    first = max(0.0, run["times"][0] - 0.3)
    calm = won[1]["t"]  # the first two boards as they were
    top = max((b for b in boards if b["kind"] == "board" and b["n"] == won[-1]["n"]), key=lambda b: b["t"])["t"] - 0.5
    pieces = [part(first, calm, 1), part(calm, top, max(2, round((top - calm) / MIDDLE_S))), part(top, end, max(1, round((end - top) / 14)))]
    pieces.append({**part(end, end, 1), "d": HOLD_S, "label": ""})
    d = sum(p["d"] for p in pieces)
    y, m, day = run["recorded"].split("-")
    month = "January February March April May June July August September October November December".split()[int(m) - 1]
    return {"page": "chimp_agent_film.html", "prompt": run["prompt"], "runs": folder.resolve().as_uri(), "said": said, "boards": boards, "busy": busy,
            "final": final, "tests": [{"id": "chimp"}], "data": {"chimp": {"times": run["times"], "inputs": run["inputs"]}},
            "fine": f"One take, recorded {int(day)} {month} {y}. Opus made every move, with Compass as its only tool. The site scores it 41, one more than the last board. Adverts were blocked and no score was sent.",
            "plan": {"heroes": [{"start": OPEN_S, "d": d, "reveal": round(d - HOLD_S, 3), "pieces": pieces}], "end": round(OPEN_S + d, 3)}}


if __name__ == "__main__":
    folder, out = Path(sys.argv[1]), Path(sys.argv[2])
    film = plan(folder)
    print("cleared", [b["n"] for b in film["boards"] if b["kind"] == "cleared"], "missed", [b["n"] for b in film["boards"] if b["kind"] == "missed"])
    print([(p["from"], p["to"], p["speed"], p["d"]) for p in film["plan"]["heroes"][0]["pieces"]], "length", film["plan"]["end"], "\nfinal:", film["final"])
    if "--stills" in sys.argv:
        shoot((film, [round(float(x) * FPS) for x in sys.argv[sys.argv.index("--stills") + 1:]], str(out)))
    else:
        render(film, out)
