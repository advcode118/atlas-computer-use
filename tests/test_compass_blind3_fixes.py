"""Unit tests for general reuse and lean-view improvements (split 5-6 part codes, prefixed URLs, findAll no-near, select strip, composed query params)."""
from __future__ import annotations

import pytest

from compass import told
from compass.act_agent import AgentActions, _expand_months, _strip_prefixed_sign, loosely, set_already
from compass.act_runner import straight_there
from compass.actions import _PARTS, part_of, templatize
from compass.fields import PART_FORMS, in_boxes
from tests.test_compass_actions import Actor, _eng
from tests.test_compass_several import page, shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")


def test_five_part_dotted_code_splits_into_boxes():
    row = lambda v: {"verb": "fill", "value": v, "target": {"name": "Box"}}  # noqa: E731
    rows = [row(p) for p in ("192", "168", "40", "0", "26")]
    out = in_boxes(rows, {"subnet": "192.168.40.0/26"})
    assert [r.get("gap") for r in out] == [f"{{subnet:n{k}of5}}" for k in range(1, 6)]
    assert [PART_FORMS[f"n{k}of5"]("172.16.9.0/24") for k in range(1, 6)] == ["172", "16", "9", "0", "24"]


def test_templatize_url_handles_prefixed_hex_code_digits_and_param_prefix():
    assert templatize("https://example.test/2a9d8f", {"hex": "#2a9d8f"}, url=True) == "https://example.test/{hex:plain}"
    assert templatize("https://example.test/defs/416.html", {"id": "CWE-416"}, url=True) == "https://example.test/defs/{id:digits}.html"
    assert templatize("https://example.test/info/rfc2616", {"rfc": "2616"}, url=True) == "https://example.test/info/rfc{rfc}"
    assert _PARTS["digits"]("CWE-416") == "416" and _PARTS["digits"]("125") == "125"
    assert part_of("250", {"amount": "$250"}) == "{amount:plain}"


def test_set_already_keeps_default_box_when_two_params_share_a_value():
    obs = {
        "els": [
            {"i": 0, "role": "combobox", "name": "year1 month", "value": "January", "options": ["January", "June"]},
            {"i": 1, "role": "combobox", "name": "year2 month", "value": "November", "options": ["January", "June"]},
        ]
    }
    given = {"from_month": "January", "to_month": "January"}
    steps = [{"verb": "choose", "el": 1, "value": "January"}]
    added = set_already(obs, given, steps)
    assert added == [{"verb": "choose", "el": 0, "value": "January"}]


def test_expand_months_strip_sign_and_code_number_loosely():
    assert _expand_months({"amount": "75", "from": "October 1995", "to": "October 2022"}, ["amount", "from_month", "from_year", "to_month", "to_year"]) == {
        "amount": "75",
        "from_month": "October",
        "from_year": "1995",
        "to_month": "October",
        "to_year": "2022",
    }
    assert _strip_prefixed_sign({"amount": "$250"}, "buying power of ${amount}") == {"amount": "250"}
    route = {
        "summary": "Look up {id} name",
        "start_url": "https://example.test/defs/{id:digits}.html",
        "params": ["id"],
        "kinds": {"id": "code"},
        "steps": [],
    }
    got = loosely(route, {"id": "125"})
    assert got is not None and got[0] == {"id": "125"}


def test_straight_there_collapses_noop_search_click_before_parameterized_goto():
    steps = [
        {"verb": "fill", "value": "{rfc}", "target": {"name": "Search"}, "after": {}},
        {"verb": "click", "value": "", "target": {"name": "Submit search"}, "after": {}},
        {"verb": "goto", "value": "https://example.test/info/rfc{rfc}", "after": {"url": "/info/rfc{rfc}"}},
    ]
    out = straight_there(steps, "https://example.test/search/")
    assert len(out) == 1 and out[0]["verb"] == "goto"
    cart = [steps[0], {"verb": "click", "value": "", "target": {"name": "Add to cart"}}, steps[2]]
    assert straight_there(cart, "https://example.test/search/") == cart


def test_select_options_stripped_even_when_reordered_and_large_numeric_links_stay_links():
    years = [str(y) for y in range(1913, 1930)]
    els = [
        {"i": 0, "role": "combobox", "name": "Year", "value": "1920", "options": ["1925", *years[:5]], "first_opts": years[:8], "many": len(years), "last": years[-1]},
        *[{"i": 1 + k, "role": "link", "name": str(400 + k), "href": f"/defs/{400 + k}.html"} for k in range(20)],
    ]
    text = "Header\n" + "\n".join(years) + "\nTarget line: Answer 42"
    out = told.view({"url": "https://example.test/", "title": "T", "els": els, "text": text, "words": ["answer"]}, look="Answer 42")
    assert '[1] link "400"' not in out and "Target line: Answer 42" in out
    plain = told.view({"url": "https://example.test/", "title": "T", "els": els, "text": text, "words": ["answer"]})
    body = plain.split("PAGE TEXT:\n", 1)[1]
    assert "1914" not in body and "1925" not in body and "Target line: Answer 42" in body


def test_numbered_inputs_match_by_exact_name_before_loose_digit_mask(tmp_path, shop, page):  # noqa: F811
    html = (
        "<form><div class=row><label>Octet 1 <input value=10 oninput=\"upd()\"></label>"
        "<label>Octet 2 <input value=20 oninput=\"upd()\"></label>"
        "<label>Octet 3 <input value=30 oninput=\"upd()\"></label>"
        "<label>Prefix <input value=24 oninput=\"upd()\"></label>"
        "<span id=d>Result: 10.20.30/24</span></div></form>"
        "<script>function upd(){const i=document.querySelectorAll('input');d.textContent='Result: '+i[0].value+'.'+i[1].value+'.'+i[2].value+'/'+i[3].value;}</script>"
    )
    page("/oct", html)
    acts = AgentActions(_eng(tmp_path, Actor([])))
    one = acts.start("Find Result for 192.168.1/26", f"{shop.url}/oct", values={"subnet": "192.168.1/26"})
    els = {e.get("name"): e["i"] for e in acts._sessions[one["session_id"]].obs["els"]}
    acts.step(
        one["session_id"],
        [
            {"verb": "fill", "el": els["Octet 1"], "value": "192"},
            {"verb": "fill", "el": els["Octet 2"], "value": "168"},
            {"verb": "fill", "el": els["Octet 3"], "value": "1"},
            {"verb": "fill", "el": els["Prefix"], "value": "26"},
        ],
    )
    assert acts.done(one["session_id"], "192.168.1/26", "Result: 192.168.1/26")["learned"]
    two = acts.start("Find Result for 172.16.9/24", f"{shop.url}/oct", values={"subnet": "172.16.9/24"})
    assert two["status"] == "verified" and two["answer"] == "172.16.9/24", two
