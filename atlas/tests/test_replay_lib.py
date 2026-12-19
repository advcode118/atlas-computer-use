"""Offline checks for the CI replay path: globe's --min-scripts / --ci guards and the replay_lib export/import
round trip on a tiny fixture library. No model, no network, no browser."""
import hashlib
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT))

from atlas import store  # noqa: E402
from eval import replay_lib  # noqa: E402

SITE = "books.toscrape.com"
MAP = {"site": SITE, "base_url": f"https://{SITE}/", "version": 1, "parent": None,
       "templates": [{"id": "book", "name": "Book page", "purpose": "one book", "patterns": ["/catalogue/"],
                      "regexes": [], "fields": [], "lists": [], "kv": [], "url_params": []}],
       "connectors": [], "site_actions": [], "pages": [], "links": []}
CODE = "# header\nimport json\n\n\ndef run(page, params):\n    return params['title']\n\n\n# tail\n"


def _fixture(tmp_path, *, signed_in=False, live=False, code_in_db=True, commit_script=False):
    """A source library (atlas.db) + a fake atlas tree (maps/, generated/) under tmp_path."""
    atlas = tmp_path / "repo" / "atlas"
    (atlas / "maps" / SITE).mkdir(parents=True)
    (atlas / "maps" / SITE / "v1.json").write_text(json.dumps(MAP, indent=1), encoding="utf-8")
    foreign = rf"C:\Users\someone\elsewhere\atlas\generated\{SITE}\model\title_abc123.py"
    if commit_script:
        f = atlas / "generated" / SITE / "model" / "title_abc123.py"
        f.parent.mkdir(parents=True)
        f.write_text(CODE, encoding="utf-8")
    db = tmp_path / "src.db"
    c = store.connect(db)
    sites = [SITE] + (["the-internet.herokuapp.com#member"] if signed_in else [])
    for s in sites:
        c.execute("INSERT INTO versions VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (s, 1, None, "active", "t", replay_lib.map_sha({**MAP, "site": s}),
                   json.dumps({**MAP, "site": s}, sort_keys=True), "[]", "{}", 0.0))
        c.execute("INSERT INTO active VALUES(?,?,?,?)", (s, 1, "t", "x"))
        store.upsert(c, "shapes", {"site": s, "shape_key": "k1", "shape": "title of {title}", "template": "book",
                                   "slots_json": json.dumps({"title": "Sharp Objects"}), "path": foreign,
                                   "map_version": None if live else 1,
                                   "answer_sig_json": json.dumps({"kind": "text"}), "example_task": "title of x",
                                   "fixed_json": "{}", "code": CODE if code_in_db else None,
                                   "fingerprint_json": json.dumps(["div.a"])})
        store.upsert(c, "task_index", {"site": s, "task_key": "title of sharp objects",
                                       "task_text": "title of sharp objects", "shape_key": "k1",
                                       "params_json": json.dumps({"title": "Sharp Objects"}),
                                       "map_version": None if live else 1,
                                       "answer_sig_json": "{}", "verified_at": "t",
                                       "code_sha": hashlib.sha256(CODE.encode("utf-8")).hexdigest(),
                                       "contract_key": ""})
    c.commit()
    c.close()
    return db, atlas


def _use_db(monkeypatch, path):
    monkeypatch.setattr(store, "DB", Path(path))
    monkeypatch.setattr(store, "DB_URL", None)
    monkeypatch.setattr(store, "SCRIPT_CACHE", Path(path).parent / "script_cache")


def _remap(monkeypatch, tmp_path, site=SITE):
    monkeypatch.setattr(store, "EXPORT", tmp_path / "map-export")
    monkeypatch.setattr(store, "EXPORT_PRIVATE", tmp_path / "private-map-export")
    parent = store.active_version(site)
    v = store.save(site, {**store.get(site), "revision": 2}, parent, [], 0)
    store.activate(site, v)
    return v


