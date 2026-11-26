"""Sub-agents: one model call per chunk (template), run in parallel. Models only NAME and CHOOSE; every selector they
return must be a candidate id the browser produced. Code enforces this and drops anything else."""
from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor

from . import llm

SYSTEM_TEMPLATE = """You label one page template of a website for a browser-automation map.
You are given candidate elements with ids (S1, S2, ...). You may ONLY refer to elements by these ids; never write CSS.
Be generous: include EVERY value a user might ask about on this kind of page (titles, prices, ratings, counts,
dates, availability, descriptions, categories, summaries), and every list and key-value table with real content. Prefer elements present on all instances
("seen" = k/n): an element seen on only one instance may be specific to that page and will break on others.
Do not pick page chrome (menus, toolbars, footers, language lists) unless it is the page's purpose.
Return JSON:
{"name": "short_snake_case name for this kind of page",
 "purpose": "one sentence: what this page is",
 "fields": [{"name": "snake_case", "sid": "S3", "attr": "text|title|href|class|alt", "description": "what it holds"}],
 "lists": [{"name": "snake_case plural", "sid": "S10", "description": "...",
            "fields": [{"name": "snake_case", "sid": "S11", "attr": "text|title|href|class|alt"}]}],
 "kv": [{"name": "snake_case", "sid": "S20", "description": "...", "example_keys": ["..."]}],
 "connectors": [{"id": "C3", "name": "snake_case verb phrase e.g. open_book", "description": "...",
                 "role": "navigate|next_page", "match_by": "text|title"}],
 "url_params": [{"slot": "p", "meaning": "...", "derivable_from_user_input": true|false,
                 "transform": "none|spaces_to_underscores|lowercase_hyphens"}],
 "uncertain": ["anything you are unsure about"]}
Rules: list fields' sids must be listed under that list's candidate group. A "class" attr is for values held in
a class name (e.g. star ratings shown as class="star-rating Three"). Prefer the page's own element over one inside
an optional strip (e.g. "recently viewed"): check "seen" counts. Use at most 14 fields, 5 lists, 3 kv. Connectors: only ids given. A url slot is
derivable only if a user could construct it from plain words (e.g. an article title), not opaque ids/slugs."""

SYSTEM_SITE = """You define entry-point actions for a website map: searches and data endpoints.
You are given GET forms and JSON requests observed under the page while typing in a search box.
Return JSON: {"actions": [
 {"name": "snake_case", "kind": "http_json", "description": "...", "endpoint": "E1",
  "url_template": "the endpoint URL with {param} slots", "params": [{"name": "query", "description": "...", "default": null}],
  "items_path": "key of the result list in the JSON, e.g. pages", "fields": {"out_name": "json_key_in_each_item"}},
 {"name": "snake_case", "kind": "form", "description": "...", "form": "F1", "input": "F1.i0",
  "params": [{"name": "query", "description": "..."}], "lands_on": "what page the submit lands on"}]}
Only use endpoint ids, form ids and keys that are shown. Skip analytics/config endpoints."""


def _cut(s, n):
    s = s or ""
    return s if len(s) <= n else s[:n] + "…"


