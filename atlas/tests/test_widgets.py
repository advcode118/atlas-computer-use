"""General widget support: the digest names datepickers, typeaheads and placeholder selects; rt helpers drive them
(choose, type_and_pick, pick_date) on a local fixture. No network, no site names."""
from pathlib import Path

import pytest

from atlas import rt
from atlas.crawl import DIGEST_JS
from atlas.mapper import template_forms
from atlas.scriptgen import widget_hint

FIXTURE = (Path(__file__).parent / "fixtures" / "widgets.html").read_text(encoding="utf-8")


@pytest.fixture()
def page():
    pw = pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        pg = browser.new_page()
        pg.set_content(FIXTURE)
        yield pg
        browser.close()


def test_digest_names_the_widgets(page):
    d = page.evaluate(DIGEST_JS)
    f = d["forms"][0]  # the booking <div> is a pseudo-form (main with 2+ loose inputs)
    w = {i["id"]: i.get("widget") for i in f["inputs"]}
    assert w["where"]["kind"] == "typeahead" and "whereDropdown" in w["where"]["popup"]
    assert w["when"]["kind"] == "datepicker" and w["when"]["popup"]
    assert w["hour"] == {"kind": "select", "placeholder": "19"}
    hour = next(i for i in f["inputs"] if i["id"] == "hour")
    assert hour["options"] == ["18", "19", "20"]  # the hidden disabled placeholder is not offered as a choice
    assert f["submit_text"] == "Check availability"  # labelled submit beats the icon-only 'use my location'
    assert "booking" in f["sel"]  # the widget <div>, not all of <main> (whose first button is a carousel dot)
    fields = template_forms(d)[0]["fields"]
    hints = " ".join(widget_hint(v.get("widget")) for v in fields.values())
    assert "pick_date()" in hints and "type_and_pick()" in hints and "choose()" in hints


def test_choose_skips_the_disabled_placeholder(page):
    with pytest.raises(Exception):
        page.select_option("#hour", label="19", timeout=1500)  # Playwright alone hits the disabled placeholder
    assert rt.choose(page, "#hour", "19") == "19"
    assert page.eval_on_selector("#hour", "s => s.value") == "19"
    with pytest.raises(RuntimeError, match="CHOOSE"):
        rt.choose(page, "#hour", "23")


def test_type_and_pick_clicks_the_matching_suggestion(page):
    assert rt.type_and_pick(page, "#where", "London", pick="Kensington") == "london kensington"
    assert page.input_value("#where") == "London Kensington"
    with pytest.raises(RuntimeError, match="TYPEAHEAD"):
        rt.type_and_pick(page, "#where", "Paris", wait_ms=800)


def test_pick_date_pages_to_the_month_and_clicks_the_day(page):
    assert rt.pick_date(page, "#when", "4 December 2026") == "04/12/2026"
    assert rt.pick_date(page, "#when", "2027-01-15") == "15/01/2027"


def test_pick_date_refuses_a_disabled_day(page):
    with pytest.raises(RuntimeError, match="disabled"):
        rt.pick_date(page, "#when", "10 November 2026")


@pytest.mark.parametrize("text,want", [("2026-12-04", (2026, 12, 4)), ("04/12/2026", (2026, 12, 4)),
                                       ("4 December 2026", (2026, 12, 4)), ("December 4, 2026", (2026, 12, 4)),
                                       ("4th Dec 2026", (2026, 12, 4))])
def test_parse_date(text, want):
    assert rt.parse_date(text) == want


def test_helpers_take_playwright_selectors(page):
    assert rt.choose(page, "select:visible", "20") == "20"
    assert rt.type_and_pick(page, "input[placeholder*='location' i]", "London", pick="Soho") == "london soho"


def test_type_and_pick_never_clicks_an_unrelated_page_link(page):
    # the nav link 'London Kensington offers' matches the text but is not a suggestion of this input
    assert rt.type_and_pick(page, "#where", "London", pick="Kensington") == "london kensington"
    assert "offers" not in page.url


def test_typeahead_with_an_explicit_popup_never_uses_another_popup(page):
    page.evaluate("""() => {
        document.querySelector('#where').setAttribute('aria-controls', 'whereDropdown');
        document.querySelector('main').insertAdjacentHTML('beforeend',
            '<div role="listbox"><a href="#unrelated" role="option">Paris</a></div>');
    }""")
    with pytest.raises(RuntimeError, match="TYPEAHEAD"):
        rt.type_and_pick(page, "#where", "Paris", wait_ms=550)
    assert "unrelated" not in page.url
