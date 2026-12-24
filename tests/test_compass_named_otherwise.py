"""A client that calls its values something else, or has other words for the same unit, still gets the saved steps, and never with a
value in the wrong box. By hand, without a browser."""
from __future__ import annotations

import types

import pytest

from compass.act_agent import by_unit, fitted, loosely
from compass.act_runner import ActionRunner

LOAN = {"summary": "Find monthly payment on ${loan} at {interest}% over {months} months", "params": ["interest", "loan", "months"],
        "kinds": {"loan": "number", "interest": "number", "months": "number"}, "steps": []}
ROWING = {"summary": "Use the calorie calculator for {rate} calories per hour, {weight} pounds, {minutes} minutes. Return calories burned.",
          "params": ["minutes", "rate", "weight"], "kinds": {"rate": "number", "weight": "number", "minutes": "number"}, "steps": []}


@pytest.mark.parametrize("route, task, given, want", [
    (LOAN, "Find monthly payment on $9,200 at 8.35% a year over 36 months", {"principal": "9,200", "rate": "8.35", "term": "36"}, {"loan": "9,200", "interest": "8.35", "months": "36"}),
    (ROWING, "Calories burned in 50 min at 610 cal/hr for 132 lbs", {"time": "50", "cal_hr": "610", "body": "132"}, {"minutes": "50", "rate": "610", "weight": "132"}),
    # the payment is what that route finds out: it is no loan, whatever the client calls it and however the task puts it
    (LOAN, "Calculate the loan for $425 monthly payment at 7.2% over 54 months", {"amount": "425", "interest": "7.2", "months": "54"}, None),
    (LOAN, "Calculate the loan for a payment of $425 at 7.2% over 54 months", {"amount": "425", "interest": "7.2", "months": "54"}, None),
    (LOAN, "How much can I borrow for $425 a month at 7.2% over 54 months", {"amount": "425", "interest": "7.2", "months": "54"}, None),
    (LOAN, "How much can I borrow with $425 at 7.2% over 54 months", {"payment": "425", "interest": "7.2", "months": "54"}, None),
    # another unit, another number of values, two of the same unit, a number said twice
    (LOAN, "Find monthly payment on $9,200 at 2% a month over 36 months", {"principal": "9,200", "rate": "2", "term": "36"}, None),
    (LOAN, "Find monthly payment on $9,200 at 8.35% over 3 years", {"principal": "9,200", "rate": "8.35", "term": "3"}, None),
    (LOAN, "Find monthly payment on \u20ac9,200 at 8.35% over 36 months", {"principal": "9,200", "rate": "8.35", "term": "36"}, None),
    (ROWING, "Calories burned in 50 min at 610 cal/hr for 60 kg", {"time": "50", "cal_hr": "610", "body": "60"}, None),
    (ROWING, "Calories burned in 50 min at 610 calories for 132 lbs", {"time": "50", "burned": "610", "body": "132"}, None),
    (LOAN, "Find monthly payment on $9,200 at 8.35% over 36 months with $500 down", {"principal": "9,200", "rate": "8.35", "term": "36", "down": "500"}, None),
    ({**LOAN, "summary": "Payment on ${loan} with ${down} down", "params": ["down", "loan"], "kinds": {"loan": "number", "down": "number"}}, "Payment on $900 with $50 down", {"a": "900", "b": "50"}, None),
    (LOAN, "Payment on $36 at 36% over 36 months", {"principal": "36", "rate": "36", "term": "36"}, None),
])
def test_numbers_go_where_their_unit_is(route, task, given, want):
    assert by_unit(route, task, given) == want


