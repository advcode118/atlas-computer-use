"""Map a site: crawl → cluster → sub-agents per chunk → verify on held-out pages → store a candidate version →
activate if it passes. Also partial re-map of selected templates (used after a staleness check)."""
from __future__ import annotations

import inspect
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import parse_qsl, unquote, unquote_plus, urljoin, urlsplit

from playwright.sync_api import sync_playwright

from . import auth, agents, cluster, store
from .crawl import _origin, crawl
from .sites import SITES, same_host, spa_url_key

DATA = Path(__file__).resolve().parent.parent / "data"


def _accepted_kwargs(fn, kwargs: dict) -> dict:
    """Drop optional fast-verify kwargs a test double with the old fixed signature cannot accept."""
    try:
        params = list(inspect.signature(fn).parameters.values())
    except (TypeError, ValueError):
        return kwargs
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params):
        return kwargs
    return {k: v for k, v in kwargs.items() if any(p.name == k for p in params)}


def _shown(t, pages_by_url):
    inst = [u for u in t["examples"] if u in pages_by_url]
    return inst[:1] + inst[-1:] if len(inst) > 1 else inst[:1]


def _term_in(term: str, url: str) -> bool:
    """The typed term is a whole query value or path segment of url (?q=getting+started, /search/install)."""
    if not term or not url:
        return False
    try:
        p = urlsplit(url)
    except ValueError:
        return False
    if any(value == term for _, value in parse_qsl(p.query, keep_blank_values=True)):
        return True
    return any(unquote(segment) == term or unquote_plus(segment) == term for segment in p.path.split("/"))


def _configured_site(crawl_data: dict, site: str | None = None) -> str:
    """The configured host this crawl belongs to; never a destination host inferred from crawled pages."""
    return (site or crawl_data.get("site") or "").split("#", 1)[0]


def _same_site(url: str, root: str) -> bool:
    return same_host(url, root)


def _template_matches(template: str, url: str) -> bool:
    """Concrete URL matches an action template, with each {slot} one non-empty path/query value part."""
    template, url = template.split("#", 1)[0], url.split("#", 1)[0]
    parts = re.split(r"(\{\w+\})", template)
    rx = "".join("[^/?#&]+" if re.fullmatch(r"\{\w+\}", part) else re.escape(part) for part in parts)
    return bool(re.fullmatch(rx, url))


def _json_evidence(r: dict, root: str, template: str, shape) -> bool:
    return (r.get("method") == "GET" and r.get("status") == 200 and "shape" in r
            and r.get("shape") == shape and _same_site(r.get("url", ""), root)
            and _template_matches(template, r.get("url", "")))


def _form_key(source_page: str | None, form_action: str | None, form_selector: str | None,
              input_selector: str | None) -> tuple | None:
    """The exact form instance a probe exercised: page, resolved action, and both selectors."""
    if not source_page or form_action is None or not form_selector or not input_selector:
        return None
    action = urljoin(source_page, form_action or source_page)
    return spa_url_key(source_page), spa_url_key(action), form_selector, input_selector


