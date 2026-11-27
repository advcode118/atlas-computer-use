"""Offline checks for the CI replay path: globe's --min-scripts / --ci guards and the replay_lib export/import
round trip on a tiny fixture library. No model, no network, no browser."""
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT))

from atlas import auth, scriptgen, store  # noqa: E402
from eval import replay_lib  # noqa: E402

SITE = "books.toscrape.com"
MAP = {"site": SITE, "version": 1, "parent": None, "templates": [{"id": "book", "patterns": ["/catalogue/"]}]}
CODE = "# header\nimport json\n\n\ndef run(page, params):\n    return params['title']\n\n\n# tail\n"


def _fixture(tmp_path, *, signed_in=False, live=False, code_in_db=True, commit_script=False, site=SITE,
             script_path=None):
    """A source library (atlas.db) + a fake atlas tree (maps/, generated/) under tmp_path."""
    atlas = tmp_path / "repo" / "atlas"
    map_dir = auth.export_dir(atlas / "maps", site)
    map_dir.mkdir(parents=True)
    (map_dir / "v1.json").write_text(json.dumps({**MAP, "site": site}, indent=1), encoding="utf-8")
    foreign = (str(script_path) if script_path is not None
               else rf"C:\Users\someone\elsewhere\atlas\generated\{site}\model\title_abc123.py")
    if commit_script:
        f = atlas / "generated" / site / "model" / "title_abc123.py"
        f.parent.mkdir(parents=True)
        f.write_text(CODE, encoding="utf-8")
    db = tmp_path / "src.db"
    c = store.connect(db)
    sites = [site] + (["the-internet.herokuapp.com#member"] if signed_in else [])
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
        store.upsert(c, "task_index", {"site": s, "task_key": "title of sharp objects", "shape_key": "k1",
                                       "params_json": json.dumps({"title": "Sharp Objects"}), "map_version": 1,
                                       "answer_sig_json": "{}", "verified_at": "t"})
    c.commit()
    c.close()
    return db, atlas


def _use_db(monkeypatch, path):
    monkeypatch.setattr(store, "DB", Path(path))
    monkeypatch.setattr(store, "DB_URL", None)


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
                                    "params": {"title": "Sharp Objects"}}]
    assert store.active_version(SITE) == 1 and store.get(SITE) == MAP
    e = store.indexed_task(SITE, "Title of Sharp Objects")
    assert e["template"] == "book" and e["params"] == {"title": "Sharp Objects"}
    assert e["answer_sig"] == {"kind": "text"} and e["fingerprint"] == ["div.a"]
    assert Path(e["path"]).read_text(encoding="utf-8") == CODE
    assert Path(e["path"]).is_relative_to(tmp_path / "ci" / "replay_scripts")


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
    (auth.export_dir(atlas2 / "maps", SITE) / "v1.json").write_text("{}", encoding="utf-8")  # committed map differs
    got = replay_lib.export(db2, tmp_path / "b.json", atlas=atlas2)
    assert got["tasks"] == 0 and got["skipped"]["map_not_committed_tasks"] == 1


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
    (auth.export_dir(atlas / "maps", SITE) / "v1.json").write_text(json.dumps({**MAP, "templates": []}),
                                                                    encoding="utf-8")
    with pytest.raises(replay_lib.LibError, match="committed map changed"):
        replay_lib.import_(out, tmp_path / "y.db", atlas=atlas)
    assert not (tmp_path / "x.db").exists() and not (tmp_path / "y.db").exists()


def test_encoded_map_export_is_read_on_export(tmp_path):
    site = "c:8080"
    db, atlas = _fixture(tmp_path, site=site)
    got = replay_lib.export(db, tmp_path / "lib.json", atlas=atlas)
    lib = json.loads((tmp_path / "lib.json").read_text(encoding="utf-8"))
    assert got["tasks"] == 1 and lib["sites"][site]["map_version"] == 1


