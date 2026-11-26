"""Mapping-model ablation: the SAME cached crawl labelled by each model, stored in separate DBs.
Usage: python eval/ablation_map.py <model>   (sets ATLAS_DB / ATLAS_EXPORT itself)"""
import json
import os
import sys
import time


def main() -> None:
    model = sys.argv[1]
    os.environ["ATLAS_DB"] = f"data/ablation_{model}.db"
    os.environ["ATLAS_EXPORT"] = f"maps_ablation/{model}"
    sys.path.insert(0, ".")
    from atlas.mapper import map_site

    rows = []
    for site in ("books.toscrape.com", "en.wikipedia.org"):
        t0 = time.perf_counter()
        r = map_site(site, model=model, log=lambda *a: None)
        m = r["map"]
        els = [(k, x) for t in m["templates"] for k in ("fields", "lists", "kv") for x in t[k]]
        rows.append({
            "model": model, "site": site, "version": r["version"], "cost_usd": round(r["cost"], 4),
            "wall_s": round(time.perf_counter() - t0, 1), "label_s": m["mapper"]["timing_s"]["label"],
            "templates": len(m["templates"]), "elements_kept": len(els),
            "mean_stability": round(sum(x["stability"] for _, x in els) / max(1, len(els)), 3),
            "rejected_by_code": sum(len(t.get("rejected", [])) for t in m["templates"]),
            "dropped_in_verify": sum(1 for n in r["notes"] if "dropped" in n),
            "relaxed_in_verify": sum(1 for n in r["notes"] if "relaxed" in n),
            "value_tokens_fixed": sum(1 for n in r["notes"] if "values, not structure" in n),
            "labelled_connectors": sum(1 for c in m["connectors"] if c.get("labelled")),
            "site_actions": len(m["site_actions"]),
        })
        print(json.dumps(rows[-1]), flush=True)
    with open("eval/results/ablation_map.jsonl", "a", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")


if __name__ == "__main__":
    main()
