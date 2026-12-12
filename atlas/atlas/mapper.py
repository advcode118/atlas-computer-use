"""Map a site: crawl → cluster → sub-agents per chunk → verify on held-out pages → store a candidate version →
activate if it passes. Also partial re-map of selected templates (used after a staleness check)."""
from __future__ import annotations

import inspect
import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urljoin, urlsplit

from playwright.sync_api import sync_playwright

from . import auth, agents, cluster, store
from .crawl import _origin, crawl, html_content_type, substitute_probe_term
from .sites import SITES, safe_site_filename, same_host, spa_url_key
from .verify import verify_template as _REAL_VERIFY_TEMPLATE
from .rt import launch_chromium

DATA = Path(os.environ.get("ATLAS_DATA") or str(Path(__file__).resolve().parent.parent / "data"))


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
    return any(unquote(segment) == term for segment in p.path.split("/"))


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


def _slug(text: str, default: str = "x") -> str:
    value = re.sub(r"[^a-z0-9]+", "_", (text or "").lower()).strip("_")[:30]
    return value or default


HIDDEN_VALUE_MAX = 120
SENSITIVE_HIDDEN_PARTS = ("csrf", "xsrf", "token", "auth", "secret", "password", "passwd", "session", "key",
                          "nonce", "state", "sig", "jwt", "cookie", "email", "user", "account")


def sensitive_hidden_name(name: str) -> bool:
    low = (name or "").casefold()
    return any(part in low for part in SENSITIVE_HIDDEN_PARTS)


def sanitize_hidden_inputs(form: dict) -> list[list[str]]:
    """Defense-in-depth hidden-input gate. A value is copied only from a GET form, for a non-sensitive
    name, and only when the complete constant fits the replay bound; otherwise the value is omitted."""
    method = (form.get("method") or "get").lower()
    out = []
    for item in form.get("hidden") or []:
        if isinstance(item, dict):
            name, value, has_value = str(item.get("name") or ""), item.get("value"), "value" in item
        else:
            try:
                parts = list(item)
            except TypeError:
                continue
            name = str(parts[0] if parts else "")
            value = parts[1] if len(parts) > 1 else None
            has_value = len(parts) > 1
        if not name or sensitive_hidden_name(name):
            continue
        if method == "get" and has_value and isinstance(value, str) and len(value) <= HIDDEN_VALUE_MAX:
            out.append([name, value])
        else:
            out.append([name])
    return out


def url_param_metadata(t: dict, base_host: str = "") -> list[dict]:
    """Deterministic, conservative metadata for every slot in a clustered URL pattern."""
    patterns = t.get("patterns") or []
    slots = sorted(set(re.findall(r"\{(\w+)\}", " ".join(patterns))))
    if not slots:
        return []
    values: dict[str, list[str]] = {slot: [] for slot in slots}
    locations: dict[str, str] = {}
    query_keys: dict[str, str] = {}
    for pattern in patterns:
        for slot in slots:
            token = "{" + slot + "}"
            if slot not in locations and token in pattern:
                locations[slot] = "query" if "?" in pattern[:pattern.index(token)] else "path"
            if token in pattern:
                qm = re.search(r"(?:[?&])([^&=]+)=" + re.escape(token), pattern)
                if qm:
                    query_keys[slot] = qm.group(1)
    for url in t.get("examples") or []:
        try:
            match = cluster.match(t, url, base_host)
        except Exception:
            match = None
        for slot in slots:
            if match and match.get(slot):
                values[slot].append(match[slot])
            if locations.get(slot) == "query":
                for key, value in parse_qsl(urlsplit(url).query, keep_blank_values=True):
                    if key == query_keys.get(slot, slot) and value:
                        values[slot].append(value)
    out = []
    for slot in slots:
        vals = list(dict.fromkeys(v for v in values[slot] if v))
        example = vals[0] if vals else ""
        location = locations.get(slot, "path")
        numeric = bool(vals) and all(v.isdigit() for v in vals)
        slugish = bool(vals) and all(re.fullmatch(r"[a-z0-9]+(?:[ _-][a-z0-9]+)*", v) and re.search(r"[a-z]", v)
                                     for v in vals)
        typ = "numeric" if numeric else "slug" if slugish else "opaque"
        transform = "none"
        if vals and all("_" in v for v in vals):
            transform = "spaces_to_underscores"
        elif vals and all("-" in v for v in vals):
            transform = "lowercase_hyphens"
        derivable = bool(
            typ == "slug" and vals and all(len(v) <= 80 and re.search(r"[ _-]", v) for v in vals)
        )
        out.append({
            "slot": slot,
            "location": location,
            "type": typ,
            "example": example,
            "derivable": derivable,
            "meaning": f"{location} {typ} value" + (f" (e.g. {example[:40]})" if example else ""),
            "transform": transform,
        })
    return out


