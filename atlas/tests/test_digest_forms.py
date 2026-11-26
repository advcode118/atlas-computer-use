"""Page digest captures every visible form, not only the first six."""
from pathlib import Path

import pytest

from atlas.crawl import DIGEST_JS
from atlas.mapper import template_forms

FIXTURE = Path(__file__).parent / "fixtures" / "many_forms.html"
VISIBLE_ACTIONS = ["/search", "/filter", "/book", "/subscribe", "/contact", "/sort", "/cart", "/wide"]


@pytest.fixture(scope="module")
def many_forms_digest():
    pw = pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_content(FIXTURE.read_text(encoding="utf-8"))
        digest = page.evaluate(DIGEST_JS)
        browser.close()
    return digest


def test_digest_keeps_all_visible_forms_beyond_six(many_forms_digest):
    actions = [f["action"] for f in many_forms_digest["forms"]]
    assert actions == VISIBLE_ACTIONS
    assert "/hidden" not in actions


def test_per_form_input_cap_still_applies(many_forms_digest):
    wide = next(f for f in many_forms_digest["forms"] if f["action"] == "/wide")
    assert [i["name"] for i in wide["inputs"]] == [f"f{i:02d}" for i in range(1, 25)]


def test_template_forms_keeps_every_digested_form(many_forms_digest):
    forms = template_forms(many_forms_digest)
    assert [f["action"] for f in forms] == VISIBLE_ACTIONS
    assert [f["id"] for f in forms] == [f"F{i}" for i in range(1, 9)]


def test_template_forms_does_not_slice_a_long_digest():
    digest = {
        "forms": [
            {
                "sel": f"form#form-{i}",
                "method": "get",
                "action": f"/f{i}",
                "inputs": [{"type": "text", "name": "q", "sel": f"form#form-{i} input", "label": "Q"}],
                "submit": "button",
                "submit_text": "Go",
            }
            for i in range(1, 11)
        ]
    }
    forms = template_forms(digest)
    assert [f["action"] for f in forms] == [f"/f{i}" for i in range(1, 11)]
