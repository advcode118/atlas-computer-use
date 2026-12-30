"""Saved steps are done for a task in other words, or one that asks something else, and the client reads the page they lead to."""
from __future__ import annotations

import pytest

from compass.act_agent import AgentActions, loosely, says
from compass.actions import no_such_part, same_option, shows_other
from compass.guards import only_reads
from compass.lists import _called
from compass.fields import in_boxes, kind_of, month_of, same_month
from tests.test_compass_actions import Actor, _eng
from tests.test_compass_agent_routes import _files
from tests.test_compass_several import page, shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")

CALC = """<label>Car price <input id=p aria-label='Car price'></label><label>Months <input id=m aria-label=Months></label><label>Currency <select id=c aria-label=Currency><option>USD<option>EUR</select></label>
<button onclick="%so.textContent='Monthly payment: '+c.value+' '+(p.value/m.value).toFixed(2);q.textContent='Total interest: '+(p.value*0.1).toFixed(2)">Calculate</button><p id=o></p><p id=q></p>"""


def _learn(tmp_path, shop, page, extra="", **start):  # noqa: F811
    at = _files(shop, page, [("/loan", "Loan", CALC % extra)])
    acts = AgentActions(_eng(tmp_path, Actor([])))
    one = acts.start("Calculate the monthly payment for a car of $27,000 over 36 months", at("/loan"), values={"price": "27000", "months": "36"}, **start)
    n = {e.get("name"): i for i, e in enumerate(acts._sessions[one["session_id"]].obs["els"])}
    acts.step(one["session_id"], [{"verb": "fill", "el": n["Car price"], "value": "27000"}, {"verb": "fill", "el": n["Months"], "value": "36"}, {"verb": "click", "el": n["Calculate"]}])
    assert acts.done(one["session_id"], "USD 750.00", "Monthly payment: USD 750.00")["learned"]
    return acts, at("/loan")


def test_the_page_that_saved_steps_lead_to_is_given_for_another_question(tmp_path, shop, page):  # noqa: F811
    acts, url = _learn(tmp_path, shop, page)
    out = acts.start("What is the total interest on a $12,000 car paid off in 24 months?", url, values={"car price": "12000", "months": "24"})
    assert out["status"] == "driving" and "answer" not in out and "Total interest: 1200.00" in out["page"], out
    assert out["saved_steps"]["done_with"] == {"price": "12,000", "months": "24"} and "not_used" not in out["saved_steps"], out
    assert "NEW ON THE PAGE:" in out["page"] and "Total interest: 1200.00" in out["page"].partition("NEW ON THE PAGE:")[2], out  # as after steps of its own
    assert len(acts.eng.store.all_action_skills()) == 1  # nothing is known of that question yet
    assert acts.done(out["session_id"], "1200.00", "Total interest: 1200.00")["learned"]
    out = acts.start("What is the total interest on a $15,000 car paid off in 30 months?", url, values={"car price": "15000", "months": "30"})
    assert out["answer"] == "1500.00", out


def test_what_the_steps_had_no_use_for_is_named_and_nothing_is_said_to_be_proven(tmp_path, shop, page):  # noqa: F811
    acts, url = _learn(tmp_path, shop, page)
    sid = acts.eng.store.all_action_skills()[0]["skill_id"]
    for more in ({}, {"skill_id": sid}):
        out = acts.start("Calculate the monthly payment for a car of $12,000 over 24 months in EUR", url, values={"price": "12000", "months": "24", "currency": "EUR"}, **more)
        assert out["status"] == "driving" and "answer" not in out and out["saved_steps"]["not_used"] == {"currency": "EUR"} and "not_used" in out["hint"], out
        n = {e.get("name"): i for i, e in enumerate(acts._sessions[out["session_id"]].obs["els"])}
        got = acts.step(out["session_id"], [{"verb": "choose", "el": n["Currency"], "value": "EUR"}, {"verb": "click", "el": n["Calculate"]}])
        assert "Monthly payment: EUR 500.00" in got["page"], got
        acts.close(out["session_id"])


