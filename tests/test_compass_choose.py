"""The cheapest, all under $20, how many: chosen in code from the whole list, on repeats and for other limits too."""
from __future__ import annotations

import pytest

from benchmarks.actions_v1.fixture import EXTRA_PAGES
from compass.act_agent import AgentActions
from compass.choose import amounts, below_nothing, choose, worked, worked_again
from tests.test_compass_actions import Actor, _eng
from tests.test_compass_long_lists import cards, paged, said, things, words
from tests.test_compass_several import _go, page, shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")


def pick(how, value="", by="price"):
    return {"by": by, "how": how, "value": value}


def priced(*prices):
    return [(f"Thing {n:02d}", p) for n, p in enumerate(prices, 1)]


@pytest.mark.parametrize("texts, nums", [
    (["$1,299.00", "$399.99"], [1299, 399.99]), (["1.299,00 \u20ac", "399,99 \u20ac"], [1299, 399.99]), (["1 234 kr", "999 kr"], [1234, 999]),
    (["4.5 out of 5", "3 out of 5"], [4.5, 3]), (["12k views", "1.2M views", "900 views"], [12e3, 1.2e6, 900]), (["$20k", "$1.5m"], [2e4, 1.5e6]),
    (["1 review", "12 reviews"], [1, 12]), (["Free", "$3.00"], [0, 3]), (["", "-7"], [None, -7]), (["0.125", "0.250"], [0.125, 0.25]),
    (["$25", "-$120", "\u2212$1,300.50", "\u2013$4", "$-7", "\uff0d$3"], [25, -120, -1300.5, -4, -7, -3]), (["25 \u20a9", "-\u20a9120"], [25, -120]), (["+\u00a35", "-\u00a35"], [5, -5]), (["US$5", "-US$6"], [5, -6]),
    (["EUR 5", "-EUR 6"], [5, -6]), (["\u20137\u00b0", "3\u00b0"], [-7, 3]), (["$5 - $20", "$5 - $30"], [20, 30]), (["$5 \u2013$20", "$5 \u2013$30"], [20, 30]),
    (["5,- \u20ac", "12,- \u20ac"], [5, 12])])
def test_numbers_as_pages_write_them(texts, nums):
    assert amounts(texts)[0] == nums


@pytest.mark.parametrize("texts", [["1.234", "5.678"], ["\u00a35", "$6"], ["3 kg", "500 g"], ["$5 $7", "$6 $9"], ["2h 5m", "1h 7m"],
                                   ["From $5", "$6"], ["$5", "Sold out"], ["1.5", "1,5"], ["", ""], ["$25", "($120)"], ["($25)", "($120)"], ["25", "(120)"], ["$25", "$120-"], ["25 \u20ac", "\u2212 120 \u20ac"], ["$25", "$- 120"],
                                   ["5% \u20139%", "5% \u201315%"], ["$50k \u2013$60k", "$50k \u2013$80k"], ["Basic \u2013$9", "Basic \u2013$15"], ["Balance $5", "Balance -$9"], ["- 5 kg", "- 7 kg"],
                                   ["-.50%", "2.00%"], ["\u2212,50", "2,00"], ["$25", "Owed ($120)"], ["$25", "$120 \u2212"], ["25", "(120)"], ["(12)", "(120)"], ["$25", "$ (120)"], ["25 USD", "(120) USD"]])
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
    signed = [["a", "$25"], ["b", "-$120"], ["c", "$40"]]
    of = lambda *p: [r[0] for r in choose(signed, ["name", "price"], list(p), 1)[1]]  # noqa: E731
    assert of(pick("lowest")) == ["b"] and of(pick("highest")) == ["c"] and of(pick("more than", "-$50")) == ["a", "c"] and of(pick("less than", "0")) == ["b"]
    for bad in (pick("less than", "20 kg"), pick("less than", "\u20ac20"), pick("less than", "cheap"), pick("less than", "($50)"), pick("less than", "$50-"), pick("more than", "(50)"), pick("less than", "1"), pick("lowest", by="weight")):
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


def test_the_lowest_balance_is_the_one_below_nothing(tmp_path, shop, page):  # noqa: F811
    """All of them fit the expected line, one of them new: the page is read, and "-$120" is less than "$25"."""
    rows = [("Checking", "$25"), ("Savings", "$40"), ("Travel", "$55"), ("Card", "-$120")]
    li = ["<li><h3>{}</h3><p>Balance: {}</p></li>".format(*r) for r in rows]
    page("/bank", f"<h1>Accounts</h1><ul id=u>{''.join(li[:3])}</ul><button onclick=\"u.insertAdjacentHTML('beforeend', '{li[3]}')\">Show all</button>")
    eng = _eng(tmp_path, Actor([{"steps": [("click", ("button", "Show all"), "")], "expect": "Balance: {answer}", "answer": "$1", "last": True},
                                {"read": {"table": {**said(rows, want=1), "pick": [pick("lowest")]}}}]))
    r = _go(eng, shop, "/bank", "show all accounts and give the name and balance of the one with the lowest balance")
    assert r.answer == "name: Card\nprice: -$120", r.reason
    eng.close()


