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
"""


def conn():
    DB.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB, timeout=30)  # busy_timeout 30 s + WAL: concurrent tasks (atlas/batch.py) write safely
    c.execute("PRAGMA journal_mode=WAL")
    c.executescript(SCHEMA)
    try:  # 20 Nov: slots fixed to one value (not reusable) are stored with the shape
        c.execute("ALTER TABLE shapes ADD COLUMN fixed_json TEXT")
    except sqlite3.OperationalError:
        pass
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


# --- reuse by task shape -------------------------------------------------------------------------------------------

def shape_key(shape: str, template: str | None, slots) -> str:
    """Same question kind on the same page template with the same slot names is one shape."""
    norm = " ".join((shape or "").lower().split())
    return hashlib.sha1(f"{template or ''}|{norm}|{','.join(sorted(slots))}".encode()).hexdigest()[:12]


def save_shape(site: str, shape: str, template: str | None, slots: dict, path: str, answer_sig: dict,
               task_text: str, fixed: dict | None = None) -> str:
    """A verified, parameterised script. slots = {name: example value from the task that verified it};
    fixed = slots the script reads but that are not reusable, always passed with these values."""
    c = conn()
    k = shape_key(shape, template, slots)
    c.execute("INSERT OR REPLACE INTO shapes(site, shape_key, shape, template, slots_json, path, map_version, "
              "answer_sig_json, example_task, verified_at, uses, fails, fixed_json) VALUES (?,?,?,?,?,?,?,?,?,?,0,0,?)",
              (site, k, shape, template, json.dumps(slots), path, active_version(site), json.dumps(answer_sig),
               task_text, now(), json.dumps(fixed or {})))
    c.commit()
    return k


def shapes_for(site: str) -> list[dict]:
    """Shapes verified against the ACTIVE map version (a re-map invalidates them, like exact-task scripts)."""
    c = conn()
    rows = c.execute("SELECT s.shape_key, s.shape, s.template, s.slots_json, s.path, s.answer_sig_json, s.example_task, "
                     "s.uses, s.fails, s.fixed_json FROM shapes s JOIN active a ON a.site=s.site AND a.version=s.map_version "
                     "WHERE s.site=? ORDER BY s.uses DESC, s.verified_at DESC", (site,)).fetchall()
    return [{"key": r[0], "shape": r[1], "template": r[2], "slots": json.loads(r[3]), "path": r[4],
             "answer_sig": json.loads(r[5] or "{}"), "example_task": r[6], "uses": r[7], "fails": r[8],
             "fixed": json.loads(r[9] or "{}")} for r in rows]


def shape_used(site: str, key: str, ok: bool) -> None:
    c = conn()
    c.execute(f"UPDATE shapes SET {'uses' if ok else 'fails'} = {'uses' if ok else 'fails'} + 1 "
              "WHERE site=? AND shape_key=?", (site, key))
    c.commit()


def index_task(site: str, task_text: str, key: str, params: dict, answer_sig: dict) -> None:
    c = conn()
    c.execute("INSERT OR REPLACE INTO task_index VALUES (?,?,?,?,?,?,?)",
              (site, _task_key(task_text), key, json.dumps(params), active_version(site), json.dumps(answer_sig), now()))
    c.commit()


def indexed_task(site: str, task_text: str) -> dict | None:
    """Exact repeat of a task answered before, on the active map version: its shape and slot values."""
    c = conn()
    r = c.execute("SELECT t.shape_key, t.params_json, t.answer_sig_json FROM task_index t JOIN active a "
                  "ON a.site=t.site AND a.version=t.map_version WHERE t.site=? AND t.task_key=?",
                  (site, _task_key(task_text))).fetchone()
    if not r:
        return None
    sh = next((s for s in shapes_for(site) if s["key"] == r[0]), None)
    return sh and {**sh, "params": json.loads(r[1]), "answer_sig": json.loads(r[2] or "{}") or sh["answer_sig"]}


def save_compiled(site: str, task_text: str, entry: dict) -> None:
    c = conn()
    c.execute("INSERT OR REPLACE INTO compiled(site, task_key, entry_json, map_version, made_at) VALUES (?,?,?,?,?)",
              (site, _task_key(task_text), json.dumps(entry, ensure_ascii=False), active_version(site), now()))
    c.commit()


def compiled_for(site: str, task_text: str) -> dict | None:
    """An enabled HTTP replay for this exact task on the active map version."""
    c = conn()
    r = c.execute("SELECT x.entry_json, x.uses FROM compiled x JOIN active a ON a.site=x.site AND a.version=x.map_version "
                  "WHERE x.site=? AND x.task_key=? AND x.disabled=0", (site, _task_key(task_text))).fetchone()
    return r and {**json.loads(r[0]), "uses": r[1]}


def compiled_used(site: str, task_text: str, canary: bool | None = None) -> None:
    """canary None = plain use; True = canary agreed; False = canary disagreed (disables the row)."""
    col = {None: "uses = uses + 1", True: "uses = uses + 1, canary_ok = canary_ok + 1",
           False: "canary_fail = canary_fail + 1, disabled = 1"}[canary]
    c = conn()
    c.execute(f"UPDATE compiled SET {col} WHERE site=? AND task_key=?", (site, _task_key(task_text)))
    c.commit()