def verified_action(a: dict, crawl_data: dict, site: str | None = None) -> str | None:
    """Why a site action is usable on its own (crawl evidence), or None. Activation requires evidence tied to the
    action itself: a form counts only when the probe of that form/input carried its term in an observed same-site
    GET request or successful GET document navigation, and a JSON action only when a same-site GET JSON observation
    in the crawl matches its URL template and shape. Same-site means the configured site's exact host/www. alias."""
    if a.get("blocked"):
        return None
    root = _configured_site(crawl_data, site)
    if not root:
        return None
    if a.get("kind") == "form" and a.get("form_selector") and a.get("input_selector"):
        want = _form_key(a.get("source_page"), a.get("form_action"), a.get("form_selector"), a.get("input_selector"))
        if not want:
            return None
        for p in crawl_data.get("probes", []):
            if p.get("error") or _form_key(p.get("source_page"), p.get("form_action", p.get("action")),
                                           p.get("form_sel"), p.get("input_sel")) != want:
                continue
            term = p.get("term", "")
            reqs = (p.get("submit_requests", []) + p.get("typing_requests", []) + p.get("document_requests", [])
                    + p.get("submit_documents", []) + p.get("typing_documents", []))
            if any(r.get("method") == "GET" and r.get("status") == 200 and _same_site(r.get("url", ""), root)
                   and _term_in(term, r.get("url", "")) for r in reqs):
                return f"form {a['name']}: probe {term!r} reached the site over an observed same-site GET"
    if a.get("kind") == "http_json" and a.get("url_template") and a.get("endpoint_shape"):
        template, shape, source = a["url_template"], a.get("endpoint_shape"), a.get("source")
        if source == "page_load":
            if not a.get("rendered"):
                return None
            for pg in crawl_data.get("pages", []):
                if any(_json_evidence(r, root, template, shape) for r in pg.get("network", [])):
                    return f"JSON {a['name']}: the page rendered data from an observed same-site GET"
            return None
        if source in ("typing", "submit") and re.search(r"\{\w+\}", template):
            key = source + "_requests"
            for p in crawl_data.get("probes", []):
                for r in p.get(key, []):
                    if (_term_in(p.get("term", ""), r.get("url", ""))
                            and _json_evidence(r, root, template, shape)):
                        return f"JSON {a['name']}: search endpoint answered a probe over a same-site GET"
    return None


