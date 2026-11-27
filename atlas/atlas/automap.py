"""Map a site on first contact when it has no active map (code-only labels: zero model calls).

Before 21 Nov a task on an unmapped site just failed with "no active map". Now solve_script calls ensure_map: it
registers a generic config from the task's start URL (sites.auto_config, no site-specific hints), crawls, labels
by code (nollm_map) and activates the map if it has anything usable. One mapper per site at a time; other tasks
for the same site wait for it. If the crawl only saw a bot challenge or a server error, the reason is returned as
external (the site's state, not an Atlas failure) and nothing is bypassed. ATLAS_AUTOMAP=0 turns this off.

A later task on the same still-unmapped site whose start URL the auto config does not have yet adds it as a seed (up
to MAX_SEEDS): that page may be the entry point the first crawl never reached (a search-first app, a deep page). A
failed attempt is remembered per (site, seeds) for ATLAS_AUTOMAP_RETRY_S seconds, so tasks do not re-crawl the same
failing seeds one after another; a new seed is a new attempt at once. Anonymous only: a signed-in key is never
auto-mapped (map that login state explicitly).
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from urllib.parse import urldefrag, urlparse

from . import auth, siteprobe, store

_LOCKS: dict[str, threading.Lock] = {}
_GUARD = threading.Lock()
MAX_SEEDS = 8
_FAILED: dict[tuple, tuple[float, dict]] = {}  # (site, sorted seeds) -> (when, info) of the last failed attempt


def ON() -> bool:
    return os.environ.get("ATLAS_AUTOMAP", "1") == "1"


def retry_s() -> float:
    try:
        return float(os.environ.get("ATLAS_AUTOMAP_RETRY_S", "900"))
    except ValueError:
        return 900.0


def with_seed(cfg: dict, url: str) -> tuple[dict, bool]:
    """(config, changed): an auto config with the task's start URL appended as a seed, when it is a same-site
    http(s) page the config does not have yet and there is room. Hand-written configs are never changed."""
    url = urldefrag(url)[0]
    seeds = list(cfg.get("seeds") or [])
    p = urlparse(url)
    if (not cfg.get("auto") or p.scheme not in ("http", "https") or not p.netloc or url in seeds
            or len(seeds) >= MAX_SEEDS or not re.search(cfg["allow"], url) or re.search(cfg["deny"], url)):
        return cfg, False
    return {**cfg, "seeds": seeds + [url]}, True


def _crawl_block(site: str) -> str | None:
    """External reason when every page the crawl kept is a challenge, a refusal or a server error."""
    from .mapper import DATA
    p = DATA / f"crawl_{site}.json"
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
    info = {"mapped": False, "external": None, "error": None, "cost": 0.0}
    m = store.get(site)
    if m or not ON() or not start_url:
        if not m:
            info["error"] = "no active map" + ("" if start_url else " and no start URL")
        return m, info
    if auth.split(site)[1] != auth.ANON:  # never crawl a signed-in key without its sign-in, logout guard and deny list
        info["error"] = f"no active map for signed-in key {site}: automap maps anonymous sites only (map this login state first)"
        return None, info
    with _GUARD:
        lock = _LOCKS.setdefault(site, threading.Lock())
    with lock:
        m = store.get(site)  # another task mapped it while this one waited
        if m:
            return m, info
        from .sites import SITES, auto_config, register
        cfg = SITES.get(site)
        if not cfg or not cfg.get("seeds"):
            cfg, changed = auto_config(start_url), True
        else:
            cfg, changed = with_seed(cfg, start_url)
        key = (site, tuple(sorted(cfg["seeds"])))
        hit = _FAILED.get(key)
        if hit and time.time() - hit[0] < retry_s():  # same seeds failed a moment ago: do not crawl them again
            return None, {**hit[1], "cost": 0.0, "cached": True, "error": (hit[1].get("error") or "automap failed") +
                          f" (these {len(cfg['seeds'])} seed(s) failed {time.time() - hit[0]:.0f} s ago; not re-crawled "
                          "until ATLAS_AUTOMAP_RETRY_S passes or a task brings a new start URL)"}
        pre = siteprobe.probe(start_url)
        why = siteprobe.external_reason(pre)
        if why:  # down or challenged right now: do not crawl, do not cache a broken crawl
            info["external"] = why
            return None, info
        if changed:
            register(site, cfg)
        try:
            if mapper is None:
                # Code-only labellers, called directly: nollm_map.map_site_nollm swaps llm.call process-wide,
                # which would break other tasks' model calls in a parallel batch.
                from . import mapper as _mapper
                from .nollm_map import MODEL_TAG, label_templates, site_actions
                r = _mapper.map_site(site, model=MODEL_TAG, log=log, labeller=label_templates, actions=site_actions,
                                     recrawl=True)
            else:
                r = mapper(site)
            info["cost"] = r.get("cost", 0.0)
        except Exception as e:  # noqa: BLE001 - a failed crawl leaves the task unanswered, never wrong
            info["error"] = f"mapping failed: {type(e).__name__}: {str(e)[:200]}"
            _FAILED[key] = (time.time(), dict(info))
            return None, info
        m = store.get(site)
        info["mapped"] = bool(m)
        if not m:
            info["external"] = _crawl_block(site)
            if not info["external"]:
                info["error"] = "mapped, but no template had anything usable (map kept as candidate)"
            _FAILED[key] = (time.time(), dict(info))
        else:
            _FAILED.pop(key, None)
        return m, info
