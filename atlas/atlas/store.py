"""Versioned map registry (SQLite). Option A from PLAN §6: immutable whole-site versions + an active pointer.

status: candidate (written, not serving) → active (serving) → retired (superseded) | rolled_back (pointer moved
away from it by a rollback). Each version stores its uncertainty notes and a per-template diff vs its parent.
Lookup: FTS5 over generated actions + a URL→template regex table, both rebuilt on activation."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
from pathlib import Path

DB = Path(os.environ.get("ATLAS_DB", Path(__file__).resolve().parent.parent / "data" / "atlas.db"))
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
  PRIMARY KEY(site, task_key));
"""


def conn():
    DB.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB)
    c.executescript(SCHEMA)
    return c


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _event(c, site, v, event, detail=""):
    c.execute("INSERT INTO events VALUES(?,?,?,?,?)", (now(), site, v, event, detail))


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


def save(site: str, m: dict, parent: int | None, notes: list[str], cost: float, status="candidate") -> int:
    c = conn()
    v = (c.execute("SELECT MAX(version) FROM versions WHERE site=?", (site,)).fetchone()[0] or 0) + 1
    m = {**m, "version": v, "parent": parent}
    body = json.dumps(m, sort_keys=True)
    old = get(site, parent) if parent else None
    diff = template_diff(old, m)
    c.execute("INSERT INTO versions VALUES(?,?,?,?,?,?,?,?,?,?)",
              (site, v, parent, status, now(), hashlib.sha256(body.encode()).hexdigest()[:12], body,
               json.dumps(notes), json.dumps(diff), cost))
    _event(c, site, v, "saved", status)
    c.commit()
    out = EXPORT_PRIVATE if "#" in site else EXPORT  # signed-in maps hold personal data: never in maps/
    out.joinpath(site).mkdir(parents=True, exist_ok=True)
    out.joinpath(site, f"v{v}.json").write_text(json.dumps(m, indent=1), encoding="utf-8")
    return v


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


def activate(site: str, version: int, reason: str = "verified"):
    c = conn()
    prev = active_version(site)
    if prev and prev != version:
        c.execute("UPDATE versions SET status='retired' WHERE site=? AND version=?", (site, prev))
    c.execute("UPDATE versions SET status='active' WHERE site=? AND version=?", (site, version))
    c.execute("INSERT OR REPLACE INTO active VALUES(?,?,?,?)", (site, version, now(), reason))
    _event(c, site, version, "activated", reason)
    c.commit()
    reindex(site, version)


def rollback(site: str, to_version: int, reason: str = "manual rollback"):
    c = conn()
    prev = active_version(site)
    if prev:
        c.execute("UPDATE versions SET status='rolled_back' WHERE site=? AND version=?", (site, prev))
    c.execute("UPDATE versions SET status='active' WHERE site=? AND version=?", (site, to_version))
    c.execute("INSERT OR REPLACE INTO active VALUES(?,?,?,?)", (site, to_version, now(), reason))
    _event(c, site, to_version, "rollback", f"from v{prev}: {reason}")
    c.commit()
    reindex(site, to_version)


def versions(site: str) -> list[dict]:
    rows = conn().execute("SELECT version, parent, status, created_at, sha, notes_json, diff_json, cost_usd FROM versions "
                          "WHERE site=? ORDER BY version", (site,)).fetchall()
    return [{"version": r[0], "parent": r[1], "status": r[2], "created_at": r[3], "sha": r[4],
             "n_notes": len(json.loads(r[5])), "diff": json.loads(r[6]), "cost_usd": r[7]} for r in rows]


def notes(site: str, version: int) -> list[str]:
    r = conn().execute("SELECT notes_json FROM versions WHERE site=? AND version=?", (site, version)).fetchone()
    return json.loads(r[0]) if r else []


def reindex(site: str, version: int):
    from .actions import catalog
    c = conn()
    c.execute("DELETE FROM action_fts WHERE site=?", (site,))
    m = get(site, version)
    for a in catalog(m):
        c.execute("INSERT INTO action_fts VALUES(?,?,?,?)", (site, version, a["name"], a["doc"]))
    c.execute("DELETE FROM page_fts WHERE site=?", (site,))
    import re as _re
    from urllib.parse import unquote as _uq
    for p in m.get("pages", []):
        words = " ".join(_re.split(r"[/_.\-]+", _uq(p["url"].split("://", 1)[-1])))
        c.execute("INSERT INTO page_fts VALUES(?,?,?,?,?)", (site, p["url"], 1, p["h1"] or p["title"],
                  " ".join([p["title"], p["h1"], " ".join(p["headings"]), words])))
    for l in m.get("links", []):
        words = " ".join(_re.split(r"[/_.\-]+", _uq(l["url"].split("://", 1)[-1])))
        c.execute("INSERT INTO page_fts VALUES(?,?,?,?,?)", (site, l["url"], 0, " / ".join(l["texts"]), " ".join(l["texts"]) + " " + words))
    c.commit()


def _task_key(task_text: str) -> str:
    return " ".join(task_text.lower().split())


def save_verified_script(site: str, task_text: str, path: str) -> None:
    """A model-written script that passed grounding + verification; the same task can re-run it with no model call."""
    c = conn()
    v = c.execute("SELECT version FROM active WHERE site=?", (site,)).fetchone()
    c.execute("INSERT OR REPLACE INTO scripts VALUES (?,?,?,?,?)", (site, _task_key(task_text), path, v and v[0], now()))
    c.commit()


def verified_script(site: str, task_text: str) -> str | None:
    """Only scripts verified against the currently active map version are reused (a re-map invalidates them)."""
    c = conn()
    r = c.execute("SELECT s.path FROM scripts s JOIN active a ON a.site=s.site AND a.version=s.map_version "
                  "WHERE s.site=? AND s.task_key=?", (site, _task_key(task_text))).fetchone()
    return r and r[0]
