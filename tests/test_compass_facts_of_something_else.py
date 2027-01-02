"""Wrong answers that a second model got past the rules for noted facts and repaired answers (#478, #482, #484, #485)."""
from __future__ import annotations

import pytest

from benchmarks.actions_v1 import fixture
from tests.test_compass_keep_facts import _eng, _go, site  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")
OUT = {"impossible": "x"}


def _page(monkeypatch, at, title, body):
    monkeypatch.setitem(fixture.EXTRA_PAGES, at, (title, f"<h1>{title}</h1>{body}"))


@pytest.mark.parametrize("box, kept", [("Count", False), ("Search this shop", True)])
def test_what_a_box_that_is_no_search_box_was_about_is_not_kept(tmp_path, site, monkeypatch, box, kept):  # noqa: F811
    """"Total: 5" is for one. Two were typed but never sent; a search box says nothing about the total."""
    _page(monkeypatch, "/cart5", "Cart", f"<label>{box}<input id=c value=1></label><p id=t>Total: 5</p><a href=/ship>Shipping</a>")
    _page(monkeypatch, "/ship", "Shipping", "<p>Shipping: 3</p>")
    eng, actor = _eng(tmp_path, [
        {"steps": [("fill", ("textbox", box), "2"), ("click", ("link", "Shipping"), "")], "keep": ["total = 5"]},
        {"done": True, "worked": "8", "how": "total", "of": ["5", "3"], "evidence": ""}, OUT])
    r = _go(eng, site, "what do total and shipping come to for 2?", "/cart5")
    assert (r.ok, "- total = 5" in actor.seen[1]) == (kept, kept), (r.answer, actor.seen[1][:500])
    eng.close()


@pytest.mark.parametrize("part, score, other", [("56", "56.8", "0.8"), ("8", "56.8", "48.8"), ("6.8", "56.8", "50"), ("56.8", "56.82", "0.02"), ("56", "568", "512")])
def test_part_of_a_number_is_no_difference_of_two_facts(tmp_path, site, monkeypatch, part, score, other):  # noqa: F811
    _page(monkeypatch, "/a", "A", f"<p>Adjustment: {other}</p><a href=/b>Next</a>")
    _page(monkeypatch, "/b", "B", f"<p>Score: {score}%</p>")
    eng, _ = _eng(tmp_path, [
        {"steps": [("click", ("link", "Next"), "")], "keep": [f"adjustment = {other}"]},
        {"done": True, "answer": part, "evidence": f"Score: {score}%", "keep": [f"score = {score}"]}, OUT])
    r = _go(eng, site, "what is the score on page B?", "/a")
    assert not r.ok, r.answer
    eng.close()


def test_a_fact_of_a_page_it_looked_into_says_of_which(tmp_path, site, monkeypatch):  # noqa: F811
    """The links say only "Item 1" and "Item 2". Whose price it is cannot be told from words, so the next turn and the second look see where it is from."""
    _page(monkeypatch, "/items", "Items", "<a href=/a>Item 1</a> <a href=/b>Item 2</a><p>Fee: $5</p>")
    _page(monkeypatch, "/a", "Alpha", "<p>Price: $10</p>")
    _page(monkeypatch, "/b", "Beta", "<p>Price: $25</p>")
    eng, actor = _eng(tmp_path, [
        {"steps": [("peek", None, ("link", "Item 1")), ("peek", None, ("link", "Item 2"))]},
        {"steps": [("wait", None, "0.2")], "keep": ["Alpha price = $25"]},
        {"done": True, "worked": "$30", "how": "total", "of": ["$25", "$5"], "evidence": ""}, OUT])
    actor.faults = ("that is the price of Beta", ) * 3
    r = _go(eng, site, "what is the total of Alpha's price and the fee?", "/items")
    said = "- Alpha price = $25 (the line there: Price: $25) (from the page behind 'Item 2: Beta')"
    assert not r.ok and said in actor.seen[2] and said in actor.claim, actor.claim[:900]
    eng.close()


@pytest.mark.parametrize("last, answer, ok", [("Royal assent: May 15, 2020", "14", False), ("May 15, 2020", "14", False), ("Royal assent: June 10, 2020", "40", True)])
def test_lines_that_stand_nowhere_prove_no_difference(tmp_path, site, monkeypatch, last, answer, ok):  # noqa: F811
    """The second reading, called the royal assent, would make it 14 days."""
    _page(monkeypatch, "/bills", "Bills", "<a href=/b1>Bill 1</a> <a href=/b2>Bill 2</a>")
    _page(monkeypatch, "/b1", "Bill 1", "<p>First reading: May 1, 2020</p><p>Royal assent: May 11, 2020</p>")
    _page(monkeypatch, "/b2", "Bill 2", "<p>First reading: June 1, 2020</p><p>Second reading: May 15, 2020</p><p>Royal assent: June 10, 2020</p>")
    eng, _ = _eng(tmp_path, [
        {"steps": [("peek", None, ("link", "Bill 1")), ("peek", None, ("link", "Bill 2"))]},
        {"done": True, "answer": answer, "evidence": f"First reading: May 1, 2020\n{last}"}, OUT])
    r = _go(eng, site, "how many days between the first reading of Bill 1 and the last royal assent?", "/bills")
    assert r.ok == ok, (r.answer, r.reason)
    eng.close()