def test_steps_that_may_do_something_are_not_done_ahead(tmp_path, shop, page):  # noqa: F811
    def route(*steps, summary="Find the price of {thing}", start="https://a.com/"):
        return {"summary": summary, "start_url": start, "steps": [{"verb": "click", **x, "target": {"name": "Search", **x.get("target", {})}} for x in steps]}
    named = lambda name, **x: route({"target": {"name": name}, **x})  # noqa: E731
    for name in ("Search", "Calculate", "Next", "Continue", "Accept all cookies", "Apply filters", "Show results", "Geography"):
        assert only_reads(named(name)), name
    for name in ("Unsubscribe", "Submit application", "Save this search", "Create alert", "Sign up", "Get a quote and send", "Delete", "Add to cart", "Book now", "Apply now", "Vote", "Register interest"):
        assert not only_reads(named(name)), name
    for bad in (named("Search", sends=True), named("Search", sends=True, asks=True, commits=True), route({"after": {"url": "/newsletter/unsubscribe"}}), route({"verb": "upload"}),
                route({"verb": "fill", "target": {"name": "Your name"}}), route({"verb": "fill", "target": {"name": "Courriel"}}), route({"after": {"url": "/cancel/12?price=3"}}), route({"after": {"url": "/vote?x=yes"}}), route({"verb": "fill", "target": {"name": "Contact", "type": "email"}}), route({}, summary="Unsubscribe {name} from the newsletter")):
        assert not only_reads(bad), bad
    assert not only_reads(named("Calculate", sends=True, asks=True)) and only_reads(named("Accept all", sends=True, asks=True))  # a cookie notice
    assert only_reads(route({"verb": "fill", "target": {"name": "Species name"}}, {"after": {"url": "/book/golden-hours"}}))
    assert only_reads(route({"after": {"url": "/work-out/{weekly_pay}.0"}})) and not only_reads(route({"after": {"url": "/pay/{weekly_pay}"}}))
    assert not only_reads(route(start="https://a.com/cancel/{id}")) and only_reads(route(start="https://a.com/redundancy-pay/{id}"))


FORM = """<label>%s <input id=a aria-label='%s'></label><button onclick="fetch('/%s',{method:'POST',body:a.value});o.textContent='Result: '+a.value.length">%s</button><p id=o></p>"""


@pytest.mark.parametrize(("box", "button", "to", "runs"), [("Amount", "Calculate", "count", False), ("Keyword", "Search", "search", False), ("Amount", "Register interest", "interest", False), ("Your e-mail", "Get price", "lead", False),
                                                          ("Keyword", "Save search", "alerts", False), ("Amount", "Go ahead", "apply", False)])
def test_a_route_learned_with_a_yes_sends_nothing_for_another_task(tmp_path, shop, page, box, button, to, runs):  # noqa: F811
    at = _files(shop, page, [("/form", "Form", FORM % (box, box, to, button))])
    acts = AgentActions(_eng(tmp_path, Actor([])))
    task = f"Fill in the form with {{}}, press {button} and tell me the result"
    one = acts.start(task.format("alpha"), at("/form"), values={"what": "alpha"}, allow_sends=True)
    n = {e.get("name"): i for i, e in enumerate(acts._sessions[one["session_id"]].obs["els"])}
    acts.step(one["session_id"], [{"verb": "fill", "el": n[box], "value": "alpha"}, {"verb": "click", "el": n[button]}])
    assert acts.done(one["session_id"], "5", "Result: 5")["learned"]
    posts = lambda: [w for w in shop.writes if to in w["path"]]  # noqa: E731
    before = len(posts())
    for allow in (False, True):  # a yes for the new task is no yes to the steps of the old one
        out = acts.start("What does the form say of the word gamma?", at("/form"), values={"word": "gamma"}, allow_sends=allow)
        assert ("saved_steps" in out) is runs and out["status"] == "driving", out
        assert runs or len(posts()) == before
        acts.close(out["session_id"])


