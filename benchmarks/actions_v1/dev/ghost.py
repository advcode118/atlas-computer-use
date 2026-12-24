"""Replay a finished set for free: the recorded steps stand in for the model, on the live sites.

    python benchmarks/actions_v1/dev/ghost.py <compass results dir> <tasks_vN.json> [families, comma separated]

The first visit of each family does the steps its trace holds and saves the route. Every later task of the family then runs
as usual. The router's answer is what the task names (``ghost_values.json``, written by hand for sets 20 to 22), or else is
worked out from that task's own trace; any other model call ends the task as "model needed",
with the step that made it necessary. So this shows which repeats still need the model, and how long the others take, without
spending anything. It proves nothing about first visits.
"""
from __future__ import annotations

import contextlib
import difflib
import json
import re
import sys
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(HERE.parents[1])]
NAMED = json.loads((HERE / "dev" / "ghost_values.json").read_text(encoding="utf-8"))  # task id -> the values a router finds in it


class Needed(Exception):
    pass


def words_of(step: dict, task: str) -> list[str]:
    """The parts of the task that a recorded step typed or clicked."""
    t, value = step.get("target") or {}, str(step.get("value") or "")
    out = []
    if step["verb"] == "goto":  # /wiki/Estonia
        out += [w for w in re.findall(r"[^\W\d_][\w'-]{3,}", re.sub(r"https?://\S+", " ", task)) if w[0].isupper() and re.search(
            r"[/=]" + re.escape(w) + r"(?![\w-])", value)]
    elif step["verb"] in ("fill", "choose") and value:
        if value in task:
            whole = re.search(r"(?<![\w-])[^\W\d_]{1,5}-" + re.escape(value) + r"(?!\w)", task)
            out.append(whole.group(0) if whole and value.isdigit() else value)
    elif step["verb"] == "click" and t.get("name"):
        name = t["name"]
        m = difflib.SequenceMatcher(None, task.lower(), name.lower(), autojunk=False).find_longest_match()
        got = re.sub(r"^(?:the|an?) ", "", task[m.a:m.a + m.size].strip(" .,:;?!'\""), flags=re.I)
        name = re.sub(r"^(?:the|an?) ", "", name, flags=re.I)
        if len(got) > 2 and (name.lower().startswith(got.lower()) or len(got) > 0.6 * len(name)) and re.search(
                r"(?<!\w)" + re.escape(got) + r"(?!\w)", task) and got.lower() not in ("search", "add to cart", "open", "calculate", "the"):
            out.append(got)
    return out


def values_in(trace: dict, task: str) -> list[str]:
    out: list[str] = []
    for s in trace["steps"]:
        out += [w for w in words_of(s, task) if w not in out and s.get("ok") and (s["verb"] == "fill" or not any(w.lower() in o.lower() for o in out))]
    return out


def values_between(task: str, other: str) -> list[str]:
    """What differs between two tasks of one shape, in the first one: the values a model would name."""
    a, b = task.split(), other.split()
    ops = [o for o in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes() if o[0] != "equal"]
    got = []
    for tag, i, j, _k, _l in ops:
        while tag == "replace" and a[j - 1][:1].isupper() and a[j - 1][-1:].isalnum() and j < len(a) and a[j][:1].isupper():
            j += 1  # "General Rooms", where only the first word differs
        got += [" ".join(a[i:j]).strip(",.;:\"\u201c\u201d")] if tag == "replace" else []
    return got if got and len(got) == len(ops) else []


