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

import inspect
import json
import os
import re
import threading
import time
from urllib.parse import urlparse

from . import auth, siteprobe, store
from .sites import safe_site_filename, same_host

_LOCKS: dict[str, threading.Lock] = {}
_GUARD = threading.RLock()
MAX_SEEDS = 8
_FAILED: dict[tuple, tuple[float, dict]] = {}  # (site, sorted seeds) -> (when, info) of the last failed attempt


def ON() -> bool:
    return os.environ.get("ATLAS_AUTOMAP", "1") == "1"


def FAST_ON() -> bool:
    return os.environ.get("ATLAS_AUTOMAP_FAST", "1") == "1"


def fast_crawl_config(cfg: dict) -> dict:
    """A tight first-contact crawl derived from cfg. The saved site config itself is never mutated."""
    fast = dict(cfg)
    fast.update({
        "max_pages": min(cfg.get("max_pages", 60), int(os.environ.get("ATLAS_FAST_MAX_PAGES", "3"))),
        "per_shape": min(cfg.get("per_shape", 10), 2),
        "crawl_budget_s": float(os.environ.get("ATLAS_FAST_CRAWL_BUDGET_S", "5.0")),
        "mapping_budget_s": float(os.environ.get("ATLAS_FAST_MAP_BUDGET_S", os.environ.get("ATLAS_AUTOMAP_BUDGET_S", "8.0"))),
        "min_pages": 1,
        "delay_s": min(cfg.get("delay_s", 0.7), 0.15),
        "settle_ms": 800,
        "block_media": True,
        "probe_terms": (cfg.get("probe_terms") or [])[:1],
        "probe_focus_wait_ms": int(os.environ.get("ATLAS_FAST_PROBE_FOCUS_WAIT_MS", "25")),
        "probe_typing_delay_ms": int(os.environ.get("ATLAS_FAST_PROBE_TYPING_DELAY_MS", "5")),
        "probe_typing_wait_ms": int(os.environ.get("ATLAS_FAST_PROBE_TYPING_WAIT_MS", "100")),
        "probe_submit_wait_ms": int(os.environ.get("ATLAS_FAST_PROBE_SUBMIT_WAIT_MS", "100")),
        "verify_max_pages": 1,
        "verify_settle_ms": 900,
        "verify_block_media": True,
    })
    return fast


def _accepted_kwargs(fn, kwargs: dict) -> dict:
    """Drop optional fast-mode kwargs a test double with the old fixed signature cannot accept."""
    if not kwargs:
        return kwargs
    try:
        params = inspect.signature(fn).parameters.values()
    except (TypeError, ValueError):
        return kwargs
    params = list(params)
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params):
        return kwargs
    return {k: v for k, v in kwargs.items() if any(p.name == k for p in params)}


def retry_s() -> float:
    try:
        return float(os.environ.get("ATLAS_AUTOMAP_RETRY_S", "900"))
    except ValueError:
        return 900.0


def _seed_url(url: str) -> str:
    """Canonical seed identity: lowercase scheme/host, no default port, root path; noise fragments stripped,
    while #/route and #!route remain distinct SPA locations."""
    try:
        p = urlparse(url)
    except ValueError:
        return url.split("#", 1)[0]
    scheme = p.scheme.lower()
    try:
        port = p.port
    except ValueError:
        port = None
    host = (p.hostname or "").lower()
    if host:
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        userinfo = ""
        if p.username:
            userinfo = p.username
            if p.password is not None:
                userinfo += ":" + p.password
            userinfo += "@"
        netloc = userinfo + host
        default_port = {"http": 80, "https": 443}.get(scheme)
        if port is not None and port != default_port:
            netloc += f":{port}"
    else:
        netloc = p.netloc.lower()
    fragment = p.fragment if p.fragment.startswith(("/", "!")) else ""
    return p._replace(scheme=scheme, netloc=netloc, path=p.path or "/", fragment=fragment).geturl()


def _canonical_site_seed(site: str) -> str:
    """Root URL of the configured site key, used when a first-contact start URL is outside that site's scope."""
    host = site.split("#", 1)[0]
    try:
        name = urlparse("//" + host).hostname or host
    except ValueError:
        name = host
    local = name in ("localhost", "127.0.0.1", "::1", "test") or name.endswith(".test")
    return _seed_url(f"{'http' if local else 'https'}://{host}/")


