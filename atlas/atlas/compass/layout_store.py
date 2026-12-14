"""Versioned layout memory for Compass phase 4.

This module is intentionally independent of the existing Atlas stores and connector.  It is a
small synchronous service with one public interface, :class:`LayoutStore`, over either a local
SQLite database or a hosted Postgres database reached through psycopg 3.  ``database`` is a
SQLite path (``":memory:"`` and ``sqlite:///...`` are also accepted) or a ``postgresql://`` /
``postgres://`` URL.  Every variable in every query is passed as a database parameter.

A layout is only an ordered tuple of column headers.  The first header is the key column.  The
store never accepts or stores page HTML/text, row values, row key values, answers, cookies, or
credentials.  Layouts are keyed by a digest of the exact URL and the case-sensitive
field name.  ``owner`` is the tenant namespace and must be a stable pseudonymous identifier chosen
by the server.  It must never be a raw user token, session token, or API key; obvious token forms
are rejected, but the server remains responsible for supplying a pseudonymous id.

Tenant privacy and public hints
-------------------------------
``learn`` is a tenant-local hint.  It never writes a shared row.  The promotion flow is therefore
``learn`` locally, call ``lookup`` before the live read, independently verify, then pass
the unchanged lookup tuple to ``record_check``. Plain header tuples do not identify a
learning generation and cannot update trust. ``record_check(...,
ok=True)`` has a stronger contract: the caller asserts that it independently re-verified those
exact headers on that exact URL.  Only that positive independent check can create or refresh a
public layout, and only when the administrator allowlist contains that exact URL, field,
and exact header tuple.  The public row has an empty owner and carries no tenant identifier.  If
either test fails, the memory remains tenant-only by default.

``public_layouts`` is an immutable snapshot of administrator-approved entries.  It gates both
writing and reading: with no exact current approval a shared row is not served or shown, so the
default remains tenant-only and removing an approval revokes access through this interface.  The
canonical forms are::

    {(url, field, headers), ...}
    [{"url": url, "field": field, "headers": headers}, ...]
    {url: {field: headers}}
    {(url, field): headers}
    {url: headers}  # every non-key field in the approved ordered schema

Entries outside these forms are configuration errors and raise ``ValueError``.  Even an exact
allowlist match is not shared when the URL is not suitable for anonymous shared storage: public
HTTPS host only, no userinfo, no private/localhost IP literal, no email-like path,
query or fragment. That screen is deliberately conservative but cannot prove that a URL is
impersonal; administrators must only approve stable generic pages, never account, user, or
row-instance URLs.

Freshness, scoring, and versions
--------------------------------
A layout is fresh for ``LAYOUT_TTL_SECONDS`` (30 days) after it is learned or after a successful
independent check.  Failed checks do not extend freshness.  Stale rows remain for audit, are marked
in ``site_map``, and are not returned by ``lookup``.  Three consecutive failed checks retire the
current version.  A successful check resets that version's consecutive-failure count.  ``score`` is
the Laplace-smoothed verification ratio ``(successes + 1) / (successes + failures + 2)``.

Learning different headers creates a new active version and supersedes the current one.  Only the
current active version serves; older versions are history, not implicit fallbacks.  This fail-closed
rule prevents a superseded schema from silently reappearing after a site layout change.  Retired or
superseded schemas can return only through an explicit fresh ``learn``, not as a side effect of a
check.

``site_map(url)`` returns a JSON-compatible dictionary::

    {
        "url": exact_url,
        "generated_at": epoch_seconds,
        "ttl_seconds": LAYOUT_TTL_SECONDS,
        "fields": {
            exact_field: {
                "serving": metadata_or_none,
                "private": [newest_version_metadata, ...],
                "public": [newest_version_metadata, ...],
            }
        },
    }

``serving`` is the same private-first public-fallback choice made by ``lookup``.  Metadata contains
only headers, the key header, version/status, timestamps, freshness, verification counts, score,
schema hash, and provenance.  It never contains the owner or any page/row/answer data.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import re
import sqlite3
import threading
import time
from collections.abc import Iterable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

LAYOUT_TTL_SECONDS = 30 * 24 * 60 * 60
WORKFLOW_TTL_SECONDS = 7 * 24 * 60 * 60
MAX_CONSECUTIVE_FAILURES = 3
_LAYOUT_FORMAT = "compass.layout/v1"
_PRIVATE = "private"
_PUBLIC = "public"
_ACTIVE = "active"
_SUPERSEDED = "superseded"
_RETIRED = "retired"
_PUBLIC_OWNER = ""

_MAX_URL_CHARS = 4096
_MAX_FIELD_CHARS = 200
_MAX_OWNER_CHARS = 200
_MAX_HEADERS = 100
_MAX_HEADER_CHARS = 120

_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_WHITESPACE = re.compile(r"\s")
_HTML_TAG = re.compile(r"<\s*/?\s*[a-zA-Z][^>]*>")
_URL_HEADER = re.compile(r"^https?://", re.IGNORECASE)
_EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_JWT_PART = re.compile(r"[A-Za-z0-9_-]+")

_SECRET_OWNER_PREFIXES = (
    "sk-",
    "sk_live",
    "xox",
    "ghp_",
    "github_pat_",
    "pat_",
)
_PRIVATE_HOST_SUFFIXES = (
    ".arpa",
    ".internal",
    ".local",
    ".localhost",
)

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS compass_public_workflows (
  policy TEXT NOT NULL,
  version INTEGER NOT NULL,
  marks TEXT NOT NULL,
  verified_at DOUBLE PRECISION NOT NULL,
  fresh_until DOUBLE PRECISION NOT NULL,
  successes INTEGER NOT NULL DEFAULT 0,
  failures INTEGER NOT NULL DEFAULT 0,
  unavailable INTEGER NOT NULL DEFAULT 0,
  consecutive_failures INTEGER NOT NULL DEFAULT 0,
  retired INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (policy, version)
);
CREATE TABLE IF NOT EXISTS compass_journeys (
  owner TEXT NOT NULL,
  route_digest TEXT NOT NULL,
  choices TEXT NOT NULL,
  fresh_until DOUBLE PRECISION NOT NULL,
  PRIMARY KEY (owner, route_digest)
);
CREATE TABLE IF NOT EXISTS compass_path_checks (
  owner TEXT NOT NULL,
  route_digest TEXT NOT NULL,
  failures INTEGER NOT NULL,
  PRIMARY KEY (owner, route_digest)
);
CREATE TABLE IF NOT EXISTS compass_workflow_candidates (
  owner TEXT NOT NULL,
  route_digest TEXT NOT NULL,
  policy TEXT NOT NULL,
  PRIMARY KEY (owner, route_digest)
);
CREATE TABLE IF NOT EXISTS compass_lookup_methods (
  owner TEXT NOT NULL,
  method_key TEXT NOT NULL,
  start_digest TEXT NOT NULL,
  key_label TEXT NOT NULL,
  field_label TEXT NOT NULL,
  route_marks TEXT NOT NULL,
  schema_hash TEXT NOT NULL,
  header_count INTEGER NOT NULL,
  key_column INTEGER NOT NULL,
  field_column INTEGER NOT NULL,
  generation INTEGER NOT NULL,
  status TEXT NOT NULL,
  created_at DOUBLE PRECISION NOT NULL,
  updated_at DOUBLE PRECISION NOT NULL,
  verified_at DOUBLE PRECISION,
  fresh_until DOUBLE PRECISION NOT NULL,
  successes INTEGER NOT NULL,
  failures INTEGER NOT NULL,
  consecutive_failures INTEGER NOT NULL,
  PRIMARY KEY (owner, method_key)
);
CREATE INDEX IF NOT EXISTS compass_lookup_methods_start_field
  ON compass_lookup_methods (owner, start_digest, field_label, status);
CREATE TABLE IF NOT EXISTS compass_layout_versions (
  scope TEXT NOT NULL,
  owner TEXT NOT NULL,
  url TEXT NOT NULL,
  field TEXT NOT NULL,
  version INTEGER NOT NULL,
  headers_json TEXT NOT NULL,
  schema_hash TEXT NOT NULL,
  status TEXT NOT NULL,
  created_at DOUBLE PRECISION NOT NULL,
  updated_at DOUBLE PRECISION NOT NULL,
  verified_at DOUBLE PRECISION,
  fresh_until DOUBLE PRECISION NOT NULL,
  successes INTEGER NOT NULL,
  failures INTEGER NOT NULL,
  consecutive_failures INTEGER NOT NULL,
  score DOUBLE PRECISION NOT NULL,
  provenance_json TEXT NOT NULL,
  PRIMARY KEY (scope, owner, url, field, version)
);
CREATE INDEX IF NOT EXISTS compass_layout_versions_lookup
  ON compass_layout_versions (url, field, scope, owner, status);
CREATE UNIQUE INDEX IF NOT EXISTS compass_layout_versions_one_active
  ON compass_layout_versions (scope, owner, url, field) WHERE status = 'active';
"""