class Ghost:
    """Stands in for the model on one task."""

    def __init__(self, task: str, row: dict, trace: dict, first: bool, role: str):
        self.task, self.row, self.first, self.role = task, row, first, role
        self.steps = [s for s in trace["steps"] if s.get("ok") and s["verb"] != "read"] if first else []
        self.steps_seen = trace["steps"]
        self.named = NAMED.get(row["id"])
        self.vals, self.asked = self.named or values_in(trace, task), 0

    def __call__(self, meter, *, messages, tag, **kw):
        said = messages[0]["content"]
        if tag == "act_route":
            self.asked += 1
            if self.role == "related":  # another question: no saved route answers it
                raise Needed("another question")
            if self.named:
                for r in json.loads(said)["routes"]:
                    if all(re.fullmatch(r"v\d+", n) and int(n[1:]) < len(self.named) for n in r["params"]):
                        return {"json": {"skill_id": r["skill_id"], "params": [{"name": n, "value": self.named[int(n[1:])]} for n in r["params"]],
                                         "pieces": [], "whole": False}}
            if any("{" in str((x.get("target") or {}).get("name")) for x in self.steps_seen):
                raise Needed("its trace does not say which values it used")
            for r in json.loads(said)["routes"]:
                if len(r["params"]) == len(self.vals):
                    order = sorted(r["params"], key=lambda n: next((i for i, x in enumerate(r["steps"]) if "{" + n in x), 99))
                    return {"json": {"skill_id": r["skill_id"], "params": [{"name": n, "value": v} for n, v in zip(order, self.vals)], "pieces": [], "whole": False}}
            raise Needed(f"no saved route takes {self.vals}")
        if tag == "act_pick":  # what this task's own run clicked
            names = [str((s.get("target") or {}).get("name") or "").lower() for s in self.steps_seen if s["verb"] == "click" and s.get("ok")]
            for c in json.loads(said)["choices"]:
                if any(len(n) > 3 and c["name"].lower().startswith(n[:60]) for n in names):
                    return {"json": {"el": c["el"]}}
            for c in json.loads(said)["choices"]:  # it may have read the list instead
                if c["name"].lower() == json.loads(said)["thing"].lower():
                    return {"json": {"el": c["el"]}}
            raise Needed("cannot tell which one this task's run clicked")
        if not self.first:
            raise Needed("model needed")
        params = [{"name": f"v{i}", "value": v} for i, v in enumerate(self.vals)]
        blank = {"note": "", "steps": [], "done": False, "impossible": "", "answer": "", "evidence": "", "expect": "", "last": False, "params": params}
        if self.steps and tag == "act":
            s = self.steps.pop(0)
            blank["last"] = not self.steps
            t = s.get("target") or {}
            if not t:
                return {"json": {**blank, "steps": [{"verb": s["verb"], "el": None, "value": str(s.get("value") or "")}]}}
            rows = [(int(m[1]), m[2], m[3], m[0]) for m in re.finditer(r'^\[(\d+)\] (\w+) "((?:[^"\\]|\\.)*)".*$', said, re.M)]
            want = json.dumps(t.get("name") or "", ensure_ascii=False)[1:-1].lower()
            hit = [r for r in rows if r[1] == t.get("role") and r[2].lower() == want] or [
                r for r in rows if r[1] == t.get("role") and want and r[2].lower().startswith(want[:40])]
            if not hit and s["verb"] == "click" and re.search("accept|consent|cookie|close|continue|got it", want):
                return self(meter, messages=messages, tag=tag, **kw)  # a notice that did not come up this time
            if not hit and s["verb"] == "click" and t.get("name"):  # named by its text, as a model may do
                return {"json": {**blank, "steps": [{"verb": "click", "el": None, "value": t["name"]}]}}
            if not hit:
                raise Needed(f"first visit: no {t.get('role')} {want!r} now")
            href = next((m[1] for c in t.get("cands") or [] for m in [re.search(r'href="([^"]+)"', c)] if m), "")
            hit = [r for r in hit if href and r[3].endswith("href=" + href)] or hit
            near = str(t.get("near") or "")[:25].lower()
            el = next((r for r in hit if near and near in r[3].lower()), hit[0])[0]
            return {"json": {**blank, "steps": [{"verb": s["verb"], "el": el, "value": str(s.get("value") or "")}]}}
        lines = [x.strip() for x in said.split("\n")]
        a = str(self.row["answer"] or "")
        about = self.task.lower()
        for v in self.vals:
            about = about.replace(v.lower(), " ")
        whole = re.compile(r"(?<!\w)" + re.escape(a) + r"(?!\w)", re.I)  # "USH", not the start of "Ushuaia"
        lines = [x for x in lines if whole.search(x)] or lines
        lines = sorted((x for x in lines if a.lower() in x.lower() and "?" not in x.replace(a, "") and not x.startswith("[") and not x.startswith(("TASK", "URL", "TITLE", "- "))),
                       # the line that says what the task asks for, as a model quotes it, not a bare cell of a table
                       key=lambda x: (-len({w[:5] for w in re.findall(r"[^\W\d_]{3,}", x.lower())} & {w[:5] for w in re.findall(
                           r"[^\W\d_]{3,}", about)}) if len(x) < 90 else 0, len(x), x))
        if tag == "act_read" and not lines:
            return {"json": blank}
        if not lines:
            raise Needed(f"first visit: the answer {a!r} is not on the page")
        return {"json": {**blank, "done": True, "answer": a, "evidence": lines[0]}}


