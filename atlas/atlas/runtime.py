"""Answer a task from a stored map: lookup → ONE planner call → validate → codegen → run.
A second planner call happens only if the plan doesn't fit the map or the script fails."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from urllib.parse import urlparse

from . import llm, lookup, store
from .actions import catalog
from .codegen import PlanError, generate

PLANNER = """You plan browser tasks on ONE website using its stored map. You never write code or CSS.
Return JSON {"steps": [...], "answer": {...}} where steps use ONLY these ops:
 {"do":"open","template":T,"params":{slot: value}}      open a page kind (only kinds marked OPENABLE; give url params if listed)
 {"do":"follow","connector":"C7","match":"link text"}  follow a connector FROM the current page kind (it pages through results by itself);
                                                         next_page connectors need no match
 {"do":"read","template":T,"fields":["price"]}          read fields on the current page
 {"do":"list","template":T,"list":"books","limit":50,"all_pages":false}  read a list on the current page
 {"do":"kv","template":T,"kv":"infobox","key":"Born"}  read one labelled row of a key-value table
 {"do":"api","action":"name","params":{...}}            call a site JSON action (no browser; fastest)
 {"do":"search","action":"name","params":{"query":"..."}}  use the site's search box
"answer": {"from": step_index, "op": "get|first|find|count|min_by|max_by|join", "field": "name", "by": "numeric field for min/max",
           "match_field": "for find: item field to match", "equals": "for find: value to match"}
 get = a field of a read record (or the kv value); list results need first/find/count/min_by/max_by/join.
Rules: each read/list/kv must run on the page kind the previous open/follow landed on. Prefer api actions and
direct opens over clicking through. Use exact names from the map. Use the fewest steps."""


def site_summary(m: dict, hits: list[dict]) -> str:
    cat = {a["name"]: a for a in catalog(m)}
    L = [f"Site {m['site']} (base {m['base_url']})", "Page kinds:"]
    for t in m["templates"]:
        openable = [a for a in cat.values() if a["kind"] == "open" and a["template"] == t["id"]]
        op = ""
        if openable:
            ps = openable[0]["params"]
            op = " OPENABLE" + (f" with params {[p['name'] + ': ' + p['description'] for p in ps]}" if ps else "")
        L.append(f"- {t['id']}{op}: {t.get('purpose', '')} URL {t['patterns'][0]}")
        if t["fields"]:
            L.append("    fields: " + ", ".join(f"{f['name']}{'?' if f.get('optional') else ''}" for f in t["fields"]))
        for l in t["lists"]:
            L.append(f"    list {l['name']}: items have " + ", ".join(f["name"] + (" (TRUNCATED, avoid)" if f.get("truncated") else "") for f in l["fields"]))
        for k in t["kv"]:
            L.append(f"    kv {k['name']}: keys like {k.get('example_keys', [])[:10]}")
        for c in m["connectors"]:
            if c["from"] == t["id"] and c.get("labelled"):
                L.append(f"    connector {c['id']} {c['name']} ({c.get('role')}) → {c['to']}, match by {c.get('match_by')}, e.g. {c.get('sample_texts', [])[:3]}")
    if m.get("site_actions"):
        L.append("Site actions:")
        for a in m["site_actions"]:
            if a.get("blocked"):
                continue  # e.g. the site's bot policy refuses unidentified non-browser clients
            L.append(f"- {a['name']} ({a['kind']}): {a.get('description', '')} params {[p.get('name') for p in a.get('params', [])]}"
                     + (f" returns items with {list(a.get('fields', {}))}" if a["kind"] == "http_json" else ""))
    if hits:
        L.append("Most relevant (lookup): " + ", ".join(h["action"] for h in hits[:6]))
    return "\n".join(L)


def run_script(path: str, timeout=90) -> dict:
    t0 = time.perf_counter()
    try:
        env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
        p = subprocess.run([sys.executable, "-I", path], capture_output=True, text=True, encoding="utf-8",
                           timeout=timeout, env=env)
        line = next((l for l in p.stdout.splitlines() if l.startswith("ATLAS_RESULT ")), None)
        res = json.loads(line[len("ATLAS_RESULT "):]) if line else {"answer": None, "error": (p.stderr or "no result")[-400:]}
    except subprocess.TimeoutExpired:
        res = {"answer": None, "error": f"TIMEOUT after {timeout}s"}
    res["wall_s"] = round(time.perf_counter() - t0, 2)
    return res


def site_of(task: dict) -> str:
    return task.get("site") or urlparse(task["start_url"]).netloc


def solve(task: dict, model: str, max_calls: int = 2) -> dict:
    t0 = time.perf_counter()
    site = site_of(task)
    m = store.get(site)
    out = {"arm": "map", "model": model, "answer": None, "shots": 0, "llm_calls": 0, "usd": 0.0, "llm_s": 0.0,
           "ok_run": False, "scripts": [], "errors": [], "map_version": m and m.get("version")}
    if not m:
        out["errors"].append(f"no active map for {site}")
        out["latency_s"] = round(time.perf_counter() - t0, 2)
        return out
    hits, ms = lookup.search(site, task["task"])
    out["lookup_ms"] = round(ms, 2)
    base = site_summary(m, hits) + f"\n\nTask: {task['task']}\nThe user is on: {task.get('start_url', m['base_url'])}"
    feedback = ""
    while out["llm_calls"] < max_calls:
        r = llm.call(model, PLANNER, base + feedback, max_out=2500, tag=f"plan:{task.get('id', '')}")
        out["llm_calls"] += 1; out["usd"] += r["usd"]; out["llm_s"] += r["latency_s"]
        plan = r["json"] or {}
        out.setdefault("plans", []).append(plan)
        try:
            src, path = generate(m, plan, task["task"], task.get("start_url"))
        except PlanError as e:
            out["errors"].append(f"plan: {e}")
            feedback = f"\n\nYour previous plan {json.dumps(plan)} was rejected: {e}. Fix it."
            continue
        out["scripts"].append(path)
        out["shots"] += 1
        res = run_script(path)
        out["last_run"] = res
        if res.get("answer") not in (None, "", "None", "[]") and not res.get("error"):
            out["answer"], out["ok_run"] = res["answer"], True
            break
        out["errors"].append(f"run: {res.get('error') or 'empty answer'} at {res.get('final_url')}")
        feedback = (f"\n\nYour previous plan {json.dumps(plan)} ran but failed: {res.get('error') or 'empty answer'} "
                    f"(ended at {res.get('final_url')}). Fix the plan.")
    out["usd"] = round(out["usd"], 6)
    out["latency_s"] = round(time.perf_counter() - t0, 2)
    return out
