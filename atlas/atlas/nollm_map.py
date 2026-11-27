"""Zero-model mapping: the same crawl -> cluster -> verify -> store pipeline as mapper.map_site, with the two model
steps replaced by code. Template labelling takes every candidate the crawler produced (verify.py then drops what does
not hold on held-out pages) and names it from ids / classes / tags; site actions come from GET search forms and
same-site JSON endpoints seen while probing. Any model call during mapping raises.

Usage (separate store!):
  ATLAS_DB=data/nollm.db ATLAS_EXPORT=maps_nollm python -m atlas.nollm_map commonmark.org ffmpeg.org ...
Writes one row per site to eval/results/nollm_maps.jsonl."""
from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path
from urllib.parse import quote_plus, urlparse

from . import agents, llm, mapper, store
from .sites import registrable

MODEL_TAG = "none (deterministic)"
MAX_FIELDS, MAX_LISTS, MAX_KV = 14, 5, 3
SENSITIVE_CONTROL = re.compile(
    r"\b(password|passwd|passphrase|credential|secret|token|otp|2fa|auth|authentication|authorization|login|api key|apikey)\b")
FILTER_CONTROL = re.compile(
    r"\b(filter|category|categories|type|kind|genre|brand|department|topic|tag|size|colour|color|availability|rating)\b")
SORT_CONTROL = re.compile(r"\b(sort|order|ordering|sort by|order by)\b")
SORT_OPTIONS = re.compile(r"\b(low to high|high to low|newest|oldest|relevance|best selling|price ascending|price descending)\b")


def _camel_spaced(value) -> str:
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", str(value or ""))


def _words(*parts) -> str:
    return re.sub(r"[^a-z0-9]+", " ", " ".join(_camel_spaced(p) for p in parts).lower()).strip()


def _control_param(control: dict, role: str) -> str:
    raw = control.get("name") or control.get("id") or control.get("label") or control.get("aria") or role
    return _slug(_camel_spaced(raw), role)


def _select_control_role(control: dict) -> str | None:
    """Classify a captured standalone select as a filter or sort control; other inputs stay form/widget concerns."""
    hint = _words(control.get("label"), control.get("aria"), control.get("name"), control.get("id"), control.get("cls"))
    if SENSITIVE_CONTROL.search(hint):
        return None
    options = _words(*(o.get("label", "") for o in control.get("options", [])))
    if SORT_CONTROL.search(hint) or SORT_OPTIONS.search(options):
        return "sort"
    if FILTER_CONTROL.search(hint + " " + options):
        return "filter"
    return None


def _slug(s: str, default: str = "x") -> str:
    s = re.sub(r"[^a-z0-9]+", "_", (s or "").lower()).strip("_")[:30]
    return s or default


def _name_of(sel: str, tag_hint: str = "") -> str:
    """Name an element from its selector's last compound: #id, else the most specific class, else the tag."""
    last = (sel or "").split(" ")[-1]
    m = re.search(r"#([\w-]+)", last)
    if m:
        return _slug(m.group(1))
    classes = re.findall(r"\.([\w-]+)", last)
    if classes:
        return _slug(max(classes, key=len))
    tag = re.match(r"[a-z0-9]+", last)
    return {"h1": "title", "h2": "heading", "h3": "subheading"}.get(tag.group(0) if tag else "", _slug(tag_hint or (tag.group(0) if tag else ""), "value"))


def _frac(seen: str) -> float:
    k, n = seen.split("/")
    return int(k) / max(1, int(n))


def _unique(name: str, used: set) -> str:
    n, i = name, 2
    while n in used:
        n, i = f"{name}_{i}", i + 1
    used.add(n)
    return n