def build_chunk(t: dict, pages_by_url: dict, connectors: list[dict]) -> tuple[str, dict]:
    """Prompt text for one template + the id→candidate table used to validate the answer."""
    inst = [pages_by_url[u] for u in t["examples"] if u in pages_by_url]
    shown = inst[:1] + inst[-1:] if len(inst) > 1 else inst[:1]
    n = len(inst)
    cands: dict[str, dict] = {}
    by_sel: dict[tuple, str] = {}

    def seen(kind, sel, rel=None):
        k = 0
        for p in inst:
            if kind == "group" and any(g["item_sel"] == sel for g in p["item_groups"] + p.get("heading_groups", [])):
                k += 1
            elif kind == "field" and rel is None and any(g["item_sel"] == sel for g in p.get("heading_groups", [])):
                k += 1
            elif kind == "field" and any(g["item_sel"] == sel and any(f["rel"] == rel for f in g["fields"]) for g in p["item_groups"]):
                k += 1
            elif kind == "kv" and any(x["sel"] == sel for x in p["kv_tables"]):
                k += 1
            elif kind == "leaf" and any(x["sel"] == sel for x in p["text_leaves"]):
                k += 1
        return f"{k}/{n}"

    def sid(kind, sel, rel=None, **extra):
        key = (kind, sel, rel)
        if key not in by_sel:
            i = f"S{len(cands) + 1}"
            by_sel[key] = i
            cands[i] = {"kind": kind, "sel": sel, "rel": rel, "seen": seen(kind, sel, rel), **extra}
        return by_sel[key]

    lines = [f"Template patterns: {t['patterns']}  ({n} instances crawled)",
             f"Example URLs: {t['examples'][:4]}"]
    for p in shown:
        lines.append(f"\n=== Instance {p['url']}\nTitle: {_cut(p['title'], 90)}")
        lines.append("Headings: " + " | ".join(_cut(h["text"], 50) for h in p["headings"][:8]))
        for g in p["item_groups"][:8]:
            gi = sid("group", g["item_sel"], count=g["count"])
            lines.append(f"[{gi}] LIST of {g['count']} items (seen {cands[gi]['seen']}): e.g. \"{_cut(g['sample_text'], 70)}\" / \"{_cut(g['second_text'], 40)}\"")
            for f in g["fields"][:7]:
                fi = sid("field", g["item_sel"], f["rel"], group=gi)
                bits = [f"text=\"{_cut(f['text'], 40)}\""] + [f"{a}=\"{_cut(str(f[a]), 40)}\"" for a in ("title", "href", "cls") if f.get(a)]
                lines.append(f"    [{fi}] field of {gi} <{f['tag']}> " + " ".join(bits))
        for hg in p.get("heading_groups", [])[:2]:
            gi = sid("group", hg["item_sel"], count=hg["count"])
            fi = sid("field", hg["item_sel"], None, group=gi)
            lines.append(f"[{gi}] LIST of {hg['count']} section headings: {hg['samples']}")
            lines.append(f"    [{fi}] field of {gi}: the heading text itself")
        for kv in p["kv_tables"][:3]:
            ki = sid("kv", kv["sel"], rows=kv["n_rows"])
            lines.append(f"[{ki}] KEY-VALUE table, {kv['n_rows']} rows (seen {cands[ki]['seen']}): " +
                         "; ".join(f"{a}: {_cut(b, 30)}" for a, b in kv["rows"][:8]))
        for lf in p["text_leaves"][:28]:
            li = sid("leaf", lf["sel"])
            extra = f" class=\"{lf['cls']}\"" if lf.get("cls") else ""
            lines.append(f"[{li}] text (seen {cands[li]['seen']}){extra}: \"{_cut(lf['text'], 70)}\"")
    outs = [c for c in connectors if c["from"] == t["id"]]
    if outs:
        lines.append("\nOutgoing links to other page kinds:")
        for c in outs:
            lines.append(f"[{c['id']}] → template '{c['to']}' via {c['links_per_page']} links/page, e.g. {[_cut(x, 30) for x in c['sample_texts'][:3]]}")
    slots = sorted(set(re.findall(r"\{(\w+)\}", " ".join(t["patterns"]))))
    if slots:
        lines.append(f"\nURL slots: {slots} (pattern {t['patterns'][0]})")
    return "\n".join(lines), cands


