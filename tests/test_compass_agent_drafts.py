"""Steps of a task whose answer nobody confirmed are done ahead for one like it, and are good for nothing else; and which of the
client's values goes in which gap of a saved route."""
from __future__ import annotations

import pytest

from compass.act_agent import AgentActions, loosely
from compass.fields import kind_of
from tests.test_compass_actions import Actor, _eng
from tests.test_compass_several import page, shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")
SUM = ("<h1>Trips</h1><form {how} onsubmit=\"{js}\"><label>Miles <input name=miles></label><label>Miles per gallon <input name=mpg></label>"
       "<button>Calculate</button></form><p id=out></p>")
ADD = "event.preventDefault();document.getElementById('out').textContent='Fuel needed: '+(this.miles.value/this.mpg.value)+' gallons'"


def _drive(acts, url, miles, mpg, **more):
    out = acts.start(f"How much fuel for a trip of {miles} miles at {mpg} mpg?", url, values={"distance": miles, "economy": mpg}, **more)
    n = lambda name: next(i for i, e in enumerate(acts._sessions[out["session_id"]].obs["els"]) if e.get("name", "") == name)  # noqa: E731
    return out, acts.step(out["session_id"], [{"verb": "fill", "el": n("Miles"), "value": miles}, {"verb": "fill", "el": n("Miles per gallon"), "value": mpg},
                                              {"verb": "click", "el": n("Calculate")}])


@pytest.fixture
def trip(tmp_path, shop, page):  # noqa: F811
    page("/trip", SUM.format(how="", js=ADD))
    return AgentActions(_eng(tmp_path, Actor([]))), f"{shop.url}/trip"


def test_steps_nobody_confirmed_are_done_ahead_for_a_task_like_it(trip):
    acts, url = trip
    _, did = _drive(acts, url, "300", "30")
    assert "10 gallons" in did["page"] and not acts.eng.store.all_action_skills()  # told the user, and never called done
    got = acts.start("fuel used on 480 miles, 40 mpg?", url, values={"miles": "480", "mpg": "40"})
    assert got["status"] == "driving" and "12 gallons" in got["page"] and "answer" not in got, got
    assert got["saved_steps"]["done_with"] == {"distance": "480", "economy": "40"} and "its_answer" not in got["saved_steps"]
    same = acts.start("How much fuel for a trip of 300 miles at 30 mpg?", url, values={"distance": "300", "economy": "30"})
    assert same["status"] == "driving" and "answer" not in same and "saved_routes" not in same, same  # not even for the same task


def test_a_draft_is_gone_once_the_route_is_saved_given_up_or_forgotten(trip):
    acts, url = trip
    site = lambda: acts.eng.store.action_drafts(acts._sessions[one["session_id"]].site if one["session_id"] in acts._sessions else where)  # noqa: E731
    one, _ = _drive(acts, url, "300", "30")
    where = acts._sessions[one["session_id"]].site
    assert len(site()) == 1
    assert acts.done(one["session_id"], "10 gallons", "Fuel needed: 10 gallons")["learned"] and not site()
    acts.eng.store.forget(site=where)
    one, _ = _drive(acts, url, "300", "30")
    acts.close(one["session_id"])
    assert not site()
    one, _ = _drive(acts, url, "300", "30")
    acts.eng.store.forget(site=where)
    assert not site()


def test_a_draft_that_fails_is_dropped_and_a_saved_route_goes_first(trip, page):  # noqa: F811
    acts, url = trip
    one, _ = _drive(acts, url, "300", "30")
    where = acts._sessions[one["session_id"]].site
    page("/trip", "<h1>Trips</h1><p>Closed for repairs</p>")
    got = acts.start("fuel used on 480 miles, 40 mpg?", url, values={"miles": "480", "mpg": "40"})
    assert got["status"] == "driving" and "saved_steps" not in got and not acts.eng.store.action_drafts(where), got


def test_nothing_is_kept_of_steps_that_send(tmp_path, shop, page):  # noqa: F811
    page("/trip", SUM.format(how="method=post action=/trip", js=""))
    acts = AgentActions(_eng(tmp_path, Actor([])))
    one, _ = _drive(acts, f"{shop.url}/trip", "300", "30", allow_sends=True)
    assert not acts.eng.store.action_drafts(acts._sessions[one["session_id"]].site)


def test_a_route_asked_for_in_another_form_is_only_done_ahead(trip):
    acts, url = trip
    ask = lambda miles, mpg, form: dict(task=f"How much fuel for a trip of {miles} miles at {mpg} mpg, to {form} decimals?", start_url=url, values={"distance": miles, "economy": mpg, "decimals": form})  # noqa: E731
    out = acts.start(**ask("300", "30", "two"))
    n = lambda name: next(i for i, e in enumerate(acts._sessions[out["session_id"]].obs["els"]) if e.get("name", "") == name)  # noqa: E731
    acts.step(out["session_id"], [{"verb": "fill", "el": n("Miles"), "value": "300"}, {"verb": "fill", "el": n("Miles per gallon"), "value": "30"}, {"verb": "click", "el": n("Calculate")}])
    assert acts.done(out["session_id"], "10 gallons", "Fuel needed: 10 gallons")["learned"]
    assert acts.start(**ask("480", "40", "two"))["status"] == "verified"
    got = acts.start(**ask("600", "40", "2"))
    assert got["status"] == "driving" and "15 gallons" in got["page"] and "its_answer" not in got["saved_steps"], got