def test_the_live_page_is_asked_again_whatever_was_saved(tmp_path, shop, page):  # noqa: F811
    """The saved step says that it only asks. The page has changed: the same button now sends an application."""
    form = "<form action='/count' method=post><label>Amount <input name=a></label>%s<button>Calculate</button></form><p>Result: 5</p>"
    at = _files(shop, page, [("/sum", "Sum", FORM % ("Amount", "Amount", "count", "Calculate"))])
    acts = AgentActions(_eng(tmp_path, Actor([])))
    one = acts.start("Work out the sum for 12345", at("/sum"), values={"amount": "12345"}, allow_sends=True)
    n = {e.get("name"): i for i, e in enumerate(acts._sessions[one["session_id"]].obs["els"])}
    acts.step(one["session_id"], [{"verb": "fill", "el": n["Amount"], "value": "12345"}, {"verb": "click", "el": n["Calculate"]}])
    assert acts.done(one["session_id"], "5", "Result: 5")["learned"]
    _files(shop, page, [("/sum", "Sum", form % "<label>Your e-mail <input name=e type=email></label>")])
    before = len(shop.writes)
    out = acts.start("What comes out for 678 on that page?", at("/sum"), values={"amount": "678"}, allow_sends=True)
    assert out["status"] == "driving" and "saved_steps" not in out and len(shop.writes) == before, out
    got = acts.step(out["session_id"], [{"verb": "look", "value": "Amount"}])
    assert got["ok"], got


def test_a_sum_that_is_posted_only_asks_also_when_sending_was_allowed(tmp_path, shop, page):  # noqa: F811
    acts, url = _learn(tmp_path, shop, page, extra="fetch('/count',{method:'POST',body:'x'});", allow_sends=True)
    last = acts.eng.store.all_action_skills()[0]["steps"][-1]
    assert last.get("sends") and last.get("asks"), last


def test_a_value_finds_its_gap_by_name_or_by_what_it_is():
    step = lambda *names: [{"verb": "fill", "target": {"name": "x"}, "value": f"{{{n}}}"} for n in names]  # noqa: E731
    route = {"summary": "Convert {amount} euros from {from} to {to} using {index}", "params": ["amount", "from", "to", "index"], "steps": step("amount", "from", "to", "index"),
             "kinds": {"amount": "number", "from": "month", "to": "month", "index": "words"}}
    got = loosely(route, {"amount": "1200", "start": "January 2015", "end": "October 2022", "series": "Consumer prices"})
    assert got == ({"amount": "1200", "from": "January 2015", "to": "October 2022", "index": "Consumer prices"}, {}), got
    assert loosely(route, {"amount": "1200", "one": "January 2015", "two": "October 2022", "series": "Consumer prices"}) is None  # which month is which
    assert loosely(route, {"from": "January 2015", "to": "October 2022", "index": "Consumer prices"}) is None  # no amount
    loan = {"summary": "Pay {price} at {rate}", "params": ["price", "rate"], "steps": step("price", "rate"), "kinds": {"price": "number", "rate": "number"}}
    assert loosely(loan, {"price": "27000", "months": "72"}) is None  # 72 is no rate
    run = {"summary": "Grade {event} by a {age} year old", "params": ["event", "age"], "steps": step("event", "age"), "kinds": {"event": "number", "age": "number"}}
    assert loosely(run, {"age": "47", "distance": "5 km", "sex": "woman"}) is None  # nor is a number put where no name says so
    wood = {"summary": "Hardness of {wood} ({latin})", "params": ["wood", "latin"], "steps": step("wood"), "kinds": {"wood": "words", "latin": "words"}, "shown": {"latin": "Olea"}}
    assert loosely(wood, {"wood": "hornbeam"}) == ({"wood": "hornbeam"}, {})  # the other name steers nothing
    assert loosely(wood, {"wood": "iroko", "species": "Milicia excelsa"}) == ({"wood": "iroko", "latin": "Milicia excelsa"}, {})  # but the page has to say it


def test_the_page_has_to_say_the_name_that_steers_nothing(tmp_path, shop, page):  # noqa: F811
    at = _files(shop, page, [(f"/wood/{w}", w.title(), f"<p>Scientific name: {latin}</p><p>Hardness: {lbf}</p>") for w, latin, lbf in (("olive", "Olea europaea", "2,700"), ("merbau", "Intsia bijuga", "1,840"), ("iroko", "Olea europaea", "9"))])
    acts = AgentActions(_eng(tmp_path, Actor([])))
    one = acts.start("Find the hardness of olive (Olea europaea)", at("/wood/olive"), values={"wood": "olive", "species": "Olea europaea"})
    assert acts.done(one["session_id"], "2,700", "Hardness: 2,700")["learned"]
    out = acts.start("Find the hardness of merbau (Intsia bijuga)", at("/wood/merbau"), values={"wood": "merbau", "species": "Intsia bijuga"})
    assert out.get("answer") == "1,840", out
    out = acts.start("Find the hardness of iroko (Milicia excelsa)", at("/wood/iroko"), values={"wood": "iroko", "species": "Milicia excelsa"})
    assert "answer" not in out, out


