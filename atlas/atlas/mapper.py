"""Map a site: crawl → cluster → sub-agents per chunk → verify on held-out pages → store a candidate version →
activate if it passes. Also partial re-map of selected templates (used after a staleness check)."""
from __future__ import annotations

import contextlib
import contextvars
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor

from . import auth, agents, cluster, store
from .crawl import crawl
from .sites import SITES, safe_site_filename

DATA = store.DATA_ROOT / "data"
_DATA_AT_IMPORT = DATA


def _data_dir():
    return DATA if DATA != _DATA_AT_IMPORT else store.data_root() / "data"


def crawl_cache_path(site: str):
    return _data_dir() / f"crawl_{safe_site_filename(site)}.json"


def _shown(t, pages_by_url):
    inst = [u for u in t["examples"] if u in pages_by_url]
    return inst[:1] + inst[-1:] if len(inst) > 1 else inst[:1]


def map_site(site: str, model: str = "gpt-6.1-sol", recrawl: bool = False, only: list[str] | None = None,
             parent: int | None = None, activate: bool = True, crawl_data: dict | None = None, log=print,
             labeller=None, actions=None) -> dict:
    """labeller/actions: swap the two model steps (default agents.label_templates / agents.site_actions), e.g. the
    code-only versions in nollm_map.py, which map a site with zero model calls."""
    scope = contextlib.nullcontext() if "#" in site else auth.anonymous()
    with scope:
        return _map_site_inner(site, model=model, recrawl=recrawl, only=only, parent=parent, activate=activate,
                               crawl_data=crawl_data, log=log, labeller=labeller, actions=actions)