def _seed_in_scope(cfg: dict, url: str, allowed_hosts: tuple[str, ...] | None = None) -> bool:
    """A seed is in scope only on the config's own host (or its www./non-www. spelling). The broad auto-config
    allow regex intentionally covers subdomains for discovered links, but shared-hosting neighbours must never
    become seeds merely because that regex matches them."""
    if allowed_hosts is not None and not siteprobe.host_allowed(url, allowed_hosts):
        return False
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.netloc or p.username or p.password:
        return False
    canonical = next((u for u in [cfg.get("base_url"), *(cfg.get("seeds") or [])] if u), None)
    if not canonical or not same_host(url, canonical):
        return False
    return bool(re.search(cfg["allow"], url)) and not re.search(cfg["deny"], url)


def with_seed(cfg: dict, url: str, allowed_hosts: tuple[str, ...] | None = None) -> tuple[dict, bool]:
    """(config, changed): an auto config with the task's start URL appended as a seed, when it is a same-host
    http(s) page the config does not have yet and there is room. Hand-written configs are never changed."""
    url = _seed_url(url)
    seeds = list(dict.fromkeys(_seed_url(s) for s in (cfg.get("seeds") or [])))
    if (not cfg.get("auto") or url in seeds or len(seeds) >= MAX_SEEDS
            or not _seed_in_scope(cfg, url, allowed_hosts)):
        return cfg, False
    return {**cfg, "seeds": seeds + [url]}, True


def _operator_scoped_cfg(cfg: dict, allowed_hosts: tuple[str, ...] | None) -> tuple[dict, list[str]]:
    """A copy of cfg whose explicit seeds are inside the exact operator envelope, plus the rejected seeds."""
    if allowed_hosts is None:
        return cfg, []
    seeds, blocked = [], []
    for raw in cfg.get("seeds") or []:
        seed = _seed_url(raw)
        if siteprobe.host_allowed(seed, allowed_hosts):
            if seed not in seeds:
                seeds.append(seed)
        else:
            blocked.append(str(raw))
    if seeds == list(cfg.get("seeds") or []):
        return cfg, blocked
    return {**cfg, "seeds": seeds}, blocked


def _prune_failed(now: float | None = None) -> None:
    now = time.time() if now is None else now
    ttl = retry_s()
    with _GUARD:
        for key, (when, _) in list(_FAILED.items()):
            if now - when >= ttl:
                _FAILED.pop(key, None)


def _remember_failure(key: tuple, info: dict) -> None:
    with _GUARD:
        _prune_failed()
        _FAILED[key] = (time.time(), dict(info))


def _forget_site_failures(site: str) -> None:
    with _GUARD:
        for key in list(_FAILED):
            if key[0] == site:
                _FAILED.pop(key, None)


def _crawl_block(site: str) -> str | None:
    """External reason when every page the crawl kept is a challenge, a refusal or a server error."""
    from .mapper import DATA
    p = DATA / f"crawl_{safe_site_filename(site)}.json"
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


def _crawl_block_detail(site: str) -> dict | None:
    """Structured external detail for the crawl-block cases reported by _crawl_block."""
    from .mapper import DATA
    p = DATA / f"crawl_{safe_site_filename(site)}.json"
    if not p.exists():
        return None
    try:
        crawl = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    pages = crawl.get("pages", [])
    if not pages and crawl.get("errors"):
        e = crawl["errors"][0]
        return {"kind": "browser_blocked", "status": None, "url": e.get("url"), "stage": "crawl",
                "evidence": e.get("error", "")[:200]}
    bad = []
    for pg in pages:
        v = siteprobe.verdict(pg.get("status"), pg.get("title") or "")
        if v == "ok":
            return None
        bad.append((v, pg))
    if not bad:
        return None
    v, pg = bad[0]
    return {"kind": "bot_challenge" if v == "refused" else v, "status": pg.get("status"),
            "url": pg.get("url"), "stage": "crawl",
            "evidence": ((pg.get("title") or "") + f" on all {len(bad)} crawled page(s)")[:200]}


