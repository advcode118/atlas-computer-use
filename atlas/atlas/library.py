"""Script library built at MAPPING time: verified, parameterised scripts before any user task arrives.

Why: on dev3 (Sol, 20 Nov) a first-seen task costs a full write (median 19 s, p90 56 s) while a task that matches a
saved shape costs match + run + verify (about 10 s). A library built when the site is mapped turns first-seen tasks
into shape reuses, when one fits. The mapping cost is paid once per site.

Blind to tasks by construction: the proposer sees only the map (page kinds, fields, lists, site actions, page
titles and link texts from the crawl), never task text. Each proposed shape comes with an example task whose slot
values must appear in the map; it then goes through the normal write -> code checks -> verifier path
(solve_script), and only a verified script is filed. Nothing here is trusted more than a normal first write.

python -m atlas.library build <site> [--k 6] [--model gpt-6.1-sol]
"""
from __future__ import annotations

import argparse
import json
import time

from . import llm, store

PROPOSER = """You prepare a library of reusable browser scripts for ONE website before any user arrives. You see
the site's map: page kinds, the fields and lists found on them, site search and forms, and real page titles and
link texts from a crawl. Propose the question kinds users of this site most likely ask. Return JSON
{"shapes": [{"shape": "...", "example_task": "...", "params": {"slot": "value"}}]}.
Each question kind must have ONE short answer or ONE target page:
- either "return ONE value copied from the page" (a name, number, date, version, code, price, size), or
  "open ONE page and end on it". Never lists, outlines, summaries, checklists or "all X".
- It has a slot that picks ONE item among many items of the same kind (a page, entry, product, command, section,
  character, search term), so the same script serves other items. Prefer page kinds with many pages.
- shape: one line with slots in braces, e.g. "price of the book {title} on its product page".
- example_task: a concrete task a user could type, using a real item from the map. One site only; no sign-in;
  never submit a form that buys or posts.
- params: the slot values used in example_task, each copied verbatim from it AND present in the map.
- At most K shapes, the most useful first."""


def site_summary(m: dict, limit: int = 7000) -> str:
    L = [f"Site {m['site']} (base {m['base_url']})", "Page kinds:"]
    ts = sorted(m.get("templates", []), key=lambda t: -int(t.get("n_instances") or 1))[:30]  # biggest kinds first
    for t in ts:
        flds = ", ".join(f"{f['name']} ({(f.get('description') or '')[:35]})" for f in t.get("fields", [])[:4])
        lists = ", ".join(lst["name"] for lst in t.get("lists", [])[:4])
        L.append(f"- {t['id']}: {(t.get('purpose') or '')[:120]} | URL {t['patterns'][0]} | {t.get('n_instances', '?')} pages"
                 + (f" | fields: {flds}" if flds else "") + (f" | lists: {lists}" if lists else ""))
    acts = [a for a in m.get("site_actions", []) if not a.get("blocked")]
    if acts:
        L.append("Site search and forms:")
        L += [f"- {a['name']} ({a['kind']}): {(a.get('description') or '')[:100]}" for a in acts[:8]]
    pages = m.get("pages", [])
    if pages:
        L.append("Crawled pages (title / main heading):")
        L += [f"- {p['url']} :: {(p.get('h1') or p.get('title') or '')[:90]}" for p in pages[:40]]
    links = m.get("links", [])
    if links:
        L.append("Link texts seen:")
        L.append("; ".join(" / ".join(lnk["texts"])[:60] for lnk in links[:80]))
    return "\n".join(L)[:limit]


def _in_map(value: str, blob: str) -> bool:
    return " ".join(value.split()).casefold() in blob


def propose(m: dict, model: str, k: int) -> tuple[list[dict], dict]:
    r = llm.call(model, PROPOSER.replace("At most K", f"At most {k}"), site_summary(m), max_out=3000,
                 tag=f"library:{m['site']}")
    shapes = ((r["json"] or {}).get("shapes") or [])[:k] if isinstance(r["json"], dict) else []
    blob = " ".join(json.dumps(m, ensure_ascii=False).split()).casefold()
    ok = []
    for s in shapes:
        task = s.get("example_task") or ""
        params = s.get("params") if isinstance(s.get("params"), dict) else {}
        if task and all(isinstance(v, str) and v and v.casefold() in task.casefold() and _in_map(v, blob)
                        for v in params.values()):
            ok.append({"shape": s.get("shape", ""), "task": task, "params": params})
    return ok, r


def build(site: str, model: str = "gpt-6.1-sol", k: int = 6) -> dict:
    """Propose, then write + verify each example through solve_script. Returns a report with timings."""
    from .scriptgen import solve_script
    t0 = time.perf_counter()
    m = store.get(site)
    if not m:
        return {"site": site, "error": "no active map"}
    shapes, r = propose(m, model, k)
    rep = {"site": site, "proposed": len(shapes), "propose_s": r["latency_s"], "usd": r["usd"], "rows": []}
    for s in shapes:
        task = {"id": f"library:{site}", "site": site, "start_url": m["base_url"], "task": s["task"]}
        out = solve_script(task, model, reuse=True, legacy=False)
        rep["usd"] += out["usd"]
        rep["rows"].append({"task": s["task"], "shape": out.get("shape"), "verified": out["verified"],
                            "reuse": out.get("reuse"), "calls": out["llm_calls"], "s": out["latency_s"],
                            "usd": out["usd"], "error": (out["errors"] or [""])[-1][:160]})
    rep["filed"] = sum(r["verified"] and r["reuse"] is None for r in rep["rows"])
    rep["usd"] = round(rep["usd"], 4)
    rep["build_s"] = round(time.perf_counter() - t0, 1)
    return rep


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["build", "show"])
    ap.add_argument("site")
    ap.add_argument("--k", type=int, default=6)
    ap.add_argument("--model", default="gpt-6.1-sol")
    a = ap.parse_args()
    if a.cmd == "show":
        print(site_summary(store.get(a.site)))
        return
    print(json.dumps(build(a.site, a.model, a.k), indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
