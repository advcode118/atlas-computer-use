"""Lean page views: main-content focus, chrome deduplication across navigations, and noise pruning."""
from __future__ import annotations

import re

import pytest

from compass import told
from compass.act_agent import AgentActions
from tests.test_compass_actions import Actor, _eng
from tests.test_compass_several import page, shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")


def _num(text: str, name: str) -> int:
    return int(re.search(r"\[(\d+)\] \w+ \"" + re.escape(name) + '"', text)[1])


def test_redundant_near_href_and_skip_links_are_pruned():
    els = [
        {"i": 0, "role": "link", "name": "Skip to main content", "href": "#main"},
        {"i": 1, "role": "link", "name": "Privacy policy", "href": "/legal/privacy-policy"},
        {"i": 2, "role": "link", "name": "Calcium guide", "href": "/nutrients/calcium"},
        {"i": 3, "role": "link", "name": "Details", "near": "Row A", "href": "/item/1"},
        {"i": 4, "role": "link", "name": "Details", "near": "Row B", "href": "/item/2"},
        {"i": 5, "role": "button", "name": "Continue", "near": "Wizard header"},
        {"i": 6, "role": "textbox", "name": "Food name", "near": "Food group"},
        {"i": 7, "role": "textbox", "name": "sw", "near": "Size 1/R"},
        {"i": 8, "role": "textbox", "name": "Discount", "near": "Enter % off"},
        {"i": 9, "role": "textbox", "name": "Day", "near": "Start date"},
        {"i": 10, "role": "textbox", "name": "Day", "near": "End date"},
        *[{"i": 11 + k, "role": "button", "name": f"{13 + k}\"", "near": '13" 14" 15" 16" 17"'} for k in range(5)],
    ]
    out = told.view({"url": "https://a.test/", "title": "T", "els": els, "text": "Hello", "words": ["calcium"]})
    assert "Skip to main content" not in out
    assert '[1] link "Privacy policy"' in out and "/legal/privacy-policy" not in out
    assert '[2] link "Calcium guide" href=/nutrients/calcium' in out
    assert '[3] link "Details" near "Row A" href=/item/1' in out
    assert '[5] button "Continue"' in out and "Wizard header" not in out
    assert '[6] textbox "Food name"' in out and "Food group" not in out
    assert '[7] textbox "sw" near "Size 1/R"' in out  # short cryptic name keeps near
    assert '[8] textbox "Discount" near "Enter % off"' in out  # unit hint keeps near
    assert '[9] textbox "Day" near "Start date"' in out and '[10] textbox "Day" near "End date"' in out  # duplicates keep near
    assert '13" 14" 15"' not in out  # repeated near across >3 buttons dropped


def test_main_text_and_chrome_dedup_across_navigations(tmp_path, shop, page):  # noqa: F811
    hdr = "<header><a href=/about>About Us</a><a href=/help>Help Centre</a><p>Site banner cookie wording repeated everywhere.</p></header>"
    ftr = "<footer><a href=/terms>Terms</a><p>Footer links and legal disclaimer repeated on every page.</p></footer>"
    body1 = "<main><h1>Step 1</h1><p>Enter your age and press Next to see your statutory calculation result on the following page.</p><a href=/step2>Next step</a></main>"
    body2 = "<main><h1>Step 2</h1><p>Final entitlement result is 420 pounds for this example calculation on the second page.</p><button>Done</button></main>"
    page("/step1", hdr + body1 + ftr)
    page("/step2", hdr + body2 + ftr)

    acts = AgentActions(_eng(tmp_path, Actor([])))
    one = acts.start("Find the entitlement result", f"{shop.url}/step1")
    assert "Step 1" in one["page"] and "Footer links and legal disclaimer" not in one["page"], one["page"]
    assert '"Home"' in one["page"]

    two = acts.step(one["session_id"], [{"verb": "click", "el": _num(one["page"], "Next step"), "value": ""}])
    assert "420 pounds" in two["page"] and '"Done"' in two["page"], two["page"]
    assert '"Home"' not in two["page"] and '"About Us"' not in two["page"] and '"Terms"' not in two["page"]
    assert "; now at " not in " ".join(two["did"])

    whole = acts.step(one["session_id"], [])
    assert '"Home"' in whole["page"] and '"About Us"' in whole["page"] and "Footer links and legal disclaimer" in whole["page"]
    acts.close(one["session_id"])


def test_main_text_falls_back_when_task_word_is_in_header(tmp_path, shop, page):  # noqa: F811
    page(
        "/hdr",
        "<header><p>Loyalty points: 950 pts</p></header>"
        "<main><h1>Welcome</h1><p>This is a long main section with general information about the store and its opening hours for shoppers.</p></main>",
    )
    acts = AgentActions(_eng(tmp_path, Actor([])))
    one = acts.start("Check my loyalty points balance", f"{shop.url}/hdr")
    assert "Loyalty points: 950 pts" in one["page"], one["page"]
    acts.close(one["session_id"])


def test_ahead_result_mode_drops_unrelated_links_but_keeps_page_text():
    els = [{"i": i, "role": "link", "name": f"Nav item {i}", "href": f"/n/{i}"} for i in range(25)] + [
        {"i": 25, "role": "button", "name": "Recalculate"}
    ]
    obs = {"url": "https://a.test/res", "title": "Result", "els": els, "text": "Monthly payment: $500\nTotal interest: $1,200", "words": ["interest"]}
    normal = told.view(obs)
    compact = told.view(obs, result=True)
    assert "Nav item 0" in normal and "Nav item 0" not in compact
    assert "Total interest: $1,200" in compact and "Recalculate" in compact
    assert len(compact) < len(normal)