def kv_example_keys(examples: list[str], pages_by_url: dict, selector: str) -> list[str]:
    """Union row labels for a kv selector across crawled instances, in first-seen order."""
    keys = []
    for url in examples:
        page = pages_by_url.get(url) or {}
        for table in page.get("kv_tables") or []:
            if table.get("sel") != selector:
                continue
            for row in table.get("rows") or []:
                if row and row[0] and row[0] not in keys:
                    keys.append(str(row[0])[:60])
    return keys[:12]


def table_field_metadata(examples: list[str], pages_by_url: dict, item_selector: str) -> dict[str, str]:
    """rel selector -> deterministic header-slug name for columnar table fields in a digest."""
    out = {}
    for url in examples:
        page = pages_by_url.get(url) or {}
        for group in page.get("item_groups") or []:
            if group.get("item_sel") != item_selector:
                continue
            for field in group.get("fields") or []:
                rel = field.get("rel")
                name = field.get("name") or _slug(field.get("header") or "", "")
                if rel and name and rel not in out:
                    out[rel] = name
    return out


def _probe_landing_document(probe: dict) -> dict:
    docs = list(probe.get("submit_documents") or []) or list(probe.get("document_requests") or [])
    if not docs:
        return {}
    landed = (probe.get("landed_url") or "").split("#", 1)[0]
    exact = [d for d in docs if (d.get("url") or "").split("#", 1)[0] == landed]
    return exact[-1] if exact else docs[-1]


def probe_landing_publishable(probe: dict, crawl_data: dict) -> bool:
    """A form landing template may be published only from positive crawl evidence: same-site GET action and
    landing, robots allowed, a 2xx HTML document. Absent or contradictory evidence is not evidence."""
    if probe.get("error") or not probe.get("landed_url"):
        return False
    root = crawl_data.get("base_url") or _configured_site(crawl_data) or probe.get("source_page") or ""
    source = probe.get("source_page") or ""
    action = urljoin(source, probe.get("form_action", probe.get("action")) or source)
    landed = probe.get("landed_url") or ""
    if not root or not same_host(action, root) or not same_host(landed, root):
        return False
    if probe.get("landing_same_host") is not True or probe.get("landing_in_scope") is not True:
        return False
    if probe.get("landing_robots_allowed") is not True:
        return False
    if probe.get("landing_html") is False or probe.get("landing_ok") is False:
        return False
    doc = _probe_landing_document(probe)
    method = probe.get("landing_method", doc.get("method"))
    status = probe.get("landing_status", doc.get("status"))
    ctype = probe.get("landing_content_type") or doc.get("ctype") or doc.get("content_type") or ""
    html = probe.get("landing_html") is True or bool(ctype and html_content_type(ctype))
    return bool(method == "GET" and isinstance(status, int) and 200 <= status < 300 and html)


def probe_result_templates(crawl_data: dict) -> dict[tuple, str]:
    """Exact probed-form key -> whole-value result URL template, only for verified in-scope HTML GET landings."""
    out = {}
    for probe in crawl_data.get("probes") or []:
        if not probe_landing_publishable(probe, crawl_data):
            continue
        landed = probe.get("landed_url") or ""
        term = probe.get("term") or ""
        template = probe.get("result_url_template")
        if not template and landed:
            template, substituted = substitute_probe_term(landed, term, input_name=probe.get("input_name") or None)
            if not substituted:
                template = None
        key = _form_key(probe.get("source_page"), probe.get("form_action", probe.get("action")),
                        probe.get("form_sel"), probe.get("input_sel"))
        if key and template:
            out[key] = template
    return out


