import json
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from atlas import scriptgen as sg, store
from eval import dev3
from eval import replay_bench as rb


@pytest.fixture
def bench(tmp_path, monkeypatch):
    task = {"id": "fixture", "kind": "value", "task": "Find the example", "site": "example.test",
            "start_url": "https://example.test/"}
    source = tmp_path / "source.db"
    script = tmp_path / "original.py"
    original = "old helpers\n# --- end helpers ---\ndef run(page):\n    return 'on disk'\n_OBS_JS = ''\n"
    body = "def run(page):\n    return 'in store'"
    script.write_text(original, encoding="utf-8")
    with closing(store.connect(source)) as c, c:
        c.execute("INSERT INTO active(site, version) VALUES (?, 1)", (task["site"],))
        c.execute("INSERT INTO shapes(site, shape_key, shape, slots_json, path, code) VALUES (?, 's', 's', '{}', ?, ?)",
                  (task["site"], str(script), original.replace("on disk", "in store")))
        c.execute("INSERT INTO task_index(site, task_key, shape_key, params_json) VALUES (?, ?, 's', '{}')",
                  (task["site"], store._task_key(task["task"])))

    probe = tmp_path / "probe.py"
    probe.write_text("# fixture probe\n", encoding="utf-8")
    script_first = tmp_path / "script_first.py"
    script_first.touch()
    out = tmp_path / "replay_bench_fixture.jsonl"
    run_dir = out.with_suffix("")
    monkeypatch.setattr(rb, "SRC_DB", source)
    monkeypatch.setattr(rb, "BENCH_DB", tmp_path / "default.db")
    monkeypatch.setattr(rb, "SCRIPTS", tmp_path / "default_scripts")
    monkeypatch.setattr(rb, "OUT", out)
    monkeypatch.setattr(rb, "all_tasks", lambda: {store._task_key(task["task"]): task})
    monkeypatch.setattr(dev3, "_cu", lambda: {"probe": SimpleNamespace(__file__=str(probe)),
                                             "script_first": SimpleNamespace(__file__=str(script_first))})
    monkeypatch.setattr(dev3, "grade", lambda task, run: {"pass": True})
    monkeypatch.setattr(rb.llm, "call", rb._no_model)
    monkeypatch.setattr(store, "DB", source)
    monkeypatch.setattr(store, "SCRIPT_CACHE", tmp_path / "cache")
    monkeypatch.setattr(sg, "OUT", tmp_path)
    monkeypatch.setattr(sg, "RT", sg.RT)
    monkeypatch.setattr(sg, "COMPILE_THREADS", [])
    for flag in rb.CONFIGS["cold"]:
        monkeypatch.setenv(flag, os.environ.get(flag, ""))

    def browser(*args, **kwargs):
        pytest.fail("unexpected browser call")

    monkeypatch.setattr(sg, "execute", browser)
    monkeypatch.setattr(sg, "solve_script", lambda *args, **kwargs: {"last_run": {"answer": "fixture"}})

    def run(*args, configs="cold,warm"):
        monkeypatch.setattr(sys, "argv", ["replay_bench", "--rounds", "1", "--configs", configs,
                                         "--tag", "_fixture", *args])
        rb.main()

    return SimpleNamespace(task=task, source=source, script=script, body=body, probe=probe, out=out,
                           run_dir=run_dir, manifest=run_dir / "manifest.json", run=run)


@pytest.mark.parametrize("missing", [True, False], ids=["stored-source", "stale-stored-source"])
def test_prepare_reemits_path_and_source(bench, tmp_path, missing):
    if missing:
        bench.script.unlink()
    db, scripts = tmp_path / "custom.db", tmp_path / "custom_scripts"
    assert rb.prepare(db, scripts) == [bench.task]
    assert (store.DB, sg.OUT) == (db, scripts)
    with closing(sqlite3.connect(db)) as c:
        path, code = c.execute("SELECT path, code FROM shapes").fetchone()
    emitted = Path(path)
    assert emitted.is_relative_to(scripts)
    assert emitted.read_text(encoding="utf-8") == code
    assert sg._code_of(path) == (bench.body if missing else bench.body.replace("in store", "on disk"))
    assert "def run_in_browser" in code
    emitted.unlink()
    materialized = store.indexed_task(bench.task["site"], bench.task["task"])["path"]
    assert Path(materialized).read_text(encoding="utf-8") == code
    with closing(sqlite3.connect(bench.source)) as c:
        assert c.execute("SELECT path FROM shapes").fetchone() == (str(bench.script),)


