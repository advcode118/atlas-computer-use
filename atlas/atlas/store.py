"""Versioned map registry (SQLite or Postgres). Option A from PLAN §6: immutable whole-site versions + an active pointer.

status: candidate (written, not serving) → active (serving) → retired (superseded, or moved away from by a
rollback). Each version stores its uncertainty notes and a per-template diff vs its parent.
Lookup: FTS5 over generated actions + a URL→template regex table, both rebuilt on activation.

Backends (21 Nov): ATLAS_DB_URL=postgresql://... puts the library in a shared Postgres (psycopg, optional dependency);
unset = the SQLite file at ATLAS_DB, as before. A file named explicitly (ATLAS_DB, or `store.DB = copy` in code, as the
benches and tests do) always means that file, so a bench working on a copy never writes the shared database; only
log_run() goes to ATLAS_DB_URL whenever it is set. Callers' SQL is SQLite style ('?'); the Postgres connection
translates the placeholders. Scripts are stored with their source (code column) so another machine can run them."""
from __future__ import annotations

import contextlib
import functools
import hashlib
import json
import os
import random
import re
import sqlite3
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

def _default_data_root() -> Path:
    """Writable Atlas data root: the source checkout in development, ~/.atlas for a read-only package."""
    home = os.environ.get("ATLAS_HOME")
    if home:
        return Path(home)
    root = Path(__file__).resolve().parents[1]
    packaged = any(part.lower() in ("site-packages", "dist-packages") for part in root.parts)
    if not packaged and ((root / "data").exists() or os.access(root, os.W_OK)):
        return root
    return Path.home() / ".atlas"


def data_root() -> Path:
    """Writable Atlas data root, resolving ATLAS_HOME at call time."""
    return _default_data_root()


