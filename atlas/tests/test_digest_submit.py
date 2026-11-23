"""The digest names a form's real submit control, not the first button in DOM order."""
from pathlib import Path

import pytest

from atlas.crawl import DIGEST_JS

FIXTURE = Path(__file__).parent / "fixtures" / "submit_order.html"


@pytest.fixture(scope="module")
def forms():
    pw = pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_content(FIXTURE.read_text(encoding="utf-8"))
        digest = page.evaluate(DIGEST_JS)
        browser.close()
    return {f["action"]: f for f in digest["forms"]}


def test_type_submit_wins_over_an_earlier_type_button(forms):
    f = forms["/jobs"]
    assert "search-button" in f["submit"]
    assert f["submit_text"] == "Search"


def test_untyped_button_wins_over_an_earlier_type_button(forms):
    f = forms["/find"]
    assert "go" in f["submit"]
    assert f["submit_text"] == "Go"
