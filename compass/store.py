"""Unified local SQLite store for Compass v1.

Stores ONLY navigation/extraction methods (parameterised skills, exact-goal pointers,
and anonymized run statistics). Never stores extracted answers or sensitive page data.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from atlas.compass.pageweb import registrable, squash

STORE_VERSION = 1

_STOPWORDS = frozenset({
    "the", "and", "for", "with", "from", "that", "this", "into", "onto", "over", "under", "about", "using",
    "open", "page", "pages", "site", "website", "return", "json", "keys", "key", "only", "exact", "exactly",
    "report", "give", "find", "list", "count", "number", "string", "integer", "boolean", "text", "shown",
    "table", "rows", "row", "section", "heading", "title", "name", "names", "value", "values", "first",
    "second", "last", "final", "full", "main", "start", "then", "also", "both", "each", "not", "all",
    "any", "are", "was", "were", "has", "have", "its", "their", "your", "our", "you", "http", "https", "www",
    "com", "org", "net", "gov", "edu", "html", "htm", "php", "index", "home", "read", "copy", "use",
    "search", "results", "result", "entry", "entries", "data", "information", "details", "summary", "view",
    "what", "which", "where", "when", "currently", "right", "now", "just", "reply", "output", "verbatim",
})


def default_db_path() -> Path:
    env = os.environ.get("COMPASS_DB", "").strip()
    if env:
        return Path(env)
    return Path.home() / ".compass" / "compass.db"


def _tokens(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]{2,}", (text or "").lower()) if w not in _STOPWORDS}


def _domain_stems(sites: list[str] | set[str]) -> list[str]:
    stems: list[str] = []
    for s in sites:
        host = (s or "").lower().strip(".")
        if not host:
            continue
        stem = host.split(".")[0]
        if len(stem) >= 2 and stem not in stems:
            stems.append(stem)
        if "-" in stem:
            spaced = stem.replace("-", " ")
            if spaced not in stems:
                stems.append(spaced)
    return stems


def _site_of_url(url: str) -> str:
    if not url:
        return ""
    host = (urlsplit(url).hostname or "").lower()
    return registrable(host) if host else ""


def page_in(url: str) -> str:
    """The part after # where it says which page of the site it is ("#/west"), not a place on the page ("#prices")."""
    part = urlsplit((url or "").strip()).fragment
    return "#" + part if part[:1] in ("/", "!") else ""


def goal_key(task: str, start_url: str = "", commit_approved: bool = False) -> str:
    norm_url = ((start_url or "").strip().split("#", 1)[0].rstrip("/") + page_in(start_url)).rstrip("/")
    payload = [STORE_VERSION, squash(task), norm_url, bool(commit_approved)]
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode("utf-8")).hexdigest()[:32]


def hash_answer(value: Any, *, salt: str = "") -> str:
    """Salted one-way SHA-256 fingerprint of a normalized answer (for sibling entity-leak checks without storing answers)."""
    def _norm(v: Any) -> Any:
        if isinstance(v, dict):
            return {str(k): _norm(val) for k, val in sorted(v.items())}
        if isinstance(v, (list, tuple)):
            return [_norm(x) for x in v]
        if isinstance(v, bool) or v is None:
            return v
        if isinstance(v, (int, float)):
            return round(float(v), 6)
        return squash(str(v)).casefold()

    raw = (salt + "|" + json.dumps(_norm(value), ensure_ascii=False, sort_keys=True)).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