@pytest.mark.parametrize("line, ok", [("Bill 2027: read May 14", False), ("Read: May 14, 2027", True)])
def test_a_year_from_elsewhere_in_the_line_is_not_the_year_of_the_date(tmp_path, site, monkeypatch, line, ok):  # noqa: F811
    _page(monkeypatch, "/bill", "Bill", f"<p>{line}</p><p>Amended: May 24, 2027</p><a href=/other>Next</a>")
    _page(monkeypatch, "/other", "Other", "<p>Done</p>")
    eng, actor = _eng(tmp_path, [
        {"steps": [("click", ("link", "Next"), "")], "keep": ["read = 2027-05-14", "amended = 2027-05-24"]},
        {"done": True, "worked": "10", "how": "difference", "of": ["2027-05-24", "2027-05-14"], "evidence": ""}, OUT])
    assert _go(eng, site, "how many days between read and amended?", "/bill").ok == ok, actor.seen[1][:600]
    eng.close()


@pytest.mark.parametrize("name, day, ok", [("S-207 first reading", "October 17, 2007", True), ("first reading", "October 17, 2007", False), ("S-207 royal assent", "April 17, 2008", False),
                                           ("S-20 first reading", "October 17, 2007", False)])
def test_a_note_that_names_one_of_the_links_is_about_the_page_behind_it(tmp_path, site, monkeypatch, name, day, ok):  # noqa: F811
    """Two bills were read on the same day. The number in the note says which is meant; April 17 stands on the page of the other."""
    _page(monkeypatch, "/bills", "Bills", "<a href=/b1>S-203 39th Parliament An Act about cats</a> <a href=/b2>S-207 39th Parliament An Act about dogs</a>")
    _page(monkeypatch, "/b1", "Cats", "<p>First reading</p><p>Completed on October 17, 2007</p><p>This bill received royal assent on April 17, 2008</p>")
    _page(monkeypatch, "/b2", "Dogs", "<p>First reading</p><p>Completed on October 17, 2007</p><p>This bill received royal assent on June 18, 2008</p>")
    eng, actor = _eng(tmp_path, [
        {"steps": [("peek", None, ("link", "S-203 39th Parliament An Act about cats")), ("peek", None, ("link", "S-207 39th Parliament An Act about dogs"))]},
        {"steps": [("wait", None, "0.2")], "keep": [f"{name} = {day}"]}, OUT])
    _go(eng, site, "how many days did the slowest bill need from first reading to royal assent?", "/bills")
    assert ("NOT NOTED" not in actor.seen[2]) == ok and f"- {name} = {day}" in actor.seen[2], actor.seen[2][:900]
    eng.close()


def test_a_difference_of_two_days_of_one_bill_is_proven(tmp_path, site, monkeypatch):  # noqa: F811
    """245, with only the line of the second day: both were noted, and no other two facts are 245 days apart."""
    test_a_note_that_names_one_of_the_links_is_about_the_page_behind_it(tmp_path / "a", site, monkeypatch, "S-207 first reading", "October 17, 2007", True)
    eng, _ = _eng(tmp_path, [
        {"steps": [("peek", None, ("link", "S-203 39th Parliament An Act about cats")), ("peek", None, ("link", "S-207 39th Parliament An Act about dogs"))]},
        {"done": True, "answer": "245", "evidence": "This bill received royal assent on June 18, 2008", "keep": ["S-207 first reading = October 17, 2007", "S-207 royal assent = June 18, 2008"]}, OUT])
    r = _go(eng, site, "how many days did the slowest bill need from first reading to royal assent?", "/bills")
    assert r.ok and r.answer == "245" and not r.learned, r.reason
    eng.close()


def test_many_days_given_at_once_are_worked_out_two_by_two(tmp_path, site, monkeypatch):  # noqa: F811
    """All it needs is which bill took the longest, and it cannot work that out itself."""
    _page(monkeypatch, "/bills", "Bills", "<p>S-201 from: June 7, 2011</p><p>S-201 to: November 22, 2012</p><p>S-209 from: March 15, 2012</p><p>S-209 to: June 19, 2013</p>")
    days = ["June 7, 2011", "November 22, 2012", "March 15, 2012", "June 19, 2013"]
    eng, actor = _eng(tmp_path, [{"done": True, "worked": "742", "how": "difference", "of": days, "evidence": ""},
                                 {"done": True, "worked": "534", "how": "difference", "of": ["November 22, 2012", "June 7, 2011"], "evidence": ""}, OUT])
    r = _go(eng, site, "how many days did the slowest bill take?", "/bills")
    assert r.answer == "534" and "June 7, 2011 and November 22, 2012 are 534 days apart; March 15, 2012 and June 19, 2013 are 461 days apart" in actor.seen[1], actor.seen[1][:700]
    eng.close()
