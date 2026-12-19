"""replay_lib: a portable copy of the replay library, so the zero-call globe sweep can run where no atlas.db
exists (CI).

  python -m eval.replay_lib export --db PATH [--out eval/replay_lib.json]
  python -m eval.replay_lib import --into NEW.db [--lib eval/replay_lib.json]

export reads a library DB READ-ONLY and writes, per indexed task, exactly what globe's lookups need
(store.indexed_task -> active task/shape binding; reuse_check -> store.get map, shape template, answer_sig):
  sites:  site -> {active map version, map sha}. The map itself is NOT copied: import reads the committed export
          atlas/maps/<site>/v<N>.json and checks its sha against the DB's.
  shapes: shape rows (shape, template, slots, fixed, answer_sig, example_task, fingerprint) + the verified script.
          A script is a committed atlas/generated path when that file is byte-identical to the DB source, else the
          DB source itself as deduplicated chunks (each script reassembled with "\\n\\n\\n" and sha256-checked).
  tasks:  task_index rows (task_key, task_text, shape_key, params, answer_sig, map_version, code_sha). Exact reuse
          keys on the original task text (store._task_key), so a task row travels with its task_text; rows
          stored under the old lowercased key (no task_text) export their shape only.
Skipped, with counts: signed-in sites (key with '#': their maps and cookies are private), sites whose active map is
not committed, shapes with no source anywhere. No timestamps or local paths are written; output is deterministic.

import builds a FRESH SQLite library from that JSON (refuses an existing file): the committed maps become the active
versions, scripts are written to <NEW>_scripts/ (absolute paths in the DB, as on the machine that verified them).
Legacy bundles without per-task map_version/code_sha import their shapes for verified shape reuse but not their
zero-call exact task bindings; --trust-legacy-tasks is the explicit, risky opt-in for a known-good old export.
Schema 1 bundles (and any task without task_text) hold the old lowercased key, not the original text: their
shapes import, their tasks never become exact bindings (even with --trust-legacy-tasks).
Nothing here calls a model, the network or a browser, and neither command touches atlas/data or maps_private."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from atlas import store  # noqa: E402

ATLAS = Path(__file__).resolve().parents[1]  # .../atlas (holds maps/ and generated/)
REPO = ATLAS.parent
DEFAULT_LIB = ATLAS / "eval" / "replay_lib.json"
SCHEMA = 3  # 3: tasks also carry contract_key; 2: task_text exact keys
READABLE_SCHEMAS = {1, 2, 3}
SEP = "\n\n\n"


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def map_sha(m: dict) -> str:
    """store.save's version sha: sha256 of the sorted-key map JSON, first 12 hex chars."""
    return hashlib.sha256(json.dumps(m, sort_keys=True).encode()).hexdigest()[:12]


def _repo_script(path: str | None, atlas: Path) -> Path | None:
    """The committed copy of a stored (possibly foreign, absolute Windows) path: atlas/generated/<rest>."""
    parts = re.split(r"[/\\]", path or "")
    if "generated" not in parts:
        return None
    rel = Path(*parts[len(parts) - 1 - parts[::-1].index("generated"):])
    f = atlas / rel
    return f if f.is_file() else None


def export(db: Path, out: Path, atlas: Path = ATLAS) -> dict:
    db = Path(db)
    if not db.is_file():
        raise LibError(f"no library DB at {db}")
    with tempfile.TemporaryDirectory() as tmp:  # read a copy: even a read-only open of a WAL DB adds -shm beside it
        for suffix in ("", "-wal"):
            if Path(f"{db}{suffix}").is_file():
                shutil.copyfile(f"{db}{suffix}", Path(tmp) / f"lib.db{suffix}")
        c = sqlite3.connect(f"file:{(Path(tmp) / 'lib.db').as_posix()}?mode=ro", uri=True)
        try:
            return _export(c, Path(out), atlas)
        finally:
            c.close()


