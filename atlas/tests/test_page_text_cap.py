"""One graded page-text cap for every arm: bench/measurement.py PAGE_TEXT_GRADE_CAP (200,000 chars, Tom 23 Nov 2026).

rt.py is pasted into standalone scripts and baseline_runner.py runs under python -I, so they carry the value as a
literal; this checks every copy matches. No network, no model.
"""
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT))
_spec = importlib.util.spec_from_file_location("bench_measurement", ROOT.parent / "bench" / "measurement.py")
measurement = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(measurement)

from atlas import compiled  # noqa: E402
from atlas.baseline_runner import PAGE_TEXT_GRADE_CAP, PAGE_TEXT_JS, compose_page_text  # noqa: E402
from atlas.rt import PAGE_TEXT_JS as RT_JS  # noqa: E402

CAP = measurement.PAGE_TEXT_GRADE_CAP


def test_every_copy_matches():
    assert CAP == PAGE_TEXT_GRADE_CAP == 200_000
    js = f"raw.slice(0, {CAP})"
    assert js in PAGE_TEXT_JS and js in RT_JS
    assert "slice(0, __GRADE_CAP__)" in (ROOT.parent / "bench" / "script_first.py").read_text(encoding="utf-8")
    assert f"[:{CAP}]" in (ROOT / "atlas" / "rt.py").read_text(encoding="utf-8")
    assert f"[:{CAP}]" in (ROOT / "atlas" / "compiled.py").read_text(encoding="utf-8")


def test_long_pages_kept_up_to_the_cap_and_cut_the_same_way():
    long = {"headings": ["H"], "text": "y" * 20000 + " tail"}
    assert compose_page_text(long).endswith(" tail") and len(compose_page_text(long)) == 2 + 20005  # past 8000
    huge = {"headings": ["H"], "text": "y" * CAP + " 3.2.2"}
    assert len(compose_page_text(huge)) == CAP and "3.2.2" not in compose_page_text(huge)
    root = compiled.parse(f"<html><body><main><h1>H</h1><p>{'z' * CAP} 3.2.2</p></main></body></html>")
    text = compiled.page_text(root)
    assert len(text) == CAP and "3.2.2" not in text and text.startswith("H\n")