def _mapped_and_live_fixture(tmp_path, monkeypatch):
    """A library indexed through the public store API: one map-bound shape/task and one live-verified pair."""
    atlas = tmp_path / "repo" / "atlas"
    (atlas / "maps" / SITE).mkdir(parents=True)
    (atlas / "maps" / SITE / "v1.json").write_text(json.dumps(MAP, indent=1), encoding="utf-8")
    db = tmp_path / "src.db"
    monkeypatch.setattr(store, "DB", db)
    monkeypatch.setattr(store, "DB_URL", None)
    c = store.conn()
    c.execute("INSERT INTO versions VALUES(?,?,?,?,?,?,?,?,?,?)",
              (SITE, 1, None, "active", "t", replay_lib.map_sha(MAP), json.dumps(MAP, sort_keys=True), "[]", "{}", 0.0))
    c.execute("INSERT INTO active VALUES(?,?,?,?)", (SITE, 1, "t", "x"))
    c.commit()

    live_code = CODE + "# live\n"
    mapped_code = CODE + "# mapped\n"
    live_path = tmp_path / "live.py"
    mapped_path = tmp_path / "mapped.py"
    live_path.write_text(live_code, encoding="utf-8")
    mapped_path.write_text(mapped_code, encoding="utf-8")
    live_task = "live title of sharp objects"
    mapped_task = "mapped title of sharp objects"
    live_key = store.save_shape(SITE, "live title of {title}", "book", {"title": "Sharp Objects"}, str(live_path),
                                {"kind": "text"}, live_task, live_verified=True)
    store.index_task(SITE, live_task, live_key, {"title": "Sharp Objects"}, {"kind": "text"})
    mapped_key = store.save_shape(SITE, "mapped title of {title}", "book", {"title": "Sharp Objects"}, str(mapped_path),
                                  {"kind": "text"}, mapped_task)
    store.index_task(SITE, mapped_task, mapped_key, {"title": "Sharp Objects"}, {"kind": "text"})
    return {"db": db, "atlas": atlas, "live_task": live_task, "mapped_task": mapped_task,
            "live_code": live_code, "mapped_code": mapped_code,
            "live_sha": hashlib.sha256(live_path.read_bytes()).hexdigest(),
            "mapped_sha": hashlib.sha256(mapped_path.read_bytes()).hexdigest()}


def test_round_trip_reproduces_what_globe_reads(tmp_path, monkeypatch):
    db, atlas = _fixture(tmp_path, signed_in=True)
    before = db.read_bytes()
    out = tmp_path / "lib.json"
    got = replay_lib.export(db, out, atlas=atlas)
    assert db.read_bytes() == before  # the source library is only read
    assert not Path(f"{db}-shm").exists()  # not even a sidecar next to it
    assert got["tasks"] == 1 and got["skipped"]["signed_in_tasks"] == 1
    lib = json.loads(out.read_text(encoding="utf-8"))
    text = out.read_text(encoding="utf-8")
    assert "someone" not in text and "elsewhere" not in text and "#member" not in text  # no local paths, no auth
    assert lib["shapes"][0]["script"]["chunks"]  # not committed: source travels as chunks
    replay_lib.export(db, tmp_path / "lib2.json", atlas=atlas)
    assert (tmp_path / "lib2.json").read_bytes() == out.read_bytes()  # deterministic

    new = tmp_path / "ci" / "replay.db"
    replay_lib.import_(out, new, atlas=atlas)
    _use_db(monkeypatch, new)
    assert store.all_indexed() == [{"site": SITE, "task_key": "title of sharp objects", "shape_key": "k1",
                                    "params": {"title": "Sharp Objects"}, "contract_key": ""}]
    assert store.active_version(SITE) == 1 and store.get(SITE) == MAP
    assert store.indexed_task(SITE, "Title of Sharp Objects") is None  # exact reuse keeps case
    e = store.indexed_task(SITE, "title of sharp objects")
    assert e["template"] == "book" and e["params"] == {"title": "Sharp Objects"}
    assert e["answer_sig"] == {"kind": "text"} and e["fingerprint"] == ["div.a"]
    assert Path(e["path"]).read_text(encoding="utf-8") == CODE
    assert Path(e["path"]).is_relative_to(tmp_path / "ci" / "script_cache")


