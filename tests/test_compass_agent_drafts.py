"""Steps of a task whose answer nobody confirmed are done ahead for one like it, and are good for nothing else; and which of the
client's values goes in which gap of a saved route."""
from __future__ import annotations

import pytest

from compass.act_agent import AgentActions, _in_digits, _spelled, as_said, fitted, loosely
from compass.actions import _own_marks
from compass.fields import kind_of
from compass.guards import only_reads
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


DIVIDER = _route("Use the divider with source voltage {source_voltage} volts, resistance 1 of {resistance_1} ohms and resistance 2 of {resistance_2} ohms to find the output voltage", {"source_voltage": "12", "resistance_1": "100", "resistance_2": "200"})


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
    (_route("z-score of raw score {raw_score}, population mean {population_mean}, standard deviation {standard_deviation}", {"raw_score": "8", "population_mean": "7", "standard_deviation": "2"}),
     "z score pls: got 47, avg 35, sd 10", {"score": "47", "average": "35", "sd": "10"}, {"raw_score": "47", "population_mean": "35", "standard_deviation": "10"}),
    (_route("Payment on a ${loan} loan at {interest} interest over {years} years", {"loan": "9,000", "interest": "5%", "years": "3"}), "borrow 31000, 5.4% apr, 6 yrs",
     {"amount": "31000", "apr": "5.4", "years": "6"}, {"loan": "31000", "interest": "5.4", "years": "6"}),
    (_route("Convert {number} degrees Celsius to {to}", {"number": "20", "to": "Kelvin"}), "What does 220 Celsius give in Fahrenheit?", {"temperature": "220", "to": "Fahrenheit"},
     {"number": "220", "to": "Fahrenheit"}),
    (_route("Resistance of {first} ohm and {second} ohm in parallel", {"first": "5", "second": "6"}), "15 and 60 ohm in parallel", {"r1": "15", "r2": "60"}, {"first": "15", "second": "60"}),
    (_route("Area of a trapezoid with bases a = {a} and b = {b} and height h = {h}", {"a": "5", "b": "6", "h": "2"}), "trapezoid 12 and 6, height 4", {"base1": "12", "base2": "6", "height": "4"},
     {"a": "12", "b": "6", "h": "4"}),
    (_route("Repay ${loan} over {years} years", {"loan": "9,000", "years": "3"}), "a 20-year loan of $150,000", {"term": "20", "sum": "150,000"}, {"loan": "150,000", "years": "20"}),
    (DIVIDER, "Voltage across the second resistor with 9 volts input, first resistor 50 ohms and second resistor 25 ohms", {"input": "9", "first": "50", "second": "25"},
     {"source_voltage": "9", "resistance_1": "50", "resistance_2": "25"}),
    (_route("A voltage of {voltage} volts drives a current of {current} amperes. Watts?", {"voltage": "24", "current": "3"}), "My heater draws 5 amps from a 48 volt battery. How many watts?",
     {"amps": "5", "volts": "48"}, {"voltage": "48", "current": "5"}),
    (_route("Tip on ${bill} at {tip}% for {people} people", {"bill": "64.50", "tip": "20", "people": "2"}), "Total tip for 5 people on $231.80 at 18 percent", {"people": "5", "bill": "231.80", "percent": "18"},
     {"bill": "231.80", "tip": "18", "people": "5"}),
    (_route("What is {percentage}% of {number}?", {"percentage": "15", "number": "240"}), "How many people is 24 percent of 850 voters?", {"percent": "24", "voters": "850"}, {"percentage": "24", "number": "850"}),
    (_route("Wind chill at {temperature} degrees {temperature_unit} and {speed} {speed_unit}", {"temperature": "20", "temperature_unit": "Fahrenheit", "speed": "10", "speed_unit": "mph"}),
     "Wind chill for 38 degrees Fahrenheit and 20 miles per hour", {"temperature": "38", "speed": "20"},
     {"temperature": "38", "temperature_unit": "Fahrenheit", "speed": "20", "speed_unit": "miles per hour"}),
    (_route("How many {to} are {amount} metres?", {"amount": "25", "to": "feet"}), "38 m in ft", {"amount": "38", "from": "m", "to": "ft"}, {"amount": "38", "to": "ft"}),
    (_route("Wind chill at {temperature} degrees Fahrenheit and {speed} mph", {"temperature": "20", "speed": "10"}), "Wind chill for 38 degrees Fahrenheit and 20 miles per hour",
     {"temperature": "38", "speed": "20"}, {"temperature": "38", "speed": "20"}),
    (_route("Which day of the week was {date}?", {"date": "14 July 1789"}), "weekday of 9 nov 1989?", {"day": "9", "month": "nov", "year": "1989"}, {"date": "9 nov 1989"}),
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
    (_route("Compare {a}% with {b}%", {"a": "5", "b": "6"}), "Compare 8% with 7%", {"first": "7", "second": "8"}),
    (_route("Resistance of {first} and {second} ohm in parallel", {"first": "5", "second": "6"}), "12, 24 and 8 ohm in parallel", {"r1": "12", "r2": "24", "r3": "8"}),
    (_route("Area of a circle with a radius of {radius} m", {"radius": "7"}), "A circle is 18 m across. Its area?", {"diameter": "18"}),
    (_route("z-score of {raw_score}, mean {mean}, standard deviation {standard_deviation}", {"raw_score": "8", "mean": "7", "standard_deviation": "2"}),
     "z-score of 90 with mean 72 and variance 144", {"raw_score": "90", "mean": "72", "variance": "144"}),
    (_route("z-score of {raw_score}, mean {mean}, standard deviation {standard_deviation}", {"raw_score": "8", "mean": "7", "standard_deviation": "2"}),
     "z-score of 90 with mean 72, var. 144", {"raw_score": "90", "mean": "72", "variance": "144"}),
    (_route("Pay off ${loan} at {interest}%", {"loan": "9,000", "interest": "5"}), "Pay off $9,200 with $300 a month at 8%", {"debt": "9,200", "monthly": "300", "rate": "8"}),
    (_route("Row {weight} pounds, {minutes} minutes", {"weight": "150", "minutes": "35"}), "Row 82 kilos, 40 minutes", {"mass": "82", "minutes": "40"}),
    (DIVIDER, "Divider with source voltage 15 volts, resistance 1 of 200 ohms and output voltage 5 volts, find resistance 2", {"source voltage": "15", "resistance 1": "200", "output voltage": "5"}),
    (_route("How many {to} are {amount} metres?", {"amount": "25", "to": "feet"}), "How many metres are 90 feet?", {"amount": "90", "to": "metres"}),
    ({**_route("Wind chill at {temperature} degrees {unit}", {"temperature": "20", "unit": "Fahrenheit"}), "counted": {"unit": "Fahrenheit"}}, "Wind chill at 5 degrees Celsius", {"temperature": "5", "unit": "Celsius"}),
])
def test_a_value_goes_nowhere_when_that_is_not_clear(route, task, given):
    assert loosely(route, given, task) is None