def validate_template(ans: dict, cands: dict, conn_ids: set, slots: set) -> tuple[dict, list[str]]:
    """Keep only what refers to real candidates. Returns (clean, rejected-notes)."""
    rej = []
    out = {"name": re.sub(r"[^a-z0-9_]", "_", str(ans.get("name") or "page").lower())[:40],
           "purpose": str(ans.get("purpose") or "")[:300], "fields": [], "lists": [], "kv": [], "connectors": [],
           "url_params": [], "uncertain": [str(x)[:200] for x in (ans.get("uncertain") or [])][:6]}
    names = set()
    for f in ans.get("fields") or []:
        if not isinstance(f, dict):
            rej.append("field entry is not an object")
            continue
        c = cands.get(f.get("sid"))
        if not c or c["kind"] not in ("leaf",):
            rej.append(f"field {f.get('name')}: {f.get('sid')} is not a text candidate")
            continue
        nm = re.sub(r"[^a-z0-9_]", "_", str(f.get("name", "")).lower())
        if not nm or nm in names:
            continue
        names.add(nm)
        out["fields"].append({"name": nm, "selector": c["sel"], "attr": f.get("attr") if f.get("attr") in ("text", "title", "href", "class", "alt") else "text",
                              "description": str(f.get("description", ""))[:160], "seen": c["seen"]})
    for lst in ans.get("lists") or []:
        if not isinstance(lst, dict):
            rej.append("list entry is not an object")
            continue
        c = cands.get(lst.get("sid"))
        if not c or c["kind"] != "group":
            rej.append(f"list {lst.get('name')}: {lst.get('sid')} is not a list candidate")
            continue
        fields = []
        for f in lst.get("fields") or []:
            if not isinstance(f, dict):
                rej.append("list field entry is not an object")
                continue
            fc = cands.get(f.get("sid"))
            if not fc or fc["kind"] != "field" or fc["sel"] != c["sel"]:
                rej.append(f"list field {f.get('name')}: {f.get('sid')} not in {lst.get('sid')}")
                continue
            fields.append({"name": re.sub(r"[^a-z0-9_]", "_", str(f.get("name", "")).lower()), "rel": fc["rel"],
                           "attr": f.get("attr") if f.get("attr") in ("text", "title", "href", "class", "alt") else "text"})
        out["lists"].append({"name": re.sub(r"[^a-z0-9_]", "_", str(lst.get("name", "items")).lower()), "item_selector": c["sel"],
                             "description": str(lst.get("description", ""))[:160], "fields": fields, "seen": c["seen"]})
    for k in ans.get("kv") or []:
        if not isinstance(k, dict):
            rej.append("kv entry is not an object")
            continue
        c = cands.get(k.get("sid"))
        if not c or c["kind"] != "kv":
            rej.append(f"kv {k.get('name')}: {k.get('sid')} is not a key-value candidate")
            continue
        out["kv"].append({"name": re.sub(r"[^a-z0-9_]", "_", str(k.get("name", "info")).lower()), "selector": c["sel"],
                          "description": str(k.get("description", ""))[:160], "example_keys": (k.get("example_keys") or [])[:12], "seen": c["seen"]})
    for cn in ans.get("connectors") or []:
        if not isinstance(cn, dict):
            rej.append("connector entry is not an object")
            continue
        if cn.get("id") not in conn_ids:
            rej.append(f"connector {cn.get('id')} unknown")
            continue
        out["connectors"].append({"id": cn["id"], "name": re.sub(r"[^a-z0-9_]", "_", str(cn.get("name", "follow")).lower()),
                                  "description": str(cn.get("description", ""))[:160],
                                  "role": cn.get("role") if cn.get("role") in ("navigate", "next_page") else "navigate",
                                  "match_by": cn.get("match_by") if cn.get("match_by") in ("text", "title") else "text"})
    for u in ans.get("url_params") or []:
        if not isinstance(u, dict):
            continue
        if u.get("slot") in slots:
            out["url_params"].append({"slot": u["slot"], "meaning": str(u.get("meaning", ""))[:120],
                                      "derivable": bool(u.get("derivable_from_user_input")),
                                      "transform": u.get("transform") if u.get("transform") in ("none", "spaces_to_underscores", "lowercase_hyphens") else "none"})
    return out, rej