def _map_site_inner(site: str, model: str = "gpt-6.1-sol", recrawl: bool = False, only: list[str] | None = None,
                    parent: int | None = None, activate: bool = True, crawl_data: dict | None = None, log=print,
                    labeller=None, actions=None) -> dict:
    labeller, actions = labeller or agents.label_templates, actions or agents.site_actions
    cfg = SITES[site]
    t_start = time.perf_counter()
    cpath = crawl_cache_path(site)
    if crawl_data is None:
        if recrawl or not cpath.exists():
            log(f"crawl {site} …")
            crawl_data = crawl(site, cfg, log=log)
            store.atomic_write_text(cpath, json.dumps(crawl_data))
        else:
            try:
                crawl_data = json.loads(cpath.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as e:
                log(f"cached crawl {cpath.name} is unreadable ({e}); crawling again")
                crawl_data = crawl(site, cfg, log=log)
                store.atomic_write_text(cpath, json.dumps(crawl_data))
            else:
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
    labels = labeller(todo, pages_by_url, connectors, model=model, log=log)
    sa = actions(crawl_data, templates, model=model, log=log) if not only else {"actions": (old or {}).get("site_actions", []), "usd": 0, "rejected": []}
    t_label = time.perf_counter() - t0

    t0 = time.perf_counter()

    def ver(t):
        from .verify import verify_template
        return t["id"], verify_template(t, labels[t["id"]]["label"], connectors, _shown(t, pages_by_url), log=log)

    with ThreadPoolExecutor(max_workers=3) as ex:
        futures = [ex.submit(contextvars.copy_context().run, ver, t) for t in todo]
        verified = dict(f.result() for f in futures)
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
            final.append(o)
            rename[t["id"]] = o["id"]
            used.add(o["id"])
    conns = []
    for t in todo:
        for c in verified[t["id"]]["connectors"]:
            conns.append({**c, "from": rename.get(c["from"], c["from"]), "to": rename.get(c["to"], c["to"])})
    final_ids = {t["id"] for t in final}
    copied_from = {rename[t["id"]] for t in keep if t["id"] in rename}
    old_cluster_by_id = {t["id"]: t.get("cluster_id") for t in (old or {}).get("templates", [])}
    seen_conn = {(c["from"], c["to"], c.get("link_sel")) for c in conns}
    for c in (old or {}).get("connectors", []):
        if c["from"] not in copied_from:
            continue
        to = c["to"] if c["to"] in final_ids else rename.get(old_cluster_by_id.get(c["to"]))
        if not to or to not in final_ids:
            continue  # a copied connector must never point at a template absent from this version
        cc = {**c, "to": to}
        key = (cc["from"], cc["to"], cc.get("link_sel"))
        if key not in seen_conn:
            seen_conn.add(key)
            conns.append(cc)
    final.sort(key=lambda t: -max(cluster.specificity(p) for p in t["patterns"]))
    # Sum this run's own calls (a ledger delta would include other processes running at the same time).
    cost = sum(labels[t["id"]]["usd"] for t in todo) + sa.get("usd", 0.0)
    allow_re, deny_re = re.compile(cfg["allow"]), re.compile(cfg["deny"])

    def probe_row(p):
        landed = p.get("landed_url")
        if landed and (not allow_re.search(landed) or deny_re.search(landed)):
            landed = None
        return {"input": p.get("input_sel"), "landed": landed,
                "endpoints": [r["url"] for r in p.get("typing_requests", []) if "shape" in r]}

    m = {"schema": "atlas/0.1", "site": site, "base_url": cfg["base_url"], "created_at": store.now(),
         **({"auth": {"state": auth.split(site)[1], "private": True}} if auth.SEP in site else {}),
         "mapper": {"model": model, "crawl_pages": len(crawl_data["pages"]), "cost_usd": round(cost, 4),
                    "timing_s": {"crawl": round(t_crawl, 1), "label": round(t_label, 1), "verify": round(t_verify, 1)},
                    "partial": only or None},
         "templates": final, "connectors": conns, "site_actions": sa["actions"],
         "probes": [probe_row(p) for p in crawl_data.get("probes", [])]}
    m["pages"], m["links"] = page_index(crawl_data, cfg, final)
    assign_forms(m, pages_by_url)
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


def page_index(crawl_data, cfg, templates):
    """Instance-level index: every crawled page (title, h1, headings) and every in-site link seen (anchor texts),
    even pages never visited. This is what lets a nav task open a deep page in one shot."""
    import re as _re
    from .codegen import classify
    allow, deny = _re.compile(cfg["allow"]), _re.compile(cfg["deny"])
    m_stub = {"site": crawl_data["site"], "templates": templates}
    pages, seen = [], set()
    for p in crawl_data["pages"]:
        if p.get("status") != 200:
            continue
        t = classify(m_stub, p["url"])
        pages.append({"url": p["url"], "title": p.get("title", "")[:120],
                      "h1": next((h["text"] for h in p.get("headings", []) if h["tag"] == "h1"), "")[:120],
                      "headings": [h["text"][:60] for h in p.get("headings", [])[:10]],
                      "template": t["id"] if t else None})
        seen.add(p["url"])
    links = {}
    for p in crawl_data["pages"]:
        for g in p.get("link_groups", []):
            for h, txt in zip(g["hrefs"], g["texts"]):
                h = h.split("#")[0]
                if h in seen or not allow.search(h) or deny.search(h):
                    continue
                e = links.setdefault(h, {"url": h, "texts": []})
                if txt and txt not in e["texts"] and len(e["texts"]) < 3:
                    e["texts"].append(txt[:60])
    return pages, list(links.values())[:5000]


def _css_string(value) -> str:
    """Escape a string for use inside a double-quoted CSS attribute selector value."""
    out = str(value).replace("\\", "\\\\").replace('"', '\\"')
    return "".join(ch if ord(ch) >= 32 else f"\\{ord(ch):x} " for ch in out)


def template_forms(digest):
    if not digest:
        return []
    out = []
    for i, f in enumerate(digest.get("forms", [])):
        fields, used = {}, set()
        for inp in f["inputs"]:
            if inp["type"] in ("submit", "button", "image", "reset"):
                continue
            key = (inp.get("label") or inp.get("placeholder") or inp.get("aria") or inp.get("name") or inp.get("id") or inp["type"]).strip()[:40]
            if inp["type"] in ("radio", "checkbox") and inp.get("value"):
                key = f"{key} [{inp['value']}]" if inp.get("label") != inp.get("value") else key
            k, n = key, 2
            while k in used:
                k, n = f"{key} #{n}", n + 1
            used.add(k)
            # [name=...] is unique where the digest's class chain is not (two selects with the same classes)
            sel = f'{f["sel"]} [name="{_css_string(inp["name"])}"]' if inp.get("name") and inp["type"] not in ("radio",) else inp["sel"]
            if inp["type"] == "radio" and inp.get("name") and inp.get("value"):
                sel = f'{f["sel"]} [name="{_css_string(inp["name"])}"][value="{_css_string(inp["value"])}"]'
            fields[k] = {"selector": sel, "type": inp["type"], "name": inp.get("name"), "options": inp.get("options")}
        if fields:
            out.append({"id": f"F{i + 1}", "selector": f["sel"], "method": f["method"], "action": f["action"],
                        "fields": fields, "submit": f.get("submit"), "submit_text": f.get("submit_text")})
    return out


def assign_forms(m, pages_by_url):
    """Forms per PAGE (pages of one template can carry different forms on small sites) and per template (union),
    with site-wide unique ids F1..Fn. Code only; forms are never submitted while mapping."""
    n, by_sig = 0, {}

    def ident(f):
        nonlocal n
        sig = (f["selector"], tuple(sorted(f["fields"])))
        if sig not in by_sig:
            n += 1
            by_sig[sig] = f"F{n}"
        return {**f, "id": by_sig[sig]}

    for p in m.get("pages", []):
        p["forms"] = [ident(f) for f in template_forms(pages_by_url.get(p["url"]))]
    for t in m["templates"]:
        seen, forms = set(), []
        for u in t["examples"]:
            for f in template_forms(pages_by_url.get(u)):
                f = ident(f)
                if f["id"] not in seen:
                    seen.add(f["id"])
                    forms.append(f)
        t["forms"] = forms


def map_signed_in(site: str, state: str, model: str = "gpt-6.1-sol", cfg_over: dict | None = None, **kw) -> dict:
    """A separate map for a login state (signed-in pages differ). Stored under "<site>#<state>", crawled,
    verified and later run with that state's cookies; logout/destructive links are never followed.
    cfg_over: e.g. {"base_url": ".../dashboard", "seeds": [...]} when the signed-in start page differs."""
    key = auth.keyed(site, state)
    SITES[key] = {**auth.signed_in_config(SITES[site]), **(cfg_over or {})}
    with auth.signed_in(key):
        return map_site(key, model=model, **kw)
