"""Answer a task from a stored map: lookup → ONE planner call → validate → codegen → run.
A second planner call happens only if the plan doesn't fit the map or the script fails."""
from __future__ import annotations

import atexit
import contextlib
import hashlib
import inspect
import ipaddress
import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urljoin, urlparse

from . import auth, llm, lookup, sandbox, sandbox_proxy, store
from .actions import catalog
from .codegen import PlanError, generate

PLANNER = """You plan browser tasks on ONE website using its stored map. You never write code or CSS.
The map was built BEFOREHAND: the site was crawled, its page kinds, links, forms and search were recorded and
verified in advance. Trust it; do not plan exploration. Pick known pages, connectors and actions directly.
Return JSON {"steps": [...], "answer": {...}} where steps use ONLY these ops:
 {"do":"open","template":T,"params":{slot: value}}      open a page kind (only kinds marked OPENABLE; give url params if listed)
 {"do":"follow","connector":"C7","match":"link text"}  follow a connector FROM the current page kind (it pages through results by itself);
                                                         next_page connectors need no match
 {"do":"read","template":T,"fields":["price"]}          read fields on the current page
 {"do":"list","template":T,"list":"books","limit":50,"all_pages":false}  read a list on the current page
 {"do":"kv","template":T,"kv":"infobox","key":"Born"}  read one labelled row of a key-value table
 {"do":"api","action":"name","params":{...}}            call a site JSON action (no browser; fastest)
 {"do":"search","action":"name","params":{"query":"..."}}  use the site's search box
 {"do":"open_url","url":"..."}                         open a page from 'Known pages' (copy the URL exactly; fastest way to reach a deep page)
 {"do":"find_text","contains":"phrase"}                return the table row / list item / paragraph on the current page containing the phrase
 {"do":"page_title"}                                    return the current page's main heading (h1) or title
 {"do":"fill_form","form":"F1","values":{"field key": "value"},"submit":true}   fill a form on the current page (keys exactly as listed)
"answer": {"from": step_index, "op": "get|first|find|count|count_where|sum|min_by|max_by|join", "field": "name", "by": "numeric field for min/max",
           "match_field": "for find: item field to match", "equals": "for find: value to match"}
 get = a field of a read record (or the kv value); list results need first/find/count/count_where/sum/min_by/max_by/join.
 sum adds a numeric field over all items; count_where counts items whose match_field equals `equals`.
Rules: each read/list/kv must run on the page kind the previous open/follow landed on. Prefer api actions and
direct opens over clicking through. Use exact names from the map. Use the fewest steps.
To reach a specific page, prefer open_url with a matching known page. If the value is not a mapped field, use
find_text with the key phrase from the task. For tasks that end on a page ("open the page about X"), finish with
page_title as the answer. Search actions land on the site's results page; read its list next."""


def site_summary(m: dict, hits: list[dict]) -> str:
    cat = {a["name"]: a for a in catalog(m)}
    L = [f"Site {m['site']} (base {m['base_url']})", "Page kinds:"]
    for t in m["templates"]:
        openable = [a for a in cat.values() if a["kind"] == "open" and a["template"] == t["id"]]
        op = ""
        if openable:
            ps = openable[0]["params"]
            op = " OPENABLE" + (f" with params {[p['name'] + ': ' + p['description'] for p in ps]}" if ps else "")
        L.append(f"- {t['id']}{op}: {t.get('purpose', '')} URL {t['patterns'][0]}")
        if t["fields"]:
            L.append("    fields: " + ", ".join(f"{f['name']}{'?' if f.get('optional') else ''}" for f in t["fields"]))
        for lst in t["lists"]:
            L.append(f"    list {lst['name']}: items have " + ", ".join(f["name"] + (" (TRUNCATED, avoid)" if f.get("truncated") else "") for f in lst["fields"]))
        for k in t["kv"]:
            L.append(f"    kv {k['name']}: keys like {k.get('example_keys', [])[:10]}")
        for c in m["connectors"]:
            if c["from"] == t["id"] and c.get("labelled"):
                L.append(f"    connector {c['id']} {c['name']} ({c.get('role')}) → {c['to']}, match by {c.get('match_by')}, e.g. {c.get('sample_texts', [])[:3]}")
    if m.get("site_actions"):
        L.append("Site actions:")
        for a in m["site_actions"]:
            if a.get("blocked"):
                continue  # e.g. the site's bot policy refuses unidentified non-browser clients
            L.append(f"- {a['name']} ({a['kind']}): {a.get('description', '')} params {[p.get('name') for p in a.get('params', [])]}"
                     + (f" returns items with {list(a.get('fields', {}))}" if a["kind"] == "http_json" else ""))
    if hits:
        L.append("Most relevant (lookup): " + ", ".join(h["action"] for h in hits[:6]))
    return "\n".join(L)


def forms_summary(m: dict, start_url: str) -> str:
    """Forms on the start page first, then forms on other known pages (multi-page flows: search → choose → buy)."""
    pages = sorted(m.get("pages", []), key=lambda p: p["url"].rstrip("/") != (start_url or "").rstrip("/"))
    L, seen = [], set()
    for p in pages:
        for f in p.get("forms", []):
            if f["id"] in seen or len(L) >= 14:
                continue
            seen.add(f["id"])
            fl = ", ".join(f"{k!r} ({v['type']}{': ' + str(v['options'][:6]) if v.get('options') else ''})" for k, v in list(f["fields"].items())[:14])
            here = " (START PAGE)" if p["url"].rstrip("/") == (start_url or "").rstrip("/") else ""
            L.append(f"Form {f['id']} on {p['url']}{here} (submit {f.get('submit_text')!r}): fields {fl}")
    head = "Forms (form ids are site-wide; fill a form while on its page; after a submit you are on the next page):"
    return chr(10).join([head] + L) if L else ""


def pages_summary(site: str, task_text: str) -> str:
    hits, _ = lookup.search_pages(site, task_text, k=14)
    if not hits:
        return ""
    return "Known pages (from the map's index; visited = crawled, else seen as a link):\n" + "\n".join(
        f"- {h['url']}  [{'visited' if h['visited'] else 'link'}] {h['label'][:90]}" for h in hits)


def _storage_state_fingerprint(state: str | None) -> str:
    if not state:
        return ""
    try:
        path = Path(state)
        if not path.is_file():
            return ""
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return ""


def _session_identity(auth_key: str | None, state: str | None) -> str:
    return json.dumps([auth_key or "", _storage_state_fingerprint(state)], separators=(",", ":"))


def _commit_blocked() -> dict:
    return {"answer": None, "error": "COMMIT_BLOCKED: external_commit requires explicit approval",
            "blocked_policy": True, "wall_s": 0.0}


def _external_commit_blocked(effect_class: str | None, commit_approved: bool) -> bool:
    approved = commit_approved is True
    return str(effect_class or "").strip().casefold() == "external_commit" and not approved


def _egress_values(value) -> list:
    if value is None:
        return []
    if isinstance(value, (str, bytes)):
        return [value]
    if (isinstance(value, tuple) and len(value) == 2 and not isinstance(value[0], (list, tuple))
            and (value[1] is None or isinstance(value[1], int) or str(value[1]).isdigit())):
        return [value]
    try:
        return list(value)
    except TypeError:
        return [value]


def _coerce_egress_origins(value) -> list[tuple[str, int | None]]:
    origins = []
    for item in _egress_values(value):
        host, port = sandbox_proxy.normalize_origin(item)
        if host and (host, port) not in origins:
            origins.append((host, port))
    return origins


def _coerce_host_list(value) -> list[str]:
    hosts = []
    for host, _port in _coerce_egress_origins(value):
        if host not in hosts:
            hosts.append(host)
    return hosts


def _key_allowed_hosts(key: str | None) -> list[tuple[str, int | None]]:
    if not key:
        return []
    site = str(key).split(auth.SEP, 1)[0]
    return _coerce_egress_origins(site)


def _start_url_allowed_hosts(start_url: str | None) -> list[tuple[str, int | None]]:
    return _coerce_egress_origins(start_url) if start_url else []


