"""v11 runner, page log, pick and scorecard, offline."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

EVAL = Path(__file__).resolve().parents[1] / "eval"


@pytest.fixture(scope="module")
def v11():
    added = [str(EVAL / "compass_heldout_v11"), str(EVAL / "compass")]
    sys.path[:0] = added
    import pagelog
    import pick
    import run
    import score
    import suite
    yield {"pagelog": pagelog, "pick": pick, "run": run, "score": score, "suite": suite}
    for path in added:
        sys.path.remove(path)
    for name in ("pick", "run", "score", "suite", "arms", "pagelog"):
        sys.modules.pop(name, None)


def seen(how, url, status=200, **more):
    return {"how": how, "url": url, "status": status, "method": "GET", **more}


def test_pages_opened_by_a_script_count_and_error_pages_do_not(v11):
    log = v11["pagelog"]
    rows = [seen("navigation", "https://a.org/1"), seen("script_request", "https://a.org/2/"), seen("navigation", "https://a.org/gone", 404),
            seen("in_page_request", "https://a.org/api/items?page=2"), seen("in_page_request", "https://a.org/tracker/ping"),
            seen("script_request", "https://a.org/form", method="POST"), seen("text", "https://a.org/gone", text="Not found"),
            seen("text", "https://a.org/1", text="Oslo")]
    proven = log.opened(rows, "await fetch('/api/items?page=2')")
    assert proven["opened"] == ["https://a.org/1", "https://a.org/2/", "https://a.org/api/items?page=2"]
    assert proven["errors"] == {"https://a.org/gone": 404} and proven["texts"] == ["Oslo"]
    assert log.merge(["https://a.org/1", "https://a.org/gone"], proven) == ["https://a.org/1", "https://a.org/2/", "https://a.org/api/items?page=2"]


def test_a_redirect_credits_both_addresses_and_a_later_success_clears_an_error(v11):
    proven = v11["pagelog"].opened([seen("navigation", "https://a.org/old", 301), seen("navigation", "https://a.org/new", **{"from": "https://a.org/old"}),
                                    seen("navigation", "https://a.org/x", 503), seen("navigation", "https://a.org/x")])
    assert proven["opened"] == ["https://a.org/old", "https://a.org/new", "https://a.org/x"] and proven["errors"] == {}


def family(name, kind="plain", value=5):
    def question(v):
        return {"goal": f"Count for {v} at https://a.org. Return JSON keys: n, who.",
                "checks": {"n": {"type": "int_exact", "value": v}, "who": {"type": "exact_ci", "value": f"w{v}"}},
                "min_distinct_urls": 0, "required_hosts": [], "required_url_patterns": [], "evidence_tokens": [], "proof": {"n": "x"}}
    return {"id": name, "kind": kind, "traits": [], "sites": ["a.org"], "base": question(value),
            "reworded": {"goal": f"How many for {value}? Keys n and who."}, "sibling": question(value + 1)}


def test_pick_takes_authors_in_turn_and_records_every_drop(v11):
    kinds = ["hard"] * 3 + ["plain"] * 4
    parts = {p: [family(f"{p}{i}", "absent" if p in "AB" and i == 6 else k) for i, k in enumerate(kinds)] for p in "ABCDE"}
    parts["C"][0]["sibling"]["checks"] = dict(parts["C"][0]["base"]["checks"])
    chosen, dropped = v11["pick"].pick(parts, {"A0": "key cannot be settled"})
    assert len(chosen) == 30 and [f["id"] for f in chosen][:3] == ["B0", "D0", "E0"]
    assert [sum(f["kind"] == k for f in chosen) for k in ("hard", "plain", "absent")] == [11, 17, 2]
    assert dropped["A0"] == "key cannot be settled" and "equal the base" in dropped["C0"]


def test_reworded_keeps_the_key_and_sibling_has_its_own(v11):
    make, one = v11["suite"].task, family("A1")
    assert make(one, "exact")["goal"] == make(one, "cold")["goal"] != make(one, "reworded")["goal"]
    assert make(one, "reworded")["checks"]["n"]["value"] == 5 and make(one, "sibling")["checks"]["n"]["value"] == 6
    assert "proof" not in make(one, "cold")


def test_dry_run_asks_every_arm_every_question_in_rotating_order_and_scores(v11, tmp_path, monkeypatch):
    run, suite = v11["run"], v11["suite"]
    grade = suite.load_module("t_overlay", suite.GRADER).make_grade_run(suite.load_module("t_frozen", suite.FROZEN).grade_run)
    families = [family(f"A{i}", value=10 * i) for i in range(1, 4)]
    monkeypatch.setattr(run.locked, "load", lambda: (families, grade))
    monkeypatch.setattr(run.locked, "sha", lambda path: "x")
    monkeypatch.setattr(sys, "argv", ["run.py", "--out", str(tmp_path), "--dry-run"])
    monkeypatch.chdir(tmp_path)
    assert run.main() == 0
    rows = [json.loads(line) for line in (tmp_path / "rows.jsonl").read_bytes().splitlines()]
    assert len(rows) == 3 * 4 * 3 and [r["arm"] for r in rows[:4]] == ["compass", "playwright_mcp", "browser_use", "playwright_mcp"]
    assert all(r["passed"] for r in rows if r["arm"] != "compass")


def scored(arm, name, seconds, usd, passed=True, wrong=False, tier="cold"):
    return {"arm": arm, "task_id": name, "kind": "plain", "pass": tier, "status": "completed" if passed or wrong else "abstained", "passed": passed,
            "wrong": wrong, "wall_s": seconds, "startup_s": 0 if arm == "compass" else 2, "usd": usd, "run_output": {}}


@pytest.mark.parametrize("ours, usd, wrong, win", [(7.0, 0.5, False, True), (8.5, 0.5, False, False), (7.0, 0.9, False, False), (7.0, 0.5, True, False)])
def test_a_tier_is_won_only_with_no_more_wrong_and_clearly_faster_and_cheaper(v11, ours, usd, wrong, win):
    ids = ["A1", "A2", "A3"]
    rows = [scored("compass", i, ours, usd, passed=not (wrong and i == "A1"), wrong=wrong and i == "A1") for i in ids]
    rows += [scored(a, i, 12.0, 1.0) for a in ("playwright_mcp", "browser_use") for i in ids]
    tier = v11["score"].scorecard(rows, ids)["cold"]
    assert tier["compass_wins"] is win


def test_winning_outright_also_needs_as_many_passes_and_a_missing_row_gives_no_verdict(v11):
    ids = ["A1", "A2"]
    rows = [scored("compass", "A1", 1, 0.1), scored("compass", "A2", 1, 0.1, passed=False)]
    rows += [scored(a, i, 12.0, 1.0) for a in ("playwright_mcp", "browser_use") for i in ids]
    tier = v11["score"].scorecard(rows, ids)["cold"]
    assert tier["compass_wins"] and not tier["compass_wins_outright"]
    with pytest.raises(SystemExit):
        v11["score"].scorecard(rows[1:], ids)


def test_a_large_value_with_two_decimals_counts_as_rounded(v11):
    rounded = v11["suite"].load_module("t_overlay2", v11["suite"].GRADER)._rounded_to
    assert rounded(343056732.78, 2) and rounded(2.22, 2) and not rounded(2.221, 2) and not rounded(343056732.781, 2)


def test_the_locked_set_matches_its_pins_and_a_perfect_answer_passes(v11):
    arms = sys.modules["arms"]
    families, grade = v11["suite"].load()
    assert len(families) == 30 and len({f["id"] for f in families}) == 30
    for one in families:
        for tier in ("cold", "reworded", "sibling"):
            task = {**v11["suite"].task(one, tier), "required_url_patterns": [], "required_hosts": [], "min_distinct_urls": 0}
            answer = {k: None if c["type"] == "is_null" else c["value"] for k, c in task["checks"].items()}
            out = arms.v10._build_run_output(task, final_text_reply=json.dumps(answer), visited_urls=["https://a.org/"], requests_log=[],
                                             page_text=" ".join(task.get("evidence_tokens") or []), submitted_write=False)
            assert grade(task, out)["passed"], (one["id"], tier)