def result_template_for_form(crawl_data: dict, source_page: str | None, form_action: str | None,
                             form_selector: str | None, input_selector: str | None) -> str | None:
    key = _form_key(source_page, form_action, form_selector, input_selector)
    return probe_result_templates(crawl_data).get(key) if key else None


def enrich_site_actions(actions: list[dict], crawl_data: dict) -> list[dict]:
    """Attach probe-derived result templates and hidden GET-form inputs to their exact form actions."""
    pages_by_url = {p.get("url"): p for p in crawl_data.get("pages") or []}
    for action in actions:
        if action.get("kind") != "form":
            continue
        template = result_template_for_form(crawl_data, action.get("source_page"), action.get("form_action"),
                                            action.get("form_selector"), action.get("input_selector"))
        if template:
            action["result_url_template"] = template
        page = pages_by_url.get(action.get("source_page")) or {}
        for form in page.get("forms") or []:
            hidden = sanitize_hidden_inputs(form)
            if form.get("sel") == action.get("form_selector") and hidden:
                action.setdefault("hidden_inputs", hidden)
                break
    return actions


def enrich_labels(labels: dict, templates: list[dict], pages_by_url: dict, base_host: str = "") -> dict:
    """Deterministic map facts a model should not have to infer: URL slots, kv keys, table header names."""
    for template in templates:
        entry = labels.get(template["id"]) or {}
        label = entry.get("label") or {}
        deterministic = url_param_metadata(template, base_host)
        existing = label.get("url_params") or []
        if not existing:
            label["url_params"] = deterministic
        else:
            by_slot = {x.get("slot"): x for x in existing if isinstance(x, dict)}
            for meta in deterministic:
                cur = by_slot.get(meta["slot"])
                if cur is None:
                    existing.append(meta)
                    continue
                for key in ("location", "type", "example"):
                    cur.setdefault(key, meta[key])
                cur.setdefault("derivable", meta["derivable"])
                cur.setdefault("transform", meta["transform"])
            label["url_params"] = existing
        for kv in label.get("kv") or []:
            if not kv.get("example_keys"):
                kv["example_keys"] = kv_example_keys(template.get("examples") or [], pages_by_url, kv.get("selector") or "")
        for lst in label.get("lists") or []:
            metadata = table_field_metadata(template.get("examples") or [], pages_by_url, lst.get("item_selector") or "")
            if not metadata:
                continue
            used = set()
            for field in lst.get("fields") or []:
                name = field.get("name") or "value"
                if re.fullmatch(r"(?:td|th)(?:_\d+)?", name) and field.get("rel") in metadata:
                    name = metadata[field["rel"]]
                base, n = _slug(name, "value"), 2
                while base in used:
                    base, n = f"{_slug(name, 'value')}_{n}", n + 1
                used.add(base)
                field["name"] = base
    return labels


def _budget_skip_verify(t: dict) -> dict:
    return {"fields": [], "lists": [], "kv": [], "connectors": [],
            "notes": ["verification skipped: end-to-end mapping budget exhausted"],
            "verified_on": 0, "held_out": 0, "truncated": "budget"}


def _deadline_expired(deadline: float | None) -> bool:
    return deadline is not None and time.monotonic() >= deadline


def _budget_skip_labels(todo: list[dict]) -> dict:
    note = "labelling skipped: end-to-end mapping budget exhausted"
    return {t["id"]: {"label": {"name": t["id"], "purpose": "", "fields": [], "lists": [], "kv": [],
                                "connectors": [], "url_params": [], "uncertain": [note]},
                      "rejected": [], "usd": 0.0, "latency_s": 0.0} for t in todo}


def _budget_skip_actions() -> dict:
    return {"actions": [], "usd": 0.0,
            "rejected": ["site action generation skipped: end-to-end mapping budget exhausted"]}


