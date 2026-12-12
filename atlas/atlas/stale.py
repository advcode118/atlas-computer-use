"""Staleness by inspecting beneath the page: per template, load fresh instances and check (1) every stored selector,
(2) the DOM fingerprint, (3) JSON endpoint shapes. Status: fresh | drift | broken. An endpoint that does not answer
(timeout, unreachable) or answers 5xx is an outage, not drift: those rows are site_down | unreachable (siteprobe
vocabulary), never broken. Then heal: re-map only the broken templates into a new CANDIDATE version, activate it
only if it verifies; the old version stays for rollback."""
from __future__ import annotations

import json
import os
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from playwright.sync_api import sync_playwright

from . import auth, simulate, store
from .auth import ctx_kwargs
from .codegen import classify
from .crawl import DIGEST_JS, UA, json_shape, visit, Recorder
from .nollm_map import read_only_eligible
from .rt import KV_JS, LINKS_JS, LIST_JS, READ_JS
from .sites import safe_site_filename, same_host
from .verify import Settle

DATA = Path(os.environ.get("ATLAS_DATA") or str(Path(__file__).resolve().parent.parent / "data"))


def _fresh_urls(m, t, page, n=2):
    """Instances to check: one known example + new URLs reached through connectors into this template."""
    urls = [t["examples"][0]]
    for c in m["connectors"]:
        if c["to"] != t["id"] or len(urls) > n:
            continue
        src = next((x for x in m["templates"] if x["id"] == c["from"]), None)
        if not src:
            continue
        try:
            page.goto(src["examples"][-1], wait_until="domcontentloaded", timeout=30000)
            links = page.evaluate(LINKS_JS, [c["link_sel"]])
            required = c.get("presence", 1.0) >= 1.0 and c.get("verified_presence", 1) >= REQUIRED
            if not links and required and Settle()(page):  # links a JS app draws after load
                links = page.evaluate(LINKS_JS, [c["link_sel"]])
            for a in links[:40]:
                ct = classify(m, a["href"])
                if ct and ct["id"] == t["id"] and a["href"] not in urls and a["href"] not in t["examples"]:
                    urls.append(a["href"])
                    break
        except Exception:
            pass
    return urls[: n + 1]


REQUIRED = 0.95  # only elements seen on >=95% of instances can make a template "broken" (others are optional)
DRIFT = 0.85     # DOM fingerprint similarity below this is drift


def _req(x):
    return x.get("stability", 1.0) >= REQUIRED


def check_template(m, t, page) -> dict:
    urls = _fresh_urls(m, t, page)
    stable = set(t["fingerprint"]["stable_tokens"])
    pages, problems = [], []
    for u in urls:
        try:
            page.goto(u, wait_until="domcontentloaded", timeout=30000)
        except Exception as e:
            problems.append(f"load failed {u}: {str(e)[:60]}")
            continue
        r = {"url": u, "missing": [], "missing_optional": []}
        settle = Settle()  # this loaded page: at most one network-idle wait, only when a required element misses

        checks = []
        for f in t["fields"]:
            checks.append({"kind": "field", "obj": f, "required": _req(f),
                           "read": lambda f=f: page.evaluate(READ_JS, [f["selector"], f["attr"], None]) not in (None, "")})
        for lst in t["lists"]:
            checks.append({"kind": "list", "obj": lst, "required": _req(lst),
                           "read": lambda lst=lst: page.evaluate(LIST_JS, [lst["item_selector"], [
                               {"name": x["name"], "rel": x["rel"], "attr": x["attr"]} for x in lst["fields"]], 3])})
        for k in t["kv"]:
            checks.append({"kind": "kv", "obj": k, "required": _req(k),
                           "read": lambda k=k: page.evaluate(KV_JS, [k["selector"]])})
        for c in m["connectors"]:
            required_connector = c.get("presence", 1.0) >= 1.0
            if (c["from"] == t["id"] and c.get("labelled") and required_connector
                    and c.get("verified_presence", 1) >= REQUIRED and c.get("role") != "next_page"):
                checks.append({"kind": "connector", "obj": c, "required": True,
                               "read": lambda c=c: page.evaluate(LINKS_JS, [c["link_sel"]])})

        first = []
        for chk in checks:
            try:
                got = bool(chk["read"]())
            except Exception:
                got = False
            first.append(got)
        settled = any(not got and chk["required"] for got, chk in zip(first, checks)) and settle(page)
        for got0, chk in zip(first, checks):
            got = chk["read"]() if settled else got0
            if got:
                continue
            obj, kind = chk["obj"], chk["kind"]
            if kind == "field":
                where = r["missing"] if chk["required"] else r["missing_optional"]
                where.append(f"field {obj['name']} ({obj['selector']})")
            elif kind == "list":
                where = r["missing"] if chk["required"] else r["missing_optional"]
                where.append(f"list {obj['name']} ({obj['item_selector']})")
            elif kind == "kv":
                where = r["missing"] if chk["required"] else r["missing_optional"]
                where.append(f"kv {obj['name']} ({obj['selector']})")
            else:
                r["missing"].append(f"connector {obj['id']} {obj.get('name')} ({obj['link_sel']})")

        def similarity():
            return round(len(set(page.evaluate(DIGEST_JS)["skeleton"]) & stable) / max(1, len(stable)), 3)
        r["fingerprint"] = similarity()
        if r["fingerprint"] < DRIFT and settle(page):  # the app shell, not yet the rendered page
            r["fingerprint"] = similarity()
        pages.append(r)
    if not pages:
        return {"template": t["id"], "status": "unknown", "confidence": 0.0, "problems": problems}
    broken = [p for p in pages if p["missing"]]
    fp = min(p["fingerprint"] for p in pages)
    status = "broken" if broken else ("drift" if fp < DRIFT else "fresh")
    # confidence: how many instances back the verdict, and how decisive the fingerprint is
    conf = round(min(1.0, len(pages) / 3) * (1.0 if status != "drift" else 0.6), 2)
    return {"template": t["id"], "status": status, "confidence": conf, "fingerprint_min": fp,
            "checked": [p["url"] for p in pages], "missing": sorted({x for p in pages for x in p["missing"]}),
            "missing_optional": sorted({x for p in pages for x in p["missing_optional"]}), "problems": problems}


