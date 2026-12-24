"""A client that calls its values something else still gets the saved steps, and never with a value in the wrong box. By hand, without a browser."""
from __future__ import annotations

import pytest

from compass.act_agent import fitted, loosely
from compass.fields import makes, other_make

LOAN = {"summary": "Find monthly payment on ${loan} at {interest}% over {months} months", "params": ["interest", "loan", "months"],
        "kinds": {"loan": "number", "interest": "number", "months": "number"}, "steps": [{"verb": "fill", "value": f"{{{n}}}", "target": {"name": n}} for n in ("loan", "interest", "months")]}
SHOP = {"summary": "How many laptops under ${max} are listed", "params": ["max"], "kinds": {"max": "number"}, "steps": [{"verb": "fill", "value": "{max}", "target": {"name": "Max"}}]}


@pytest.mark.parametrize("route, task, given, want", [
    # a name that is called something else needs the very words of the route beside its number, and all others under their names
    (LOAN, "Find monthly payment on $9,200 at 8.35% over 36 months", {"principal": "9,200", "rate": "8.35", "term": "36"}, None),
    (LOAN, "Find monthly payment on $9,200 at 8.35% over 36 months", {"loan": "9,200", "interest": "8.35", "months": "36"}, {"loan": "9,200", "interest": "8.35", "months": "36"}),
    # the number is called something else, or stands on the other side
    (LOAN, "Find monthly payment on $9,200 at 3% fee over 36 months", {"principal": "9,200", "fee": "3", "term": "36"}, None),
    (LOAN, "Find monthly payment on $9,200 with a 3% fee over 36 months", {"loan": "9,200", "fee": "3", "months": "36"}, None),
    (LOAN, "Find monthly payment on $9,200 with a 3% fee over 36 months", {"loan": "9,200", "interest": "3", "months": "36"}, None),
    (LOAN, "Find monthly payment on $9,200 with 3% interest over 36 months", {"loan": "9,200", "interest rate": "3", "months": "36"}, {"loan": "9,200", "interest": "3", "months": "36"}),
    (LOAN, "Calculate the loan for $425 monthly payment at 7.2% over 54 months", {"amount": "425", "interest": "7.2", "months": "54"}, None),
    (LOAN, "Calculate the loan for a $425 payment at 6% interest over 180 months", {"loan": "425", "interest": "6", "months": "180"}, None),
    (LOAN, "How much can I borrow for $425 a month at 7.2% over 54 months", {"amount": "425", "interest": "7.2", "months": "54"}, None),
    (LOAN, "Find monthly payment on $9,200 at 2% a month over 36 months", {"principal": "9,200", "rate": "2", "term": "36"}, None),
    (LOAN, "Find monthly payment on $9,200 at 8.35% over 3 years", {"principal": "9,200", "rate": "8.35", "term": "3"}, None),
    (SHOP, "How many laptops over $700 are listed", {"min": "700"}, None),
    (SHOP, "How many laptops over $700 are listed", {"max": "700"}, None),
    (SHOP, "How many laptops above $700 are listed", {"price": "700"}, None),
    (SHOP, "How many laptops of at least $700 are listed", {"max": "700"}, None),
    (SHOP, "How many laptops for $700 or more are listed", {"max": "700"}, None),
    (SHOP, "How many laptops at $700 are listed", {"max": "700"}, None),
    (SHOP, "How many laptops not under $700 are listed", {"budget": "700"}, None),
])
def test_a_number_goes_only_where_the_words_beside_it_are_the_same(route, task, given, want):
    got = loosely(route, given, task)
    assert (got and got[0]) == want
    if want is None:
        assert fitted(route["params"], given, route["summary"], task) is None


def test_the_one_number_goes_to_the_one_gap_with_the_same_words_beside_it():
    assert fitted(["max"], {"budget": "700"}, SHOP["summary"], "How many laptops under $700 are listed") == {"max": "700"}


def test_two_values_are_never_joined_to_one_name():
    route = {"summary": "Find days to maturity for {product}", "params": ["product"], "kinds": {"product": "words"},
             "steps": [{"verb": "fill", "value": "{product}", "target": {"name": "Search"}}]}
    for given in ({"variety": "Dragon", "crop": "carrots"}, {"variety": "Dragon", "state": "refurbished"}, {"variety": "Dragon", "city": "Paris"}):
        assert loosely(route, given, f"Days to maturity for {' '.join(given.values())}") is None


def test_a_name_that_is_called_something_else():
    fits = lambda said, task, **given: fitted(["album"], given, said, task)  # noqa: E731
    assert fits("Find the year of {album}", "Find the year of Thriller", record="Thriller") == {"album": "Thriller"}
    for task in ("Find the year of the artist Thriller", "Find the year of the single Thriller"):
        assert fits("Find the year of {album}", task, record="Thriller") is None and fits("Find the year of the album {album}", task, record="Thriller") is None, task


def test_a_decimal_comma_is_not_a_decimal_point():
    was = makes(["{n}"], {"n": "2,000.50"}, "twice 2,000.50")
    assert not other_make(was, {"n": "1,500.50"}, "twice 1,500.50") and not other_make(was, {"n": "1500"}, "twice 1500")
    assert other_make(was, {"n": "1.500,50"}, "twice 1.500,50") == "n" and other_make(was, {"n": "7,5"}, "twice 7,5") == "n"
    assert other_make(makes(["{n}"], {"n": "2.000,50"}, ""), {"n": "1,500.50"}, "") == "n"