@pytest.mark.parametrize("a, b, same", [("square metres", "m2", True), ("m\u00b2", "square meters", True), ("metres per second", "m/s", True), ("m", "metres", True), ("feet", "metres", False), ("square feet", "feet", False)])
def test_a_unit_is_the_same_however_it_is_spelled(a, b, same):
    assert (_spelled(a) == _spelled(b)) is same


def test_a_number_in_words_is_read_as_the_client_gave_it():
    assert _in_digits("borrow $9,800 over three years", {"years": "3"}) == "borrow $9,800 over 3 years"
    assert _in_digits("three rooms for three years", {"years": "3"}) == "three rooms for three years"  # which one?
    assert _in_digits("3 rooms, three years", {"years": "3"}) == "3 rooms, three years"


@pytest.mark.parametrize("shown, typed, same", [("7,500.00", "7500", True), ("$7,500", "7500", True), ("7,500.50", "7500", False), ("75.00", "7500", False), ("7.50", "7.5", True), ("5.4%", "5.4", True)])
def test_a_box_may_write_the_number_its_own_way(shown, typed, same):
    assert _own_marks(shown, typed) is same


def test_a_step_that_only_posted_to_another_site_may_be_done_ahead(tmp_path, shop, page):  # noqa: F811
    """An advert or a counter: nothing of it is sent while steps are done ahead. What went to the site itself keeps it from that."""
    other = shop.url.replace("127.0.0.1", "localhost")
    for to, ok in ((other, True), ("", False)):
        page("/sum", f"<h1>Sum</h1><label>Amount <input id=a aria-label=Amount oninput=\"fetch('{to}/ad',{{method:'POST',body:'x',mode:'no-cors'}}).catch(()=>0)\"></label>"
             "<button onclick=\"o.textContent='Result: '+a.value*2\">Calculate</button><p id=o></p>")
        acts = AgentActions(_eng(tmp_path / str(ok), Actor([])))
        one = acts.start("Double the amount 12345 (localhost has the adverts)", f"{shop.url}/sum", values={"amount": "12345"}, allow_sends=True)
        n = {e.get("name"): i for i, e in enumerate(acts._sessions[one["session_id"]].obs["els"])}
        acts.step(one["session_id"], [{"verb": "fill", "el": n["Amount"], "value": "12345"}, {"verb": "click", "el": n["Calculate"]}])
        assert acts.done(one["session_id"], "24690", "Result: 24690")["learned"]
        route = acts.eng.store.all_action_skills()[0]
        assert any(s.get("sends") for s in route["steps"]) and only_reads(route) is ok, route["steps"]
        seen = len(shop.writes)
        out = acts.start("How much would 678 be, two times? (localhost has the adverts)", f"{shop.url}/sum", values={"amount": "678"}, allow_sends=True)
        assert len(shop.writes) == seen and ("saved_steps" in out) is ok, out