class CompassStore:
    """Thread-safe local SQLite store for Compass v1 skills, pointers, and run stats."""

    def __init__(self, path: str | os.PathLike | None = None):
        self.path = Path(path) if path is not None else default_db_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS skills (
                    skill_id TEXT PRIMARY KEY,
                    version INTEGER NOT NULL DEFAULT 1,
                    primary_site TEXT NOT NULL,
                    sites_json TEXT NOT NULL,
                    aliases_json TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    reading TEXT NOT NULL DEFAULT '',
                    program TEXT NOT NULL,
                    has_params INTEGER NOT NULL DEFAULT 0,
                    example_params_json TEXT NOT NULL,
                    params_schema_json TEXT NOT NULL,
                    output_keys_json TEXT NOT NULL,
                    output_types_json TEXT NOT NULL,
                    example_answer_hash TEXT NOT NULL DEFAULT '',
                    answer_salt TEXT NOT NULL DEFAULT '',
                    start_url TEXT NOT NULL DEFAULT '',
                    param_on_page_json TEXT NOT NULL DEFAULT '{}',
                    urls_json TEXT NOT NULL,
                    wait_for_json TEXT NOT NULL,
                    needs_browser_json TEXT NOT NULL,
                    templates_json TEXT NOT NULL DEFAULT '[]',
                    uses INTEGER NOT NULL DEFAULT 0,
                    failures INTEGER NOT NULL DEFAULT 0,
                    saved_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_skills_site ON skills(primary_site);

                CREATE TABLE IF NOT EXISTS exact_pointers (
                    goal_key TEXT PRIMARY KEY,
                    skill_id TEXT NOT NULL,
                    params_json TEXT NOT NULL,
                    key_map_json TEXT NOT NULL,
                    format_rules_json TEXT NOT NULL,
                    select_keys_json TEXT NOT NULL,
                    unwrap_key TEXT NOT NULL DEFAULT '',
                    urls_json TEXT NOT NULL,
                    wait_for_json TEXT NOT NULL,
                    needs_browser_json TEXT NOT NULL,
                    sites_json TEXT NOT NULL,
                    stop_reason TEXT NOT NULL DEFAULT '',
                    saved_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS action_skills (
                    skill_id TEXT PRIMARY KEY,
                    site TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    body_json TEXT NOT NULL,
                    uses INTEGER NOT NULL DEFAULT 0,
                    failures INTEGER NOT NULL DEFAULT 0,
                    saved_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_action_skills_site ON action_skills(site);

                CREATE TABLE IF NOT EXISTS action_pointers (
                    goal_key TEXT PRIMARY KEY,
                    skill_id TEXT NOT NULL,
                    spans_json TEXT NOT NULL,
                    saved_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS action_again (
                    goal_key TEXT PRIMARY KEY,
                    site TEXT NOT NULL,
                    body_json TEXT NOT NULL,
                    failures INTEGER NOT NULL DEFAULT 0,
                    saved_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS action_stuck (
                    site TEXT NOT NULL,
                    shape TEXT NOT NULL,
                    times INTEGER NOT NULL DEFAULT 1,
                    saved_at REAL NOT NULL,
                    PRIMARY KEY (site, shape)
                );

                CREATE TABLE IF NOT EXISTS runs (
                    run_id TEXT PRIMARY KEY,
                    site TEXT NOT NULL,
                    source TEXT NOT NULL,
                    status TEXT NOT NULL,
                    reused INTEGER NOT NULL DEFAULT 0,
                    learned INTEGER NOT NULL DEFAULT 0,
                    elapsed_s REAL NOT NULL,
                    model_calls INTEGER NOT NULL DEFAULT 0,
                    usd REAL NOT NULL DEFAULT 0.0,
                    created_at REAL NOT NULL
                );
                """
            )
            self._conn.commit()
            cols = {r[1] for r in self._conn.execute("PRAGMA table_info(skills)").fetchall()}
            for col_name, col_def in (
                ("templates_json", "TEXT NOT NULL DEFAULT '[]'"),
                ("answer_salt", "TEXT NOT NULL DEFAULT ''"),
                ("start_url", "TEXT NOT NULL DEFAULT ''"),
            ):
                if col_name not in cols:
                    self._conn.execute(f"ALTER TABLE skills ADD COLUMN {col_name} {col_def}")
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ---- Exact goal pointers (no answers stored) ---------------------------------------------------------------

    def load_pointer(self, key: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM exact_pointers WHERE goal_key = ?", (key,)).fetchone()
        if row is None:
            return None
        return {
            "goal_key": row["goal_key"],
            "skill_id": row["skill_id"],
            "params": json.loads(row["params_json"]),
            "key_map": json.loads(row["key_map_json"]),
            "format_rules": json.loads(row["format_rules_json"]),
            "select_keys": json.loads(row["select_keys_json"]),
            "unwrap_key": row["unwrap_key"],
            "urls": json.loads(row["urls_json"]),
            "wait_for": json.loads(row["wait_for_json"]),
            "needs_browser": json.loads(row["needs_browser_json"]),
            "sites": json.loads(row["sites_json"]),
            "stop_reason": row["stop_reason"],
            "saved_at": row["saved_at"],
        }

    def save_pointer(
        self,
        key: str,
        *,
        skill_id: str,
        params: dict[str, Any] | None = None,
        key_map: dict[str, str] | None = None,
        format_rules: dict[str, str] | None = None,
        select_keys: list[str] | None = None,
        unwrap_key: str = "",
        urls: list[str] | None = None,
        wait_for: dict[str, str] | None = None,
        needs_browser: list[str] | None = None,
        sites: list[str] | None = None,
        stop_reason: str = "",
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO exact_pointers (
                    goal_key, skill_id, params_json, key_map_json, format_rules_json,
                    select_keys_json, unwrap_key, urls_json, wait_for_json, needs_browser_json,
                    sites_json, stop_reason, saved_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(goal_key) DO UPDATE SET
                    skill_id=excluded.skill_id,
                    params_json=excluded.params_json,
                    key_map_json=excluded.key_map_json,
                    format_rules_json=excluded.format_rules_json,
                    select_keys_json=excluded.select_keys_json,
                    unwrap_key=excluded.unwrap_key,
                    urls_json=excluded.urls_json,
                    wait_for_json=excluded.wait_for_json,
                    needs_browser_json=excluded.needs_browser_json,
                    sites_json=excluded.sites_json,
                    stop_reason=excluded.stop_reason,
                    saved_at=excluded.saved_at
                """,
                (
                    key,
                    skill_id,
                    json.dumps(params or {}, ensure_ascii=False),
                    json.dumps(key_map or {}, ensure_ascii=False),
                    json.dumps(format_rules or {}, ensure_ascii=False),
                    json.dumps(select_keys or [], ensure_ascii=False),
                    unwrap_key or "",
                    json.dumps(urls or [], ensure_ascii=False),
                    json.dumps(wait_for or {}, ensure_ascii=False),
                    json.dumps(needs_browser or [], ensure_ascii=False),
                    json.dumps(sites or [], ensure_ascii=False),
                    stop_reason or "",
                    time.time(),
                ),
            )
            self._conn.commit()

    # ---- Parameterised site skills (no answers stored) ---------------------------------------------------------

    def _row_to_skill(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "skill_id": row["skill_id"],
            "version": int(row["version"]),
            "primary_site": row["primary_site"],
            "sites": json.loads(row["sites_json"]),
            "site_aliases": json.loads(row["aliases_json"]),
            "summary": row["summary"],
            "reading": row["reading"],
            "program": row["program"],
            "has_params": bool(row["has_params"]),
            "example_params": json.loads(row["example_params_json"]),
            "params_schema": json.loads(row["params_schema_json"]),
            "output_keys": json.loads(row["output_keys_json"]),
            "output_types": json.loads(row["output_types_json"]),
            "example_answer_hash": row["example_answer_hash"],
            "answer_salt": row["answer_salt"] if "answer_salt" in row.keys() else "",
            "start_url": row["start_url"] if "start_url" in row.keys() else "",
            "param_on_page": json.loads(row["param_on_page_json"]),
            "urls": json.loads(row["urls_json"]),
            "wait_for": json.loads(row["wait_for_json"]),
            "needs_browser": json.loads(row["needs_browser_json"]),
            "templates": json.loads(row["templates_json"]) if "templates_json" in row.keys() else [],
            "uses": int(row["uses"]),
            "failures": int(row["failures"]),
            "saved_at": float(row["saved_at"]),
        }

    def save_skill(self, skill: dict[str, Any]) -> None:
        skill_id = str(skill.get("skill_id") or "").strip()
        if not skill_id:
            return
        sites = list(dict.fromkeys(s for s in (skill.get("sites") or []) if s))
        primary = str(skill.get("primary_site") or (sites[0] if sites else "_general"))
        with self._lock:
            existing = self._conn.execute(
                "SELECT version, uses, templates_json FROM skills WHERE skill_id = ?", (skill_id,)
            ).fetchone()
            version = (int(existing["version"]) + 1) if existing else 1
            uses = int(existing["uses"]) if existing else 0
            old_templates = json.loads(existing["templates_json"]) if existing and existing["templates_json"] else []
            merged_templates = list(dict.fromkeys([*old_templates, *(skill.get("templates") or [])]))[:20]
            self._conn.execute(
                """
                INSERT INTO skills (
                    skill_id, version, primary_site, sites_json, aliases_json, summary, reading,
                    program, has_params, example_params_json, params_schema_json,
                    output_keys_json, output_types_json, example_answer_hash, answer_salt, start_url,
                    param_on_page_json, urls_json, wait_for_json, needs_browser_json, templates_json,
                    uses, failures, saved_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(skill_id) DO UPDATE SET
                    version=excluded.version,
                    primary_site=excluded.primary_site,
                    sites_json=excluded.sites_json,
                    aliases_json=excluded.aliases_json,
                    summary=excluded.summary,
                    reading=excluded.reading,
                    program=excluded.program,
                    has_params=excluded.has_params,
                    example_params_json=excluded.example_params_json,
                    params_schema_json=excluded.params_schema_json,
                    output_keys_json=excluded.output_keys_json,
                    output_types_json=excluded.output_types_json,
                    example_answer_hash=excluded.example_answer_hash,
                    answer_salt=excluded.answer_salt,
                    start_url=excluded.start_url,
                    param_on_page_json=excluded.param_on_page_json,
                    urls_json=excluded.urls_json,
                    wait_for_json=excluded.wait_for_json,
                    needs_browser_json=excluded.needs_browser_json,
                    templates_json=excluded.templates_json,
                    failures=0,
                    saved_at=excluded.saved_at
                """,
                (
                    skill_id,
                    version,
                    primary,
                    json.dumps(sites, ensure_ascii=False),
                    json.dumps(skill.get("site_aliases") or [], ensure_ascii=False),
                    str(skill.get("summary") or "")[:300],
                    str(skill.get("reading") or "")[:300],
                    str(skill.get("program") or ""),
                    1 if skill.get("has_params") else 0,
                    json.dumps(skill.get("example_params") or {}, ensure_ascii=False),
                    json.dumps(skill.get("params_schema") or {}, ensure_ascii=False),
                    json.dumps(skill.get("output_keys") or [], ensure_ascii=False),
                    json.dumps(skill.get("output_types") or {}, ensure_ascii=False),
                    str(skill.get("example_answer_hash") or ""),
                    str(skill.get("answer_salt") or ""),
                    str(skill.get("start_url") or ""),
                    json.dumps(skill.get("param_on_page") or {}, ensure_ascii=False),
                    json.dumps(skill.get("urls") or [], ensure_ascii=False),
                    json.dumps(skill.get("wait_for") or {}, ensure_ascii=False),
                    json.dumps(skill.get("needs_browser") or [], ensure_ascii=False),
                    json.dumps(merged_templates, ensure_ascii=False),
                    uses,
                    0,
                    float(skill.get("saved_at") or time.time()),
                ),
            )
            self._conn.commit()

    def add_skill_template(self, skill_id: str, template_regex: str) -> None:
        if not skill_id or not template_regex:
            return
        with self._lock:
            row = self._conn.execute("SELECT templates_json FROM skills WHERE skill_id = ?", (skill_id,)).fetchone()
            if row is None:
                return
            existing = json.loads(row["templates_json"]) if row["templates_json"] else []
            if template_regex not in existing:
                existing = (existing + [template_regex])[-20:]
                self._conn.execute(
                    "UPDATE skills SET templates_json = ? WHERE skill_id = ?",
                    (json.dumps(existing, ensure_ascii=False), skill_id),
                )
                self._conn.commit()

    def load_skill(self, skill_id: str) -> dict[str, Any] | None:
        if not skill_id:
            return None
        with self._lock:
            row = self._conn.execute("SELECT * FROM skills WHERE skill_id = ?", (skill_id,)).fetchone()
        return self._row_to_skill(row) if row is not None else None

    def mark_skill_used(self, skill_id: str) -> None:
        if not skill_id:
            return
        with self._lock:
            self._conn.execute("UPDATE skills SET uses = uses + 1 WHERE skill_id = ?", (skill_id,))
            self._conn.commit()

    def mark_skill_failure(self, skill_id: str) -> None:
        if not skill_id:
            return
        with self._lock:
            self._conn.execute("UPDATE skills SET failures = failures + 1 WHERE skill_id = ?", (skill_id,))
            self._conn.commit()

    def all_skills(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM skills ORDER BY saved_at DESC").fetchall()
        return [self._row_to_skill(r) for r in rows]

    def candidates(
        self,
        task: str,
        sites: set[str],
        *,
        start_url: str = "",
        most: int = 8,
    ) -> list[dict[str, Any]]:
        """Rank saved per-site skills relevant to (task, start_url, sites)."""
        all_sk = self.all_skills()
        if not all_sk:
            return []
        target_sites = set(sites)
        if start_url:
            s = _site_of_url(start_url)
            if s:
                target_sites.add(s)

        goal_low = squash(task).lower()
        goal_toks = _tokens(goal_low)
        scored: list[tuple[float, float, dict[str, Any]]] = []
        for sk in all_sk:
            sk_sites = set(sk.get("sites") or [])
            score = 0.0
            if target_sites and (target_sites & sk_sites):
                score += 100.0
            for alias in sk.get("site_aliases") or []:
                al = str(alias).lower().strip()
                if len(al) < 3:
                    continue
                if " " in al:
                    if al in goal_low:
                        score += 35.0
                else:
                    if re.search(rf"(?<![a-z0-9]){re.escape(al)}(?![a-z0-9])", goal_low):
                        score += 40.0 if al in _domain_stems(sk_sites) else 15.0
            sk_toks = _tokens(
                " ".join([
                    sk.get("summary") or "",
                    sk.get("reading") or "",
                    " ".join(sk.get("output_keys") or []),
                    " ".join(sk.get("params_schema", {}).keys()),
                    " ".join(sk.get("site_aliases") or []),
                ])
            )
            overlap = len(goal_toks & sk_toks)
            if score > 0:
                score += min(30.0, overlap * 3.0)
            elif overlap >= 5:
                score += overlap * 3.0
            if score >= 18.0:
                fail_pen = -5.0 * min(4, int(sk.get("failures") or 0))
                use_bonus = min(6.0, int(sk.get("uses") or 0) * 0.5)
                tie = (1.0 if sk.get("has_params") else 0.0) + float(sk.get("saved_at") or 0.0) * 1e-12
                scored.append((score + fail_pen + use_bonus, tie, sk))
        scored.sort(key=lambda x: (-x[0], -x[1]))
        return [sk for _, _, sk in scored[:most]]

    def for_sites(self, sites: set[str], most: int = 2) -> list[dict[str, Any]]:
        """Return up to `most` recent skills for these sites to hint cold solves."""
        found = [sk for sk in self.all_skills() if sites & set(sk.get("sites") or [])]
        return found[:most]

    # ---- Run telemetry & savings stats (no answers or task text stored) ----------------------------------------

    # ---- Action routes (steps and checks only: no typed secrets, no answers) -------------------------------------

    def save_action_skill(self, skill: dict[str, Any], *, replaces: str = "") -> None:
        with self._lock:
            if replaces and replaces != skill["skill_id"]:
                self._conn.execute("DELETE FROM action_skills WHERE skill_id = ?", (replaces,))
                self._conn.execute("UPDATE action_pointers SET skill_id = ? WHERE skill_id = ?", (skill["skill_id"], replaces))
            self._conn.execute(
                """
                INSERT INTO action_skills (skill_id, site, summary, body_json, saved_at) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(skill_id) DO UPDATE SET body_json = excluded.body_json, summary = excluded.summary,
                    saved_at = excluded.saved_at, failures = 0
                """,
                (skill["skill_id"], skill["site"], skill["summary"], json.dumps(skill, ensure_ascii=False), time.time()),
            )
            self._conn.commit()

    def load_action_skill(self, skill_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT body_json FROM action_skills WHERE skill_id = ?", (skill_id,)).fetchone()
        return json.loads(row["body_json"]) if row else None

    def action_skills_for_site(self, site: str, most: int = 500) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT body_json FROM action_skills WHERE site = ? ORDER BY failures > 1, uses DESC, saved_at DESC LIMIT ?", (site, most)
            ).fetchall()
        return [json.loads(r["body_json"]) for r in rows]

    def all_action_skills(self) -> list[dict[str, Any]]:
        """Every saved route with how often it was used, the newest first."""
        with self._lock:
            rows = self._conn.execute("SELECT * FROM action_skills ORDER BY site, saved_at DESC").fetchall()
        return [{**json.loads(r["body_json"]), "uses": r["uses"], "failures": r["failures"], "saved_at": r["saved_at"]} for r in rows]

    def forget(self, skill_id: str = "", site: str = "") -> int:
        """Delete one saved skill or route, or all of a site's, with the tasks that led to them. Says how many."""
        gone = 0
        with self._lock:
            for table, pointers, where in (("skills", "exact_pointers", "primary_site"), ("action_skills", "action_pointers", "site")):
                ids = [r["skill_id"] for r in self._conn.execute(
                    f"SELECT skill_id FROM {table} WHERE {'skill_id' if skill_id else where} = ?", (skill_id or site,)).fetchall()]
                for one in ids:
                    self._conn.execute(f"DELETE FROM {pointers} WHERE skill_id = ?", (one,))
                    self._conn.execute(f"DELETE FROM {table} WHERE skill_id = ?", (one,))
                gone += len(ids)
            if site and not skill_id:
                gone += self._conn.execute("DELETE FROM action_again WHERE site = ?", (site,)).rowcount
            self._conn.commit()
        return gone

    def save_again(self, key: str, site: str, body: dict[str, Any]) -> None:
        """How to repeat this very task while its pages stay as they are (see compass/again.py)."""
        with self._lock:
            self._conn.execute("INSERT INTO action_again (goal_key, site, body_json, saved_at) VALUES (?, ?, ?, ?) "
                               "ON CONFLICT(goal_key) DO UPDATE SET body_json = excluded.body_json, saved_at = excluded.saved_at",
                               (key, site, json.dumps(body, ensure_ascii=False), time.time()))
            self._conn.commit()

    def load_again(self, key: str) -> dict[str, Any] | None:
        """None too for a task whose pages were others three times in a row: they never stay the same."""
        with self._lock:
            row = self._conn.execute("SELECT body_json FROM action_again WHERE goal_key = ? AND failures < 3", (key,)).fetchone()
        return json.loads(row["body_json"]) if row else None

    def mark_again(self, key: str, ok: bool) -> None:
        with self._lock:
            self._conn.execute("UPDATE action_again SET failures = CASE WHEN ? THEN 0 ELSE failures + 1 END WHERE goal_key = ?", (ok, key))
            self._conn.commit()

    def action_skill_works(self, skill_id: str) -> bool:
        """Has this route worked before, and not failed twice in a row since?"""
        with self._lock:
            row = self._conn.execute("SELECT uses, failures FROM action_skills WHERE skill_id = ?", (skill_id,)).fetchone()
        return bool(row) and row["uses"] > 0 and row["failures"] < 2

    def mark_action_skill(self, skill_id: str, ok: bool) -> None:
        """``failures`` counts those in a row: a route that worked since then is a working route."""
        done = "uses = uses + 1, failures = 0" if ok else "failures = failures + 1"
        with self._lock:
            self._conn.execute(f"UPDATE action_skills SET {done} WHERE skill_id = ?", (skill_id,))
            self._conn.commit()

    def save_action_pointer(self, key: str, skill_id: str, spans: dict[str, list[int]]) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO action_pointers (goal_key, skill_id, spans_json, saved_at) VALUES (?, ?, ?, ?)",
                (key, skill_id, json.dumps(spans), time.time()),
            )
            self._conn.commit()

    @staticmethod
    def _stuck_shape(task: str, start_url: str) -> list[str]:
        """The task's words as short hashes (its text is never stored), with the start path first."""
        words = sorted(set(re.findall(r"[^\W\d_]{2,}", re.sub(r"https?://\S+", " ", task).casefold())))
        path = urlsplit(start_url).path.rstrip("/")
        return [hashlib.sha256(x.encode()).hexdigest()[:10] for x in (path, *words)]

    def save_stuck(self, site: str, task: str, start_url: str) -> None:
        """Compass could not finish this kind of task here and Browser Use could."""
        with self._lock:
            self._conn.execute(
                "INSERT INTO action_stuck (site, shape, times, saved_at) VALUES (?, ?, 1, ?) "
                "ON CONFLICT(site, shape) DO UPDATE SET times = times + 1, saved_at = excluded.saved_at",
                (site, json.dumps(self._stuck_shape(task, start_url)), time.time()))
            self._conn.commit()

    def stuck_before(self, site: str, task: str, start_url: str) -> bool:
        """Was it a task like this one (same start, most words shared)? Forgotten after a day, or a week if it recurred."""
        path, *words = self._stuck_shape(task, start_url)
        with self._lock:
            rows = self._conn.execute("SELECT shape, times, saved_at FROM action_stuck WHERE site = ?", (site,)).fetchall()
        for r in rows:
            p, *had = json.loads(r["shape"])
            alike = len(set(words) & set(had)) / max(1, len(set(words) | set(had)))
            if p == path and alike >= 0.7 and time.time() - r["saved_at"] < 86400 * (7 if r["times"] > 1 else 1):
                return True
        return False

    def load_action_pointer(self, key: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT skill_id, spans_json FROM action_pointers WHERE goal_key = ?", (key,)).fetchone()
        return {"skill_id": row["skill_id"], "spans": json.loads(row["spans_json"])} if row else None

    def record_run(
        self,
        *,
        site: str,
        source: str,
        status: str,
        reused: bool,
        learned: bool,
        elapsed_s: float,
        model_calls: int,
        usd: float,
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO runs (run_id, site, source, status, reused, learned, elapsed_s, model_calls, usd, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    uuid.uuid4().hex[:16],
                    site or "",
                    source,
                    status,
                    1 if reused else 0,
                    1 if learned else 0,
                    round(float(elapsed_s), 4),
                    int(model_calls),
                    round(float(usd), 6),
                    time.time(),
                ),
            )
            self._conn.commit()

    def stats(self) -> dict[str, Any]:
        """Compute concise usage & savings statistics."""
        with self._lock:
            rows = self._conn.execute("SELECT * FROM runs").fetchall()
            skills_count = int(self._conn.execute(
                "SELECT (SELECT COUNT(*) FROM skills) + (SELECT COUNT(*) FROM action_skills)"
            ).fetchone()[0])
            sites_count = int(self._conn.execute(
                "SELECT COUNT(*) FROM ("
                "SELECT primary_site AS site FROM skills WHERE primary_site != '' "
                "UNION SELECT site FROM action_skills WHERE site != '')"
            ).fetchone()[0])

        total = len(rows)
        reused_rows = [r for r in rows if r["reused"]]
        cold_rows = [r for r in rows if not r["reused"] and r["status"] in ("verified", "fallback")]
        fallback_rows = [r for r in rows if r["source"] == "browser_use_fallback"]
        unsure_rows = [r for r in rows if r["status"] == "unsure"]

        by_source: dict[str, int] = {}
        for r in rows:
            by_source[r["source"]] = by_source.get(r["source"], 0) + 1

        # Baseline cold cost/time derived from observed non-reused runs (or typical Browser Use baseline 15s / $0.012).
        baseline_s = (sum(float(r["elapsed_s"]) for r in cold_rows) / len(cold_rows)) if cold_rows else 15.0
        baseline_usd = (sum(float(r["usd"]) for r in cold_rows) / len(cold_rows)) if cold_rows else 0.012

        reuse_s_total = sum(float(r["elapsed_s"]) for r in reused_rows)
        reuse_usd_total = sum(float(r["usd"]) for r in reused_rows)
        est_time_saved_s = max(0.0, len(reused_rows) * baseline_s - reuse_s_total)
        est_usd_saved = max(0.0, len(reused_rows) * baseline_usd - reuse_usd_total)

        return {
            "db_path": str(self.path),
            "skills_learned": skills_count,
            "sites_known": sites_count,
            "total_runs": total,
            "reuse_hits": len(reused_rows),
            "reuse_rate": round(len(reused_rows) / total, 4) if total else 0.0,
            "fallback_runs": len(fallback_rows),
            "unsure_runs": len(unsure_rows),
            "by_source": by_source,
            "total_usd": round(sum(float(r["usd"]) for r in rows), 6),
            "avg_reuse_s": round(reuse_s_total / len(reused_rows), 2) if reused_rows else 0.0,
            "avg_cold_s": round(baseline_s, 2) if cold_rows else 0.0,
            "est_time_saved_s": round(est_time_saved_s, 2),
            "est_usd_saved": round(est_usd_saved, 6),
        }

    def reset_stats(self) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM runs")
            self._conn.commit()