def map_site(site: str, model: str = "gpt-6.1-sol", recrawl: bool = False, only: list[str] | None = None,
             parent: int | None = None, activate: bool = True, crawl_data: dict | None = None, log=print,
             labeller=None, actions=None, anonymous: bool = False, fast: bool = False,
             crawl_cfg: dict | None = None) -> dict:
    """labeller/actions: swap the two model steps (default agents.label_templates / agents.site_actions), e.g. the
    code-only versions in nollm_map.py, which map a site with zero model calls."""
    labeller, actions = labeller or agents.label_templates, actions or agents.site_actions
    cfg = SITES[site]
    effective_crawl_cfg = crawl_cfg if crawl_cfg is not None else cfg
    t_start = time.perf_counter()
    cpath = DATA / f"crawl_{site}.json"
    if crawl_data is None:
        if recrawl or not cpath.exists():
            log(f"crawl {site} …")
            crawl_data = crawl(site, effective_crawl_cfg, log=log, anonymous=anonymous)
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
    labels = labeller(todo, pages_by_url, connectors, model=model, log=log)
    sa = actions(crawl_data, templates, model=model, log=log) if not only else {"actions": (old or {}).get("site_actions", []), "usd": 0, "rejected": []}
    t_label = time.perf_counter() - t0

    t0 = time.perf_counter()

    robot_delay_s = float(crawl_data.get("robot_delay_s") or 0.0)
    raw_delays = crawl_data.get("robot_delays_by_origin") or {}
    delays_by_origin = {str(origin): float(delay) for origin, delay in raw_delays.items()
                        if isinstance(delay, (int, float))} if isinstance(raw_delays, dict) else {}
    fast_verify = {
        "max_pages": int((crawl_cfg or {}).get("verify_max_pages", 2)),
        "settle_ms": int((crawl_cfg or {}).get("verify_settle_ms", 1500)),
        "block_media": bool((crawl_cfg or {}).get("verify_block_media", True)),
        "delay_s": robot_delay_s,
        "delays_by_origin": delays_by_origin,
    }

    shared_deadlines: dict[str, float] = {}
    deadline_lock = threading.Lock()
    last_by_origin = crawl_data.get("last_navigation_by_origin") or {}
    if isinstance(last_by_origin, dict):
        for origin, last in last_by_origin.items():
            delay = delays_by_origin.get(origin, robot_delay_s)
            if delay > 0 and isinstance(last, (int, float)):
                shared_deadlines[origin] = float(last) + delay
    last_crawl_nav = crawl_data.get("last_navigation_monotonic")
    if not last_by_origin and robot_delay_s > 0 and isinstance(last_crawl_nav, (int, float)):
        for template in todo:
            for u in template.get("examples") or []:
                origin = _origin(u)
                if origin:
                    shared_deadlines[origin] = max(shared_deadlines.get(origin, 0.0), float(last_crawl_nav) + robot_delay_s)

    def ver(t, browser=None):
        from .verify import verify_template
        extra = {
            "delay_s": robot_delay_s,
            "delays_by_origin": delays_by_origin,
            "next_allowed_by_origin": shared_deadlines,
            "deadline_lock": deadline_lock,
        }
        if fast:
            extra = {**extra, **fast_verify, "next_allowed_by_origin": shared_deadlines, "deadline_lock": deadline_lock}
            if browser is not None:
                extra["browser"] = browser
        kwargs = _accepted_kwargs(verify_template, extra)
        return t["id"], verify_template(t, labels[t["id"]]["label"], connectors, _shown(t, pages_by_url), log=log,
                                        anonymous=anonymous, **kwargs)

    if fast:
        # Playwright's sync browser is not thread-safe across worker threads. Fast maps have only a few templates,
        # so verify them sequentially against one shared browser instead of launching Chromium once per template.
        verified = {}

        def verify_all(browser=None):
            out = {}
            from .verify import verify_template as current_verify
            uses_shared = "next_allowed_by_origin" in _accepted_kwargs(current_verify, {"next_allowed_by_origin": {}})
            for template in todo:
                examples = template.get("examples") or []
                if not uses_shared:
                    first_origin = _origin(examples[0]) if examples else ""
                    wait_s = shared_deadlines.get(first_origin, 0.0) - time.monotonic()
                    if wait_s > 0:
                        time.sleep(wait_s)
                key, value = ver(template, browser=browser) if browser is not None else ver(template)
                out[key] = value
                if not uses_shared:
                    now = time.monotonic()
                    page_cap = fast_verify["max_pages"]
                    for origin in dict.fromkeys(_origin(u) for u in examples[:page_cap]):
                        delay = delays_by_origin.get(origin, robot_delay_s)
                        if delay > 0:
                            shared_deadlines[origin] = max(shared_deadlines.get(origin, 0.0), now + delay)
            return out

        if todo:
            from .verify import verify_template as current_verify
            accepts_browser = "browser" in _accepted_kwargs(current_verify, {"browser": object()})
            if accepts_browser:
                with sync_playwright() as pw:
                    browser = pw.chromium.launch(headless=True)
                    try:
                        verified = verify_all(browser=browser)
                    finally:
                        browser.close()
            else:  # an old test double with the fixed pre-fast signature: keep it working
                verified = verify_all()
    else:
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
            final.append(o)
            rename[t["id"]] = o["id"]
            used.add(o["id"])
    conns = []
    for t in todo:
        for c in verified[t["id"]]["connectors"]:
            conns.append({**c, "from": rename.get(c["from"], c["from"]), "to": rename.get(c["to"], c["to"])})
    for c in (old or {}).get("connectors", []):
        if c["from"] in {rename[t["id"]] for t in keep if t["id"] in rename}:
            conns.append(c)
    final.sort(key=lambda t: -max(cluster.specificity(p) for p in t["patterns"]))
    # Sum this run's own calls (a ledger delta would include other processes running at the same time).
    cost = sum(labels[t["id"]]["usd"] for t in todo) + sa.get("usd", 0.0)
    m = {"schema": "atlas/0.1", "site": site, "base_url": cfg["base_url"], "created_at": store.now(),
         **({"auth": {"state": auth.split(site)[1], "private": True}} if auth.SEP in site else {}),
         "mapper": {"model": model, "crawl_pages": len(crawl_data["pages"]), "cost_usd": round(cost, 4),
                    "timing_s": {"crawl": round(t_crawl, 1), "label": round(t_label, 1), "verify": round(t_verify, 1)},
                    "partial": only or None},
         "templates": final, "connectors": conns, "site_actions": sa["actions"],
         "probes": [{"input": p.get("input_sel"), "landed": p.get("landed_url"),
                     "endpoints": [r["url"] for r in p.get("typing_requests", []) if "shape" in r]} for p in crawl_data.get("probes", [])]}
    m["pages"], m["links"] = page_index(crawl_data, cfg, final)
    assign_forms(m, pages_by_url)
    notes += [f"site action rejected: {x}" for x in sa["rejected"]]
    # Gate: some template must have something usable (an element or a connector), or the site must have a site
    # action the crawl verified (a search-first app whose entry point is its search form or JSON search).
    empty = [t["id"] for t in final if not (t["fields"] or t["lists"] or t["kv"]) and not any(c["from"] == t["id"] and c.get("labelled") for c in conns)]
    if empty:
        notes.append(f"templates with nothing usable: {empty}")
    by_actions = [why for a in m["site_actions"] if (why := verified_action(a, crawl_data, cfg.get("base_url") or site))]
    ok = len(empty) < len(final) or bool(by_actions)
    if ok and len(empty) >= len(final):
        note = ("activated through site actions only (" + "; ".join(by_actions) + "): no page kind has a verified "
                "element or link, so the map covers entry actions, not page structure; read answers from the pages "
                "those actions render")
        m["activation"] = {"via": "site_actions", "actions": by_actions, "note": note}
        m["uncertain"] = [note]
        notes.append(note)
    v = store.save(site, m, parent, notes, cost)
    if activate and ok:
        store.activate(site, v, reason="verified" + (f" (partial re-map of {only})" if only else "") +
                       (" (site actions only)" if m.get("activation") else ""))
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
        controls = [c for c in (p.get("buttons") or [])[:24] if isinstance(c, dict)]
        pages.append({"url": p["url"], "title": p.get("title", "")[:120],
                      "h1": next((h["text"] for h in p.get("headings", []) if h["tag"] == "h1"), "")[:120],
                      "headings": [h["text"][:60] for h in p.get("headings", [])[:10]],
                      "template": t["id"] if t else None,
                      **({"controls": controls} if controls else {})})
        seen.add(p["url"])
    links = {}
    for p in crawl_data["pages"]:
        for g in p.get("link_groups", []):
            for h, txt in zip(g["hrefs"], g["texts"]):
                h = spa_url_key(h)
                if h in seen or not allow.search(h) or deny.search(h):
                    continue
                e = links.setdefault(h, {"url": h, "texts": []})
                if txt and txt not in e["texts"] and len(e["texts"]) < 3:
                    e["texts"].append(txt[:60])
    return pages, list(links.values())[:5000]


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
            sel = f'{f["sel"]} [name="{inp["name"]}"]' if inp.get("name") and inp["type"] not in ("radio",) else inp["sel"]
            if inp["type"] == "radio" and inp.get("name") and inp.get("value"):
                sel = f'{f["sel"]} [name="{inp["name"]}"][value="{inp["value"]}"]'
            fields[k] = {"selector": sel, "type": inp["type"], "name": inp.get("name"), "options": inp.get("options")}
            if inp.get("widget"):  # datepicker / typeahead / select with a disabled placeholder (digest.js widgetOf)
                fields[k]["widget"] = inp["widget"]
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


