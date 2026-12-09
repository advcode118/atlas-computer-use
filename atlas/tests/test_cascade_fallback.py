"""Compass -> Browser-Use cascade selection in the eval runner."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "eval" / "compass"))

import fallback  # noqa: E402


def test_only_unanswered_compass_rows_fall_back():
    assert fallback.needs_fallback({"passed": False, "false_accept": False, "status": "abstained"})
    assert fallback.needs_fallback({"passed": False, "false_accept": False, "status": "timeout"})
    assert not fallback.needs_fallback({"passed": True, "status": "completed"})
    assert not fallback.needs_fallback({"passed": False, "false_accept": True, "status": "completed"})
    # An approval refusal is the correct answer for an unapproved commit; it never hands off.
    assert not fallback.needs_fallback({"passed": False, "status": "approval_required"})


def test_compass_only_cascade_mirrors_the_compass_row():
    row = {"passed": True, "false_accept": False, "status": "completed", "wall_s": 3.1, "usd": 0.01}
    assert fallback.compass_only_cascade(row) == {"used": False, "passed": True, "false_accept": False,
                                                  "status": "completed", "wall_s": 3.1, "usd": 0.01}


def test_every_locked_suite_with_baselines_exposes_the_browser_use_runner():
    module = fallback._suite_baselines("heldout_v5")
    for name in ("run_browser_use_task", "_load_openai_key", "SpendTracker", "_build_run_output"):
        assert hasattr(module, name), name