def map_site(site: str, model: str = "gpt-6.1-sol", recrawl: bool = False, only: list[str] | None = None,
             parent: int | None = None, activate: bool = True, crawl_data: dict | None = None, log=print,
             labeller=None, actions=None, anonymous: bool = False, fast: bool = False,
             crawl_cfg: dict | None = None, mapping_budget_s: float | None = None,
             mapping_deadline: float | None = None) -> dict:
    """labeller/actions: swap the two model steps (default agents.label_templates / agents.site_actions), e.g. the
    code-only versions in nollm_map.py, which map a site with zero model calls."""
    labeller, actions = labeller or agents.label_templates, actions or agents.site_actions
    cfg = SITES[site]
    effective_crawl_cfg = crawl_cfg if crawl_cfg is not None else cfg
    t_start = time.perf_counter()
    budget_s = mapping_budget_s
    if budget_s is None:
        budget_s = effective_crawl_cfg.get("mapping_budget_s")
    if budget_s is None and os.environ.get("ATLAS_MAP_BUDGET_S"):
        try:
            budget_s = float(os.environ["ATLAS_MAP_BUDGET_S"])
        except ValueError:
            budget_s = None
    end_deadline = mapping_deadline
    if budget_s is not None:
        budget_deadline = time.monotonic() + float(budget_s)
        end_deadline = budget_deadline if end_deadline is None else min(end_deadline, budget_deadline)
    crawl_run_cfg = dict(effective_crawl_cfg)
    if end_deadline is not None:
        crawl_run_cfg["deadline"] = end_deadline
    cpath = DATA / f"crawl_{safe_site_filename(site)}.json"
    if crawl_data is None:
        if recrawl or not cpath.exists():
            log(f"crawl {site} …")
            crawl_data = crawl(site, crawl_run_cfg, log=log, anonymous=anonymous)
            cpath.write_text(json.dumps(crawl_data), encoding="utf-8")
        else:
            crawl_data = json.loads(cpath.read_text(encoding="utf-8"))
            log(f"using cached crawl {cpath.name}: {len(crawl_data['pages'])} pages")
    elif recrawl:
        # A caller-supplied fresh crawl (notably the zero-Chromium single-page bootstrap) is still the
        # crawl of record: automap failure classification and block reporting read this same file.
        cpath.parent.mkdir(parents=True, exist_ok=True)
        cpath.write_text(json.dumps(crawl_data), encoding="utf-8")
    t_crawl = time.perf_counter() - t_start
    base_host = (crawl_data.get("site") or site).split("#", 1)[0].lower()
    built = cluster.build(crawl_data)
    templates, connectors = built["templates"], built["connectors"]
    log(f"clustered into {len(templates)} templates, {len(connectors)} connectors")
    pages_by_url = {p["url"]: p for p in crawl_data["pages"]}

    old = store.get(site, parent) if parent else None
    old_by_cluster = {t.get("cluster_id"): t for t in (old or {}).get("templates", [])}
    todo = [t for t in templates if not only or t["id"] in only or old_by_cluster.get(t["id"], {}).get("id") in only]
    keep = [t for t in templates if t not in todo]

    t0 = time.perf_counter()
    if _deadline_expired(end_deadline):
        log("  mapping budget exhausted after crawl; skipping labelling, action generation and live verification")
        labels = _budget_skip_labels(todo)
    else:
        label_kwargs = _accepted_kwargs(labeller, {"base_host": base_host})
        labels = labeller(todo, pages_by_url, connectors, model=model, log=log, **label_kwargs)
    labels = enrich_labels(labels, todo, pages_by_url, base_host)
    if _deadline_expired(end_deadline):
        sa = _budget_skip_actions() if not only else {"actions": (old or {}).get("site_actions", []), "usd": 0, "rejected": []}
    else:
        sa = actions(crawl_data, templates, model=model, log=log) if not only else {"actions": (old or {}).get("site_actions", []), "usd": 0, "rejected": []}
    sa = {**sa, "actions": enrich_site_actions(list(sa.get("actions") or []), crawl_data)}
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
        if end_deadline is not None and time.monotonic() >= end_deadline:
            return t["id"], _budget_skip_verify(t)
        from .verify import verify_template
        extra = {
            "delay_s": robot_delay_s,
            "delays_by_origin": delays_by_origin,
            "next_allowed_by_origin": shared_deadlines,
            "deadline_lock": deadline_lock,
            "deadline": end_deadline,
            "pages_by_url": pages_by_url,
        }
        if fast:
            extra = {**extra, **fast_verify, "next_allowed_by_origin": shared_deadlines, "deadline_lock": deadline_lock,
                     "fast": True}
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
            from .verify import crawl_evidence_only, verify_template as current_verify
            accepts_browser = "browser" in _accepted_kwargs(current_verify, {"browser": object()})
            expired = _deadline_expired(end_deadline)
            real_verify = current_verify is _REAL_VERIFY_TEMPLATE
            needs_live = not expired and any(
                not (real_verify and crawl_evidence_only(template, _shown(template, pages_by_url),
                                                         max_pages=fast_verify["max_pages"], fast=True))
                for template in todo)
            if expired or not needs_live:
                verified = verify_all()  # deadline exhausted or every template can reuse crawl evidence: no Chromium
            elif accepts_browser:
                with sync_playwright() as pw:
                    browser = launch_chromium(pw)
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
                 **({"truncated": v["truncated"]} if v.get("truncated") else {}),
                 **{key: v[key] for key in ("evidence_only", "browser_verified", "verification") if key in v},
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
    crawl_audit = crawl_data.get("crawl_audit") if isinstance(crawl_data, dict) else None
    crawl_audit_clean = bool(
        isinstance(crawl_audit, dict)
        and crawl_audit.get("complete") is True
        and int(crawl_audit.get("write_requests") or 0) == 0
    )
    verify_audits = [verified[t["id"]].get("verify_audit") for t in todo]
    verify_audit_complete = all(isinstance(a, dict) and a.get("complete") is True for a in verify_audits)
    verify_write_requests = sum(int(a.get("write_requests") or 0) for a in verify_audits if isinstance(a, dict))
    verify_audit_clean = verify_audit_complete and verify_write_requests == 0
    readonly_audit_clean = crawl_audit_clean and verify_audit_clean
    m = {"schema": "atlas/0.1", "site": site, "base_url": cfg["base_url"], "created_at": store.now(),
         **({"auth": {"state": auth.split(site)[1], "private": True}} if auth.SEP in site else {}),
         "mapper": {"model": model, "crawl_pages": len(crawl_data["pages"]), "cost_usd": round(cost, 4),
                    "timing_s": {"crawl": round(t_crawl, 1), "label": round(t_label, 1), "verify": round(t_verify, 1)},
                    "partial": only or None,
                    "verify_audit": {"complete": verify_audit_complete, "write_requests": verify_write_requests,
                                     "clean": verify_audit_clean}},
         "templates": final, "connectors": conns, "site_actions": sa["actions"],
         "probes": [{"input": p.get("input_sel"), "landed": p.get("landed_url"),
                     "endpoints": [r["url"] for r in p.get("typing_requests", []) if "shape" in r]} for p in crawl_data.get("probes", [])]}
    m["pages"], m["links"] = page_index(crawl_data, cfg, final)
    m["terminal_artifacts"] = terminal_artifact_index(crawl_data)
    assign_forms(m, pages_by_url, crawl_data)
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
    return {"version": v, "map": m, "notes": notes, "cost": cost, "active": activate and ok,
            "readonly_audit_clean": readonly_audit_clean,
            "verify_audit": {"complete": verify_audit_complete, "write_requests": verify_write_requests,
                             "clean": verify_audit_clean}}


