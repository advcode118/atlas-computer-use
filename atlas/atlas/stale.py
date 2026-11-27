"""Staleness by inspecting beneath the page: per template, load fresh instances and check (1) every stored selector,
(2) the DOM fingerprint, (3) JSON endpoint shapes. Status: fresh | drift | broken. An endpoint that does not answer
(timeout, unreachable) or answers 5xx is an outage, not drift: those rows are site_down | unreachable (siteprobe
vocabulary), never broken. Then heal: re-map only the broken templates into a new CANDIDATE version, activate it
only if it verifies; the old version stays for rollback."""
from __future__ import annotations

import json
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

from . import auth, simulate, store
from .auth import ctx_kwargs
from .codegen import classify
from .crawl import DIGEST_JS, UA, json_shape, visit, Recorder
from .rt import KV_JS, LINKS_JS, LIST_JS, READ_JS

DATA = Path(__file__).resolve().parent.parent / "data"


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
            for a in page.evaluate(LINKS_JS, [c["link_sel"]])[:40]:
                ct = classify(m, a["href"])
                if ct and ct["id"] == t["id"] and a["href"] not in urls and a["href"] not in t["examples"]:
                    urls.append(a["href"])
                    break
        except Exception:
            pass
    return urls[: n + 1]


REQUIRED = 0.95  # only elements seen on >=95% of instances can make a template "broken" (others are optional)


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
        for f in t["fields"]:
            v = page.evaluate(READ_JS, [f["selector"], f["attr"], None])
            if v in (None, ""):
                (r["missing"] if _req(f) else r["missing_optional"]).append(f"field {f['name']} ({f['selector']})")
        for lst in t["lists"]:
            items = page.evaluate(LIST_JS, [lst["item_selector"], [{"name": x["name"], "rel": x["rel"], "attr": x["attr"]} for x in lst["fields"]], 3])
            if not items:
                (r["missing"] if _req(lst) else r["missing_optional"]).append(f"list {lst['name']} ({lst['item_selector']})")
        for k in t["kv"]:
            if not page.evaluate(KV_JS, [k["selector"]]):
                (r["missing"] if _req(k) else r["missing_optional"]).append(f"kv {k['name']} ({k['selector']})")
        for c in m["connectors"]:
            if c["from"] == t["id"] and c.get("labelled") and c.get("verified_presence", 1) >= REQUIRED and c.get("role") != "next_page":
                if not page.evaluate(LINKS_JS, [c["link_sel"]]):
                    r["missing"].append(f"connector {c['id']} {c.get('name')} ({c['link_sel']})")
        d = page.evaluate(DIGEST_JS)
        sk = set(d["skeleton"])
        r["fingerprint"] = round(len(sk & stable) / max(1, len(stable)), 3)
        pages.append(r)
    if not pages:
        return {"template": t["id"], "status": "unknown", "confidence": 0.0, "problems": problems}
    broken = [p for p in pages if p["missing"]]
    fp = min(p["fingerprint"] for p in pages)
    status = "broken" if broken else ("drift" if fp < 0.85 else "fresh")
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


def check_endpoints(m) -> list[dict]:
    out = []
    for a in m.get("site_actions", []):
        if a["kind"] != "http_json":
            continue
        url = a["url_template"].replace("{query}", "test").replace("{limit}", "3")
        try:
            import urllib.request
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            body = json.loads(urllib.request.urlopen(req, timeout=15).read())
            same = json_shape(body).keys() == (a.get("endpoint_shape") or {}).keys() if isinstance(body, dict) else False
            out.append({"action": a["name"], "status": "fresh" if same else "broken", "keys": list(body)[:8] if isinstance(body, dict) else None})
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
    cached = json.loads((DATA / f"crawl_{site}.json").read_text(encoding="utf-8"))
    bt = [t for t in m["templates"] if t["id"] in broken]
    redo = {u for t in bt for u in t["examples"]}
    log(f"re-visiting {len(redo)} pages of {broken}")
    pages = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        for p in cached["pages"]:
            if p["url"] in redo:
                ctx = browser.new_context(user_agent=UA, service_workers="block", **ctx_kwargs())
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
