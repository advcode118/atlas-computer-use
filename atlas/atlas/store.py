"""Versioned map registry (SQLite or Postgres). Option A from PLAN §6: immutable whole-site versions + an active pointer.

status: candidate (written, not serving) → active (serving) → retired (superseded) | rolled_back (pointer moved
away from it by a rollback). Each version stores its uncertainty notes and a per-template diff vs its parent.
The pending LOOK discovery candidate can be updated until it leaves candidate status.
Lookup: FTS5 over generated actions + a URL→template regex table, both rebuilt on activation.

Backends (21 Nov): ATLAS_DB_URL=postgresql://... puts the library in a shared Postgres (psycopg, optional dependency);
unset = the SQLite file at ATLAS_DB, as before. A file named explicitly (ATLAS_DB, or `store.DB = copy` in code, as the
benches and tests do) always means that file, so a bench working on a copy never writes the shared database; only
log_run() goes to ATLAS_DB_URL whenever it is set. Callers' SQL is SQLite style ('?'); the Postgres connection
translates the placeholders. Scripts are stored with their source (code column) so another machine can run them."""
from __future__ import annotations

import functools
import hashlib
import json
import os
import random
import re
import sqlite3
import sys
import threading
import time
from contextlib import contextmanager
from urllib.parse import urlsplit, urlunsplit
from pathlib import Path

