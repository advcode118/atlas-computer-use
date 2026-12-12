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
from urllib.parse import parse_qsl, unquote, urlparse, urlunparse

from . import agents, llm, mapper, store
from .crawl import substitute_probe_term
from .sites import same_host

MODEL_TAG = "none (deterministic)"
MAX_FIELDS, MAX_LISTS, MAX_KV = 14, 5, 3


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


def label_template(t: dict, pages_by_url: dict, connectors: list[dict], base_host: str = "") -> dict:
    """Same output shape as agents.validate_template, chosen by code. Uses agents.build_chunk for the candidate table
    (it also computes how many instances each candidate is seen on); the prompt text is discarded."""
    _, cands = agents.build_chunk(t, pages_by_url, connectors)
    inst = [pages_by_url[u] for u in t["examples"] if u in pages_by_url]
    titles = [p.get("title", "") for p in inst if p.get("title")]
    if not titles:
        titles = [urlparse(u).path or "/" for u in (t.get("examples") or [])[:2]]
    out = {"name": t["id"], "fields": [], "lists": [], "kv": [], "connectors": [],
           "url_params": mapper.url_param_metadata(t, base_host), "uncertain": [],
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
        semantic_names = mapper.table_field_metadata(t.get("examples") or [], pages_by_url, c["sel"])
        for fc in (x for x in cands.values() if x["kind"] == "field" and x.get("group") == gid):
            base = semantic_names.get(fc["rel"]) or (_name_of(fc["rel"]) if fc["rel"] else "text")
            nm = _unique(base, fused)
            fields.append({"name": nm, "rel": fc["rel"], "attr": "text"})
            if fc["rel"] and re.match(r"^a\b|.* a[.#\w-]*$", fc["rel"]):
                fields.append({"name": _unique(nm + "_url", fused), "rel": fc["rel"], "attr": "href"})
        if not any(f["rel"] is None for f in fields):  # the item's own text, so a list is never empty
            fields.insert(0, {"name": _unique("text", fused), "rel": None, "attr": "text"})
        out["lists"].append({"name": _unique(_name_of(c["sel"]) + "_items", used), "item_selector": c["sel"],
                             "description": "", "fields": fields[:7], "seen": c["seen"]})
    for c in [c for c in cands.values() if c["kind"] == "kv"][:MAX_KV]:
        out["kv"].append({"name": _unique(_name_of(c["sel"]) + "_table", used), "selector": c["sel"], "description": "",
                          "example_keys": mapper.kv_example_keys(t.get("examples") or [], pages_by_url, c["sel"]),
                          "seen": c["seen"]})
    cused = set()
    for cn in (c for c in connectors if c["from"] == t["id"]):
        next_page = (cn.get("pagination_kind") == "next_page" or (cn.get("pagination") or {}).get("kind") in ("next", "page", "pager")) \
            and cn.get("to") == t["id"]
        role = "next_page" if next_page else "navigate"
        base_name = "next_page" if next_page else "to_" + _slug(cn["to"])
        out["connectors"].append({"id": cn["id"], "name": _unique(base_name, cused), "description": "",
                                  "role": role, "match_by": "text"})
    return out


def label_templates(templates, pages_by_url, connectors, model=MODEL_TAG, workers=8, log=print, base_host: str = "") -> dict:
    out = {}
    for t in templates:
        lab = label_template(t, pages_by_url, connectors, base_host)
        out[t["id"]] = {"label": lab, "rejected": [], "usd": 0.0, "latency_s": 0.0}
        log(f"  code labeller {t['id']:<28} {len(lab['fields'])} fields, {len(lab['lists'])} lists, {len(lab['kv'])} kv, "
            f"{len(lab['connectors'])} connectors")
    return out


# JSON the map must not offer as a data action: tracking, sign-in/session, carts, config (path), credentials (query).
NOT_DATA = re.compile(r"(?i)(?<![a-z0-9])(?:analytics?|collect|beacon|telemetry|track(?:ing)?|pixel|metrics?|log|"
                      r"log-?in|log-?out|sign-?in|sign-?out|sign-?up|sessions?|o?auth|tokens?|csrf|cart|checkout|basket|"
                      r"account|consent|config|settings|manifest|add|remove|delete|update|edit|create)(?![a-z0-9])")
_SECRET_WORDS = r"(?i:authorization|auth|token|secret|session|password|passwd|pwd|pass|cookie|jwt|bearer|oauth|credential|cred|nonce|csrf|xsrf|signature|sig)"
_KEY_COMPOUNDS = r"(?i:(?:api|access|secret|private|auth)[-_]?key)"
SECRET_KEY = re.compile(rf"(?:^|[-_.]|(?<=[a-z0-9])(?=[A-Z]))(?:{_SECRET_WORDS}|{_KEY_COMPOUNDS})(?:$|[-_.]|(?=[A-Z]))"
                        rf"|^(?i:key)$")
MUTATION_WORD = re.compile(r"(?i)(?<![a-z0-9])(?:add|remove|delete|update|edit|create)(?![a-z0-9])")
CREDENTIAL_VALUE_WORD = re.compile(r"(?i)(?<![a-z0-9])(?:api[-_]?key|token|secret|pass(?:word)?|session|csrf|auth|"
                                   r"bearer|basic)(?![a-z0-9])")
ID_SEG = re.compile(r"^(?:\d+|[0-9a-f]{8,}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$", re.I)
MAX_PAGE_JSON = 6


def _credentialish_value(value: str) -> bool:
    """A query value that looks like a credential, not ordinary data: explicit credential words, bearer/basic
    material, JWTs, long hex secrets, or opaque high-length tokens/cursors."""
    s = (value or "").strip()
    if not s:
        return False
    if CREDENTIAL_VALUE_WORD.search(s):
        return True
    if re.fullmatch(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+", s):
        return True
    if re.fullmatch(r"[0-9a-f]{24,}", s, re.I):
        return True
    return len(s) >= 32 and bool(re.fullmatch(r"[A-Za-z0-9._~+/=-]+", s))


def read_only_eligible(method: str | None, url: str) -> bool:
    """The one extraction/replay eligibility rule: an http(s) GET with no credential-like query parameter or
    value, and no mutation verb in any path segment, query parameter name, or query parameter value."""
    if (method or "").upper() != "GET":
        return False
    try:
        p = urlparse(url)
    except ValueError:
        return False
    if p.scheme not in ("http", "https") or not p.netloc or p.username or p.password:
        return False
    if any(MUTATION_WORD.search(unquote(seg)) for seg in p.path.split("/")):
        return False
    for key, value in parse_qsl(p.query, keep_blank_values=True):
        if SECRET_KEY.search(key) or _credentialish_value(value):
            return False
        if MUTATION_WORD.search(key) or MUTATION_WORD.search(value):
            return False
    return True


def _items(sample):
    """(items_path, first item) of a JSON sample: a list-valued key of objects, a top-level list of objects
    (items_path None), or (None, None) for a plain object."""
    if isinstance(sample, list):
        return (None, sample[0]) if sample and isinstance(sample[0], dict) else (None, None)
    path = next((k for k, v in sample.items() if isinstance(v, list) and v and isinstance(v[0], dict)), None)
    return (path, sample[path][0]) if path else (None, None)


def _values(obj, depth=0) -> set[str]:
    """Distinctive scalar values of a JSON sample (strings and longer numbers), for matching page text.
    Standard envelopes such as {"results": [{"title": "..."}]} sit at depth 2-3; four levels is enough
    for those without walking unbounded JSON."""
    out = set()
    if isinstance(obj, (dict, list)):
        for v in (obj.values() if isinstance(obj, dict) else obj[:2]):
            if depth < 4:
                out |= _values(v, depth + 1)
    elif isinstance(obj, (str, int, float)) and not isinstance(obj, bool):
        v = str(obj).strip()
        if len(v) >= 4 and not v.startswith(("http://", "https://", "/")):
            out.add(v.lower())
    return out


def _page_text(pg: dict) -> str:
    """What the page rendered, from its digest: title, headings, text leaves, list samples, key-value rows."""
    bits = [pg.get("title", "")] + [h.get("text", "") for h in pg.get("headings", [])]
    bits += [x.get("text", "") for x in pg.get("text_leaves", [])]
    for g in pg.get("item_groups", []):
        bits += [g.get("sample_text", ""), g.get("second_text", "")] + [f.get("text", "") for f in g.get("fields", [])]
    bits += [c for kv in pg.get("kv_tables", []) for row in kv.get("rows", []) for c in row]
    if pg.get("text_preview"):
        bits.append(str(pg["text_preview"]))
    return " \n ".join(b for b in bits if b).lower()


def _rendered(sample, pg: dict) -> bool:
    """The page shows this JSON's data: two of its values, or one long one, appear in the rendered text."""
    text = _page_text(pg)
    hits = [v for v in _values(sample) if v in text]
    return len(hits) >= 2 or any(len(v) >= 8 for v in hits)


def _substitute_probe_term(url: str, term: str) -> tuple[str, bool]:
    """Compatibility wrapper for the shared whole-query-value / exact-path-segment substitution."""
    return substitute_probe_term(url, term)


def _page_json_action(r: dict, pg: dict, site_root: str, seen: set, used: set) -> dict | None:
    """A read-only data action from a JSON response the page fetched while loading, if the page rendered it."""
    u, sample = r.get("url", ""), r.get("sample")
    pu = urlparse(u)
    if (not read_only_eligible(r.get("method"), u) or "shape" not in r or not isinstance(sample, (dict, list))
            or not sample or not same_host(u, site_root) or NOT_DATA.search(pu.path)):
        return None
    qs = parse_qsl(pu.query, keep_blank_values=True)
    segs, params = pu.path.split("/"), []
    for i, sg in enumerate(segs):
        if sg and ID_SEG.match(sg):  # /api/item/3 -> /api/item/{id}: one action for every item, default = seen value
            name = "id" if not params else f"id{len(params) + 1}"
            params.append({"name": name, "description": "path id", "default": sg})
            segs[i] = "{" + name + "}"
    path = "/".join(segs)
    key = (pu.netloc, path, tuple(sorted(k for k, _ in qs)))
    if key in seen or (pu.netloc, path) in seen or not _rendered(sample, pg):
        return None
    seen.add(key)
    ip, first = _items(sample)
    fields = {k: k for k, v in (first or {}).items() if isinstance(v, (str, int, float))}
    named = [x for x in path.split("/") if x and not x.startswith("{")]
    kind = f"JSON list '{ip}'" if ip else "JSON list" if first else "JSON object"
    out = {"name": _unique("json_" + _slug("_".join(named[-2:]), "data"), used), "kind": "http_json",
           "description": f"{kind} the page {urlparse(pg.get('url', '')).path or '/'} renders, from {pu.scheme}://{pu.netloc}{path}",
           "url_template": urlunparse(pu._replace(path=path, fragment="")), "params": params, "items_path": ip,
           "fields": dict(list(fields.items())[:8]), "endpoint_shape": r.get("shape"), "source": "page_load",
           "rendered": True, "query_params": {k: v[:40] for k, v in qs[:8]}}
    if not first and isinstance(sample, dict):
        out["keys"] = [k for k, v in sample.items() if isinstance(v, (str, int, float))][:12]
    return out


def site_actions(crawl: dict, templates, model=MODEL_TAG, log=print) -> dict:
    """GET forms on crawled pages with exactly one free-text box (a search); same-site GET JSON endpoints seen
    while typing into or submitting a probed search (list-valued key = items); and same-site GET JSON the pages
    fetched while loading whose data they rendered (an app's data API). Analytics on other domains are skipped by
    the same-site rule; tracking, session and cart endpoints by NOT_DATA. Read-only: these were all observed, never
    called, while mapping."""
    acts, used = [], set()
    first = crawl["pages"][0] if crawl["pages"] else None
    form_seen = set()
    for pg in crawl.get("pages", []):
        for f in pg.get("forms", []):
            boxes = [x for x in f["inputs"] if x["type"] in ("text", "search")]
            other = [x for x in f["inputs"] if x["type"] in ("email", "password", "textarea", "tel", "number")]
            if f["method"] != "get" or len(boxes) != 1 or other:
                continue
            key = (f["sel"], boxes[0]["sel"], f.get("action") or pg.get("url", ""))
            if key in form_seen:
                continue
            form_seen.add(key)
            action = {"name": _unique("search", used), "kind": "form", "description": f"GET form to {f['action'] or 'this page'}",
                      "form_selector": f["sel"], "input_selector": boxes[0]["sel"],
                      "source_page": pg.get("url", ""), "form_action": f.get("action") or "",
                      "params": [{"name": boxes[0].get("name") or "query", "description": "search text"}],
                      "lands_on": f["action"] or ""}
            result_template = mapper.result_template_for_form(crawl, pg.get("url"), f.get("action"), f.get("sel"), boxes[0].get("sel"))
            if result_template:
                action["result_url_template"] = result_template
            hidden = mapper.sanitize_hidden_inputs(f)
            if hidden:
                action["hidden_inputs"] = hidden
            acts.append(action)
    site_root = crawl.get("base_url") or crawl.get("site") or (first["url"] if first else "")
    seen = set()
    for p in crawl.get("probes", []):
        for source in ("typing_requests", "submit_requests"):  # autocomplete while typing, results after Enter
            for r in p.get(source, []):
                u = r["url"]
                base = u.split("?")[0]
                sample = r.get("sample")
                if not read_only_eligible(r.get("method"), u) or "shape" not in r or base in seen or not isinstance(sample, dict):
                    continue
                if not same_host(u, site_root) or NOT_DATA.search(urlparse(u).path):
                    continue
                items_path = next((k for k, v in sample.items() if isinstance(v, list) and v and isinstance(v[0], dict)), None)
                if not items_path:
                    continue
                seen.add(base)
                ut, has_term = _substitute_probe_term(u, p.get("term", ""))
                fields = {k: k for k, v in sample[items_path][0].items() if isinstance(v, (str, int, float))}
                acts.append({"name": _unique("json_" + _slug("_".join(urlparse(base).path.split("/")[-2:])), used),
                             "kind": "http_json", "description": f"JSON list '{items_path}' from {base}",
                             "url_template": ut, "params": [{"name": "query", "description": "search text"}] if has_term else [],
                             "items_path": items_path, "fields": dict(list(fields.items())[:8]),
                             "endpoint_shape": r.get("shape"), "source": source.split("_")[0]})
    pseen = {(urlparse(b).netloc, urlparse(b).path) for b in seen}  # a probed endpoint is not offered twice
    n_page = 0
    for pg in crawl.get("pages", []):
        for r in pg.get("network", []):
            a = _page_json_action(r, pg, site_root, pseen, used) if n_page < MAX_PAGE_JSON else None
            if a:
                acts.append(a)
                n_page += 1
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