def _slim_lib(tmp_path, site):
    m = {**MAP, "site": site}
    lib = {"schema_version": replay_lib.SCHEMA,
           "sites": {site: {"map_version": 1, "map_sha": replay_lib.map_sha(m)}},
           "shapes": [], "tasks": [], "chunks": {}}
    f = tmp_path / "slim-lib.json"
    f.write_text(json.dumps(lib), encoding="utf-8")
    return f


def _assert_slim_import(tmp_path, atlas, site):
    replay_lib.import_(_slim_lib(tmp_path, site), tmp_path / "imported.db", atlas=atlas)
    c = store.connect(tmp_path / "imported.db")
    try:
        assert c.execute("SELECT version FROM active WHERE site=?", (site,)).fetchone()[0] == 1
    finally:
        c.close()


def test_encoded_map_export_is_read_on_import(tmp_path):
    site = "c:8080"
    atlas = tmp_path / "repo" / "atlas"
    map_dir = auth.export_dir(atlas / "maps", site)
    map_dir.mkdir(parents=True)
    (map_dir / "v1.json").write_text(json.dumps({**MAP, "site": site}), encoding="utf-8")
    _assert_slim_import(tmp_path, atlas, site)


@pytest.mark.skipif(os.name == "nt", reason="legacy unencoded authority paths require POSIX filename rules")
def test_map_import_falls_back_to_legacy_unencoded_export(tmp_path):
    site = "c:8080"
    atlas = tmp_path / "repo" / "atlas"
    legacy = atlas / "maps" / site
    legacy.mkdir(parents=True)
    (legacy / "v1.json").write_text(json.dumps({**MAP, "site": site}), encoding="utf-8")
    _assert_slim_import(tmp_path, atlas, site)


def test_port_bearing_generated_scripts_round_trip_through_encoded_dirs(tmp_path, monkeypatch):
    site = "localhost:8080"
    atlas = tmp_path / "repo" / "atlas"
    monkeypatch.setattr(scriptgen, "OUT", atlas / "generated")
    code = "def run(page, params):\n    return params['title']\n"
    script = scriptgen.write_file(site, "title of x", code, 1)
    assert script.parent.parent.name == "localhost%3A8080"
    normal = scriptgen.write_file(SITE, "title of x", code, 1)
    assert normal.parent.parent.name == SITE

    db, atlas = _fixture(tmp_path, site=site, code_in_db=False, script_path=script)
    out = tmp_path / "lib.json"
    got = replay_lib.export(db, out, atlas=atlas)
    assert got["tasks"] == 1
    sc = json.loads(out.read_text(encoding="utf-8"))["shapes"][0]["script"]
    assert sc["repo_path"] == f"atlas/generated/localhost%3A8080/model/{script.name}"

    new = tmp_path / "ci" / "replay.db"
    replay_lib.import_(out, new, atlas=atlas)
    imported = tmp_path / "ci" / "replay_scripts" / "localhost%3A8080" / script.name
    assert imported.is_file() and imported.read_text(encoding="utf-8") == script.read_text(encoding="utf-8")


@pytest.mark.skipif(os.name != "nt", reason="drive-relative authority paths are a Windows filename hazard")
def test_legacy_map_fallback_rejects_drive_relative_paths(tmp_path):
    with pytest.raises(replay_lib.LibError, match="drive-relative"):
        replay_lib._map_file(tmp_path / "repo" / "atlas", "c:8080", 1)


@pytest.mark.skipif(os.name == "nt", reason="legacy unencoded authority paths require POSIX filename rules")
def test_legacy_map_fallback_rejects_symlink_escape(tmp_path):
    atlas = tmp_path / "repo" / "atlas"
    legacy = atlas / "maps" / "localhost:8080"
    legacy.mkdir(parents=True)
    outside = tmp_path / "outside.json"
    outside.write_text("{}", encoding="utf-8")
    (legacy / "v1.json").symlink_to(outside)
    with pytest.raises(replay_lib.LibError, match="escapes maps root"):
        replay_lib._map_file(atlas, "localhost:8080", 1)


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
