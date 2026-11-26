"""Exercise the Atlas tool CLIs on synthetic data without crawling or calling a model."""

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from eval.dev3 import cu_root

TOOLS = Path(__file__).resolve().parents[1] / "tools"
OBSERVATIONS = Path(__file__).resolve().parent / "fixtures" / "atlas_page_sizes.json"


def run_tool(tmp_path, script, *args):
    return subprocess.run(
        [sys.executable, str(TOOLS / script), *map(str, args)],
        cwd=tmp_path, check=True, capture_output=True, text=True,
    ).stdout


def write_jsonl(path, rows):
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def test_page_sizes_offline(tmp_path):
    output = tmp_path / "page_sizes.json"
    stdout = run_tool(tmp_path, "page_sizes.py", "--observations", OBSERVATIONS, "--output", output)
    assert stdout.strip() == "30 https://example.test/page {'missing': -1}"
    assert json.loads(output.read_text(encoding="utf-8")) == [
        {
            "url": "https://example.test/page",
            "chars": 30,
            "sets": ["fixture", "other"],
            "answer_pos": {"heading": 0, "first_match": 17, "missing": -1},
        },
    ]


def test_rescore_whole_page(tmp_path):
    if not (cu_root() / "bench" / "probe.py").is_file():
        pytest.skip("read-only CU benchmark checkout not available")
    url = "https://example.test/page"
    task = {
        "id": "fixture",
        "prelabel_url": url,
        "check_url_contains": "/page",
        "end_markers": {"host": "example.test", "url_contains": "/page", "path_suffix": "/page",
                        "answer_in_text": "Zebra"},
    }
    (tmp_path / "tasks.json").write_text(json.dumps([task]), encoding="utf-8")
    labels = {"labels": {"fixture": {"final_url": f"{url}/other", "answer": "zebra"}}}
    (tmp_path / "labels.json").write_text(json.dumps(labels), encoding="utf-8")
    pages = tmp_path / "pages"
    pages.mkdir()
    key = hashlib.md5(url.encode(), usedforsecurity=False).hexdigest()
    (pages / f"{key}.txt").write_text("x " * 4100 + "Zebra", encoding="utf-8")
    results = tmp_path / "results"
    results.mkdir()
    write_jsonl(results / "dev3_shape_claude-sonnet_h5_fixture.jsonl", [
        {"task_id": "fixture", "phase": "text", "correct": False, "answer": "Zebra",
         "grade_reason": "answer is not in the page text"},
        {"task_id": "fixture", "phase": "url", "correct": False, "answer": "Zebra",
         "grade_reason": "URL did not match"},
        {"task_id": "fixture", "phase": "pass", "correct": True, "answer": "Zebra"},
    ])

    stdout = run_tool(tmp_path, "rescore_whole_page.py", "--heldout-dir", tmp_path, "fixture")
    assert stdout.splitlines()[0] == (
        "fixture: old 1/3  new 2/3  newly passing 1 (label-exact 1/1)  "
        "ungradable 0  proxy-cross-check of stored passes: 1/1"
    )
    saved = tmp_path / "rescore" / "rescore_whole_page.json"
    text, non_text, stored_pass = json.loads(saved.read_text(encoding="utf-8"))["fixture"]
    assert text["new"] is True and text["proxy_old8000"] is False
    assert text["proxy_url"] == url and text["answer_pos"] == 8200
    assert non_text["new"] is False and "proxy_old8000" not in non_text
    assert stored_pass["new"] is True and stored_pass["proxy_check"] is True


def test_rescore_dev3_stored(tmp_path):
    if not (cu_root() / "bench" / "probe.py").is_file():
        pytest.skip("read-only CU benchmark checkout not available")
    task_id = "dev3_value_crummy_bs3"
    observation = {
        "final_url": "https://www.crummy.com/software/BeautifulSoup/",
        "final_text": "x " * 4100 + "3.2.2",
        "answer": "3.2.2",
    }
    results = tmp_path / "stored.jsonl"
    write_jsonl(results, [{"task_id": task_id, **observation}, {"id": task_id, "last_run": observation},
                          {"task_id": "unknown"}])
    stdout = run_tool(tmp_path, "rescore_dev3_stored.py", results)
    assert stdout.strip() == (
        f"stored.jsonl: rows 2 old 0 new 2 text-at-cap 2 flips [('{task_id}', False, True), "
        f"('{task_id}', False, True)]"
    )