def test_arms_isolate_paths_and_compile_writes(bench, monkeypatch):
    cfgs = ("warm_http", "warm_http_wide")
    precompiled = []
    solved = []
    site, task_text = bench.task["site"], bench.task["task"]

    def execute(path, **kwargs):
        assert path.is_relative_to(sg.OUT)
        precompiled.append((store.DB.stem, os.environ["ATLAS_HTTP"], os.environ["ATLAS_HTTP_WIDE"]))
        return {"answer": "fixture"}

    def build(*args, wide=None, **kwargs):
        wide = os.environ["ATLAS_HTTP_WIDE"] == "1" if wide is None else wide
        return {"wide": wide}, "ok"

    class PendingCompile:
        def join(self):
            store.shape_used(site, "s", True)

    def solve(task, model, **kwargs):
        assert model == "none"
        assert bench.manifest.is_file()
        cfg = store.DB.stem
        assert store.DB == bench.run_dir / f"{cfg}.db"
        assert sg.OUT == bench.run_dir / f"{cfg}_scripts"
        ix = store.indexed_task(site, task_text)
        assert Path(ix["path"]).is_relative_to(sg.OUT)
        assert ix["uses"] == 0
        assert store.compiled_for(site, task_text)["wide"] == (cfg == cfgs[1])
        solved.append(cfg)
        sg.COMPILE_THREADS.append(PendingCompile())
        return {"last_run": {"answer": "fixture"}}

    monkeypatch.setattr(sg, "execute", execute)
    monkeypatch.setattr(sg, "reuse_check", lambda *args, **kwargs: None)
    monkeypatch.setattr(rb.compiled, "build", build)
    monkeypatch.setattr(sg, "solve_script", solve)
    bench.run(configs=",".join(cfgs))
    assert precompiled == [(cfgs[0], "1", "0"), (cfgs[1], "1", "1")]
    assert solved == list(cfgs)
    for cfg in cfgs:
        with closing(sqlite3.connect(bench.run_dir / f"{cfg}.db")) as c:
            assert c.execute("SELECT uses FROM shapes").fetchone() == (1,)
    why = json.loads(bench.out.with_name("replay_bench_fixture_compile.json").read_text(encoding="utf-8"))
    assert why == {"fixture": {"narrow": "ok", "wide": "ok"}}


@pytest.mark.parametrize("differing", ["grader_hash", "task_hash", "model", "flags"])
def test_resume_rejects_mismatch_without_touching_artifacts(bench, monkeypatch, capsys, differing):
    bench.run()
    before = {p: p.read_bytes() for p in (*bench.run_dir.rglob("*"), bench.out) if p.is_file()}
    args = ["--resume"]
    if differing == "grader_hash":
        bench.probe.write_text("# edited outside the Atlas checkout\n", encoding="utf-8")
    elif differing == "task_hash":
        bench.task["answer_format"] = "edited"
    elif differing == "model":
        monkeypatch.setattr(rb, "MODEL", "different-model")
    else:
        args += ["--rounds", "2"]
    with pytest.raises(SystemExit) as exc:
        bench.run(*args)
    assert exc.value.code == 2
    assert f"cannot resume: manifest differs in {differing}" in capsys.readouterr().err
    assert all(p.read_bytes() == contents for p, contents in before.items())


def test_resume_requires_manifest(bench, capsys):
    bench.out.write_text("existing rows\n", encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        bench.run("--resume")
    assert exc.value.code == 2
    assert "cannot resume: missing manifest" in capsys.readouterr().err
    assert bench.out.read_text(encoding="utf-8") == "existing rows\n"


def test_resume_keeps_stores_and_skips_completed_rows(bench, monkeypatch):
    site = bench.task["site"]
    seen = []

    def solve(task, model, **kwargs):
        cfg = store.DB.stem
        seen.append(cfg)
        if cfg == "warm" and seen == ["cold", "warm"]:
            store.shape_used(site, "s", False)
            raise RuntimeError("interrupted")
        assert store.indexed_task(site, task["task"])["fails"] == int(cfg == "warm")
        return {"last_run": {"answer": "fixture"}}

    monkeypatch.setattr(sg, "solve_script", solve)
    with pytest.raises(RuntimeError, match="interrupted"):
        bench.run()
    first = bench.out.read_bytes()
    manifest = bench.manifest.read_bytes()
    bench.run("--resume")
    assert seen == ["cold", "warm", "warm"]
    assert bench.manifest.read_bytes() == manifest
    assert bench.out.read_bytes().startswith(first)
    assert [json.loads(row)["cfg"] for row in bench.out.read_text(encoding="utf-8").splitlines()] == ["cold", "warm"]


def test_resume_without_selected_tasks(bench):
    bench.run("--tasks", "unknown")
    assert not bench.out.exists()
    bench.run("--tasks", "unknown", "--resume")
    assert not bench.out.exists()


def test_timeout_bench_validates_the_original_wrapper_before_reemitting(tmp_path, monkeypatch):
    """The timeout benchmark must not turn a plain or tampered artifact into a current-wrapper benchmark script."""
    from eval import timeout_bench as tb

    root = tmp_path / "root"
    model_dir = root / "generated" / "example.test" / "model"
    model_dir.mkdir(parents=True)
    (root / "atlas").mkdir()
    (root / "atlas" / "rt.py").write_text(sg.RT, encoding="utf-8")
    (model_dir / "plain.py").write_text("def run(page, params):\n    return 'x'\n", encoding="utf-8")
    monkeypatch.setattr(tb, "ROOT", root)
    monkeypatch.setattr(tb, "SCRIPTS", root / "bench_scripts")
    monkeypatch.setattr(sg, "OUT", tmp_path / "out")
    monkeypatch.setattr(sg, "RT", sg.RT)
    events = []
    real_split = tb.wrapper.split

    def split(text):
        events.append("split")
        return real_split(text)

    monkeypatch.setattr(tb.wrapper, "split", split)
    monkeypatch.setattr(sg, "_code_of", lambda path: events.append("extract"))
    monkeypatch.setattr(sg, "write_file", lambda *a, **k: events.append("write") or tmp_path / "emitted.py")

    with pytest.raises(ValueError, match="plain script where a wrapped model-written script was required"):
        tb.prepare(None)

    assert events == ["split"]