def _crawl_blocks(site: str) -> list[dict]:
    from .mapper import DATA
    p = DATA / f"crawl_{safe_site_filename(site)}.json"
    if not p.exists():
        return []
    try:
        blocks = json.loads(p.read_text(encoding="utf-8")).get("blocks") or []
    except (OSError, json.JSONDecodeError):
        return []
    return [b for b in blocks if isinstance(b, dict)]


def _match_url_key(url: str) -> str:
    return _seed_url(url)


def _crawl_has_ok_page(site: str, start_url: str | None = None) -> bool:
    """True only when the crawl recorded a reachable HTTP-200 same-site page for the task's start URL."""
    from .mapper import DATA
    p = DATA / f"crawl_{safe_site_filename(site)}.json"
    if not p.exists():
        return False
    try:
        crawl = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    wanted = _match_url_key(start_url) if start_url else None
    canonical = _canonical_site_seed(site)
    for pg in crawl.get("pages") or []:
        if pg.get("status") == 200 and siteprobe.verdict(pg.get("status"), pg.get("title") or "") == "ok":
            final_url = pg.get("url") or ""
            req_url = pg.get("requested_url") or ""
            urls = [u for u in (req_url, final_url) if u]
            if not urls or any(not same_host(u, canonical) for u in urls):
                continue
            if wanted and wanted not in {_match_url_key(u) for u in urls}:
                continue
            return True
    return False