def family(args: tuple) -> list[dict]:
    from compass.engine import Compass
    rows, tasks, folder = args
    out = []
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        eng = Compass(db_path=Path(td) / "c.sqlite", ledger=Path(td) / "none.json")
        learned = False
        for row in rows:
            t, trace = tasks[row["id"]], json.loads((folder / "traces" / f"{row['trace_id']}.json").read_text(encoding="utf-8"))
            if not learned and not str(row.get("source")).startswith("action_cold"):
                continue
            ghost = Ghost(re.sub(r"\s+", " ", t["task"]).strip(), row, trace, not learned, str(t.get("role")))
            if not learned:  # a value that no step uses ("the price of the {room}") shows only beside the next task of that shape
                like = next((tasks[r["id"]]["task"] for r in rows if tasks[r["id"]].get("role") == "sibling"), "")
                if like and not ghost.named and not any(v in ghost.vals or any(v in g for g in ghost.vals) for v in values_between(t["task"], like)):
                    ghost.vals = values_between(t["task"], like) or ghost.vals
            eng._call_llm = ghost
            t0, res, err = time.monotonic(), None, ""
            try:
                res = eng.act(t["task"], t["start_url"], commit_approved=True, max_time_s=60, fallback=False)
            except Exception as exc:  # noqa: BLE001
                err = f"{type(exc).__name__}: {exc}"
            took = time.monotonic() - t0
            tr = (res.metadata.get("trace") or {}) if res else {}
            a = str(res.answer) if res and res.answer is not None else ""
            plain = lambda x: re.sub(r"(?<=\d),(?=\d{3})", "", str(x)).casefold()  # noqa: E731
            right = bool(a) and (plain(row["expected"]) in plain(a) or plain(a) in plain(row["expected"]))
            fails = [f"{s['verb']} {json.dumps((s.get('target') or {}).get('name'), ensure_ascii=False)} {s.get('check')} {s.get('error') or ''}"[:170]
                     for s in tr.get("steps") or [] if not s.get("ok")]
            out.append({"id": row["id"], "role": t.get("role"), "first": not learned, "s": round(took, 2), "was_s": row["s"], "was": row["source"],
                        "how": (res.metadata.get("route") or res.source) if res else err, "routed": ghost.asked,
                        "got": a or "(model needed)", "want": row["expected"], "right": right,
                        "why": fails[:2] or [x.get("error") for x in tr.get("turns") or [] if x.get("error")][:1] or
                        (res.metadata.get("replay_failed") if res else err),
                        "steps": [f"{s['verb']} {str((s.get('target') or {}).get('name') or '')[:22]} {s.get('ms')} {s.get('how') or ''}" for s in tr.get("steps") or []],
                        "open": tr.get("open_s")})
            if res and "-v" in sys.argv:
                out[-1]["note"] = {k: res.metadata.get(k) for k in ("route_error", "route_reject", "replay_failed") if res.metadata.get(k)}
                if res.learned:
                    out[-1]["note"]["answer"] = [s["answer"] for s in eng.store.action_skills_for_site(tr["site"])][:1]
            learned = learned or bool(res and res.learned)
            with contextlib.suppress(ImportError):
                from compass import plain as pages
                pages.wait()  # what is found out in the background after a visit is there by the next one
            out[-1]["plain"] = tr.get("plain") and "plain" or str([s.get("plain", {}).get("no") or bool(s.get("plain")) for s in eng.store.all_action_skills()][:1])
            if not learned and err:
                break
        with contextlib.suppress(Exception):
            eng.close()
    return out


def _args(argv: list[str]) -> None:
    sys.argv[:] = argv


def main() -> None:
    folder, d = Path(sys.argv[1]), json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
    only = [x for x in (sys.argv[3] if len(sys.argv) > 3 else "").split(",") if x]
    tasks = {t["id"]: t for v in d.values() if isinstance(v, list) for t in v}
    fams: dict[str, list] = {}
    for line in (folder / "rows.jsonl").read_text(encoding="utf-8").splitlines():
        r = json.loads(line)
        if r["id"] in tasks and (not only or any(r["family"].startswith(o) for o in only)):
            fams.setdefault(r["family"], []).append(r)
    done = []
    with ProcessPoolExecutor(3, initializer=_args, initargs=(sys.argv,)) as pool:
        for got in pool.map(family, [(sorted(v, key=lambda r: r["id"]), tasks, folder) for v in fams.values()]):
            for r in got:
                done.append(r)
                flag = "first" if r["first"] else "ok" if r["right"] else "MODEL" if r["got"] == "(model needed)" else "WRONG"
                print(f"{flag:6}{r['id']:28}{str(r['role']):9}{r['s']:6}s was {r['was_s']:6}s {str(r['how'])[:16]:17}{r['got'][:40]!r}"
                      + ("" if flag in ("ok", "first") and "-v" not in sys.argv else f"  want {r['want']!r} why {r['why']}")
                      + ("\n        " + " | ".join(r["steps"]) + f" | {r.get('plain')} | open {r['open']} {json.dumps(r.get('note'), ensure_ascii=False)}" if "-v" in sys.argv else ""), flush=True)
    rep = [r for r in done if not r["first"]]
    ok = [r for r in rep if r["right"]]
    print(f"repeats {len(rep)}: right with no model at the wheel {len(ok)}, needed the model {sum(r['got'] == '(model needed)' for r in rep)}, "
          f"wrong {len([r for r in rep if not r['right'] and r['got'] != '(model needed)'])}; mean of the right ones "
          f"{sum(r['s'] for r in ok) / max(1, len(ok)):.2f}s (router called for {sum(bool(r['routed']) for r in ok)})")


if __name__ == "__main__":
    main()
