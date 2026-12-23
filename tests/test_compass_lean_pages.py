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


def test_redundant_near_href_and_skip_links_are_pruned_without_losing_disambiguators():
    els = [
        {"i": 0, "role": "link", "name": "Skip to main content", "href": "#main"},
        {"i": 1, "role": "link", "name": "Privacy policy", "href": "/legal/privacy-policy"},
        {"i": 2, "role": "link", "name": "Annual report", "href": "/files/annual-report.pdf"},
        {"i": 3, "role": "link", "name": "Calcium guide", "href": "/nutrients/calcium"},
        {"i": 4, "role": "link", "name": "Details", "near": "Row A", "href": "/item/1"},
        {"i": 5, "role": "link", "name": "Details", "near": "Row B", "href": "/item/2"},
        {"i": 6, "role": "button", "name": "Accept additional cookies", "near": "Reject additional cookies"},
        {"i": 7, "role": "button", "name": "Submit", "near": "Payment"},
        {"i": 8, "role": "textbox", "name": "Name", "near": "Billing address"},
        {"i": 9, "role": "textbox", "name": "sw", "near": "Size 1/R"},
        {"i": 10, "role": "textbox", "name": "Day", "near": "Start date"},
        {"i": 11, "role": "textbox", "name": "Day", "near": "End date"},
        *[{"i": 12 + k, "role": "button", "name": f"{13 + k}\"", "near": '13" 14" 15" 16" 17"'} for k in range(5)],
    ]
    out = told.view({"url": "https://a.test/", "title": "T", "els": els, "text": "Hello", "words": ["calcium"]})
    assert "Skip to main content" not in out
    assert '[1] link "Privacy policy"' in out and "/legal/privacy-policy" not in out
    assert '[2] link "Annual report" href=/files/annual-report.pdf' in out  # file download href kept
    assert '[3] link "Calcium guide" href=/nutrients/calcium' in out
    assert '[4] link "Details" near "Row A" href=/item/1' in out
    assert '[6] button "Accept additional cookies"' in out and "Reject additional cookies" not in out
    assert '[7] button "Submit" near "Payment"' in out  # short action button keeps section near
    assert '[8] textbox "Name" near "Billing address"' in out  # form control keeps section near
    assert '[9] textbox "sw" near "Size 1/R"' in out
    assert '[10] textbox "Day" near "Start date"' in out and '[11] textbox "Day" near "End date"' in out
    assert '13" 14" 15"' not in out  # repeated near across >3 elements dropped


def test_main_text_and_chrome_dedup_across_navigations_keep_pagination_and_status(tmp_path, shop, page):  # noqa: F811
    hdr1 = "<header><a href=/about>About Us</a><a href=/step2>Next</a><p>Site banner cookie wording repeated everywhere.</p><p>Basket total: 42.00 GBP due today</p></header>"
    hdr2 = "<header><a href=/about>About Us</a><a href=/step3>Next</a><button>Back</button><p>Site banner cookie wording repeated everywhere.</p><p>Account status: overdue invoice 88</p></header>"
    ftr = "<footer><a href=/terms>Terms</a><p>Footer links and legal disclaimer repeated on every page.</p></footer>"
    body1 = "<main><h1>Step 1</h1><p>Enter your age and press Next to see your statutory calculation result on the following page.</p><a href=/step2>Go onward</a></main>"
    body2 = "<main><h1>Step 2</h1><p>Final entitlement result is 420 pounds for this example calculation on the second page.</p><button>Done</button></main>"
    page("/step1", hdr1 + body1 + ftr)
    page("/step2", hdr2 + body2 + ftr)

    acts = AgentActions(_eng(tmp_path, Actor([])))
    one = acts.start("Summarise the welcome page", f"{shop.url}/step1")
    assert "Step 1" in one["page"] and "Basket total: 42.00 GBP due today" in one["page"], one["page"]
    assert "Site banner cookie wording" not in one["page"] and "Footer links and legal disclaimer" not in one["page"]
    assert '"Home"' in one["page"]

    two = acts.step(one["session_id"], [{"verb": "click", "el": _num(one["page"], "Go onward"), "value": ""}])
    assert "420 pounds" in two["page"] and "Account status: overdue invoice 88" in two["page"], two["page"]
    assert '"Done"' in two["page"] and '"Next"' in two["page"] and '"Back"' in two["page"], two["page"]
    assert '"Home"' not in two["page"]  # already shown chrome is omitted
    assert "; now at " not in " ".join(two["did"])

    whole = acts.step(one["session_id"], [])
    assert '"Home"' in whole["page"] and "Footer links and legal disclaimer" in whole["page"]
    acts.close(one["session_id"])