def test_committed_script_is_referenced_not_copied(tmp_path, monkeypatch):
    db, atlas = _fixture(tmp_path, code_in_db=False, commit_script=True, live=True)
    out = tmp_path / "lib.json"
    replay_lib.export(db, out, atlas=atlas)
    sc = json.loads(out.read_text(encoding="utf-8"))["shapes"][0]["script"]
    assert sc["repo_path"] == f"atlas/generated/{SITE}/model/title_abc123.py" and "chunks" not in sc
    replay_lib.import_(out, tmp_path / "n.db", atlas=atlas)
    _use_db(monkeypatch, tmp_path / "n.db")
    assert Path(store.indexed_task(SITE, "title of sharp objects")["path"]).read_text(encoding="utf-8") == CODE


def test_skips_tasks_without_map_or_script(tmp_path):
    db, atlas = _fixture(tmp_path, code_in_db=False)
    got = replay_lib.export(db, tmp_path / "a.json", atlas=atlas)
    assert got["tasks"] == 0 and got["skipped"]["no_script_tasks"] == 1
    db2, atlas2 = _fixture(tmp_path / "b")
    (atlas2 / "maps" / SITE / "v1.json").write_text("{}", encoding="utf-8")  # committed map differs from the DB's
    got = replay_lib.export(db2, tmp_path / "b.json", atlas=atlas2)
    assert got["tasks"] == 0 and got["skipped"]["map_not_committed_tasks"] == 1


def test_export_does_not_rebind_stale_tasks_to_active_scripts(tmp_path):
    db, atlas = _fixture(tmp_path)
    with store.tx(store.connect(db)) as c:
        c.execute("UPDATE task_index SET map_version=0")
    got = replay_lib.export(db, tmp_path / "lib.json", atlas=atlas)
    assert got["tasks"] == 0 and got["skipped"]["stale_shape_tasks"] == 1


def test_export_import_keeps_versionless_task_binding(tmp_path, monkeypatch):
    fx = _mapped_and_live_fixture(tmp_path, monkeypatch)
    out = tmp_path / "lib.json"
    got = replay_lib.export(fx["db"], out, atlas=fx["atlas"])
    assert got["tasks"] == 2

    imported = tmp_path / "imported.db"
    replay_lib.import_(out, imported, atlas=fx["atlas"])
    _use_db(monkeypatch, imported)
    assert store.indexed_task(SITE, fx["live_task"]) is not None
    assert store.indexed_task(SITE, fx["mapped_task"]) is not None
    assert _remap(monkeypatch, tmp_path) == 2
    assert store.indexed_task(SITE, fx["live_task"])["params"] == {"title": "Sharp Objects"}
    assert store.indexed_task(SITE, fx["mapped_task"]) is None

    lib = json.loads(out.read_text(encoding="utf-8"))
    tasks = {t["task_key"]: t for t in lib["tasks"]}
    assert tasks[fx["live_task"]]["map_version"] is None
    assert tasks[fx["live_task"]]["code_sha"] == fx["live_sha"]
    assert tasks[fx["mapped_task"]]["map_version"] == 1
    assert tasks[fx["mapped_task"]]["code_sha"] == fx["mapped_sha"]


def test_import_of_legacy_lib_is_fail_closed_without_explicit_trust(tmp_path, monkeypatch):
    db, atlas = _fixture(tmp_path, live=True)
    exported = tmp_path / "exported.json"
    replay_lib.export(db, exported, atlas=atlas)
    lib = json.loads(exported.read_text(encoding="utf-8"))
    for task in lib["tasks"]:  # the pre-fix portable format had no per-task version or code binding
        task.pop("map_version", None)
        task.pop("code_sha", None)
    legacy = tmp_path / "legacy.json"
    legacy.write_text(json.dumps(lib), encoding="utf-8")

    imported = tmp_path / "legacy.db"
    got = replay_lib.import_(legacy, imported, atlas=atlas)
    assert got["tasks"] == 0 and got["shapes"] == 1 and got["legacy_tasks_skipped"] == 1
    _use_db(monkeypatch, imported)
    task = "title of sharp objects"
    assert store.all_indexed() == [] and store.indexed_task(SITE, task) is None
    assert store.shapes_for(SITE)[0]["shape"] == "title of {title}"  # still available for verified shape reuse

    trusted = tmp_path / "trusted.db"
    got = replay_lib.import_(legacy, trusted, atlas=atlas, trust_legacy_tasks=True)
    assert got["tasks"] == 1 and got["legacy_tasks_skipped"] == 0
    _use_db(monkeypatch, trusted)
    assert store.indexed_task(SITE, task) is not None
    assert _remap(monkeypatch, tmp_path) == 2
    assert store.indexed_task(SITE, task)["params"] == {"title": "Sharp Objects"}
    row = store.conn().execute("SELECT map_version, code_sha FROM task_index WHERE site=? AND task_key=?",
                               (SITE, task)).fetchone()
    assert row == (None, hashlib.sha256(CODE.encode("utf-8")).hexdigest())