def _route(summary, values):
    units = {k: v[0] if v[0] == "$" else v[-1] for k, v in values.items() if v[0] == "$" or v[-1] == "%"}
    steps = [{"verb": "fill", "value": "{" + k + "}", "target": {"name": k}} for k in values]
    return {"skill_id": "act_1", "summary": summary, "params": sorted(values), "kinds": {k: kind_of(v) for k, v in values.items()}, "units": units, "steps": steps}


@pytest.mark.parametrize("route, task, given, want", [
    (_route("Find monthly payment on ${loan} at {interest}% over {months} months", {"loan": "9,000", "interest": "5", "months": "12"}),
     "Monthly payment for $31,000 car loan at 5.75% for 72 months", {"amount": "31,000", "rate": "5.75", "months": "72"}, {"loan": "31,000", "interest": "5.75", "months": "72"}),
    (_route("Find resistance for {voltage} volts and {current} amps", {"voltage": "12", "current": "3"}), "9 volts 2 amps, ohms?", {"volts": "9", "amps": "2"}, {"voltage": "9", "current": "2"}),
    (_route("Percent change from {from} to {to}", {"from": "80", "to": "92"}), "price was 48 now 57, whats the % change?", {"old": "48", "new": "57"}, {"from": "48", "to": "57"}),
    (_route("Monthly payment on a loan of {loan} at {interest} interest over {months} months", {"loan": "$18,500", "interest": "6.4%", "months": "48"}),
     "Monthly payment for $9,200 used van loan for 36 months at 8.35% annual interest", {"sum": "9,200", "months": "36", "rate": "8.35"}, {"loan": "9,200", "interest": "8.35", "months": "36"}),
    (_route("A voltage of {voltage} volts drives a current of {current} amps. What is the resistance?", {"voltage": "24", "current": "3"}), "9 volts 2 amps, ohms?",
     {"volts": "9", "amps": "2"}, {"voltage": "9", "current": "2"}),
    (_route("Calories burned for {rate} calories per hour, {weight} pounds, {minutes} minutes", {"rate": "720", "weight": "150", "minutes": "35"}),
     "610 cal/hr for 132 pounds and 50 minutes", {"weight": "132", "minutes": "50", "cal_hr": "610"}, {"rate": "610", "weight": "132", "minutes": "50"}),
    (_route("A {loan} loan at {interest} interest over {years} years", {"loan": "$9,000", "interest": "5%", "years": "3"}), "a 20-year loan of $150,000 at 4.75%",
     {"years": "20", "loan": "150,000", "rate": "4.75"}, {"loan": "150,000", "interest": "4.75", "years": "20"}),
    (_route("Redundancy pay on {date}, age {age}, \u00a3{weekly} weekly before tax", {"date": "14 March 2024", "age": "47", "weekly": "540"}),
     "Redundancy pay for 3 June 2025, age 34, gross weekly wage \u00a3600", {"date": "3 June 2025", "age": "34", "wage": "600"}, {"date": "3 June 2025", "age": "34", "weekly": "600"}),
    (_route("Monthly payment for ${loan} loan at {interest}% interest over {years} years", {"loan": "90,000", "interest": "5", "years": "10"}),
     "Amortize a 20-year loan of $150,000 with a 4.75% annual interest rate", {"term": "20", "loan": "150,000", "rate": "4.75"},
     {"loan": "150,000", "interest": "4.75", "years": "20"}),
    (_route("Repay ${loan} over {years} years", {"loan": "9,000", "years": "3"}), "a 20-year loan of $150,000", {"term": "20", "sum": "150,000"}, {"loan": "150,000", "years": "20"}),
])
def test_a_value_goes_where_its_unit_or_its_name_says(route, task, given, want):
    assert loosely(route, given, task)[0] == want


@pytest.mark.parametrize("route, task, given", [
    (_route("Area of a circle with a radius of {radius} m", {"radius": "7"}), "Area of a circle with diameter 18 m", {"diameter": "18"}),
    (_route("Area of a circle with a radius of {radius} m", {"radius": "7"}), "Area of a circle with diameter 18 m", {"size": "18"}),
    (_route("Area of a circle of {radius} m", {"radius": "7"}), "Area of a circle with diameter 18 m", {"diameter": "18"}),
    (_route("Area of a circle of {r} m", {"r": "7"}), "Area of a circle with diameter 18 m", {"size": "18"}),
    (_route("A {loan} loan at {interest} interest", {"loan": "$9,000", "interest": "5%"}), "A $9,200 loan with a sales tax of 6%", {"loan": "9,200", "rate": "6"}),
    (_route("Find monthly payment on a loan of {loan} at {interest} over {months} months", {"loan": "$9,000", "interest": "5%", "months": "12"}),
     "Which loan amount has a $425 monthly payment at 7.2% over 54 months?", {"payment": "425", "interest": "7.2", "months": "54"}),
    (_route("A {loan} loan at {interest} interest", {"loan": "$9,000", "interest": "5%"}), "A $9,200 loan without interest and a sales tax of 6%", {"loan": "9,200", "rate": "6"}),
    (_route("Compare {a}% with {b}%", {"a": "5", "b": "6"}), "Compare 7% with 8%", {"first": "7", "second": "8"}),
    (_route("Pay off ${loan} at {interest}%", {"loan": "9,000", "interest": "5"}), "Pay off $9,200 with $300 a month at 8%", {"debt": "9,200", "monthly": "300", "rate": "8"}),
    (_route("Row {weight} pounds, {minutes} minutes", {"weight": "150", "minutes": "35"}), "Row 82 kilos, 40 minutes", {"mass": "82", "minutes": "40"}),
])
def test_a_value_goes_nowhere_when_that_is_not_clear(route, task, given):
    assert loosely(route, given, task) is None