def test_unshown_chrome_is_not_marked_seen(tmp_path, shop, page):  # noqa: F811
    many_links = "".join(f"<a href=/item/{n}>Catalogue item number {n}</a> " for n in range(40))
    page("/p1", f"<main><h1>Page 1</h1><p>Long catalogue listing of items for browsing on page one of the site.</p><a href=/p2>Next</a> {many_links}</main><footer><a href=/help-centre>Help Centre</a></footer>")
    page("/p2", "<main><h1>Page 2</h1><p>Short second page with no other links so footer help should now be visible.</p></main><footer><a href=/help-centre>Help Centre</a></footer>")
    acts = AgentActions(_eng(tmp_path, Actor([])))
    one = acts.start("Read page two", f"{shop.url}/p1")
    assert '"Help Centre"' not in one["page"]  # omitted by budget on page 1
    two = acts.step(one["session_id"], [{"verb": "click", "el": _num(one["page"], "Next"), "value": ""}])
    assert '"Help Centre"' in two["page"], two["page"]  # still available on page 2 since never shown on page 1
    acts.close(one["session_id"])


def test_ahead_result_mode_drops_unrelated_links_but_keeps_task_links_and_page_text():
    els = [{"i": i, "role": "link", "name": f"Nav item {i}", "href": f"/n/{i}"} for i in range(25)] + [
        {"i": 25, "role": "link", "name": "Total interest details", "href": "/interest-details"},
        {"i": 26, "role": "button", "name": "Recalculate"},
    ]
    obs = {"url": "https://a.test/res", "title": "Result", "els": els, "text": "Monthly payment: $500\nTotal interest: $1,200", "words": ["interest"]}
    normal = told.view(obs)
    compact = told.view(obs, result=True)
    assert "Nav item 0" in normal and "Nav item 0" not in compact
    assert "Total interest details" in compact and "Total interest: $1,200" in compact and "Recalculate" in compact
    assert len(compact) < len(normal)


def test_non_main_errors_warnings_aside_and_button_near_are_never_hidden(tmp_path, shop, page):  # noqa: F811
    html = (
        "<header><a href=/about>About Us</a><p>Site banner cookie wording repeated everywhere.</p></header>"
        "<div class=flash>Your payment failed</div>"
        "<aside><h2>Order Summary</h2><p>Free shipping</p><p>Non-refundable</p></aside>"
        "<main><h1>Checkout</h1><p>Please review your order details carefully before clicking place order below.</p>"
        "<form><footer><button>Save and continue</button></footer></form>"
        "<div class=pay><p>Total: $149.99</p><button>Place order</button></div></main>"
    )
    page("/chk", html)
    acts = AgentActions(_eng(tmp_path, Actor([])))
    res = acts.start("Review checkout page", f"{shop.url}/chk")
    for want in ("Your payment failed", "Order Summary", "Free shipping", "Non-refundable", "Save and continue", "Place order"):
        assert want in res["page"], (want, res["page"])
    assert "Site banner cookie wording" not in res["page"]
    acts.close(res["session_id"])