@pytest.mark.parametrize("scalar", [False, True])
@pytest.mark.parametrize("sibling", [False, True])
def test_what_the_model_picks_when_code_cannot_compare_holds_for_that_page_only(tmp_path, shop, page, scalar, sibling):  # noqa: F811
    """"($30)" is not compared, so the model says who has over $100. Another time that may be somebody else, also when it was read at
    once in between, and when the same question was answered on another page of the site (``sibling``)."""
    say = f"give the name {'' if scalar else 'and balance '}of each account with a balance over $100"
    first = [("Checking", "$120"), ("Savings", "$80"), ("Card", "($30)")]
    then = [("Checking", "$75"), ("Savings", "$130"), ("Card", "($30)")]
    by_code = {"done": True, "table": {**said(first), "pick": [pick("more than", "100")]}}
    by_eye = lambda r: {"answer": r[0], "evidence": r[0]} if scalar else {"table": said([r])}  # noqa: E731
    actor = Actor([])
    eng = _eng(tmp_path, actor)
    ask = lambda path: eng.act(say, shop.url + path, fallback=False)  # noqa: E731
    if sibling:
        page("/own", f"<h1>Accounts</h1><ul>{cards(first[:1])}</ul>")
        actor.turns = [{"done": True, **by_eye(first[0])}]
        assert "Checking" in str(ask("/own").answer)
    page("/l", f"<h1>Accounts</h1><ul>{cards(first)}</ul>")
    actor.turns = [by_code, {"done": True, **by_eye(first[0])}]
    assert "Checking" in str(ask("/l").answer)
    for rows, who in ((then, then[1]), (first, first[0]), (then, then[1])):
        page("/l", f"<h1>Accounts</h1><ul>{cards(rows)}</ul>")
        actor.turns = [{"read": by_eye(who)}]
        r = ask("/l")
        assert who[0] in str(r.answer) and r.model_calls == 1, (r.answer, r.source, r.reason)
    whole = [*then[:2], ("Card", "$30")]  # now code can compare them, and does so from here on
    page("/l", f"<h1>Accounts</h1><ul>{cards(whole)}</ul>")
    actor.turns = [{"read": {"table": {**said(whole), "pick": [pick("more than", "100")]}}}]
    assert "Savings" in str(ask("/l").answer)
    page("/l", f"<h1>Accounts</h1><ul>{cards([first[0], first[1], whole[2]])}</ul>")
    r = ask("/l")
    assert "Checking" in str(r.answer) and not r.model_calls, (r.answer, r.source, r.reason)
    eng.close()


@pytest.mark.parametrize("scalar", [False, True])
@pytest.mark.parametrize("then", ["with a balance over $200", "over $0.2k", "exceeding $200", "with 200 dollars or more"])
def test_another_limit_is_read_as_well(tmp_path, shop, page, scalar, then):  # noqa: F811
    """However it is worded, after "over $100" had to be picked by hand. Only one account shows then, and the model reads it at once."""
    by_eye = lambda r: {"answer": r[0], "evidence": r[0]} if scalar else {"table": said([r])}  # noqa: E731
    first = [("Checking", "$120"), ("Savings", "$80"), ("Card", "($30)")]
    actor = Actor([{"done": True, "params": {"limit": "100"}, "table": {**said(first), "pick": [pick("more than", "100")]}},
                   {"done": True, "params": {"limit": "100"}, **by_eye(first[0])}])
    eng = _eng(tmp_path, actor)
    ask = lambda which: eng.act(f"give the name {'' if scalar else 'and balance '}of each account {which}", shop.url + "/l", fallback=False)  # noqa: E731
    page("/l", f"<h1>Accounts</h1><ul>{cards(first)}</ul>")
    assert "Checking" in str(ask("with a balance over $100").answer)
    for rows, who in (([("Savings", "$235")], 0), ([("Checking", "$260"), ("Savings", "$180")], 0), ([("Checking", "$90"), ("Savings", "$1,235")], 1), ([("Checking", "$260"), ("Savings", "$180")], 0)):
        page("/l", f"<h1>Accounts</h1><ul>{cards(rows)}</ul>")
        actor.turns = [{"read": by_eye(rows[who])}, {"done": True, "params": {"limit": "200"}, **by_eye(rows[who])}]
        r = ask(then)
        if actor.turns and "read" in actor.turns[0]:
            actor.turns.pop(0)
        assert rows[who][0] in str(r.answer) and r.model_calls, (r.answer, r.source, r.reason)
    eng.close()


