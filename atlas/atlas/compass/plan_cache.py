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

from .. import store
from .safety import normalize_host

SCHEMA_VERSION = 1
CACHE_DIRNAME = "compass-plan-cache"
AUTONOMOUS_TRUST_DOMAIN = "autonomous"
INTERACTIVE_MCP_TRUST_DOMAIN = "interactive_mcp"
_TRUST_DOMAIN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


def canonical_trust_domain(trust_domain: str | None) -> str:
    domain = AUTONOMOUS_TRUST_DOMAIN if trust_domain in (None, "") else str(trust_domain)
    if not _TRUST_DOMAIN_RE.fullmatch(domain):
        raise ValueError(f"invalid plan-cache trust domain {trust_domain!r}")
    return domain


_canonical_trust_domain = canonical_trust_domain


def _root_for_domain(root: Path | None, trust_domain: str | None) -> Path:
    base = root or cache_root()
    domain = _canonical_trust_domain(trust_domain)
    # The autonomous cache keeps its historical flat layout. Externally driven interactive
    # sessions live in a physically separate namespace and can never be loaded by run().
    return base if domain == AUTONOMOUS_TRUST_DOMAIN else base / domain


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=repr)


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
