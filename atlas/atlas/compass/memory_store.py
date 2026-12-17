"""Local memory for Compass: versioned site maps, skills, traces, and failures.

The store is a SQLite file. A hosted backend can implement the same methods later.
Nothing in this module opens a network connection or reads an API key.
"""
from __future__ import annotations

import json
import math
import re
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any

_TOKEN = re.compile(r"[a-z0-9]{3,}")
# Words that show up in almost every task sentence. They do not identify a skill.
_STOP = frozenset({
    "the", "and", "for", "that", "this", "with", "from", "your", "have", "what", "when",
    "where", "which", "using", "only", "into", "over", "under", "about", "after", "before",
    "their", "there", "these", "those", "than", "then", "them", "they", "were", "been",
    "each", "such", "also", "just", "like", "more", "most", "some", "same", "other",
    "does", "did", "will", "would", "could", "should", "shall", "return", "json", "keys",
    "page", "open", "site", "https", "http", "www", "com", "org", "one", "not", "are",
    "was", "has", "its", "but", "you", "all", "any", "can", "how", "who", "whose",
})


def tokens(text: str) -> set[str]:
    """Identifying words in a question or a skill intent."""
    return {word for word in _TOKEN.findall((text or "").casefold()) if word not in _STOP}


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _loads(value: str | None, default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return default


class MemoryStore:
    """Versioned per-site memory. Reads return records; they never invent an answer."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            self._db.executescript(
                """
                CREATE TABLE IF NOT EXISTS skills (
                    skill_id TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    site TEXT NOT NULL,
                    name TEXT NOT NULL,
                    intent TEXT NOT NULL,
                    inputs_json TEXT NOT NULL,
                    steps_json TEXT NOT NULL,
                    check_json TEXT NOT NULL,
                    provenance_json TEXT NOT NULL,
                    content_hash TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    PRIMARY KEY (skill_id, version)
                );
                CREATE TABLE IF NOT EXISTS skill_checks (
                    skill_id TEXT PRIMARY KEY,
                    last_status TEXT NOT NULL,
                    observed_hash TEXT NOT NULL,
                    checked_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS maps (
                    site TEXT NOT NULL,
                    url TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    body_json TEXT NOT NULL,
                    content_hash TEXT NOT NULL,
                    provenance_json TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    PRIMARY KEY (site, url, version)
                );
                CREATE TABLE IF NOT EXISTS map_seen (
                    site TEXT NOT NULL,
                    url TEXT NOT NULL,
                    content_hash TEXT NOT NULL,
                    seen_at REAL NOT NULL,
                    PRIMARY KEY (site, url)
                );
                CREATE TABLE IF NOT EXISTS traces (
                    trace_id TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    body_json TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS failures (
                    failure_id TEXT PRIMARY KEY,
                    site TEXT NOT NULL,
                    intent TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    body_json TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                """
            )
            self._db.commit()

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def save_skill(
        self,
        *,
        site: str,
        name: str,
        intent: str,
        inputs: list[dict[str, Any]],
        steps: list[dict[str, Any]],
        check: dict[str, Any],
        provenance: dict[str, Any],
        content_hash: str,
        skill_id: str | None = None,
    ) -> dict[str, Any]:
        """Append a version. Passing a skill_id keeps history for that skill."""
        skill_id = skill_id or uuid.uuid4().hex
        with self._lock:
            row = self._db.execute(
                "SELECT COALESCE(MAX(version), 0) AS v FROM skills WHERE skill_id = ?",
                (skill_id,),
            ).fetchone()
            version = int(row["v"]) + 1
            created = time.time()
            self._db.execute(
                """INSERT INTO skills (skill_id, version, site, name, intent, inputs_json, steps_json,
                   check_json, provenance_json, content_hash, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (skill_id, version, site, name, intent, _dumps(inputs), _dumps(steps), _dumps(check),
                 _dumps(provenance), content_hash, created),
            )
            self._db.commit()
        return self.skill(skill_id, version)  # type: ignore[return-value]

    def skill(self, skill_id: str, version: int | None = None) -> dict[str, Any] | None:
        with self._lock:
            if version is None:
                row = self._db.execute(
                    "SELECT * FROM skills WHERE skill_id = ? ORDER BY version DESC LIMIT 1",
                    (skill_id,),
                ).fetchone()
            else:
                row = self._db.execute(
                    "SELECT * FROM skills WHERE skill_id = ? AND version = ?",
                    (skill_id, version),
                ).fetchone()
            check = self._db.execute(
                "SELECT * FROM skill_checks WHERE skill_id = ?", (skill_id,)
            ).fetchone() if row else None
        if row is None:
            return None
        return _skill_record(row, check)

    def skill_history(self, skill_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM skills WHERE skill_id = ? ORDER BY version", (skill_id,)
            ).fetchall()
        return [_skill_record(row, None) for row in rows]

    def find_skills(self, site: str, intent: str, limit: int = 5) -> list[dict[str, Any]]:
        """Rank saved skills for one site by shared identifying words.

        A score of zero is not a match. This does not run a skill and does not return an answer.
        """
        wanted = tokens(intent)
        with self._lock:
            rows = self._db.execute(
                """SELECT s.* FROM skills s
                   JOIN (SELECT skill_id, MAX(version) AS version FROM skills WHERE site = ? GROUP BY skill_id) latest
                     ON s.skill_id = latest.skill_id AND s.version = latest.version""",
                (site,),
            ).fetchall()
        if not rows or not wanted:
            return []
        documents = [(row, tokens(f"{row['intent']} {row['name']}")) for row in rows]
        df: dict[str, int] = {}
        for _row, words in documents:
            for word in words:
                df[word] = df.get(word, 0) + 1
        total = len(documents)
        ranked: list[tuple[float, sqlite3.Row]] = []
        for row, words in documents:
            shared = wanted & words
            if not shared:
                continue
            score = sum(math.log((total + 1) / (1 + df[word])) for word in shared)
            ranked.append((score, row))
        ranked.sort(key=lambda item: (-item[0], -float(item[1]["created_at"])))
        found = []
        for score, row in ranked[:limit]:
            record = _skill_record(row, None)
            record["score"] = round(score, 4)
            found.append({
                "skill_id": record["skill_id"],
                "version": record["version"],
                "name": record["name"],
                "site": record["site"],
                "intent": record["intent"],
                "inputs": [item.get("name") for item in record["inputs"]],
                "score": record["score"],
            })
        return found

    def note_skill_check(self, skill_id: str, status: str, observed_hash: str) -> None:
        with self._lock:
            self._db.execute(
                """INSERT INTO skill_checks (skill_id, last_status, observed_hash, checked_at)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(skill_id) DO UPDATE SET
                     last_status = excluded.last_status,
                     observed_hash = excluded.observed_hash,
                     checked_at = excluded.checked_at""",
                (skill_id, status, observed_hash, time.time()),
            )
            self._db.commit()

    def save_map(
        self,
        *,
        site: str,
        url: str,
        body: dict[str, Any],
        content_hash: str,
        provenance: dict[str, Any],
    ) -> dict[str, Any]:
        with self._lock:
            row = self._db.execute(
                "SELECT COALESCE(MAX(version), 0) AS v FROM maps WHERE site = ? AND url = ?",
                (site, url),
            ).fetchone()
            version = int(row["v"]) + 1
            if version > 1:
                previous = self._db.execute(
                    "SELECT content_hash FROM maps WHERE site = ? AND url = ? AND version = ?",
                    (site, url, version - 1),
                ).fetchone()
                if previous and previous["content_hash"] == content_hash:
                    version -= 1
                    self._db.execute(
                        """INSERT INTO map_seen (site, url, content_hash, seen_at) VALUES (?, ?, ?, ?)
                           ON CONFLICT(site, url) DO UPDATE SET content_hash = excluded.content_hash,
                           seen_at = excluded.seen_at""",
                        (site, url, content_hash, time.time()),
                    )
                    self._db.commit()
                    saved = self._db.execute(
                        "SELECT * FROM maps WHERE site = ? AND url = ? AND version = ?",
                        (site, url, version),
                    ).fetchone()
                    return _map_record(saved, content_hash)
            created = time.time()
            self._db.execute(
                """INSERT INTO maps (site, url, version, body_json, content_hash, provenance_json, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (site, url, version, _dumps(body), content_hash, _dumps(provenance), created),
            )
            self._db.execute(
                """INSERT INTO map_seen (site, url, content_hash, seen_at) VALUES (?, ?, ?, ?)
                   ON CONFLICT(site, url) DO UPDATE SET content_hash = excluded.content_hash,
                   seen_at = excluded.seen_at""",
                (site, url, content_hash, created),
            )
            self._db.commit()
            saved = self._db.execute(
                "SELECT * FROM maps WHERE site = ? AND url = ? AND version = ?",
                (site, url, version),
            ).fetchone()
        return _map_record(saved, content_hash)

    def recent_failures(self, site: str, limit: int = 5) -> list[dict[str, str]]:
        """Newest failures for one site. Id and reason only; stored bodies stay out."""
        host = (site or "").strip().lower()
        if not host:
            return []
        capped = min(5, max(0, int(limit)))
        with self._lock:
            rows = self._db.execute(
                """SELECT failure_id, reason FROM failures
                   WHERE lower(site) = ?
                   ORDER BY created_at DESC, rowid DESC
                   LIMIT ?""",
                (host, capped),
            ).fetchall()
        return [{"id": row["failure_id"], "reason": str(row["reason"] or "")[:500]} for row in rows]

    def get_site_map(self, site: str) -> dict[str, Any]:
        """Latest page notes for a site, plus up to five recent failure ids and reasons."""
        with self._lock:
            rows = self._db.execute(
                """SELECT m.* FROM maps m
                   JOIN (SELECT site, url, MAX(version) AS version FROM maps WHERE site = ? GROUP BY url) latest
                     ON m.site = latest.site AND m.url = latest.url AND m.version = latest.version
                   ORDER BY m.url""",
                (site,),
            ).fetchall()
            seen = {
                row["url"]: row["content_hash"]
                for row in self._db.execute("SELECT url, content_hash FROM map_seen WHERE site = ?", (site,))
            }
            skills = self._db.execute(
                """SELECT s.skill_id, s.version, s.name, s.intent FROM skills s
                   JOIN (SELECT skill_id, MAX(version) AS version FROM skills WHERE site = ? GROUP BY skill_id) latest
                     ON s.skill_id = latest.skill_id AND s.version = latest.version
                   ORDER BY s.name""",
                (site,),
            ).fetchall()
        pages = [_map_record(row, seen.get(row["url"], row["content_hash"])) for row in rows]
        return {
            "site": site,
            "pages": pages,
            "skills": [
                {"skill_id": row["skill_id"], "version": row["version"], "name": row["name"], "intent": row["intent"]}
                for row in skills
            ],
            "failures": self.recent_failures(site),
        }

    def add_trace(self, kind: str, body: dict[str, Any], trace_id: str | None = None) -> str:
        trace_id = trace_id or uuid.uuid4().hex
        with self._lock:
            self._db.execute(
                "INSERT INTO traces (trace_id, kind, body_json, created_at) VALUES (?, ?, ?, ?)",
                (trace_id, kind, _dumps(body), time.time()),
            )
            self._db.commit()
        return trace_id

    def counts(self) -> dict[str, int]:
        """Skills saved and replays run through the connector."""
        with self._lock:
            skills = self._db.execute("SELECT COUNT(DISTINCT skill_id) AS n FROM skills").fetchone()["n"]
            kinds = {r["kind"]: r["n"] for r in self._db.execute("SELECT kind, COUNT(*) AS n FROM traces GROUP BY kind")}
        return {"skills": skills, "replays": kinds.get("skill_run", 0), "unsure": kinds.get("unsure", 0)}

    def get_trace(self, trace_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM traces WHERE trace_id = ?", (trace_id,)).fetchone()
        if row is None:
            return None
        body = _loads(row["body_json"], {})
        text = _dumps(body)
        if len(text) > 6000:
            body = {"truncated": True, "preview": text[:6000]}
        return {"trace_id": row["trace_id"], "kind": row["kind"], "body": body}

    def report_failure(self, *, site: str, intent: str, reason: str, body: dict[str, Any]) -> dict[str, Any]:
        failure_id = uuid.uuid4().hex
        created = time.time()
        with self._lock:
            self._db.execute(
                """INSERT INTO failures (failure_id, site, intent, reason, body_json, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (failure_id, site, intent, reason[:500], _dumps(body)[:4000], created),
            )
            self._db.commit()
        return {"failure_id": failure_id, "site": site, "intent": intent, "reason": reason[:500]}


def _skill_record(row: sqlite3.Row, check: sqlite3.Row | None) -> dict[str, Any]:
    last_status = check["last_status"] if check else ""
    observed = check["observed_hash"] if check else ""
    provenance = _loads(row["provenance_json"], {})
    saved_page = str(provenance.get("page_hash") or "")
    stale = bool(observed) and bool(saved_page) and observed != saved_page
    if last_status == "unsure":
        stale = True
    return {
        "skill_id": row["skill_id"],
        "version": row["version"],
        "site": row["site"],
        "name": row["name"],
        "intent": row["intent"],
        "inputs": _loads(row["inputs_json"], []),
        "steps": _loads(row["steps_json"], []),
        "check": _loads(row["check_json"], {}),
        "provenance": provenance,
        "content_hash": row["content_hash"],
        "created_at": row["created_at"],
        "last_status": last_status,
        "stale": stale,
    }


def _map_record(row: sqlite3.Row, seen_hash: str) -> dict[str, Any]:
    body = _loads(row["body_json"], {})
    names = body.get("names") if isinstance(body, dict) else None
    if isinstance(names, list) and len(names) > 30:
        body = {**body, "names": names[:30], "truncated": True}
    return {
        "site": row["site"],
        "url": row["url"],
        "version": row["version"],
        "body": body,
        "content_hash": row["content_hash"],
        "provenance": _loads(row["provenance_json"], {}),
        "stale": seen_hash != row["content_hash"],
    }
