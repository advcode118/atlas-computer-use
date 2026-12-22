"""The cheapest, all under $20, how many: chosen in code from the whole list, on repeats and for other limits too."""
from __future__ import annotations

import pytest

from compass.act_agent import AgentActions
from compass.choose import amounts, choose
from tests.test_compass_actions import Actor, _eng
from tests.test_compass_long_lists import paged, said, things, words
from tests.test_compass_several import _go, page, shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")


def pick(how, value="", by="price"):
    return {"by": by, "how": how, "value": value}


def priced(*prices):
    return [(f"Thing {n:02d}", p) for n, p in enumerate(prices, 1)]


@pytest.mark.parametrize("texts, nums", [
    (["$1,299.00", "$399.99"], [1299, 399.99]), (["1.299,00 \u20ac", "399,99 \u20ac"], [1299, 399.99]), (["1 234 kr", "999 kr"], [1234, 999]),
    (["4.5 out of 5", "3 out of 5"], [4.5, 3]), (["12k views", "1.2M views", "900 views"], [12e3, 1.2e6, 900]), (["$20k", "$1.5m"], [2e4, 1.5e6]),
    (["1 review", "12 reviews"], [1, 12]), (["Free", "$3.00"], [0, 3]), (["", "-7"], [None, -7]), (["0.125", "0.250"], [0.125, 0.25])])
def test_numbers_as_pages_write_them(texts, nums):
    assert amounts(texts)[0] == nums


@pytest.mark.parametrize("texts", [["1.234", "5.678"], ["\u00a35", "$6"], ["3 kg", "500 g"], ["$5 $7", "$6 $9"], ["2h 5m", "1h 7m"],
                                   ["From $5", "$6"], ["$5", "Sold out"], ["1.5", "1,5"], ["", ""]])
def test_a_column_that_does_not_say_what_it_means_is_not_compared(texts):
    with pytest.raises(ValueError):
        amounts(texts)


def test_dates():
    rows = [["a", "12 March 2024"], ["b", "Dec 1, 2023"], ["c", "2024-03-13"]]
    left = lambda *p: [r[0] for r in choose(rows, ["name", "when"], list(p), 1)[1]]  # noqa: E731
    assert left(pick("highest", by="when")) == ["c"] and left(pick("lowest", by="when")) == ["b"]
    assert left(pick("more than", "1 March 2024", by="when")) == ["a", "c"]
    with pytest.raises(ValueError):
        amounts(["03/04/2024", "05/06/2024"])  # March or April?
    assert amounts(["1,234.50", "1,999.00"])[0] == [1234.5, 1999]


def test_limits_order_and_ties():
    rows = [["a", "$20.00"], ["b", "$5.00"], ["c", ""], ["d", "$5.00"], ["e", "$1,100.00"]]
    left = lambda *p, top=1: [r[0] for r in choose(rows, ["name", "price"], list(p), top)[1]]  # noqa: E731
    assert left(pick("lowest")) == ["b", "d"]  # both are the cheapest
    assert left(pick("highest"), top=2) == ["e", "a"]
    assert left(pick("less than", "20")) == ["b", "d"] and left(pick("at most", "$20")) == ["a", "b", "d"]
    assert left(pick("highest"), pick("less than", "1.000,00")) == ["a"]
    assert left(pick("at least", "1k")) == ["e"] and left(pick("more than", "5"), pick("count")) == ["2"] and left(pick("more than", "5000"), pick("count")) == ["0"]
    for bad in (pick("less than", "20 kg"), pick("less than", "\u20ac20"), pick("less than", "cheap"), pick("less than", "1"), pick("lowest", by="weight")):
        with pytest.raises(ValueError):
            left(bad)