def _outage_status(e: Exception) -> str:
    """site_down | unreachable | broken: an outage is the site's state, not drift in the map."""
    import urllib.error
    if isinstance(e, urllib.error.HTTPError):
        return "site_down" if e.code >= 500 else "broken"
    if isinstance(e, (urllib.error.URLError, TimeoutError, ConnectionError, OSError)):
        return "unreachable"
    return "broken"  # answered but unparsable, etc: the endpoint itself drifted


def _shape_matches(want, got) -> bool:
    """Whether a current canonical ``json_shape`` still satisfies the stored endpoint shape.

    Older maps used scalar placeholders (commonly ``1``) only to record key presence, so a
    non-string scalar in the stored shape is a wildcard. Canonical type-name strings, dict key
    sets and list item structure must match. An empty list establishes the array type but no
    item shape, so it cannot contradict the stored item shape by itself.
    """
    if isinstance(want, dict):
        return (isinstance(got, dict) and set(want) == set(got)
                and all(_shape_matches(want[key], got[key]) for key in want))
    if isinstance(want, list):
        if not isinstance(got, list):
            return False
        if not want or not got:
            return True
        return len(want) == len(got) and all(_shape_matches(want_item, got_item) for want_item, got_item in zip(want, got))
    if isinstance(want, str):
        return want == got
    return True  # legacy presence-only scalar in pre-canonical maps


def _redacted_url(url: str) -> str:
    """Redirect target safe to put in a report: no query, fragment or userinfo parameters."""
    try:
        p = urlsplit(url)
    except ValueError:
        return "<unparseable URL>"
    return urlunsplit((p.scheme, p.netloc.rsplit("@", 1)[-1], p.path, "", ""))


class DisallowedRedirect(Exception):
    """An endpoint redirect target failed the read-only or same-site check."""


class CheckedRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Validate every redirect target before urllib follows it."""

    def __init__(self, root_url: str):
        super().__init__()
        self.root_url = root_url

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not read_only_eligible("GET", newurl) or not same_host(newurl, self.root_url):
            raise DisallowedRedirect(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def check_endpoints(m) -> list[dict]:
    from urllib.parse import quote
    out = []
    for a in m.get("site_actions", []):
        if a["kind"] != "http_json":
            continue
        url = a["url_template"].replace("{query}", "test").replace("{limit}", "3")
        for p in a.get("params") or []:  # other slots (e.g. a path {id}) take the value seen while mapping
            if p.get("default") is not None:
                url = url.replace("{" + p["name"] + "}", quote(str(p["default"]), safe=""))
        root_url = m.get("base_url") or m.get("site") or url
        if not same_host(url, root_url):
            out.append({"action": a["name"], "status": "blocked",
                        "error": "endpoint is off the configured site; not replayed"})
            continue
        if not read_only_eligible("GET", url):
            out.append({"action": a["name"], "status": "blocked",
                        "error": "endpoint is not read-only and credential-free; not replayed"})
            continue
        try:
            opener = urllib.request.build_opener(CheckedRedirectHandler(root_url))
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            body = json.loads(opener.open(req, timeout=15).read())
            want = a.get("endpoint_shape") or {}
            same = (isinstance(body, (dict, list)) and isinstance(want, (dict, list))
                    and _shape_matches(want, json_shape(body)))
            out.append({"action": a["name"], "status": "fresh" if same else "broken", "keys": list(body)[:8] if isinstance(body, dict) else None})
        except DisallowedRedirect as e:
            out.append({"action": a["name"], "status": "blocked",
                        "error": f"redirect target is not read-only and same-site; not followed: {_redacted_url(str(e))}"[:160]})
        except Exception as e:
            out.append({"action": a["name"], "status": _outage_status(e), "error": str(e)[:120]})
    return out


def check(site: str, templates: list[str] | None = None, log=print) -> dict:
    with auth.signed_in(site):
        return _check(site, templates, log)


def _check(site: str, templates: list[str] | None = None, log=print) -> dict:
    m = store.get(site)
    t0 = time.perf_counter()
    res = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        ctx = browser.new_context(user_agent=UA, **ctx_kwargs())
        sim = simulate.install(ctx)
        page = ctx.new_page()
        if auth.split(site)[1] != auth.ANON:
            page.goto(m["base_url"], wait_until="domcontentloaded")
            if auth.logged_out(page):
                browser.close()
                log(f"  {site}: signed out at {page.url}: auth_expired (sign in again; the map is not touched)")
                return {"site": site, "version": m["version"], "status": "auth_expired", "templates": [], "endpoints": [],
                        "took_s": round(time.perf_counter() - t0, 1)}
        for t in m["templates"]:
            if templates and t["id"] not in templates:
                continue
            r = check_template(m, t, page)
            res.append(r)
            log(f"  {t['id']:<28} {r['status']:<7} conf {r['confidence']}  fingerprint {r.get('fingerprint_min')}  "
                f"missing {r.get('missing', [])}")
        browser.close()
    eps = check_endpoints(m)
    for e in eps:
        log(f"  endpoint {e['action']:<20} {e['status']}")
    out = {"site": site, "version": m["version"], "simulated": sim, "templates": res, "endpoints": eps,
           "took_s": round(time.perf_counter() - t0, 1)}
    store.log_event(site, m["version"], "stale_check", json.dumps({t["template"]: t["status"] for t in res}))
    return out


def heal(site: str, report: dict, model: str = "gpt-6.1-sol", log=print) -> dict | None:
    with auth.signed_in(site):
        return _heal(site, report, model, log)


def _heal(site: str, report: dict, model: str = "gpt-6.1-sol", log=print) -> dict | None:
    """Re-map only broken templates: re-visit their pages (under the same conditions), keep the rest of the
    cached crawl, label + verify only those templates, save as a new version with parent = current."""
    m = store.get(site)
    if report.get("status") == "auth_expired":
        log("signed out: no heal (healing now would map signed-out pages under a signed-in key)")
        return None
    broken = [t["template"] for t in report["templates"] if t["status"] == "broken"]
    if not broken:
        log("nothing broken: no re-map")
        return None
    cached = json.loads((DATA / f"crawl_{safe_site_filename(site)}.json").read_text(encoding="utf-8"))
    bt = [t for t in m["templates"] if t["id"] in broken]
    redo = {u for t in bt for u in t["examples"]}
    log(f"re-visiting {len(redo)} pages of {broken}")
    pages = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        for p in cached["pages"]:
            if p["url"] in redo:
                ctx = browser.new_context(user_agent=UA, **ctx_kwargs())
                simulate.install(ctx)
                pg = ctx.new_page()
                rec = Recorder(pg)
                try:
                    pages.append(visit(pg, rec, p["url"]))
                except Exception as e:
                    log(f"  ! {p['url']}: {e}")
                ctx.close()
            else:
                pages.append(p)
        browser.close()
    crawl_data = {**cached, "pages": pages}
    from .mapper import map_site
    only = [t["cluster_id"] for t in bt] + broken
    return map_site(site, model=model, only=only, parent=m["version"], crawl_data=crawl_data, log=log)
