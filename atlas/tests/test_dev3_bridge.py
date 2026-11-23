"""Offline checks of the dev3 bridge: real dev3 tasks, the real CU grader, synthetic observations (no network, no
model). The live end-to-end check (real pages) is eval/dev3_check.py."""
import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT))
_spec = importlib.util.spec_from_file_location("atlas_eval_dev3", ROOT / "eval" / "dev3.py")
dev3 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dev3)
dev3.CU_ROOT = ROOT.parent  # Use the tasks and grader checked into this repo.
TASKS = {t["id"]: t for t in dev3.load_tasks()}

from atlas.baseline_runner import compose_page_text  # noqa: E402


def run(url, text, answer="x", error=None):
    return {"answer": answer, "final_url": url, "final_text": text, "run_error": error, "scripts": ["s.py"]}


def test_load():
    assert len(TASKS) == 40
    kinds = [t["kind"] for t in TASKS.values()]
    assert {k: kinds.count(k) for k in dev3.KINDS} == {"nav": 10, "value": 10, "search": 6, "form": 6, "title": 4, "spa": 4}
    t = TASKS["dev3_value_ffmpeg_codename"]
    assert t["site"] == "ffmpeg.org" and t["start_url"] == "https://ffmpeg.org/download.html" and t["task"].startswith("On the FFmpeg")
    assert dev3.load_tasks("form")[0]["kind"] == "form"


def test_nav_is_url_only():
    t = TASKS["dev3_nav_ffmpeg_ffprobe"]
    assert dev3.grade(t, run("https://ffmpeg.org/ffprobe.html", "", answer=""))["pass"] is True
    assert dev3.grade(t, run("https://ffmpeg.org/ffprobe.html", None, answer="anything"))["pass"] is True  # text not needed
    assert dev3.grade(t, run(t["start_url"], "ffprobe Documentation"))["pass"] is False
    assert dev3.grade(t, run("https://ffmpeg.org/ffprobe.html", "", error="TimeoutError"))["pass"] is False  # crashed run


def test_search_results_page_fails():
    t = TASKS["dev3_search_metacpan_moose"]
    assert dev3.grade(t, run("https://metacpan.org/pod/Moose", ""))["pass"] is True
    assert dev3.grade(t, run("https://metacpan.org/search?q=Moose", "Moose"))["pass"] is False


@pytest.mark.parametrize("tid,url,long_span_passes", [
    ("dev3_value_ffmpeg_codename", "https://ffmpeg.org/olddownload.html", False),
    ("dev3_form_demoqa_textbox", "https://demoqa.com/text-box", True),
    ("dev3_title_die_nl", "https://linux.die.net/man/1/nl", True),
    ("dev3_spa_letcode_total", "https://letcode.in/table", False),
])
def test_answer_tasks(tid, url, long_span_passes):
    t = TASKS[tid]
    exp = t["cu_task"]["expected_answer"]
    page = f"Header\nsome text before {exp} and after\nfooter"
    assert dev3.grade(t, run(url, page, exp))["pass"] is True
    assert dev3.grade(t, run(url, page, f"{exp} and"))["pass"] is True  # short verbatim span
    # The 17 extra characters exceed the span allowance for the shorter answers.
    assert dev3.grade(t, run(url, page, f"some text before {exp}"))["pass"] is long_span_passes
    framed = f"The answer is {exp}"
    assert dev3.grade(t, run(url, page, framed))["pass"] is True  # recognized framing is stripped
    assert dev3.grade(t, run(url, "unrelated page", framed))["pass"] is False
    assert dev3.grade(t, run(url, page, ""))["pass"] is False
    assert dev3.grade(t, run(url, "unrelated page", exp))["pass"] is False
    if t["cu_task"]["end_markers"].get("path_suffix"):  # (demoqa forms end on their start URL)
        assert dev3.grade(t, run(t["start_url"], page, exp))["pass"] is False
    g = dev3.grade(t, run(url, None, exp))
    assert g["pass"] is None and g["verdict"] == "no_text"


def test_value_boundaries_and_cap():
    t = TASKS["dev3_value_crummy_bs3"]
    url = "https://www.crummy.com/software/BeautifulSoup/"
    assert dev3.grade(t, run(url, "final release 3.2.2 here", "3.2.2"))["pass"] is True
    assert dev3.grade(t, run(url, "final release 3.2.21 here", "3.2.21"))["pass"] is False
    far = "x " * 5000 + "3.2.2"  # beyond the 8000-char page read: not visible to the CU grader
    assert dev3.grade(t, run(url, far, "3.2.2"))["pass"] is False


def test_map_row_shape():
    t = TASKS["dev3_title_die_nl"]
    row = {"arm": "map", "answer": "nl - number lines of files", "scripts": ["p.py"],
           "last_run": {"answer": "nl - number lines of files", "final_url": "https://linux.die.net/man/1/nl",
                        "final_text": "Name\nnl - number lines of files\nSynopsis", "error": None}}
    assert dev3.grade(t, row)["pass"] is True
    assert dev3.grade(t, {"arm": "map", "answer": None, "scripts": [], "errors": ["no active map"]})["pass"] is False


def test_compose_page_text_matches_cu():
    sf = dev3._cu()["script_first"]
    for data in ({"headings": ["A  b", "", "C"], "text": "body"}, {"headings": [], "text": "only"},
                 {"headings": ["H"], "text": "  "}, {"headings": ["h"] * 3, "text": "y" * 9000}):
        assert compose_page_text(data) == sf.page_text_from_evidence(data)