@pytest.mark.parametrize("fourth", [("Travel", "$95"), ("Everyday", "$25")])
def test_a_list_that_cannot_be_compared_is_not_judged_by_its_last_page(tmp_path, shop, page, fourth):  # noqa: F811
    """The pages were turned to read it. The model is not asked about the one that happens to show now, also when that begins with the same row."""
    rows = [("Everyday", "$25"), ("Checking", "$1,200"), ("Card", "$50"), fourth, ("Gift", "$60"), ("Wallet", "$10")]
    owed = [("Card", "($50)") if r[0] == "Card" else r for r in rows]
    most = {"done": True, "table": {**said(rows[:2], "Next", 1), "pick": [pick("highest")]}}
    last = {"done": True, "table": {**said(rows[3:], "", 1), "pick": [pick("highest")]}}
    say = "give the name and balance of the account with the highest balance on all pages"
    for path, turns in (("a", [most, most, last, last]), ("b", [most, last, last])):
        eng = _eng(tmp_path / path, Actor(turns))
        if path == "a":
            paged(page, "/l", rows[:3], rows[3:])
            assert _go(eng, shop, "/l-1", say).answer == "name: Checking\nprice: $1,200"
        paged(page, "/l", owed[:3], owed[3:])
        assert _go(eng, shop, "/l-1", say).answer is None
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


def test_a_limit_below_nothing_is_not_kept_for_the_same_words_without_the_minus(tmp_path, shop, page):  # noqa: F811
    eng = _eng(tmp_path, actor := Actor([]))
    acts = AgentActions(eng)
    both, one = [("Checking", "$175"), ("Savings", "$125")], [("Checking", "$175"), ("Savings", "$25")]
    say = "give the name and balance of each account with a balance over {}$100"
    page("/l", f"<h1>Accounts</h1><ul>{cards(both)}</ul>")
    s = acts.start(say.format("-"), f"{shop.url}/l", values={"limit": "100"})
    assert acts.done(s["session_id"], "", "", table={**said(both), "pick": [pick("more than", "-$100")]})["ok"]
    for rows, who in (([("Savings", "$15"), ("Card", "-$300")], 0), ([("Savings", "-$150"), ("Card", "$30")], 1)):  # the same limit again is read each time
        page("/l", f"<h1>Accounts</h1><ul>{cards(rows)}</ul>")
        actor.turns = [{"read": {"table": said([rows[who]])}}]
        r = eng.act(say.format("-"), f"{shop.url}/l", fallback=False)
        assert rows[who][0] in r.answer and r.model_calls, r.answer
    page("/l", f"<h1>Accounts</h1><ul>{cards(one)}</ul>")
    again = acts.start(say.format(""), f"{shop.url}/l", values={"limit": "100"})
    assert not again.get("answer"), again
    assert acts.done(again["session_id"], "", "", table={**said(one), "pick": [pick("more than", "$100")]})["ok"]
    r = eng.act(say.format(""), f"{shop.url}/l", fallback=False)
    assert "Checking" in r.answer and "Savings" not in r.answer and not r.model_calls
    eng.close()


def test_a_limit_with_its_minus_after_the_currency_is_below_nothing_too():
    assert [x for x in ("-$100", "USD -100", "US$-100", "$\u2212100", "$100", "2026-12-26", "100") if below_nothing(x)] == ["-$100", "USD -100", "US$-100", "$\u2212100"]


ALL_PAGES = "give the name and balance of the account with the highest balance on all pages"


def test_a_page_that_sends_by_being_opened_is_not_opened_again(tmp_path, shop, page):  # noqa: F811
    """The list could not be compared after its pages were turned; the way back to its start is one more order."""
    def mount(card):
        rows = [("Everyday", "$25"), ("Checking", "$1200"), ("Card", card), ("Travel", "$95"), ("Gift", "$60"), ("Wallet", "$10")]
        paged(page, "/l", rows[:3], rows[3:])
        page("/l-1", EXTRA_PAGES["/l-1"][1] + "<script>fetch('/order',{method:'POST'})</script>")
        return rows
    rows = mount("$50")
    eng = _eng(tmp_path, Actor([{"done": True, "table": {**said(rows[:2], "Next", 1), "pick": [pick("highest")]}}, {"impossible": "stop"}]))
    assert _go(eng, shop, "/l-1", ALL_PAGES).ok
    mount("($50)")
    before = len(shop.writes)
    r = _go(eng, shop, "/l-1", ALL_PAGES)
    assert len(shop.writes) - before == 1 and not r.answer
    eng.close()