def _host_is_loopback(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def _merge_origins(*values) -> list[tuple[str, int | None]]:
    merged = []
    for value in values:
        for origin in value or []:
            if origin not in merged:
                merged.append(origin)
    return merged


def _egress_hosts_for_script(path: str, key: str | None, params: dict | None, allowed_hosts,
                             start_url: str | None = None) -> list[tuple[str, int | None]]:
    del path  # egress is caller-derived, never parsed from untrusted script source
    del params
    if allowed_hosts is not None:
        # Explicit caller/operator cap stays exact; never widen it with an unlisted www./apex twin.
        return _coerce_egress_origins(allowed_hosts)
    origins = _merge_origins(_key_allowed_hosts(key), _start_url_allowed_hosts(start_url))
    return sandbox_proxy.expand_origin_aliases(origins)


def _egress_policy_for_script(path: str, key: str | None, params: dict | None, allowed_hosts,
                              start_url: str | None = None) -> tuple[list[tuple[str, int | None]], set[tuple[str, int]]]:
    origins = _egress_hosts_for_script(path, key, params, allowed_hosts, start_url=start_url)
    # A port-less loopback SITE KEY ("localhost") names its default-port origin, never every local port; an explicit
    # caller/operator allowlist entry without a port still grants no loopback origin.
    loopback_origins: set[tuple[str, int]] = set()
    for host, port in origins:
        if not _host_is_loopback(host):
            continue
        if port is not None:
            loopback_origins.add((host, int(port)))
        elif allowed_hosts is None:
            loopback_origins.update({(host, 80), (host, 443)})
    return origins, loopback_origins


def _egress_audit_hosts(origins) -> list[str]:
    hosts = []
    for item in origins or []:
        host, _port = sandbox_proxy.normalize_origin(item)
        if host and host not in hosts:
            hosts.append(host)
    return hosts


def _egress_origin_env(origins) -> list[list]:
    out = []
    for item in origins or []:
        host, port = sandbox_proxy.normalize_origin(item)
        origin = [host, port]
        if host and origin not in out:
            out.append(origin)
    return out


def _navigation_url(value) -> str:
    if not isinstance(value, str) or not value.strip():
        return ""
    try:
        parts = urlparse(value.strip())
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return ""
    return parts._replace(fragment="").geturl()


def _navigation_target(url: str) -> tuple[str, int] | None:
    try:
        parts = urlparse(url)
        host = (parts.hostname or "").lower().rstrip(".")
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not host:
        return None
    if port is None:
        port = 443 if parts.scheme == "https" else 80
    return host, port


def _origin_allows_host(origin: tuple[str, int | None], host: str, port: int) -> bool:
    pattern, origin_port = origin
    if origin_port is not None and int(origin_port) != port:
        return False
    if pattern.startswith("*."):
        return host.endswith("." + pattern[2:])
    return host == pattern


_REDIRECT_DOCUMENT_STATUSES = {301, 302, 303, 307, 308}
_REDIRECT_CHAIN_LIMIT = 32


def _document_response_status(value) -> int:
    if isinstance(value, bool):
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _navigation_chain_url(value) -> str:
    if isinstance(value, str):
        return _navigation_url(value)
    if isinstance(value, dict):
        for key in ("url", "to", "final_url"):
            url = _navigation_url(value.get(key))
            if url:
                return url
    return ""


def _navigation_chain_urls(value) -> list[str]:
    if isinstance(value, str):
        url = _navigation_url(value)
        return [url] if url else []
    if not isinstance(value, (list, tuple)):
        return []
    urls: list[str] = []
    for item in value:
        url = _navigation_chain_url(item)
        if url and (not urls or urls[-1] != url):
            urls.append(url)
    return urls


def _last_navigation_chain_url(value) -> str:
    urls = _navigation_chain_urls(value)
    return urls[-1] if urls else ""


def _header_value(headers, wanted: str) -> str:
    if isinstance(headers, dict):
        items = list(headers.items())
    elif isinstance(headers, (list, tuple)):
        items = []
        for entry in headers:
            if isinstance(entry, dict):
                items.append((entry.get("name"), entry.get("value")))
            elif isinstance(entry, (list, tuple)) and len(entry) >= 2:
                items.append((entry[0], entry[1]))
    else:
        return ""
    wanted = wanted.casefold()
    for name, value in items:
        if str(name).casefold() == wanted:
            return str(value or "")
    return ""


def _explicit_redirect_target(row, url: str) -> str:
    if not isinstance(row, dict):
        return ""
    target = row.get("redirect_to") or row.get("location")
    if not target:
        target = _header_value(row.get("headers"), "location")
    if not isinstance(target, str) or not target.strip():
        return ""
    return _navigation_url(urljoin(url, target.strip()))


def _document_response_observed_urls(row, fallback_url: str = "") -> list[str]:
    """Extract every raw/resolved navigation URL from a document_responses row across all redirect encodings."""
    if not isinstance(row, dict):
        return []
    urls: list[str] = []
    base_url = _navigation_url(row.get("url")) or _navigation_url(fallback_url)
    if base_url:
        urls.append(base_url)

    def _add(raw_val) -> None:
        if isinstance(raw_val, str) and raw_val.strip():
            resolved = urljoin(base_url, raw_val.strip()) if base_url else raw_val.strip()
            canon = _navigation_url(resolved)
            if canon:
                urls.append(canon)
        elif isinstance(raw_val, dict):
            for ek in ("url", "to", "final_url", "from", "location"):
                ev = raw_val.get(ek)
                if isinstance(ev, str) and ev.strip():
                    _add(ev)
        elif isinstance(raw_val, (list, tuple)):
            for item in raw_val:
                _add(item)

    for key in ("redirect_to", "location"):
        _add(row.get(key))
    hdr_loc = _header_value(row.get("headers"), "location")
    if hdr_loc:
        _add(hdr_loc)
    for key in ("redirect_from", "redirected_from", "redirect_chain", "redirected_from_chain", "redirects"):
        _add(row.get(key))
    return urls


def _redirect_linkage_fields(row, url: str) -> dict:
    fields = {}
    if not isinstance(row, dict):
        return fields
    for key in ("redirect_chain", "redirected_from_chain", "redirects"):
        chain = _navigation_chain_urls(row.get(key))
        if chain:
            fields["redirect_chain"] = chain
            break
    for key in ("redirect_from", "redirected_from"):
        parent = _last_navigation_chain_url(row.get(key))
        if parent:
            fields["redirect_from"] = parent
            break
    target = _explicit_redirect_target(row, url)
    if target:
        fields["redirect_to"] = target
    return fields


def _document_response_row(row) -> dict | None:
    """A top-level document response row, or None for subresources/downloads/malformed rows."""
    if not isinstance(row, dict):
        return None
    url = _navigation_url(row.get("url"))
    if not url:
        return None
    resource_type = str(row.get("resource_type") or row.get("type") or "").strip().casefold()
    if resource_type and resource_type != "document":
        return None
    for key in ("navigation", "main_frame", "is_navigation", "nav"):
        if row.get(key) is False:
            return None
    if (row.get("attachment") or row.get("download") or row.get("is_download")
            or row.get("aborted") or row.get("failed") or row.get("error")):
        return None
    headers = row.get("headers")
    if "attachment" in _header_value(headers, "content-disposition").casefold():
        return None
    result = {"url": url, "status": _document_response_status(row.get("status"))}
    result.update(_redirect_linkage_fields(row, url))
    return result


def _document_response_rows(out: dict) -> list[dict]:
    rows: list[dict] = []
    raw_rows = out.get("document_responses")
    for raw in raw_rows if isinstance(raw_rows, (list, tuple)) else ():
        row = _document_response_row(raw)
        if row is not None:
            rows.append(row)
    final_row = _document_response_row(out.get("final_document_response"))
    if final_row is not None and (not rows or rows[-1] != final_row):
        rows.append(final_row)
    return rows


def _committed_navigation_urls(out: dict, final_url: str) -> list[str]:
    """Frame-commit proof already captured by rt's framenavigated listener and final page.url read."""
    urls: list[str] = []

    def add(value) -> None:
        url = _navigation_url(value)
        if url and url not in urls:
            urls.append(url)

    existing = out.get("visited_urls")
    if isinstance(existing, str):
        existing = [existing]
    for value in existing if isinstance(existing, (list, tuple)) else ():
        add(value)
    add(final_url)
    return urls


def _append_unique_chain(chains: list[list[str]], chain: list[str]) -> None:
    if chain and chain not in chains:
        chains.append(chain)


def _normalised_committed_chain(chain_values, landing_url: str, committed_urls: set[str], host_allowed) -> list[str]:
    """Canonical ordered chain, accepted only when its explicit landing URL committed in scope."""
    landing = _navigation_url(landing_url)
    if not landing or landing not in committed_urls or not host_allowed(landing):
        return []
    urls = _navigation_chain_urls(chain_values)
    if not urls:
        return []
    if urls[-1] != landing:
        if landing in urls:
            return []
        urls.append(landing)
    return urls if len(urls) > 1 else []


def _committed_document_status(status: int) -> bool:
    """Whether a document response status can represent a committing navigation."""
    return 200 <= status < 300 and status not in {204, 205}


def _terminal_row_committed(row: dict, committed_urls: set[str], host_allowed) -> bool:
    """Whether THIS response row is both commit-shaped and backed by frame-commit evidence."""
    url = row.get("url") or ""
    return bool(url and url in committed_urls and host_allowed(url)
                and _committed_document_status(row.get("status") or 0))


def _nearest_previous_row_index(rows: list[dict], url: str, before: int) -> int:
    for index in range(before - 1, -1, -1):
        if rows[index].get("url") == url:
            return index
    return -1


def _chain_leading_to_row(rows: list[dict], terminal_index: int) -> list[str]:
    """Explicit redirect predecessors for one terminal row, resolved backwards in capture order.

    A redirect row is linked only to the next response for its target URL. If an earlier response for that
    same target intervenes (for example a non-committing 204), the redirect is never reused for a later
    same-URL navigation.
    """
    terminal = rows[terminal_index]
    terminal_url = terminal.get("url") or ""
    if not terminal_url:
        return []
    chain = [terminal_url]
    seen = {terminal_url}
    current_index = terminal_index
    current_url = terminal_url
    while len(chain) < _REDIRECT_CHAIN_LIMIT:
        row = rows[current_index]
        parent = row.get("redirect_from") or ""
        if parent == current_url:
            parent = ""
        parent_index = -1
        if parent:
            parent_index = _nearest_previous_row_index(rows, parent, current_index)
        else:
            for index in range(current_index - 1, -1, -1):
                candidate = rows[index]
                if candidate.get("url") == current_url:
                    break
                if (candidate.get("status") in _REDIRECT_DOCUMENT_STATUSES
                        and candidate.get("redirect_to") == current_url):
                    parent = candidate.get("url") or ""
                    parent_index = index
                    break
        if not parent or parent in seen:
            break
        chain.append(parent)
        seen.add(parent)
        if parent_index < 0:
            break
        current_index = parent_index
        current_url = parent
    chain.reverse()
    return chain if len(chain) > 1 else []


def _explicit_chains_from_rows(rows: list[dict], committed_urls: set[str], host_allowed) -> list[list[str]]:
    """Ordered redirect chains whose own terminal response committed, never response-array adjacency."""
    chains: list[list[str]] = []
    for index, row in enumerate(rows):
        if not _terminal_row_committed(row, committed_urls, host_allowed):
            continue
        chain = _normalised_committed_chain(row.get("redirect_chain") or (), row["url"], committed_urls, host_allowed)
        _append_unique_chain(chains, chain)
        chain = _chain_leading_to_row(rows, index)
        chain = _normalised_committed_chain(chain, row["url"], committed_urls, host_allowed)
        _append_unique_chain(chains, chain)
    return chains


def _structured_redirect_rows(value) -> list[dict]:
    rows: list[dict] = []
    for item in value if isinstance(value, (list, tuple)) else ():
        if not isinstance(item, dict):
            continue
        url = _navigation_url(item.get("url") or item.get("from") or item.get("source"))
        if not url:
            continue
        row = {"url": url, "status": _document_response_status(item.get("status"))}
        row.update(_redirect_linkage_fields(item, url))
        rows.append(row)
    return rows


def _explicit_redirect_chain_value_chains(value, committed_urls: set[str], host_allowed) -> list[list[str]]:
    chains: list[list[str]] = []
    for chain in _explicit_chains_from_rows(_structured_redirect_rows(value), committed_urls, host_allowed):
        _append_unique_chain(chains, chain)
    return chains


def _navigation_request_rows(raw_rows) -> list[dict]:
    rows: list[dict] = []
    for req in raw_rows if isinstance(raw_rows, (list, tuple)) else ():
        if isinstance(req, dict):
            navigation = bool(req.get("navigation") or req.get("main_frame") or req.get("is_navigation") or req.get("nav"))
            url = _navigation_url(req.get("url"))
            status = _document_response_status(req.get("status"))
        elif isinstance(req, (list, tuple)) and len(req) >= 2:
            navigation = bool(req[2]) if len(req) >= 3 else False
            url = _navigation_url(req[1])
            status = _document_response_status(req[5]) if len(req) >= 6 else 0
        else:
            continue
        if not navigation or not url:
            continue
        row = {"url": url, "status": status}
        if isinstance(req, dict):
            row.update(_redirect_linkage_fields(req, url))
        rows.append(row)
    return rows


def _response_backed_redirect_chains(out: dict, committed_urls: list[str], host_allowed) -> list[list[str]]:
    """Explicitly linked redirect chains whose landing URLs have frame-commit proof.

    Array adjacency is deliberately insufficient evidence: an unrelated redirect followed by a separate
    navigation must not become part of the visit. Structured redirect chains, redirected_from parentage and
    redirect_to/location links are the only accepted provenance.
    """
    committed = set(committed_urls)
    chains: list[list[str]] = []
    for chain in _explicit_chains_from_rows(_document_response_rows(out), committed, host_allowed):
        _append_unique_chain(chains, chain)
    for chain in _explicit_redirect_chain_value_chains(out.get("redirect_chain"), committed, host_allowed):
        _append_unique_chain(chains, chain)
    request_rows = _navigation_request_rows(out.get("requests"))
    for chain in _explicit_chains_from_rows(request_rows, committed, host_allowed):
        _append_unique_chain(chains, chain)
    return chains


def _observed_navigation_candidates(out: dict, host_allowed) -> list[list[str]]:
    """Explicit redirect chains; committed frame URLs are already in visited_urls/page.url."""
    final_url = _navigation_url(out.get("final_url"))
    committed = _committed_navigation_urls(out, final_url)
    return _response_backed_redirect_chains(out, committed, host_allowed)


def _cap_navigation_urls(urls: list[str], final_url: str, limit: int = 50) -> list[str]:
    if len(urls) <= limit:
        return urls
    if final_url and final_url in urls:
        if urls.index(final_url) < limit:
            return urls[:limit]
        return urls[:limit - 1] + [final_url]
    return urls[:limit]


def _flatten_url_values(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _flatten_url_values(item)


def _merge_navigation_candidates(existing, chains: list[list[str]], final_url: str, limit: int = 50) -> list[str]:
    """Merge committed frame URLs with explicit redirect chains, predecessors immediately before landing."""
    final_url = _navigation_url(final_url)
    chain_rows: list[list[str]] = []
    for chain in chains or ():
        urls = _navigation_chain_urls(chain)
        if len(urls) > 1:
            chain_rows.append(urls)

    predecessor_urls = {url for chain in chain_rows for url in chain[:-1]}
    landing_urls = {chain[-1] for chain in chain_rows}
    removable_predecessors = predecessor_urls - landing_urls
    base: list[str] = []
    for value in _flatten_url_values(existing):
        url = _navigation_url(value)
        if url and url not in base and url not in removable_predecessors:
            base.append(url)

    by_landing: dict[str, list[str]] = {}
    for chain in chain_rows:
        landing = chain[-1]
        predecessors = by_landing.setdefault(landing, [])
        for url in chain[:-1]:
            if url != landing and url not in predecessors:
                predecessors.append(url)

    merged: list[str] = []
    seen: set[str] = set()

    def emit(url: str) -> None:
        if url and url not in seen:
            seen.add(url)
            merged.append(url)

    def emit_predecessors(landing: str) -> None:
        for url in by_landing.get(landing, ()):
            emit(url)

    for url in base:
        emit_predecessors(url)
        emit(url)
    for chain in chain_rows:
        landing = chain[-1]
        if landing in seen:
            continue
        for url in chain[:-1]:
            emit(url)
        emit(landing)
    if final_url:
        if final_url not in seen:
            emit_predecessors(final_url)
        emit(final_url)
    return _cap_navigation_urls(merged, final_url, limit)


def _enrich_navigation_provenance(out: dict, allowed_origins=None) -> None:
    """Add same-host/operator-scoped redirect hops captured by navigation instrumentation to visited_urls.

    The source rows are browser navigation requests/responses only. This never consults task text, never adds
    subresources, and never widens egress authorization; provenance follows the already-enforced host scope.
    """
    if not isinstance(out, dict):
        return
    final_url = _navigation_url(out.get("final_url"))
    origins = _coerce_egress_origins(allowed_origins)
    fallback_host = ""
    if not origins and final_url:
        target = _navigation_target(final_url)
        fallback_host = target[0] if target else ""

    def host_allowed(url: str) -> bool:
        target = _navigation_target(url)
        if target is None:
            return False
        host, port = target
        if origins:
            return any(_origin_allows_host(origin, host, port) for origin in origins)
        return bool(fallback_host) and host == fallback_host

    candidates = _observed_navigation_candidates(out, host_allowed)
    if not candidates and not final_url:
        return
    scoped: list[list[str]] = []
    for chain in candidates:
        scoped_chain: list[str] = []
        for url in chain:
            if host_allowed(url) and url not in scoped_chain:
                scoped_chain.append(url)
        if len(scoped_chain) > 1:
            scoped.append(scoped_chain)
    # Preserve one representative URL per distinct observed origin (scheme, host, effective port)
    # BEFORE the 50-URL cap across visited_urls, document_responses, and redirect candidates so
    # neither port/scheme changes nor high same-host volume can hide an off-envelope crossing.
    host_samples: dict[tuple[str, str, int | None], str] = {}
    raw_pre_cap: list[str] = []
    for raw_list in (out.get("visited_host_urls"), out.get("visited_urls")):
        if isinstance(raw_list, (list, tuple)):
            raw_pre_cap.extend(u for u in raw_list if isinstance(u, str) and u)
    for row in out.get("document_responses") if isinstance(out.get("document_responses"), (list, tuple)) else ():
        if isinstance(row, dict):
            raw_pre_cap.extend(_document_response_observed_urls(row, str(final_url or "")))
    for chain in candidates:
        raw_pre_cap.extend(u for u in chain if isinstance(u, str) and u)
    if isinstance(final_url, str) and final_url:
        raw_pre_cap.append(final_url)
    for raw_u in raw_pre_cap:
        canon_u = _navigation_url(raw_u)
        if not canon_u:
            continue
        parsed = urlparse(canon_u)
        scheme = (parsed.scheme or "").casefold()
        host = (parsed.hostname or "").casefold()
        try:
            port = parsed.port or (443 if scheme == "https" else 80 if scheme == "http" else None)
        except ValueError:
            port = None
        origin_key = (scheme, host, port) if (scheme and host) else None
        if origin_key and origin_key not in host_samples:
            host_samples[origin_key] = canon_u
    if host_samples:
        out["visited_host_urls"] = list(host_samples.values())
    merged = _merge_navigation_candidates(out.get("visited_urls"), scoped, final_url)
    if merged:
        out["visited_urls"] = merged


def _accepts_kw(fn, keyword: str) -> bool:
    try:
        signature = inspect.signature(fn)
    except (TypeError, ValueError):
        return True
    return (keyword in signature.parameters
            or any(param.kind is inspect.Parameter.VAR_KEYWORD for param in signature.parameters.values()))


def run_script(path: str, timeout=90, key: str | None = None, params: dict | None = None,
               session_id: str | None = None, effect_class: str | None = None,
               commit_approved: bool = False, deadline: float | None = None, allowed_hosts=None,
               start_url: str | None = None) -> dict:
    """key = map key ("<site>" or "<site>#<state>"): a signed-in state's cookies are handed to the script via a
    temporary file named in ATLAS_STORAGE_STATE (never written into the script). params = slot values for a
    parameterised script, passed as JSON in ATLAS_PARAMS. Safe to call from several threads (atlas/batch.py):
    the state file goes in the script's own env, not os.environ.

    session_id is a workflow-continuity handle within one trusted caller, not a multi-tenant OS isolation
    boundary. When it is set, the worker request carries a deterministic session_identity derived from
    (auth key, storage-state fingerprint), and the worker fails closed rather than reusing a context across
    authenticated identities."""
    if _external_commit_blocked(effect_class, commit_approved):
        return _commit_blocked()
    with auth.state_file(key) if key else contextlib.nullcontext(os.environ.get("ATLAS_STORAGE_STATE")) as ss:
        extra = {"deadline": deadline} if deadline is not None else {}
        if allowed_hosts is not None and _accepts_kw(_run_script, "allowed_hosts"):
            extra["allowed_hosts"] = allowed_hosts
        if key is not None and _accepts_kw(_run_script, "auth_key"):
            extra["auth_key"] = key
        if start_url is not None and _accepts_kw(_run_script, "start_url"):
            extra["start_url"] = start_url
        if session_id is None and effect_class is None and not commit_approved:
            return _run_script(path, timeout, params, ss, **extra)
        return _run_script(path, timeout, params, ss, session_id=session_id, effect_class=effect_class,
                           commit_approved=commit_approved, **extra)


WORKER_ENV = ("ATLAS_STORAGE_STATE", "ATLAS_SIMULATE", "ATLAS_BLOCK_MEDIA", "ATLAS_CONTACT", "ATLAS_COMMIT_GUARD",
              "ATLAS_DOWNLOAD_EGRESS_NETS", "ATLAS_ACTION_TIMEOUT_MS", "ATLAS_EFFECT_CLASS",
              "ATLAS_COMMIT_APPROVED")
INFRA_RESTARTS_DEFAULT = 3
_INFRA_ERROR_SIGNATURES = (
    ("target crashed", "target_crashed"),
    ("target page, context or browser has been closed", "target_closed"),
    ("browser has been closed", "browser_closed"),
    ("browser disconnected", "browser_disconnected"),
)


def _infra_crash_kind(result: dict | None) -> str | None:
    """Infrastructure crash kind for a worker result, or None for an ordinary script failure."""
    if not isinstance(result, dict):
        return None
    if result.get("infra_error") and isinstance(result.get("infra_kind"), str):
        return result["infra_kind"]
    error = str(result.get("error") or "").casefold()
    for signature, kind in _INFRA_ERROR_SIGNATURES:
        if signature in error:
            return kind
    if result.get("browser_connected") is False:
        return "browser_disconnected"
    if error.strip() == "worker crashed":
        return "worker_crashed"
    if result.get("worker_exited"):
        return "worker_process_exit"
    return None


def _infra_restart_limit() -> int:
    try:
        return max(0, int(os.environ.get("ATLAS_INFRA_RESTARTS", INFRA_RESTARTS_DEFAULT)))
    except (TypeError, ValueError):
        return INFRA_RESTARTS_DEFAULT


def _read_only_retryable(effect_class: str | None, session_id: str | None) -> bool:
    return session_id is None and str(effect_class or "read_only").strip().casefold() == "read_only"


_READ_METHODS = {"GET", "HEAD", "OPTIONS"}


def _request_log_copy(result: dict):
    log = result.get("requests")
    if not isinstance(log, (list, tuple)):
        return None
    return [list(req) if isinstance(req, (list, tuple)) else req for req in log]


def _attempt_audit_entry(result: dict, kind: str | None = None) -> dict:
    """The part of one worker attempt needed for the network audit, detached from the result dict."""
    entry = {"error": result.get("error"), "requests": _request_log_copy(result),
             "requests_lost": bool(result.get("requests_lost")),
             "requests_truncated": bool(result.get("requests_truncated")),
             "redirect_chain": list(result.get("redirect_chain") or [])}
    if kind or result.get("infra_kind"):
        entry["infra_kind"] = kind or result.get("infra_kind")
    if result.get("request_audit_incomplete"):
        entry["request_audit_incomplete"] = True
    if result.get("not_dispatched"):
        entry["not_dispatched"] = True
    return entry


def _crash_attempt_provably_read_only(result: dict) -> bool:
    """True only when this crashed attempt's surviving request log proves no write was dispatched."""
    log = result.get("requests")
    if not isinstance(log, (list, tuple)) or result.get("requests_lost") or result.get("requests_truncated"):
        return False
    for req in log:
        method = req[0] if isinstance(req, (list, tuple)) and req else req.get("method") if isinstance(req, dict) else None
        if str(method or "").upper() not in _READ_METHODS:
            return False
    return True


def _infra_error_message(result: dict) -> str:
    detail = str(result.get("error") or "").strip()
    if detail.startswith("INFRA_"):
        return detail
    kind = result.get("infra_kind")
    if kind == "browser_disconnected":
        prefix = "INFRA_BROWSER_DISCONNECTED"
    elif kind in ("worker_crashed", "worker_process_exit"):
        prefix = "INFRA_WORKER_CRASH"
    else:
        prefix = "INFRA_BROWSER_CRASH"
    return f"{prefix}: {detail}" if detail else prefix


class _WorkerWaitTimedOut(Exception):
    """The absolute script deadline expired before this worker attempt was dispatched."""


def _deadline_remaining(deadline: float | None, timeout: float) -> float:
    if deadline is None:
        return float(timeout)
    left = float(deadline) - time.monotonic()
    if left <= 0:
        raise _WorkerWaitTimedOut()
    return max(0.001, min(float(timeout), left))


class _Worker:
    """Client for atlas/worker.py (a warm Chromium in its own process). Killed and respawned on timeout/crash."""

    def __init__(self, script: str | None = None):
        self.script = script or str(Path(__file__).with_name("worker.py"))
        self.p = None
        self.q = None
        self.lock = threading.Lock()
        self.dead = False
        self.generation = 0
        self.proxy = None
        self.job = None
        self.scratch = None

    def _close_job(self) -> None:
        job, self.job = self.job, None
        if job is not None:
            with contextlib.suppress(Exception):
                job.close()

    def _cleanup_scratch(self) -> None:
        scratch, self.scratch = self.scratch, None
        if scratch is None:
            return
        for attempt in range(20):
            try:
                scratch.cleanup()
                return
            except Exception:  # noqa: BLE001 - Windows browser processes can release profile locks a little late
                if attempt == 19:
                    return
                time.sleep(0.05)

    def _start(self, deadline: float | None = None):
        use_sandbox = sandbox.sandbox_enabled()
        self._close_job()
        self._cleanup_scratch()
        job = scratch = None
        preexec_fn = None
        cwd = None
        if use_sandbox:
            if self.proxy is None or not self.proxy.running:
                self.proxy = sandbox_proxy.EgressProxy().start()
            scratch = tempfile.TemporaryDirectory(prefix="atlas-worker-", ignore_cleanup_errors=True)
            cwd = scratch.name
            env = sandbox.scrub_worker_env(scratch_dir=cwd, extra={
                "PYTHONIOENCODING": "utf-8",
                "ATLAS_WORKER_SCRATCH": cwd,
                "ATLAS_SANDBOX_PROXY_URL": self.proxy.proxy_url,
                "ATLAS_SANDBOX_PROXY_PORT": str(self.proxy.port),
                "HTTP_PROXY": self.proxy.proxy_url,
                "HTTPS_PROXY": self.proxy.proxy_url,
                "http_proxy": self.proxy.proxy_url,
                "https_proxy": self.proxy.proxy_url,
            })
            if sys.platform == "win32":
                job = sandbox.create_windows_job()
            elif os.name == "posix":
                preexec_fn = sandbox.posix_resource_limits
        else:
            env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
        try:
            popen_kwargs = {"preexec_fn": preexec_fn} if preexec_fn is not None else {}
            self.p = subprocess.Popen([sys.executable, "-I", self.script],
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                      text=True, encoding="utf-8", env=env, cwd=cwd, **popen_kwargs)
            if job is not None:
                job.assign_pid(self.p.pid)
        except Exception:
            with contextlib.suppress(Exception):
                if self.p is not None:
                    self.p.kill()
            self.p = None
            if job is not None:
                with contextlib.suppress(Exception):
                    job.close()
            if scratch is not None:
                with contextlib.suppress(Exception):
                    scratch.cleanup()
            raise
        self.job = job
        self.scratch = scratch
        self.q = queue.Queue()
        threading.Thread(target=lambda p=self.p, q=self.q: [q.put(line_out) for line_out in p.stdout] + [q.put(None)],
                         daemon=True).start()
        ready = self.q.get(timeout=_deadline_remaining(deadline, 60))
        if not ready or not json.loads(ready).get("ready"):
            raise RuntimeError("worker did not start")
        self.dead = False
        self.generation += 1

    def kill(self):
        self.dead = True
        p = self.p
        if p:
            with contextlib.suppress(Exception):
                p.kill()
        self._close_job()
        if p:
            with contextlib.suppress(Exception):
                p.wait(timeout=2)
        self._cleanup_scratch()
        if self.proxy is not None:
            with contextlib.suppress(Exception):
                self.proxy.stop()
            self.proxy = None
        self.p = None

    def _stage_static_first_cache(self, request_env: dict) -> dict:
        """Copy the harness-owned preflight body into this worker's scratch before the sandboxed script reads it.

        The source must be the exact kind of short-lived file scriptgen creates in the parent temp directory, and
        the bytes are hash-checked before staging. Anything unexpected simply drops the cache metadata; the static
        route can still perform its own checked plain GET.
        """
        params = {}
        cfg = {}
        try:
            params = json.loads(request_env.get("ATLAS_PARAMS") or "{}")
            cfg = params.get("__atlas_static_first") if isinstance(params, dict) else None
            cached = cfg.get("cached_document") if isinstance(cfg, dict) else None
            if not isinstance(cached, dict) or not cached.get("path"):
                return request_env
            if self.scratch is None:
                return request_env  # no Python filesystem sandbox: the original temp file is readable
            source = Path(str(cached.get("path") or "")).resolve()
            temp_root = Path(tempfile.gettempdir()).resolve()
            if (source.parent != temp_root or not source.name.startswith("atlas-static-first-")
                    or not source.name.endswith(".body")):
                raise ValueError("unexpected static cache path")
            body = source.read_bytes()
            if len(body) > 3 * 1024 * 1024 or hashlib.sha256(body).hexdigest() != str(cached.get("sha256") or ""):
                raise ValueError("static cache hash/size mismatch")
            staged = Path(self.scratch.name) / "atlas-static-first.body"
            staged.write_bytes(body)
            cached = dict(cached)
            cached["path"] = str(staged)
            cfg = dict(cfg)
            cfg["cached_document"] = cached
            params = dict(params)
            params["__atlas_static_first"] = cfg
            out = dict(request_env)
            out["ATLAS_PARAMS"] = json.dumps(params)
            return out
        except Exception:  # noqa: BLE001 - cache staging is an optimization, never a reason to fail the run
            try:
                if isinstance(params, dict) and isinstance(cfg, dict):
                    cfg = dict(cfg)
                    cfg.pop("cached_document", None)
                    params = dict(params)
                    params["__atlas_static_first"] = cfg
                    out = dict(request_env)
                    out["ATLAS_PARAMS"] = json.dumps(params)
                    return out
            except Exception:  # noqa: BLE001
                pass
            return request_env

    def run(self, path: str, env: dict, timeout: float, session_id: str | None = None,
            session_identity: str | None = None, existing_session: bool = False,
            deadline: float | None = None, allowed_hosts=None, allow_loopback_origins=None) -> dict | None:
        """Result dict, or None when a stateless script must use the cold path."""
        blocked_since = 0

        def finish(out):
            if out is None:
                return None
            proxy = self.proxy
            if proxy is not None:
                blocked = [entry for entry in proxy.blocked_requests() if int(entry.get("seq") or 0) > blocked_since]
                hosts = sorted({str(entry.get("host") or "") for entry in blocked if entry.get("host")})
                if hosts:
                    out["sandbox_blocked_hosts"] = hosts
            _enrich_navigation_provenance(out, allowed_hosts)
            return out

        with self.lock:
            if not self.p or self.p.poll() is not None:
                if existing_session:
                    return finish({"answer": None,
                                   "error": f"SESSION_LOST: worker holding session {session_id!r} exited",
                                   "session_alive": False})
                try:
                    self._start(deadline=deadline)
                except Exception as e:  # noqa: BLE001 - no script request was written yet: provably zero dispatch
                    self.kill()
                    return finish({"answer": None, "error": f"INFRA_WORKER_START_FAILED: {type(e).__name__}: {str(e)[:240]}",
                                   "requests": [], "not_dispatched": True,
                                   "infra_error": True, "infra_kind": "worker_start_failed"})
            if self.proxy is not None and self.proxy.running:
                policy_hosts, policy_loopbacks = _egress_policy_for_script(path, None, {}, allowed_hosts)
                allowed_hosts = policy_hosts
                if allow_loopback_origins is None:
                    allow_loopback_origins = policy_loopbacks
                self.proxy.set_allowed_hosts(allowed_hosts or (), allow_loopback_origins=allow_loopback_origins)
                blocked_since = max((int(entry.get("seq") or 0) for entry in self.proxy.blocked_requests()), default=0)
            request_env = self._stage_static_first_cache(dict(env))
            if self.proxy is not None and self.proxy.running:
                request_env["ATLAS_SANDBOX_ALLOWED_HOSTS"] = json.dumps(_egress_audit_hosts(allowed_hosts or []))
                request_env["ATLAS_SANDBOX_ALLOWED_ORIGINS"] = json.dumps(_egress_origin_env(allowed_hosts or []))
            request = {"path": path, "env": request_env, "session_id": session_id}
            if session_id:
                request["session_identity"] = session_identity or ""
            try:
                self.p.stdin.write(json.dumps(request) + "\n")
                self.p.stdin.flush()
                line = self.q.get(timeout=_deadline_remaining(deadline, timeout))
            # requests_lost: the script may have navigated or written before it died, but its request log is gone
            except _WorkerWaitTimedOut:
                self.kill()
                return finish({"answer": None, "error": "TIMEOUT: leaf deadline exhausted", "requests_lost": True,
                               "infra_error": True, "infra_kind": "worker_timeout"})
            except queue.Empty:
                self.kill()
                return finish({"answer": None, "error": f"TIMEOUT after {timeout}s", "requests_lost": True})
            except (BrokenPipeError, OSError, ValueError):
                self.kill()
                return finish({"answer": None, "error": "worker crashed", "requests_lost": True,
                               "infra_error": True, "infra_kind": "worker_crashed"})
            if line is None:
                self.kill()
                return finish({"answer": None, "error": "worker crashed", "requests_lost": True,
                               "infra_error": True, "infra_kind": "worker_crashed"})
            try:
                reply = json.loads(line)
            except json.JSONDecodeError:
                self.kill()
                return finish({"answer": None, "error": "malformed worker reply", "requests_lost": True,
                               "infra_error": True, "infra_kind": "worker_protocol_error"})
            if reply.get("cold"):
                return None
            out = reply["result"] if reply.get("ok") else {"answer": None, "error": reply.get("error")}
            if "browser_connected" in reply:
                out["browser_connected"] = reply["browser_connected"]
            if reply.get("not_dispatched"):
                out["not_dispatched"] = True
                out.setdefault("requests", [])
                out["infra_error"] = True
                out.setdefault("infra_kind", "browser_disconnected_before_run")
            return finish(out)

    def close_session(self, session_id: str, timeout: float = 15.0) -> bool:
        with self.lock:
            if not self.p or self.p.poll() is not None:
                return False
            try:
                self.p.stdin.write(json.dumps({"op": "close_session", "session_id": session_id}) + "\n")
                self.p.stdin.flush()
                line = self.q.get(timeout=timeout)
            except (queue.Empty, BrokenPipeError, OSError, ValueError):
                self.kill()
                return False
            if line is None:
                self.kill()
                return False
            try:
                reply = json.loads(line)
            except json.JSONDecodeError:
                return False
            return bool(reply.get("ok") and reply.get("closed"))


class _Pool:
    """ATLAS_WORKERS=N warm workers (default min(6, max(2, cpu_count)): parallel leaves do not serialize behind
    one Chromium). A run takes a free worker (started on first need, up to N) and hands it back; each worker is
    still killed and respawned on its own timeout/crash. Separate processes, not one browser with N contexts:
    worker.py sets the script's env vars process-wide while it runs (ATLAS_PARAMS, cookies), and a timeout kills
    the whole process, which must not take other tasks down."""

    def __init__(self, factory=_Worker):
        self.factory = factory
        self.workers: list = []
        self.busy: set = set()
        self.lock = threading.Lock()
        self.cond = threading.Condition(self.lock)
        self.session_workers: dict[str, _Worker] = {}
        self.session_generations: dict[str, int] = {}
        self.dead_sessions: set[str] = set()
        self.closed_sessions: set[str] = set()

    def _limit(self) -> int:
        default = min(6, max(2, os.cpu_count() or 2))
        explicit = os.environ.get("ATLAS_WORKERS")
        if explicit is None or explicit == "":
            return default
        try:
            return max(1, int(explicit))
        except (TypeError, ValueError):
            return default

    def _free_locked(self):
        for w in self.workers:
            if w not in self.busy:
                return w
        if len(self.workers) < self._limit():
            w = self.factory()
            self.workers.append(w)
            return w
        return None

    def take(self, pinned=None, deadline: float | None = None):
        with self.cond:
            if pinned is not None:
                while pinned in self.busy:
                    self.cond.wait(timeout=_deadline_remaining(deadline, 10 ** 6))
                self.busy.add(pinned)
                return pinned
            while True:
                w = self._free_locked()
                if w is not None:
                    self.busy.add(w)
                    return w
                self.cond.wait(timeout=_deadline_remaining(deadline, 10 ** 6))

    def _take_session(self, session_id: str, with_state: bool = False, deadline: float | None = None):
        def done(w, existing: bool):
            return (w, existing) if with_state else w

        with self.cond:
            while True:
                if session_id in self.dead_sessions or session_id in self.closed_sessions:
                    return done(None, False)
                w = self.session_workers.get(session_id)
                if w is not None and w not in self.workers:
                    self.session_workers.pop(session_id, None)
                    self.session_generations.pop(session_id, None)
                    self.dead_sessions.add(session_id)
                    w = None
                if w is not None:
                    if w in self.busy:
                        pass
                    elif self._dead(w):
                        self._drop_sessions_locked(w)
                        if session_id in self.dead_sessions:
                            return done(None, False)
                        w = None
                    else:
                        self.busy.add(w)
                        return done(w, True)
                if w is None:
                    for candidate in self.workers:
                        if candidate not in self.busy and self._dead(candidate):
                            self._drop_sessions_locked(candidate)
                    w = self._free_locked()
                    if w is not None:
                        self.busy.add(w)
                        self.session_workers[session_id] = w
                        self.session_generations[session_id] = getattr(w, "generation", 0)
                        return done(w, False)
                self.cond.wait(timeout=_deadline_remaining(deadline, 10 ** 6))

    def release(self, w) -> None:
        with self.cond:
            self.busy.discard(w)
            self.cond.notify_all()

    @staticmethod
    def _dead(w) -> bool:
        if getattr(w, "dead", False):
            return True
        if not hasattr(w, "p"):
            return False
        if w.p is None:
            return bool(getattr(w, "generation", 0))
        try:
            return w.p.poll() is not None
        except Exception:  # noqa: BLE001
            return False

    def _drop_sessions_locked(self, w, max_generation: int | None = None) -> None:
        for sid, owner in list(self.session_workers.items()):
            if owner is w:
                if max_generation is not None and self.session_generations.get(sid, 0) > max_generation:
                    continue
                self.session_workers.pop(sid, None)
                self.session_generations.pop(sid, None)
                self.dead_sessions.add(sid)

    @staticmethod
    def _session_lost(session_id: str) -> dict:
        return {"answer": None, "error": f"SESSION_LOST: worker holding session {session_id!r} exited",
                "session_alive": False}

    @staticmethod
    def _session_closed(session_id: str) -> dict:
        return {"answer": None, "error": f"SESSION_LOST: session {session_id!r} was closed or lost",
                "session_alive": False}

    def _finish_run_result(self, w, result: dict | None, generation: int, report_restarts: bool) -> dict | None:
        if result is None:
            return None
        if report_restarts and bool(generation) and generation != getattr(w, "generation", generation):
            result["_worker_restarted"] = True
        kind = _infra_crash_kind(result)
        try:
            process_exited = hasattr(w, "p") and w.p is not None and w.p.poll() is not None
        except Exception:  # noqa: BLE001
            process_exited = True
        if kind is None and process_exited:
            kind = "worker_process_exit"
            result["worker_exited"] = True
        if kind is not None:
            w.kill()
            result["answer"] = None
            result["infra_error"] = True
            result["infra_kind"] = kind
        return result

    def run(self, path: str, env: dict, timeout: float, session_id: str | None = None,
            session_identity: str | None = None, report_restarts: bool = False,
            deadline: float | None = None, allowed_hosts=None, allow_loopback_origins=None) -> dict | None:
        try:
            if session_id:
                w, existing_session = self._take_session(session_id, with_state=True, **({"deadline": deadline} if deadline is not None else {}))
            else:
                w, existing_session = self.take(**({"deadline": deadline} if deadline is not None else {})), False
        except _WorkerWaitTimedOut:
            return {"answer": None, "error": "TIMEOUT: deadline exhausted while waiting for a worker",
                    "requests": [], "not_dispatched": True}
        if w is None:
            with self.cond:
                dead = session_id in self.dead_sessions
            return self._session_lost(session_id) if dead else self._session_closed(session_id)
        generation = getattr(w, "generation", 0)
        try:
            if session_id:
                if existing_session:
                    try:
                        process_gone = w.p is None or w.p.poll() is not None
                    except Exception:  # noqa: BLE001 - fail closed when the process state cannot be read
                        process_gone = True
                    with self.cond:
                        stale = (self.session_workers.get(session_id) is not w or
                                 getattr(w, "generation", 0) != self.session_generations.get(session_id))
                    if process_gone or stale:
                        with self.cond:
                            self._drop_sessions_locked(w)
                            self.session_workers.pop(session_id, None)
                            self.session_generations.pop(session_id, None)
                            self.dead_sessions.add(session_id)
                        return self._session_lost(session_id)
                result = w.run(path, env, timeout, session_id=session_id, session_identity=session_identity,
                               existing_session=existing_session, deadline=deadline,
                               allowed_hosts=allowed_hosts, allow_loopback_origins=allow_loopback_origins)
                result = self._finish_run_result(w, result, generation, report_restarts)
                if not existing_session and result is not None:
                    with self.cond:
                        if self.session_workers.get(session_id) is w and not self._dead(w):
                            self.session_generations[session_id] = getattr(w, "generation", 0)
                return result
            return self._finish_run_result(
                w, w.run(path, env, timeout, deadline=deadline, allowed_hosts=allowed_hosts,
                         allow_loopback_origins=allow_loopback_origins), generation, report_restarts)
        finally:
            cur_gen = getattr(w, "generation", generation)
            restarted = bool(generation) and generation != cur_gen
            if self._dead(w):
                with self.cond:
                    self._drop_sessions_locked(w)
            elif restarted:
                with self.cond:
                    self._drop_sessions_locked(w, max_generation=generation)
            self.release(w)

    def close_session(self, session_id: str) -> bool:
        with self.cond:
            w = self.session_workers.get(session_id)
        if w is None:
            return False
        w = self.take(pinned=w)
        try:
            closed = w.close_session(session_id)
        finally:
            dead = self._dead(w)
            with self.cond:
                if dead:
                    self._drop_sessions_locked(w)
                else:
                    self.session_workers.pop(session_id, None)
                    self.session_generations.pop(session_id, None)
                    self.closed_sessions.add(session_id)
            self.release(w)
        return closed

    def kill(self):
        with self.cond:
            workers = list(self.workers)
            self.session_workers.clear()
            self.session_generations.clear()
        for w in workers:
            w.kill()


WORKER = _Pool()
atexit.register(WORKER.kill)
_PREWARM_LOCK = threading.Lock()
_PREWARM_THREAD = None


def _prewarm_worker_once(pool) -> None:
    global _PREWARM_THREAD
    worker = None
    try:
        with pool.cond:
            if pool.workers:
                return
            worker = pool.factory()
            pool.workers.append(worker)
        start = getattr(worker, "_start", None)
        lock = getattr(worker, "lock", None)
        if callable(start) and lock is not None:
            with lock:
                process = getattr(worker, "p", None)
                try:
                    stopped = process is None or process.poll() is not None
                except Exception:  # noqa: BLE001
                    stopped = True
                if stopped:
                    start()
    except Exception:  # noqa: BLE001 - prewarm is an optimization; the first real run owns any surfaced error
        if worker is not None:
            with contextlib.suppress(Exception):
                worker.kill()
            with pool.cond:
                with contextlib.suppress(ValueError):
                    pool.workers.remove(worker)
    finally:
        with _PREWARM_LOCK:
            if _PREWARM_THREAD is threading.current_thread():
                _PREWARM_THREAD = None


def prewarm_worker() -> None:
    """Start one warm worker in the background so its Chromium launch overlaps the first model call."""
    global _PREWARM_THREAD
    if os.environ.get("ATLAS_WORKER", "1") == "0":
        return
    pool = WORKER
    with _PREWARM_LOCK:
        if _PREWARM_THREAD is not None and _PREWARM_THREAD.is_alive():
            return
        with pool.cond:
            if pool.workers:
                return
        thread = threading.Thread(target=_prewarm_worker_once, args=(pool,), name="atlas-worker-prewarm", daemon=True)
        _PREWARM_THREAD = thread
        thread.start()


def wait_prewarm(timeout: float = 2.0) -> bool:
    """Join the active prewarm thread for up to ``timeout`` seconds, returning whether it finished."""
    with _PREWARM_LOCK:
        thread = _PREWARM_THREAD
    if thread is None:
        return True
    if thread is threading.current_thread():
        return False
    thread.join(max(0.0, float(timeout)))
    return not thread.is_alive()


def close_session(session_id: str) -> bool:
    return WORKER.close_session(session_id)


class SessionHandle:
    def __init__(self, session_id: str | None = None):
        self.session_id = session_id or uuid.uuid4().hex

    def __enter__(self) -> str:
        return self.session_id

    def close(self) -> bool:
        return close_session(self.session_id)

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


def open_session(session_id: str | None = None) -> SessionHandle:
    return SessionHandle(session_id)


def _sandbox_no_runner_result(t0: float, infra_restarts: int = 0) -> dict:
    return {"answer": None, "error": "SANDBOX_FAIL_CLOSED: script has no callable run()",
            "wall_s": round(time.perf_counter() - t0, 2), "infra_restarts": infra_restarts}


def _run_cold_script_sandboxed(path: str, env: dict, timeout: float, deadline: float,
                               allowed_hosts, allow_loopback_origins, t0: float) -> dict:
    worker = _Worker()
    try:
        try:
            res = worker.run(path, env, timeout, deadline=deadline, allowed_hosts=allowed_hosts,
                             allow_loopback_origins=allow_loopback_origins)
        except Exception as e:  # noqa: BLE001
            res = {"answer": None, "error": f"INFRA_WORKER_START_FAILED: {type(e).__name__}: {str(e)[:240]}",
                   "requests": [], "not_dispatched": True, "infra_error": True,
                   "infra_kind": "worker_start_failed"}
    finally:
        worker.kill()
    if res is None:
        return _sandbox_no_runner_result(t0)
    return res


def _run_script(path: str, timeout=90, params: dict | None = None, state: str | None = None,
                session_id: str | None = None, effect_class: str | None = None,
                commit_approved: bool = False, auth_key: str | None = None,
                deadline: float | None = None, allowed_hosts=None, start_url: str | None = None) -> dict:
    if _external_commit_blocked(effect_class, commit_approved):
        return _commit_blocked()
    t0 = time.perf_counter()
    deadline = float(deadline) if deadline is not None else time.monotonic() + float(timeout)
    if session_id and os.environ.get("ATLAS_WORKER", "1") != "1":
        return {"answer": None, "error": "persistent session_id requires ATLAS_WORKER=1"}
    effect_env = {}
    if effect_class is not None:
        effect_env["ATLAS_EFFECT_CLASS"] = effect_class
        effect_env["ATLAS_COMMIT_APPROVED"] = "1" if commit_approved is True else "0"
    elif commit_approved is True:
        effect_env["ATLAS_COMMIT_APPROVED"] = "1"
    worker_mode = os.environ.get("ATLAS_WORKER", "1") == "1"
    if worker_mode:  # on: replay_bench 20 Nov, median 2.2 s -> 0.94 s, same answers
        env = {k: os.environ.get(k) for k in WORKER_ENV} | effect_env | {"ATLAS_PARAMS": json.dumps(params or {}),
                                                                         "ATLAS_STORAGE_STATE": state or ""}
        session_identity = _session_identity(auth_key, state) if session_id else ""
        retryable = _read_only_retryable(effect_class, session_id)
        restart_cap = _infra_restart_limit()
        infra_restarts = 0
        restart_credit = False
        attempt_audit = []
        script_path = str(Path(path).resolve())
        egress_hosts, egress_loopback_origins = _egress_policy_for_script(
            script_path, auth_key, params, allowed_hosts, start_url=start_url)
        while True:
            res = WORKER.run(script_path, env, timeout, session_id=session_id,
                             session_identity=session_identity, report_restarts=True, deadline=deadline,
                             allowed_hosts=egress_hosts, allow_loopback_origins=egress_loopback_origins)
            if res is None:
                break
            if res.pop("_worker_restarted", False):
                if restart_credit:
                    restart_credit = False
                else:
                    infra_restarts += 1
            elif restart_credit:
                restart_credit = False
            kind = _infra_crash_kind(res)
            if kind is not None:
                res["infra_error"] = True
                res.setdefault("infra_kind", kind)
                res["error"] = _infra_error_message(res)
                attempt_audit.append(_attempt_audit_entry(res, kind))
                # A crash after a possible write is not retryable: the retry would repeat the write and then
                # erase the first attempt from the audit. Even a surviving POST log is incomplete here because
                # the crash itself prevents proving what else the dying target dispatched.
                provably_read_only = _crash_attempt_provably_read_only(res)
                if retryable and provably_read_only and infra_restarts < restart_cap:
                    infra_restarts += 1
                    restart_credit = True
                    continue
                if not provably_read_only:
                    res["request_audit_incomplete"] = True
                    res["requests_truncated"] = True  # fail closed: the crash makes the audit unverifiable
                    attempt_audit[-1]["request_audit_incomplete"] = True
                    attempt_audit[-1]["requests_truncated"] = True
            if attempt_audit:
                if kind is None:
                    attempt_audit.append(_attempt_audit_entry(res))
                # Every worker attempt stays represented, including repeated identical GET-only crashes.
                res["attempts"] = list(attempt_audit)
            res["infra_restarts"] = infra_restarts
            res["wall_s"] = round(time.perf_counter() - t0, 2)
            res["warm"] = True
            return res
        if session_id:
            return {"answer": None, "error": "persistent session_id cannot fall back to cold execution",
                    "wall_s": round(time.perf_counter() - t0, 2), "infra_restarts": infra_restarts}
        if sandbox.sandbox_enabled():
            return _sandbox_no_runner_result(t0, infra_restarts)
    if sandbox.sandbox_enabled():
        env = {k: os.environ.get(k) for k in WORKER_ENV} | effect_env | {"ATLAS_PARAMS": json.dumps(params or {}),
                                                                         "ATLAS_STORAGE_STATE": state or ""}
        script_path = str(Path(path).resolve())
        egress_hosts, egress_loopback_origins = _egress_policy_for_script(
            script_path, auth_key, params, allowed_hosts, start_url=start_url)
        res = _run_cold_script_sandboxed(script_path, env, timeout, deadline, egress_hosts,
                                         egress_loopback_origins, t0)
        res.setdefault("infra_restarts", 0)
        res["wall_s"] = round(time.perf_counter() - t0, 2)
        return res
    try:
        script_path = str(Path(path).resolve())
        egress_hosts, _egress_loopbacks = _egress_policy_for_script(
            script_path, auth_key, params, allowed_hosts, start_url=start_url)
        env = {**os.environ, **effect_env, "PYTHONIOENCODING": "utf-8", "ATLAS_PARAMS": json.dumps(params or {}),
               "ATLAS_STORAGE_STATE": state or ""}
        p = subprocess.run([sys.executable, "-I", path], capture_output=True, text=True, encoding="utf-8",
                           timeout=_deadline_remaining(deadline, timeout), env=env)
        # the LAST result line: rt prints it after the script has finished
        line = next((line_out for line_out in reversed(p.stdout.splitlines()) if line_out.startswith("ATLAS_RESULT ")), None)
        res = json.loads(line[len("ATLAS_RESULT "):]) if line else {"answer": None, "error": (p.stderr or "no result")[-400:]}
        obs = next((line_out for line_out in p.stdout.splitlines() if line_out.startswith("ATLAS_OBS ")), None)
        if obs:  # model-written scripts also report the final page's links and buttons
            o = json.loads(obs[len("ATLAS_OBS "):])
            obs_links = o.get("links") or []
            page_links = res.get("final_links") or []
            if page_links:
                seen = {tuple(x) for x in obs_links if isinstance(x, (list, tuple)) and len(x) == 2}
                res["final_links"] = list(obs_links) + [
                    x for x in page_links
                    if not (isinstance(x, (list, tuple)) and len(x) == 2 and tuple(x) in seen)
                ]
            else:
                res["final_links"] = obs_links
            res["final_controls"] = o.get("controls")
    except subprocess.TimeoutExpired:
        res = {"answer": None, "error": f"TIMEOUT after {timeout}s", "requests_lost": True}
    _enrich_navigation_provenance(res, egress_hosts)
    res.setdefault("infra_restarts", 0)
    res["wall_s"] = round(time.perf_counter() - t0, 2)
    return res


def site_of(task: dict) -> str:
    """Map key for a task: the site, plus the login state when the task runs signed in (one map per state)."""
    return auth.keyed(task.get("site") or urlparse(task["start_url"]).netloc, task.get("auth_state"))


def solve(task: dict, model: str, max_calls: int = 2) -> dict:
    t0 = time.perf_counter()
    site = site_of(task)
    m = store.get(site)
    out = {"arm": "map", "model": model, "answer": None, "shots": 0, "llm_calls": 0, "usd": 0.0, "llm_s": 0.0,
           "ok_run": False, "scripts": [], "errors": [], "map_version": m and m.get("version")}
    if not m:
        out["errors"].append(f"no active map for {site}" + (" (map this login state first: python -m atlas map "
                             f"{auth.split(site)[0]} --state {auth.split(site)[1]})" if auth.SEP in site else ""))
        out["latency_s"] = round(time.perf_counter() - t0, 2)
        return out
    hits, ms = lookup.search(site, task["task"])
    out["lookup_ms"] = round(ms, 2)
    extra = "\n".join(x for x in (pages_summary(site, task["task"]), forms_summary(m, task.get("start_url"))) if x)
    base = site_summary(m, hits) + ("\n" + extra if extra else "") + \
        f"\n\nTask: {task['task']}\nThe user is on: {task.get('start_url', m['base_url'])}" + \
        (f"\nAnswer format: {task['answer_format']}" if task.get("answer_format") else "")
    feedback = ""
    prewarm_worker()
    while out["llm_calls"] < max_calls:
        r = llm.call(model, PLANNER, base + feedback, max_out=2500, tag=f"plan:{task.get('id', '')}")
        out["llm_calls"] += 1
        out["usd"] += r["usd"]
        out["llm_s"] += r["latency_s"]
        plan = r["json"] or {}
        out.setdefault("plans", []).append(plan)
        try:
            src, path = generate(m, plan, task["task"], task.get("start_url"))
        except PlanError as e:
            out["errors"].append(f"plan: {e}")
            feedback = f"\n\nYour previous plan {json.dumps(plan)} was rejected: {e}. Fix it."
            continue
        out["scripts"].append(path)
        out["shots"] += 1
        res = run_script(path, key=site)
        out["last_run"] = res
        if res.get("answer") not in (None, "", "None", "[]") and not res.get("error"):
            out["answer"], out["ok_run"] = res["answer"], True
            break
        out["errors"].append(f"run: {res.get('error') or 'empty answer'} at {res.get('final_url')}")
        feedback = (f"\n\nYour previous plan {json.dumps(plan)} ran but failed: {res.get('error') or 'empty answer'} "
                    f"(ended at {res.get('final_url')}). Fix the plan.")
    out["usd"] = round(out["usd"], 6)
    out["latency_s"] = round(time.perf_counter() - t0, 2)
    return out
