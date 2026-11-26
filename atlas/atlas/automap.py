"""Map a site on first contact when it has no active map (code-only labels: zero model calls).

Before 21 Nov a task on an unmapped site just failed with "no active map". Now solve_script calls ensure_map: it
registers a generic config from the task's start URL (sites.auto_config, no site-specific hints), crawls, labels
by code (nollm_map) and activates the map if it has anything usable. One mapper per site at a time; other tasks
for the same site wait for it. If the crawl only saw a bot challenge or a server error, the reason is returned as
external (the site's state, not an Atlas failure) and nothing is bypassed. ATLAS_AUTOMAP=0 turns this off.
"""
from __future__ import annotations

import json
import os
import threading

from . import auth, siteprobe, store
from .sites import validate_site_key

_LOCKS: dict[str, threading.Lock] = {}
_GUARD = threading.Lock()


def ON() -> bool:
    return os.environ.get("ATLAS_AUTOMAP", "1") == "1"


def _crawl_block(site: str) -> str | None:
    """External reason when every page the crawl kept is a challenge, a refusal or a server error."""
    from .mapper import crawl_cache_path
    p = crawl_cache_path(site)
    if not p.exists():
        return None
    crawl = json.loads(p.read_text(encoding="utf-8"))
    pages = crawl.get("pages", [])
    if not pages and crawl.get("errors"):
        # Nothing loaded in the browser while a plain GET of the start URL worked (checked before crawling): the site
        # refuses the browser (e.g. adaic.org resets HTTP/2 for headless Chromium). Not bypassed.
        e = crawl["errors"][0]
        return f"browser_blocked: {e['error'][:160]} (plain HTTP gets the page; not bypassed)"
    bad = []
    for pg in pages:
        v = siteprobe.verdict(pg.get("status"), pg.get("title") or "")
        if v == "ok":
            return None
        bad.append((v, pg.get("status"), pg.get("title")))
    if not bad:
        return None
    v, st, ti = bad[0]
    return f"{'bot_challenge' if v == 'refused' else v}: HTTP {st}" + (f" ({ti!r})" if ti else "") + \
        f" on all {len(bad)} crawled page(s)"


def ensure_map(site: str, start_url: str | None, mapper=None, log=lambda *a: None) -> tuple[dict | None, dict]:
    """(active map or None, info). info: {"mapped": bool, "external": reason|None, "error": str|None, "cost": $}."""
    validate_site_key(site)
    info = {"mapped": False, "external": None, "error": None, "cost": 0.0}
    m = store.get(site)
    if m or not ON() or not start_url:
        if not m:
            info["error"] = "no active map" + ("" if start_url else " and no start URL")
        return m, info
    if "#" in site:
        return None, {"mapped": False, "external": None,
                      "error": "signed-in state must be mapped explicitly with `atlas map --state`", "cost": 0.0}
    with _GUARD:
        lock = _LOCKS.setdefault(site, threading.Lock())
    with lock:
        m = store.get(site)  # another task mapped it while this one waited
        if m:
            return m, info
        with auth.anonymous():
            pre = siteprobe.probe(start_url)
            why = siteprobe.external_reason(pre)
            if why:  # down or challenged right now: do not crawl, do not cache a broken crawl
                info["external"] = why
                return None, info
            from .sites import SITES, auto_config, register
            if site not in SITES or not SITES[site].get("seeds"):
                register(site, auto_config(start_url))
            try:
                if mapper is None:
                    # Code-only labellers are passed explicitly so no process-wide model monkeypatching is needed.
                    from . import mapper as _mapper
                    from .nollm_map import MODEL_TAG, label_templates, site_actions
                    r = _mapper.map_site(site, model=MODEL_TAG, log=log, labeller=label_templates, actions=site_actions,
                                         recrawl=True)
                else:
                    r = mapper(site)
                info["cost"] = r.get("cost", 0.0)
            except Exception as e:  # noqa: BLE001 - a failed crawl leaves the task unanswered, never wrong
                info["error"] = f"mapping failed: {type(e).__name__}: {str(e)[:200]}"
                return None, info
        m = store.get(site)
        info["mapped"] = bool(m)
        if not m:
            info["external"] = _crawl_block(site)
            if not info["external"]:
                info["error"] = "mapped, but no template had anything usable (map kept as candidate)"
        return m, info