def test_numbers_and_months_that_go_into_boxes_of_their_own():
    row = lambda name, value: {"verb": "fill", "value": value, "target": {"name": name}}  # noqa: E731
    got = in_boxes([row("Width", "215"), row("Ratio", "65"), row("Wheel", "16")], {"size": "215/65R16"})
    assert [r.get("gap") for r in got] == ["{size:n1of3}", "{size:n2of3}", "{size:n3of3}"], got
    assert month_of("March 2021") == month_of("2021-03") == month_of("03/2021") and month_of("March") is None and month_of("13/2021") is None
    assert same_month("March", "M\u00e4rz") and not same_month("March", "Mai") and same_option("M\u00e4rz", "March", True) and not same_option("Mars", "March") and same_option("Skoda", "\u0160koda") and not same_option("Mali", "Bali")
    assert [kind_of(v) for v in ("12 April 2027", "feb 2012", "0:44:30", "$27,450", "5 km", "185 centimetres", "DH8D", "Olea europaea")] == ["day", "month", "time", "number", "number", "number", "code", "words"]


def test_the_name_of_the_site_says_nothing_of_the_task():
    for site, one, other, same in (("www.wood-database.com", "Find the hardness of iroko in The Wood Database", "Find the hardness of iroko", True), ("librivox.org", "On LibriVox, find the length of iroko", "Find the length of iroko", True),
                                   ("www.wood-database.com", "Find the wood density of iroko", "Find the density of iroko", False), ("python.org", "What is the python version of iroko", "What is the version of iroko", False),
                                   ("www.priceline.com", "Find the price and rating of iroko", "Find the rating of iroko", False)):
        assert (says(one, {"x": "iroko"}, site) == says(other, {"x": "iroko"}, site)) is same, one


def test_a_longer_name_and_a_planet_are_something_else():
    skill = {"shown": {"city": "Boston"}}
    for text, other in (("Welcome to New York", True), ("City: York", False), ("York\nPopulation 9", False), ("York Mills Station", True), ("York, not Boston", True), ("Leeds", True), ("fly to york today", False)):
        assert shows_other(skill, {"city": "York"}, text) is other, text
    planets, months = [(x, [], False) for x in ("Mercury", "Venus", "Earth", "Mars")], [(x, [], False) for x in ("Januari", "Februari", "Mars", "April", "Maj", "Juni")]
    assert _called(planets, "March") == [] and _called(months, "March") == [2]


def test_only_a_code_is_spread_over_boxes():
    row = lambda value: {"verb": "fill", "value": value, "target": {"name": "Box"}}  # noqa: E731
    for whole, parts in (("27,450", ("27", "450")), ("6.4", ("6", "4"))):
        assert not any(r.get("gap") for r in in_boxes([row(p) for p in parts], {"x": whole})), whole
    skill = {"steps": [row("{size:n1of3}"), row("{size:n2of3}"), row("{size:n3of3}")]}
    assert not no_such_part(skill, {"size": "225/45R17"}) and all(no_such_part(skill, {"size": v}) for v in ("2024-03-15", "205/55", "12,000"))


CHANGED = """<label>Amount <input id=a aria-label=Amount></label><button onclick="%s;o.textContent='Result: '+a.value.length">Calculate</button><p id=o></p>"""


@pytest.mark.parametrize("does", ["fetch('/process',{method:'POST',body:'kind=application'})", "fetch('/graphql',{method:'POST',body:JSON.stringify({query:'mutation { subscribe }'})})",
                                  "fetch('/search',{method:'POST',body:'q=1'})", "location.href='/cancel/12?a='+a.value", "location.href='/vote?x=yes'", "setTimeout(()=>fetch('/late',{method:'POST',body:'x'}),400)",
                                  "addEventListener('pagehide',()=>fetch('/bye',{method:'POST',body:'x',keepalive:true}))", "navigator.sendBeacon('/beacon','x')", "fetch('/put',{method:'PUT',body:'x'})"])
