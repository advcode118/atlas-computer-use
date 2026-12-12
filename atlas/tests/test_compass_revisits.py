"""Offline checks for separate-day public diagnostics, never the blind judge."""
import runpy
from pathlib import Path

import pytest

from atlas.compass.volatility import volatility

study = runpy.run_path(str(Path(__file__).resolve().parents[2] / "tools" / "compass_revisits.py"))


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
    second["rows"]["company-1"]["outcome"] = "wrong"
    report = study["summarize"]([first, second])
    assert report["separate_days"] and not report["release_evidence"]
    assert report["by_class"]["medium"] == {
        "total": 4, "wrong": 1, "abstained": 3, "abstain_rate": 0.75, "wrong_rate": 0.25,
    }
    with pytest.raises(ValueError):
        study["summarize"]([first, first])
    del second["rows"]["news-1"]
    with pytest.raises(ValueError):
        study["summarize"]([first, second])