@pytest.mark.parametrize("gaps, given, summary, task, fits", [
    (["source_voltage", "r1", "r2"], {"source voltage": "15", "r1": "200", "output voltage": "5"}, "Source voltage {source_voltage}, r1 {r1} and r2 {r2} to find the output voltage", "Source voltage 15, r1 200, output voltage 5: find r2", False),
    (["radius"], {"diameter": "18"}, "Area of a circle with radius {radius}", "Area of a circle with diameter 18", False),
    (["frequency"], {"wavelength": "18"}, "Energy of light of frequency {frequency}", "Energy of light of wavelength 18", False),
    (["place"], {"city": "Oslo"}, "Weather in the city of {place}", "Weather in the city of Oslo", True),
    (["number"], {"year": "1849"}, "{number} in Roman numerals", "1849 in Roman numerals", True),
])
def test_the_last_value_does_not_go_in_the_last_gap_when_it_is_called_another_thing(gaps, given, summary, task, fits):
    assert (fitted(gaps, given, summary, task) is not None) is fits


def test_a_number_beside_another_one_is_read_for_itself():
    assert as_said("2", "slope between (2,1) and (8,19)") == "2" and as_said("19", "slope between (2,1) and (8,19)") == "19"
    assert as_said("150", "r1 150 ohm, r2 450 ohm") == "150" and as_said("100", "resistance 1 100 ohms") == "100"
    assert not as_said("450", "a trip of 27 450 km") and as_said("1100", "costs 1 100 euros") == "1 100"


SLOPE = ("<h1>Line</h1><form onsubmit=\"event.preventDefault();document.getElementById('out').textContent='The slope of the line is '+(this.b.value/this.a.value)\">"
         "<label>Run <input name=a></label><label>Rise <input name=b></label><button>Calculate</button></form><p id=out></p>")


def test_a_task_with_a_word_of_its_own_gets_the_page_and_no_answer(tmp_path, shop, page):  # noqa: F811
    page("/slope", SLOPE)
    acts, url = AgentActions(_eng(tmp_path, Actor([]))), f"{shop.url}/slope"
    out = acts.start("Use the slope calculator with run 4 and rise 12", url, values={"run": "4", "rise": "12"})
    n = lambda name: next(i for i, e in enumerate(acts._sessions[out["session_id"]].obs["els"]) if e.get("name", "") == name)  # noqa: E731
    acts.step(out["session_id"], [{"verb": "fill", "el": n("Run"), "value": "4"}, {"verb": "fill", "el": n("Rise"), "value": "12"}, {"verb": "click", "el": n("Calculate")}])
    assert acts.done(out["session_id"], "3", "The slope of the line is 3")["learned"]
    got = acts.start("Use the slope calculator to find the intercept with run 5 and rise 30", url, values={"run": "5", "rise": "30"})
    assert got["status"] == "driving" and "answer" not in got and "is 6" in got["page"] and "its_answer" not in got["saved_steps"], got
    same = acts.start("slope with run 5 and rise 40", url, values={"run": "5", "rise": "40"})
    assert same["status"] in ("verified", "likely") and same["answer"] == "8", same


def test_the_parts_of_a_date_are_no_words_of_the_route(tmp_path, shop, page):  # noqa: F811
    page("/day", "<h1>Days</h1><form onsubmit=\"event.preventDefault();document.getElementById('out').textContent='Weekday: '+new Date(this.y.value+'-'+this.m.value+'-'+this.d.value).toLocaleDateString('en',{weekday:'long'})\">"
         "<label>Day <input name=d></label><label>Month <select name=m><option value=7>July<option value=10>October<option value=11>November</select></label>"
         "<label>Year <input name=y></label><button>Convert</button></form><p id=out></p>")
    acts, url = AgentActions(_eng(tmp_path, Actor([]))), f"{shop.url}/day"
    out = acts.start("Which day of the week was 14 July 1989?", url, values={"day": "14", "month": "July", "year": "1989"})
    n = lambda name: next(i for i, e in enumerate(acts._sessions[out["session_id"]].obs["els"]) if e.get("name", "") == name)  # noqa: E731
    acts.step(out["session_id"], [{"verb": "fill", "el": n("Day"), "value": "14"}, {"verb": "choose", "el": n("Month"), "value": "July"}, {"verb": "fill", "el": n("Year"), "value": "1989"}, {"verb": "click", "el": n("Convert")}])
    assert acts.done(out["session_id"], "Friday", "Weekday: Friday")["learned"]
    assert not acts.eng.store.all_action_skills()[0].get("fixed")
    got = acts.start("weekday of 9 November 1989?", url, values={"day": "9", "month": "November", "year": "1989"})
    assert "Thursday" in str(got.get("answer") or got.get("page")) and (got.get("answer") or got.get("saved_steps")), got


def test_miles_per_hour_are_no_miles():
    from compass.fields import _counts
    assert _counts("20", "38 degrees and 20 miles per hour")[1] == "mph" == _counts("20", "at 20 mph")[1] and _counts("20", "20 miles in an hour")[1] == "mi"