def test_schema_1_lib_imports_shapes_but_no_exact_tasks(tmp_path, monkeypatch):
    """A schema-1 bundle holds the old lowercased key, not the original task text: shapes only, even if trusted."""
    db, atlas = _fixture(tmp_path)
    out = tmp_path / "lib.json"
    replay_lib.export(db, out, atlas=atlas)
    lib = json.loads(out.read_text(encoding="utf-8"))
    assert lib["schema_version"] == 3 and lib["tasks"][0]["task_text"] == "title of sharp objects"
    lib["schema_version"] = 1
    for task in lib["tasks"]:
        task.pop("task_text")
    old = tmp_path / "v1.json"
    old.write_text(json.dumps(lib), encoding="utf-8")
    got = replay_lib.import_(old, tmp_path / "v1.db", atlas=atlas, trust_legacy_tasks=True)
    assert got["tasks"] == 0 and got["shapes"] == 1 and got["legacy_key_tasks_skipped"] == 1
    _use_db(monkeypatch, tmp_path / "v1.db")
    assert store.all_indexed() == [] and store.indexed_task(SITE, "title of sharp objects") is None
    assert store.shapes_for(SITE)[0]["shape"] == "title of {title}"
    # a throwaway library for the nightly sweep may replay them by their key
    got = replay_lib.import_(old, tmp_path / "sweep.db", atlas=atlas, trust_legacy_tasks=True, legacy_keys=True)
    assert got["tasks"] == 1 and got["legacy_key_tasks_skipped"] == 0
    _use_db(monkeypatch, tmp_path / "sweep.db")
    assert len(store.all_indexed()) == 1


def test_export_keeps_shape_but_not_legacy_key_task(tmp_path):
    db, atlas = _fixture(tmp_path)
    with store.tx(store.connect(db)) as c:
        c.execute("UPDATE task_index SET task_text=NULL")  # a row written before exact keys held task_text
    got = replay_lib.export(db, tmp_path / "lib.json", atlas=atlas)
    assert got["tasks"] == 0 and got["shapes"] == 1 and got["skipped"]["legacy_key_tasks"] == 1


def test_import_refuses_tampering_and_existing_db(tmp_path):
    db, atlas = _fixture(tmp_path)
    out = tmp_path / "lib.json"
    replay_lib.export(db, out, atlas=atlas)
    with pytest.raises(replay_lib.LibError, match="exists"):
        replay_lib.import_(out, db, atlas=atlas)
    lib = json.loads(out.read_text(encoding="utf-8"))
    k = next(iter(lib["chunks"]))
    lib["chunks"][k] += "\nimport os"
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(lib), encoding="utf-8")
    with pytest.raises(replay_lib.LibError, match="sha256"):
        replay_lib.import_(bad, tmp_path / "x.db", atlas=atlas)
    (atlas / "maps" / SITE / "v1.json").write_text(json.dumps({**MAP, "templates": []}), encoding="utf-8")
    with pytest.raises(replay_lib.LibError, match="committed map changed"):
        replay_lib.import_(out, tmp_path / "y.db", atlas=atlas)
    assert not (tmp_path / "x.db").exists() and not (tmp_path / "y.db").exists()


def test_committed_library_has_no_private_data():
    f = ROOT / "eval" / "replay_lib.json"
    if not f.exists():
        pytest.skip("no committed replay_lib.json")
    text = f.read_text(encoding="utf-8")
    assert f.stat().st_size < 500_000
    lib = json.loads(text)
    assert lib["tasks"] and not any("#" in t["site"] for t in lib["tasks"])
    for bad in ("C:\\\\Users", "/home/", "maps_private", "data/auth", "set-cookie", "storage_state\""):
        assert bad.lower() not in text.lower(), bad


# --- globe guards -------------------------------------------------------------------------------------------------