DATA_ROOT = data_root()
_CODE_DB = DATA_ROOT / "data" / "atlas.db"
DB = Path(os.environ.get("ATLAS_DB", _CODE_DB))
DB_URL = os.environ.get("ATLAS_DB_URL") or None
SCRIPT_CACHE = Path(os.environ.get("ATLAS_SCRIPT_CACHE", Path.home() / ".cache" / "atlas" / "scripts"))
EXPORT = Path(os.environ.get("ATLAS_EXPORT", DATA_ROOT / "maps"))
EXPORT_PRIVATE = Path(os.environ.get("ATLAS_EXPORT_PRIVATE", DATA_ROOT / "maps_private"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS versions(
  site TEXT, version INTEGER, parent INTEGER, status TEXT, created_at TEXT, sha TEXT,
  map_json TEXT, notes_json TEXT, diff_json TEXT, cost_usd REAL, PRIMARY KEY(site, version));
CREATE TABLE IF NOT EXISTS active(site TEXT PRIMARY KEY, version INTEGER, changed_at TEXT, reason TEXT);
CREATE TABLE IF NOT EXISTS events(ts TEXT, site TEXT, version INTEGER, event TEXT, detail TEXT);
CREATE VIRTUAL TABLE IF NOT EXISTS action_fts USING fts5(site UNINDEXED, version UNINDEXED, action UNINDEXED, doc);
CREATE VIRTUAL TABLE IF NOT EXISTS page_fts USING fts5(site UNINDEXED, url UNINDEXED, visited UNINDEXED, label UNINDEXED, doc);
CREATE TABLE IF NOT EXISTS scripts(site TEXT, task_key TEXT, path TEXT, map_version INTEGER, verified_at TEXT,
  PRIMARY KEY(site, task_key));
-- Reuse by task SHAPE: one verified script per (map key = site#login state, page template, question kind), with
-- named slots for the details. A task is matched to a shape and its slots filled; the script runs with those values.
CREATE TABLE IF NOT EXISTS shapes(site TEXT, shape_key TEXT, shape TEXT, template TEXT, slots_json TEXT, path TEXT,
  map_version INTEGER, answer_sig_json TEXT, example_task TEXT, verified_at TEXT, uses INTEGER DEFAULT 0,
  fails INTEGER DEFAULT 0, PRIMARY KEY(site, shape_key));
-- Tasks already answered by a shape (exact text -> shape + slot values): an exact repeat needs no model call.
-- HTTP replays compiled from a verified browser run of an indexed task (atlas/compiled.py).
CREATE TABLE IF NOT EXISTS compiled(site TEXT, task_key TEXT, entry_json TEXT, map_version INTEGER, made_at TEXT,
  uses INTEGER DEFAULT 0, canary_ok INTEGER DEFAULT 0, canary_fail INTEGER DEFAULT 0, disabled INTEGER DEFAULT 0,
  PRIMARY KEY(site, task_key));
CREATE TABLE IF NOT EXISTS task_index(site TEXT, task_key TEXT, shape_key TEXT, params_json TEXT, map_version INTEGER,
  answer_sig_json TEXT, verified_at TEXT, PRIMARY KEY(site, task_key));
-- Bench / eval result rows (one JSON row per task result), so runs can land in the shared DB, not only in JSONL.
CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY AUTOINCREMENT, tag TEXT, ts TEXT, task_id TEXT, row_json TEXT);
CREATE INDEX IF NOT EXISTS runs_tag ON runs(tag);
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
  code TEXT, PRIMARY KEY(site, task_key));
CREATE TABLE IF NOT EXISTS shapes(site TEXT, shape_key TEXT, shape TEXT, template TEXT, slots_json TEXT, path TEXT,
  map_version INTEGER, answer_sig_json TEXT, example_task TEXT, verified_at TEXT, uses INTEGER DEFAULT 0,
  fails INTEGER DEFAULT 0, fixed_json TEXT, code TEXT, fingerprint_json TEXT, PRIMARY KEY(site, shape_key));
CREATE TABLE IF NOT EXISTS compiled(site TEXT, task_key TEXT, entry_json TEXT, map_version INTEGER, made_at TEXT,
  uses INTEGER DEFAULT 0, canary_ok INTEGER DEFAULT 0, canary_fail INTEGER DEFAULT 0, disabled INTEGER DEFAULT 0,
  PRIMARY KEY(site, task_key));
CREATE TABLE IF NOT EXISTS task_index(site TEXT, task_key TEXT, shape_key TEXT, params_json TEXT, map_version INTEGER,
  answer_sig_json TEXT, verified_at TEXT, PRIMARY KEY(site, task_key));
CREATE TABLE IF NOT EXISTS runs(id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY, tag TEXT, ts TEXT, task_id TEXT,
  row_json JSONB);
CREATE INDEX IF NOT EXISTS runs_tag ON runs(tag);
"""
# Primary keys and columns of the tables (upserts reset unlisted columns to their defaults, like INSERT OR REPLACE).
KEYS = {"versions": ("site", "version"), "active": ("site",), "scripts": ("site", "task_key"),
        "shapes": ("site", "shape_key"), "compiled": ("site", "task_key"), "task_index": ("site", "task_key")}
COLS = {t: tuple(v.split()) for t, v in {
    "versions": "site version parent status created_at sha map_json notes_json diff_json cost_usd",
    "active": "site version changed_at reason", "events": "ts site version event detail",
    "action_fts": "site version action doc", "page_fts": "site url visited label doc",
    "scripts": "site task_key path map_version verified_at code",
    "shapes": "site shape_key shape template slots_json path map_version answer_sig_json example_task verified_at "
              "uses fails fixed_json code fingerprint_json",
    "compiled": "site task_key entry_json map_version made_at uses canary_ok canary_fail disabled",
    "task_index": "site task_key shape_key params_json map_version answer_sig_json verified_at",
    "runs": "tag ts task_id row_json"}.items()}

PG_MIGRATIONS = (
    "ALTER TABLE scripts ADD COLUMN IF NOT EXISTS code TEXT",
    "ALTER TABLE shapes ADD COLUMN IF NOT EXISTS fixed_json TEXT",
    "ALTER TABLE shapes ADD COLUMN IF NOT EXISTS code TEXT",
    "ALTER TABLE shapes ADD COLUMN IF NOT EXISTS fingerprint_json TEXT",
    "ALTER TABLE shapes ADD COLUMN IF NOT EXISTS uses INTEGER DEFAULT 0",
    "ALTER TABLE shapes ADD COLUMN IF NOT EXISTS fails INTEGER DEFAULT 0",
    "ALTER TABLE compiled ADD COLUMN IF NOT EXISTS uses INTEGER DEFAULT 0",
    "ALTER TABLE compiled ADD COLUMN IF NOT EXISTS canary_ok INTEGER DEFAULT 0",
    "ALTER TABLE compiled ADD COLUMN IF NOT EXISTS canary_fail INTEGER DEFAULT 0",
    "ALTER TABLE compiled ADD COLUMN IF NOT EXISTS disabled INTEGER DEFAULT 0",
)


def validate_export_key(site: str) -> None:
    """Reject map keys that are unsafe as one export-directory path segment."""
    for part in str(site).split("#"):
        if (not part or ".." in part or "/" in part or "\\" in part or
                any(ord(ch) < 32 or ord(ch) == 127 for ch in part)):
            raise ValueError(f"unsafe map export path segment in {site!r}")


def atomic_write_text(path: Path, text: str, encoding: str = "utf-8") -> None:
    """Write a file atomically within its destination directory."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding=encoding) as fh:
            fh.write(text)
        os.replace(tmp, path)
    finally:
        try:
            os.remove(tmp)
        except FileNotFoundError:
            pass


def _close_sqlite(c) -> None:
    if isinstance(c, sqlite3.Connection):
        c.close()


@contextmanager
def _borrowed(c=None):
    """Yield a connection and close it deterministically only when it is an owned SQLite connection."""
    own = c is None
    c = conn() if own else c
    try:
        yield c
    finally:
        if own:
            _close_sqlite(c)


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
                    for q in PG_MIGRATIONS:
                        c.execute(q)
                _pg_ready.add(url)
    return c


def _sqlite(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(path)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA busy_timeout=10000")
    c.executescript(SCHEMA)
    # 20 Nov: slots fixed to one value (not reusable) are stored with the shape; 21 Nov: script source in the DB
    for q in ("ALTER TABLE shapes ADD COLUMN fixed_json TEXT", "ALTER TABLE shapes ADD COLUMN code TEXT",
              "ALTER TABLE scripts ADD COLUMN code TEXT", "ALTER TABLE shapes ADD COLUMN fingerprint_json TEXT"):
        try:
            c.execute(q)
        except sqlite3.OperationalError:
            pass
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
    own = c is None
    c = conn() if own else c
    try:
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
    finally:
        if own:
            _close_sqlite(c)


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


def fts_search(table: str, cols: str, site: str, query: str, k: int) -> list[tuple]:
    """Ranked full-text rows (*cols, bm25), best first (lower = better). query is FTS5 syntax as lookup._query writes it
    ('"word"* OR "word"'). Postgres: a GIN tsquery finds the site's candidate rows, then FTS5's own bm25 (whole-table
    statistics, k1 1.2, b 0.75) ranks them, so both backends put the same actions and pages in the prompt."""
    with _borrowed() as c:
        if not isinstance(c, PG):
            return c.execute(f"SELECT {cols}, bm25({table}) FROM {table} WHERE site=? AND {table} MATCH ? "
                             f"ORDER BY bm25({table}) LIMIT ?", (site, query, k)).fetchall()
        terms = re.findall(r'"(\w+)"(\*?)', query)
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


def local_script(path: str | None, code: str | None) -> str | None:
    """A path that exists on THIS machine and whose bytes match the stored source's SHA-256. A missing, stale or
    tampered file is replaced by a verified content-addressed copy in SCRIPT_CACHE. Without stored source there is
    nothing trustworthy to verify against, so the row is a cache miss."""
    if not path or not code:
        return None
    digest = hashlib.sha256(code.encode("utf-8")).hexdigest()

    def correct(file: Path) -> bool:
        try:
            return hashlib.sha256(file.read_bytes()).hexdigest() == digest
        except OSError:
            return False

    original = Path(path)
    if correct(original):
        return path
    name = re.split(r"[/\\]", path)[-1]
    f = SCRIPT_CACHE / f"{digest[:20]}_{name}"
    if not correct(f):
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_name(f"{f.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_bytes(code.encode("utf-8"))
        if hashlib.sha256(tmp.read_bytes()).hexdigest() != digest:
            with contextlib.suppress(OSError):
                tmp.unlink()
            raise RuntimeError(f"could not materialise script source for {path!r}")
        os.replace(tmp, f)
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


@_retry(unique=True)
def save(site: str, m: dict, parent: int | None, notes: list[str], cost: float, status="candidate") -> int:
    validate_export_key(site)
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
    out = EXPORT_PRIVATE if "#" in site else EXPORT  # signed-in maps hold personal data: never in maps/
    export_dir = site.replace(":", "%3A")
    atomic_write_text(out.joinpath(export_dir, f"v{v}.json"), json.dumps(m, indent=1))
    return v


def _map_conn(c, site: str, version: int) -> dict | None:
    r = c.execute("SELECT map_json FROM versions WHERE site=? AND version=?", (site, version)).fetchone()
    return json.loads(r[0]) if r else None


def get(site: str, version: int | None = None) -> dict | None:
    with _borrowed() as c:
        if version is None:
            r = c.execute("SELECT version FROM active WHERE site=?", (site,)).fetchone()
            if not r:
                return None
            version = r[0]
        return _map_conn(c, site, version)


def active_version(site: str) -> int | None:
    with _borrowed() as c:
        return _active_version_conn(c, site)


def _active_version_conn(c, site: str) -> int | None:
    r = c.execute("SELECT version FROM active WHERE site=?", (site,)).fetchone()
    return r[0] if r else None


def _reindex_with_conn(c, site: str, version: int, m: dict) -> None:
    from .actions import catalog
    from urllib.parse import unquote as _uq
    acts = [(site, version, a["name"], a["doc"]) for a in catalog({**m, "connectors": m.get("connectors", [])})]
    pages = []
    for p in m.get("pages", []):
        words = " ".join(re.split(r"[/_.\-]+", _uq(p["url"].split("://", 1)[-1])))
        pages.append((site, p["url"], 1, p["h1"] or p["title"],
                      " ".join([p["title"], p["h1"], " ".join(p["headings"]), words])))
    for li in m.get("links", []):
        words = " ".join(re.split(r"[/_.\-]+", _uq(li["url"].split("://", 1)[-1])))
        pages.append((site, li["url"], 0, " / ".join(li["texts"]), " ".join(li["texts"]) + " " + words))
    c.execute("DELETE FROM action_fts WHERE site=?", (site,))
    c.executemany("INSERT INTO action_fts(site, version, action, doc) VALUES(?,?,?,?)", acts)
    c.execute("DELETE FROM page_fts WHERE site=?", (site,))
    c.executemany("INSERT INTO page_fts(site, url, visited, label, doc) VALUES(?,?,?,?,?)", pages)


def _lock_activation(c, site: str) -> int | None:
    """Serialize activation for one site, then read its active row inside that serialization."""
    if isinstance(c, PG):
        c.execute("SELECT pg_advisory_xact_lock(hashtext(?))", (f"atlas-activate:{site}",))
        r = c.execute("SELECT version FROM active WHERE site=? FOR UPDATE", (site,)).fetchone()
    else:
        c.execute("BEGIN IMMEDIATE")
        r = c.execute("SELECT version FROM active WHERE site=?", (site,)).fetchone()
    return r[0] if r else None


@_retry(unique=True)
def save_look_candidate(site, prepare) -> int:
    """Merge discoveries into the site's single pending LOOK candidate without changing the active map."""
    validate_export_key(site)
    with tx() as c:
        parent = _lock_activation(c, site)
        pending = None
        rows = c.execute("SELECT version, parent, map_json FROM versions WHERE site=? AND status='candidate' "
                         "ORDER BY version DESC", (site,)).fetchall()
        for v, source, body in rows:
            candidate = json.loads(body)
            if candidate.get("look_discoveries") and v != parent:
                pending, parent, current = v, source, candidate
                break
        previous = _map_conn(c, site, parent) if parent is not None else None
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
        out = EXPORT_PRIVATE if "#" in site else EXPORT
        atomic_write_text(out.joinpath(site.replace(":", "%3A"), f"v{v}.json"), json.dumps(m, indent=1))
        return added


def pending_map(site: str) -> dict | None:
    with _borrowed() as c:
        r = c.execute("SELECT map_json FROM versions WHERE site=? AND status='candidate' "
                      "ORDER BY version DESC LIMIT 1", (site,)).fetchone()
        return json.loads(r[0]) if r else None


@_retry
def activate(site: str, version: int, reason: str = "verified"):
    with tx() as c:
        _lock_activation(c, site)
        m = _map_conn(c, site, version)
        if m is None:
            raise ValueError(f"no stored version {version} for {site}")
        c.execute("UPDATE versions SET status='retired' WHERE site=? AND version!=? AND status='active'",
                  (site, version))
        c.execute("UPDATE versions SET status='active' WHERE site=? AND version=?", (site, version))
        upsert(c, "active", {"site": site, "version": version, "changed_at": now(), "reason": reason})
        _event(c, site, version, "activated", reason)
        _reindex_with_conn(c, site, version, m)


@_retry
def rollback(site: str, to_version: int, reason: str = "manual rollback"):
    with tx() as c:
        prev = _lock_activation(c, site)
        m = _map_conn(c, site, to_version)
        if m is None:
            raise ValueError(f"no stored version {to_version} for {site}")
        if prev is not None and prev != to_version:
            c.execute("UPDATE versions SET status='rolled_back' WHERE site=? AND version=?", (site, prev))
        c.execute("UPDATE versions SET status='retired' WHERE site=? AND version!=? AND status='active'",
                  (site, to_version))
        c.execute("UPDATE versions SET status='active' WHERE site=? AND version=?", (site, to_version))
        upsert(c, "active", {"site": site, "version": to_version, "changed_at": now(), "reason": reason})
        _event(c, site, to_version, "rollback", f"from v{prev}: {reason}")
        _reindex_with_conn(c, site, to_version, m)


def versions(site: str) -> list[dict]:
    with _borrowed() as c:
        rows = c.execute("SELECT version, parent, status, created_at, sha, notes_json, diff_json, cost_usd FROM versions "
                         "WHERE site=? ORDER BY version", (site,)).fetchall()
    return [{"version": r[0], "parent": r[1], "status": r[2], "created_at": r[3], "sha": r[4],
             "n_notes": len(json.loads(r[5])), "diff": json.loads(r[6]), "cost_usd": r[7]} for r in rows]


def notes(site: str, version: int) -> list[str]:
    with _borrowed() as c:
        r = c.execute("SELECT notes_json FROM versions WHERE site=? AND version=?", (site, version)).fetchone()
    return json.loads(r[0]) if r else []


@_retry
def reindex(site: str, version: int):
    with tx() as c:
        m = _map_conn(c, site, version)
        if m is None:
            raise ValueError(f"no stored version {version} for {site}")
        _reindex_with_conn(c, site, version, m)


def _task_key(task_text: str) -> str:
    return " ".join(task_text.lower().split())


@_retry
def save_verified_script(site: str, task_text: str, path: str) -> None:
    """A model-written script that passed grounding + verification; the same task can re-run it with no model call."""
    with tx() as c:
        upsert(c, "scripts", {"site": site, "task_key": _task_key(task_text), "path": path,
                              "map_version": _active_version_conn(c, site), "verified_at": now(), "code": read_code(path)})


def verified_script(site: str, task_text: str) -> str | None:
    """Only scripts verified against the currently active map version are reused (a re-map invalidates them)."""
    with _borrowed() as c:
        r = c.execute("SELECT s.path, s.code FROM scripts s JOIN active a ON a.site=s.site AND a.version=s.map_version "
                      "WHERE s.site=? AND s.task_key=?", (site, _task_key(task_text))).fetchone()
    return r and local_script(r[0], r[1])


# --- reuse by task shape -------------------------------------------------------------------------------------------

def shape_key(shape: str, template: str | None, slots) -> str:
    """Same question kind on the same page template with the same slot names is one shape."""
    norm = " ".join((shape or "").lower().split())
    return hashlib.sha1(f"{template or ''}|{norm}|{','.join(sorted(slots))}".encode()).hexdigest()[:12]


@_retry
def save_shape(site: str, shape: str, template: str | None, slots: dict, path: str, answer_sig: dict,
               task_text: str, fixed: dict | None = None, fingerprint=None,
               live_verified: bool = False) -> str:
    """A verified, parameterised script. slots = {name: example value from the task that verified it};
    fixed = slots the script reads but that are not reusable, always passed with these values.
    fingerprint = DOM skeleton tokens of the script's entry page (drift preflight). live_verified =
    verified against the live site with no map (a moved host before any map exists): stored with a NULL
    map_version, so a later re-map does not invalidate it."""
    k = shape_key(shape, template, slots)
    with tx() as c:
        upsert(c, "shapes", {"site": site, "shape_key": k, "shape": shape, "template": template,
                             "slots_json": json.dumps(slots), "path": path,
                             "map_version": None if live_verified else _active_version_conn(c, site),
                             "answer_sig_json": json.dumps(answer_sig), "example_task": task_text,
                             "verified_at": now(), "uses": 0, "fails": 0, "fixed_json": json.dumps(fixed or {}),
                             "code": read_code(path),
                             "fingerprint_json": json.dumps(sorted(fingerprint)) if fingerprint else None})
    return k


def shapes_for(site: str) -> list[dict]:
    """Shapes verified against the ACTIVE map version (a re-map invalidates them, like exact-task scripts),
    plus shapes verified on the live site with no map (map_version IS NULL: moved-host saves).
    "path" is a local file (materialised from the stored source when the saved path is not on this machine)."""
    with _borrowed() as c:
        rows = c.execute("SELECT s.shape_key, s.shape, s.template, s.slots_json, s.path, s.answer_sig_json, s.example_task, "
                         "s.uses, s.fails, s.fixed_json, s.fingerprint_json, s.code FROM shapes s LEFT JOIN active a "
                         "ON a.site=s.site AND a.version=s.map_version WHERE s.site=? AND "
                         "(s.map_version IS NULL OR a.version IS NOT NULL) ORDER BY s.uses DESC, s.verified_at DESC",
                         (site,)).fetchall()
        out = [{"key": r[0], "shape": r[1], "template": r[2], "slots": json.loads(r[3]), "path": r[4],
                "answer_sig": json.loads(r[5] or "{}"), "example_task": r[6], "uses": r[7], "fails": r[8],
                "fixed": json.loads(r[9] or "{}"), "fingerprint": json.loads(r[10] or "null") or []} for r in rows]
        for s, r in zip(out, rows):  # verify existing files against the stored source before reusing them
            s["path"] = local_script(s["path"], r[11])
    return [s for s in out if s["path"] is not None]


@_retry
def shape_used(site: str, key: str, ok: bool) -> None:
    with tx() as c:
        c.execute(f"UPDATE shapes SET {'uses' if ok else 'fails'} = {'uses' if ok else 'fails'} + 1 "
                  "WHERE site=? AND shape_key=?", (site, key))


@_retry
def index_task(site: str, task_text: str, key: str, params: dict, answer_sig: dict) -> None:
    with tx() as c:
        upsert(c, "task_index", {"site": site, "task_key": _task_key(task_text), "shape_key": key,
                                 "params_json": json.dumps(params), "map_version": _active_version_conn(c, site),
                                 "answer_sig_json": json.dumps(answer_sig), "verified_at": now()})


def indexed_task(site: str, task_text: str) -> dict | None:
    """Exact repeat of a task answered before: its shape and slot values. Version validity is the
    shape's job (shapes_for): stale map-version shapes drop out, NULL-version (live-verified) ones
    survive a re-map."""
    with _borrowed() as c:
        r = c.execute("SELECT shape_key, params_json, answer_sig_json FROM task_index "
                      "WHERE site=? AND task_key=?", (site, _task_key(task_text))).fetchone()
    if not r:
        return None
    sh = next((s for s in shapes_for(site) if s["key"] == r[0]), None)
    return sh and {**sh, "params": json.loads(r[1]), "answer_sig": json.loads(r[2] or "{}") or sh["answer_sig"]}


def all_indexed() -> list[dict]:
    """Every indexed task on every site — the pool the cross-host intent lookup searches (drift.py)."""
    with _borrowed() as c:
        rows = c.execute("SELECT site, task_key, shape_key, params_json FROM task_index").fetchall()
    return [{"site": r[0], "task_key": r[1], "shape_key": r[2], "params": json.loads(r[3] or "{}")}
            for r in rows]


@_retry
def update_shape_template(site: str, key: str, template: str) -> None:
    """Fix 1: a verified replay landed on a different page kind — save the new fingerprint instead of
    re-flagging it as drift on every later replay."""
    with tx() as c:
        c.execute("UPDATE shapes SET template=? WHERE site=? AND shape_key=?", (template, site, key))
        _event(c, site, None, "fingerprint_drift", json.dumps({"shape": key, "template": template}))


@_retry
def update_shape_script(site: str, key: str, path: str, *, healed_task: str | None = None,
                        healed_sig: dict | None = None) -> None:
    """Fix 3: a verified patch replaced the saved script body; persist the healed answer signature and require
    sibling indexed tasks sharing this shape to re-verify before returning silently."""
    with tx() as c:
        if healed_sig is not None:
            c.execute("UPDATE shapes SET path=?, code=?, answer_sig_json=?, verified_at=? WHERE site=? AND shape_key=?",
                      (path, read_code(path), json.dumps(healed_sig), now(), site, key))
        else:
            c.execute("UPDATE shapes SET path=?, code=?, verified_at=? WHERE site=? AND shape_key=?",
                      (path, read_code(path), now(), site, key))
        healed_key = _task_key(healed_task) if healed_task else None
        rows = c.execute("SELECT task_key, answer_sig_json FROM task_index WHERE site=? AND shape_key=?",
                         (site, key)).fetchall()
        for tkey, sig_raw in rows:
            if healed_key and tkey == healed_key and healed_sig is not None:
                c.execute("UPDATE task_index SET answer_sig_json=?, verified_at=? WHERE site=? AND task_key=?",
                          (json.dumps(healed_sig), now(), site, tkey))
            else:
                sig = json.loads(sig_raw or "{}")
                fix = dict(sig.get("fix") or {})
                fix["verify_always"] = True
                sig["fix"] = fix
                c.execute("UPDATE task_index SET answer_sig_json=? WHERE site=? AND task_key=?",
                          (json.dumps(sig), site, tkey))
        _event(c, site, None, "script_patched", json.dumps({"shape": key, "path": path}))


@_retry
def save_compiled(site: str, task_text: str, entry: dict) -> None:
    with tx() as c:
        upsert(c, "compiled", {"site": site, "task_key": _task_key(task_text),
                               "entry_json": json.dumps(entry, ensure_ascii=False),
                               "map_version": _active_version_conn(c, site), "made_at": now()})


def compiled_for(site: str, task_text: str) -> dict | None:
    """An enabled HTTP replay for this exact task on the active map version."""
    with _borrowed() as c:
        r = c.execute("SELECT x.entry_json, x.uses FROM compiled x JOIN active a ON a.site=x.site AND a.version=x.map_version "
                      "WHERE x.site=? AND x.task_key=? AND x.disabled=0", (site, _task_key(task_text))).fetchone()
    return r and {**json.loads(r[0]), "uses": r[1]}


@_retry
def compiled_used(site: str, task_text: str, canary: bool | None = None) -> None:
    """canary None = plain use; True = canary agreed; False = canary disagreed (disables the row)."""
    col = {None: "uses = uses + 1", True: "uses = uses + 1, canary_ok = canary_ok + 1",
           False: "canary_fail = canary_fail + 1, disabled = 1"}[canary]
    with tx() as c:
        c.execute(f"UPDATE compiled SET {col} WHERE site=? AND task_key=?", (site, _task_key(task_text)))


# --- bench / eval rows ------------------------------------------------------------------------------------------------

def _runs_conn():
    """Run rows go to the shared DB whenever ATLAS_DB_URL is set, even while a bench works on a SQLite copy."""
    return _pg(DB_URL) if DB_URL else _sqlite(DB)


@_retry
def log_run(tag: str, row: dict) -> None:
    """One bench result row (any JSON-able dict) under a run tag."""
    c = _runs_conn()
    try:
        with tx(c):
            c.execute(f"INSERT INTO runs(tag, ts, task_id, row_json) VALUES (?,?,?,{'?::jsonb' if isinstance(c, PG) else '?'})",
                      (tag, str(row.get("ts") or now()), row.get("task_id") or row.get("id"),
                       json.dumps(row, ensure_ascii=False, default=str)))
    finally:
        _close_sqlite(c)


def log_run_opt_in(row: dict) -> None:
    """Benches call this after writing a JSONL row: a no-op unless ATLAS_RUN_TAG is set."""
    if os.environ.get("ATLAS_RUN_TAG"):
        log_run(os.environ["ATLAS_RUN_TAG"], row)


def runs(tag: str) -> list[dict]:
    c = _runs_conn()
    try:
        rows = c.execute("SELECT row_json FROM runs WHERE tag=? ORDER BY id", (tag,)).fetchall()
        return [r[0] if isinstance(r[0], dict) else json.loads(r[0]) for r in rows]
    finally:
        _close_sqlite(c)