def _now() -> float:
    return time.time()


def _url_key(url: str) -> str:
    if not isinstance(url, str):
        raise TypeError("url must be a string")
    if not url or len(url) > _MAX_URL_CHARS or _WHITESPACE.search(url) or _CONTROL.search(url):
        raise ValueError("url must be a non-empty exact URL without whitespace or control characters")
    try:
        parts = urlsplit(url)
    except ValueError as exc:
        raise ValueError("url is not parseable") from exc
    if not parts.scheme:
        raise ValueError("url must be absolute")
    # Even private URLs can contain credentials. Never persist their raw bytes.
    return hashlib.sha256(url.encode("utf-8")).hexdigest()


def _validate_field(field: str) -> str:
    if not isinstance(field, str):
        raise TypeError("field must be a string")
    if field != field.strip():
        raise ValueError("field must be trimmed")
    if not field or len(field) > _MAX_FIELD_CHARS or _CONTROL.search(field):
        raise ValueError("field must be a non-empty string of at most 200 characters")
    return field


def _validate_headers(headers: tuple[str, ...]) -> tuple[str, ...]:
    if isinstance(headers, (str, bytes, Mapping)):
        raise TypeError("headers must be a tuple of header strings")
    try:
        values = tuple(headers)
    except TypeError as exc:
        raise TypeError("headers must be a tuple of header strings") from exc
    if not 2 <= len(values) <= _MAX_HEADERS:
        raise ValueError("headers must contain between 2 and 100 entries")
    for header in values:
        if not isinstance(header, str):
            raise TypeError("every header must be a string")
        if not header or header != header.strip():
            raise ValueError("headers must be non-empty and trimmed")
        if len(header) > _MAX_HEADER_CHARS or _CONTROL.search(header):
            raise ValueError("headers must be at most 120 characters without control characters")
        if _URL_HEADER.search(header) or _HTML_TAG.search(header):
            raise ValueError("headers are schema labels, not URLs or raw page data")
    if len(set(values)) != len(values):
        raise ValueError("ambiguous column labels")
    return values


def _validate_owner(owner: str) -> str:
    if not isinstance(owner, str):
        raise TypeError("owner must be a string")
    cleaned = owner
    if not cleaned or len(cleaned) > _MAX_OWNER_CHARS or _WHITESPACE.search(cleaned) or _CONTROL.search(cleaned):
        raise ValueError("owner must be a non-empty pseudonymous id without whitespace")
    lowered = cleaned.casefold()
    if lowered.startswith(_SECRET_OWNER_PREFIXES):
        raise ValueError("owner must be a pseudonymous tenant id, not a token")
    parts = cleaned.split(".")
    if (
        len(parts) == 3
        and len(cleaned) > 30
        and all(len(part) >= 10 and _JWT_PART.fullmatch(part) for part in parts)
    ):
        raise ValueError("owner must be a pseudonymous tenant id, not a JWT or raw token")
    return cleaned


def _headers_json(headers: tuple[str, ...]) -> str:
    return json.dumps(list(headers), ensure_ascii=False, separators=(",", ":"))


def _schema_hash(headers: tuple[str, ...]) -> str:
    return hashlib.sha256(_headers_json(headers).encode("utf-8")).hexdigest()


def headers_schema_hash(headers: tuple[str, ...]) -> str:
    """Return the canonical SHA-256 digest of a validated ordered header tuple."""
    return _schema_hash(_validate_headers(headers))


def _score(successes: int, failures: int) -> float:
    return (successes + 1) / (successes + failures + 2)


