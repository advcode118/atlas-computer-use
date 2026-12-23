"""Send the tool calls of a recorded run again, with no model: python benchmarks/agent_v1/again.py <results dir> [families] [-v]

Shows for every task what the server says now: its size, the status, and the answer of a replay. Element numbers are the
recorded ones, so a call that acted on a page shown differently now may miss; those of saved routes do not use any.
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[2])]
from benchmarks.agent_v1.run import server  # noqa: E402

if __name__ == "__main__":
    args = [x for x in sys.argv[1:] if x != "-v"]
    rows = [json.loads(x) for x in (Path(args[0]) / "rows.jsonl").read_text(encoding="utf-8").splitlines()]
    only = args[1].split(",") if len(args) > 1 else []
    for fam in dict.fromkeys(r["family"] for r in rows if not only or r["family"] in only):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as home:
            srv = server("compass", home, str(Path(home) / "traces"))
            ids: dict[str, str] = {}
            for r in [x for x in rows if x["family"] == fam]:
                print(f"== {r['id']} ({r['role']}) wants {r['expected']}")
                for c in json.loads((Path(args[0]) / "logs" / f"{r['id']}.json").read_text(encoding="utf-8")):
                    a = dict(c["args"])
                    was = json.loads(c["text"].split("\n")[0]) if c["text"].startswith("{\"") else {}
                    for k in ("session_id", "skill_id"):
                        a.update({k: ids.get(a[k], a[k])} if a.get(k) else {})
                    text = srv.call(c["tool"], a)
                    now = json.loads(text.split("\n")[0]) if text.startswith("{") else {}
                    for old, new in ((was, now), *zip(was.get("saved_routes") or [], now.get("saved_routes") or [])):
                        ids.update({old[k]: new[k] for k in ("session_id", "skill_id") if old.get(k) and new.get(k)})
                    print(f"   {c['tool']} {len(text)} chars (was {c['chars']}) {now.get('status')} {str(now.get('answer') or now.get('error') or '')[:80]!r} "
                          f"{str(now.get('hint') or '')[:300]!r}")
                    if "-v" in sys.argv:
                        print(text)
                    if now.get("status") in ("verified", "likely") and "replay" not in str(was) and now.get("by") == "saved route":
                        break
            srv.close()
