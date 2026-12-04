"""Read-only inspection and first-contact mapping cache for Atlas site capabilities."""
from __future__ import annotations

import ipaddress
import json
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Callable

from .. import actions, auth, automap, store
from . import actions_api
from .safety import default_start_url, normalize_host, parse_authority


def normalize_site_key(host: str) -> str:
    """Normalize the bare host while preserving an Atlas ``#auth-state`` qualifier."""
    bare, state = auth.split(str(host or "").strip())
    key = normalize_host(bare) or bare.strip().lower()
    return auth.keyed(key, state) if key else ""


def _split_host_port(bare: str) -> tuple[str, str]:
    """(host, ":port") split of a normalized bare key; an unrecognised tail stays part of the host."""
    host, sep, port = bare.rpartition(":")
    if sep and port.isdigit():
        return host, f":{port}"
    return bare, ""


def host_lookup_keys(key: str) -> list[str]:
    """A normalized site key plus its one-leading-``www.``/bare alias, exact spelling first.

    ``www.example.com`` and ``example.com`` are the same site for lookup purposes — the same
    equivalence ``sites.same_host`` and ``safety.host_matches`` already use — but that alias is only
    a candidate spelling.  Registry reads use it solely after explicit opt-in or proof that both
    spellings are inside an operator envelope.  The port and the ``#auth-state`` qualifier are part
    of the key and are never relaxed, and IP literals get no alias (``www.`` never validly prefixes
    one).
    """
    bare, state = auth.split(key)
    host, port_suffix = _split_host_port(bare)
    if not host or ":" in host:
        return [key]
    try:
        ipaddress.ip_address(host)
        return [key]
    except ValueError:
        pass
    alt_host = host[4:] if host.startswith("www.") else "www." + host
    if not alt_host:
        return [key]
    alt = auth.keyed(alt_host + port_suffix, state)
    return [key] if alt == key else [key, alt]


def _host_port_parts(value: Any) -> tuple[str, int | None, str] | None:
    try:
        host, port, _scheme = parse_authority(str(value))
    except (TypeError, ValueError):
        return None
    canonical = host if port is None else f"{host}:{port}"
    return host, port, canonical


def _operator_host_granted(value: str, allowed_hosts: tuple[str, ...]) -> bool:
    """Exact operator-envelope membership for a site key, with no www./bare equivalence."""
    bare, _state = auth.split(str(value or ""))
    target = _host_port_parts(bare)
    if target is None:
        return False
    target_host, target_port, target_canonical = target
    for raw in allowed_hosts:
        text = str(raw).strip()
        wildcard = text.startswith("*.")
        if wildcard:
            text = text[2:]
        parts = _host_port_parts(text)
        if parts is None:
            continue
        pattern_host, pattern_port, pattern_canonical = parts
        if wildcard:
            if target_port == pattern_port and target_host.endswith("." + pattern_host):
                return True
        elif target_canonical == pattern_canonical:
            return True
    return False


def _allowed_hosts_tuple(allowed_hosts: Any) -> tuple[str, ...] | None:
    if allowed_hosts is None:
        return None
    if isinstance(allowed_hosts, str):
        return (allowed_hosts,)
    try:
        return tuple(str(host) for host in allowed_hosts)
    except TypeError:
        return (str(allowed_hosts),)


def _operator_envelope_key(allowed_hosts: tuple[str, ...] | None) -> tuple[str, ...] | None:
    """Canonical cache representation of the hosts an operator envelope can actually grant."""
    if allowed_hosts is None:
        return None
    canonical = set()
    for raw in allowed_hosts:
        text = str(raw).strip()
        wildcard = text.startswith("*.")
        parts = _host_port_parts(text[2:] if wildcard else text)
        if parts is None:
            continue
        canonical.add(("*." if wildcard else "") + parts[2])
    return tuple(sorted(canonical))


def _read_lookup_keys(key: str, *, allow_www_alias: bool,
                      allowed_hosts: tuple[str, ...] | None) -> list[str]:
    """Host spellings this read may use: exact first, cross-spelling only by explicit permission.

    Without an operator envelope the fallback is opt-in.  With one, both the requested spelling
    and its alias must independently be inside the envelope; a grant for one never exposes data
    stored under the other.
    """
    keys = host_lookup_keys(key)
    exact = keys[0]
    if allowed_hosts is not None and not _operator_host_granted(exact, allowed_hosts):
        return []
    if len(keys) == 1:
        return keys
    alias = keys[1]
    if allowed_hosts is not None:
        permitted = _operator_host_granted(alias, allowed_hosts)
    else:
        permitted = bool(allow_www_alias)
    return keys if permitted else [exact]


