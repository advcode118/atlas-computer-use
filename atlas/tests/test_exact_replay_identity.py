"""Exact/forced replay target identity from the donor's verified final URL and slug-shaped URL segments.

Regression for compass r5 M3: a warm call_action on the Laptops listing reached the correct page but was refused
because the shape had no recorded URL-slot binding, a generic title and product-name rows.
"""
from atlas import scriptgen as sg

WS = "https://webscraper.io/test-sites/e-commerce/static"
LAPTOPS = f"{WS}/computers/laptops"
TABLETS = f"{WS}/computers/tablets"
BOOKS = "https://books.toscrape.com/catalogue/category/books"


def _listing_res(url, rows=("Aspire E1-510", "ThinkPad X240")):
    text = "Static | Web Scraper Test Sites\n" + "\n".join(rows)
    return {"answer": [{"title": r, "price": 1.0} for r in rows], "error": None, "final_url": url,
            "final_title": "Static | Web Scraper Test Sites", "final_primary_heading": "",
            "final_text": text, "full_text": text, "final_links": [], "requests": []}


def _category_hit(donor="Laptops", donor_final=LAPTOPS, start=LAPTOPS):
    return {"key": "fa1dc2dede61", "slots": {"category": donor}, "fixed": {},
            "answer_sig": {"_final_url": donor_final, "_start_url": start, "_url_slot_map": {}, "fix": {},
                           "records": True}}


def _forced(res, hit, value, start=None):
    params = {"category": value}
    return sg.forced_params_refusal(res, hit, params, dict(params), start_url=start)


def test_m3_unchanged_forced_category_on_the_correct_listing_is_accepted():
    res = _listing_res(LAPTOPS)
    assert _forced(res, _category_hit(), "Laptops", start=LAPTOPS) is None
    assert res["identity_evidence"]["path"] == "url_slug"


def test_unchanged_slot_exact_replay_reaching_the_donor_final_url_passes_identity():
    # The token is not in the URL at all (an id URL), the title is generic and rows do not name it: only the
    # donor's verified, navigated-to final URL identifies the target.
    product = "https://shop.test/p/18734"
    hit = {"key": "s", "slots": {"product": "Aspire E1"}, "fixed": {},
           "answer_sig": {"_final_url": product + "/", "_start_url": "https://shop.test/", "_url_slot_map": {}}}
    res = _listing_res("HTTPS://Shop.test/p/18734#reviews")
    assert sg.shape_target_refusal("Price of the Aspire E1?", res, hit, {"product": "Aspire E1"},
                                   start_url="https://shop.test/") is None
    assert res["identity_evidence"]["path"] == "donor_url"
    params = {"product": "Aspire E1"}
    assert sg.forced_params_refusal(_listing_res(product), hit, params, dict(params),
                                    start_url="https://shop.test/") is None


def test_donor_final_url_is_not_identity_when_the_script_never_left_the_start_page():
    shared = "https://the-internet.test/tables"
    hit = {"key": "t", "slots": {"person": "Doe"}, "fixed": {},
           "answer_sig": {"_final_url": shared, "_start_url": shared, "_url_slot_map": {}}}
    res = _listing_res(shared, rows=("Smith $50", "Conway $100"))
    why = sg.shape_target_refusal("Dues for Doe?", res, hit, {"person": "Doe"}, start_url=shared)
    assert why and "does not reflect current slot" in why


def test_donor_final_url_does_not_vouch_for_a_changed_value():
    product = "https://shop.test/p/18734"
    hit = {"key": "s", "slots": {"product": "Aspire E1"}, "fixed": {},
           "answer_sig": {"_final_url": product, "_start_url": "https://shop.test/", "_url_slot_map": {}}}
    params = {"product": "ThinkPad X240"}
    why = sg.forced_params_refusal(_listing_res(product), hit, params, dict(params), start_url="https://shop.test/")
    assert why and why.startswith("forced param not reflected")


def test_slug_segment_matches_case_insensitively():
    assert sg._target_identity_path("Laptops", _listing_res(LAPTOPS)) == "url_slug"
    assert sg._target_identity_path("Café Bar", _listing_res("https://x.test/places/cafe_bar")) == "url_slug"
    assert sg._target_identity_path("Science Fiction", _listing_res("https://x.test/?genre=Science+Fiction")) == "url_slug"


def test_science_fiction_matches_a_numbered_category_segment():
    url = f"{BOOKS}/science-fiction_16/index.html"
    assert sg._target_identity_path("Science Fiction", _listing_res(url)) == "url_slug"
    # changed forced category, donor Travel at the same position with the same suffix form
    hit = {"key": "c", "slots": {"category": "Travel"}, "fixed": {},
           "answer_sig": {"_final_url": f"{BOOKS}/travel_2/index.html", "_start_url": "https://books.toscrape.com/",
                          "_url_slot_map": {}}}
    params = {"category": "Science Fiction"}
    assert sg.forced_params_refusal(_listing_res(url), hit, params, dict(params),
                                    start_url="https://books.toscrape.com/") is None