def label_template(t: dict, pages_by_url: dict, connectors: list[dict]) -> dict:
    """Same output shape as agents.validate_template, chosen by code. Uses agents.build_chunk for the candidate table
    (it also computes how many instances each candidate is seen on); the prompt text is discarded."""
    _, cands = agents.build_chunk(t, pages_by_url, connectors)
    inst = [pages_by_url[u] for u in t["examples"] if u in pages_by_url]
    titles = [p.get("title", "") for p in inst if p.get("title")]
    out = {"name": t["id"], "fields": [], "lists": [], "kv": [], "connectors": [], "url_params": [], "uncertain": [],
           "purpose": f"{t['n_instances']} page(s) like " + " / ".join(f"'{x[:50]}'" for x in titles[:2])}
    used = set()
    leaves = sorted((c for c in cands.values() if c["kind"] == "leaf"), key=lambda c: -_frac(c["seen"]))
    for c in leaves:
        if len(out["fields"]) >= MAX_FIELDS or (_frac(c["seen"]) < 0.5 and len(inst) > 1):
            continue
        out["fields"].append({"name": _unique(_name_of(c["sel"]), used), "selector": c["sel"], "attr": "text",
                              "description": "", "seen": c["seen"]})
    groups = [(i, c) for i, c in cands.items() if c["kind"] == "group"]
    groups.sort(key=lambda ic: (-_frac(ic[1]["seen"]), -(ic[1].get("count") or 0)))
    for gid, c in groups[:MAX_LISTS]:
        fused, fields = set(), []
        for fc in (x for x in cands.values() if x["kind"] == "field" and x.get("group") == gid):
            nm = _unique(_name_of(fc["rel"]) if fc["rel"] else "text", fused)
            fields.append({"name": nm, "rel": fc["rel"], "attr": "text"})
            if fc["rel"] and re.match(r"^a\b|.* a[.#\w-]*$", fc["rel"]):
                fields.append({"name": _unique(nm + "_url", fused), "rel": fc["rel"], "attr": "href"})
        if not any(f["rel"] is None for f in fields):  # the item's own text, so a list is never empty
            fields.insert(0, {"name": _unique("text", fused), "rel": None, "attr": "text"})
        out["lists"].append({"name": _unique(_name_of(c["sel"]) + "_items", used), "item_selector": c["sel"],
                             "description": "", "fields": fields[:7], "seen": c["seen"]})
    for c in [c for c in cands.values() if c["kind"] == "kv"][:MAX_KV]:
        out["kv"].append({"name": _unique(_name_of(c["sel"]) + "_table", used), "selector": c["sel"], "description": "",
                          "example_keys": [], "seen": c["seen"]})
    cused = set()
    for cn in (c for c in connectors if c["from"] == t["id"]):
        out["connectors"].append({"id": cn["id"], "name": _unique("to_" + _slug(cn["to"]), cused), "description": "",
                                  "role": "navigate", "match_by": "text"})
    return out


def label_templates(templates, pages_by_url, connectors, model=MODEL_TAG, workers=8, log=print) -> dict:
    out = {}
    for t in templates:
        lab = label_template(t, pages_by_url, connectors)
        out[t["id"]] = {"label": lab, "rejected": [], "usd": 0.0, "latency_s": 0.0}
        log(f"  code labeller {t['id']:<28} {len(lab['fields'])} fields, {len(lab['lists'])} lists, {len(lab['kv'])} kv, "
            f"{len(lab['connectors'])} connectors")
    return out