def migrate_forms(site, log=print):
    """Schema migration for maps built before per-page forms: no model call, new version, same parent chain."""
    import copy
    m = store.get(site)
    crawl_data = json.loads((DATA / f"crawl_{site}.json").read_text(encoding="utf-8"))
    pages_by_url = {p["url"]: p for p in crawl_data["pages"]}
    m2 = copy.deepcopy(m)
    v0 = m2.pop("version")
    m2.pop("parent", None)
    assign_forms(m2, pages_by_url)
    m2["mapper"] = {**m2["mapper"], "migration": "per-page forms + global form ids (no model call)"}
    v = store.save(site, m2, v0, ["migration: per-page forms, global form ids"], 0.0)
    store.activate(site, v, reason="schema migration (forms)")
    return v


def map_signed_in(site: str, state: str, model: str = "gpt-6.1-sol", cfg_over: dict | None = None, **kw) -> dict:
    """A separate map for a login state (signed-in pages differ). Stored under "<site>#<state>", crawled,
    verified and later run with that state's cookies; logout/destructive links are never followed.
    cfg_over: e.g. {"base_url": ".../dashboard", "seeds": [...]} when the signed-in start page differs."""
    key = auth.keyed(site, state)
    SITES[key] = {**auth.state_config(SITES[site]), **(cfg_over or {})}
    with auth.signed_in(key):
        return map_site(key, model=model, **kw)