def _share_safe_url(url: str) -> bool:
    """Conservative host/parameter screen for rows that can cross tenant boundaries."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    if parts.scheme != "https" or not parts.hostname or parts.query or parts.fragment:
        return False
    if parts.username is not None or parts.password is not None:
        return False
    host = parts.hostname.casefold().rstrip(".")
    if host == "localhost" or host.endswith(_PRIVATE_HOST_SUFFIXES):
        return False
    is_ip = True
    try:
        if not ipaddress.ip_address(host).is_global:
            return False
    except ValueError:
        is_ip = False
    if not is_ip and "." not in host:
        return False
    return not _EMAIL.search(unquote(url))


class _SQLiteBackend:
    def __init__(self, database: str):
        path_text = database
        if path_text.startswith("sqlite:///"):
            path_text = path_text[len("sqlite:///"):]
        if path_text == ":memory:":
            target: str | Path = ":memory:"
        else:
            target = Path(path_text)
            target.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(target, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row

    def lock_layout(self, url: str, field: str) -> None:
        self.conn.execute("BEGIN IMMEDIATE")

    def execute(self, sql: str, params: tuple[Any, ...] = ()):
        return self.conn.execute(sql, params)

    def commit(self) -> None:
        self.conn.commit()

    def rollback(self) -> None:
        self.conn.rollback()

    def close(self) -> None:
        self.conn.close()


class _PostgresBackend:
    def __init__(self, database: str):
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as exc:
            raise RuntimeError("postgres layout storage requires psycopg 3") from exc
        self.conn = psycopg.connect(database, row_factory=dict_row)

    def lock_layout(self, url: str, field: str) -> None:
        # Serialize across owners because their checks can update the same public
        # version. Row-level locks alone cannot protect the first version insert.
        self.conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (url + ":" + field,))

    @staticmethod
    def _sql(sql: str) -> str:
        return sql.replace("%", "%%").replace("?", "%s")

    def execute(self, sql: str, params: tuple[Any, ...] = ()):
        translated = self._sql(sql)
        return self.conn.execute(translated, params) if params else self.conn.execute(translated)

    def commit(self) -> None:
        self.conn.commit()

    def rollback(self) -> None:
        self.conn.rollback()

    def close(self) -> None:
        self.conn.close()


class _CheckedHeaders(tuple):
    """Tuple-compatible layout with a local, non-serialized check binding."""

    def __new__(cls, headers, binding):
        result = super().__new__(cls, headers)
        result.binding = binding
        return result


@dataclass(frozen=True)
class SharedPath:
    policy: str
    version: int
    marks: tuple[str, ...]


@dataclass(frozen=True)
class LookupMethod:
    """Parameterized navigation + table schema method.

    Persists ONLY the hashed start URL, hashed link landmarks, opaque full-header
    ``schema_hash``, integer column coordinates, ``generation`` counter, and the two
    query-named column labels (``key_label`` and ``field_label``). Never persists raw
    non-query table headers, entity key values, answer strings, or destination URLs.
    """

    method_key: str
    key_label: str
    field_label: str
    route_marks: tuple[str, ...]
    schema_hash: str
    header_count: int
    key_column: int
    field_column: int
    generation: int = 1
    successes: int = 0
    failures: int = 0
    consecutive_failures: int = 0


def _lookup_method_key(start_digest: str, key_label: str, field_label: str) -> str:
    return hashlib.sha256(
        json.dumps(["native-table-v1", start_digest, key_label, field_label], ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def _validate_route_marks(route_marks: Iterable[str]) -> tuple[str, ...]:
    if isinstance(route_marks, (str, bytes, Mapping)):
        raise TypeError("route_marks must be a sequence of hashed link landmarks")
    marks = tuple(route_marks)
    if len(marks) > 4 or any(not isinstance(m, str) or not re.fullmatch(r"[0-9a-f]{128}", m) for m in marks):
        raise ValueError("Expected between 0 and 4 hashed link landmarks")
    return marks


class LayoutStore:
    """Synchronous versioned layout memory.

    ``database`` is a SQLite path/URL or a Postgres URL.  ``owner`` is a server-supplied
    pseudonymous tenant id.  ``public_layouts`` is the administrator allowlist documented in the
    module docstring.  Instances are safe to share across threads in one process; SQLite file
    locking or Postgres transaction isolation applies across processes, but the service does not
    coordinate simultaneous writers beyond its database constraints.
    """

    def __init__(self, database: str, owner: str, *, public_layouts: object = None,
                 public_workflows: Iterable[str] = ()):
        if not isinstance(database, str):
            raise TypeError("database must be a string")
        if not database:
            raise ValueError("database must not be empty")
        self._owner = _validate_owner(owner)
        self._check_scope = object()
        self._public_layouts = _normalise_allowlist(public_layouts)
        self._policies = frozenset(public_workflows)
        if any(not re.fullmatch(r"[0-9a-f]{64}", key) for key in self._policies):
            raise ValueError("Expected public workflow policy digests")
        if database.casefold().startswith(("postgresql://", "postgres://")):
            self._backend = _PostgresBackend(database)
        else:
            self._backend = _SQLiteBackend(database)
        self._lock = threading.RLock()
        self._closed = False
        try:
            with self._transaction():
                for statement in _SCHEMA_SQL.split(";"):
                    if statement.strip():
                        self._execute(statement)
        except Exception:
            self._backend.close()
            raise

    def journey_choices(self, key: str) -> tuple[int, ...] | None:
        """Tenant-local indices into the operator's approved link and heading labels."""
        if not re.fullmatch(r"[0-9a-f]{64}", key):
            raise ValueError("Expected a journey digest")
        with self._lock, self._transaction():
            return self._current_choices(key, _now())

    def learned_path(self, key: str) -> tuple[str, ...] | None:
        if not re.fullmatch(r"[0-9a-f]{64}", key):
            raise ValueError("Expected a route digest")
        with self._lock, self._transaction():
            return self._current_choices("guided:" + key, _now())

    def lookup_method(self, start_url: str, field: str, key: str | None = None) -> LookupMethod | None:
        """Return one fresh active tenant-local parameterized lookup method, or ``None``.

        Never accepts or stores entity key values or answer strings.
        """
        start_digest = _url_key(start_url)
        field_label = _validate_field(field)
        key_label = _validate_field(key) if key is not None else None
        now = _now()
        with self._lock, self._transaction():
            if key_label is not None:
                mkey = _lookup_method_key(start_digest, key_label, field_label)
                row = self._execute(
                    """SELECT * FROM compass_lookup_methods
                       WHERE owner = ? AND method_key = ? AND status = ? AND fresh_until > ?""",
                    (self._owner, mkey, _ACTIVE, now),
                ).fetchone()
                return self._row_to_lookup_method(row) if row is not None else None
            rows = self._execute(
                """SELECT * FROM compass_lookup_methods
                   WHERE owner = ? AND start_digest = ? AND field_label = ?
                     AND status = ? AND fresh_until > ?""",
                (self._owner, start_digest, field_label, _ACTIVE, now),
            ).fetchall()
            if len(rows) != 1:
                return None
            return self._row_to_lookup_method(rows[0])

    def remember_lookup_method(
        self,
        start_url: str,
        key_label: str,
        field_label: str,
        route_marks: tuple[str, ...],
        headers: tuple[str, ...],
        *,
        prior_marks: tuple[str, ...] | None = None,
        prior_schema_hash: str | None = None,
        prior_generation: int | None = None,
    ) -> bool:
        """Persist only the parameterized route marks, opaque schema digest, column coordinates,
        and the two query-named column labels (``key_label``, ``field_label``) for this tenant.

        Never persists full raw table headers (which could contain entity or answer text),
        entity values, answers, or raw destination URLs. Uses compare-and-set including
        monotonic ``generation`` identity against any existing active fresh row.
        """
        start_digest = _url_key(start_url)
        key_label = _validate_field(key_label)
        field_label = _validate_field(field_label)
        headers = _validate_headers(headers)
        if key_label not in headers or field_label not in headers or key_label == field_label:
            raise ValueError("key_label and field_label must be distinct headers in the verified schema")
        marks = _validate_route_marks(route_marks)
        mkey = _lookup_method_key(start_digest, key_label, field_label)
        schema_hash = _schema_hash(headers)
        header_count = len(headers)
        key_column = headers.index(key_label)
        field_column = headers.index(field_label)
        marks_json = json.dumps(list(marks), separators=(",", ":"))
        with self._lock, self._transaction():
            self._backend.lock_layout("lookup_method:" + mkey, self._owner)
            now = _now()
            existing = self._execute(
                "SELECT * FROM compass_lookup_methods WHERE owner = ? AND method_key = ?",
                (self._owner, mkey),
            ).fetchone()
            if existing is not None and existing["status"] == _ACTIVE and float(existing["fresh_until"]) > now:
                cur_marks = tuple(json.loads(existing["route_marks"]))
                if prior_marks is None or prior_schema_hash is None or prior_generation is None:
                    return False
                if (cur_marks != prior_marks
                        or existing["schema_hash"] != prior_schema_hash
                        or int(existing["generation"]) != prior_generation):
                    return False
            elif prior_marks is not None or prior_schema_hash is not None or prior_generation is not None:
                return False
            new_generation = int(existing["generation"]) + 1 if existing is not None else 1
            self._execute(
                """INSERT INTO compass_lookup_methods (
                     owner, method_key, start_digest, key_label, field_label,
                     route_marks, schema_hash, header_count, key_column, field_column,
                     generation, status, created_at, updated_at, verified_at, fresh_until,
                     successes, failures, consecutive_failures
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 0)
                   ON CONFLICT (owner, method_key) DO UPDATE SET
                     start_digest = excluded.start_digest,
                     key_label = excluded.key_label,
                     field_label = excluded.field_label,
                     route_marks = excluded.route_marks,
                     schema_hash = excluded.schema_hash,
                     header_count = excluded.header_count,
                     key_column = excluded.key_column,
                     field_column = excluded.field_column,
                     generation = excluded.generation,
                     status = excluded.status,
                     updated_at = excluded.updated_at,
                     verified_at = excluded.verified_at,
                     fresh_until = excluded.fresh_until,
                     successes = 0,
                     failures = 0,
                     consecutive_failures = 0""",
                (
                    self._owner,
                    mkey,
                    start_digest,
                    key_label,
                    field_label,
                    marks_json,
                    schema_hash,
                    header_count,
                    key_column,
                    field_column,
                    new_generation,
                    _ACTIVE,
                    now,
                    now,
                    now,
                    now + LAYOUT_TTL_SECONDS,
                ),
            )
            return True

    def record_lookup_method_check(self, start_url: str, method: LookupMethod, ok: bool) -> str:
        """Record a live check of a specific learned generation of a parameterized lookup method.

        Returns one of ``"applied"``, ``"retired"``, or ``"stale"`` (when the row was already
        retired, expired, or superseded by another generation).
        """
        if not isinstance(ok, bool):
            raise TypeError("ok must be a bool")
        if not isinstance(method, LookupMethod):
            raise TypeError("method must be a LookupMethod")
        start_digest = _url_key(start_url)
        expected_key = _lookup_method_key(start_digest, method.key_label, method.field_label)
        if expected_key != method.method_key:
            return "stale"
        with self._lock, self._transaction():
            self._backend.lock_layout("lookup_method:" + method.method_key, self._owner)
            now = _now()
            row = self._execute(
                """SELECT * FROM compass_lookup_methods
                   WHERE owner = ? AND method_key = ? AND status = ? AND fresh_until > ?""",
                (self._owner, method.method_key, _ACTIVE, now),
            ).fetchone()
            if row is None:
                return "stale"
            if (int(row["generation"]) != method.generation
                    or tuple(json.loads(row["route_marks"])) != method.route_marks
                    or row["schema_hash"] != method.schema_hash
                    or int(row["header_count"]) != method.header_count
                    or int(row["key_column"]) != method.key_column
                    or int(row["field_column"]) != method.field_column):
                return "stale"
            if ok:
                self._execute(
                    """UPDATE compass_lookup_methods
                       SET successes = successes + 1, consecutive_failures = 0,
                           verified_at = ?, updated_at = ?, fresh_until = ?
                       WHERE owner = ? AND method_key = ?""",
                    (now, now, now + LAYOUT_TTL_SECONDS, self._owner, method.method_key),
                )
                return "applied"
            consecutive = int(row["consecutive_failures"]) + 1
            retired = consecutive >= MAX_CONSECUTIVE_FAILURES
            self._execute(
                """UPDATE compass_lookup_methods
                   SET failures = failures + 1, consecutive_failures = ?,
                       status = ?, updated_at = ?
                   WHERE owner = ? AND method_key = ?""",
                (consecutive, _RETIRED if retired else _ACTIVE, now, self._owner, method.method_key),
            )
            return "retired" if retired else "applied"

    @staticmethod
    def _row_to_lookup_method(row: Any) -> LookupMethod | None:
        try:
            marks_raw = json.loads(row["route_marks"])
        except (TypeError, json.JSONDecodeError):
            return None
        if not isinstance(marks_raw, list) or not all(isinstance(m, str) for m in marks_raw):
            return None
        header_count = int(row["header_count"])
        key_column = int(row["key_column"])
        field_column = int(row["field_column"])
        generation = int(row["generation"])
        if header_count < 2 or not (0 <= key_column < header_count) or not (0 <= field_column < header_count):
            return None
        if key_column == field_column or generation < 1:
            return None
        return LookupMethod(
            method_key=str(row["method_key"]),
            key_label=str(row["key_label"]),
            field_label=str(row["field_label"]),
            route_marks=tuple(marks_raw),
            schema_hash=str(row["schema_hash"]),
            header_count=header_count,
            key_column=key_column,
            field_column=field_column,
            generation=generation,
            successes=int(row["successes"]),
            failures=int(row["failures"]),
            consecutive_failures=int(row["consecutive_failures"]),
        )

    def _latest_workflow(self, policy: str):
        if policy not in self._policies:
            return None
        return self._execute(
            "SELECT * FROM compass_public_workflows WHERE policy = ? ORDER BY version DESC LIMIT 1",
            (policy,),
        ).fetchone()

    def _candidate(self, policy: str, route: str, now: float) -> tuple[str, ...] | None:
        if policy not in self._policies:
            return None
        row = self._execute(
            """SELECT j.choices FROM compass_journeys j JOIN compass_workflow_candidates c
               ON j.owner = c.owner AND j.route_digest = c.route_digest
               WHERE j.owner = ? AND j.route_digest = ? AND c.policy = ? AND j.fresh_until > ?""",
            (self._owner, route, policy, now),
        ).fetchone()
        return tuple(json.loads(row["choices"])) if row else None

    def workflow_candidate(self, policy: str, key: str) -> tuple[str, ...] | None:
        with self._lock, self._transaction():
            return self._candidate(policy, "guided:" + key, _now())

    def shared_path(self, policy: str) -> SharedPath | None:
        with self._lock, self._transaction():
            row = self._latest_workflow(policy)
            # Never search past an expired or withdrawn version.
            if not row or row["retired"] or row["fresh_until"] <= _now():
                return None
            return SharedPath(policy, row["version"], tuple(json.loads(row["marks"])))

    def workflow_status(self, policy: str) -> dict:
        """Operator-only aggregate counters. No route material or contributor identifiers."""
        with self._lock, self._transaction():
            row = self._latest_workflow(policy)
            if not row:
                return {"version": 0, "status": "absent"}
            status = "retired" if row["retired"] else "expired" if row["fresh_until"] <= _now() else "active"
            return {**{k: row[k] for k in ("version", "verified_at", "fresh_until", "successes",
                                           "failures", "unavailable", "consecutive_failures")}, "status": status}

    def publish_verified_path(self, path: SharedPath, route_key: str, previous: dict) -> bool:
        """Operator only, after fresh sibling checks. Serialize promotion against edits and revocation."""
        if (path.policy not in self._policies or path.version != previous["version"] + 1
                or not re.fullmatch(r"[0-9a-f]{64}", route_key) or not 1 <= len(path.marks) <= 4
                or any(not re.fullmatch(r"[0-9a-f]{128}", mark) for mark in path.marks)):
            return False
        route = "guided:" + route_key
        with self._lock, self._transaction():
            self._backend.lock_layout("workflow", path.policy)
            if isinstance(self._backend, _PostgresBackend):
                self._backend.lock_layout(route, self._owner)
            now = _now()
            row = self._latest_workflow(path.policy)
            if ((row["version"] if row else 0) != previous["version"]
                    or (row and bool(row["retired"]) != (previous["status"] == "retired"))
                    or self._candidate(path.policy, route, now) != path.marks):
                return False
            self._execute(
                """INSERT INTO compass_public_workflows (policy, version, marks, verified_at, fresh_until)
                   VALUES (?, ?, ?, ?, ?)""",
                (path.policy, path.version, json.dumps(path.marks), now, now + WORKFLOW_TTL_SECONDS),
            )
            return True

    def retire_workflow(self, policy: str, version: int) -> bool:
        with self._lock, self._transaction():
            self._backend.lock_layout("workflow", policy)
            row = self._latest_workflow(policy)
            if not row or row["version"] != version or row["retired"]:
                return False
            self._execute("UPDATE compass_public_workflows SET retired = 1 WHERE policy = ? AND version = ?",
                          (policy, version))
            return True

    def record_workflow_check(self, path: SharedPath, ok: bool | None) -> bool:
        """False means stale lease. None is an outage or veto, not evidence of drift."""
        with self._lock, self._transaction():
            self._backend.lock_layout("workflow", path.policy)
            row = self._latest_workflow(path.policy)
            if (not row or row["version"] != path.version or row["retired"] or row["fresh_until"] <= _now()
                    or tuple(json.loads(row["marks"])) != path.marks):
                return False
            streak = row["consecutive_failures"]
            if ok is not None:
                streak = 0 if ok else streak + 1
            self._execute(
                """UPDATE compass_public_workflows SET successes = successes + ?, failures = failures + ?,
                   unavailable = unavailable + ?, consecutive_failures = ?, retired = ?
                   WHERE policy = ? AND version = ?""",
                (int(ok is True), int(ok is False), int(ok is None), streak,
                 int(streak >= MAX_CONSECUTIVE_FAILURES), path.policy, path.version),
            )
            return True

    def familiar_links(self, prefix: tuple[str, ...]) -> set[str]:
        """Hints only: exact destination and label fingerprints from fresh private walks."""
        with self._lock, self._transaction():
            rows = self._execute(
                """SELECT choices FROM compass_journeys
                   WHERE owner = ? AND route_digest LIKE 'guided:%' AND fresh_until > ?
                   ORDER BY fresh_until DESC LIMIT 128""", (self._owner, _now()),
            ).fetchall()
        depth = len(prefix)
        return {path[depth] for row in rows if len(path := tuple(json.loads(row["choices"]))) > depth
                and path[:depth] == prefix}

    def _current_choices(self, key: str, now: float) -> tuple | None:
        row = self._execute(
            "SELECT choices FROM compass_journeys WHERE owner = ? AND route_digest = ? AND fresh_until > ?",
            (self._owner, key, now),
        ).fetchone()
        return tuple(json.loads(row["choices"])) if row else None

    def remember_journey(self, key: str, prior: tuple[int, ...] | None, choices: tuple[int, ...]) -> bool:
        if (not re.fullmatch(r"[0-9a-f]{64}", key) or not 2 <= len(choices) <= 5
                or any(type(i) is not int or not 0 <= i < 4 for i in choices)):
            raise ValueError("Expected a journey digest and approved label indices")
        return self._remember(key, prior, choices)

    def remember_path(self, key: str, prior: tuple[str, ...] | None, marks: tuple[str, ...],
                      *, candidate: str | None = None) -> bool:
        if (not re.fullmatch(r"[0-9a-f]{64}", key) or not 1 <= len(marks) <= 4
                or any(not re.fullmatch(r"[0-9a-f]{128}", mark) for mark in marks)):
            raise ValueError("Expected a route digest and hashed link landmarks")
        if candidate is not None and candidate not in self._policies:
            raise ValueError("Unapproved workflow candidate")
        return self._remember("guided:" + key, prior, marks, candidate)

    def record_path_check(self, key: str, expected: tuple[str, ...], ok: bool) -> bool:
        """Count confirmed drift only. A late check must never retire a different path."""
        if not re.fullmatch(r"[0-9a-f]{64}", key) or not expected:
            raise ValueError("Expected a route digest and path")
        route = "guided:" + key
        with self._lock, self._transaction():
            self._backend.lock_layout(route, self._owner)
            if self._current_choices(route, _now()) != expected:
                return False
            if ok:
                self._clear_path_failures(route)
                return False
            row = self._execute(
                """INSERT INTO compass_path_checks (owner, route_digest, failures) VALUES (?, ?, 1)
                   ON CONFLICT (owner, route_digest) DO UPDATE SET failures = compass_path_checks.failures + 1
                   RETURNING failures""", (self._owner, route),
            ).fetchone()
            if row["failures"] < MAX_CONSECUTIVE_FAILURES:
                return False
            self._execute("UPDATE compass_journeys SET fresh_until = 0 WHERE owner = ? AND route_digest = ?",
                          (self._owner, route))
            return True

    def _clear_path_failures(self, route: str) -> None:
        self._execute("UPDATE compass_path_checks SET failures = 0 WHERE owner = ? AND route_digest = ? AND failures > 0",
                      (self._owner, route))

    def _remember(self, key: str, prior: tuple | None, choices: tuple, candidate: str | None = None) -> bool:
        with self._lock, self._transaction():
            self._backend.lock_layout(key, self._owner)
            now = _now()
            if self._current_choices(key, now) != prior:
                return False
            if key.startswith("guided:"):
                self._clear_path_failures(key)
                # Relearning without the same opt-in must not inherit a previous nomination.
                if candidate:
                    self._execute(
                        """INSERT INTO compass_workflow_candidates (owner, route_digest, policy) VALUES (?, ?, ?)
                           ON CONFLICT (owner, route_digest) DO UPDATE SET policy = excluded.policy""",
                        (self._owner, key, candidate),
                    )
                else:
                    self._execute("DELETE FROM compass_workflow_candidates WHERE owner = ? AND route_digest = ?",
                                  (self._owner, key))
            self._execute(
                """INSERT INTO compass_journeys (owner, route_digest, choices, fresh_until) VALUES (?, ?, ?, ?)
                   ON CONFLICT (owner, route_digest) DO UPDATE SET
                   choices = excluded.choices, fresh_until = excluded.fresh_until""",
                (self._owner, key, json.dumps(choices), now + LAYOUT_TTL_SECONDS),
            )
            return True

    def lookup(self, url: str, field: str) -> tuple[str, ...] | None:
        """Return fresh active headers for an exact URL and field, or ``None``.

        A fresh private version is preferred because it is tenant-specific.  A fresh anonymous
        public version is the fallback.  Stale, superseded, and retired versions never serve.
        """
        url = _url_key(url)
        field = _validate_field(field)
        with self._lock, self._transaction():
            rows = self._execute(
                """SELECT * FROM compass_layout_versions
                   WHERE url = ? AND field = ? AND status = ?
                     AND ((scope = ? AND owner = ?) OR scope = ?)
                   ORDER BY version DESC""",
                (url, field, _ACTIVE, _PRIVATE, self._owner, _PUBLIC),
            ).fetchall()
        return self._snapshot(url, field, rows, _now())

    def _snapshot(self, url, field, rows, now) -> _CheckedHeaders | None:
        visible = [row for row in rows if row is not None and float(row["fresh_until"]) > now
                   and (row["scope"] == _PRIVATE or self._public_row_visible(row))]
        selected = self._serving_row(visible, now)
        if selected is None:
            return None
        # Bind both copies: one check may affect both. Trust counters are not
        # generations, so parallel checks against the same learn still count.
        generations = tuple(sorted(
            (row["scope"], row["version"], json.loads(row["provenance_json"]).get("learn_generation", 0))
            for row in visible
        ))
        headers = _row_headers(selected)
        return _CheckedHeaders(headers, (self._check_scope, url, field, generations)) if headers else None

    def learn(self, url: str, field: str, headers: tuple[str, ...]) -> None:
        """Record or refresh a tenant-local layout hint.

        This method never publishes to the shared/public namespace.  A changed schema starts a new
        active version and supersedes the prior active version. Re-learning records the current
        public generation and refreshes private freshness; verification counts are unchanged.
        """
        url, field, headers = self._clean_key(url, field, headers)
        with self._lock, self._transaction():
            self._backend.lock_layout(url, field)
            now = _now()
            fresh_until = now + LAYOUT_TTL_SECONDS
            basis = self._public_state(url, field) if self._is_publicly_allowed(url, field, headers) else None
            current = self._active_row(_PRIVATE, self._owner, url, field)
            if current is not None and current["schema_hash"] == _schema_hash(headers):
                provenance = json.loads(current["provenance_json"])
                provenance["public_basis"] = basis
                provenance["learn_generation"] = provenance.get("learn_generation", 0) + 1
                self._execute(
                    """UPDATE compass_layout_versions
                       SET updated_at = ?, fresh_until = ?, provenance_json = ?
                       WHERE scope = ? AND owner = ? AND url = ? AND field = ? AND version = ?""",
                    (now, fresh_until, json.dumps(provenance, sort_keys=True),
                     _PRIVATE, self._owner, url, field, current["version"]),
                )
                return
            self._insert_version(
                scope=_PRIVATE,
                owner=self._owner,
                url=url,
                field=field,
                headers=headers,
                now=now,
                origin="tenant_hint",
                public_basis=basis,
                successes=0,
                failures=0,
                consecutive_failures=0,
                verified_at=None,
            )

    def record_check(self, url: str, field: str, headers: tuple[str, ...], ok: bool) -> None:
        """Record an independent check of exact headers.

        Supply the original lookup result from this instance, not a reconstructed
        tuple. Unbound or obsolete results are ignored. ``ok=True`` is verification
        evidence, not a user hint: it refreshes the matching private version and is the only
        operation that may write the anonymous public copy.  It does not create a private layout
        from nothing or revive a retired/superseded one; use ``learn`` for that explicit schema
        assertion.  ``ok=False`` lowers the active matching version's score, does not extend its
        TTL, and retires it on the third consecutive failure.
        """
        if not isinstance(ok, bool):
            raise TypeError("ok must be a bool")
        checked = headers
        url, field, headers = self._clean_key(url, field, headers)
        if not isinstance(checked, _CheckedHeaders):
            return
        schema_hash = _schema_hash(headers)
        with self._lock, self._transaction():
            self._backend.lock_layout(url, field)
            private = self._active_row(_PRIVATE, self._owner, url, field)
            public = self._active_row(_PUBLIC, _PUBLIC_OWNER, url, field)
            now = _now()
            current = self._snapshot(url, field, (private, public), now)
            if current is None or current.binding != checked.binding or current != headers:
                return
            private_matches = (private is not None and private["fresh_until"] > now
                               and private["schema_hash"] == schema_hash)
            public_allowed = self._is_publicly_allowed(url, field, headers)
            public_matches = (public is not None and public["fresh_until"] > now
                              and public["schema_hash"] == schema_hash and public_allowed)
            if ok:
                if private_matches:
                    self._record_success(private, now)
                if public_matches:
                    self._record_success(public, now)
                elif private_matches and public_allowed:
                    # Check events never advance the learn-time generation. A retired
                    # or superseded hint needs a fresh learn followed by another check.
                    basis = json.loads(private["provenance_json"]).get("public_basis")
                    if basis == self._public_state(url, field):
                        self._insert_version(
                            scope=_PUBLIC, owner=_PUBLIC_OWNER, url=url, field=field, headers=headers,
                            now=now, origin="anonymous_independent_check", successes=1, failures=0,
                            consecutive_failures=0, verified_at=now,
                        )
                return
            if private_matches:
                self._record_failure(private, now)
            if public_matches:
                self._record_failure(public, now)

    def site_map(self, url: str) -> dict[str, Any]:
        """Return this tenant's private history plus public hints for one exact URL.

        The result is JSON-compatible and deliberately metadata-only.  Private rows from other
        tenants are not read.  The public rows have no owner.  See the module docstring for the
        exact shape.
        """
        url_key = _url_key(url)
        now = _now()
        with self._lock, self._transaction():
            rows = self._execute(
                """SELECT * FROM compass_layout_versions
                   WHERE url = ? AND ((scope = ? AND owner = ?) OR scope = ?)
                   ORDER BY field ASC, version DESC""",
                (url_key, _PRIVATE, self._owner, _PUBLIC),
            ).fetchall()
        rows = [row for row in rows if row["scope"] == _PRIVATE or self._public_row_visible(row)]
        fields: dict[str, Any] = {}
        for field in sorted({str(row["field"]) for row in rows}):
            field_rows = [row for row in rows if row["field"] == field]
            private = sorted(
                (row for row in field_rows if row["scope"] == _PRIVATE),
                key=lambda row: int(row["version"]),
                reverse=True,
            )
            public = sorted(
                (row for row in field_rows if row["scope"] == _PUBLIC),
                key=lambda row: int(row["version"]),
                reverse=True,
            )
            serving = self._serving_row([row for row in field_rows if row["status"] == _ACTIVE], now)
            fields[field] = {
                "serving": self._metadata(serving, now) if serving is not None else None,
                "private": [self._metadata(row, now) for row in private],
                "public": [self._metadata(row, now) for row in public],
            }
        return {
            "url": url,
            "generated_at": now,
            "ttl_seconds": LAYOUT_TTL_SECONDS,
            "fields": fields,
        }

    def close(self) -> None:
        """Close the underlying database connection.  Closing twice is harmless."""
        with self._lock:
            if self._closed:
                return
            self._backend.close()
            self._closed = True

    @staticmethod
    def _clean_key(url: str, field: str, headers: tuple[str, ...]) -> tuple[str, str, tuple[str, ...]]:
        field = _validate_field(field)
        headers = _validate_headers(headers)
        if field not in headers[1:]:
            raise ValueError("field must exactly match a non-key column")
        return _url_key(url), field, headers

    def _is_publicly_allowed(self, url: str, field: str, headers: tuple[str, ...]) -> bool:
        return (url, field, headers) in self._public_layouts

    def _public_row_visible(self, row: Any) -> bool:
        return self._is_publicly_allowed(str(row["url"]), str(row["field"]), _row_headers(row))

    def _ensure_open(self) -> None:
        if self._closed:
            raise ValueError("layout store is closed")

    @contextmanager
    def _transaction(self):
        self._ensure_open()
        try:
            yield
            self._backend.commit()
        except BaseException:
            self._backend.rollback()
            raise

    def _execute(self, sql: str, params: tuple[Any, ...] = ()):
        return self._backend.execute(sql, params)

    def _latest_row(self, scope: str, owner: str, url: str, field: str):
        return self._execute(
            """SELECT * FROM compass_layout_versions
               WHERE scope = ? AND owner = ? AND url = ? AND field = ?
               ORDER BY version DESC LIMIT 1""",
            (scope, owner, url, field),
        ).fetchone()

    def _public_state(self, url: str, field: str) -> str:
        # Retirement changes status without incrementing the version number.
        row = self._latest_row(_PUBLIC, _PUBLIC_OWNER, url, field)
        return f"{row['version']}:{row['status']}" if row is not None else "absent"

    def _active_row(self, scope: str, owner: str, url: str, field: str):
        return self._execute(
            """SELECT * FROM compass_layout_versions
               WHERE scope = ? AND owner = ? AND url = ? AND field = ? AND status = ?
               ORDER BY version DESC LIMIT 1""",
            (scope, owner, url, field, _ACTIVE),
        ).fetchone()

    def _supersede_active(self, scope: str, owner: str, url: str, field: str, now: float) -> None:
        self._execute(
            """UPDATE compass_layout_versions
               SET status = ?, updated_at = ?
               WHERE scope = ? AND owner = ? AND url = ? AND field = ? AND status = ?""",
            (_SUPERSEDED, now, scope, owner, url, field, _ACTIVE),
        )

    def _insert_version(
        self,
        *,
        scope: str,
        owner: str,
        url: str,
        field: str,
        headers: tuple[str, ...],
        now: float,
        origin: str,
        successes: int,
        failures: int,
        consecutive_failures: int,
        verified_at: float | None,
        public_basis: str | None = None,
    ) -> None:
        latest = self._latest_row(scope, owner, url, field)
        version = int(latest["version"]) + 1 if latest is not None else 1
        self._supersede_active(scope, owner, url, field, now)
        provenance = {
            "format": _LAYOUT_FORMAT,
            "origin": origin,
        }
        if verified_at is not None:
            provenance["verification"] = origin
        if public_basis is not None:
            provenance["public_basis"] = public_basis
        self._execute(
            """INSERT INTO compass_layout_versions (
                 scope, owner, url, field, version, headers_json, schema_hash, status,
                 created_at, updated_at, verified_at, fresh_until, successes, failures,
                 consecutive_failures, score, provenance_json
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                scope,
                owner,
                url,
                field,
                version,
                _headers_json(headers),
                _schema_hash(headers),
                _ACTIVE,
                now,
                now,
                verified_at,
                now + LAYOUT_TTL_SECONDS,
                successes,
                failures,
                consecutive_failures,
                _score(successes, failures),
                json.dumps(provenance, sort_keys=True),
            ),
        )

    def _record_success(self, row: Any, now: float) -> None:
        successes = int(row["successes"]) + 1
        failures = int(row["failures"])
        try:
            provenance = json.loads(row["provenance_json"] or "{}")
        except (TypeError, json.JSONDecodeError):
            provenance = {"format": _LAYOUT_FORMAT}
        provenance["verification"] = (
            "anonymous_independent_check" if row["scope"] == _PUBLIC else "independent_check"
        )
        self._execute(
            """UPDATE compass_layout_versions
               SET successes = ?, consecutive_failures = 0, score = ?, verified_at = ?,
                   updated_at = ?, fresh_until = ?, provenance_json = ?
               WHERE scope = ? AND owner = ? AND url = ? AND field = ? AND version = ?""",
            (
                successes,
                _score(successes, failures),
                now,
                now,
                now + LAYOUT_TTL_SECONDS,
                json.dumps(provenance, sort_keys=True),
                row["scope"],
                row["owner"],
                row["url"],
                row["field"],
                row["version"],
            ),
        )

    def _record_failure(self, row: Any, now: float) -> None:
        successes = int(row["successes"])
        failures = int(row["failures"]) + 1
        consecutive = int(row["consecutive_failures"]) + 1
        status = _RETIRED if consecutive >= MAX_CONSECUTIVE_FAILURES else _ACTIVE
        self._execute(
            """UPDATE compass_layout_versions
               SET failures = ?, consecutive_failures = ?, score = ?, status = ?, updated_at = ?
               WHERE scope = ? AND owner = ? AND url = ? AND field = ? AND version = ?""",
            (
                failures,
                consecutive,
                _score(successes, failures),
                status,
                now,
                row["scope"],
                row["owner"],
                row["url"],
                row["field"],
                row["version"],
            ),
        )

    @staticmethod
    def _serving_row(rows: Iterable[Any], now: float):
        fresh = [row for row in rows if float(row["fresh_until"]) > now]
        private = [row for row in fresh if row["scope"] == _PRIVATE]
        candidates = private or [row for row in fresh if row["scope"] == _PUBLIC]
        if not candidates:
            return None
        return max(candidates, key=lambda row: (int(row["version"]), float(row["score"])))

    @staticmethod
    def _metadata(row: Any, now: float) -> dict[str, Any]:
        headers = list(_row_headers(row))
        try:
            provenance = json.loads(row["provenance_json"] or "{}")
        except (TypeError, json.JSONDecodeError):
            provenance = {}
        provenance.pop("public_basis", None)
        provenance.pop("learn_generation", None)
        return {
            "scope": row["scope"],
            "headers": headers,
            "key_header": headers[0],
            "version": int(row["version"]),
            "status": row["status"],
            "created_at": float(row["created_at"]),
            "updated_at": float(row["updated_at"]),
            "verified_at": float(row["verified_at"]) if row["verified_at"] is not None else None,
            "fresh_until": float(row["fresh_until"]),
            "stale": float(row["fresh_until"]) <= now,
            "successes": int(row["successes"]),
            "failures": int(row["failures"]),
            "consecutive_failures": int(row["consecutive_failures"]),
            "score": float(row["score"]),
            "schema_hash": row["schema_hash"],
            "provenance": provenance,
        }


def _row_headers(row: Any) -> tuple[str, ...]:
    try:
        values = json.loads(row["headers_json"])
    except (TypeError, json.JSONDecodeError):
        return ()
    if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
        return ()
    return tuple(values)


def _normalise_allowlist(public_layouts: object) -> frozenset[tuple[str, str, tuple[str, ...]]]:
    if public_layouts is None:
        return frozenset()
    entries: set[tuple[str, str, tuple[str, ...]]] = set()

    def add(url: object, field: object, headers: object) -> None:
        try:
            entry = LayoutStore._clean_key(url, field, headers)
            if _share_safe_url(url) and not any(_EMAIL.search(label) for label in entry[2]):
                entries.add(entry)
        except (TypeError, ValueError) as exc:
            raise ValueError("invalid public layout approval") from exc

    def add_item(item: object, inherited_url: str | None = None) -> None:
        if isinstance(item, Mapping):
            missing = {"url", "field", "headers"} - set(item)
            if inherited_url is not None and "url" not in item:
                if {"field", "headers"} - set(item):
                    raise ValueError("public layout entries need field and headers")
                add(inherited_url, item["field"], item["headers"])
                return
            if missing:
                raise ValueError("public layout entries need url, field, and headers")
            if inherited_url is not None and item["url"] != inherited_url:
                raise ValueError("nested public layout URL does not match its mapping key")
            add(item["url"], item["field"], item["headers"])
            return
        if isinstance(item, (tuple, list)):
            if len(item) == 3:
                if inherited_url is not None and item[0] != inherited_url:
                    raise ValueError("nested public layout URL does not match its mapping key")
                add(item[0], item[1], item[2])
                return
            if len(item) == 2 and inherited_url is not None:
                add(inherited_url, item[0], item[1])
                return
        raise ValueError("public layout entries must be mappings or (url, field, headers) tuples")

    if isinstance(public_layouts, Mapping):
        for key, value in public_layouts.items():
            if isinstance(key, (tuple, list)) and len(key) == 2:
                add(key[0], key[1], value)
                continue
            if not isinstance(key, str):
                raise ValueError("public layout mapping keys must be URLs or (url, field) tuples")
            if isinstance(value, Mapping):
                if "field" in value and "headers" in value:
                    add(key, value["field"], value["headers"])
                    continue
                for field, headers in value.items():
                    if isinstance(headers, Mapping) and "headers" in headers:
                        add(key, field, headers["headers"])
                    else:
                        add(key, field, headers)
                continue
            if isinstance(value, (tuple, list)) and all(isinstance(label, str) for label in value):
                for field in _validate_headers(value)[1:]:
                    add(key, field, value)
                continue
            if isinstance(value, Iterable) and not isinstance(value, (str, bytes)):
                for item in value:
                    add_item(item, key)
                continue
            raise ValueError("public layout mapping values must name field and headers")
        return frozenset(entries)
    if isinstance(public_layouts, (str, bytes)) or not isinstance(public_layouts, Iterable):
        raise ValueError("public_layouts must be an iterable of exact layout approvals")
    for item in public_layouts:
        add_item(item)
    return frozenset(entries)


__all__ = [
    "LAYOUT_TTL_SECONDS",
    "MAX_CONSECUTIVE_FAILURES",
    "LayoutStore",
    "LookupMethod",
    "headers_schema_hash",
]