def test_slug_precision_partial_words_and_other_values_are_refused():
    assert sg._target_identity_path("Lap", _listing_res(LAPTOPS)) is None
    assert sg._target_identity_path("Tablets", _listing_res(LAPTOPS)) is None
    assert sg._target_identity_path("Fiction", _listing_res(f"{BOOKS}/science-fiction_16/index.html")) is None


def test_changed_forced_param_ending_on_the_donor_listing_is_refused():
    why = _forced(_listing_res(LAPTOPS), _category_hit(), "Tablets", start=LAPTOPS)
    assert why and why.startswith("forced param not reflected")


def test_changed_forced_param_must_replace_the_donor_token_not_a_parent_segment():
    # "Computers" is a whole segment of the donor URL, but not where the donor spelled its category
    why = _forced(_listing_res(LAPTOPS), _category_hit(), "Computers", start=WS)
    assert why and why.startswith("forced param not reflected")
    assert _forced(_listing_res(TABLETS), _category_hit(), "Tablets", start=WS) is None


def test_changed_value_never_binds_a_numbered_sibling_of_an_unsuffixed_donor():
    hit = {"key": "m", "slots": {"movie": "Heat"}, "fixed": {},
           "answer_sig": {"_final_url": "https://films.test/m/heat", "_url_slot_map": {}}}
    params = {"movie": "Rocky"}
    why = sg.forced_params_refusal(_listing_res("https://films.test/m/rocky-2"), hit, params, dict(params))
    assert why and why.startswith("forced param not reflected")


def test_slug_never_binds_numeric_or_page_slots():
    # £50 vs page_size=50 stays refused: numbers need the recorded URL parameter binding
    assert sg._url_slug_positions("£50", "https://shop.test/books?page_size=50") == {}
    hit = {"key": "p", "slots": {"price": "£20"}, "fixed": {},
           "answer_sig": {"_final_url": "https://shop.test/books?max=20", "_url_slot_map": {}}}
    params = {"price": "£50"}
    why = sg.forced_params_refusal(_listing_res("https://shop.test/books?page_size=50"), hit, params, dict(params))
    assert why and "numeric/page slot" in why


def test_slot_map_reason_explains_an_empty_mapping():
    code = "def run(page, params):\n    page.goto('https://webscraper.io/test-sites/e-commerce/static/computers/laptops')\n"
    reason = sg.url_slot_map_reason(code, {"category": "Laptops"}, LAPTOPS, {})
    assert reason and reason.startswith("category: script never reads params")
    code2 = ("def run(page, params):\n    page.goto(BASE)\n"
             "    page.get_by_role('link', name=params['category']).click()\n")
    reason2 = sg.url_slot_map_reason(code2, {"category": "Laptops"}, LAPTOPS, {})
    assert reason2 == "category: value appears in the final URL but the script does not build the URL from it"
    assert sg.url_slot_map_reason(code2, {"category": "Laptops"}, LAPTOPS, {"category": {"path": [5]}}) is None


def _paged_hit(page="1", donor_final=LAPTOPS):
    return {"key": "e5753f39c5f8", "slots": {"category": "laptops", "page_number": page}, "fixed": {},
            "answer_sig": {"_final_url": donor_final, "_start_url": LAPTOPS, "_url_slot_map": {}, "records": True}}


def test_unchanged_first_page_on_the_donor_start_page_is_accepted():
    # r6 live M3: page 1 is the unparameterised start page, so the page slot has no URL binding
    params = {"category": "laptops", "page_number": "1"}
    res = _listing_res(LAPTOPS)
    assert sg.forced_params_refusal(res, _paged_hit(), params, dict(params), start_url=LAPTOPS) is None
    assert {b["slot"]: b["path"] for b in res["identity_evidence"]["bindings"]}["page_number"] == "donor_url"


def test_page_slots_other_than_an_unchanged_first_page_still_need_the_url_binding():
    # page 2 whose donor ended on the start URL (click pagination, URL unchanged): no URL evidence
    params = {"category": "laptops", "page_number": "2"}
    why = sg.forced_params_refusal(_listing_res(LAPTOPS), _paged_hit("2"), params, dict(params), start_url=LAPTOPS)
    assert why and "numeric/page slot 'page_number'" in why
    # changed page value back on the donor's URL
    params = {"category": "laptops", "page_number": "1"}
    why = sg.forced_params_refusal(_listing_res(LAPTOPS), _paged_hit("3"), params, dict(params), start_url=LAPTOPS)
    assert why and "numeric/page slot 'page_number'" in why
    # page 1 that did not land on the donor's final URL
    why = sg.forced_params_refusal(_listing_res(f"{LAPTOPS}?page=4"), _paged_hit(), params, dict(params),
                                   start_url=LAPTOPS)
    assert why and "numeric/page slot 'page_number'" in why