def test_an_agent_that_says_the_same_again_is_not_believed(tmp_path, shop, page):  # noqa: F811
    first = [("Everyday", "$25"), ("Gift", "$60")]
    paged(page, "/l", first + [("Checking", "$1200"), ("Card", "($50)")], first + [("Travel", "$95"), ("Wallet", "$10")])
    acts = AgentActions(eng := _eng(tmp_path, Actor([])))
    sid = acts.start(ALL_PAGES, f"{shop.url}/l-1")["session_id"]
    for _ in range(3):
        r = acts.done(sid, "", "", table={**said(first, "here", 1), "pick": [pick("highest")]})
        assert r["status"] == "driving" and "go back to its start" in r["error"], r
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


@pytest.mark.parametrize("how, of, answer, again, then", [
    ("difference", ["16:49", "14:07"], "162", ["18:52", "14:48"], "244"),
    ("difference", ["16:49", "16:07"], "42 minutes", ["16:49", "14:49"], "120 minutes"),
    ("difference", ["16:49", "14:07"], "2.7", ["16:49", "14:49"], "2"),
    ("difference", ["16:49", "14:07"], "2.7", ["16:49", "14:08"], None),  # it does not come out even in hours
    ("difference", ["2 h 35 min", "50 min"], "105", ["3 h", "2h 5min"], "55"),
    ("difference", ["1:02:10", "58:10"], None, None, None),
    ("difference", ["16:49", "4:07 PM"], None, None, None),
    ("difference", ["$44.50", "$31.00"], "13.50", ["$1,044.50", "$31.00"], "1,013.50"),
    ("difference", ["$44.50", "$31.00"], "$13.50", ["\u20ac44.50", "\u20ac31.00"], None),  # another currency
    ("difference", ["$44.50", "$31.00"], "$13.50", ["$31.00", "$44.50"], None),  # the other one is dearer now
    ("difference", ["$44.50", "\u20ac31.00"], "13.50", None, None),
    ("difference", ["12,50 \u20ac", "7,20 \u20ac"], "5,30 \u20ac", ["1.012,50 \u20ac", "7,20 \u20ac"], "1.005,30 \u20ac"),
    ("difference", ["1.85 m", "185 cm"], "0", None, None),
    ("difference", ["8 May 2024", "1 May 2024"], "7", ["2 March 2024", "28 February 2024"], "3"),
    ("difference", ["1,234", "234"], "1,000", ["900", "100"], "800"),
    ("difference", ["1,234", "234"], "1000", ["900", "100"], None),  # not written as the page writes it
    ("total", ["$5.25", "$5.25", "$1.00"], "$11.50", ["$5.25", "$5.25", "$2.00"], "$12.50"),
    ("total", ["45 min", "1 h 30 min"], "135", ["45 min", "1 h"], "105"),
    ("total", ["5", "5"], "11", None, None),
    ("difference", ["1,5 kg", "0,5 kg"], "1,0 kg", ["2,345 kg", "1,500 kg"], None),  # 0,845 or 845?
    ("difference", ["2:35", "0:50"], "105 minutes", ["2:35:00", "0:50:30"], None),
    ("difference", ["16:49", "14:07"], "162 hours", None, None),
    ("difference", ["\u20ac44.50", "\u20ac31.00"], "$13.50", None, None),
    ("total", ["$1.5M", "$900K"], "2.4 million dollars", None, None),
    ("difference", ["$1.5M", "$900K"], "$600000", ["$2.5M", "$900K"], None),  # not written as code would write it
    ("total", ["5 of 10", "6 of 10"], "11", None, None),
    ("total", ["5"], "5", None, None),
    ("total", ["$10", "-$4"], "$14", None, None),
    *(("total", ["$10", "-$4"], six, None, None) for six in ("-$6", "($6)", "$6-", "$6\u2212", "Total: ($6)", "$ (6)", "\uff0d$6", "\u2014$6", "minus $6")),
    ("difference", ["\u20115", "3"], "-8", ["-6", "3"], "-9"),
    ("total", ["$10", "-$4"], "$6", ["$10", "-$3"], "$7"),
    ("difference", ["5", "3"], "2:00", None, None),
])
def test_a_sum_is_worked_out_again(how, of, answer, again, then):
    if again is None:
        with pytest.raises(ValueError):
            worked(how, of, answer or "242")
    else:
        assert worked_again(worked(how, of, answer), again) == then