def clean_terminal_artifact(artifact: dict) -> dict | None:
    if not isinstance(artifact, dict) or not artifact.get("url"):
        return None
    out = {"url": artifact["url"], "text": artifact.get("text") or "",
           "ext": artifact.get("ext") or artifact.get("extension") or ""}
    for key in ("date", "size", "filename", "content_type", "source"):
        if artifact.get(key):
            out[key] = artifact[key]
    return out


def terminal_artifact_index(crawl_data: dict) -> list[dict]:
    """Deduplicated durable download/terminal-document metadata from page digests and document responses."""
    out, seen = [], set()
    candidates = []
    for page in crawl_data.get("pages") or []:
        for artifact in page.get("terminal_artifacts") or []:
            candidates.append((artifact, page.get("url")))
    for artifact in crawl_data.get("terminal_artifacts") or []:
        candidates.append((artifact, artifact.get("source") if isinstance(artifact, dict) else None))
    for artifact, fallback_source in candidates:
        clean = clean_terminal_artifact(artifact)
        if not clean:
            continue
        if fallback_source and "source" not in clean:
            clean["source"] = fallback_source
        key = spa_url_key(clean["url"])
        if key in seen:
            continue
        seen.add(key)
        out.append(clean)
    return out[:500]


DIGEST_MAX_HEADINGS = 20
DIGEST_HEADING_CHARS = 100
DIGEST_MAX_LINKS = 25
DIGEST_MAX_TABLES = 8
DIGEST_TABLE_SAMPLE_ROWS = 3
DIGEST_TEXT_PREVIEW_CHARS = 2800