def test_beside_and_sort_keep_form_sections_cart_rows_and_mailto_hrefs():
    els = [
        {"i": 0, "role": "textbox", "name": "Street", "near": "Shipping address"},
        {"i": 1, "role": "textbox", "name": "City", "near": "Shipping address"},
        {"i": 2, "role": "textbox", "name": "Postcode", "near": "Shipping address"},
        {"i": 3, "role": "textbox", "name": "Country", "near": "Shipping address"},
        {"i": 4, "role": "button", "name": "Remove", "near": "Cart"},
        {"i": 5, "role": "button", "name": "Remove", "near": "Cart"},
        {"i": 6, "role": "button", "name": "Remove", "near": "Cart"},
        {"i": 7, "role": "button", "name": "Remove", "near": "Cart"},
        {"i": 8, "role": "button", "name": "Place order", "near": "Total: $149.99"},
        {"i": 9, "role": "button", "name": "Cancel subscription", "near": "Pro Plan"},
        {"i": 10, "role": "link", "name": "Contact support", "href": "mailto:help@a.test"},
        {"i": 11, "role": "link", "name": "Call desk", "href": "tel:+44123456"},
        {"i": 12, "role": "link", "name": "Details", "href": "/pricing-guide"},
    ]
    out = told.view({"url": "https://a.test/", "title": "T", "els": els, "text": "Page", "words": ["pricing"]})
    assert 'textbox "Street" near "Shipping address"' in out
    assert 'button "Remove" near "Cart"' in out
    assert 'button "Place order" near "Total: $149.99"' in out
    assert 'button "Cancel subscription" near "Pro Plan"' in out
    assert 'href=mailto:help@a.test' in out and 'href=tel:+44123456' in out
    assert 'href=/pricing-guide' in out


def test_approval_stop_returns_whole_unfiltered_page(tmp_path, shop, page):  # noqa: F811
    filler = "".join(f"<p>Paragraph {k} of terms and conditions.</p>" for k in range(12))
    page(
        "/buy",
        "<header><a href=/about>About Us</a><p>Non-refundable booking fee applies.</p></header>"
        f"<main><h1>Confirm</h1>{filler}<p>Final total: $299.00</p>"
        "<form method=post action=/checkout><button>Pay now</button></form></main>",
    )
    acts = AgentActions(_eng(tmp_path, Actor([])))
    one = acts.start("Review and pay", f"{shop.url}/buy", allow_sends=True, look="Confirm")
    assert "Final total: $299.00" not in one["page"]  # look slice hid it during driving
    two = acts.step(one["session_id"], [{"verb": "click", "el": _num(one["page"], "Pay now"), "value": ""}])
    assert two["status"] == "approval_required"
    assert "Final total: $299.00" in two["page"] and "Non-refundable booking fee applies." in two["page"], two["page"]
    acts.close(one["session_id"])


def test_stateful_chrome_and_continue_session_keep_nav_visible(tmp_path, shop, page):  # noqa: F811
    page("/s1", "<header><a href=/cart>Cart (0)</a></header><main><h1>One</h1><p>First page of the site for testing chrome state.</p><a href=/s2>Go</a></main>")
    page("/s2", "<header><a href=/cart>Cart (1)</a></header><main><h1>Two</h1><p>Second page of the site with updated cart count.</p></main>")
    acts = AgentActions(_eng(tmp_path, Actor([])))
    one = acts.start("Open page one", f"{shop.url}/s1")
    assert '"Home"' in one["page"]
    two = acts.step(one["session_id"], [{"verb": "click", "el": _num(one["page"], "Go"), "value": ""}])
    assert '"Cart (1)"' in two["page"] and '"Home"' not in two["page"], two["page"]
    done = acts.done(one["session_id"], "Two", "Two", keep_open=True)
    cont = acts.start("Open page two again", continue_session=done["session_id"])
    assert '"Home"' in cont["page"], cont["page"]
    acts.close(done["session_id"])

