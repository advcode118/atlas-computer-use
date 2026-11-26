"""Fast map lookup: task text → ranked actions (SQLite FTS5 / BM25, or Postgres tsvector), URL → template (compiled regexes)."""
from __future__ import annotations

import re
import time
from functools import lru_cache
from urllib.parse import unquote, urlparse

from . import store

STOP = set("a an the of in on at to for what is are was who which how many much does do did and or by with from "
           "this that it its as be me tell find give show please about".split())


def _query(text: str) -> str:
    words = []
    seen = set()
    for w in re.findall(r"\w+", text.casefold()):
        if w not in STOP and len(w) > 1 and w not in seen:
            seen.add(w)
            words.append(w)
    return " OR ".join(f'"{w}"*' if len(w) > 3 else f'"{w}"' for w in words) or '""'


def search(site: str, text: str, k: int = 8) -> tuple[list[dict], float]:
    t0 = time.perf_counter()
    rows = store.fts_search("action_fts", "action", site, _query(text), k)
    ms = (time.perf_counter() - t0) * 1000
    return [{"action": a, "score": round(-s, 3)} for a, s in rows], ms


@lru_cache(maxsize=64)
def _compiled(store_identity: str, site: str, version: int):
    m = store.get(site, version)
    if not m:
        return []
    return [(t["id"], [re.compile(rx) for rx in t["regexes"]]) for t in m["templates"]]


def template_for(site: str, url: str) -> tuple[str | None, dict, float]:
    t0 = time.perf_counter()
    v = store.active_version(site)
    if v is None:
        return None, {}, (time.perf_counter() - t0) * 1000
    identity = str(store.DB_URL or store.DB)
    p = urlparse(url)
    path = unquote(p.path) or "/"
    if p.netloc and p.netloc.lower() != site.split("#")[0].lower():
        path = "//" + p.netloc.lower() + path
    s = path + (f"?{p.query}" if p.query else "")
    for tid, rxs in _compiled(identity, site, v):
        for rx in rxs:
            m = rx.match(s)
            if m:
                return tid, m.groupdict(), (time.perf_counter() - t0) * 1000
    return None, {}, (time.perf_counter() - t0) * 1000


def search_pages(site: str, text: str, k: int = 12) -> tuple[list[dict], float]:
    """Task text → known pages/links (crawled or only seen as links), BM25 over titles, headings, anchor texts, URL words."""
    t0 = time.perf_counter()
    rows = store.fts_search("page_fts", "url, visited, label", site, _query(text), k)
    return [{"url": u, "visited": bool(v), "label": label, "score": round(-s, 2)}
            for u, v, label, s in rows], (time.perf_counter() - t0) * 1000