def _resolve_store_key(key: str, *, allow_www_alias: bool = False,
                       allowed_hosts: tuple[str, ...] | None = None) -> tuple[str, dict | None]:
    """(key with an active map, that map), trying exact before an explicitly permitted alias."""
    for candidate in _read_lookup_keys(key, allow_www_alias=allow_www_alias, allowed_hosts=allowed_hosts):
        m = store.get(candidate)
        if m:
            return candidate, m
    return key, None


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
    action_signatures: list[dict[str, Any]] = field(default_factory=list)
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
                  f"{self.callable_actions_count} map actions", f"{self.verified_shapes_count} verified shapes"]
        if self.stale:
            pieces.append(f"staleness={self.stale}")
        lines = [", ".join(pieces)]
        for sig in self.action_signatures[:8]:
            params = ",".join(sig.get("param_names") or []) or "none"
            output = sig.get("output") or {}
            fields = ",".join((output.get("fields") or {}).keys()) or output.get("type") or "unknown"
            verified = "verified" if sig.get("verified") else "unverified-template"
            fixed = ",".join(sorted((sig.get("fixed_params") or {}).keys())) or "none"
            canonical = ",".join(sorted((sig.get("canonical_params") or {}).keys())) or "none"
            call = json.dumps(sig.get("call_example") or {}, ensure_ascii=False, sort_keys=True,
                              separators=(",", ":"))[:180]
            bindings = ",".join(
                f"{name}:{'fixed' if (detail or {}).get('fixed') else (detail or {}).get('substitution', 'none')}"
                for name, detail in sorted((sig.get("slot_bindings") or {}).items()) if isinstance(detail, dict)
            ) or "none"
            lines.append(
                f"  action {sig.get('action_id')}: {sig.get('name')} | params[{params}] | "
                f"canonical[{canonical}] fixed[{fixed}] binds[{bindings}] | output {output.get('type')} fields[{fields}] | {verified} "
                f"uses={((sig.get('track_record') or {}).get('uses'))} fails={((sig.get('track_record') or {}).get('fails'))} "
                f"| call {call}"
            )
        return chr(10).join(lines)


