"""Map a site: crawl → cluster → sub-agents per chunk → verify on held-out pages → store a candidate version →
activate if it passes. Also partial re-map of selected templates (used after a staleness check)."""
from __future__ import annotations

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import agents, cluster, llm, store
from .crawl import crawl
from .sites import SITES

DATA = Path(__file__).resolve().parent.parent / "data"


def _shown(t, pages_by_url):
    inst = [u for u in t["examples"] if u in pages_by_url]
    return inst[:1] + inst[-1:] if len(inst) > 1 else inst[:1]


def map_site(site: str, model: str = "gpt-6.1-sol", recrawl: bool = False, only: list[str] | None = None,
             parent: int | None = None, activate: bool = True, crawl_data: dict | None = None, log=print) -> dict:
    cfg = SITES[site]
    t_start = time.perf_counter()
    spent0 = llm.spent()
    cpath = DATA / f"crawl_{site}.json"
    if crawl_data is None:
        if recrawl or not cpath.exists():
            log(f"crawl {site} …")
            crawl_data = crawl(site, cfg, log=log)
            cpath.write_text(json.dumps(crawl_data), encoding="utf-8")
        else:
            crawl_data = json.loads(cpath.read_text(encoding="utf-8"))
            log(f"using cached crawl {cpath.name}: {len(crawl_data['pages'])} pages")
    t_crawl = time.perf_counter() - t_start
    built = cluster.build(crawl_data)
    templates, connectors = built["templates"], built["connectors"]
    log(f"clustered into {len(templates)} templates, {len(connectors)} connectors")
    pages_by_url = {p["url"]: p for p in crawl_data["pages"]}

    old = store.get(site, parent) if parent else None
    old_by_cluster = {t.get("cluster_id"): t for t in (old or {}).get("templates", [])}
    todo = [t for t in templates if not only or t["id"] in only or old_by_cluster.get(t["id"], {}).get("id") in only]
    keep = [t for t in templates if t not in todo]

    t0 = time.perf_counter()
    labels = agents.label_templates(todo, pages_by_url, connectors, model=model, log=log)
    sa = agents.site_actions(crawl_data, templates, model=model, log=log) if not only else {"actions": (old or {}).get("site_actions", []), "usd": 0, "rejected": []}
    t_label = time.perf_counter() - t0

    t0 = time.perf_counter()

    def ver(t):
        from .verify import verify_template
        return t["id"], verify_template(t, labels[t["id"]]["label"], connectors, _shown(t, pages_by_url), log=log)

    with ThreadPoolExecutor(max_workers=3) as ex:
        verified = dict(ex.map(ver, todo))
    t_verify = time.perf_counter() - t0

    # Assemble. Template ids become the sub-agents' readable names (unique), connectors renamed to match.
    final, used, rename, notes = [], set(), {}, []
    for t in todo:
        lab, v = labels[t["id"]]["label"], verified[t["id"]]
        name = lab["name"] or t["id"]
        n, i = name, 2
        while n in used:
            n, i = f"{name}_{i}", i + 1
        used.add(n)
        rename[t["id"]] = n
        entry = {"id": n, "cluster_id": t["id"], "name": lab["name"], "purpose": lab["purpose"],
                 "patterns": t["patterns"], "regexes": t["regexes"], "examples": t["examples"],
                 "n_instances": t["n_instances"], "fingerprint": t["fingerprint"],
                 "fields": v["fields"], "lists": v["lists"], "kv": v["kv"], "url_params": lab["url_params"],
                 "uncertain": v["notes"], "verified_on": v["verified_on"], "held_out": v["held_out"],
                 "labelled_by": model, "rejected": labels[t["id"]]["rejected"]}
        final.append(entry)
        notes += [f"{n}: {x}" for x in v["notes"]] + [f"{n}: rejected {x}" for x in labels[t["id"]]["rejected"]]
    for t in keep:  # partial re-map: copy unchanged templates from the parent version
        o = old_by_cluster.get(t["id"])
        if o:
            final.append(o); rename[t["id"]] = o["id"]; used.add(o["id"])
    conns = []
    for t in todo:
        for c in verified[t["id"]]["connectors"]:
            conns.append({**c, "from": rename.get(c["from"], c["from"]), "to": rename.get(c["to"], c["to"])})
    for c in (old or {}).get("connectors", []):
        if c["from"] in {rename[t["id"]] for t in keep if t["id"] in rename}:
            conns.append(c)
    final.sort(key=lambda t: -max(cluster.specificity(p) for p in t["patterns"]))
    cost = llm.spent() - spent0
    m = {"schema": "atlas/0.1", "site": site, "base_url": cfg["base_url"], "created_at": store.now(),
         "mapper": {"model": model, "crawl_pages": len(crawl_data["pages"]), "cost_usd": round(cost, 4),
                    "timing_s": {"crawl": round(t_crawl, 1), "label": round(t_label, 1), "verify": round(t_verify, 1)},
                    "partial": only or None},
         "templates": final, "connectors": conns, "site_actions": sa["actions"],
         "probes": [{"input": p.get("input_sel"), "landed": p.get("landed_url"),
                     "endpoints": [r["url"] for r in p.get("typing_requests", []) if "shape" in r]} for p in crawl_data.get("probes", [])]}
    notes += [f"site action rejected: {x}" for x in sa["rejected"]]
    # Gate: every template must have something usable (an element or a connector) to be activated.
    empty = [t["id"] for t in final if not (t["fields"] or t["lists"] or t["kv"]) and not any(c["from"] == t["id"] and c.get("labelled") for c in conns)]
    if empty:
        notes.append(f"templates with nothing usable: {empty}")
    v = store.save(site, m, parent, notes, cost)
    ok = len(empty) < len(final)
    if activate and ok:
        store.activate(site, v, reason="verified" + (f" (partial re-map of {only})" if only else ""))
    log(f"saved {site} v{v} ({'active' if activate and ok else 'candidate'}), {len(final)} templates, "
        f"{sum(len(t['fields']) + len(t['lists']) + len(t['kv']) for t in final)} elements, {len(conns)} connectors, "
        f"{len(m['site_actions'])} site actions, ${cost:.4f}, {len(notes)} notes")
    return {"version": v, "map": m, "notes": notes, "cost": cost, "active": activate and ok}