def label_templates(templates, pages_by_url, connectors, model="gpt-6.1-sol", workers=8, log=print) -> dict:
    def one(t):
        prompt, cands = build_chunk(t, pages_by_url, connectors)
        slots = set(re.findall(r"\{(\w+)\}", " ".join(t["patterns"])))
        r = llm.call(model, SYSTEM_TEMPLATE, prompt, max_out=5000, tag=f"label:{t['id']}")
        clean, rej = validate_template(r["json"] or {}, cands, {c["id"] for c in connectors if c["from"] == t["id"]}, slots)
        return t["id"], {"label": clean, "rejected": rej, "usd": r["usd"], "latency_s": r["latency_s"],
                         "prompt_chars": len(prompt), "n_candidates": len(cands)}

    out = {}
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for tid, res in ex.map(one, templates):
            out[tid] = res
            log(f"  sub-agent {tid:<28} {model}: {len(res['label']['fields'])} fields, {len(res['label']['lists'])} lists, "
                f"{len(res['label']['kv'])} kv, {len(res['label']['connectors'])} connectors, rejected {len(res['rejected'])}, "
                f"${res['usd']:.4f}, {res['latency_s']:.1f}s")
    return out


def site_actions(crawl: dict, templates, model="gpt-6.1-sol", log=print) -> dict:
    """Entry actions from GET forms and from JSON endpoints seen while typing in a search box."""
    forms, eps, lines = {}, {}, []
    first = crawl["pages"][0] if crawl["pages"] else None
    if first:
        for i, f in enumerate([f for f in first["forms"] if f["method"] == "get"][:3]):
            fid = f"F{i + 1}"
            forms[fid] = f
            ins = [x for x in f["inputs"] if x["type"] in ("text", "search")]
            lines.append(f"[{fid}] GET form action={f['action']!r} inputs: " +
                         ", ".join(f"[{fid}.i{j}] name={x['name']!r} placeholder={x['placeholder']!r}" for j, x in enumerate(ins)))
    for p in crawl.get("probes", []):
        for r in p.get("typing_requests", []):
            if "shape" not in r:
                continue
            eid = f"E{len(eps) + 1}"
            eps[eid] = r
            lines.append(f"[{eid}] {r['method']} {r['url']} (typed {p['term']!r} into {p['input_sel']})\n     sample: {json.dumps(r.get('sample'))[:600]}")
    if not lines:
        return {"actions": [], "usd": 0.0, "rejected": []}
    r = llm.call(model, SYSTEM_SITE, "\n".join(lines), max_out=3000, tag="site_actions")
    acts, rej = [], []
    for a in (r["json"] or {}).get("actions", []):
        name = re.sub(r"[^a-z0-9_]", "_", str(a.get("name", "")).lower())
        if a.get("kind") == "http_json":
            e = eps.get(a.get("endpoint"))
            if not e:
                rej.append(f"{name}: unknown endpoint")
                continue
            base = e["url"].split("?")[0]
            ut = str(a.get("url_template", ""))
            if not ut.startswith(base):
                rej.append(f"{name}: url_template {ut} does not match endpoint {base}")
                continue
            sample = e.get("sample") or {}
            ip = a.get("items_path")
            items = sample.get(ip) if isinstance(sample, dict) else None
            if not isinstance(items, list) or not items:
                rej.append(f"{name}: items_path {ip} not a list in sample")
                continue
            fields = {k: v for k, v in (a.get("fields") or {}).items() if isinstance(items[0], dict) and v in items[0]}
            acts.append({"name": name, "kind": "http_json", "description": str(a.get("description", ""))[:200],
                         "url_template": ut, "params": a.get("params") or [], "items_path": ip, "fields": fields,
                         "endpoint_shape": e.get("shape")})
        elif a.get("kind") == "form":
            f = forms.get(a.get("form"))
            if not f:
                rej.append(f"{name}: unknown form")
                continue
            ins = [x for x in f["inputs"] if x["type"] in ("text", "search")]
            try:
                inp = ins[int(str(a.get("input", "")).split(".i")[-1])]
            except Exception:
                rej.append(f"{name}: unknown input")
                continue
            acts.append({"name": name, "kind": "form", "description": str(a.get("description", ""))[:200],
                         "form_selector": f["sel"], "input_selector": inp["sel"], "params": a.get("params") or [],
                         "lands_on": str(a.get("lands_on", ""))[:120]})
    log(f"  site-action agent {model}: {len(acts)} actions, rejected {rej}, ${r['usd']:.4f}")
    return {"actions": acts, "usd": r["usd"], "rejected": rej}
