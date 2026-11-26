"""Map every dev3 site once (first visit). Config comes only from the tasks' START URLs (no task text, no answers).
Usage: python eval/map_dev3.py [--sites a,b] [--model gpt-6.1-sol] [--max-pages 60] [--workers 3]"""
import argparse
import json
import os
import subprocess
import sys
import time
import traceback
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))


def dev3_sites():
    from eval.dev3 import load_tasks
    by = defaultdict(list)
    for t in load_tasks():
        by[t["site"]].append(t["start_url"])
    return by


def map_one(site, seeds, model, max_pages):
    from atlas.sites import auto_config, register
    from atlas.mapper import map_site
    cfg = auto_config(seeds[0], max_pages=max_pages)
    cfg["seeds"] = list(dict.fromkeys(seeds))
    cfg["per_shape"] = 25
    register(site, cfg)
    t0 = time.perf_counter()
    r = map_site(site, model=model, recrawl=True, log=lambda *a: None)
    m = r["map"]
    return {"site": site, "version": r["version"], "active": r["active"], "cost_usd": round(r["cost"], 4),
            "wall_s": round(time.perf_counter() - t0, 1), "pages": m["mapper"]["crawl_pages"],
            "templates": len(m["templates"]), "elements": sum(len(t["fields"]) + len(t["lists"]) + len(t["kv"]) for t in m["templates"]),
            "forms": sum(len(t.get("forms", [])) for t in m["templates"]), "index_pages": len(m.get("pages", [])),
            "index_links": len(m.get("links", [])), "site_actions": [a["name"] for a in m["site_actions"]],
            "probes": [(p["input"], p["landed"]) for p in m.get("probes", [])][:3]}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--sites")
    ap.add_argument("--model", default="gpt-6.1-sol")
    ap.add_argument("--max-pages", type=int, default=60)
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--one")  # internal: map one site in this process
    a = ap.parse_args()
    by = dev3_sites()
    if a.one:
        try:
            print("RESULT " + json.dumps(map_one(a.one, by[a.one], a.model, a.max_pages)), flush=True)
        except Exception as e:
            traceback.print_exc()
            print("RESULT " + json.dumps({"site": a.one, "error": f"{type(e).__name__}: {e}"[:300]}), flush=True)
        sys.exit(0)
    sites = a.sites.split(",") if a.sites else sorted(by)
    out = HERE / "results" / "dev3_maps.jsonl"
    running, todo = [], list(sites)
    while todo or running:
        while todo and len(running) < a.workers:
            s = todo.pop(0)
            log_dir = HERE / "results" / "dev3_maplogs"
            log_dir.mkdir(parents=True, exist_ok=True)
            log = open(log_dir / f"{s}.log", "w", encoding="utf-8")
            running.append((s, subprocess.Popen([sys.executable, __file__, "--one", s, "--model", a.model, "--max-pages", str(a.max_pages)],
                                                stdout=subprocess.PIPE, stderr=log, text=True, encoding="utf-8",
                                                env={**os.environ, "PYTHONIOENCODING": "utf-8"})))
        for s, p in list(running):
            if p.poll() is not None:
                line = next((line for line in p.stdout.read().splitlines() if line.startswith("RESULT ")), None)
                res = json.loads(line[7:]) if line else {"site": s, "error": "no result"}
                print(json.dumps(res), flush=True)
                with open(out, "a", encoding="utf-8") as f:
                    f.write(json.dumps(res) + "\n")
                running.remove((s, p))
        time.sleep(2)