def test_the_cheapest_on_any_page_and_again_when_prices_have_changed(tmp_path, shop, page):  # noqa: F811
    rows = priced("$30.00", "$25.50", "$41.00", "$19.99", "$22.00", "$8.00", "$1,000.00")
    paged(page, "/l", rows[:3], rows[3:5], rows[5:])
    actor = Actor([{"done": True, "table": {**said(rows[:3], "Next", 1), "pick": [pick("lowest")]}}])
    eng, say = _eng(tmp_path, actor), "find the cheapest of all the things and tell me its name and price"
    r = _go(eng, shop, "/l-1", say)
    assert (r.answer, r.model_calls) == ("name: Thing 06\nprice: $8.00", 1), r.reason
    assert r.metadata["data"] == {"name": "Thing 06", "price": "$8.00"} and "(of 7 in the list)" in r.evidence[0].snippet
    rows = priced("$30.00", "$25.50", "$4.00", "$19.99", "$22.00", "$8.00")
    paged(page, "/l", rows[:3], rows[3:])
    r = _go(eng, shop, "/l-1", say)
    assert (r.answer, r.model_calls) == ("name: Thing 03\nprice: $4.00", 0), r.reason
    rows = priced("$30.00", "$25.50", "\u20ac4.00")  # not comparable any more: no guess
    paged(page, "/l", rows)
    actor.turns = [{"done": False, "impossible": "two currencies"}]
    r = _go(eng, shop, "/l-1", say)
    assert r.answer is None
    eng.close()


@pytest.mark.parametrize("limit", ["13", "$13"])
def test_another_limit_needs_no_model(tmp_path, shop, page, limit):  # noqa: F811
    rows = things(1, 23)
    paged(page, "/l", rows[:10], rows[10:20], rows[20:])
    eng = _eng(tmp_path, Actor([{"done": True, "table": {**said(rows[:5], "Next"), "pick": [pick("less than", "13")]}, "params": {"limit": limit}}]))
    r = _go(eng, shop, "/l-1", "list the name and price of all things under $13")
    assert (r.answer, r.model_calls) == (words(rows[:12]), 1), r.reason
    r = _go(eng, shop, "/l-1", "list the name and price of all things under $5")
    assert (r.answer, r.model_calls) == (words(rows[:4]), 0), r.reason
    eng.close()


def test_how_many_there_are(tmp_path, shop, page):  # noqa: F811
    rows = things(1, 23)
    paged(page, "/l", rows[:10], rows[10:20], rows[20:])
    eng = _eng(tmp_path, Actor([{"done": True, "table": {**said(rows[:5], "Next"), "pick": [pick("more than", "9"), pick("count", by="")]}}]))
    for calls in (1, 0):
        r = _go(eng, shop, "/l-1", "how many of all the things cost more than $9?")
        assert (r.answer, r.model_calls) == ("15", calls), r.reason
    eng.close()


def test_a_pick_without_the_list_is_asked_for_again(tmp_path, shop, page):  # noqa: F811
    rows = things(1, 6)
    paged(page, "/l", rows)
    actor = Actor([{"done": True, "table": {**said(rows[:1], "here"), "pick": [pick("lowest")]}}, {"done": True, "table": {**said(rows[:4], ""), "pick": [pick("highest")]}}])
    eng = _eng(tmp_path, actor)
    r = _go(eng, shop, "/l-1", "which thing is the most expensive?")
    assert r.answer == "name: Thing 06\nprice: $6.50" and "give its first rows" in actor.seen[-1], r.reason
    eng.close()


def test_an_agent_picks_the_same_way(tmp_path, shop, page):  # noqa: F811
    rows = things(1, 23)
    paged(page, "/l", rows[:10], rows[10:20], rows[20:])
    eng = _eng(tmp_path, Actor([]))
    acts, task = AgentActions(eng), f"On {shop.url}/l-1 find the 2 most expensive things, with prices"
    out = acts.done(acts.start(task, f"{shop.url}/l-1")["session_id"], "", "", table={**said(rows[:3], "Next", 2), "pick": [pick("highest")]})
    assert out["ok"] and out["answer"] == "Thing 23, $23.50\nThing 22, $22.50", out
    again = acts.start(task, f"{shop.url}/l-1")
    assert again["ok"] and again["answer"] == out["answer"]
    eng.close()
