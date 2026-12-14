"""Offline checks for separate-day public diagnostics, never the blind judge."""
import runpy
from pathlib import Path

import pytest
from render_fixture import render_fixture

from atlas.compass.layout_store import LayoutStore
from atlas.compass.memory_store import MemoryStore
from atlas.compass.pilot import Pilot, Programs
from atlas.compass.private_traces import PrivateTraces
from atlas.compass.rendered_table import read_table
from atlas.compass.table_evidence import lookup_table
from atlas.compass.verified_mcp import VerifiedTools
from atlas.compass.volatility import volatility

study = runpy.run_path(str(Path(__file__).resolve().parents[2] / "tools" / "compass_revisits.py"))


def test_release_paths_never_verify_even_a_clean_table(tmp_path, monkeypatch):
    url = "https://example.org/items"
    goal = f"On {url}, what is the Price for Name = Blue Widget?"
    page = render_fixture(url, "<table><tr><th>Name</th><th>Price</th></tr>"
                          "<tr><td>Blue Widget</td><td>$12</td></tr></table>")
    args = dict(key="Name", value="Blue Widget", field="Price")
    monkeypatch.setattr("atlas.compass.rendered_table.open_table_page", lambda *a, **kw: page)
    monkeypatch.setattr("atlas.compass.verified_mcp.open_table_page", lambda *a, **kw: page)
    assert lookup_table(page, **args) is None
    assert read_table(url, **args) is None

    def fallback(*a, **kw):
        return {"text": "CANNOT_ANSWER: use live browsing", "attempts": 1, "usd": 0.0}

    monkeypatch.setattr(Pilot, "_first_look", lambda *a, **kw: [page])
    for mode, override in (("direct", None), ("1", None), ("0", True)):
        monkeypatch.setenv("ATLAS_PILOT_TABLE_REPLAY", mode)
        pilot = Pilot(programs=Programs(tmp_path), complete=fallback, solvers=1, table_replay=override)
        result = pilot.run(goal)
        assert result.status == "abstained" and result.leaf_llm_calls == 1
        assert "table_evidence" not in result.metadata
    assert not list(tmp_path.rglob("table-*.json"))

    owner = "a" * 64
    for replay in (False, True):
        layouts = LayoutStore(":memory:", owner)
        layouts.learn(url, "Price", ("Name", "Price"))
        tools = VerifiedTools(layouts, PrivateTraces(owner, local=MemoryStore(":memory:")),
                              urls=frozenset({url}), replay=replay)
        try:
            for call in (tools.run_task, tools.run_skill, tools.save_skill):
                result = call(goal)
                assert result["status"] == "unsure" and "answer" not in result
            assert tools.find_skill(url, "Price")["status"] == "unsure"
            assert tools.get_site_map(url)["status"] == "unsure"
            assert tools.answers == 0
            assert tools.open_page(url)["status"] == "observation"
        finally:
            tools.close()


@pytest.mark.parametrize("url", [
    "https://news.ycombinator.com/", "https://docs.example.org/search", "https://example.org/?q=prices",
    "https://example.org/for-you", "https://example.org/%66eed", "https://www.reddit.com/r/news",
])
def test_high_volatility_overrides_host_or_path(url):
    assert volatility(url) == "high"


def test_same_route_can_become_personalised():
    assert volatility("https://docs.example.org/") == "low"
    assert volatility("https://example.org/catalog") == "medium"
    assert volatility("https://example.org/catalog", "Recommended\nfor you") == "high"


def test_distinct_dates_and_identical_denominators_are_required():
    def run(day):
        return {"day": day, "sample": study["SAMPLE"],
                "rows": {key: {"outcome": "abstained"} for key in study["CASES"]}}

    first, second = run("2026-11-06"), run("2026-11-07")
    unanswered = study["summarize"]([first])["overall"]
    assert unanswered["failed"] == unanswered["total"] == 6
    assert unanswered["failure_rate"] == 1 and unanswered["success_rate"] == 0
    assert unanswered["wrong"] == 0 and unanswered["abstained"] == 6
    second["rows"]["http-200"]["outcome"] = "correct"
    second["rows"]["company-1"]["outcome"] = "wrong"
    report = study["summarize"]([first, second])
    assert report["separate_days"] and not report["release_evidence"]
    assert report["overall"]["success_rate"] == 1 / 12
    assert report["overall"]["failure_rate"] == 11 / 12
    assert report["by_class"]["low"]["success_rate"] == 0.25
    assert report["by_class"]["medium"] == {
        "correct": 0, "failed": 4, "success_rate": 0, "failure_rate": 1,
        "total": 4, "wrong": 1, "abstained": 3, "abstain_rate": 0.75, "wrong_rate": 0.25,
    }
    with pytest.raises(ValueError):
        study["summarize"]([first, first])
    del second["rows"]["news-1"]
    with pytest.raises(ValueError):
        study["summarize"]([first, second])