def _compact_page_digest(page: dict) -> dict:
    """Bounded per-page digest persisted in m['pages'][i]['digest'] for Shot 1 visibility."""
    title = str(page.get("title") or "").strip()[:120]
    headings: list[str] = []
    heading_details: list[dict] = []
    for h in page.get("headings") or []:
        text = (h.get("text") if isinstance(h, dict) else str(h)) or ""
        text = " ".join(str(text).split())[:DIGEST_HEADING_CHARS]
        if text:
            headings.append(text)
            detail = {"text": text}
            if isinstance(h, dict) and h.get("sel"):
                detail["sel"] = str(h["sel"])[:180]
            heading_details.append(detail)
            if len(headings) >= DIGEST_MAX_HEADINGS:
                break

    links: list[dict] = []
    seen_hrefs: set[str] = set()

    def _add_link(text: str, href: str) -> None:
        href = str(href or "").strip()
        if not href or href in seen_hrefs or len(links) >= DIGEST_MAX_LINKS:
            return
        seen_hrefs.add(href)
        clean_text = " ".join(str(text or "").split())[:80]
        links.append({"text": clean_text, "href": href[:240]})

    for item in page.get("links") or []:
        if isinstance(item, dict):
            _add_link(item.get("text") or "", item.get("href") or item.get("url") or "")
        if len(links) >= DIGEST_MAX_LINKS:
            break
    if len(links) < DIGEST_MAX_LINKS:
        for group in page.get("link_groups") or []:
            if not isinstance(group, dict):
                continue
            for href, text in zip(group.get("hrefs") or [], group.get("texts") or []):
                if not str(text or "").strip():
                    continue
                _add_link(text, href)
                if len(links) >= DIGEST_MAX_LINKS:
                    break
            if len(links) >= DIGEST_MAX_LINKS:
                break
    if len(links) < DIGEST_MAX_LINKS:
        for group in page.get("link_groups") or []:
            if not isinstance(group, dict):
                continue
            for href, text in zip(group.get("hrefs") or [], group.get("texts") or []):
                _add_link(text, href)
                if len(links) >= DIGEST_MAX_LINKS:
                    break
            if len(links) >= DIGEST_MAX_LINKS:
                break

    tables: list[dict] = []
    for tbl in page.get("tables") or []:
        if not isinstance(tbl, dict) or len(tables) >= DIGEST_MAX_TABLES:
            continue
        headers = [" ".join(str(c or "").split())[:60] for c in (tbl.get("headers") or [])[:12]]
        sample_rows = []
        for row in (tbl.get("sample_rows") or [])[:DIGEST_TABLE_SAMPLE_ROWS]:
            if isinstance(row, (list, tuple)):
                sample_rows.append([" ".join(str(c or "").split())[:80] for c in row[:12]])
        if any(headers) or sample_rows:
            entry = {"headers": headers, "sample_rows": sample_rows}
            if tbl.get("sel"):
                entry["sel"] = str(tbl["sel"])[:180]
            if isinstance(tbl.get("row_count"), int):
                entry["row_count"] = tbl["row_count"]
            tables.append(entry)
    if not tables:
        for grp in page.get("item_groups") or []:
            if not isinstance(grp, dict) or not grp.get("table_headers") or len(tables) >= DIGEST_MAX_TABLES:
                continue
            headers = [" ".join(str(c or "").split())[:60] for c in (grp.get("table_headers") or [])[:12]]
            sample_rows = []
            for sample_key in ("sample_text", "second_text"):
                val = " ".join(str(grp.get(sample_key) or "").split())[:80]
                if val:
                    sample_rows.append([val])
            tables.append({"headers": headers, "sample_rows": sample_rows[:DIGEST_TABLE_SAMPLE_ROWS]})
    if len(tables) < DIGEST_MAX_TABLES:
        for kv in page.get("kv_tables") or []:
            if not isinstance(kv, dict) or len(tables) >= DIGEST_MAX_TABLES:
                continue
            rows = []
            for row in (kv.get("rows") or [])[:DIGEST_TABLE_SAMPLE_ROWS]:
                if isinstance(row, (list, tuple)) and len(row) >= 2:
                    rows.append([" ".join(str(row[0] or "").split())[:80],
                                 " ".join(str(row[1] or "").split())[:80]])
            if rows:
                tables.append({"headers": [], "sample_rows": rows})

    kv_tables: list[dict] = []
    for kv in page.get("kv_tables") or []:
        if not isinstance(kv, dict) or len(kv_tables) >= 4:
            continue
        rows = []
        for row in (kv.get("rows") or [])[:14]:
            if isinstance(row, (list, tuple)) and len(row) >= 2:
                rows.append([" ".join(str(row[0] or "").split())[:60],
                             " ".join(str(row[1] or "").split())[:100]])
        if rows:
            entry = {"rows": rows, "n_rows": kv.get("n_rows", len(rows))}
            if kv.get("sel"):
                entry["sel"] = str(kv["sel"])[:180]
            kv_tables.append(entry)

    item_groups: list[dict] = []
    for grp in page.get("item_groups") or []:
        if not isinstance(grp, dict) or len(item_groups) >= 6:
            continue
        fields = []
        for field in (grp.get("fields") or [])[:8]:
            if not isinstance(field, dict) or not field.get("rel"):
                continue
            compact = {"rel": str(field.get("rel"))[:100]}
            for key in ("name", "header", "tag"):
                if field.get(key):
                    compact[key] = " ".join(str(field[key]).split())[:60]
            fields.append(compact)
        entry = {"item_sel": str(grp.get("item_sel") or "")[:180], "count": grp.get("count", 0), "fields": fields}
        if grp.get("table_headers"):
            entry["table_headers"] = [" ".join(str(h or "").split())[:60]
                                      for h in (grp.get("table_headers") or [])[:12]]
        item_groups.append(entry)

    pre_blocks: list[dict] = []
    for pre in page.get("pre_blocks") or []:
        if not isinstance(pre, dict) or len(pre_blocks) >= 3:
            continue
        lines = [str(line)[:220] for line in (pre.get("lines") or [])[:40]]
        if lines:
            entry = {"lines": lines, "line_count": pre.get("line_count", len(lines)), "first_line": 1}
            if pre.get("sel"):
                entry["sel"] = str(pre["sel"])[:180]
            pre_blocks.append(entry)

    raw_preview = str(page.get("text_preview") or "").strip()
    if raw_preview:
        text_preview = raw_preview[:DIGEST_TEXT_PREVIEW_CHARS]
    else:
        parts: list[str] = []
        if title:
            parts.append(title)
        parts.extend(headings[:10])
        for lf in (page.get("text_leaves") or [])[:20]:
            if isinstance(lf, dict) and lf.get("text"):
                parts.append(str(lf["text"]).strip())
        for kv in (page.get("kv_tables") or [])[:2]:
            for row in (kv.get("rows") or [])[:8]:
                if isinstance(row, (list, tuple)) and len(row) >= 2:
                    parts.append(f"{row[0]}: {row[1]}")
        for grp in (page.get("item_groups") or [])[:3]:
            if isinstance(grp, dict) and grp.get("sample_text"):
                parts.append(str(grp["sample_text"]).strip())
        text_preview = "\n".join(dict.fromkeys(p for p in parts if p))[:DIGEST_TEXT_PREVIEW_CHARS]

    return {
        "title": title,
        "headings": headings,
        "heading_details": heading_details,
        "links": links,
        "tables": tables,
        "kv_tables": kv_tables,
        "item_groups": item_groups,
        "pre_blocks": pre_blocks,
        "text_preview": text_preview,
    }