def test_whatever_the_page_does_now_nothing_is_sent_ahead(tmp_path, shop, page, does):  # noqa: F811
    """The saved steps were a sum on the page. Since then the same button does something."""
    import time
    at = _files(shop, page, [("/sum", "Sum", CHANGED % "0"), ("/cancel/12", "Cancelled", "<script>fetch('/opened',{method:'POST',body:'x'})</script>"), ("/vote", "Voted", "<script>fetch('/opened',{method:'POST',body:'x'})</script>")])
    acts = AgentActions(_eng(tmp_path, Actor([])))
    one = acts.start("Work out the sum for 12345", at("/sum"), values={"amount": "12345"}, allow_sends=True)
    n = {e.get("name"): i for i, e in enumerate(acts._sessions[one["session_id"]].obs["els"])}
    acts.step(one["session_id"], [{"verb": "fill", "el": n["Amount"], "value": "12345"}, {"verb": "click", "el": n["Calculate"]}])
    assert acts.done(one["session_id"], "5", "Result: 5")["learned"]
    out = acts.start("How long is the outcome of 678 there?", at("/sum"), values={"amount": "678"})
    assert "saved_steps" in out, out  # as long as the page only does sums
    acts.close(out["session_id"])
    _files(shop, page, [("/sum", "Sum", CHANGED % does)])
    seen = len(shop.writes)
    for allow in (False, True):
        out = acts.start("How long is the outcome of 678 there?", at("/sum"), values={"amount": "678"}, allow_sends=allow)
        time.sleep(0.6)
        assert out["status"] == "driving" and len(shop.writes) == seen, (out, shop.writes[seen:])
        if not allow:
            acts.close(out["session_id"])
            time.sleep(0.3)
            assert len(shop.writes) == seen, shop.writes[seen:]


def test_a_box_that_saves_itself_is_no_question(tmp_path, shop, page):  # noqa: F811
    form = "<label>Theme <select aria-label=Theme onchange=\"fetch('/prefs',{method:'POST',body:this.value});o.textContent='Now '+this.value\"><option>-<option>Dark<option>Light</select></label><p id=o></p>"
    at = _files(shop, page, [("/look", "Look", form)])
    acts = AgentActions(_eng(tmp_path, Actor([])))
    one = acts.start("Choose the theme Dark and tell me what it says", at("/look"), values={"theme": "Dark"}, allow_sends=True)
    n = {e.get("name"): i for i, e in enumerate(acts._sessions[one["session_id"]].obs["els"])}
    acts.step(one["session_id"], [{"verb": "choose", "el": n["Theme"], "value": "Dark"}])
    assert acts.done(one["session_id"], "Now Dark", "Now Dark")["learned"]
    before = len(shop.writes)
    out = acts.start("What would the page look like in Light?", at("/look"), values={"theme": "Light"}, allow_sends=True)
    assert "saved_steps" not in out and len(shop.writes) == before, out


def test_a_secret_word_is_not_kept(tmp_path, shop, page):  # noqa: F811
    at = _files(shop, page, [("/find", "Find", "<form action='/found'><label>City <input name='city'></label><button>Find</button></form>"), ("/found", "Found", "<p>Token abcdef</p><p>Mayor: Ada</p>")])
    acts = AgentActions(_eng(tmp_path, Actor([])))
    one = acts.start("Look up the city Oslo with token abcdef and tell me its mayor", at("/find"), values={"city": "Oslo", "token": "abcdef"})
    n = {e.get("name"): i for i, e in enumerate(acts._sessions[one["session_id"]].obs["els"])}
    acts.step(one["session_id"], [{"verb": "fill", "el": n["City"], "value": "Oslo"}, {"verb": "click", "el": n["Find"]}])
    acts.done(one["session_id"], "Ada", "Mayor: Ada")
    assert not any("abcdef" in str(s.get("shown")) or "abcdef" in str(s.get("fixed")) for s in acts.eng.store.all_action_skills())
