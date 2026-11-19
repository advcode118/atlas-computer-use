"""Fast map lookup: task text → ranked actions (SQLite FTS5 / BM25), URL → template (compiled regexes)."""
from __future__ import annotations

import re
import time
from functools import lru_cache
from urllib.parse import unquote, urlparse

from . import store

STOP = set("a an the of in on at to for what is are was who which how many much does do did and or by with from "
           "this that it its as be me tell find give show please about".split())


def _query(text: str) -> str:
    words = [w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in STOP and len(w) > 1]
    return " OR ".join(f'"{w}"*' if len(w) > 3 else f'"{w}"' for w in words) or '""'


def search(site: str, text: str, k: int = 8) -> tuple[list[dict], float]:
    t0 = time.perf_counter()
    c = store.conn()
    rows = c.execute("SELECT action, bm25(action_fts) FROM action_fts WHERE site=? AND action_fts MATCH ? "
                     "ORDER BY bm25(action_fts) LIMIT ?", (site, _query(text), k)).fetchall()
    ms = (time.perf_counter() - t0) * 1000
    return [{"action": a, "score": round(-s, 3)} for a, s in rows], ms


@lru_cache(maxsize=64)
def _compiled(site: str, version: int):
    m = store.get(site, version)
    return [(t["id"], [re.compile(rx) for rx in t["regexes"]]) for t in m["templates"]]


def template_for(site: str, url: str) -> tuple[str | None, dict, float]:
    t0 = time.perf_counter()
    v = store.active_version(site)
    p = urlparse(url)
    path = unquote(p.path) or "/"
    if p.netloc and p.netloc.lower() != site.split("#")[0].lower():
        path = "//" + p.netloc.lower() + path
    s = path + (f"?{p.query}" if p.query else "")
    for tid, rxs in _compiled(site, v):
        for rx in rxs:
            m = rx.match(s)
            if m:
                return tid, m.groupdict(), (time.perf_counter() - t0) * 1000
    return None, {}, (time.perf_counter() - t0) * 1000


def search_pages(site: str, text: str, k: int = 12) -> tuple[list[dict], float]:
    """Task text → known pages/links (crawled or only seen as links), BM25 over titles, headings, anchor texts, URL words."""
    t0 = time.perf_counter()
    rows = store.conn().execute("SELECT url, visited, label, bm25(page_fts) FROM page_fts WHERE site=? AND page_fts MATCH ? "
                                "ORDER BY bm25(page_fts) LIMIT ?", (site, _query(text), k)).fetchall()
    return [{"url": u, "visited": bool(v), "label": l, "score": round(-s, 2)} for u, v, l, s in rows], (time.perf_counter() - t0) * 1000