def site_actions(crawl: dict, templates, model=MODEL_TAG, log=print) -> dict:
    """GET forms on the first page with exactly one free-text box (a search), standalone client-side filter/sort
    selects, and same-site GET JSON endpoints seen while typing. Analytics on other domains are skipped."""
    acts, used = [], set()
    first = crawl["pages"][0] if crawl["pages"] else None
    for f in (first or {}).get("forms", []):
        boxes = [x for x in f["inputs"] if x["type"] in ("text", "search")]
        other = [x for x in f["inputs"] if x["type"] in ("email", "password", "textarea", "tel", "number")]
        if f["method"] != "get" or len(boxes) != 1 or other:
            continue
        acts.append({"name": _unique("search", used), "kind": "form", "description": f"GET form to {f['action'] or 'this page'}",
                     "form_selector": f["sel"], "input_selector": boxes[0]["sel"],
                     "params": [{"name": boxes[0].get("name") or "query", "description": "search text"}],
                     "lands_on": f["action"] or ""})
    controls_seen = set()
    for pg in crawl.get("pages", []):
        if pg.get("status") is not None and pg.get("status", 0) >= 400:
            continue
        for control in pg.get("select_controls", []):
            role = _select_control_role(control)
            options = control.get("options", [])[:15]
            if not role or len(options) < 2:
                continue
            param = _control_param(control, role)
            key = (role, param, tuple((o.get("value"), o.get("label")) for o in options))
            if key in controls_seen:
                continue
            controls_seen.add(key)
            label = control.get("label") or control.get("aria") or param.replace("_", " ")
            base = role if param == role else f"{role}_{param}"
            acts.append({"name": _unique(base, used), "kind": role,
                         "description": f"client-side {role} control '{label}'",
                         "control_selector": control["sel"], "input_selector": control["sel"], "page_url": pg.get("url", ""),
                         "params": [{"name": param, "description": label, "type": "select", "options": options}]})
    site_reg = registrable(urlparse(first["url"]).netloc) if first else ""
    seen = set()
    for p in crawl.get("probes", []):
        for r in p.get("typing_requests", []):
            u = r["url"]
            base = u.split("?")[0]
            sample = r.get("sample")
            if r["method"] != "GET" or "shape" not in r or base in seen or not isinstance(sample, dict):
                continue
            if registrable(urlparse(u).netloc) != site_reg:
                continue
            items_path = next((k for k, v in sample.items() if isinstance(v, list) and v and isinstance(v[0], dict)), None)
            if not items_path:
                continue
            seen.add(base)
            term = next((v for v in (quote_plus(p["term"]), p["term"].replace(" ", "%20")) if v in u), None)
            ut = u.replace(term, "{query}") if term else u
            fields = {k: k for k, v in sample[items_path][0].items() if isinstance(v, (str, int, float))}
            acts.append({"name": _unique("json_" + _slug("_".join(urlparse(base).path.split("/")[-2:])), used),
                         "kind": "http_json", "description": f"JSON list '{items_path}' from {base}",
                         "url_template": ut, "params": [{"name": "query", "description": "search text"}] if term else [],
                         "items_path": items_path, "fields": dict(list(fields.items())[:8]), "endpoint_shape": r.get("shape")})
    log(f"  code site actions: {[a['name'] for a in acts]}")
    return {"actions": acts, "usd": 0.0, "rejected": []}


def _no_model(*a, **k):
    raise RuntimeError("model call during zero-model mapping")


def map_site_nollm(site: str, log=print, recrawl: bool = False) -> dict:
    """mapper.map_site with the two model steps replaced by code; any model call is an error."""
    saved = (llm.call, llm.claude_call)
    llm.call = llm.claude_call = _no_model  # belt and braces: prove $0
    try:
        return mapper.map_site(site, model=MODEL_TAG, log=log, labeller=label_templates, actions=site_actions,
                               recrawl=recrawl)
    finally:
        llm.call, llm.claude_call = saved


def main(sites: list[str]) -> None:
    assert "nollm" in str(store.DB), f"refusing to write the shared store {store.DB}: set ATLAS_DB=data/nollm.db"
    out = Path(__file__).resolve().parent.parent / "eval" / "results" / "nollm_maps.jsonl"
    led0, cled0 = llm.spent(), llm.claude_spent()
    for site in sites:
        t0 = time.perf_counter()
        r = map_site_nollm(site, log=lambda *a: None)
        m = r["map"]
        row = {"site": site, "version": r["version"], "active": r["active"], "cost_usd": r["cost"],
               "wall_s": round(time.perf_counter() - t0, 1), "timing_s": m["mapper"]["timing_s"],
               "templates": len(m["templates"]),
               "elements": sum(len(t["fields"]) + len(t["lists"]) + len(t["kv"]) for t in m["templates"]),
               "labelled_connectors": sum(1 for c in m["connectors"] if c.get("labelled")),
               "site_actions": [a["name"] for a in m["site_actions"]],
               "dropped_in_verify": sum(1 for n in r["notes"] if "dropped" in n)}
        print(json.dumps(row), flush=True)
        with out.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")
    print(f"model spend during mapping: openai ledger +${llm.spent() - led0:.4f}, claude ledger +${llm.claude_spent() - cled0:.4f}")


if __name__ == "__main__":
    main(sys.argv[1:])