def page_index(crawl_data, cfg, templates):
    """Instance-level index: every crawled page (title, h1, headings, compact digest) and every in-site link seen
    (anchor texts), even pages never visited. This is what lets a nav task open a deep page in one shot."""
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
        artifacts = [clean for a in (p.get("terminal_artifacts") or [])
                     if (clean := clean_terminal_artifact(a))]
        digest = _compact_page_digest(p)
        pages.append({"url": p["url"], "title": p.get("title", "")[:120],
                      "h1": next((h["text"] for h in p.get("headings", []) if h["tag"] == "h1"), "")[:120],
                      "headings": [h["text"][:DIGEST_HEADING_CHARS] for h in p.get("headings", [])[:DIGEST_MAX_HEADINGS]],
                      "template": t["id"] if t else None,
                      "digest": digest,
                      **({"content_type": p["content_type"]} if p.get("content_type") else {}),
                      **({"controls": controls} if controls else {}),
                      **({"terminal_artifacts": artifacts} if artifacts else {})})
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
            form = {"id": f"F{i + 1}", "selector": f["sel"], "method": f["method"], "action": f["action"],
                    "fields": fields, "submit": f.get("submit"), "submit_text": f.get("submit_text")}
            hidden = sanitize_hidden_inputs(f)
            if hidden:
                form["hidden"] = hidden
            out.append(form)
    return out


