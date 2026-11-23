"""Offline checks for failure bundles (eval/bundles.py) and the opt-in globe hook. No model, no network."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT))

from eval import bundles  # noqa: E402

REQUIRED = {"schema_version", "task_id", "prompt", "site", "eval_name", "run_id", "status", "map_version",
            "saved_shape", "generated_script", "failing_step", "error", "traceback", "screenshot", "final_answer",
            "verifier", "started_at", "finished_at", "duration_s", "git_sha", "atlas_spend"}


def _all_bundles(d):
    return sorted(Path(d).rglob("bundle.json"))


def test_forced_failure_writes_one_bundle(tmp_path):
    script = tmp_path / "s.py"
    script.write_text("def run(page, params):\n    return 1\n")
    p = bundles.write_bundle("r1", "unit", "t1", out_dir=tmp_path, prompt="What costs?", site="books.toscrape.com",
                             status="broken", map_version=3, generated_script=bundles.read_script(script),
                             error="TimeoutError", verifier={"verdict": "fail", "why": "no answer", "quote": None})
    assert p == tmp_path / "r1" / bundles.task_dir("t1") / "bundle.json"
    assert p.parent.name.startswith("t1-") and len(p.parent.name) == len("t1-") + 10
    assert _all_bundles(tmp_path) == [p]
    b = json.loads(p.read_text(encoding="utf-8"))
    assert REQUIRED <= set(b)
    assert b["schema_version"] == 1 and b["status"] == "broken" and b["map_version"] == 3
    assert b["saved_shape"] == "none" and b["generated_script"].startswith("def run")
    assert b["verifier"]["verdict"] == "fail"
    # deterministic layout: sorted keys, indent 2
    assert p.read_text(encoding="utf-8") == json.dumps(b, sort_keys=True, indent=2, ensure_ascii=False) + "\n"


def test_pass_writes_nothing(tmp_path):
    rep = {"rows": [{"site": "a.com", "task_key": "k", "status": s, "why": "", "drift": None, "s": 0.1}
                    for s in ("pass", "drift", "patched")]}
    assert bundles.globe_rows(rep, tmp_path, "r1") == []
    assert _all_bundles(tmp_path) == []


def test_long_text_truncated(tmp_path):
    p = bundles.write_bundle("r", "unit", "t", out_dir=tmp_path, generated_script="x" * 10000,
                             traceback="y" * 9000, error="z" * 5000, verifier={"why": "w" * 5000})
    b = json.loads(p.read_text(encoding="utf-8"))
    assert "\n...[truncated 6000 chars]...\n" in b["generated_script"]
    assert len(b["generated_script"]) < 4100
    assert b["traceback"].endswith("...[truncated 5000 chars]")
    assert b["error"].endswith("...[truncated 4000 chars]")
    assert b["verifier"]["why"].endswith("...[truncated 4000 chars]")
    assert p.stat().st_size < 32 * 1024


def test_ids_sanitised(tmp_path):
    p = bundles.write_bundle("2026/11 23:00", "unit", "../books.toscrape.com#login?q=a b", out_dir=tmp_path,
                             status="fail")
    assert p.resolve().is_relative_to(tmp_path.resolve())
    for part in p.relative_to(tmp_path).parts:
        assert all(c.isalnum() or c in "._-" for c in part)
    assert bundles.safe_id("") == "unnamed" and bundles.safe_id("...") == "unnamed"


def test_long_task_ids_sharing_a_prefix_do_not_collide(tmp_path):
    base = "site.example__" + "a very long task key that keeps going " * 5
    t1, t2 = base + "one", base + "two"
    assert bundles.safe_id(t1) == bundles.safe_id(t2)  # the old 120-char naming collided
    p1 = bundles.write_bundle("r", "unit", t1, out_dir=tmp_path, status="fail")
    p2 = bundles.write_bundle("r", "unit", t2, out_dir=tmp_path, status="fail")
    assert p1 != p2 and _all_bundles(tmp_path) == sorted([p1, p2])
    for p, t in ((p1, t1), (p2, t2)):
        assert len(p.parent.name) <= 60 + 1 + 10
        assert json.loads(p.read_text(encoding="utf-8"))["task_id"] == t  # full id kept in the bundle


HELPERS = ("# --- Atlas runtime helpers (inlined verbatim into generated scripts; no Atlas import needed) ---\n"
           "import json\n" + "def _helper():\n    pass\n" * 800 + "# --- end helpers ---\n")


def test_generated_script_elides_helpers(tmp_path):
    src = "# Atlas model-written script (shot 1). Task: x\n" + HELPERS + "\ndef run(page, params):\n    return 'END'\n"
    p = bundles.write_bundle("r", "unit", "t", out_dir=tmp_path, generated_script=src)
    s = json.loads(p.read_text(encoding="utf-8"))["generated_script"]
    assert s.startswith("# Atlas model-written script (shot 1). Task: x\n")
    assert f"# [atlas runtime helpers elided: {len(HELPERS) - 1} chars]\n" in s
    assert "_helper" not in s and "truncated" not in s
    assert s.endswith("def run(page, params):\n    return 'END'\n")
    # no markers: unchanged
    assert bundles.elide_helpers("def run(page, params):\n    pass\n") == "def run(page, params):\n    pass\n"


def test_generated_script_over_cap_keeps_head_and_tail(tmp_path):
    body = "".join(f"    step_{i}(page)\n" for i in range(600))
    src = "# header\n" + HELPERS + "def run(page, params):\n" + body + "    return 'TAIL_OF_RUN'\n"
    p = bundles.write_bundle("r", "unit", "t", out_dir=tmp_path, generated_script=src)
    s = json.loads(p.read_text(encoding="utf-8"))["generated_script"]
    assert s.startswith("# header\n# [atlas runtime helpers elided:")
    assert "def run(page, params):" in s and s.endswith("    return 'TAIL_OF_RUN'\n")
    assert "...[truncated " in s and len(s) < 4100


def test_writer_errors_do_not_raise(tmp_path, capsys):
    blocker = tmp_path / "file"
    blocker.write_text("not a dir")
    assert bundles.write_bundle("r", "unit", "t", out_dir=blocker, status="fail") is None
    assert "[bundles] warning" in capsys.readouterr().err
    # a broken store lookup only loses that field
    rep = {"rows": [{"site": "a.com", "task_key": "k", "status": "broken", "why": "x", "drift": None, "s": 1}]}

    def boom(*a):
        raise RuntimeError("db gone")
    assert len(bundles.globe_rows(rep, tmp_path / "ok", "r", entry_of=boom, version_of=boom)) == 1


def test_globe_rows_to_bundles(tmp_path, monkeypatch):
    """Drive globe.main with a fake sweep: one broken row -> one bundle, pass/drift rows -> none."""
    from atlas import drift, store
    from eval import globe
    script = tmp_path / "saved.py"
    script.write_text("def run(page, params):\n    return read_field(page, 'a.crumb')\n")
    rows = [{"site": "books.toscrape.com", "task_key": "price of sharp objects", "status": "pass", "drift": None,
             "why": "", "s": 0.5},
            {"site": "books.toscrape.com", "task_key": "upc of sharp objects", "status": "drift",
             "drift": {"template_got": "book_v2"}, "why": "", "s": 0.4},
            {"site": "books.toscrape.com", "task_key": "category of sharp objects", "status": "broken",
             "drift": None, "why": "answer not on the final page", "s": 1.2}]
    monkeypatch.setattr(drift, "sweep", lambda run, check, site=None: {
        "counts": {"pass": 1, "drift": 1, "broken": 1, "healed": 1}, "rows": [dict(r) for r in rows], "total": 3})
    monkeypatch.setattr(store, "indexed_task", lambda site, key: {"key": "shape#category", "path": str(script),
                                                                   "params": {"title": "Sharp Objects"}})
    monkeypatch.setattr(store, "active_version", lambda site: 7)
    out = tmp_path / "bundles"
    monkeypatch.setattr(sys, "argv", ["globe", "--bundles", str(out), "--run-id", "T1", "--json"])
    assert globe.main() == 0
    got = _all_bundles(out)
    assert len(got) == 1
    b = json.loads(got[0].read_text(encoding="utf-8"))
    assert b["eval_name"] == "globe" and b["run_id"] == "T1" and b["status"] == "broken"
    assert b["map_version"] == 7 and b["saved_shape"] == "shape#category"
    assert "a.crumb" in b["generated_script"] and b["error"] == "answer not on the final page"
    assert b["atlas_spend"] == {"llm_calls": 0, "usd": 0.0}


def test_globe_without_flag_writes_nothing(tmp_path, monkeypatch):
    from atlas import drift
    from eval import globe
    monkeypatch.setattr(drift, "sweep", lambda run, check, site=None: {
        "counts": {"pass": 0, "drift": 0, "broken": 1, "healed": 0},
        "rows": [{"site": "a.com", "task_key": "k", "status": "broken", "drift": None, "why": "x", "s": 1}],
        "total": 1})
    monkeypatch.setattr(bundles, "DEFAULT_DIR", tmp_path / "default")
    monkeypatch.setattr(sys, "argv", ["globe", "--json"])
    assert globe.main() == 0
    assert _all_bundles(tmp_path) == []


def test_solve_bundle_from_solve_result(tmp_path):
    out = {"answer": None, "verified": False, "errors": ["verify: fail"], "scripts": [], "llm_calls": 2,
           "usd": 0.01, "map_version": 4, "shape_key": "s#1",
           "last_run": {"answer": None, "unverified_answer": "£1", "error": None},
           "verdicts": [{"verdict": "fail", "reason": "wrong book", "answer_span": "£1"}]}
    p = bundles.solve_bundle(tmp_path, "r", "shape_eval", {"id": "A_t1", "site": "a.com", "task": "q?"}, out,
                             bundles.solve_status(out, False), phase="A")
    b = json.loads(p.read_text(encoding="utf-8"))
    assert b["status"] == "fail" and b["final_answer"] == "£1" and b["saved_shape"] == "s#1"
    assert b["verifier"] == {"verdict": "fail", "why": "wrong book", "quote": "£1"}
    assert b["extra"] == {"phase": "A"} and b["atlas_spend"]["llm_calls"] == 2
