"""Goal-level verified plan reuse cache for the Atlas triager.

The cache is an optimization only: lookup or write failures are treated as a miss and never
make a triage run fail. Records live beside the active Atlas SQLite store so eval store isolation
also isolates plan reuse.
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any

from .. import store

SCHEMA_VERSION = 1
CACHE_DIRNAME = "triager-plan-cache"


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=repr)


def cache_root() -> Path:
    """Directory holding triager plan records for the currently bound Atlas store."""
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


def make_key(
    goal: str,
    *,
    hosts: list[str] | tuple[str, ...] | frozenset[str] | set[str],
    auth_states: list[str] | tuple[str, ...] | frozenset[str] | set[str],
    commit_approved: bool,
    reads_unrestricted: bool,
    approved_commit_count: int = 1,
) -> dict[str, Any]:
    """The exact reuse key: goal text after stripping, effective scope, and commit approval."""
    return {
        "goal": str(goal).strip(),
        "scope": {
            "hosts": sorted(str(host) for host in hosts),
            "auth_states": sorted(str(state) for state in auth_states),
            "commit_approved": bool(commit_approved),
            "approved_commit_count": int(approved_commit_count),
            "reads_unrestricted": bool(reads_unrestricted),
        },
    }


def key_digest(key: dict[str, Any]) -> str:
    return hashlib.sha256(_canonical_json(key).encode("utf-8")).hexdigest()


def path_for_key(key: dict[str, Any], root: Path | None = None) -> Path:
    return (root or cache_root()) / f"{key_digest(key)}.json"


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


def load(key: dict[str, Any], root: Path | None = None) -> dict[str, Any] | None:
    path = path_for_key(key, root)
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(record, dict) or record.get("schema_version") != SCHEMA_VERSION:
        return None
    if record.get("key") != key:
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
) -> dict[str, Any]:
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
    }
    atomic_write_json(path_for_key(key, root), record)
    return record


def mark_stale(key: dict[str, Any], reason: str, root: Path | None = None) -> bool:
    path = path_for_key(key, root)
    record = load(key, root)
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
