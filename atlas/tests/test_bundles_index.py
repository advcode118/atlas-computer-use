"""Offline checks for the failure-bundle index (build_index / write_index) and the list/show/index CLI."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT))

from eval import bundles  # noqa: E402


def _mk(out_dir, run_id, task_id, **fields):
    return bundles.write_bundle(run_id, "globe", task_id, out_dir=out_dir, site="a.com",
                                status="broken", **fields)


def test_index_lists_runs_newest_first(tmp_path):
    _mk(tmp_path, "20260101T000000Z", "old_task", error="old broke")
    _mk(tmp_path, "20260102T000000Z", "new_b", error="broke b")
    _mk(tmp_path, "20260102T000000Z", "new_a", error="broke a")
    idx = bundles.build_index(tmp_path)
    assert idx["schema_version"] == 1 and idx["skipped"] == 0
    assert [r["run_id"] for r in idx["runs"]] == ["20260102T000000Z", "20260101T000000Z"]
    run = idx["runs"][0]
    assert run["n_bundles"] == 2
    assert [b["task_id"] for b in run["bundles"]] == ["new_a", "new_b"]
    b = run["bundles"][0]
    assert b["path"] == f"20260102T000000Z/{bundles.task_dir('new_a')}/bundle.json"
    assert b["one_line"] == "a.com | broken | broke a" and b["final_url"] is None
    assert b["eval_name"] == "globe" and b["site"] == "a.com" and b["status"] == "broken"
    # deterministic apart from generated_at
    idx2 = bundles.build_index(tmp_path)
    idx2["generated_at"] = idx["generated_at"]
    assert idx == idx2


def test_index_one_line_answer_and_final_url(tmp_path):
    _mk(tmp_path, "r1", "t", error="answer length 19 outside 20-88", final_answer="A" * 100,
        extra={"final_url": "https://shakespeare.mit.edu/x.html", "drift": None})
    b = bundles.build_index(tmp_path)["runs"][0]["bundles"][0]
    assert b["one_line"] == "a.com | broken | answer length 19 outside 20-88 | answer: " + "A" * 60
    assert b["final_url"] == "https://shakespeare.mit.edu/x.html"
    _mk(tmp_path, "r2", "t", error="e" * 300)
    b = bundles.build_index(tmp_path)["runs"][0]["bundles"][0]
    assert b["one_line"] == "a.com | broken | " + "e" * 120


def test_corrupt_bundle_is_skipped(tmp_path):
    _mk(tmp_path, "r1", "ok", error="e")
    bad = tmp_path / "r1" / "bad"
    bad.mkdir(parents=True)
    (bad / "bundle.json").write_text("{not json", encoding="utf-8")
    weirder = tmp_path / "r1" / "weird"
    weirder.mkdir()
    (weirder / "bundle.json").write_text("[1, 2]", encoding="utf-8")
    idx = bundles.build_index(tmp_path)
    assert idx["skipped"] == 2
    assert [b["task_id"] for b in idx["runs"][0]["bundles"]] == ["ok"]


def test_write_index_and_latest_md(tmp_path):
    _mk(tmp_path, "20260101T000000Z", "old_task", error="old error")
    _mk(tmp_path, "20260102T000000Z", "new_task", error="new error")
    p = bundles.write_index(tmp_path)
    assert p == tmp_path / "index.json"
    idx = json.loads(p.read_text(encoding="utf-8"))
    assert [r["run_id"] for r in idx["runs"]] == ["20260102T000000Z", "20260101T000000Z"]
    latest = (tmp_path / "LATEST.md").read_text(encoding="utf-8")
    assert "20260102T000000Z" in latest and "new_task" in latest
    assert "old_task" not in latest and "20260101T000000Z" not in latest


def test_cli_list_show_index(tmp_path, capsys):
    _mk(tmp_path, "20260101T000000Z", "old_task", error="old error")
    _mk(tmp_path, "20260102T000000Z", "new_task", error="new error")
    assert bundles.main(["list", "--dir", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "new_task" in out and "new error" in out and "old_task" not in out
    assert bundles.main(["list", "--dir", str(tmp_path), "--run", "20260101T000000Z"]) == 0
    out = capsys.readouterr().out
    assert "old_task" in out and "new_task" not in out
    assert bundles.main(["show", "20260102T000000Z", "new_task", "--dir", str(tmp_path)]) == 0
    b = json.loads(capsys.readouterr().out)
    assert b["task_id"] == "new_task" and b["error"] == "new error"
    # show also takes the directory name or a unique prefix of it
    for arg in (bundles.task_dir("new_task"), "new_t"):
        assert bundles.main(["show", "20260102T000000Z", arg, "--dir", str(tmp_path)]) == 0
        assert json.loads(capsys.readouterr().out)["task_id"] == "new_task"
    _mk(tmp_path, "20260102T000000Z", "new_task_2", error="e2")
    assert bundles.main(["show", "20260102T000000Z", "new_t", "--dir", str(tmp_path)]) == 1
    assert "ambiguous" in capsys.readouterr().err
    assert bundles.main(["show", "20260102T000000Z", "nope", "--dir", str(tmp_path)]) == 1
    capsys.readouterr()
    assert bundles.main(["index", "--dir", str(tmp_path)]) == 0
    capsys.readouterr()
    assert (tmp_path / "index.json").is_file() and (tmp_path / "LATEST.md").is_file()
