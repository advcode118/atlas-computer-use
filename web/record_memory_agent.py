"""Record what Compass's memory is worth to a real agent: the RPA Challenge, asked for with the same message in one new chat after another.

https://rpachallenge.com is a public test for automation tools: ten rounds of a form with seven boxes that change place and id
after every round, timed and scored by the site. Each chat is a new Claude Code with Opus that has Compass's MCP server and
nothing else. All that is left of one chat for the next is Compass's own file of saved routes.
The server is Compass's own with its tools unchanged; only the filming is added (see record_chimp_agent.py).

Run: python web/record_memory_agent.py <output folder> [chats] [seconds for each]   (needs the ``claude`` command, signed in)
For each chat it writes a folder with the frames, run.json and agent.jsonl.
"""
from __future__ import annotations

import sys
from pathlib import Path

import record_chimp_agent as one

PROMPT = "pls do the RPA challenge on rpachallenge.com for me using compass"


if __name__ == "__main__":
    if sys.argv[1] == "--serve":
        one.serve(sys.argv[2], sys.argv[3], sys.argv[4], only="")
    else:
        out = Path(sys.argv[1])
        for k in range(int(sys.argv[2]) if len(sys.argv) > 2 else 2):
            one.record(out / f"chat{k + 1}", float(sys.argv[3]) if len(sys.argv) > 3 else 900, prompt=PROMPT, script=__file__, db=out / "routes.sqlite")