def ensure_map(site: str, start_url: str | None, mapper=None, log=lambda *a: None,
               allow_mutating_seed: bool = False, force: bool = False,
               allowed_hosts: tuple[str, ...] | None = None) -> tuple[dict | None, dict]:
    """(active map or None, info). info: {"mapped": bool, "external": reason|None, "error": str|None, "cost": $}.
    start_url is probed and may be crawled before the task runs, so callers must pass only a URL they know is safe
    to load read-only. A mutation-bearing URL must not be passed merely because loading it is the task's action;
    allow_mutating_seed is an explicit escape hatch for callers that intentionally accept that side effect.
    force=True attempts a fresh map even when an active map exists; callers use it only with staleness evidence."""
    info = {"mapped": False, "external": None, "external_detail": None, "blocks": [], "error": None, "cost": 0.0}
    envelope = siteprobe.normalize_allowed_hosts(allowed_hosts)
    if envelope is not None and not siteprobe.host_allowed(site.split("#", 1)[0], envelope):
        info["error"] = "host outside operator allowed host scope"
        info["denied"] = True
        return None, info
    m = store.get(site)
    if (m and not force) or not ON() or not start_url:
        if not m:
            info["error"] = "no active map" + ("" if start_url else " and no start URL")
        info["blocks"] = _crawl_blocks(site)
        return m, info
    if force:
        info["forced"] = True
        info["previous_map_version"] = m.get("version") if isinstance(m, dict) else None
    if auth.split(site)[1] != auth.ANON:  # never crawl a signed-in key without its sign-in, logout guard and deny list
        info["error"] = f"no active map for signed-in key {site}: automap maps anonymous sites only (map this login state first)"
        return None, info
    with _GUARD:
        lock = _LOCKS.setdefault(site, threading.Lock())
    with lock:
        m = store.get(site)  # another task mapped (or force-remapped) it while this one waited
        if m and (not force or not isinstance(m, dict) or m.get("version") != info.get("previous_map_version")):
            info["blocks"] = _crawl_blocks(site)
            return m, info
        from .sites import SITES, auto_config, register
        cfg = SITES.get(site)
        first_contact = not cfg or not cfg.get("seeds")
        if first_contact:
            seed_url = _seed_url(start_url)
            canonical_cfg = auto_config(_canonical_site_seed(site))
            cfg = auto_config(seed_url) if _seed_in_scope(canonical_cfg, seed_url, envelope) else canonical_cfg
            changed = True
        else:
            cfg, changed = with_seed(cfg, start_url, allowed_hosts=envelope)
        if envelope is not None:
            cfg, blocked_seeds = _operator_scoped_cfg(cfg, envelope)
            if not siteprobe.host_allowed(start_url, envelope):
                blocked_seeds = [start_url] + blocked_seeds
            if blocked_seeds:
                info["operator_blocked_seeds"] = blocked_seeds
            if not cfg.get("seeds"):
                info["error"] = "no seed URL inside operator allowed host scope"
                info["denied"] = True
                return None, info
        key = (site, tuple(sorted(dict.fromkeys(_seed_url(s) for s in cfg["seeds"]))), envelope)
        now = time.time()
        _prune_failed(now)
        hit = _FAILED.get(key)
        if hit and not force and now - hit[0] < retry_s():  # same seeds failed a moment ago: do not crawl them again
            cached = {**hit[1], "cost": 0.0, "cached": True, "error": (hit[1].get("error") or "automap failed") +
                      f" (these {len(cfg['seeds'])} seed(s) failed {now - hit[0]:.0f} s ago; not re-crawled "
                      "until ATLAS_AUTOMAP_RETRY_S passes or a task brings a new start URL)"}
            if not cached.get("external") and (hit[1].get("error") or "").startswith("mapped, but no template"):
                if _crawl_has_ok_page(site, start_url):
                    cached["no_usable_templates"] = True
                else:
                    cached.pop("no_usable_templates", None)
            else:
                cached.pop("no_usable_templates", None)
            return None, cached
        probe_url = (cfg.get("seeds") or [cfg.get("base_url")])[0]
        probe_kwargs = {"allowed_hosts": envelope} if envelope is not None else {}
        pre = siteprobe.probe(probe_url, **probe_kwargs)
        if pre.get("policy_blocked"):
            info["error"] = pre.get("error") or "pre-crawl probe blocked by the operator allowed host scope"
            info["denied"] = True
            if pre.get("blocked_redirect"):
                info["blocked_redirect"] = pre["blocked_redirect"]
            return None, info
        why = siteprobe.external_reason(pre)
        if why:  # down or challenged right now: do not crawl, do not cache a broken crawl
            info["external"] = why
            info["external_detail"] = siteprobe.external_detail(pre, stage="pre_crawl")
            return None, info
        if changed:
            register(site, cfg)
        try:
            if mapper is None:
                # Code-only labellers, called directly: nollm_map.map_site_nollm swaps llm.call process-wide,
                # which would break other tasks' model calls in a parallel batch.
                from . import mapper as _mapper
                from .nollm_map import MODEL_TAG, label_templates, site_actions
                fast_kwargs = {"fast": FAST_ON()}
                crawl_cfg = None
                if FAST_ON():
                    crawl_cfg = fast_crawl_config(cfg)
                elif envelope is not None:
                    crawl_cfg = dict(cfg)
                if crawl_cfg is not None:
                    if envelope is not None:
                        crawl_cfg["allowed_hosts"] = envelope
                    fast_kwargs["crawl_cfg"] = crawl_cfg
                if os.environ.get("ATLAS_AUTOMAP_BUDGET_S") and not FAST_ON():
                    fast_kwargs["mapping_budget_s"] = float(os.environ["ATLAS_AUTOMAP_BUDGET_S"])
                map_kwargs = _accepted_kwargs(_mapper.map_site, fast_kwargs)
                if envelope is not None and "crawl_cfg" not in map_kwargs:
                    info["error"] = "mapping implementation cannot enforce the operator allowed host scope"
                    info["denied"] = True
                    return None, info
                r = _mapper.map_site(site, model=MODEL_TAG, log=log, labeller=label_templates, actions=site_actions,
                                     recrawl=True, anonymous=True, **map_kwargs)
            else:
                r = mapper(site)
            info["cost"] = r.get("cost", 0.0)
        except Exception as e:  # noqa: BLE001 - a failed crawl leaves the task unanswered, never wrong
            info["error"] = f"mapping failed: {type(e).__name__}: {str(e)[:200]}"
            info["blocks"] = _crawl_blocks(site)
            _remember_failure(key, info)
            return None, info
        m = store.get(site)
        info["blocks"] = _crawl_blocks(site)
        info["mapped"] = bool(m)
        if force and isinstance(m, dict):
            info["new_active_map"] = m.get("version") != info.get("previous_map_version")
        if m and FAST_ON():
            info["fast"] = True
        if not m:
            info["external"] = _crawl_block(site)
            info["external_detail"] = _crawl_block_detail(site)
            if not info["external"] and not info["error"]:
                info["error"] = "mapped, but no template had anything usable (map kept as candidate)"
                if _crawl_has_ok_page(site, start_url):
                    info["no_usable_templates"] = True
            _remember_failure(key, info)
        else:
            _forget_site_failures(site)
        return m, info