_CODE_DB = Path(__file__).resolve().parent.parent / "data" / "atlas.db"
DB = Path(os.environ.get("ATLAS_DB", _CODE_DB))
DB_URL = os.environ.get("ATLAS_DB_URL") or None
SCRIPT_CACHE = Path(os.environ.get("ATLAS_SCRIPT_CACHE", Path.home() / ".cache" / "atlas" / "scripts"))
EXPORT = Path(os.environ.get("ATLAS_EXPORT", Path(__file__).resolve().parent.parent / "maps"))
EXPORT_PRIVATE = Path(os.environ.get("ATLAS_EXPORT_PRIVATE", Path(__file__).resolve().parent.parent / "maps_private"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS versions(
  site TEXT, version INTEGER, parent INTEGER, status TEXT, created_at TEXT, sha TEXT,
  map_json TEXT, notes_json TEXT, diff_json TEXT, cost_usd REAL, PRIMARY KEY(site, version));
CREATE TABLE IF NOT EXISTS active(site TEXT PRIMARY KEY, version INTEGER, changed_at TEXT, reason TEXT);
CREATE TABLE IF NOT EXISTS events(ts TEXT, site TEXT, version INTEGER, event TEXT, detail TEXT);
CREATE VIRTUAL TABLE IF NOT EXISTS action_fts USING fts5(site UNINDEXED, version UNINDEXED, action UNINDEXED, doc);
CREATE VIRTUAL TABLE IF NOT EXISTS page_fts USING fts5(site UNINDEXED, url UNINDEXED, visited UNINDEXED, label UNINDEXED, doc);
CREATE TABLE IF NOT EXISTS scripts(site TEXT, task_key TEXT, path TEXT, map_version INTEGER, verified_at TEXT,
  task_text TEXT, PRIMARY KEY(site, task_key));
-- Reuse by task SHAPE: one verified script per (map key = site#login state, page template, question kind), with
-- named slots for the details. A task is matched to a shape and its slots filled; the script runs with those values.
CREATE TABLE IF NOT EXISTS shapes(site TEXT, shape_key TEXT, shape TEXT, template TEXT, slots_json TEXT, path TEXT,
  map_version INTEGER, answer_sig_json TEXT, example_task TEXT, verified_at TEXT, uses INTEGER DEFAULT 0,
  fails INTEGER DEFAULT 0, step_contract_json TEXT, PRIMARY KEY(site, shape_key));
-- Tasks already answered by a shape (exact text -> shape + slot values): an exact repeat needs no model call.
-- HTTP replays compiled from a verified browser run of an indexed task (atlas/compiled.py).
CREATE TABLE IF NOT EXISTS compiled(site TEXT, task_key TEXT, entry_json TEXT, map_version INTEGER, made_at TEXT,
  uses INTEGER DEFAULT 0, canary_ok INTEGER DEFAULT 0, canary_fail INTEGER DEFAULT 0, disabled INTEGER DEFAULT 0,
  code_sha TEXT, shape_key TEXT, params_json TEXT, binding_sha TEXT, contract_key TEXT NOT NULL DEFAULT '',
  start_url_key TEXT NOT NULL DEFAULT '', PRIMARY KEY(site, task_key, contract_key, start_url_key));
-- Shape-level HTTP replay bindings: the canonical zero-call identity is independent of one exact task wording.
CREATE TABLE IF NOT EXISTS compiled_bindings(site TEXT, shape_key TEXT, params_json TEXT, contract_key TEXT NOT NULL DEFAULT '',
  entry_json TEXT, map_version INTEGER, made_at TEXT, uses INTEGER DEFAULT 0, canary_ok INTEGER DEFAULT 0,
  canary_fail INTEGER DEFAULT 0, disabled INTEGER DEFAULT 0, code_sha TEXT, answer_sig_json TEXT, binding_sha TEXT,
  task_key TEXT, PRIMARY KEY(site, shape_key, params_json, contract_key));
-- Planner-facing create_action interfaces (aliases and constants), keyed independently of process lifetime.
CREATE TABLE IF NOT EXISTS action_interfaces(site TEXT, shape_key TEXT, contract_key TEXT NOT NULL DEFAULT '', interface_json TEXT,
  updated_at TEXT, PRIMARY KEY(site, shape_key, contract_key));
CREATE TABLE IF NOT EXISTS task_index(site TEXT, task_key TEXT, shape_key TEXT, params_json TEXT, map_version INTEGER,
  answer_sig_json TEXT, verified_at TEXT, code_sha TEXT, task_text TEXT, contract_key TEXT NOT NULL DEFAULT '',
  start_url_key TEXT NOT NULL DEFAULT '', PRIMARY KEY(site, task_key, contract_key, start_url_key));
CREATE TABLE IF NOT EXISTS verified_param_bindings(site TEXT, shape_key TEXT, params_json TEXT,
  contract_key TEXT NOT NULL DEFAULT '', answer_sig_json TEXT, final_template TEXT, map_version INTEGER,
  record_identity_json TEXT, verifier_tightened INTEGER DEFAULT 0, verified_at TEXT, code_sha256 TEXT,
  PRIMARY KEY(site, shape_key, params_json, contract_key));
-- Bench / eval result rows (one JSON row per task result), so runs can land in the shared DB, not only in JSONL.
CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY AUTOINCREMENT, tag TEXT, ts TEXT, task_id TEXT, row_json TEXT);
CREATE INDEX IF NOT EXISTS runs_tag ON runs(tag);
-- Rows withheld during a schema rebuild because two legacy rows normalize to one key but disagree.
CREATE TABLE IF NOT EXISTS migration_quarantine(table_name TEXT, migrated_at TEXT, reason TEXT, row_json TEXT);
"""

# Postgres: the same tables and column order. The FTS5 tables become plain tables with a generated tsvector over doc
# (punctuation folded to spaces, 'simple' config: no stemming, like FTS5's default unicode61 tokenizer) for the GIN
# candidate filter, a token count for bm25's average length, and an id for FTS5's tie order (insertion).
_WORDS = "regexp_replace(lower(doc), '[^[:alnum:]]+', ' ', 'g')"
_FTS_EXTRA = (f"tsv tsvector GENERATED ALWAYS AS (to_tsvector('simple', {_WORDS})) STORED, "
              f"ntok INTEGER GENERATED ALWAYS AS (coalesce(array_length(regexp_split_to_array(btrim({_WORDS}), ' '), 1), 0)) STORED, "
              "id BIGINT GENERATED ALWAYS AS IDENTITY")
PG_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS versions(
  site TEXT, version INTEGER, parent INTEGER, status TEXT, created_at TEXT, sha TEXT,
  map_json TEXT, notes_json TEXT, diff_json TEXT, cost_usd DOUBLE PRECISION, PRIMARY KEY(site, version));
CREATE TABLE IF NOT EXISTS active(site TEXT PRIMARY KEY, version INTEGER, changed_at TEXT, reason TEXT);
CREATE TABLE IF NOT EXISTS events(ts TEXT, site TEXT, version INTEGER, event TEXT, detail TEXT);
CREATE INDEX IF NOT EXISTS events_site ON events(site, ts);
CREATE TABLE IF NOT EXISTS action_fts(site TEXT, version INTEGER, action TEXT, doc TEXT, {_FTS_EXTRA});
CREATE INDEX IF NOT EXISTS action_fts_site ON action_fts(site);
CREATE INDEX IF NOT EXISTS action_fts_tsv ON action_fts USING GIN(tsv);
CREATE TABLE IF NOT EXISTS page_fts(site TEXT, url TEXT, visited INTEGER, label TEXT, doc TEXT, {_FTS_EXTRA});
CREATE INDEX IF NOT EXISTS page_fts_site ON page_fts(site);
CREATE INDEX IF NOT EXISTS page_fts_tsv ON page_fts USING GIN(tsv);
CREATE TABLE IF NOT EXISTS scripts(site TEXT, task_key TEXT, path TEXT, map_version INTEGER, verified_at TEXT,
  code TEXT, task_text TEXT, PRIMARY KEY(site, task_key));
CREATE TABLE IF NOT EXISTS shapes(site TEXT, shape_key TEXT, shape TEXT, template TEXT, slots_json TEXT, path TEXT,
  map_version INTEGER, answer_sig_json TEXT, example_task TEXT, verified_at TEXT, uses INTEGER DEFAULT 0,
  fails INTEGER DEFAULT 0, fixed_json TEXT, code TEXT, fingerprint_json TEXT, step_contract_json TEXT, PRIMARY KEY(site, shape_key));
CREATE TABLE IF NOT EXISTS compiled(site TEXT, task_key TEXT, entry_json TEXT, map_version INTEGER, made_at TEXT,
  uses INTEGER DEFAULT 0, canary_ok INTEGER DEFAULT 0, canary_fail INTEGER DEFAULT 0, disabled INTEGER DEFAULT 0,
  code_sha TEXT, shape_key TEXT, params_json TEXT, binding_sha TEXT, contract_key TEXT NOT NULL DEFAULT '',
  start_url_key TEXT NOT NULL DEFAULT '', PRIMARY KEY(site, task_key, contract_key, start_url_key));
CREATE TABLE IF NOT EXISTS compiled_bindings(site TEXT, shape_key TEXT, params_json TEXT, contract_key TEXT NOT NULL DEFAULT '',
  entry_json TEXT, map_version INTEGER, made_at TEXT, uses INTEGER DEFAULT 0, canary_ok INTEGER DEFAULT 0,
  canary_fail INTEGER DEFAULT 0, disabled INTEGER DEFAULT 0, code_sha TEXT, answer_sig_json TEXT, binding_sha TEXT,
  task_key TEXT, PRIMARY KEY(site, shape_key, params_json, contract_key));
CREATE TABLE IF NOT EXISTS action_interfaces(site TEXT, shape_key TEXT, contract_key TEXT NOT NULL DEFAULT '', interface_json TEXT,
  updated_at TEXT, PRIMARY KEY(site, shape_key, contract_key));
CREATE TABLE IF NOT EXISTS task_index(site TEXT, task_key TEXT, shape_key TEXT, params_json TEXT, map_version INTEGER,
  answer_sig_json TEXT, verified_at TEXT, code_sha TEXT, task_text TEXT, contract_key TEXT NOT NULL DEFAULT '',
  start_url_key TEXT NOT NULL DEFAULT '', PRIMARY KEY(site, task_key, contract_key, start_url_key));
CREATE TABLE IF NOT EXISTS verified_param_bindings(site TEXT, shape_key TEXT, params_json TEXT,
  contract_key TEXT NOT NULL DEFAULT '', answer_sig_json TEXT, final_template TEXT, map_version INTEGER,
  record_identity_json TEXT, verifier_tightened INTEGER DEFAULT 0, verified_at TEXT, code_sha256 TEXT,
  PRIMARY KEY(site, shape_key, params_json, contract_key));
CREATE TABLE IF NOT EXISTS runs(id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY, tag TEXT, ts TEXT, task_id TEXT,
  row_json JSONB);
CREATE INDEX IF NOT EXISTS runs_tag ON runs(tag);
"""
# Primary keys and columns of the tables (upserts reset unlisted columns to their defaults, like INSERT OR REPLACE).
KEYS = {"versions": ("site", "version"), "active": ("site",), "scripts": ("site", "task_key"),
        "shapes": ("site", "shape_key"), "compiled": ("site", "task_key", "contract_key", "start_url_key"),
        "compiled_bindings": ("site", "shape_key", "params_json", "contract_key"),
        "action_interfaces": ("site", "shape_key", "contract_key"),
        "task_index": ("site", "task_key", "contract_key", "start_url_key"),
        "verified_param_bindings": ("site", "shape_key", "params_json", "contract_key")}
COLS = {t: tuple(v.split()) for t, v in {
    "versions": "site version parent status created_at sha map_json notes_json diff_json cost_usd",
    "active": "site version changed_at reason", "events": "ts site version event detail",
    "action_fts": "site version action doc", "page_fts": "site url visited label doc",
    "scripts": "site task_key path map_version verified_at code task_text",
    "shapes": "site shape_key shape template slots_json path map_version answer_sig_json example_task verified_at "
              "uses fails fixed_json code fingerprint_json step_contract_json",
    "compiled": "site task_key entry_json map_version made_at uses canary_ok canary_fail disabled code_sha "
              "shape_key params_json binding_sha contract_key start_url_key",
    "compiled_bindings": "site shape_key params_json contract_key entry_json map_version made_at uses canary_ok "
              "canary_fail disabled code_sha answer_sig_json binding_sha task_key",
    "action_interfaces": "site shape_key contract_key interface_json updated_at",
    "task_index": "site task_key shape_key params_json map_version answer_sig_json verified_at code_sha task_text contract_key start_url_key",
    "verified_param_bindings": "site shape_key params_json contract_key answer_sig_json final_template map_version record_identity_json verifier_tightened verified_at code_sha256",
    "runs": "tag ts task_id row_json"}.items()}

_UNSET = object()


class PG:
    """A psycopg connection that takes the store's SQLite-style SQL ('?' placeholders). Autocommit, so reads never
    leave a transaction open on the shared server; writes that must be atomic run inside tx()."""

    def __init__(self, url: str):
        import psycopg  # optional dependency: pip install "psycopg[binary]"
        self.raw = psycopg.connect(url, autocommit=True)

    @staticmethod
    def sql(q: str) -> str:
        return q.replace("%", "%%").replace("?", "%s")

    def execute(self, q: str, params=()):
        return self.raw.execute(self.sql(q), params) if params else self.raw.execute(q)

    def executemany(self, q: str, rows):
        with self.raw.cursor() as cur:
            cur.executemany(self.sql(q), list(rows))

    def commit(self):  # autocommit, or committed when the tx() block ends
        pass

    def rollback(self):
        pass

    def close(self):
        self.raw.close()


_local = threading.local()
_pg_ready: set[str] = set()
_pg_lock = threading.Lock()


def use_pg() -> bool:
    """Postgres when ATLAS_DB_URL is set, unless a file was named (ATLAS_DB, or store.DB re-pointed in code)."""
    return bool(DB_URL) and DB == _CODE_DB


def _pg_column_state(c: PG, table: str, column: str):
    """(not-null, default expression) for one column in the current schema, or None when absent."""
    return c.execute(
        "SELECT a.attnotnull, pg_get_expr(d.adbin, d.adrelid) "
        "FROM pg_attribute a "
        "JOIN pg_class r ON r.oid=a.attrelid "
        "JOIN pg_namespace n ON n.oid=r.relnamespace "
        "LEFT JOIN pg_attrdef d ON d.adrelid=a.attrelid AND d.adnum=a.attnum "
        "WHERE r.relname=? AND n.nspname=current_schema() AND a.attname=? "
        "AND a.attnum>0 AND NOT a.attisdropped",
        (table, column)).fetchone()


def _pg_add_column_if_missing(c: PG, table: str, definition: str) -> None:
    """Add one migration column only when pg_attribute says it is absent (ALTER TABLE takes a table lock)."""
    column = definition.split()[0]
    if _pg_column_state(c, table, column) is None:
        c.execute(f"ALTER TABLE {table} ADD COLUMN {definition}")


def _pg_pk_constraint(c: PG, table: str) -> tuple[str | None, list[str]]:
    """(constraint name, ordered columns) of the table's primary key, without touching the table."""
    row = c.execute(
        "SELECT con.conname, array_agg(a.attname ORDER BY k.ord) "
        "FROM pg_constraint con "
        "JOIN pg_class r ON r.oid=con.conrelid "
        "JOIN pg_namespace n ON n.oid=r.relnamespace "
        "JOIN unnest(con.conkey) WITH ORDINALITY AS k(attnum, ord) ON TRUE "
        "JOIN pg_attribute a ON a.attrelid=r.oid AND a.attnum=k.attnum "
        "WHERE con.contype='p' AND r.relname=? AND n.nspname=current_schema() "
        "GROUP BY con.conname",
        (table,)).fetchone()
    return (row[0], list(row[1] or [])) if row else (None, [])


def _pg_ident(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def _pg_default_is_empty_text(default) -> bool:
    return str(default or "").replace(" ", "") in ("''", "''::text")


_TEXT_KEY_COLUMNS = ("contract_key", "start_url_key")


def _pg_migrate_contract_pk(c: PG, table: str, pk_cols: list[str]) -> None:
    """Normalize empty-string key columns and widen the PK only when the catalogs say it is needed."""
    for column in _TEXT_KEY_COLUMNS:
        if column not in pk_cols:
            continue
        if _pg_column_state(c, table, column) is None:
            c.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
        state = _pg_column_state(c, table, column)
        if state is None:
            raise RuntimeError(f"atlas schema migration could not add {table}.{column}")
        not_null, default = bool(state[0]), state[1]
        if not not_null:
            c.execute(f"UPDATE {table} SET {column}='' WHERE {column} IS NULL")
        if not _pg_default_is_empty_text(default):
            c.execute(f"ALTER TABLE {table} ALTER COLUMN {column} SET DEFAULT ''")
        if not not_null:
            c.execute(f"ALTER TABLE {table} ALTER COLUMN {column} SET NOT NULL")
    conname, cols = _pg_pk_constraint(c, table)
    if cols != list(pk_cols):
        if conname:
            c.execute(f"ALTER TABLE {table} DROP CONSTRAINT {_pg_ident(conname)}")
        c.execute(f"ALTER TABLE {table} ADD PRIMARY KEY({','.join(pk_cols)})")


def _pg(url: str) -> PG:
    """One connection per thread per URL, reopened if the server dropped it; schema made once per process."""
    pool = _local.__dict__.setdefault("pg", {})
    c = pool.get(url)
    if c is None or c.raw.closed or c.raw.broken:
        c = pool[url] = PG(url)
        with _pg_lock:
            if url not in _pg_ready:
                with c.raw.transaction():
                    c.execute("SELECT pg_advisory_xact_lock(hashtext('atlas_schema'))")  # concurrent first runs
                    for q in PG_SCHEMA.split(";"):
                        if q.strip():
                            c.execute(q)
                    for table, definition in (
                            ("task_index", "code_sha TEXT"), ("compiled", "code_sha TEXT"),
                            ("compiled", "shape_key TEXT"), ("compiled", "params_json TEXT"),
                            ("compiled", "binding_sha TEXT"), ("task_index", "task_text TEXT"),
                            ("scripts", "task_text TEXT"), ("shapes", "step_contract_json TEXT"),
                            ("verified_param_bindings", "code_sha256 TEXT"),
                            ("task_index", "start_url_key TEXT NOT NULL DEFAULT ''"),
                            ("compiled", "start_url_key TEXT NOT NULL DEFAULT ''")):
                        _pg_add_column_if_missing(c, table, definition)
                    for table, pk_cols in (
                            ("task_index", ["site", "task_key", "contract_key", "start_url_key"]),
                            ("compiled", ["site", "task_key", "contract_key", "start_url_key"]),
                            ("compiled_bindings", ["site", "shape_key", "params_json", "contract_key"]),
                            ("action_interfaces", ["site", "shape_key", "contract_key"])):
                        _pg_migrate_contract_pk(c, table, pk_cols)
                _pg_ready.add(url)
    return c


def _create_table_sql(table: str) -> str:
    """The CREATE statement for one current-schema table, without IF NOT EXISTS (used inside a rebuild)."""
    marker = f"CREATE TABLE IF NOT EXISTS {table}("
    start = SCHEMA.index(marker) + len(marker)
    end = SCHEMA.index(");", start)
    return f"CREATE TABLE {table}({SCHEMA[start:end]})"


def _sqlite_pk_cols(c: sqlite3.Connection, table: str) -> list[str]:
    rows = c.execute(f"PRAGMA table_info({table})").fetchall()
    return [r[1] for r in sorted((r for r in rows if r[5]), key=lambda r: r[5])]


_CONTRACT_PKS = {
    "task_index": ["site", "task_key", "contract_key", "start_url_key"],
    "compiled": ["site", "task_key", "contract_key", "start_url_key"],
    "compiled_bindings": ["site", "shape_key", "params_json", "contract_key"],
    "action_interfaces": ["site", "shape_key", "contract_key"],
}


def _sqlite_contract_schema_ok(rows: list[tuple], pk_cols: list[str]) -> bool:
    """SQLite permits NULLs in a composite PRIMARY KEY unless the column itself is NOT NULL."""
    by_name = {r[1]: r for r in rows}
    key_cols = [col for col in _TEXT_KEY_COLUMNS if col in pk_cols]
    pk = [r[1] for r in sorted((r for r in rows if r[5]), key=lambda r: r[5])]
    return bool(pk == pk_cols and all((col in by_name and by_name[col][3] and by_name[col][4] == "''")
                                      for col in key_cols))


def _sqlite_row_identity(row: tuple) -> tuple:
    """Type-aware row identity: SQL values that merely compare equal in Python do not collapse."""
    out = []
    for v in row:
        if isinstance(v, bytes):
            out.append(("bytes", v.hex()))
        else:
            out.append((type(v).__name__, repr(v)))
    return tuple(out)


def _sqlite_row_json(cols: list[str], row: tuple) -> str:
    """Best-effort forensic JSON for one quarantined row, with blobs explicit rather than lossy."""
    def value(v):
        if isinstance(v, bytes):
            return {"type": "blob", "hex": v.hex()}
        if v is None or isinstance(v, (str, int, float, bool)):
            return v
        return {"type": type(v).__name__, "repr": repr(v)}
    return json.dumps({k: value(v) for k, v in zip(cols, row)}, sort_keys=True, ensure_ascii=False)


def _sqlite_normalized_pk(row: tuple, old_cols: list[str], pk_cols: list[str]) -> tuple:
    key = []
    for col in pk_cols:
        v = row[old_cols.index(col)] if col in old_cols else None
        key.append("" if col in _TEXT_KEY_COLUMNS and v is None else v)
    return tuple(key)


def _sqlite_contract_normalized_row(row: tuple, old_cols: list[str]) -> tuple:
    """The row payload after the migration's COALESCE(text-key, '') normalization."""
    key_indexes = {old_cols.index(col) for col in _TEXT_KEY_COLUMNS if col in old_cols}
    if not key_indexes:
        return row
    return tuple("" if i in key_indexes and v is None else v for i, v in enumerate(row))


def _sqlite_copy_rows_deduped(c: sqlite3.Connection, table: str, tmp: str,
                              old_cols: list[str], new_cols: list[str], pk_cols: list[str]) -> None:
    """Copy a rebuilt table, never letting a legacy NULL-key uniqueness hole become an IntegrityError.

    Rows are grouped by their normalized new primary key (notably COALESCE(contract_key, '')).
    Exactly identical rows in one group deduplicate to one survivor. If rows in a group disagree,
    none is promoted to canonical: every disagreeing row is quarantined in the same transaction,
    so migration never silently chooses one binding over another.
    """
    rows = c.execute(f"SELECT {','.join(old_cols)} FROM {tmp}").fetchall()
    groups = {}
    for row in rows:
        groups.setdefault(_sqlite_normalized_pk(row, old_cols, pk_cols), []).append(row)

    survivors, quarantined = [], []
    for group in groups.values():
        if len({_sqlite_row_identity(_sqlite_contract_normalized_row(row, old_cols)) for row in group}) == 1:
            survivors.append(group[0])
        else:
            quarantined.extend(group)

    if quarantined:
        migrated_at = now()
        reason = "conflicting duplicate rows for normalized primary key"
        c.executemany("INSERT INTO migration_quarantine VALUES(?,?,?,?)",
                      [(table, migrated_at, reason, _sqlite_row_json(old_cols, row)) for row in quarantined])

    common = [x for x in new_cols if x in old_cols]
    if not common or not survivors:
        return
    cols = ",".join(common)
    marks = ",".join("?" * len(common))
    values = []
    for row in survivors:
        values.append(tuple("" if x in _TEXT_KEY_COLUMNS and row[old_cols.index(x)] is None else row[old_cols.index(x)]
                            for x in common))
    c.executemany(f"INSERT INTO {table}({cols}) VALUES ({marks})", values)


def _migrate_contract_pk(c: sqlite3.Connection, table: str,
                         pk_cols: list[str] | None = None) -> None:
    """Rebuild one pre-contract SQLite table so its composite contract primary key is real.

    SQLite cannot alter a primary key or a column's NOT NULL constraint in place. The rename/copy/drop
    runs as one transaction, so an interrupted migration rolls back to the old table and the next
    connection simply tries again. Rows from before contract_key existed are default-contract rows,
    hence the COALESCE to ''. Even a table whose key order already matches is rebuilt when the column
    is still nullable or lacks the empty-string default; otherwise NULL would keep bypassing uniqueness.
    """
    pk_cols = list(pk_cols or _CONTRACT_PKS[table])
    rows = c.execute(f"PRAGMA table_info({table})").fetchall()
    old_cols = [r[1] for r in rows]
    if not old_cols:
        return
    if _sqlite_contract_schema_ok(rows, pk_cols):
        for column in _TEXT_KEY_COLUMNS:
            if column in pk_cols and column in old_cols:
                c.execute(f"UPDATE {table} SET {column}='' WHERE {column} IS NULL")
        c.commit()
        return
    tmp = f"{table}_contract_pk_old"
    try:
        c.execute("BEGIN IMMEDIATE")
        c.execute(f"ALTER TABLE {table} RENAME TO {tmp}")
        c.execute(_create_table_sql(table))
        new_cols = [r[1] for r in c.execute(f"PRAGMA table_info({table})").fetchall()]
        _sqlite_copy_rows_deduped(c, table, tmp, old_cols, new_cols, pk_cols)
        c.execute(f"DROP TABLE {tmp}")
        for column in _TEXT_KEY_COLUMNS:
            if column in pk_cols:
                c.execute(f"UPDATE {table} SET {column}='' WHERE {column} IS NULL")
        c.commit()
    except BaseException:
        c.rollback()
        raise


def _add_sqlite_column(c: sqlite3.Connection, table: str, definition: str) -> None:
    """Add a missing column. Only a duplicate-column race is benign; lock and other errors abort."""
    column = definition.split()[0]
    cols = {r[1] for r in c.execute(f"PRAGMA table_info({table})")}
    if column in cols:
        return
    try:
        c.execute(f"ALTER TABLE {table} ADD COLUMN {definition}")
    except sqlite3.OperationalError as e:
        now_cols = {r[1] for r in c.execute(f"PRAGMA table_info({table})")}
        if "duplicate column name" not in str(e).lower() or column not in now_cols:
            raise


def _migrate_sqlite(c: sqlite3.Connection) -> None:
    c.execute("PRAGMA journal_mode=WAL")
    c.executescript(SCHEMA)
    # 20 Nov: slots fixed to one value (not reusable) are stored with the shape; 21 Nov: script source in the DB
    for table, definition in (
            ("shapes", "fixed_json TEXT"), ("shapes", "code TEXT"),
            ("scripts", "code TEXT"), ("shapes", "fingerprint_json TEXT"),
            ("task_index", "code_sha TEXT"), ("compiled", "code_sha TEXT"),
            ("compiled", "shape_key TEXT"), ("compiled", "params_json TEXT"),
            ("compiled", "binding_sha TEXT"),
            # 29 Nov: exact reuse keys on the original task text; legacy normalized-key rows have no task_text
            ("task_index", "task_text TEXT"), ("scripts", "task_text TEXT"),
            ("task_index", "contract_key TEXT NOT NULL DEFAULT ''"),
            ("compiled", "contract_key TEXT NOT NULL DEFAULT ''"),
            ("task_index", "start_url_key TEXT NOT NULL DEFAULT ''"),
            ("compiled", "start_url_key TEXT NOT NULL DEFAULT ''"),
            ("shapes", "step_contract_json TEXT"), ("verified_param_bindings", "code_sha256 TEXT")):
        _add_sqlite_column(c, table, definition)
    for table, pk_cols in _CONTRACT_PKS.items():
        _migrate_contract_pk(c, table, pk_cols)
    c.execute("PRAGMA user_version=4")


_SQLITE_SCHEMA_VERSION = 4
_sqlite_ready: dict[str, tuple] = {}
_sqlite_lock = threading.Lock()


def _sqlite_path_key(path: Path) -> str:
    try:
        resolved = path.resolve()
    except OSError:
        resolved = Path(os.path.abspath(path))
    return os.path.normcase(str(resolved))


def _sqlite_file_identity(path: Path) -> tuple | None:
    """Identity of the DB file itself, not its contents: ordinary writes must not re-run the schema,
    while delete/recreate or replacement at the same path must. st_ino is reliable on supported Unix and
    Windows filesystems; the size/time fallback is only for filesystems that report no inode."""
    try:
        st = path.stat()
    except OSError:
        return None
    if st.st_ino:
        return ("ino", st.st_dev, st.st_ino)
    return ("stat", st.st_dev, st.st_ino, st.st_ctime_ns, st.st_mtime_ns, st.st_size)


def _sqlite_schema_state(c: sqlite3.Connection) -> tuple:
    """Cheap per-connection validation: not the schema migration itself, just its durable cookie and journal mode."""
    version = c.execute("PRAGMA user_version").fetchone()[0]
    journal = str(c.execute("PRAGMA journal_mode").fetchone()[0]).lower()
    return int(version or 0), journal


def _sqlite(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(path)
    c.execute("PRAGMA busy_timeout=10000")  # per-connection; journal_mode and schema are per-file
    c.execute("PRAGMA synchronous=NORMAL")  # crash-safe under WAL and avoids ~100ms NTFS fsync stalls per commit
    key = _sqlite_path_key(path)
    with _sqlite_lock:
        ident = _sqlite_file_identity(path)
        state = (ident, *_sqlite_schema_state(c))
        if _sqlite_ready.get(key) != state or state[1] != _SQLITE_SCHEMA_VERSION or state[2] != "wal":
            _migrate_sqlite(c)
            ident = _sqlite_file_identity(path)
            _sqlite_ready[key] = (ident, *_sqlite_schema_state(c))
    return c


def connect(target: str | Path):
    """A connection to a postgresql:// URL or to a SQLite file (migrate.py, tests)."""
    t = str(target)
    return _pg(t) if t.startswith(("postgresql://", "postgres://")) else _sqlite(Path(t))


_warned: set[str] = set()


def conn():
    if use_pg():
        return _pg(DB_URL)
    if DB_URL and str(DB) not in _warned:
        _warned.add(str(DB))
        print(f"atlas.store: ATLAS_DB_URL is set but a file was named, using {DB}", file=sys.stderr)
    return _sqlite(DB)


@contextmanager
def tx(c=None):
    """One atomic write: commit at the end (SQLite, as before) or one Postgres transaction."""
    c = c or conn()
    if isinstance(c, PG):
        with c.raw.transaction():
            yield c
        return
    try:
        yield c
        c.commit()
    except BaseException:
        c.rollback()
        raise


def _transient(e: BaseException, unique: bool) -> bool:
    if isinstance(e, sqlite3.OperationalError):
        return "locked" in str(e) or "busy" in str(e)
    if unique and (isinstance(e, sqlite3.IntegrityError) or type(e).__name__ == "UniqueViolation"):
        return True  # two writers took the same next version number
    return type(e).__module__.startswith("psycopg") and type(e).__name__ in (
        "OperationalError", "SerializationFailure", "DeadlockDetected", "LockNotAvailable")


def _retry(fn=None, *, unique=False):
    """Short retry of a whole write on a lock or a dropped connection (busy_timeout already waits 10 s per try)."""
    if fn is None:
        return functools.partial(_retry, unique=unique)

    @functools.wraps(fn)
    def w(*a, **k):
        for i in range(4):
            try:
                return fn(*a, **k)
            except Exception as e:
                if i == 3 or not _transient(e, unique):
                    raise
                time.sleep(0.2 * 2 ** i + random.random() * 0.2)
    return w


def upsert(c, table: str, row: dict) -> None:
    """INSERT OR REPLACE on both backends: columns not given go back to their defaults."""
    row = {k: ("" if k in _TEXT_KEY_COLUMNS and v is None else v) for k, v in row.items()}
    cols = list(row)
    marks = ",".join("?" * len(cols))
    if not isinstance(c, PG):
        c.execute(f"INSERT OR REPLACE INTO {table}({','.join(cols)}) VALUES ({marks})", tuple(row.values()))
        return
    keys = KEYS[table]
    sets = [f"{x}=EXCLUDED.{x}" for x in cols if x not in keys] + \
           [f"{x}=DEFAULT" for x in COLS[table] if x not in cols and x not in keys]
    c.execute(f"INSERT INTO {table}({','.join(cols)}) VALUES ({marks}) ON CONFLICT ({','.join(keys)}) DO "
              + (f"UPDATE SET {', '.join(sets)}" if sets else "NOTHING"), tuple(row.values()))


def _insert_new(c, table: str, row: dict) -> bool:
    """Insert only when the primary key is still free; never overwrite a concurrent first insert."""
    cols = list(row)
    marks = ",".join("?" * len(cols))
    if not isinstance(c, PG):
        cur = c.execute(f"INSERT INTO {table}({','.join(cols)}) VALUES ({marks}) ON CONFLICT DO NOTHING",
                        tuple(row.values()))
    else:
        keys = KEYS[table]
        cur = c.execute(f"INSERT INTO {table}({','.join(cols)}) VALUES ({marks}) "
                        f"ON CONFLICT ({','.join(keys)}) DO NOTHING", tuple(row.values()))
    return cur.rowcount == 1


def fts_search(table: str, cols: str, site: str, query: str, k: int) -> list[tuple]:
    """Ranked full-text rows (*cols, bm25), best first (lower = better). query is FTS5 syntax as lookup._query writes it
    ('"word"* OR "word"'). Postgres: a GIN tsquery finds the site's candidate rows, then FTS5's own bm25 (whole-table
    statistics, k1 1.2, b 0.75) ranks them, so both backends put the same actions and pages in the prompt."""
    c = conn()
    if not isinstance(c, PG):
        return c.execute(f"SELECT {cols}, bm25({table}) FROM {table} WHERE site=? AND {table} MATCH ? "
                         f"ORDER BY bm25({table}) LIMIT ?", (site, query, k)).fetchall()
    terms = re.findall(r'"([a-z0-9]+)"(\*?)', query)
    if not terms:
        return []
    tq = [w + (":*" if star else "") for w, star in terms]
    st = c.execute("SELECT COUNT(*), AVG(ntok), " + ", ".join(
        "COUNT(*) FILTER (WHERE tsv @@ to_tsquery('simple', ?))" for _ in tq) + f" FROM {table}", tq).fetchone()
    n, avgdl, hits = st[0], float(st[1] or 1), st[2:]
    rows = c.execute(f"SELECT {cols}, doc FROM {table} WHERE site=? AND tsv @@ to_tsquery('simple', ?) ORDER BY id",
                     (site, " | ".join(tq))).fetchall()
    scored = [(*r[:-1], _bm25(r[-1], terms, hits, n, avgdl)) for r in rows]
    return sorted(scored, key=lambda r: r[-1])[:k]


def _bm25(doc: str, terms, hits, n: int, avgdl: float, k1: float = 1.2, b: float = 0.75) -> float:
    """sqlite fts5_aux.c fts5Bm25Function: -sum idf * f*(k1+1) / (f + k1*(1 - b + b*|D|/avgdl)), idf floor 1e-6."""
    import math
    import unicodedata
    toks = re.findall(r"[^\W_]+", "".join(ch for ch in unicodedata.normalize("NFKD", doc.lower())
                                         if not unicodedata.combining(ch)))
    score = 0.0
    for (w, star), nh in zip(terms, hits):
        f = sum(t.startswith(w) for t in toks) if star else toks.count(w)
        idf = math.log((n - nh + 0.5) / (nh + 0.5))
        score += max(idf, 1e-6) * f * (k1 + 1) / (f + k1 * (1 - b + b * len(toks) / avgdl))
    return -score


def read_code(path: str | None) -> str | None:
    try:
        return Path(path).read_bytes().decode("utf-8") if path else None
    except (OSError, ValueError, UnicodeDecodeError):
        return None


_SCRIPT_CACHE_LOCK = threading.Lock()


def local_script(path: str | None, code: str | None) -> str | None:
    """The immutable content-addressed local copy of the verified source stored in the DB. Even when the
    stored path currently matches, callers execute the SCRIPT_CACHE file: a generated/ path is mutable, so
    returning it would leave a time-of-check/time-of-use gap. The cache filename is the source's sha256;
    a corrupted copy is atomically rewritten. Missing or empty DB source is ineligible: the mutable stored
    path is never returned as a fallback."""
    if not path or not code:
        return None
    want = code.encode("utf-8")
    f = SCRIPT_CACHE / hashlib.sha256(want).hexdigest()
    with _SCRIPT_CACHE_LOCK:
        try:
            fresh = f.exists() and f.read_bytes() == want
        except (OSError, ValueError):
            fresh = False
        if not fresh:
            f.parent.mkdir(parents=True, exist_ok=True)
            tmp = f.with_name(f"{f.name}.{os.getpid()}.{threading.get_ident()}.tmp")
            try:
                tmp.write_bytes(want)
                last_err: OSError | None = None
                for attempt in range(8):
                    try:
                        os.replace(tmp, f)
                        last_err = None
                        break
                    except PermissionError as exc:
                        # On Windows, another reader (or antivirus) holding the same immutable content-addressed
                        # file can cause WinError 5 on replace; if the target already matches `want`, reuse it.
                        try:
                            if f.exists() and f.read_bytes() == want:
                                last_err = None
                                break
                        except OSError:
                            pass
                        last_err = exc
                        time.sleep(0.02 * (attempt + 1))
                if last_err is not None:
                    raise last_err
            finally:
                try:
                    if tmp.exists():
                        tmp.unlink()
                except OSError:
                    pass
    return str(f)


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _event(c, site, v, event, detail=""):
    c.execute("INSERT INTO events VALUES(?,?,?,?,?)", (now(), site, v, event, detail))


@_retry
def log_event(site: str, version: int | None, event: str, detail: str = "") -> None:
    with tx() as c:
        _event(c, site, version, event, detail)


def template_diff(old: dict | None, new: dict) -> dict:
    """Per-template diff: added / removed / changed (selectors, fields, patterns)."""
    if not old:
        return {"added": [t["id"] for t in new["templates"]], "removed": [], "changed": {}}
    o = {t["id"]: t for t in old["templates"]}
    n = {t["id"]: t for t in new["templates"]}
    changed = {}
    for tid in set(o) & set(n):
        a, b = o[tid], n[tid]
        d = {}
        if a["patterns"] != b["patterns"]:
            d["patterns"] = [a["patterns"], b["patterns"]]
        for kind, key in (("fields", "selector"), ("lists", "item_selector"), ("kv", "selector")):
            fa = {x["name"]: x[key] for x in a.get(kind, [])}
            fb = {x["name"]: x[key] for x in b.get(kind, [])}
            for nm in set(fa) | set(fb):
                if fa.get(nm) != fb.get(nm):
                    d.setdefault(kind, {})[nm] = [fa.get(nm), fb.get(nm)]
        if d:
            changed[tid] = d
    return {"added": sorted(set(n) - set(o)), "removed": sorted(set(o) - set(n)), "changed": changed}


def export_dir(site: str) -> Path:
    base = EXPORT_PRIVATE if "#" in site else EXPORT  # signed-in maps hold personal data: never in maps/
    from . import sites
    return base.joinpath(sites.safe_site_filename(site))


@_retry(unique=True)
def save(site: str, m: dict, parent: int | None, notes: list[str], cost: float, status="candidate") -> int:
    with tx() as c:
        v = (c.execute("SELECT MAX(version) FROM versions WHERE site=?", (site,)).fetchone()[0] or 0) + 1
        m = {**m, "version": v, "parent": parent}
        body = json.dumps(m, sort_keys=True)
        old = get(site, parent) if parent else None
        diff = template_diff(old, m)
        c.execute("INSERT INTO versions VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (site, v, parent, status, now(), hashlib.sha256(body.encode()).hexdigest()[:12], body,
                   json.dumps(notes), json.dumps(diff), cost))
        _event(c, site, v, "saved", status)
    out = export_dir(site)
    out.mkdir(parents=True, exist_ok=True)
    (out / f"v{v}.json").write_text(json.dumps(m, indent=1), encoding="utf-8")
    return v


@_retry(unique=True)
def save_look_candidate(site, prepare) -> int:
    """Merge discoveries into the site's single pending LOOK candidate without changing the active map."""
    with tx() as c:
        if isinstance(c, PG):
            c.execute("SELECT pg_advisory_xact_lock(hashtext(?))", (f"atlas_look:{site}",))
            lock = " FOR UPDATE"
        else:
            c.execute("BEGIN IMMEDIATE")
            lock = ""
        pending = None
        active = c.execute("SELECT version FROM active WHERE site=?", (site,)).fetchone()
        parent = active[0] if active else None
        rows = c.execute("SELECT version, parent, map_json FROM versions WHERE site=? AND status='candidate' "
                         "ORDER BY version DESC" + lock, (site,)).fetchall()
        for v, source, body in rows:
            candidate = json.loads(body)
            if candidate.get("look_discoveries") and v != parent:
                pending, parent, current = v, source, candidate
                break
        base = c.execute("SELECT map_json FROM versions WHERE site=? AND version=?", (site, parent)).fetchone()
        previous = json.loads(base[0]) if base else None
        m, added = prepare(current if pending is not None else previous)
        if not added:
            return 0
        v = pending if pending is not None else (
            (c.execute("SELECT MAX(version) FROM versions WHERE site=?", (site,)).fetchone()[0] or 0) + 1)
        m = {**m, "version": v, "parent": parent}
        body = json.dumps(m, sort_keys=True)
        sha = hashlib.sha256(body.encode()).hexdigest()[:12]
        if pending is None:
            notes = ["LOOK discovered pages; review pending URL types before activation"]
            c.execute("INSERT INTO versions VALUES(?,?,?,?,?,?,?,?,?,?)",
                      (site, v, parent, "candidate", now(), sha, body, json.dumps(notes),
                       json.dumps(template_diff(previous, m)), 0.0))
        else:
            c.execute("UPDATE versions SET sha=?, map_json=? WHERE site=? AND version=? AND status='candidate'",
                      (sha, body, site, v))
        _event(c, site, v, "look_discoveries", str(added))
        out = export_dir(site)
        out.mkdir(parents=True, exist_ok=True)
        temp = out / f"v{v}.json.tmp"
        temp.write_text(json.dumps(m, indent=1), encoding="utf-8")
        temp.replace(out / f"v{v}.json")
        return added


def get(site: str, version: int | None = None) -> dict | None:
    c = conn()
    if version is None:
        r = c.execute("SELECT version FROM active WHERE site=?", (site,)).fetchone()
        if not r:
            return None
        version = r[0]
    r = c.execute("SELECT map_json FROM versions WHERE site=? AND version=?", (site, version)).fetchone()
    return json.loads(r[0]) if r else None


def active_version(site: str) -> int | None:
    r = conn().execute("SELECT version FROM active WHERE site=?", (site,)).fetchone()
    return r[0] if r else None


def pending_map(site: str) -> dict | None:
    r = conn().execute("SELECT map_json FROM versions WHERE site=? AND status='candidate' "
                       "ORDER BY version DESC LIMIT 1", (site,)).fetchone()
    return json.loads(r[0]) if r else None


@_retry
def activate(site: str, version: int, reason: str = "verified"):
    with tx() as c:
        if not isinstance(c, PG):
            c.execute("BEGIN IMMEDIATE")
        row = c.execute("SELECT version FROM active WHERE site=?", (site,)).fetchone()
        prev = row[0] if row else None
        if prev and prev != version:
            c.execute("UPDATE versions SET status='retired' WHERE site=? AND version=?", (site, prev))
        c.execute("UPDATE versions SET status='active' WHERE site=? AND version=?", (site, version))
        if prev != version:
            c.execute("DELETE FROM verified_param_bindings WHERE site=? AND (map_version IS NULL OR map_version != ?)", (site, version))
        upsert(c, "active", {"site": site, "version": version, "changed_at": now(), "reason": reason})
        _event(c, site, version, "activated", reason)
    reindex(site, version)


@_retry
def rollback(site: str, to_version: int, reason: str = "manual rollback"):
    with tx() as c:
        if not isinstance(c, PG):
            c.execute("BEGIN IMMEDIATE")
        row = c.execute("SELECT version FROM active WHERE site=?", (site,)).fetchone()
        prev = row[0] if row else None
        if prev:
            c.execute("UPDATE versions SET status='rolled_back' WHERE site=? AND version=?", (site, prev))
        c.execute("UPDATE versions SET status='active' WHERE site=? AND version=?", (site, to_version))
        if prev != to_version:
            c.execute("DELETE FROM verified_param_bindings WHERE site=? AND (map_version IS NULL OR map_version != ?)", (site, to_version))
        upsert(c, "active", {"site": site, "version": to_version, "changed_at": now(), "reason": reason})
        _event(c, site, to_version, "rollback", f"from v{prev}: {reason}")
    reindex(site, to_version)


def versions(site: str) -> list[dict]:
    rows = conn().execute("SELECT version, parent, status, created_at, sha, notes_json, diff_json, cost_usd FROM versions "
                          "WHERE site=? ORDER BY version", (site,)).fetchall()
    return [{"version": r[0], "parent": r[1], "status": r[2], "created_at": r[3], "sha": r[4],
             "n_notes": len(json.loads(r[5])), "diff": json.loads(r[6]), "cost_usd": r[7]} for r in rows]


def notes(site: str, version: int) -> list[str]:
    r = conn().execute("SELECT notes_json FROM versions WHERE site=? AND version=?", (site, version)).fetchone()
    return json.loads(r[0]) if r else []


@_retry
def reindex(site: str, version: int):
    from .actions import catalog
    from urllib.parse import unquote as _uq
    m = get(site, version)
    acts = [(site, version, a["name"], a["doc"]) for a in catalog(m)]
    pages = []
    for p in m.get("pages", []):
        words = " ".join(re.split(r"[/_.\-]+", _uq(p["url"].split("://", 1)[-1])))
        pages.append((site, p["url"], 1, p["h1"] or p["title"],
                      " ".join([p["title"], p["h1"], " ".join(p["headings"]), words])))
    for li in m.get("links", []):
        words = " ".join(re.split(r"[/_.\-]+", _uq(li["url"].split("://", 1)[-1])))
        pages.append((site, li["url"], 0, " / ".join(li["texts"]), " ".join(li["texts"]) + " " + words))
    with tx() as c:
        c.execute("DELETE FROM action_fts WHERE site=?", (site,))
        c.executemany("INSERT INTO action_fts(site, version, action, doc) VALUES(?,?,?,?)", acts)
        c.execute("DELETE FROM page_fts WHERE site=?", (site,))
        c.executemany("INSERT INTO page_fts(site, url, visited, label, doc) VALUES(?,?,?,?,?)", pages)


def _task_key(task_text: str) -> str:
    """The EXACT-reuse key: the original task text with only outer whitespace stripped.

    Case and inner whitespace are kept, so two requests that differ only there never share an exact replay;
    a near-duplicate wording goes through shape reuse (slot fill + verifier) instead. Rows written before this
    key changed hold a lowercased, space-collapsed key and no ``task_text``; exact lookups require
    ``task_text`` to equal the key, so such legacy rows are never an exact hit."""
    return task_text.strip()


def start_url_key(start_url: str | None) -> str:
    """Canonical exact-replay start URL key: lowercase scheme/host, root path normalized, ordinary fragments dropped.

    Only the empty/root path is canonicalized (``https://example.com`` is ``https://example.com/``).  Trailing
    slashes on non-root paths remain significant because ``/docs`` and ``/docs/`` can be distinct HTTP resources.
    SPA route fragments (``#/route`` and ``#!route``) stay significant, matching the crawl/mapper seed identity:
    they name different application records even though they are not sent to the server. Query parameters and
    userinfo also remain significant: they can change the destination or the identity the script runs as, so they
    must never share a zero-call replay row.
    """
    text = str(start_url or "").strip()
    if not text:
        return ""
    try:
        parts = urlsplit(text)
    except ValueError:
        base, _sep, frag = text.partition("#")
        return base.strip() + ("#" + frag if frag.startswith(("/", "!")) else "")
    fragment = parts.fragment if parts.fragment.startswith(("/", "!")) else ""
    path = parts.path or "/"
    if not parts.netloc:
        return urlunsplit((parts.scheme.lower(), "", path, parts.query, fragment))
    userinfo, sep, hostport = parts.netloc.rpartition("@")
    prefix = userinfo + sep if sep else ""
    if hostport.startswith("[") and "]" in hostport:
        end = hostport.index("]") + 1
        host, rest = hostport[:end].lower(), hostport[end:]
    elif ":" in hostport:
        host, port = hostport.split(":", 1)
        host, rest = host.lower(), ":" + port
    else:
        host, rest = hostport.lower(), ""
    return urlunsplit((parts.scheme.lower(), prefix + host + rest, path, parts.query, fragment))


def canonical_params_json(params: dict | None) -> str:
    """One deterministic JSON spelling for a slot-value dict (task_index and compiled bindings)."""
    return json.dumps(params or {}, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _params_from_json(params_json: str | None) -> dict:
    try:
        params = json.loads(params_json or "{}")
    except (TypeError, ValueError):
        return {}
    return params if isinstance(params, dict) else {}


def canonical_sig_json(sig) -> str:
    """One deterministic JSON spelling for a task binding's verified answer signature."""
    if isinstance(sig, str):
        try:
            sig = json.loads(sig or "{}")
        except (TypeError, ValueError):
            sig = {}
    if not isinstance(sig, dict):
        sig = {}
    return json.dumps(sig, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def binding_sha(shape_key: str | None, params, code_sha: str | None, map_version: int | None,
                sig_json=None) -> str:
    """Digest of the exact zero-call binding a compiled HTTP replay was built from."""
    if isinstance(params, str) or params is None:
        params = _params_from_json(params)
    body = json.dumps({"shape_key": shape_key, "params_json": canonical_params_json(params),
                       "code_sha": code_sha, "map_version": map_version,
                       "sig_json": canonical_sig_json(sig_json)},
                      sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _json_roundtrip(value):
    """A deterministic JSON-safe copy, or None when the value cannot be represented exactly."""
    try:
        return json.loads(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")))
    except (TypeError, ValueError, RecursionError):
        return None


def public_action_fingerprint(host, shape_key, code_sha, map_version, canonical_schema, contract_key) -> str:
    """Deterministic public identity of one anonymous verified action.

    The fingerprint is pure local schema hygiene for a future shared action database: it contains no donor task,
    donor parameter value, page text, or credential-qualified host state.  No network sync is built here.
    """
    def schema_shape(value):
        if isinstance(value, dict):
            return {str(k): schema_shape(value[k]) for k in sorted(value, key=str)}
        if isinstance(value, list):
            # output-schema field lists are a set of names; ordered data rows keep their order
            return sorted((str(x) for x in value)) if all(isinstance(x, (str, int, float)) for x in value) else [
                schema_shape(x) for x in value]
        return value
    body = {
        "host": str(host or "").strip().lower().partition("#")[0],
        "shape_key": str(shape_key or ""),
        "code_sha": str(code_sha or ""),
        "map_version": map_version if isinstance(map_version, int) and not isinstance(map_version, bool) else None,
        "canonical_schema": canonical_sig_json(schema_shape(canonical_schema)),
        "contract_key": str(contract_key or ""),
    }
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False).encode("utf-8")).hexdigest()


def is_public_sync_candidate(site: str, *, effect_class: str | None = None, auth_state: str | None = None,
                             code_sha: str | None = None, verified: bool = False, private: bool = False) -> bool:
    """Whether one binding is eligible for future public synchronisation.

    This is an affirmative evidence gate, not a host-shape heuristic: anonymous unqualified site,
    read-only effect, explicit verification, non-private provenance and a substantial immutable code
    digest must all be present. Missing or unknown evidence is ineligible.
    """
    key = str(site or "").strip()
    if not key or any(ch in key for ch in ("@", "#", "/", "?", "\\")) or any(ch.isspace() for ch in key):
        return False
    if auth_state not in (None, "", "anon"):
        return False
    if effect_class != "read_only":
        return False
    if verified is not True or private:
        return False
    return isinstance(code_sha, str) and len(code_sha.strip()) >= 16


def _clean_action_interface(interface) -> dict | None:
    """The persistable planner-facing interface, with ambiguous donor-value mappings fail-closed."""
    if not isinstance(interface, dict):
        return None
    if interface.get("donor_value_only") or interface.get("param_alias_error") or interface.get("ambiguous"):
        return None
    aliases = interface.get("param_aliases")
    if not isinstance(aliases, dict) or not aliases:
        return None
    clean_aliases = {}
    for planner, canonical in aliases.items():
        if not isinstance(planner, str) or not isinstance(canonical, str) or not planner.strip() or not canonical.strip():
            return None
        clean_aliases[planner] = canonical
    if len(set(clean_aliases.values())) != len(clean_aliases):
        return None  # contested canonical slots are exactly the ambiguous mappings we must not persist
    fixed = interface.get("fixed_params", interface.get("fixed_constants", {}))
    if not isinstance(fixed, dict) or any(not isinstance(k, str) or not k for k in fixed):
        return None
    output_contract = interface.get("output_contract") if isinstance(interface.get("output_contract"), dict) else {}
    output = interface.get("output") if isinstance(interface.get("output"), dict) else {}
    canonical_params = interface.get("canonical_params", [])
    if not isinstance(canonical_params, (dict, list)):
        canonical_params = []
    if isinstance(canonical_params, dict):
        donor_values = [str(v) for v in canonical_params.values() if str(v)]
        if len(set(donor_values)) != len(donor_values):
            return None  # equal donor examples cannot be aliased back to one unambiguous slot mapping
    clean = {
        "version": 1,
        "param_aliases": dict(sorted(clean_aliases.items())),
        "fixed_params": _json_roundtrip(dict(sorted(fixed.items()))),
        "canonical_params": _json_roundtrip(canonical_params),
        "output_contract": _json_roundtrip(output_contract),
        "output": _json_roundtrip(output),
    }
    if (clean["fixed_params"] is None or clean["canonical_params"] is None
            or clean["output_contract"] is None or clean["output"] is None):
        return None
    return clean


@_retry
def save_action_interface(site: str, shape_key: str, contract_key: str, interface: dict) -> bool:
    """Persist one unambiguous create_action planner interface; invalid or ambiguous input is refused."""
    clean = _clean_action_interface(interface)
    if clean is None or not str(site or "").strip() or not str(shape_key or "").strip():
        return False
    with tx() as c:
        upsert(c, "action_interfaces", {
            "site": str(site), "shape_key": str(shape_key), "contract_key": str(contract_key or ""),
            "interface_json": json.dumps(clean, sort_keys=True, separators=(",", ":"), ensure_ascii=False),
            "updated_at": now(),
        })
    return True


def get_action_interface(site: str, shape_key: str, contract_key: str = "") -> dict | None:
    """The persisted unambiguous planner interface for one shape/contract, or None."""
    row = conn().execute(
        "SELECT interface_json FROM action_interfaces WHERE site=? AND shape_key=? AND contract_key=?",
        (str(site or ""), str(shape_key or ""), str(contract_key or "")),
    ).fetchone()
    if not row:
        return None
    try:
        parsed = json.loads(row[0] or "{}")
    except (TypeError, ValueError):
        return None
    clean = _clean_action_interface(parsed)
    return clean if clean is not None else None


@_retry
def save_verified_script(site: str, task_text: str, path: str) -> None:
    """A model-written script that passed grounding + verification; the same task can re-run it with no model call."""
    with tx() as c:
        key = _task_key(task_text)
        upsert(c, "scripts", {"site": site, "task_key": key, "path": path, "task_text": key,
                              "map_version": active_version(site), "verified_at": now(), "code": read_code(path)})


def verified_script(site: str, task_text: str) -> str | None:
    """Only scripts verified against the currently active map version are reused (a re-map invalidates them)."""
    c = conn()
    r = c.execute("SELECT s.path, s.code FROM scripts s JOIN active a ON a.site=s.site AND a.version=s.map_version "
                  "WHERE s.site=? AND s.task_key=? AND s.task_text=s.task_key", (site, _task_key(task_text))).fetchone()
    return r and local_script(r[0], r[1])


# --- reuse by task shape -------------------------------------------------------------------------------------------

def shape_key(shape: str, template: str | None, slots) -> str:
    """Same question kind on the same page template with the same slot names is one shape."""
    norm = " ".join((shape or "").lower().split())
    return hashlib.sha1(f"{template or ''}|{norm}|{','.join(sorted(slots))}".encode()).hexdigest()[:12]


@_retry
def save_shape(site: str, shape: str, template: str | None, slots: dict, path: str, answer_sig: dict,
               task_text: str, fixed: dict | None = None, fingerprint=None,
               live_verified: bool = False, expected_map_version=_UNSET, expected_code_sha=_UNSET,
               step_contract: dict | None = None) -> str | None:
    """A verified, parameterised script. slots = {name: example value from the task that verified it};
    fixed = slots the script reads but that are not reusable, always passed with these values.
    fingerprint = DOM skeleton tokens of the script's entry page (drift preflight). live_verified =
    verified against the live site with no map (a moved host before any map exists): stored with a NULL
    map_version, so a later re-map does not invalidate it. The optional expected identity is checked in
    the write transaction; a stale solve returns None rather than replacing a newer shape. expected_code_sha=""
    means first insert only, enforced with a non-overwriting insert on both backends."""
    k = shape_key(shape, template, slots)
    code = read_code(path)
    with tx() as c:
        q = "SELECT code, map_version FROM shapes WHERE site=? AND shape_key=?"
        if isinstance(c, PG):
            old = c.execute(q + " FOR UPDATE", (site, k)).fetchone()
        else:
            c.execute("BEGIN IMMEDIATE")
            old = c.execute(q, (site, k)).fetchone()
        active = c.execute("SELECT version FROM active WHERE site=?", (site,)).fetchone()
        active_mv = active[0] if active else None
        mv = None if live_verified else active_mv
        if expected_map_version is not _UNSET and active_mv != expected_map_version:
            return None
        first_insert = expected_code_sha == ""
        if first_insert:
            if old:
                return None
        elif expected_code_sha is not _UNSET and _code_sha(old[0] if old else None) != expected_code_sha:
            return None
        row = {"site": site, "shape_key": k, "shape": shape, "template": template,
               "slots_json": json.dumps(slots), "path": path, "map_version": mv,
               "answer_sig_json": json.dumps(answer_sig), "example_task": task_text,
               "verified_at": now(), "uses": 0, "fails": 0, "fixed_json": json.dumps(fixed or {}),
               "code": code,
               "fingerprint_json": json.dumps(sorted(fingerprint)) if fingerprint else None,
               "step_contract_json": json.dumps(step_contract or {}, sort_keys=True, ensure_ascii=False)}
        if first_insert:
            if not _insert_new(c, "shapes", row):
                return None
        else:
            upsert(c, "shapes", row)
        if old and (old[0] != code or old[1] != mv):
            c.execute("DELETE FROM compiled WHERE site=? AND (task_key, contract_key) IN "
                      "(SELECT task_key, contract_key FROM task_index WHERE site=? AND shape_key=?)",
                      (site, site, k))
            c.execute("DELETE FROM compiled_bindings WHERE site=? AND shape_key=?", (site, k))
            c.execute("DELETE FROM verified_param_bindings WHERE site=? AND shape_key=?", (site, k))
        if (answer_sig or {}).get("requires_evidence") or (answer_sig or {}).get("computation_op"):
            c.execute("UPDATE compiled SET disabled=1 WHERE site=? AND task_key=?", (site, _task_key(task_text)))
            c.execute("UPDATE compiled_bindings SET disabled=1 WHERE site=? AND shape_key=?", (site, k))
    return k


_SHAPE_COLUMNS = ("s.shape_key, s.shape, s.template, s.slots_json, s.path, s.answer_sig_json, s.example_task, "
                  "s.uses, s.fails, s.fixed_json, s.fingerprint_json, s.verified_at, s.step_contract_json")


def _shape_entry(r) -> dict:
    try:
        step_contract = json.loads(r[12] or "{}")
    except (TypeError, ValueError):
        step_contract = {}
    return {"key": r[0], "shape": r[1], "template": r[2], "slots": json.loads(r[3]), "path": r[4],
            "answer_sig": json.loads(r[5] or "{}"), "example_task": r[6], "uses": r[7], "fails": r[8],
            "fixed": json.loads(r[9] or "{}"), "fingerprint": json.loads(r[10] or "null") or [],
            "verified_at": r[11], "step_contract": step_contract if isinstance(step_contract, dict) else {}}


def shapes_for(site: str) -> list[dict]:
    """Shapes verified against the ACTIVE map version (a re-map invalidates them, like exact-task scripts),
    plus shapes verified on the live site with no map (map_version IS NULL: moved-host saves). All shape
    fields come from one query, so metadata can never be paired with code written by a concurrent replace.
    "path" is the content-addressed local copy of the stored source."""
    c = conn()
    rows = c.execute(f"SELECT {_SHAPE_COLUMNS}, s.code, s.map_version FROM shapes s LEFT JOIN active a "
                     "ON a.site=s.site AND a.version=s.map_version WHERE s.site=? AND "
                     "(s.map_version IS NULL OR a.version IS NOT NULL) ORDER BY s.uses DESC, s.verified_at DESC",
                     (site,)).fetchall()
    out = []
    for r in rows:
        s = _shape_entry(r)
        code, mv = r[-2:]
        path = local_script(s["path"], code)
        if path is None:
            continue
        s["shape_code_sha"] = _code_sha(code)
        s["shape_map_version"] = mv
        s["path"] = path
        out.append(s)
    return out


@_retry
def shape_used(site: str, key: str, ok: bool) -> None:
    with tx() as c:
        c.execute(f"UPDATE shapes SET {'uses' if ok else 'fails'} = {'uses' if ok else 'fails'} + 1 "
                  "WHERE site=? AND shape_key=?", (site, key))


def _code_sha(code: str | None) -> str | None:
    return hashlib.sha256(code.encode("utf-8")).hexdigest() if code is not None else None


def _index_binding_valid(shape_mv: int | None, shape_code: str | None, task_mv: int | None,
                         task_sha: str | None, active_mv: int | None) -> bool:
    """Whether an indexed task may bind to the shape as it exists now. Exact replay fails closed:
    both sides must carry the same hash of non-empty stored source; map-bound shapes stay strictly versioned,
    and live-verified shapes only bind to versionless tasks."""
    if not shape_code:
        return False
    sha = _code_sha(shape_code)
    if task_sha is None or sha is None or task_sha != sha:
        return False
    if shape_mv is not None:
        return task_mv == shape_mv and active_mv == shape_mv
    return task_mv is None


@_retry
def index_task(site: str, task_text: str, key: str, params: dict, answer_sig: dict,
               expected_code_sha=_UNSET, expected_map_version=_UNSET, contract_key: str = "",
               start_url: str = "") -> bool:
    """Index a task against the shape's current verified identity. When the caller passes the identity
    it verified, the shape row is locked/read in the same write transaction and a mismatch refuses the
    index rather than stamping the task with a script it never ran. Returns whether the binding was written."""
    task_key = _task_key(task_text)
    url_key = start_url_key(start_url)
    with tx() as c:
        q = "SELECT map_version, code FROM shapes WHERE site=? AND shape_key=?"
        if isinstance(c, PG):
            shape = c.execute(q + " FOR UPDATE", (site, key)).fetchone()
        else:
            c.execute("BEGIN IMMEDIATE")
            shape = c.execute(q, (site, key)).fetchone()
        if shape:
            mv, sha = shape[0], _code_sha(shape[1])
        else:  # a dangling binding cannot resolve through the shapes join anyway; keep the old write behaviour
            active = c.execute("SELECT version FROM active WHERE site=?", (site,)).fetchone()
            mv, sha = active[0] if active else None, None
        if expected_code_sha is not _UNSET and sha != expected_code_sha:
            return False
        if expected_map_version is not _UNSET and mv != expected_map_version:
            return False
        params_json = canonical_params_json(params)
        sig_json = canonical_sig_json(answer_sig)
        old = c.execute("SELECT shape_key, params_json, map_version, answer_sig_json, code_sha, contract_key, start_url_key "
                        "FROM task_index WHERE site=? AND task_key=? AND task_text=task_key AND contract_key=? "
                        "AND start_url_key=?",
                        (site, task_key, contract_key, url_key)).fetchone()
        upsert(c, "task_index", {"site": site, "task_key": task_key, "task_text": task_key, "shape_key": key,
                                 "params_json": params_json, "map_version": mv,
                                 "answer_sig_json": sig_json, "verified_at": now(), "code_sha": sha,
                                 "contract_key": contract_key, "start_url_key": url_key})
        if old is None or tuple(old) != (key, params_json, mv, sig_json, sha, contract_key, url_key):
            c.execute("DELETE FROM compiled WHERE site=? AND task_key=? AND contract_key=? AND start_url_key=?",
                      (site, task_key, contract_key, url_key))
        if (answer_sig or {}).get("requires_evidence") or (answer_sig or {}).get("computation_op"):
            # A stale plain-HTTP entry can never reproduce live evidence capture or deterministic recomputation.
            c.execute("UPDATE compiled SET disabled=1 WHERE site=? AND task_key=? AND contract_key=? AND start_url_key=?",
                      (site, task_key, contract_key, url_key))
            c.execute("DELETE FROM compiled_bindings WHERE site=? AND task_key=? AND contract_key=?",
                      (site, task_key, contract_key))
    return True


def _indexed_task_row(site: str, task_key: str, contract_key: str, url_key: str):
    return conn().execute(f"SELECT {_SHAPE_COLUMNS}, s.code, s.map_version, t.params_json, t.answer_sig_json, "
                          "t.map_version, t.code_sha, t.start_url_key, a.version "
                          "FROM task_index t JOIN shapes s ON s.site=t.site AND s.shape_key=t.shape_key "
                          "LEFT JOIN active a ON a.site=t.site WHERE t.site=? AND t.task_key=? AND t.task_text=? "
                          "AND t.contract_key=? AND t.start_url_key=?",
                          (site, task_key, task_key, contract_key, url_key)).fetchone()


def _nonroot_slash_variant_key(url_key: str) -> str:
    """The same canonical key with one trailing slash toggled on a non-root path (empty when none)."""
    if not url_key:
        return ""
    try:
        parts = urlsplit(url_key)
    except ValueError:
        return ""
    path = parts.path
    if not path or path == "/":
        return ""
    alt = path[:-1] if path.endswith("/") else path + "/"
    if alt in ("", "/"):
        return ""
    return urlunsplit((parts.scheme, parts.netloc, alt, parts.query, parts.fragment))


def indexed_task(site: str, task_text: str, contract_key: str = "", start_url: str = "",
                 allow_start_variant: bool = False) -> dict | None:
    """Reuse a verified binding on the active map, or a map-independent live binding.
    A mapped shape must match the task's version and the active version; a live-verified shape has no
    map requirement but must still be the same script the task was indexed against.  An explicit start URL
    first uses only its own URL row; when that row does not exist it may use a legacy URL-less row, but never
    a row verified for a different URL.  allow_start_variant only makes the non-root slash sibling visible;
    callers must still require redirect evidence before reusing it."""
    task_key = _task_key(task_text)
    url_key = start_url_key(start_url)
    r = _indexed_task_row(site, task_key, contract_key, url_key)
    if not r and url_key and allow_start_variant:
        variant_key = _nonroot_slash_variant_key(url_key)
        if variant_key:
            r = _indexed_task_row(site, task_key, contract_key, variant_key)
    if not r and url_key:
        r = _indexed_task_row(site, task_key, contract_key, "")
    if not r:
        return None
    sh = _shape_entry(r)
    code, shape_mv, params, sig, task_mv, task_sha, row_url_key, active_mv = r[-8:]
    if not _index_binding_valid(shape_mv, code, task_mv, task_sha, active_mv):
        return None
    path = local_script(sh["path"], code)
    if path is None:
        return None
    task_sig = json.loads(sig or "{}")
    merged_sig = {**(sh.get("answer_sig") or {}), **task_sig} if (task_sig or sh.get("answer_sig")) else task_sig
    return {**sh, "path": path, "params": json.loads(params),
            # Preserve verifier-only shape metadata (notably _url_slot_map) when a task-level signature is indexed.
            "answer_sig": merged_sig or sh["answer_sig"], "task_answer_sig": task_sig or None,
            "shape_map_version": shape_mv, "shape_code_sha": _code_sha(code), "task_map_version": task_mv,
            "start_url_key": row_url_key}


def all_indexed() -> list[dict]:
    """Every indexed task on every site — the pool the cross-host intent lookup searches (drift.py)."""
    rows = conn().execute("SELECT site, task_key, shape_key, params_json, contract_key, start_url_key, answer_sig_json "
                          "FROM task_index WHERE task_text=task_key").fetchall()  # legacy normalized-key rows are not exact
    out = []
    for r in rows:
        try:
            sig = json.loads(r[6] or "{}")
        except (TypeError, ValueError):
            sig = {}
        start_url = sig.get("_start_url") if isinstance(sig, dict) else ""
        row = {"site": r[0], "task_key": r[1], "shape_key": r[2], "params": json.loads(r[3] or "{}"),
               "contract_key": r[4] or ""}
        if r[5]:
            row["start_url_key"] = r[5]
        if isinstance(start_url, str) and start_url:
            row["start_url"] = start_url
        out.append(row)
    return out


@_retry
def save_verified_param_binding(site: str, shape_key: str, contract_key: str, params: dict,
                                answer_sig: dict, final_template: str | None, map_version: int | None,
                                record_identity: dict | None = None,
                                verifier_tightened: bool = False,
                                expected_code_sha256: str | None = None,
                                expected_code_sha: str | None = None) -> bool:
    """Persist a verified non-donor binding only while the exact shape row it verified is still current."""
    if not str(site or "").strip() or not str(shape_key or "").strip() or not isinstance(params, dict):
        return False
    identity_json = None
    if isinstance(record_identity, dict):
        try:
            identity_json = json.dumps(record_identity, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        except (TypeError, ValueError, RecursionError):
            identity_json = None
    if expected_code_sha256 is None:
        expected_code_sha256 = expected_code_sha
    site_s, key_s = str(site), str(shape_key)
    with tx() as c:
        q = "SELECT code, map_version FROM shapes WHERE site=? AND shape_key=?"
        if isinstance(c, PG):
            shape = c.execute(q + " FOR UPDATE", (site_s, key_s)).fetchone()
        else:
            c.execute("BEGIN IMMEDIATE")
            shape = c.execute(q, (site_s, key_s)).fetchone()
        if not shape:
            return False
        code, shape_mv = shape
        code_sha256 = _code_sha(code)
        if (not code_sha256 or shape_mv != map_version
                or (expected_code_sha256 is not None and code_sha256 != expected_code_sha256)):
            return False
        upsert(c, "verified_param_bindings", {
            "site": site_s, "shape_key": key_s, "params_json": canonical_params_json(params),
            "contract_key": str(contract_key or ""), "answer_sig_json": canonical_sig_json(answer_sig),
            "final_template": final_template or None, "map_version": map_version,
            "record_identity_json": identity_json, "verifier_tightened": 1 if verifier_tightened else 0,
            "verified_at": now(), "code_sha256": code_sha256})
    return True


def get_verified_param_binding(site: str, shape_key: str, contract_key: str, params: dict,
                               map_version: int | None = None,
                               expected_code_sha256: str | None = None) -> dict | None:
    """Return a binding only while its exact shape code hash and map version remain current."""
    params_json = canonical_params_json(params)
    site_s, key_s, contract_s = str(site or ""), str(shape_key or ""), str(contract_key or "")
    c = conn()
    row = c.execute(
        "SELECT answer_sig_json, final_template, map_version, record_identity_json, verifier_tightened, verified_at, "
        "code_sha256 FROM verified_param_bindings WHERE site=? AND shape_key=? AND params_json=? AND contract_key=?",
        (site_s, key_s, params_json, contract_s)).fetchone()
    if not row:
        return None
    sig_json, final_template, row_mv, identity_json, tightened, verified_at, row_sha = row
    shape = c.execute("SELECT code, map_version FROM shapes WHERE site=? AND shape_key=?", (site_s, key_s)).fetchone()
    if (not shape or not row_sha or row_sha != _code_sha(shape[0]) or row_mv != shape[1]
            or (expected_code_sha256 is not None and row_sha != expected_code_sha256)):
        return None
    active = c.execute("SELECT version FROM active WHERE site=?", (site_s,)).fetchone()
    active_mv = active[0] if active else None
    if ((map_version is not None and row_mv != map_version) or (row_mv is not None and active_mv is None)
            or (row_mv is not None and active_mv is not None and row_mv != active_mv)
            or (row_mv is None and active_mv is not None)):
        return None
    try:
        sig = json.loads(sig_json or "{}")
    except (TypeError, ValueError):
        sig = {}
    try:
        identity = json.loads(identity_json) if identity_json else None
    except (TypeError, ValueError):
        identity = None
    return {"site": site_s, "shape_key": key_s, "contract_key": contract_s,
            "params": _params_from_json(params_json), "answer_sig": sig if isinstance(sig, dict) else {},
            "final_template": final_template, "map_version": row_mv,
            "record_identity": identity if isinstance(identity, dict) else None,
            "verifier_tightened": bool(tightened), "verified_at": verified_at, "code_sha256": row_sha}


def shape_bindings(site: str) -> list[dict]:
    """Indexed exact-task bindings for one site's shapes, newest first (action-signature metadata).

    The rows are read-only metadata: params, the verified answer signature (including the donor
    start URL when present), contract key and verification time.
    """
    rows = conn().execute(
        "SELECT shape_key, task_key, params_json, answer_sig_json, verified_at, contract_key "
        "FROM task_index WHERE site=? AND task_text=task_key ORDER BY verified_at DESC",
        (site,),
    ).fetchall()
    out = []
    for r in rows:
        try:
            params = json.loads(r[2] or "{}")
        except (TypeError, ValueError):
            params = {}
        try:
            sig = json.loads(r[3] or "{}")
        except (TypeError, ValueError):
            sig = {}
        out.append({"shape_key": r[0], "task_key": r[1], "params": params if isinstance(params, dict) else {},
                    "answer_sig": sig if isinstance(sig, dict) else {}, "verified_at": r[4],
                    "contract_key": r[5] or ""})
    return out


@_retry
def update_shape_template(site: str, key: str, template: str) -> None:
    """Fix 1: a verified replay landed on a different page kind — save the new fingerprint instead of
    re-flagging it as drift on every later replay."""
    with tx() as c:
        c.execute("UPDATE shapes SET template=? WHERE site=? AND shape_key=?", (template, site, key))
        _event(c, site, None, "fingerprint_drift", json.dumps({"shape": key, "template": template}))


@_retry
def update_shape_script(site: str, key: str, path: str, expected_code_sha=_UNSET,
                        expected_map_version=_UNSET) -> bool:
    """Fix 3: a verified patch replaced the saved script body. With an expected identity, a patch
    finished after the shape was replaced returns False and leaves the newer shape untouched."""
    code = read_code(path)
    with tx() as c:
        q = "SELECT code, map_version FROM shapes WHERE site=? AND shape_key=?"
        if isinstance(c, PG):
            old = c.execute(q + " FOR UPDATE", (site, key)).fetchone()
        else:
            c.execute("BEGIN IMMEDIATE")
            old = c.execute(q, (site, key)).fetchone()
        if not old:
            return False
        old_code, old_mv = old
        if expected_code_sha is not _UNSET and _code_sha(old_code) != expected_code_sha:
            return False
        if expected_map_version is not _UNSET and old_mv != expected_map_version:
            return False
        c.execute("UPDATE shapes SET path=?, code=?, verified_at=? WHERE site=? AND shape_key=?",
                  (path, code, now(), site, key))
        if old_code != code:
            c.execute("DELETE FROM compiled WHERE site=? AND (task_key, contract_key) IN "
                      "(SELECT task_key, contract_key FROM task_index WHERE site=? AND shape_key=?)",
                      (site, site, key))
            c.execute("DELETE FROM compiled_bindings WHERE site=? AND shape_key=?", (site, key))
            c.execute("DELETE FROM verified_param_bindings WHERE site=? AND shape_key=?", (site, key))
        _event(c, site, None, "script_patched", json.dumps({"shape": key, "path": path}))
    return True


@_retry
def save_compiled(site: str, task_text: str, entry: dict, expected_code_sha: str | None = None,
                  expected_binding: dict | None = None, contract_key: str = "", start_url: str = "") -> bool:
    """Store an HTTP replay only while it is bound to the exact valid indexed binding it was compiled
    from: shape key, canonical params, script hash, binding map version and verified answer signature.
    A compile finished after a concurrent rebind is refused instead of overwriting the new binding's row."""
    expected = None
    if expected_binding is not None:
        try:
            exp_sig = expected_binding["sig_json"] if "sig_json" in expected_binding else expected_binding["answer_sig"]
            expected = (expected_binding["shape_key"], expected_binding["params"],
                        expected_binding["code_sha"], expected_binding["map_version"], exp_sig)
        except (KeyError, TypeError):
            return False
    task_key = _task_key(task_text)
    url_key = start_url_key(start_url)
    with tx() as c:
        # Lock in the same shape -> task order as index_task. The first task read only discovers the shape key;
        # the binding is re-read under FOR UPDATE after the shape is locked.
        if isinstance(c, PG):
            first = c.execute("SELECT shape_key FROM task_index WHERE site=? AND task_key=? AND contract_key=? AND start_url_key=?",
                              (site, task_key, contract_key, url_key)).fetchone()
        else:
            c.execute("BEGIN IMMEDIATE")
            first = c.execute("SELECT shape_key FROM task_index WHERE site=? AND task_key=? AND contract_key=? AND start_url_key=?",
                              (site, task_key, contract_key, url_key)).fetchone()
        if not first:
            return False
        q = "SELECT code, map_version FROM shapes WHERE site=? AND shape_key=?"
        if isinstance(c, PG):
            s = c.execute(q + " FOR UPDATE", (site, first[0])).fetchone()
        else:
            s = c.execute(q, (site, first[0])).fetchone()
        if not s:
            return False
        code, shape_mv = s
        q = ("SELECT shape_key, params_json, code_sha, map_version, answer_sig_json FROM task_index "
             "WHERE site=? AND task_key=? AND contract_key=? AND start_url_key=?")
        if isinstance(c, PG):
            t = c.execute(q + " FOR UPDATE", (site, task_key, contract_key, url_key)).fetchone()
        else:
            t = c.execute(q, (site, task_key, contract_key, url_key)).fetchone()
        if not t or t[0] != first[0]:
            return False
        task_shape, params_json, task_sha, task_mv, task_sig = t
        active = c.execute("SELECT version FROM active WHERE site=?", (site,)).fetchone()
        active_mv = active[0] if active else None
        if not _index_binding_valid(shape_mv, code, task_mv, task_sha, active_mv):
            return False
        if expected_code_sha is not None and task_sha != expected_code_sha:
            return False
        if expected is not None:
            exp_shape, exp_params, exp_sha, exp_mv, exp_sig = expected
            if isinstance(exp_params, str) or exp_params is None:
                exp_params = _params_from_json(exp_params)
            if (task_shape != exp_shape or _params_from_json(params_json) != exp_params
                    or task_sha != exp_sha or task_mv != exp_mv
                    or canonical_sig_json(task_sig) != canonical_sig_json(exp_sig)):
                return False
        params = _params_from_json(params_json)
        params_json = canonical_params_json(params)
        sig_json = canonical_sig_json(task_sig)
        bound_sha = binding_sha(task_shape, params_json, task_sha, task_mv, sig_json)
        stored_entry = dict(entry)
        if params:
            stored_entry.setdefault("params", params)
        entry_json = json.dumps(stored_entry, ensure_ascii=False)
        prior_exact = c.execute("SELECT binding_sha, uses, canary_ok, canary_fail, disabled FROM compiled "
                                "WHERE site=? AND task_key=? AND contract_key=? AND start_url_key=?",
                                (site, task_key, contract_key, url_key)).fetchone()
        exact_counts = {"uses": 0, "canary_ok": 0, "canary_fail": 0, "disabled": 0}
        if prior_exact and prior_exact[0] == bound_sha:
            exact_counts = {"uses": int(prior_exact[1] or 0), "canary_ok": int(prior_exact[2] or 0),
                            "canary_fail": int(prior_exact[3] or 0), "disabled": int(prior_exact[4] or 0)}
        upsert(c, "compiled", {"site": site, "task_key": task_key,
                               "entry_json": entry_json,
                               "map_version": task_mv, "made_at": now(), "code_sha": task_sha,
                               "shape_key": task_shape, "params_json": params_json,
                               "binding_sha": bound_sha,
                               "contract_key": contract_key, "start_url_key": url_key, **exact_counts})
        binding_row = {"site": site, "shape_key": task_shape, "params_json": params_json,
                       "contract_key": contract_key, "entry_json": entry_json, "map_version": task_mv,
                       "made_at": now(), "uses": 0, "canary_ok": 0, "canary_fail": 0, "disabled": 0,
                       "code_sha": task_sha, "answer_sig_json": sig_json, "binding_sha": bound_sha,
                       "task_key": task_key}
        prior = c.execute("SELECT binding_sha, uses, canary_ok, canary_fail, disabled FROM compiled_bindings "
                          "WHERE site=? AND shape_key=? AND params_json=? AND contract_key=?",
                          (site, task_shape, params_json, contract_key)).fetchone()
        if prior and prior[0] == bound_sha:
            binding_row.update({"uses": int(prior[1] or 0), "canary_ok": int(prior[2] or 0),
                                "canary_fail": int(prior[3] or 0), "disabled": int(prior[4] or 0)})
        # Upsert the current artifact whether or not the prior binding differed: a changed binding starts with
        # zeroed trust/canary state above, while the same binding keeps its sticky quarantine and counters.
        upsert(c, "compiled_bindings", binding_row)
    return True


def compiled_for(site: str, task_text: str, expected_binding_sha: str | None = None,
                 contract_key: str = "", start_url: str = "") -> dict | None:
    """An enabled HTTP replay for this exact task only while the compiled row still carries the current
    valid indexed binding exactly: shape key, params, script hash, binding map version and answer signature.
    With expected_binding_sha, a row for any other binding is invisible to a replay that started earlier."""
    c = conn()
    r = c.execute("SELECT x.entry_json, x.uses, x.code_sha, x.shape_key, x.params_json, x.binding_sha, x.map_version, "
                  "t.shape_key, t.params_json, t.code_sha, t.map_version, t.answer_sig_json, "
                  "s.code, s.map_version, a.version "
                  "FROM compiled x JOIN task_index t ON t.site=x.site AND t.task_key=x.task_key "
                  "AND t.contract_key=x.contract_key AND t.start_url_key=x.start_url_key "
                  "JOIN shapes s ON s.site=t.site AND s.shape_key=t.shape_key "
                  "LEFT JOIN active a ON a.site=t.site "
                  "WHERE x.site=? AND x.task_key=? AND t.task_text=? AND x.contract_key=? "
                  "AND t.contract_key=? AND x.start_url_key=? AND x.disabled=0",
                  (site, _task_key(task_text), _task_key(task_text), contract_key, contract_key,
                   start_url_key(start_url))).fetchone()
    if not r:
        return None
    (entry_json, uses, compiled_sha, compiled_shape, compiled_params, compiled_binding, compiled_mv,
     task_shape, task_params, task_sha, task_mv, task_sig, code, shape_mv, active_mv) = r
    if compiled_sha is None or compiled_sha != task_sha:
        return None
    if compiled_shape != task_shape or compiled_mv != task_mv:
        return None
    if _params_from_json(compiled_params) != _params_from_json(task_params):
        return None
    current_binding = binding_sha(task_shape, task_params, task_sha, task_mv, task_sig)
    if compiled_binding != current_binding:
        return None
    if expected_binding_sha is not None and current_binding != expected_binding_sha:
        return None
    if not _index_binding_valid(shape_mv, code, task_mv, task_sha, active_mv):
        return None
    params_json = canonical_params_json(_params_from_json(task_params))
    shared = c.execute("SELECT uses, disabled FROM compiled_bindings WHERE site=? AND shape_key=? AND params_json=? "
                       "AND contract_key=? AND binding_sha=?",
                       (site, task_shape, params_json, contract_key, current_binding)).fetchone()
    if shared:
        if shared[1]:
            return None  # the same compiled artifact failed a shape-level canary
        uses = max(int(uses or 0), int(shared[0] or 0))
    return {**json.loads(entry_json), "uses": uses}


def compiled_for_binding(site: str, shape_key: str, params: dict, contract_key: str = "",
                         expected_binding_sha: str | None = None) -> dict | None:
    """An enabled shape-level HTTP replay for the canonical ``(site, shape, params, contract)`` binding.

    The exact ``(site, task_key)`` lookup remains the primary exact-repeat path.  This lookup is for cross-task
    reuse of the same verified slot values and fails closed unless at least one current indexed task still carries
    the same shape key, canonical params, script hash, map version, answer-signature digest and binding sha.
    """
    params_json = canonical_params_json(params)
    c = conn()
    x = c.execute("SELECT x.entry_json, x.uses, x.code_sha, x.params_json, x.binding_sha, x.map_version, "
                  "x.answer_sig_json, s.code, s.map_version, a.version "
                  "FROM compiled_bindings x JOIN shapes s ON s.site=x.site AND s.shape_key=x.shape_key "
                  "LEFT JOIN active a ON a.site=x.site "
                  "WHERE x.site=? AND x.shape_key=? AND x.params_json=? AND x.contract_key=? AND x.disabled=0",
                  (site, shape_key, params_json, contract_key)).fetchone()
    if not x:
        return None
    (entry_json, uses, compiled_sha, compiled_params, compiled_binding, compiled_mv, compiled_sig,
     code, shape_mv, active_mv) = x
    if compiled_sha is None or canonical_params_json(_params_from_json(compiled_params)) != params_json:
        return None
    task_rows = c.execute("SELECT code_sha, map_version, answer_sig_json FROM task_index "
                          "WHERE site=? AND shape_key=? AND params_json=? AND contract_key=? AND task_text=task_key",
                          (site, shape_key, params_json, contract_key)).fetchall()
    for task_sha, task_mv, task_sig in task_rows:
        if task_sha is None or compiled_sha != task_sha or compiled_mv != task_mv:
            continue
        if canonical_sig_json(compiled_sig) != canonical_sig_json(task_sig):
            continue
        current_binding = binding_sha(shape_key, params_json, task_sha, task_mv, task_sig)
        if compiled_binding != current_binding:
            continue
        if expected_binding_sha is not None and current_binding != expected_binding_sha:
            continue
        if not _index_binding_valid(shape_mv, code, task_mv, task_sha, active_mv):
            continue
        return {**json.loads(entry_json), "uses": uses}
    return None


@_retry
def compiled_binding_used(site: str, shape_key: str, params: dict, canary: bool | None = None,
                          expected_binding_sha: str | None = None, contract_key: str = "") -> bool:
    """Account for one shape-level replay use, with the same pinned-binding and canary semantics as exact use."""
    col = {None: "uses = uses + 1", True: "uses = uses + 1, canary_ok = canary_ok + 1",
           False: "canary_fail = canary_fail + 1, disabled = 1"}[canary]
    q = (f"UPDATE compiled_bindings SET {col} WHERE site=? AND shape_key=? AND params_json=? "
         "AND contract_key=?")
    sql_params = [site, shape_key, canonical_params_json(params), contract_key]
    if expected_binding_sha is not None:
        q += " AND binding_sha=?"
        sql_params.append(expected_binding_sha)
    with tx() as c:
        updated = c.execute(q, sql_params).rowcount
    return updated == 1


def compiled_used_binding(site: str, shape_key: str, params: dict, canary: bool | None = None,
                          expected_binding_sha: str | None = None, contract_key: str = "") -> bool:
    """Alias for callers that naturally read exact-use naming left-to-right."""
    return compiled_binding_used(site, shape_key, params, canary, expected_binding_sha, contract_key)


@_retry
def compiled_used(site: str, task_text: str, canary: bool | None = None,
                  expected_binding_sha: str | None = None, contract_key: str = "", start_url: str = "") -> bool:
    """canary None = plain use; True = canary agreed; False = canary disagreed (disables the row).
    With expected_binding_sha the counters never move a row installed by a concurrent rebind."""
    col = {None: "uses = uses + 1", True: "uses = uses + 1, canary_ok = canary_ok + 1",
           False: "canary_fail = canary_fail + 1, disabled = 1"}[canary]
    q = f"UPDATE compiled SET {col} WHERE site=? AND task_key=? AND contract_key=? AND start_url_key=?"
    params = [site, _task_key(task_text), contract_key, start_url_key(start_url)]
    if expected_binding_sha is not None:
        q += " AND binding_sha=?"
        params.append(expected_binding_sha)
    with tx() as c:
        updated = c.execute(q, params).rowcount
        if updated == 1:
            row = c.execute("SELECT shape_key, params_json, binding_sha FROM compiled WHERE site=? AND task_key=? "
                            "AND contract_key=? AND start_url_key=?",
                            (site, _task_key(task_text), contract_key, start_url_key(start_url))).fetchone()
            if row:
                bq = (f"UPDATE compiled_bindings SET {col} WHERE site=? AND shape_key=? AND params_json=? "
                      "AND contract_key=? AND binding_sha=?")
                bparams = [site, row[0], row[1], contract_key, row[2]]
                if expected_binding_sha is not None and expected_binding_sha != row[2]:
                    bparams[-1] = expected_binding_sha  # impossible after the exact update, but keep the pin explicit
                c.execute(bq, bparams)
    return updated == 1


# --- bench / eval rows ------------------------------------------------------------------------------------------------

def _runs_conn():
    """Run rows go to the shared DB whenever ATLAS_DB_URL is set, even while a bench works on a SQLite copy."""
    return _pg(DB_URL) if DB_URL else _sqlite(DB)


@_retry
def log_run(tag: str, row: dict) -> None:
    """One bench result row (any JSON-able dict) under a run tag."""
    c = _runs_conn()
    with tx(c):
        c.execute(f"INSERT INTO runs(tag, ts, task_id, row_json) VALUES (?,?,?,{'?::jsonb' if isinstance(c, PG) else '?'})",
                  (tag, str(row.get("ts") or now()), row.get("task_id") or row.get("id"),
                   json.dumps(row, ensure_ascii=False, default=str)))


def log_run_opt_in(row: dict) -> None:
    """Benches call this after writing a JSONL row: a no-op unless ATLAS_RUN_TAG is set."""
    if os.environ.get("ATLAS_RUN_TAG"):
        log_run(os.environ["ATLAS_RUN_TAG"], row)


def runs(tag: str) -> list[dict]:
    rows = _runs_conn().execute("SELECT row_json FROM runs WHERE tag=? ORDER BY id", (tag,)).fetchall()
    return [r[0] if isinstance(r[0], dict) else json.loads(r[0]) for r in rows]