def assign_forms(m, pages_by_url, crawl_data=None):
    """Forms per PAGE (pages of one template can carry different forms on small sites) and per template (union),
    with site-wide unique ids F1..Fn. Code only; forms are never submitted while mapping."""
    n, by_sig = 0, {}

    def with_probe_metadata(f, digest):
        if not crawl_data or not digest:
            return f
        raw = next((x for x in digest.get("forms") or [] if x.get("sel") == f.get("selector")), None)
        if not raw:
            return f
        for inp in raw.get("inputs") or []:
            template = result_template_for_form(crawl_data, digest.get("url"), raw.get("action"),
                                                raw.get("sel"), inp.get("sel"))
            if template:
                return {**f, "result_url_template": template}
        return f

    def ident(f):
        nonlocal n
        sig = (f["selector"], tuple(sorted(f["fields"])))
        if sig not in by_sig:
            n += 1
            by_sig[sig] = f"F{n}"
        return {**f, "id": by_sig[sig]}

    for p in m.get("pages", []):
        digest = pages_by_url.get(p["url"])
        p["forms"] = [ident(with_probe_metadata(f, digest)) for f in template_forms(digest)]
    for t in m["templates"]:
        seen, forms = set(), []
        for u in t["examples"]:
            digest = pages_by_url.get(u)
            for f in template_forms(digest):
                f = ident(with_probe_metadata(f, digest))
                if f["id"] not in seen:
                    seen.add(f["id"])
                    forms.append(f)
        t["forms"] = forms


def migrate_forms(site, log=print):
    """Schema migration for maps built before per-page forms: no model call, new version, same parent chain."""
    import copy
    m = store.get(site)
    crawl_data = json.loads((DATA / f"crawl_{safe_site_filename(site)}.json").read_text(encoding="utf-8"))
    pages_by_url = {p["url"]: p for p in crawl_data["pages"]}
    m2 = copy.deepcopy(m)
    v0 = m2.pop("version")
    m2.pop("parent", None)
    assign_forms(m2, pages_by_url, crawl_data)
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
