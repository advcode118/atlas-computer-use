"""Read-only inspection and first-contact mapping cache for Atlas site capabilities."""
from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from typing import Any, Callable

from .. import actions, automap, store
from .safety import default_start_url, normalize_host


@dataclass
class SiteReport:
    host: str
    mapped: bool
    map_version: int | None = None
    base_url: str | None = None
    template_count: int = 0
    templates_summary: list[dict[str, Any]] = field(default_factory=list)
    callable_actions_count: int = 0
    callable_actions_summary: list[str] = field(default_factory=list)
    verified_shapes_count: int = 0
    verified_shapes_summary: list[dict[str, Any]] = field(default_factory=list)
    indexed_tasks_count: int = 0
    stale: str | None = None
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def prompt_summary(self) -> str:
        if self.error:
            return f"{self.host}: inspection error: {self.error}"
        if not self.mapped:
            return f"{self.host}: unmapped"
        pieces = [f"{self.host}: mapped v{self.map_version}", f"{self.template_count} templates",
                  f"{self.callable_actions_count} callable actions", f"{self.verified_shapes_count} verified shapes"]
        if self.stale:
            pieces.append(f"staleness={self.stale}")
        return ", ".join(pieces)


class SiteRegistry:
    """Per-run capability registry.

    ``inspect_site`` reads the versioned Atlas store and never touches the network.  ``ensure_map``
    is the only method that may perform first-contact mapping, and its result is cached per host for
    the life of one triage run so repeated steps never trigger repeat crawls.
    """

    def __init__(self, *, mapper: Callable | None = None, now: Callable[[], float] = time.time):
        self.mapper = mapper
        self.now = now
        self._ensure_cache: dict[str, tuple[dict | None, dict]] = {}
        self._inspect_cache: dict[str, tuple[float, SiteReport]] = {}
        self.inspect_ttl_s = 2.0

    def inspect_site(self, host: str, *, refresh: bool = False) -> SiteReport:
        key = normalize_host(host) or (host or "").strip().lower()
        if not key:
            return SiteReport(host=str(host or ""), mapped=False, error="missing host")
        if not refresh and key in self._inspect_cache:
            when, cached = self._inspect_cache[key]
            if self.now() - when < self.inspect_ttl_s:
                return cached
        report = self._inspect_uncached(key)
        self._inspect_cache[key] = (self.now(), report)
        return report

    def _inspect_uncached(self, host: str) -> SiteReport:
        try:
            m = store.get(host)
        except Exception as e:  # noqa: BLE001 - report, do not make planning impossible
            return SiteReport(host=host, mapped=False, error=f"store inspection failed: {type(e).__name__}: {e}")
        if not m:
            return SiteReport(host=host, mapped=False)
        templates = []
        for t in m.get("templates") or []:
            fields = [f.get("name") for f in t.get("fields") or [] if isinstance(f, dict) and f.get("name")]
            lists = [lst.get("name") for lst in t.get("lists") or [] if isinstance(lst, dict) and lst.get("name")]
            templates.append({
                "id": t.get("id"),
                "purpose": (t.get("purpose") or "")[:160],
                "fields": fields[:12],
                "lists": lists[:8],
            })
        try:
            catalog = actions.catalog(m)
        except Exception:
            catalog = []
        try:
            shapes = store.shapes_for(host)
        except Exception:
            shapes = []
        try:
            indexed = [row for row in store.all_indexed() if row.get("site") == host]
        except Exception:
            indexed = []
        action_docs = []
        for a in catalog[:14]:
            if isinstance(a, dict) and a.get("name"):
                action_docs.append(f"{a.get('kind')}:{a['name']}")
        shape_summaries = []
        for s in shapes[:10]:
            shape_summaries.append({
                "shape": (s.get("shape") or "")[:160],
                "template": s.get("template"),
                "slots": sorted((s.get("slots") or {}).keys()),
                "uses": s.get("uses", 0),
                "fails": s.get("fails", 0),
            })
        return SiteReport(
            host=host,
            mapped=True,
            map_version=m.get("version") or store.active_version(host),
            base_url=m.get("base_url"),
            template_count=len(m.get("templates") or []),
            templates_summary=templates[:18],
            callable_actions_count=len(catalog),
            callable_actions_summary=action_docs,
            verified_shapes_count=len(shapes),
            verified_shapes_summary=shape_summaries,
            indexed_tasks_count=len(indexed),
        )

    def ensure_map(self, host: str, start_url: str | None = None, *, stale: bool = False,
                   log: Callable[..., None] = lambda *a: None) -> tuple[dict | None, dict]:
        """Return an active map, first-contact mapping only when needed.

        A host already mapped and not marked stale is reused immediately.  Once an ensure attempt has
        completed for a host in this run, later calls return the cached attempt instead of crawling again.
        """
        key = normalize_host(host) or (host or "").strip().lower()
        if not key:
            return None, {"mapped": False, "external": None, "error": "missing host", "cost": 0.0}
        if key in self._ensure_cache:
            return self._ensure_cache[key]
        existing = self.inspect_site(key, refresh=True)
        if existing.mapped and not stale:
            m = store.get(key)
            info = {"mapped": True, "external": None, "error": None, "cost": 0.0, "reused": True,
                    "map_version": existing.map_version}
            out = (m, info)
            self._ensure_cache[key] = out
            return out
        seed = start_url or default_start_url(key)
        try:
            if existing.mapped and stale and self.mapper is not None:
                # Injected mappers can intentionally re-map a host whose active map evidence says is stale.
                # The stock automap entry point is conservative and reuses an active map; do not bypass it
                # unless the caller supplied a remap-capable mapper for this run.
                result = self.mapper(key)
                m = store.get(key)
                info = {"mapped": bool(m), "external": None, "error": None if m else "stale re-map produced no active map",
                        "cost": float((result or {}).get("cost", 0.0)) if isinstance(result, dict) else 0.0,
                        "stale_refresh": True}
            else:
                m, info = automap.ensure_map(key, seed, mapper=self.mapper, log=log)
                if existing.mapped and stale:
                    info = dict(info or {})
                    info["stale_refresh"] = "reused_active_map; stock automap does not force re-mapping"
        except Exception as e:  # noqa: BLE001 - mapping failure must become evidence, not a crash
            m, info = None, {"mapped": False, "external": None,
                             "error": f"mapping failed: {type(e).__name__}: {str(e)[:200]}", "cost": 0.0}
        info = dict(info or {})
        info["cache_key"] = key
        out = (m, info)
        self._ensure_cache[key] = out
        self.inspect_site(key, refresh=True)
        return out

    def cache_snapshot(self) -> dict[str, Any]:
        return {host: {"mapped": bool(m), "info": dict(info)} for host, (m, info) in self._ensure_cache.items()}