class SiteRegistry:
    """Per-run capability registry.

    ``inspect_site`` reads the versioned Atlas store and never touches the network.  ``ensure_map``
    is the only method that may perform first-contact mapping, and its result is cached per host for
    the life of one triage run so repeated steps never trigger repeat crawls.
    """

    def __init__(self, *, mapper: Callable | None = None, now: Callable[[], float] = time.time,
                 allow_www_alias: bool = False):
        self.mapper = mapper
        self.now = now
        self.allow_www_alias = bool(allow_www_alias)
        self._ensure_cache: dict[tuple[str, int | None, tuple[str, ...] | None], tuple[dict | None, dict]] = {}
        self._stale_refresh_cache: dict[tuple[str, int | None, tuple[str, ...] | None], tuple[dict | None, dict]] = {}
        self._inspect_cache: dict[tuple[str, tuple[str, ...] | None], tuple[float, SiteReport]] = {}
        self.inspect_ttl_s = 2.0

    def inspect_site(self, host: str, *, refresh: bool = False, allowed_hosts: Any = None) -> SiteReport:
        key = normalize_site_key(host)
        if not key:
            return SiteReport(host=str(host or ""), mapped=False, error="missing host")
        envelope = _allowed_hosts_tuple(allowed_hosts)
        if envelope is not None and not _operator_host_granted(key, envelope):
            return SiteReport(host=key, mapped=False, error="host outside operator allowed host scope")
        cache_key = (key, _operator_envelope_key(envelope))
        if not refresh and cache_key in self._inspect_cache:
            when, cached = self._inspect_cache[cache_key]
            if self.now() - when < self.inspect_ttl_s:
                return cached
        report = self._inspect_uncached(key, allowed_hosts=envelope)
        self._inspect_cache[cache_key] = (self.now(), report)
        return report

    def _inspect_uncached(self, host: str, *, allowed_hosts: tuple[str, ...] | None = None) -> SiteReport:
        try:
            resolved, m = _resolve_store_key(host, allow_www_alias=self.allow_www_alias,
                                             allowed_hosts=allowed_hosts)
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
            shapes = store.shapes_for(resolved)
        except Exception:
            shapes = []
        try:
            equivalent = set(_read_lookup_keys(host, allow_www_alias=self.allow_www_alias,
                                               allowed_hosts=allowed_hosts))
            indexed = [row for row in store.all_indexed() if row.get("site") in equivalent]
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
        try:
            action_sigs = actions_api.action_signatures(resolved, catalog_entries=catalog)
        except Exception:
            action_sigs = []
        return SiteReport(
            host=host,
            mapped=True,
            map_version=m.get("version") or store.active_version(resolved),
            base_url=m.get("base_url"),
            template_count=len(m.get("templates") or []),
            templates_summary=templates[:18],
            callable_actions_count=len(catalog),
            callable_actions_summary=action_docs,
            verified_shapes_count=len(shapes),
            verified_shapes_summary=shape_summaries,
            action_signatures=action_sigs,
            indexed_tasks_count=len(indexed),
        )

    def ensure_map(self, host: str, start_url: str | None = None, *, stale: bool = False,
                   log: Callable[..., None] = lambda *a: None, allowed_hosts: Any = None) -> tuple[dict | None, dict]:
        """Return an active map, first-contact mapping only when needed.

        Cache entries are keyed by the host, the active map version observed for this run, and the
        effective operator host envelope.  A stale signal bypasses a reuse decision for that version
        and forces at most one remap per (host, version, envelope); a newly activated version gets
        its own cache key.
        """
        key = normalize_site_key(host)
        if not key:
            return None, {"mapped": False, "external": None, "error": "missing host", "cost": 0.0}

        envelope = _allowed_hosts_tuple(allowed_hosts)
        if envelope is not None and not _operator_host_granted(key, envelope):
            return None, {"mapped": False, "external": None, "error": "host outside operator allowed host scope",
                          "cost": 0.0, "denied": True}
        envelope_key = _operator_envelope_key(envelope)

        existing = self.inspect_site(key, refresh=True, allowed_hosts=envelope)
        map_version = existing.map_version if existing.mapped else None
        cache_key = (key, map_version, envelope_key)
        if stale:
            if cache_key in self._stale_refresh_cache:
                return self._stale_refresh_cache[cache_key]
        elif cache_key in self._ensure_cache:
            return self._ensure_cache[cache_key]

        if existing.mapped and not stale:
            _res, m = _resolve_store_key(key, allow_www_alias=self.allow_www_alias,
                                         allowed_hosts=envelope)
            info = {"mapped": True, "external": None, "error": None, "cost": 0.0, "reused": True,
                    "map_version": existing.map_version}
            out = (m, info)
            self._ensure_cache[cache_key] = out
            return out

        bare_key, _auth_state = auth.split(key)
        seed = start_url or default_start_url(bare_key)
        try:
            m, info = automap.ensure_map(key, seed, mapper=self.mapper, log=log, force=bool(stale),
                                          allowed_hosts=envelope)
        except Exception as e:  # noqa: BLE001 - mapping failure must become evidence, not a crash
            m, info = None, {"mapped": False, "external": None,
                             "error": f"mapping failed: {type(e).__name__}: {str(e)[:200]}", "cost": 0.0}
        info = dict(info or {})
        info["cache_key"] = key
        if stale:
            info["stale"] = stale
        out = (m, info)
        self._ensure_cache[cache_key] = out
        if stale:
            self._stale_refresh_cache[cache_key] = out
        result_version = m.get("version") if isinstance(m, dict) else map_version
        if isinstance(result_version, int) and result_version != map_version:
            self._ensure_cache[(key, result_version, envelope_key)] = out
        self.inspect_site(key, refresh=True, allowed_hosts=envelope)
        return out

    def cache_snapshot(self) -> dict[str, Any]:
        rows = {}
        for (host, version, envelope), (m, info) in self._ensure_cache.items():
            name = f"{host}@{version or 0}"
            if envelope is not None:
                name += "|allowed=" + ",".join(envelope)
            rows[name] = {"mapped": bool(m), "info": dict(info)}
        return rows