def _globe(monkeypatch, argv, sweep=None):
    from atlas import drift
    from eval import globe
    calls = []
    monkeypatch.setattr(drift, "sweep", sweep or (lambda run, check, site=None: calls.append(1) or {
        "counts": {"pass": 0, "drift": 0, "broken": 0, "healed": 0}, "rows": [], "total": 0}))
    monkeypatch.setattr(sys, "argv", ["globe", *argv])
    return globe.main(), calls


def test_min_scripts_fails_on_missing_db(tmp_path, monkeypatch, capsys):
    _use_db(monkeypatch, tmp_path / "nope.db")
    code, calls = _globe(monkeypatch, ["--min-scripts", "1"])
    assert code == 2 and not calls
    err = capsys.readouterr().err
    assert "does not exist" in err and "ATLAS_DB" in err and "nope.db" in err
    assert not (tmp_path / "nope.db").exists()  # the guard never creates an empty library


def test_min_scripts_fails_on_empty_or_wrong_site(tmp_path, monkeypatch, capsys):
    db, atlas = _fixture(tmp_path)
    _use_db(monkeypatch, db)
    code, calls = _globe(monkeypatch, ["--min-scripts", "2"])
    assert code == 2 and not calls and "1 indexed task(s)" in capsys.readouterr().err
    code, calls = _globe(monkeypatch, ["--min-scripts", "1", "--site", "devdocs.io"])
    assert code == 2 and not calls and "on devdocs.io" in capsys.readouterr().err
    code, calls = _globe(monkeypatch, ["--min-scripts", "1", "--site", SITE])
    assert code == 0 and calls


def test_default_keeps_empty_sweep_behaviour(tmp_path, monkeypatch):
    _use_db(monkeypatch, tmp_path / "empty.db")
    code, calls = _globe(monkeypatch, [])
    assert code == 0 and calls


def test_ci_refuses_heal_and_blocks_model_calls(tmp_path, monkeypatch, capsys):
    from atlas import llm
    db, _ = _fixture(tmp_path)
    _use_db(monkeypatch, db)
    code, calls = _globe(monkeypatch, ["--ci", "--heal", "gpt-6.1-sol"])
    assert code == 2 and not calls and "--ci refuses --heal" in capsys.readouterr().err
    monkeypatch.setattr(llm, "call", llm.call)  # restored after the test

    def sweep(run, check, site=None):
        with pytest.raises(RuntimeError, match="model call blocked"):
            llm.call("gpt-6.1-sol", "s", "u")
        return {"counts": {"pass": 0, "drift": 0, "broken": 0, "healed": 0}, "rows": [], "total": 0}
    code, _ = _globe(monkeypatch, ["--ci", "--min-scripts", "1"], sweep=sweep)
    assert code == 0


def test_replay_lib_cli_reports_errors(tmp_path, capsys):
    assert replay_lib.main(["export", "--db", str(tmp_path / "missing.db"), "--out", str(tmp_path / "o.json")]) == 2
    assert "no library DB" in capsys.readouterr().err
    assert not (tmp_path / "o.json").exists()


def test_round_trip_preserves_contract_key_and_unknown_contract_is_shape_only(tmp_path, monkeypatch):
    db, atlas = _fixture(tmp_path)
    out = tmp_path / "lib.json"
    replay_lib.export(db, out, atlas=atlas)
    lib = json.loads(out.read_text(encoding="utf-8"))
    assert lib["tasks"][0]["contract_key"] == ""

    imported = tmp_path / "imported.db"
    replay_lib.import_(out, imported, atlas=atlas)
    _use_db(monkeypatch, imported)
    assert store.indexed_task(SITE, "title of sharp objects") is not None

    for task in lib["tasks"]:
        task["contract_key"] = None
    unknown = tmp_path / "unknown.json"
    unknown.write_text(json.dumps(lib), encoding="utf-8")
    unknown_db = tmp_path / "unknown.db"
    got = replay_lib.import_(unknown, unknown_db, atlas=atlas, trust_legacy_tasks=True)
    assert got["tasks"] == 0 and got["unknown_contract_tasks_skipped"] == 1
    _use_db(monkeypatch, unknown_db)
    assert store.indexed_task(SITE, "title of sharp objects") is None
    assert store.shapes_for(SITE)  # shape reuse survives; exact reuse does not