def test_a_name_given_in_two_parts():
    route = {"summary": "Find days to maturity for {product}", "params": ["product"], "kinds": {"product": "words"},
             "steps": [{"verb": "fill", "value": "{product}", "target": {"name": "Search"}}]}
    assert loosely(route, {"variety": "Dragon", "crop": "carrots"}, "Days to maturity for Dragon carrots") == ({"product": "Dragon carrots"}, {})
    # not side by side: nothing says that they are one name
    assert loosely(route, {"variety": "Dragon", "crop": "carrots"}, "Days to maturity for carrots like Dragon") is None
    assert loosely(route, {"variety": "Dragon", "shop": "Johnny's"}, "Days to maturity for Dragon at Johnny's") is None


def test_a_line_quoted_from_the_list_of_controls():
    text = "Coastal Circuit\n2006 to date\n1.550 miles / 2.494 km\nClub Circuit\n0.800 miles / 1.287 km"
    tab = types.SimpleNamespace(state=lambda: ("", text), recut=lambda x: {}, strayed=False)
    runner = types.SimpleNamespace(_verdict=lambda *a: False)

    def proven(answer, evidence):
        data = {"answer": answer, "evidence": evidence}
        try:
            return ActionRunner._proven(runner, tab, data)[0], data["evidence"]
        except AttributeError:  # past the check for the line
            return True, data["evidence"]
    quoted = '[24] tab "Coastal Circuit2006 to date 1.550 miles / 2.494 km" near "International Circuit"'
    assert proven("1.550 miles", quoted) == (True, "1.550 miles / 2.494 km")
    assert not proven("0.800 miles", quoted)[0] and not proven("9.999 miles", quoted.replace("1.550", "9.999"))[0]
    text = "Old course 5 km\nNew course 5 km"
    assert not proven("5 km", '[7] tab "Old course 5 km New course 5 km"')[0]  # which of the two?


def test_what_the_route_finds_out_is_not_typed_into_it():
    said, two = LOAN["summary"], {"interest": "7.2", "months": "54"}
    fits = lambda task, **more: fitted(LOAN["params"], {**two, **more}, said, task)  # noqa: E731
    assert fits("Calculate loan amount from $425 monthly payment at 7.2% over 54 months", payment="425") is None
    assert fits("Calculate loan amount from $425 monthly payment at 7.2% over 54 months", sum="425") is None
    assert fits("How much can I borrow for $425 a month at 7.2% over 54 months", sum="425") is None
    assert fits("Find monthly payment on $9,200 at 7.2% over 54 months", principal="9,200") == {**two, "loan": "9,200"}
    said = "Weight in stone of {weight} pounds"
    assert fitted(["weight"], {"mass": "60"}, said, "Weight in stone of 60 kg") is None and fitted(["weight"], {"mass": "60"}, said, "Weight in stone of 60 lbs") == {"weight": "60"}
    assert fitted(["hex"], {"color": "#e76f51"}, "Find closest websafe color for {hex}", "Find the closest websafe color of the hex color #e76f51") == {"hex": "#e76f51"}


def test_one_of_a_kind_left_on_both_sides():
    route = {"summary": "Redundancy pay on {date}, age {age}, {years} full years, \u00a3{weekly_pay} weekly", "params": ["age", "date", "weekly_pay", "years"], "steps": [
        {"verb": "fill", "value": f"{{{n}}}", "target": {"name": n}} for n in ("age", "date", "weekly_pay", "years")], "kinds": {"age": "number", "date": "day", "weekly_pay": "number", "years": "number"}}
    given = {"date": "3 June 2025", "age": "34", "years": "7"}
    task = "Redundancy pay on 3 June 2025, age 34, 7 full years, gross wage \u00a3600"
    assert loosely(route, {**given, "wage": "600"}, task)[0] == {**given, "weekly_pay": "600"}
    assert loosely(route, {**given, "wage": "600", "bonus": "50"}, task + " and a bonus of \u00a350") is None  # which of the two?
    assert loosely(route, {**given, "wage": "600"}, task.replace("\u00a3", "$")) is None
    assert loosely(route, {**given, "wage": "600"}, task + " a month") is None
