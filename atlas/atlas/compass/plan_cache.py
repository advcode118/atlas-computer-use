"""Goal-level verified plan reuse cache for the Atlas compass.

The cache is an optimization only: lookup or write failures are treated as a miss and never
make a triage run fail. Records live beside the active Atlas SQLite store so eval store isolation
also isolates plan reuse.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, unquote, urlencode, urlparse, urlunparse

from .. import store
from .safety import normalize_host

SCHEMA_VERSION = 1
CACHE_DIRNAME = "compass-plan-cache"
AUTONOMOUS_TRUST_DOMAIN = "autonomous"
INTERACTIVE_MCP_TRUST_DOMAIN = "interactive_mcp"
_TRUST_DOMAIN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


def _canonical_trust_domain(trust_domain: str | None) -> str:
    domain = AUTONOMOUS_TRUST_DOMAIN if trust_domain in (None, "") else str(trust_domain)
    if not _TRUST_DOMAIN_RE.fullmatch(domain):
        raise ValueError(f"invalid plan-cache trust domain {trust_domain!r}")
    return domain


def _root_for_domain(root: Path | None, trust_domain: str | None) -> Path:
    base = root or cache_root()
    domain = _canonical_trust_domain(trust_domain)
    # The autonomous cache keeps its historical flat layout. Externally driven interactive
    # sessions live in a physically separate namespace and can never be loaded by run().
    return base if domain == AUTONOMOUS_TRUST_DOMAIN else base / domain


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=repr)


RECORD_IDENTITY_SCHEMA = "atlas.record_identity/v1"
_RECORD_BINDING_KINDS = frozenset({"url_path", "url_query", "hash_route", "dom_selector", "heading", "record_field"})
_FORBIDDEN_RECORD_TOKENS = frozenset({"row", "donor_url"})
# Pagination, result-window, ordering and generic filtering keys describe a view, never the record
# addressed by that view. A binding on one of these keys is not record identity even when its value
# happens to equal an item id (for example ``?limit=20`` does not address item 20).
_NON_RECORD_QUERY_KEYS = frozenset({
    "limit", "per_page", "perpage", "page_size", "pagesize", "results_per_page", "count",
    "max_results", "maxresults", "offset", "cursor", "page", "p", "paged", "page_number",
    "pagenum", "page_index", "pageindex", "sort", "sort_by", "sortby", "order", "order_by",
    "orderby", "dir", "direction", "filter", "filters", "filtering",
})


def _identity_scalar_text(value: Any) -> str | None:
    if value is None or isinstance(value, (bool, dict, list, tuple, set)):
        return None
    text = str(value).strip()
    return text or None


def _identity_token(value: Any) -> str:
    return "-".join(re.findall(r"[a-z0-9]+", str(value or "").casefold()))


def _identity_values_match(left: Any, right: Any) -> bool:
    left_text = _identity_scalar_text(left)
    right_text = _identity_scalar_text(right)
    if left_text is None or right_text is None:
        return False
    if left_text == right_text:
        return True
    left_token = _identity_token(left_text)
    return bool(left_token) and left_token == _identity_token(right_text)


def _hash_route_parts(fragment: Any) -> tuple[bool, str, tuple[tuple[str, str], ...]] | None:
    """``(bang, route_path, ordered_route_query)`` for a hash route, or None for a page anchor."""
    if not isinstance(fragment, str) or not fragment.startswith(("/", "!/")):
        return None
    bang = fragment.startswith("!/")
    route = fragment[1:] if bang else fragment
    if not route.startswith("/"):
        return None
    route_path, separator, route_query = route.partition("?")
    pairs = tuple(parse_qsl(route_query, keep_blank_values=True)) if separator else ()
    return bang, route_path, pairs


def _canonical_hash_route_fragment(fragment: Any) -> str:
    parts = _hash_route_parts(fragment)
    if parts is None:
        return ""
    bang, route_path, query_pairs = parts
    query = urlencode(list(query_pairs), doseq=True)
    return ("!" if bang else "") + route_path + (("?" + query) if query else "")


def canonical_record_identity_url(value: Any) -> str:
    """Canonical scheme/host/path/ordered-query/hash-route spelling for a record-identity URL.

    ``parse_qsl(..., keep_blank_values=True)`` is deliberately kept as an ordered list of pairs:
    duplicate keys and their value sequence remain significant, both in the ordinary query and in
    the query portion of a hash route. Stable ``#/items/42`` and ``#!/section/a`` routes remain
    part of record identity; ordinary page anchors such as ``#description`` do not.
    """
    text = str(value or "").strip()
    try:
        parsed = urlparse(text)
        port = parsed.port
    except ValueError as e:
        raise ValueError(f"record-identity URL is invalid: {e}") from e
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("record-identity URL must be an absolute http(s) URL without userinfo")
    host = parsed.hostname.lower().rstrip(".")
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    if port is not None and not (scheme == "http" and port == 80) and not (scheme == "https" and port == 443):
        host = f"{host}:{port}"
    path = parsed.path or "/"
    query_pairs = parse_qsl(parsed.query, keep_blank_values=True)
    query = urlencode(query_pairs, doseq=True)
    fragment = _canonical_hash_route_fragment(parsed.fragment)
    return urlunparse((scheme, host, path, "", query, fragment))


def _canonical_record_identity_parts(value: Any) -> tuple[Any, ...] | None:
    try:
        canonical = canonical_record_identity_url(value)
    except (TypeError, ValueError):
        return None
    parsed = urlparse(canonical)
    return (
        parsed.scheme,
        parsed.netloc,
        parsed.path or "/",
        tuple(parse_qsl(parsed.query, keep_blank_values=True)),
        parsed.fragment,
    )


def _raw_record_binding_entries_valid(value: dict[str, Any]) -> bool:
    """Validate unprojected binding entries before sanitizer field dropping can hide them."""
    rows = value.get("bindings")
    if rows is None:
        return True
    if not isinstance(rows, list):
        return False
    for row in rows:
        if not isinstance(row, dict):
            return False
        for field in ("path", "kind", "locator"):
            raw = row.get(field)
            if raw is not None and str(raw).strip().casefold() in _FORBIDDEN_RECORD_TOKENS:
                return False
        path = row.get("path")
        if path is not None and str(path).strip() != str(row.get("kind") or "").strip():
            # ``path`` is a legacy/alternate spelling of the binding kind.  It must never open a
            # side channel around the explicit kind allowlist, even under a conflicting spelling.
            return False
    return True


def sanitize_record_identity(value: Any) -> dict[str, Any] | None:
    """Copy only the leaf-owned record-identity contract fields, dropping all provenance extras."""
    if not isinstance(value, dict) or value.get("schema") != RECORD_IDENTITY_SCHEMA:
        return None
    if not _raw_record_binding_entries_valid(value):
        return None
    source = value.get("source_url")
    canonical = value.get("canonical_url")
    if not isinstance(source, str) or not source.strip() or not isinstance(canonical, str) or not canonical.strip():
        return None
    out: dict[str, Any] = {
        "schema": RECORD_IDENTITY_SCHEMA,
        "source_url": source.strip(),
        "canonical_url": canonical.strip(),
    }
    selector = value.get("selector")
    if isinstance(selector, str) and selector.strip():
        out["selector"] = selector.strip()
    record_key = value.get("record_key")
    if _identity_scalar_text(record_key) is not None:
        out["record_key"] = record_key
    bindings: list[dict[str, Any]] = []
    for row in value.get("bindings") if isinstance(value.get("bindings"), list) else []:
        if not isinstance(row, dict):
            continue
        copied: dict[str, Any] = {}
        param = row.get("param")
        if isinstance(param, str) and param.strip():
            copied["param"] = param.strip()
        if _identity_scalar_text(row.get("value")) is not None:
            copied["value"] = row.get("value")
        kind = row.get("kind")
        if isinstance(kind, str) and kind.strip():
            copied["kind"] = kind.strip()
        locator = row.get("locator")
        if isinstance(locator, str) and locator.strip():
            copied["locator"] = locator.strip()
        elif isinstance(locator, int) and not isinstance(locator, bool):
            copied["locator"] = str(locator)
        if copied:
            bindings.append(copied)
    out["bindings"] = bindings
    return out


def receipt_record_identity(receipt: Any) -> dict[str, Any] | None:
    """Read only the dedicated leaf-owned contract field from a receipt object/dict."""
    if isinstance(receipt, dict):
        candidate = receipt.get("record_identity")
    else:
        candidate = getattr(receipt, "record_identity", None)
    return sanitize_record_identity(candidate)


def _query_binding_consistent(pairs: tuple[tuple[str, str], ...], locator: str, value: Any) -> bool:
    matches = [item_value for key, item_value in pairs if key == locator]
    return bool(matches) and any(_identity_values_match(value, item_value) for item_value in matches)


def _path_binding_consistent(path: str, value: Any) -> bool:
    segments = [unquote(segment) for segment in path.split("/") if segment]
    return any(_identity_values_match(value, segment) for segment in segments)


def _hash_binding_consistent(fragment: str, locator: str, value: Any) -> bool:
    parts = _hash_route_parts(fragment)
    if parts is None:
        return False
    _bang, route_path, route_query = parts
    query_matches = [item_value for key, item_value in route_query if key == locator]
    if query_matches:
        return any(_identity_values_match(value, item_value) for item_value in query_matches)
    if any(key == locator for key, _item_value in route_query):
        return False

    segments = [unquote(segment) for segment in route_path.split("/") if segment]
    pieces = [unquote(piece) for piece in re.split(r"[/=]", route_path) if piece]
    route_path_text = unquote(route_path)
    locator_text = unquote(str(locator or "").strip())
    if locator_text != route_path_text and locator_text not in segments and locator_text not in pieces:
        return False
    return any(_identity_values_match(value, piece) for piece in pieces)


def validate_record_identity(value: Any, *, expected_params: dict[str, Any] | None = None,
                             final_url: Any = None) -> dict[str, Any] | None:
    """Validate and normalize one explicit leaf-level record-identity contract.

    This never infers identity from a URL or page text. It verifies only that the leaf's declared
    contract is structurally explicit, internally consistent with its declared URL locations, and
    complete for the exact create-action params being pinned.
    """
    identity = sanitize_record_identity(value)
    if identity is None:
        return None
    if final_url is not None and identity["source_url"] != str(final_url or ""):
        return None
    source_parts = _canonical_record_identity_parts(identity["source_url"])
    canonical_parts = _canonical_record_identity_parts(identity["canonical_url"])
    if source_parts is None or canonical_parts is None or source_parts != canonical_parts:
        return None
    _scheme, _host, path, query_pairs, fragment = source_parts
    rows = identity.get("bindings")
    if not isinstance(rows, list) or not rows:
        return None
    validated: list[dict[str, Any]] = []
    for row in rows:
        param = row.get("param")
        kind = row.get("kind")
        locator = row.get("locator")
        val = row.get("value")
        if not isinstance(param, str) or not param.strip():
            return None
        if kind not in _RECORD_BINDING_KINDS:  # row/donor_url and every inferred path are rejected here
            return None
        binding_path = row.get("path")
        if binding_path is not None and str(binding_path).strip() != str(kind):
            # ``path`` is a legacy/alternate spelling of the binding kind.  Rejecting a mismatch (and
            # therefore row/donor_url spellings too) prevents an inference-side channel around kind.
            return None
        if _identity_scalar_text(val) is None or _identity_scalar_text(locator) is None:
            return None
        locator_text = str(locator).strip()
        if kind == "url_query":
            query_key = locator_text.casefold()
            if query_key in _NON_RECORD_QUERY_KEYS or query_key.startswith(("filter[", "filter_")):
                return None
            if not _query_binding_consistent(query_pairs, locator_text, val):
                return None
        elif kind == "url_path" and not _path_binding_consistent(path, val):
            return None
        elif kind == "hash_route":
            query_key = locator_text.casefold()
            if query_key in _NON_RECORD_QUERY_KEYS or query_key.startswith(("filter[", "filter_")):
                return None
            if not _hash_binding_consistent(fragment, locator_text, val):
                return None
        validated.append({
            "param": param.strip(),
            "value": val,
            "kind": kind,
            "locator": locator_text,
        })
    by_param: dict[str, list[dict[str, Any]]] = {}
    for row in validated:
        rows_for_param = by_param.setdefault(row["param"], [])
        if rows_for_param and any(
            not _identity_values_match(row["value"], corroborating["value"])
            for corroborating in rows_for_param
        ):
            return None
        rows_for_param.append(row)
    if expected_params is not None:
        expected: dict[str, str] = {}
        if not isinstance(expected_params, dict) or not expected_params:
            return None
        for name, param_value in expected_params.items():
            if not isinstance(name, str):
                return None
            text = _identity_scalar_text(param_value)
            if text is None:
                return None
            expected[name] = text
        if set(by_param) != set(expected):
            return None
        for name, expected_value in expected.items():
            if not all(_identity_values_match(row["value"], expected_value) for row in by_param[name]):
                return None
    out = dict(identity)
    out["canonical_url"] = canonical_record_identity_url(identity["source_url"])
    out["bindings"] = validated
    return out


def _record_identity_key(identity: dict[str, Any]) -> Any:
    parts = _canonical_record_identity_parts(identity.get("source_url"))
    bindings = sorted(
        (
            str(row.get("param")),
            str(row.get("value")),
            str(row.get("kind")),
            str(row.get("locator")),
        )
        for row in identity.get("bindings") or []
    )
    record_key = _identity_scalar_text(identity.get("record_key"))
    return (
        parts,
        str(identity.get("selector") or ""),
        record_key,
        tuple(bindings),
    )


def record_identity_matches(pinned: Any, current: Any, *, expected_params: dict[str, Any] | None = None,
                            final_url: Any = None) -> bool:
    """Strict equality of two validated record-identity contracts for the same exact params."""
    expected = validate_record_identity(pinned, expected_params=expected_params)
    if expected is None:
        return False
    observed = validate_record_identity(current, expected_params=expected_params, final_url=final_url)
    return observed is not None and _record_identity_key(expected) == _record_identity_key(observed)


def cache_root() -> Path:
    """Directory holding compass plan records for the currently bound Atlas store."""
    override = os.environ.get("ATLAS_PLAN_CACHE_DIR")
    if override:
        return Path(override).expanduser().resolve()
    if store.use_pg():
        # Postgres has no local store directory. The script cache root is the closest already
        # isolated per-run filesystem location; ordinary SQLite runs use the store directory below.
        base = Path(store.SCRIPT_CACHE).expanduser().resolve().parent
    else:
        base = Path(store.DB).expanduser().resolve().parent
    return base / CACHE_DIRNAME


def _canonical_scope_host(value: Any) -> str:
    """Canonical host[:port] spelling for scope matching, with invalid input preserved verbatim.

    Engine-supplied scopes are already canonical.  Normalizing here as well closes the historical
    hole where a cold run keyed by ``host`` and a warm run keyed by ``https://host/`` (or different
    case/default-port spellings) produced different files for the same effective grant.  Invalid
    authorities are not silently broadened: their exact stripped spelling remains part of the key.
    """
    text = str(value).strip()
    # A state-qualified or whitespace-bearing authority is not a plain scope host.  Never strip
    # those spellings into a broader host grant; keep their exact bytes in the key instead.
    if not text or "#" in text or any(ch.isspace() for ch in text) or ("://" not in text and "/" in text):
        return text
    return normalize_host(text) or text


def _canonical_goal_text(value: Any) -> str:
    """Exact-goal spelling with surrounding whitespace removed and Unicode bytes preserved."""
    return str(value).strip()


def make_key(
    goal: str,
    *,
    hosts: list[str] | tuple[str, ...] | frozenset[str] | set[str],
    auth_states: list[str] | tuple[str, ...] | frozenset[str] | set[str],
    commit_approved: bool,
    reads_unrestricted: bool,
    approved_commit_count: int = 1,
) -> dict[str, Any]:
    """The exact reuse key: normalized goal text, effective scope, and commit approval."""
    return {
        "goal": _canonical_goal_text(goal),
        "scope": {
            "hosts": sorted({_canonical_scope_host(host) for host in hosts}),
            "auth_states": sorted({str(state).strip() for state in auth_states}),
            "commit_approved": bool(commit_approved),
            "approved_commit_count": int(approved_commit_count),
            "reads_unrestricted": bool(reads_unrestricted),
        },
    }


def key_digest(key: dict[str, Any]) -> str:
    return hashlib.sha256(_canonical_json(key).encode("utf-8")).hexdigest()


def path_for_key(key: dict[str, Any], root: Path | None = None, *, trust_domain: str | None = None) -> Path:
    return _root_for_domain(root, trust_domain) / f"{key_digest(key)}.json"


def atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=1, sort_keys=True)
            handle.write("\n")
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def load(key: dict[str, Any], root: Path | None = None, *, trust_domain: str | None = None) -> dict[str, Any] | None:
    domain = _canonical_trust_domain(trust_domain)
    path = path_for_key(key, root, trust_domain=domain)
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(record, dict) or record.get("schema_version") != SCHEMA_VERSION:
        return None
    if record.get("key") != key:
        return None
    if record.get("trust_domain", AUTONOMOUS_TRUST_DOMAIN) != domain:
        return None
    return record


def save(
    key: dict[str, Any],
    *,
    actions: list[dict[str, Any]],
    finish: dict[str, Any],
    map_versions: dict[str, int | None],
    planner_calls: int,
    root: Path | None = None,
    trust_domain: str | None = None,
) -> dict[str, Any]:
    domain = _canonical_trust_domain(trust_domain)
    now = time.time()
    record = {
        "schema_version": SCHEMA_VERSION,
        "status": "active",
        "key": key,
        "created_at": now,
        "updated_at": now,
        "actions": actions,
        "finish": finish,
        "map_versions": dict(sorted(map_versions.items())),
        "planner_calls": int(planner_calls),
        "trust_domain": domain,
    }
    atomic_write_json(path_for_key(key, root, trust_domain=domain), record)
    return record


def mark_stale(key: dict[str, Any], reason: str, root: Path | None = None, *, trust_domain: str | None = None) -> bool:
    domain = _canonical_trust_domain(trust_domain)
    path = path_for_key(key, root, trust_domain=domain)
    record = load(key, root, trust_domain=domain)
    if record is None:
        return False
    record["status"] = "stale"
    record["stale_reason"] = str(reason)[:500]
    record["updated_at"] = time.time()
    try:
        atomic_write_json(path, record)
    except OSError:
        return False
    return True


PARTIAL_SCHEMA_VERSION = 1
PARTIAL_DIRNAME = "compass-partial-leaf-cache"


def partial_root() -> Path:
    """Sibling of the plan cache holding verified leaf-step specs from incomplete runs.

    A full plan is only saved for completed, grounded runs. Runs that abstain or fail after
    verifying individual leaf steps still leave reusable knowledge: the exact leaf-step specs
    whose scripts are in the exact script cache. Surfacing them to the planner on a later
    attempt lets it re-emit the same leaf verbatim so the zero-model exact replay verifies
    the live page again, instead of paying for a fresh write/match plus verification.
    """
    root = cache_root()
    base = root.parent if root.name == CACHE_DIRNAME else root
    return base / PARTIAL_DIRNAME


def partial_path_for_key(key: dict[str, Any]) -> Path:
    return partial_root() / f"{key_digest(key)}.json"


def load_partial(key: dict[str, Any]) -> dict[str, Any] | None:
    try:
        record = json.loads(partial_path_for_key(key).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(record, dict) or record.get("schema_version") != PARTIAL_SCHEMA_VERSION:
        return None
    if record.get("key") != key:
        return None
    specs = record.get("leaf_specs")
    if not isinstance(specs, list):
        return None
    return record


def save_partial(key: dict[str, Any], leaf_specs: list[dict[str, Any]], max_specs: int = 12) -> dict[str, Any] | None:
    """Merge verified leaf specs for this exact goal/scope, newest first, capped. Never raises."""
    if not leaf_specs:
        return load_partial(key)
    try:
        existing = load_partial(key) or {}
        merged: list[dict[str, Any]] = []
        seen: set[str] = set()

        def identity(spec: dict[str, Any]) -> str:
            return _canonical_json([
                spec.get("site") or "", spec.get("start_url") or "",
                " ".join(str(spec.get("task") or "").split()).casefold(),
                spec.get("output_schema") or None,
            ])

        for spec in list(leaf_specs) + list(existing.get("leaf_specs") or []):
            if not isinstance(spec, dict) or not spec.get("task") or not spec.get("start_url"):
                continue
            marker = identity(spec)
            if marker in seen:
                continue
            seen.add(marker)
            merged.append(spec)
            if len(merged) >= max_specs:
                break
        if not merged:
            return None
        now = time.time()
        record = {
            "schema_version": PARTIAL_SCHEMA_VERSION,
            "key": key,
            "created_at": existing.get("created_at") or now,
            "updated_at": now,
            "leaf_specs": merged,
        }
        atomic_write_json(partial_path_for_key(key), record)
        return record
    except Exception:  # noqa: BLE001 - partial caching is strictly an optimization
        return None