def _export(c: sqlite3.Connection, out: Path, atlas: Path) -> dict:
    skipped = {"signed_in_tasks": 0, "map_not_committed_tasks": 0, "no_script_tasks": 0, "stale_shape_tasks": 0,
               "legacy_key_tasks": 0}
    sites, shapes, tasks, chunks = {}, {}, [], {}
    site_ok = {}
    for site, v, sha in c.execute("SELECT a.site, a.version, v.sha FROM active a JOIN versions v "
                                  "ON v.site=a.site AND v.version=a.version"):
        if "#" in site:
            site_ok[site] = "signed_in_tasks"
            continue
        f = atlas / "maps" / site / f"v{v}.json"
        try:
            ok = map_sha(json.loads(f.read_text(encoding="utf-8"))) == sha
        except (OSError, ValueError):
            ok = False
        site_ok[site] = None if ok else "map_not_committed_tasks"
        if ok:
            sites[site] = {"map_version": v, "map_sha": sha}
    task_cols = {r[1] for r in c.execute("PRAGMA table_info(task_index)")}
    task_sha_col = "t.code_sha" if "code_sha" in task_cols else "NULL"
    task_text_col = "t.task_text" if "task_text" in task_cols else "NULL"
    contract_col = "t.contract_key" if "contract_key" in task_cols else "NULL"
    rows = c.execute("SELECT t.site, t.task_key, t.shape_key, t.params_json, t.answer_sig_json, s.shape, s.template, "
                     "s.slots_json, s.path, s.map_version, s.answer_sig_json, s.example_task, s.fixed_json, s.code, "
                     f"s.fingerprint_json, t.map_version, {task_sha_col}, {task_text_col}, {contract_col} FROM task_index t "
                     "JOIN shapes s ON s.site=t.site AND s.shape_key=t.shape_key "
                     "ORDER BY t.site, t.task_key").fetchall()
    for (site, tkey, skey, params, tsig, shape, tmpl, slots, path, mv, ssig, ex, fixed, code, fp,
         task_mv, task_sha, task_text, contract_key) in rows:
        if "#" in site:
            skipped["signed_in_tasks"] += 1
            continue
        if site not in sites:
            skipped[site_ok.get(site) or "map_not_committed_tasks"] += 1
            continue
        k = f"{site}|{skey}"
        committed = _repo_script(path, atlas)
        text = code if code is not None else (committed.read_text(encoding="utf-8") if committed else None)
        if text is None:
            skipped["no_script_tasks"] += 1
            continue
        if not store._index_binding_valid(mv, text, task_mv, task_sha, sites[site]["map_version"]):
            skipped["stale_shape_tasks"] += 1  # indexed_task would not replay this binding
            continue
        if k not in shapes:
            name = re.split(r"[/\\]", path)[-1]
            if committed and committed.read_text(encoding="utf-8") == text:
                script = {"name": name, "sha256": _sha(text),
                          "repo_path": committed.relative_to(atlas.parent).as_posix()}
            else:
                ids = []
                for part in text.split(SEP):
                    h = _sha(part)[:16]
                    chunks[h] = part
                    ids.append(h)
                script = {"name": name, "sha256": _sha(text), "chunks": ids}
            shapes[k] = {"site": site, "shape_key": skey, "shape": shape, "template": tmpl,
                         "slots": json.loads(slots or "{}"), "fixed": json.loads(fixed or "{}"),
                         "answer_sig": json.loads(ssig or "{}"), "example_task": ex,
                         "fingerprint": json.loads(fp) if fp else None, "live_verified": mv is None,
                         "script": script}
        if task_text != tkey:  # an old lowercased-key row: store.indexed_task never replays it exactly
            skipped["legacy_key_tasks"] += 1
            continue
        tasks.append({"site": site, "task_key": tkey, "task_text": task_text, "shape_key": skey,
                      "params": json.loads(params or "{}"), "answer_sig": json.loads(tsig or "{}"),
                      "map_version": task_mv, "code_sha": task_sha, "contract_key": contract_key})
    used = {s["site"] for s in shapes.values()}
    lib = {"schema_version": SCHEMA, "sites": {s: sites[s] for s in sorted(used)},
           "shapes": [shapes[k] for k in sorted(shapes)], "tasks": tasks, "chunks": dict(sorted(chunks.items())),
           "skipped": skipped}
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(lib, sort_keys=True, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return {"tasks": len(tasks), "shapes": len(shapes), "sites": len(used), "skipped": skipped,
            "bytes": out.stat().st_size}


class LibError(ValueError):
    pass


def import_(lib_path: Path, into: Path, atlas: Path = ATLAS, scripts_dir: Path | None = None,
            trust_legacy_tasks: bool = False, legacy_keys: bool = False) -> dict:
    """``legacy_keys``: also index tasks whose original wording is unknown (only a lowercased key was kept), under that
    key. For a throwaway library that a sweep replays by site and parameters; never for one that answers tasks, since
    the lowercased words are not what anybody asked."""
    lib = json.loads(Path(lib_path).read_text(encoding="utf-8"))
    if lib.get("schema_version") not in READABLE_SCHEMAS:
        raise LibError(f"replay_lib schema {lib.get('schema_version')!r}, want one of {sorted(READABLE_SCHEMAS)}")
    into = Path(into)
    if into.exists():
        raise LibError(f"{into} exists: import builds a fresh library, pick a new path")
    scripts_dir = Path(scripts_dir or into.parent / f"{into.stem}_scripts")
    maps = {}
    for site, s in lib["sites"].items():
        if "#" in site:
            raise LibError(f"signed-in site {site} in a portable library")
        f = atlas / "maps" / site / f"v{s['map_version']}.json"
        if not f.is_file():
            raise LibError(f"map {f} is not in the tree")
        m = json.loads(f.read_text(encoding="utf-8"))
        if map_sha(m) != s["map_sha"]:
            raise LibError(f"map {f} sha {map_sha(m)} != library {s['map_sha']}: the committed map changed")
        maps[site] = (s["map_version"], m)
    texts = {}
    for sh in lib["shapes"]:
        sc = sh["script"]
        if "repo_path" in sc:
            text = (atlas.parent / sc["repo_path"]).read_text(encoding="utf-8")
        else:
            text = SEP.join(lib["chunks"][h] for h in sc["chunks"])
        if _sha(text) != sc["sha256"]:
            raise LibError(f"script {sc['name']} ({sh['site']}) does not match its sha256")
        texts[(sh["site"], sh["shape_key"])] = text
    c = store.connect(into)  # a SQLite file: the store's own schema and migrations
    try:
        with store.tx(c):
            for site, (v, m) in maps.items():
                c.execute("INSERT INTO versions VALUES(?,?,?,?,?,?,?,?,?,?)",
                          (site, v, m.get("parent"), "active", store.now(), map_sha(m), json.dumps(m, sort_keys=True),
                           "[]", "{}", 0.0))
                store.upsert(c, "active", {"site": site, "version": v, "changed_at": store.now(),
                                           "reason": "replay_lib import"})
            shape_bindings = {}
            for sh in lib["shapes"]:
                text = texts[(sh["site"], sh["shape_key"])]
                f = scripts_dir / sh["site"] / sh["script"]["name"]
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(text, encoding="utf-8", newline="")
                shape_mv = None if sh["live_verified"] else maps[sh["site"]][0]
                shape_bindings[(sh["site"], sh["shape_key"])] = (shape_mv, _sha(text))
                store.upsert(c, "shapes", {
                    "site": sh["site"], "shape_key": sh["shape_key"], "shape": sh["shape"], "template": sh["template"],
                    "slots_json": json.dumps(sh["slots"]), "path": str(f.resolve()), "map_version": shape_mv,
                    "answer_sig_json": json.dumps(sh["answer_sig"]), "example_task": sh["example_task"],
                    "verified_at": store.now(), "uses": 0, "fails": 0, "fixed_json": json.dumps(sh["fixed"]),
                    "code": text, "fingerprint_json": json.dumps(sh["fingerprint"]) if sh["fingerprint"] else None})
            imported_tasks = 0
            legacy_tasks = 0
            legacy_key_tasks = 0
            unknown_contract_tasks = 0
            for t in lib["tasks"]:
                if legacy_keys and t.get("task_text") is None:
                    t = {"contract_key": "", **t, "task_text": t["task_key"]}
                if t.get("task_text") is None or t["task_text"] != t["task_key"]:
                    legacy_key_tasks += 1  # old lowercased key: the original task text is unknown -> shape only
                    continue
                if "contract_key" not in t or t.get("contract_key") is None:
                    unknown_contract_tasks += 1  # the output contract is unknown: shape reuse only, never exact
                    continue
                legacy = "map_version" not in t or "code_sha" not in t
                if legacy:
                    legacy_tasks += 1
                    if not trust_legacy_tasks:
                        continue
                shape_mv, shape_sha = shape_bindings[(t["site"], t["shape_key"])]
                store.upsert(c, "task_index", {
                    "site": t["site"], "task_key": t["task_key"], "task_text": t["task_text"],
                    "shape_key": t["shape_key"],
                    "params_json": json.dumps(t["params"]),
                    "map_version": t["map_version"] if "map_version" in t else shape_mv,
                    "answer_sig_json": json.dumps(t["answer_sig"]), "verified_at": store.now(),
                    "code_sha": t["code_sha"] if "code_sha" in t else shape_sha,
                    "contract_key": t["contract_key"]})
                imported_tasks += 1
    finally:
        c.close()
    return {"tasks": imported_tasks, "shapes": len(lib["shapes"]), "sites": len(maps), "db": str(into),
            "scripts": str(scripts_dir), "legacy_tasks_skipped": 0 if trust_legacy_tasks else legacy_tasks,
            "legacy_key_tasks_skipped": legacy_key_tasks, "unknown_contract_tasks_skipped": unknown_contract_tasks}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m eval.replay_lib")
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("export", help="library DB (read-only) -> portable JSON")
    e.add_argument("--db", required=True, type=Path)
    e.add_argument("--out", type=Path, default=DEFAULT_LIB)
    i = sub.add_parser("import", help="portable JSON + committed maps -> fresh SQLite library")
    i.add_argument("--into", required=True, type=Path)
    i.add_argument("--lib", type=Path, default=DEFAULT_LIB)
    i.add_argument("--trust-legacy-tasks", action="store_true",
                   help="trust tasks without per-task map_version/code_sha (pre-#131 export format)")
    i.add_argument("--legacy-keys", action="store_true",
                   help="also index tasks that only have a lowercased key (for a throwaway sweep library, see import_)")
    a = ap.parse_args(argv)
    try:
        got = export(a.db, a.out) if a.cmd == "export" else import_(
            a.lib, a.into, trust_legacy_tasks=a.trust_legacy_tasks, legacy_keys=a.legacy_keys)
    except (LibError, OSError, sqlite3.Error, KeyError) as err:
        print(f"replay_lib {a.cmd}: {type(err).__name__}: {err}", file=sys.stderr)
        return 2
    print(json.dumps(got, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
