"""A saved route is followed for another thing only when the page, its heading or its address says it is that one's."""
from __future__ import annotations

from pathlib import Path

import json
import re

import pytest

from compass import told
from compass.act_agent import AgentActions, as_said, named_values, says, typed_values
from compass.actions import _mask, _scrub, fill_in, mirrored, names_page, part_of, templatize
from compass.spend import SpendLedger
from compass.verify import check_safe_request
from tests.test_compass_actions import Actor, _eng
from tests.test_compass_several import page, shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")


def test_a_value_is_known_as_the_task_writes_it():
    assert as_said("27450", "a loan on $27,450 over 36 months") == "27,450" and as_said("36", "a loan on $27,450 over 36 months") == "36"
    assert as_said("745", "a loan on $27,450") == "" and as_said("Ann", "Find Annabel") == "Ann"  # a word may be cut from a longer one, a number not
    row = lambda name, value, kind="text": {"verb": "fill", "value": value, "target": {"name": name, "type": kind}}  # noqa: E731
    got = typed_values("Pay on 27,450 with 6 percent, secret hunter22", [row("Car price", "27450"), row("Rate", "6"), row("Password", "hunter22", "password"), row("Zip", "12345")])
    assert got == [{"name": "car_price", "value": "27,450"}, {"name": "rate", "value": "6"}], got


def _files(shop, page, rows):  # noqa: F811
    for path, title, body in rows:
        page(path, f"<title>{title}</title><h1>{title}</h1>{body}")
    return lambda p: f"{shop.url}{p}"


def test_a_route_that_knows_nothing_of_a_number_is_not_followed(tmp_path, shop, page):  # noqa: F811
    at = _files(shop, page, [("/loan", "Loan", "<p>Monthly payment: $426.13</p>")])
    acts = AgentActions(_eng(tmp_path, Actor([])))
    one = acts.start("Tell me the monthly payment on the loan page", at("/loan"))
    assert acts.done(one["session_id"], "$426.13", "Monthly payment: $426.13")["ok"]
    sid = acts.eng.store.all_action_skills()[0]["skill_id"]
    for more in ({"skill_id": sid}, {}):
        out = acts.start("Tell me the monthly payment on the loan page for 72 months", at("/loan"), values={"months": "72"}, **more)
        assert "answer" not in out, out
        acts.close(out.get("session_id") or "")


def test_a_page_that_is_only_read_is_read_for_another_thing(tmp_path, shop, page):  # noqa: F811
    row = lambda n, a, b, c: f"<table><tr><th>Nutrient</th><th>Amount</th><th>Kind</th><th>Points</th></tr><tr><td>Iron, Fe</td><td>{a} mg</td><td>Counted</td><td>4</td></tr><tr><td>Copper, Cu</td><td>{b} mg</td><td>{c}</td><td>{n}</td></tr></table>"  # noqa: E731
    at = _files(shop, page, [("/food/172420/list", "Lentils, raw", row(28, 6.5, 0.754, "Analytical")), ("/food/168874/list", "Quinoa, uncooked", row(3, 4.6, 0.59, "Assumed")),
                             ("/food/99/list", "Rice", "<p>Copper is a metal.</p>")])
    acts = AgentActions(_eng(tmp_path, Actor([])))
    one = acts.start("Find the copper in 100 g of Lentils, raw", at("/food/172420/list"), values={"food": "Lentils, raw"}, look="Copper")
    assert acts.done(one["session_id"], "0.754 mg", "Copper, Cu 0.754 mg Analytical 28")["learned"]
    two = acts.start("Find the copper in 100 g of Quinoa, uncooked", at("/food/168874/list"), values={"food": "Quinoa, uncooked"})
    assert two["status"] == "verified" and two["answer"] == "0.59 mg", two
    for food, path in (("Rice", "/food/99/list"), ("Barley", "/food/168874/list")):  # no such row; a page about something else
        out = acts.start(f"Find the copper in 100 g of {food}", at(path), values={"food": food})
        assert "answer" not in out, out
        acts.close(out["session_id"])


def test_what_steers_nothing_has_to_be_in_the_heading_or_the_address(tmp_path, shop, page):  # noqa: F811
    book = lambda t: f"<p>Running time</p><p>{t}</p><p>Sizes: Small, Large</p>"  # noqa: E731
    at = _files(shop, page, [("/the-wrong-box-by-lloyd-osbourne/", "The Wrong Box", book("6:20:02")), ("/golden-hours-by-ernest-bramah/", "Golden Hours", book("9:35:46")),
                             ("/golden-hours-by-someone-else/", "Golden Hours", book("1:11:11"))])
    acts = AgentActions(_eng(tmp_path, Actor([])))
    ask = lambda t, a: dict(task=f"Find the running time of {t} by {a}", values={"title": t, "author": a})  # noqa: E731
    one = acts.start(start_url=at("/the-wrong-box-by-lloyd-osbourne/"), **ask("The Wrong Box", "Lloyd Osbourne"))
    assert acts.done(one["session_id"], "6:20:02", "6:20:02")["learned"]
    two = acts.start(start_url=at("/golden-hours-by-ernest-bramah/"), **ask("Golden Hours", "Ernest Bramah"))
    assert two["status"] == "verified" and two["answer"] == "9:35:46", two
    out = acts.start(start_url=at("/golden-hours-by-someone-else/"), **ask("Golden Hours", "Ernest Bramah"))
    assert "answer" not in out, out  # another one's book of that name


def test_a_route_that_may_fit_is_offered_beside_the_open_page(tmp_path, shop, page):  # noqa: F811
    form = "<form action='/found'><label>City <input name='city'></label><button>Find</button></form>"
    at = _files(shop, page, [("/find", "Find", form), ("/found", "Found", "<p>Mayor: Ada</p><p>Area: 12 km</p>")])
    acts = AgentActions(_eng(tmp_path, Actor([])))
    one = acts.start("Look up the city Oslo and tell me its mayor", at("/find"), values={"city": "Oslo"})
    n = lambda out, name: next(i for i, e in enumerate(acts._sessions[out["session_id"]].obs["els"]) if name in e.get("name", ""))  # noqa: E731
    acts.step(one["session_id"], [{"verb": "fill", "el": n(one, "City"), "value": "Oslo"}, {"verb": "click", "el": n(one, "Find")}])
    assert acts.done(one["session_id"], "Ada", "Mayor: Ada")["learned"]
    out = acts.start("Look up the city Bergen in Norway and tell me its mayor and its area", at("/find"), values={"place": "Bergen", "land": "Norway"})  # which of the two is the city is not for us to say
    assert out["status"] == "driving" and out["saved_routes"][0]["params"] == ["city"] and "City" in out["page"], out
    assert {"skill_id", "task", "params"} <= set(out["saved_routes"][0]), out
    acts.start("Look up the city Bergen in Norway and tell me its mayor and its area", at("/find"), values={"city": "Bergen"}, skill_id=out["saved_routes"][0]["skill_id"])
    assert out["session_id"] not in acts._sessions  # the page that was opened beside the offer is closed again


def test_the_page_after_a_result_is_short():
    els = [{"i": i, "role": "link", "name": f"Menu item number {i}"} for i in range(60)] + [
        {"i": 60, "role": "combobox", "name": "Term", "value": "36", "options": [f"{x} months" for x in range(12, 90, 6)]}, {"i": 61, "role": "button", "name": "Calculate"}]
    text = "\n".join(["Loan", *(f"Menu item number {i}" for i in range(60)), "Monthly payment: $426.13", *(f"Some long words about loans, part {i}, that nobody asked for" for i in range(80))])
    obs = {"url": "https://a.com/loan", "title": "Loan", "els": els, "text": text}
    full, short = told.view(obs), told.view(obs, look="monthly payment")
    assert "$426.13" in short and "Calculate" in short and "Term" in short and len(short) < len(full) / 2, (len(full), len(short))


def test_the_ledger_waits_for_a_file_that_is_held_for_a_moment(tmp_path, monkeypatch):
    ledger, real, denied = SpendLedger(tmp_path / "l.json", cap_usd=1.0), Path.replace, []

    def held(self, to):
        if len(denied) < 3:
            denied.append(1)
            raise PermissionError("in use")
        return real(self, to)
    monkeypatch.setattr(Path, "replace", held)
    ledger.release(ledger.reserve(0.1))
    assert len(denied) == 3 and ledger.summary()["reserved_usd"] == 0


def test_an_address_may_write_a_value_in_its_own_way():
    for at in ("/s?q=Lentils,%20raw&t=1", "/s?q=Lentils%2C%20raw&t=1", "/s?q=Lentils%2C+raw&t=1", "/s?q=Lentils,+raw&t=1"):
        assert templatize(at, {"food": "Lentils, raw"}, url=True) == "/s?q={food}&t=1", at
    assert templatize("/file-extension/EPUB", {"kind": "epub"}, url=True) == "/file-extension/{kind}"
    assert "hunter" not in str(_scrub({"url": "https://a.com/?p=hunter!2,%20x"}, ["hunter!2, x"]))
    assert says("Search caniuse.com for the first version", {}) == says("Find the first version", {})


def test_an_address_without_the_signs_of_a_name(tmp_path, shop, page):  # noqa: F811
    assert templatize("/kai-lungs-golden-hours/", {"book": "Kai Lung's Golden Hours"}, url=True) == "/{book:clean}/"
    assert fill_in("/{book:clean}/", {"book": "CSS text-wrap: balance"}) == "/css-text-wrap-balance/"
    assert templatize("/htc-touch-hd", {"phone": "HTC Touch HD"}, url=True) == "/{phone:slug}"


def test_twenty_buttons_of_one_name_are_told_once_beside_the_line_that_is_looked_for():
    els = [{"i": i, "role": "button", "name": "View", "near": f"$ {i}.99"} for i in range(20)] + [{"i": 20, "role": "button", "name": "4 - 84 : None", "near": "4 - 84"}]
    obs = {"url": "https://a.com/s", "title": "S", "els": els, "text": "Weight: 768g\n" + "\n".join(f"Offer {i}" for i in range(9))}
    short = told.view(obs, look="weight")
    assert short.count('"View"') == 1 and '"4 - 84 : None"' in short and 'near "4 - 84"' not in short and "768g" in short, short
    assert told.view(obs).count('"View"') == 20


def test_a_task_that_says_not_to_commit_is_no_request_to():
    for task in ("Read the total bill. Do not confirm reservation.", "Fill it in but don't complete the booking", "Read the price, never submit the order"):
        assert check_safe_request(task) == "", task
    for task in ("Do not forget to confirm the reservation", "Don't hesitate to complete the checkout", "Do not use the coupon and complete the purchase",
                 "Do not wait, confirm the booking", "Confirm the reservation"):
        assert "APPROVAL_REQUIRED" in check_safe_request(task), task


def test_an_amount_is_known_however_it_was_typed():
    assert as_said("27450", "auto price $27,450, loan term 48 months") == "27,450"
    row = [{"verb": "choose", "value": "10km", "target": {"name": "Distance"}}]
    assert named_values("a 10 km road race", {"event": "10 km road"}, row) == [{"name": "event", "value": "10 km"}]
    assert named_values("a 10 km road race", {"event": "10 km"}, row) == [{"name": "event", "value": "10 km"}]
    assert part_of("10km", {"event": "10 km"}) == "{event:joined}" and fill_in("{event:joined}", {"event": "5 km"}) == "5km"
    assert templatize("/r?d=10km", {"event": "10 km"}, url=True) == "/r?d={event:joined}"
    assert mirrored("/w?d1=&ti=on", "/w?d1=12&ti=on") == {"d1"} and mirrored("/w", "/x?a=1") == set()
    assert _mask("Total $1,065.00") == _mask("Total $515.00")


def test_an_empty_cookie_layer_that_is_left_over_takes_no_clicks(tmp_path, shop, page):  # noqa: F811
    layer = "<div id=cookie-overlay style='position:fixed;inset:0;z-index:9'>{}</div>"
    at = _files(shop, page, [("/left", "Left", layer.format("") + "<button onclick=\"document.title='Done'\">Go</button>"),
                             ("/open", "Open", layer.format("We use cookies") + "<button onclick=\"document.title='Done'\">Go</button>"),
                             ("/said", "Said", layer.replace("<div ", "<div aria-label='We use cookies' ").format("") + "<button onclick=\"document.title='Done'\">Go</button>")])
    acts = AgentActions(_eng(tmp_path, Actor([])))
    for path, ok in (("/left", True), ("/open", False), ("/said", False)):
        out = acts.start("Press Go and tell me the title", at(path))
        n = next(i for i, e in enumerate(acts._sessions[out["session_id"]].obs["els"]) if e.get("name") == "Go")
        got = acts.step(out["session_id"], [{"verb": "click", "el": n}])
        assert ("TITLE: Done" in got["page"]) is ok, got
        acts.close(out["session_id"])


def test_a_line_like_others_is_read_under_its_own_heading(tmp_path, shop, page):  # noqa: F811
    form = "<form action='/fare'><label>Station <input name='to'></label><button>Show</button></form>"
    part = lambda head, *rows: f"<h2>{head}</h2>" + "".join(f"<p>{x}</p>" for x in rows)  # noqa: E731
    at = _files(shop, page, [("/fares", "Single fares", form)])
    acts = AgentActions(_eng(tmp_path, Actor([])))

    def show(*parts):
        page("/fare", "<title>Fare</title><h1>Fare</h1>" + "".join(parts))
    n = lambda out, name: next(i for i, e in enumerate(acts._sessions[out["session_id"]].obs["els"]) if name in e.get("name", ""))  # noqa: E731
    ask = lambda to: acts.start(f"Find the off-peak fare to {to}", at("/fares"), values={"to": to})  # noqa: E731
    show("<p>To Epping</p>", part("Fares", "Peak: 5.90", "Off Peak: 4.00"), part("Alternative fares", "Peak: 5.50", "Off Peak: 3.90"))
    one = ask("Epping")
    acts.step(one["session_id"], [{"verb": "fill", "el": n(one, "Station"), "value": "Epping"}, {"verb": "click", "el": n(one, "Show")}])
    done = acts.done(one["session_id"], "4.00", "Off Peak: 4.00")
    assert done.get("learned"), done
    assert acts.eng.store.all_action_skills()[0]["answer"]["section"] == ["H2", "Fares"]
    show("<p>To Ealing</p>", part("Alternative fares", "Off Peak: 8.20"), part("Fares", "Off Peak: 11.90"))
    two = ask("Ealing")
    assert two.get("answer") == "11.90", two
    for parts in ((part("Alternative fares", "Off Peak: 8.20"), part("Fares", "None today")),
                  (part("Fares", "Off Peak: 1.00", "Off Peak: 2.00"),), (part("Fares", "Off Peak: 1.00"), part("Fares", "Off Peak: 2.00"))):
        show("<p>To Hayes</p>", *parts)
        out = ask("Hayes")
        assert "answer" not in out, out
        acts.close(out["session_id"])


def test_the_short_page_says_nothing_twice():
    states = [f"State {chr(65 + n)}{chr(97 + k)}" for n in range(6) for k in range(9)]
    els = [{"i": 0, "role": "textbox", "name": "Price", "value": "50,000"}, {"i": 1, "role": "combobox", "name": "State", "value": states[0], "options": states[:25], "many": len(states), "last": states[-1]},
           *({"i": 2 + n, "role": "link", "name": "Use it again", "href": "https://a.com/again"} for n in range(5)), {"i": 7, "role": "link", "name": "Use it again", "href": "https://a.com/other"}]
    text = "\n".join(['Box "Price": 50,000', "Loan price", *states, "Monthly Pay: $754.85", *["Filler line that says nothing of it"] * 40,
                      "Essay about price and pay. " * 30, "Total price: $60,790.96"])
    short = told.view({"url": "https://a.com/loan", "title": "Loan", "els": els, "text": text, "words": ["price", "loan"]})
    assert short.count("50,000") == 1 and "State Fi" not in short and short.count("Use it again") == 2, short
    assert "Monthly Pay: $754.85" in short and "$60,790.96" in short and "Essay" not in short, short


def test_only_the_whole_amount_is_said():
    assert as_said("450", "a payment on 27,450") == "" == as_said("27", "a payment on 27,450") == as_said("45", "a payment on 27450")
    assert as_said("450", "Enter 27 450") == "" == as_said("27", "Enter 27 450") and as_said("27450", "Enter 27 450 now") == "27 450"
    assert as_said("3,500", "down $3,500, rate 5.5%") == "3,500" and as_said("5", "rate 5.5%") == "" and as_said("5.5%", "rate 5.5%") == "5.5%"


def test_a_chosen_route_is_not_followed_past_what_it_does_not_know(tmp_path, shop, page):  # noqa: F811
    at = _files(shop, page, [("/loan", "Loan", "<p>Term: 36 months</p><p>Monthly payment: $426.13</p>")])
    acts = AgentActions(_eng(tmp_path, Actor([])))
    one = acts.start("Tell me the monthly payment on the loan page", at("/loan"))
    assert acts.done(one["session_id"], "$426.13", "Monthly payment: $426.13")["ok"]
    sid = acts.eng.store.all_action_skills()[0]["skill_id"]
    for say, values in (("for 72 months", {"months": "72 months"}), ("in EUR", {"currency": "EUR"})):
        for more in ({"skill_id": sid}, {}):  # nor is that wording known afterwards
            out = acts.start(f"Tell me the monthly payment on the loan page {say}", at("/loan"), values=values, **more)
            assert "answer" not in out, out
            acts.close(out.get("session_id") or "")


def test_the_heading_has_to_be_about_that_one_thing(tmp_path, shop, page):  # noqa: F811
    assert names_page("Quinoa, uncooked", "Quinoa, uncooked - Nutrients") and names_page("Dash 8-400", "DHC-8-400 Dash 8 DH8D")
    for value, head in (("Quinoa, uncooked", "Lentils, raw vs Quinoa, uncooked"), ("Golden Hours", "Golden Hours 2"), ("iPhone 15", "iPhone 15 Pro | Shop"), ("Dune", "Dune: Part Two")):
        assert not names_page(value, head), head
    row = lambda *mg: "<table>" + "".join(f"<tr><td>Copper, Cu</td><td>{x} mg</td><td>Counted</td><td>4</td></tr>" for x in mg) + "</table>"  # noqa: E731
    at = _files(shop, page, [("/food/172420/list", "Lentils, raw", row(0.754)), ("/food/1/compare", "Quinoa, uncooked", row(0.9)), ("/food/2/list", "Quinoa, uncooked", row(0.754, 0.59)),
                             ("/book/the-wrong-box-by-lloyd-osbourne", "The Wrong Box", "<p>Time: 6:20</p>"), ("/book/golden-hours-by-ernest-bramah-jr", "Golden Hours", "<p>Time: 1:11</p>")])
    acts = AgentActions(_eng(tmp_path, Actor([])))
    one = acts.start("Find the copper in 100 g of Lentils, raw", at("/food/172420/list"), values={"food": "Lentils, raw"})
    assert acts.done(one["session_id"], "0.754 mg", "Copper, Cu 0.754 mg Counted 4")["learned"]
    one = acts.start("Find the time of The Wrong Box by Lloyd Osbourne", at("/book/the-wrong-box-by-lloyd-osbourne"), values={"title": "The Wrong Box", "author": "Lloyd Osbourne"})
    assert acts.done(one["session_id"], "6:20", "Time: 6:20")["learned"]
    for task, path, values in (("Find the copper in 100 g of Quinoa, uncooked", "/food/1/compare", {"food": "Quinoa, uncooked"}), ("Find the copper in 100 g of Quinoa, uncooked", "/food/2/list", {"food": "Quinoa, uncooked"}),
                               ("Find the time of Golden Hours by Ernest Bramah", "/book/golden-hours-by-ernest-bramah-jr", {"title": "Golden Hours", "author": "Ernest Bramah"})):
        out = acts.start(task, at(path), values=values)
        assert "answer" not in out, out
        acts.close(out["session_id"])


def test_a_long_form_is_filled_in_one_call(tmp_path, shop, page):  # noqa: F811
    boxes = "".join(f"<label>Box {i} <input id=b{i} aria-label='Box {i}'></label>" for i in range(9))
    at = _files(shop, page, [("/long", "Long", boxes + "<p id=o></p><button onclick=\"o.textContent='Sum: '+[...document.querySelectorAll('input')].reduce((a,x)=>a+ +x.value,0)\">Add</button>"
                              "<a href='/after'>Next</a>"), ("/after", "After", "<button>Other</button>")])
    acts = AgentActions(_eng(tmp_path, Actor([])))
    out = acts.start("Add up the nine boxes", at("/long"))
    n = {e.get("name"): i for i, e in enumerate(acts._sessions[out["session_id"]].obs["els"])}
    got = acts.step(out["session_id"], [*({"verb": "fill", "el": n[f"Box {i}"], "value": str(i)} for i in range(9)), {"verb": "click", "el": n["Add"]}])
    assert "Sum: 36" in got["page"] and len(got["did"]) == 10 and "not_done" not in got, got
    got = acts.step(out["session_id"], [{"verb": "click", "el": n["Next"]}, {"verb": "fill", "el": n["Box 1"], "value": "s3cret"}])
    assert got["not_done"] == [f"fill el {n['Box 1']}"] and "s3cret" not in str(got), got


def test_a_box_that_suggests_is_chosen_from_in_one_step(tmp_path, shop, page):  # noqa: F811
    names = ["Epping Underground Station", "Ealing Broadway Station", "Ealing Common Station", "Richmond Underground Station", "Bank Underground Station"]
    box = """<label>From <input id=f role=combobox aria-label=From aria-controls=l autocomplete=off></label><ul id=l role=listbox style="position:absolute"></ul><p id=o></p>
<button onclick="o.textContent='Fare from '+f.value+': £'+f.value.length+'.10'">Show</button><script>const N=%s;f.oninput=()=>setTimeout(()=>{l.innerHTML='';
if(f.value.length>1)N.filter(x=>x.toLowerCase().startsWith(f.value.toLowerCase())).forEach(x=>{const e=document.createElement('li');e.setAttribute('role','option');e.textContent=x;e.onclick=()=>{f.value=x;l.innerHTML=''};l.append(e)})},150)</script>""" % json.dumps(names)
    at = _files(shop, page, [("/fare", "Fares", box)])
    acts = AgentActions(_eng(tmp_path, Actor([])))
    out = acts.start("Find the fare from Epping", at("/fare"), values={"from": "Epping"})
    nums = lambda: {e.get("name"): i for i, e in enumerate(acts._sessions[out["session_id"]].obs["els"])}  # noqa: E731
    got = acts.step(out["session_id"], [{"verb": "choose", "el": nums()["From"], "value": "Ealing"}])
    assert not got["ok"] and "Ealing Common Station" in str(got["did"]), got  # two begin with it: which one is not for us to say
    got = acts.step(out["session_id"], [{"verb": "choose", "el": nums()["From"], "value": "Epping"}, {"verb": "click", "el": nums()["Show"]}])
    assert "Epping Underground Station" in str(got["did"]) and "Fare from Epping Underground Station: £26.10" in got["page"], got
    assert acts.done(out["session_id"], "£26.10", "Fare from Epping Underground Station: £26.10")["learned"]
    out = acts.start("Find the fare from Richmond", at("/fare"), values={"from": "Richmond"})
    assert out.get("answer") == "£28.10", out
    out = acts.start("Find the fare from Ealing", at("/fare"), values={"from": "Ealing"})
    assert "answer" not in out, out


def test_another_work_with_the_name_in_its_title_is_not_it(tmp_path, shop, page):  # noqa: F811
    at = _files(shop, page, [(f"/book/{n.lower().replace(' ', '-')}", n, f"<p>Time: {i}:00</p>") for i, n in enumerate(("Emma", "Dune", "Dune Messiah", "Children of Dune", "Dune and Emma", "Dune IX"), 2)])
    acts = AgentActions(_eng(tmp_path, Actor([])))
    one = acts.start("Find the running time of Emma", at("/book/emma"), values={"title": "Emma"})
    assert acts.done(one["session_id"], "2:00", "Time: 2:00")["learned"]
    assert acts.start("Find the running time of Dune", at("/book/dune"), values={"title": "Dune"})["answer"] == "3:00"
    for other in ("dune-messiah", "children-of-dune", "dune-and-emma", "dune-ix"):
        out = acts.start("Find the running time of Dune", at(f"/book/{other}"), values={"title": "Dune"})
        assert "answer" not in out, out
        acts.close(out["session_id"])


def test_what_stands_below_a_long_list_is_still_told():
    opts = [f"Opt {i}" for i in range(8)]
    e = {"i": 0, "role": "combobox", "name": "Pick one", "options": opts, "many": 20, "last": "Opt 19", "value": ""}
    said = told.view({"url": "http://x/", "title": "", "els": [e], "text": "\n".join(["Pick one", *opts, "Price $99.00", "ERROR: choose a size", *["More"] * 20]), "words": []})
    assert "$99.00" in said and "ERROR: choose a size" in said and "(20 in all)" in said and "\nOpt 1" not in said


def test_a_cookie_notice_that_does_not_come_back_stops_no_route(tmp_path, shop, page):  # noqa: F811
    form = "<label>Feet <input id=a aria-label=Feet oninput=\"setTimeout(()=>{o.textContent='Inches: '+a.value*12},50)\"></label><p id=o></p>"
    late = form + "<div id=c style='position:fixed;bottom:0'>We use cookies <button onclick='c.remove()'>Accept all</button></div>"
    at = _files(shop, page, [("/feet", "Feet to inches", late)])
    acts = AgentActions(_eng(tmp_path, Actor([])))
    out = acts.start("How many inches are 7 feet", at("/feet"), values={"feet": "7"})
    n = {e.get("name"): i for i, e in enumerate(acts._sessions[out["session_id"]].obs["els"])}
    acts.step(out["session_id"], [{"verb": "fill", "el": n["Feet"], "value": "7"}, {"verb": "click", "el": n["Accept all"]}])
    assert acts.done(out["session_id"], "84", "Inches: 84")["learned"]
    at = _files(shop, page, [("/feet", "Feet to inches", form)])
    out = acts.start("How many inches are 9 feet", at("/feet"), values={"feet": "9"})
    assert out.get("answer") == "108", out


def test_a_site_that_goes_straight_to_the_page_skips_the_click_for_it(tmp_path, shop, page):  # noqa: F811
    find = "<label>Find <input id=q aria-label=Find></label><button onclick=\"const v=q.value;location.href=({Mort:'/two/Mort',Pyramids:'/book/Pyramids',Eric:'/film/Eric'})[v]\">Go</button>"
    at = _files(shop, page, [("/wiki", "Wiki", find), ("/two/Mort", "Two pages", "<a href='/book/Mort'>Mort</a> <a href='/film/Mort'>the film</a>"),
                             ("/book/Mort", "Book", "<p>ISBN 111</p>"), ("/book/Pyramids", "Book", "<p>ISBN 222</p>"), ("/film/Eric", "Film", "<p>ISBN 999</p>")])
    acts = AgentActions(_eng(tmp_path, Actor([])))
    ask = "Search for the book {} and tell me its ISBN"
    one = acts.start(ask.format("Mort"), at("/wiki"), values={"book": "Mort"})
    el = lambda name: next(e["i"] for e in acts._sessions[one["session_id"]].obs["els"] if e.get("name") == name)  # noqa: E731
    acts.step(one["session_id"], [{"verb": "fill", "el": el("Find"), "value": "Mort"}, {"verb": "click", "el": el("Go")}])
    acts.step(one["session_id"], [{"verb": "click", "el": el("Mort")}])
    assert acts.done(one["session_id"], "111", "ISBN 111")["learned"]
    out = acts.start(ask.format("Pyramids"), at("/wiki"), values={"book": "Pyramids"})
    assert out.get("answer") == "222" and out["status"] == "verified", out
    out = acts.start(ask.format("Eric"), at("/wiki"), values={"book": "Eric"})  # another page than the click led to
    assert "answer" not in out, out
    acts.close(out["session_id"])


def test_the_row_is_the_one_that_names_the_thing_and_not_the_one_with_the_old_number(tmp_path, shop, page):  # noqa: F811
    """officeholidays.com: Quebec's holiday is on a Wednesday too, so its row was saved for Canada Day, and that row of the Swiss list was given for National Day."""
    lists = {"Canada": [("Thursday", "Jan 01", "New Year's Day", ""), ("Wednesday", "Jun 24", "The National Holiday of Quebec", "Quebec"), ("Wednesday", "Jul 01", "Canada Day", "National Day")],
             "Switzerland": [("Thursday", "Jan 01", "New Year's Day", ""), ("Friday", "Apr 03", "Good Friday", ""), ("Sunday", "Apr 05", "Easter Sunday", ""),
                             ("Saturday", "Aug 01", "National Day", "")]}
    more = [("Monday", f"Sep {n:02}", f"Regional day {n}", "Observed by some offices, schools and banks") for n in range(1, 31)]  # a long list, as there
    page("/countries", "<title>Countries</title><div><p>We value your privacy</p><button onclick=\"this.parentElement.outerHTML='<p>Privacy</p>'\">DISAGREE</button></div><h1>All countries</h1>" + "".join(f"<p><a href=/countries/{c.lower()}>{c}</a></p>" for c in lists))
    for c, days in lists.items():
        rows = "".join(f"<tr><td>{d}</td><td>{on}</td><td><a href=/h/{n}>{what}</a></td><td>{note}</td></tr>" for n, (d, on, what, note) in enumerate(days + more))
        head = "<thead><tr><th>Day</th><th>Date</th><th>Holiday Name</th><th>Comments</th></tr></thead>"
        page(f"/countries/{c.lower()}", f"<title>Holidays in {c} in 2026</title><h1>Holidays in {c} in 2026</h1><h2>List of holidays, {c} 2026</h2><table>{head}<tbody>{rows}</tbody></table>"
             "<h2>Notes</h2><p>Banks may close.</p>")
    acts = AgentActions(_eng(tmp_path, Actor([])))
    ask = "What weekday does the holiday {} fall on in {} in 2026?".format
    got = acts.start(ask("Canada Day", "Canada"), f"{shop.url}/countries", values={"country": "Canada", "holiday": "Canada Day", "year": "2026"})
    at = {name: int(i) for i, name in re.findall(r'\[(\d+)\] \w+ "([^"]+)"', got["page"])}
    got = acts.step(got["session_id"], [{"verb": "click", "el": at["DISAGREE"]}, {"verb": "click", "el": at["Canada"]}])
    assert acts.done(got["session_id"], "Wednesday", "Wednesday Jul 01 Canada Day National Day")["learned"]
    out = acts.start(ask("National Day", "Switzerland"), f"{shop.url}/countries", values={"country": "Switzerland", "holiday": "National Day", "year": "2026"})
    assert "answer" not in out and "Saturday\tAug 01\tNational Day" in out["page"], out
    again = acts.start(ask("Canada Day", "Canada"), f"{shop.url}/countries", values={"country": "Canada", "holiday": "Canada Day", "year": "2026"})
    assert again["status"] == "verified" and again["answer"] == "Wednesday", again


@pytest.mark.parametrize("table", ["<table><tbody>{}</tbody></table>", "<table><thead><tr><th>Day</th><th>Date</th><th>Holiday</th></tr></thead><tbody>{}</tbody></table>",
                                   "<div><div>Day Date Holiday</div><div>{}</div></div>"])
@pytest.mark.parametrize("swiss", [["Friday|Apr 03|Good Friday", "Sunday|Apr 05|Easter", "Saturday|Aug 01|National Day"], ["Saturday|Aug 01|National Day", "Sunday|Nov 01|All Saints", "Friday|Dec 25|Christmas"]])
def test_an_answer_that_stands_in_two_rows_is_not_read_by_its_row(tmp_path, shop, page, table, swiss):  # noqa: F811
    lists = {"Canada": ["Wednesday|Jun 24|Quebec", "Wednesday|Jul 01|National Day", "Friday|Dec 25|Christmas"], "Switzerland": swiss}
    row, cell = ("<tr>{}</tr>", "<td>{}</td>") if "<table>" in table else ("<div style='display:table-row'>{}</div>", "<span style='display:table-cell'>{}</span>")
    out = _first_and_other(tmp_path, page, shop, {c: table.format("".join(row.format("".join(cell.format(x) for x in r.split("|"))) for r in rows)) for c, rows in lists.items()},
                           "What weekday does the holiday National Day fall on in {}?", "Wednesday", None)
    assert out.get("answer") in (None, "Saturday"), out


def _first_and_other(tmp_path, page, shop, bodies, ask, answer, line):  # noqa: F811
    for c, body in bodies.items():
        page(f"/of/{c.lower()}", f"<title>{c}</title><h1>{c}</h1>{body}")
    acts = AgentActions(_eng(tmp_path, Actor([])))
    got = acts.start(ask.format("Canada"), f"{shop.url}/of/canada", values={"country": "Canada"})
    line = line or next(x for x in got["page"].split("\n") if x.startswith(answer) and "National Day" in x)
    assert acts.done(got["session_id"], answer, line)["ok"]
    return acts.start(ask.format("Switzerland"), f"{shop.url}/of/switzerland", values={"country": "Switzerland"})


@pytest.mark.parametrize("canada, swiss, right", [
    # the label tells the manager from the visitor of the same name
    ("<p>Visitor</p><p class=visitor>Alice</p><section><h2>Managers</h2>{0}</section>", "<p>Visitor</p><p class=visitor>Bruno</p><section><h2>Managers</h2>{1}</section>", ("Clara",)),
    ("<p>Visitor</p><p>Alice</p><section><h2>Managers</h2>{0}</section>", "<p>Visitor</p><p>Bruno</p><section><h2>Managers</h2>{1}</section>", ("Clara",)),
    ("<section><h2>Managers</h2>{0}</section>", "<section><h2>Assistants</h2><table><tr><td>Bruno</td><td>Geneva</td><td>West</td></tr></table></section><section><h2>Managers</h2>{1}</section>", (None, "Clara")),
])
def test_a_label_that_only_one_of_the_places_has_still_tells_them_apart(tmp_path, shop, page, canada, swiss, right):  # noqa: F811
    of = [f"<table><tr><td>{a}</td><td>{b}</td><td>{c}</td></tr></table>" for a, b, c in (("Alice", "London", "East"), ("Clara", "Zurich", "North"))]
    out = _first_and_other(tmp_path, page, shop, {"Canada": canada.format(*of), "Switzerland": swiss.format(*of)}, "Who is the first of the managers listed for {}?", "Alice", "Alice London East")
    assert out.get("answer") in right, out


TABLE = "<table><thead><tr><th>Day</th><th>Date</th><th>Holiday</th></tr></thead><tbody>{}</tbody></table>"


def _days(rows, kind):
    if kind == "table":
        return TABLE.format("".join("<tr>" + "".join(f"<td>{x}</td>" for x in r.split("|")) + "</tr>" for r in rows))
    return "<div>" + "".join("<div>" + "".join(f"<span>{x}</span> " for x in r.split("|")) + "</div>" for r in rows) + "</div>"


@pytest.mark.parametrize("kind", ["table", "divs"])
@pytest.mark.parametrize("learned", [("France",), ("France", "Canada"), ("Canada", "France")])
def test_a_row_number_is_no_answer_where_that_row_is_about_something_else(tmp_path, shop, page, learned, kind):  # noqa: F811
    lists = {"France": ["Monday|Jun 01|Town Day", "Tuesday|Jul 14|National Day", "Friday|Dec 25|Christmas"],
             "Canada": ["Wednesday|Jul 01|National Day", "Wednesday|Jul 08|Town Day", "Friday|Dec 25|Christmas"],
             "Switzerland": ["Saturday|Aug 01|National Day", "Sunday|Nov 01|All Saints", "Friday|Dec 25|Christmas"],
             "Norway": ["Friday|May 01|Labour Day", "Sunday|May 17|National Day", "Friday|Dec 25|Christmas"]}
    for c, rows in lists.items():
        page(f"/of/{c.lower()}", f"<title>{c}</title><h1>{c}</h1>{_days(rows, kind)}")
    acts = AgentActions(_eng(tmp_path, Actor([])))
    ask = "What weekday does the holiday National Day fall on in {}?".format
    for c in learned:
        got = acts.start(ask(c), f"{shop.url}/of/{c.lower()}", values={"country": c}, skill_id="new")
        line = next(r for r in lists[c] if "National Day" in r).replace("|", " ")
        if "session_id" not in got:  # "Wednesday Jul 01 National Day" is a line like the one that was learned
            assert got["answer"] == line.split()[0], got
            continue
        assert acts.done(got["session_id"], line.split()[0], line)["ok"]
    out = acts.start(ask("Switzerland"), f"{shop.url}/of/switzerland", values={"country": "Switzerland"})
    assert out.get("answer") in (None, "Saturday"), out
    if learned == ("France",):  # the same row there: it is still read without a model
        assert acts.start(ask("Norway"), f"{shop.url}/of/norway", values={"country": "Norway"}).get("answer") == "Sunday"


def _grid(head, *rows):
    line = lambda xs, tag: "<tr>" + "".join(f"<{tag}>{x}</{tag}>" for x in xs.split("|")) + "</tr>"  # noqa: E731
    return f"<table><thead>{line(head, 'th')}</thead><tbody>{''.join(line(r, 'td') for r in rows)}</tbody></table>"


def _shadow(body):
    return f"<x-info></x-info><script>document.querySelector('x-info').attachShadow({{mode: 'open'}}).innerHTML = `{body}`</script>"


BUS, FARE, SHOP = "Route|From|To|Departure", "Destination|Class|Departure|Fare", "Product|Color|Price"
ROWS = [  # question, two values, the page of each, what was answered on the first, and what may be answered on the second
    ("What time does route {} depart from Central?", ("110", "120"), _grid(BUS, "110|Central|West|09:15", "110|South|East|09:45"),  # "Central" is where that one goes to
     _grid(BUS, "120|Central*|West|10:15", "120|South|Central|10:45"), ("09:15", "110 Central West 09:15"), (None, "10:15")),
    ("What is the fare on the first listed flight to {}?", ("Paris", "Berlin"), _grid(FARE, "Paris|First|09:00|$75", "Paris|Economy|11:00|$35"),  # a class, not the first one
     _grid(FARE, "Berlin|Economy|07:00|$45", "Berlin|First|12:00|$96"), ("$75", "Paris First 09:00 $75"), (None, "$45")),
    ("What is the fare on the first listed flight to {}?", ("Paris", "Berlin"), _grid(FARE, "Paris|First|09:00|$75", "Paris|Economy|11:00|$35"),
     _grid(FARE, "Berlin|Economy|07:00|$45", "Berlin|Business|12:00|$96"), ("$75", "Paris First 09:00 $75"), ("$45",)),
    ("What is the price of the first listed product in {}?", ("Lighting", "Kitchen"), _grid(SHOP, "Lamp|Blue|$25", "Light|Black|$25", "Bulb|White|$12"),  # the first is the first
     _grid(SHOP, "Kettle|Silver|$39", "Pots|Black|$55", "Cups|White|$6"), ("$25", "Lamp Blue $25"), ("$39",)),
    ("What is the fare on the first listed flight to {} in Economy or Business?", ("Paris", "Berlin"),  # two rows said the name when it was learned
     _grid(FARE, "Paris|Economy|09:00|$75", "Paris|Business|19:00|$75"), _grid(FARE, "Berlin|Business|07:00|$45", '<a href="/late">Berlin</a>|Economy|09:00|$96'),
     ("$75", "Paris Economy 09:00 $75"), (None, "$45")),
    ("What is the current price for {}?", ("Kettle", "Toaster"), "<h2>Current offer</h2>" + _shadow("<div><span>Kettle</span> <span>Standard</span> <b>$75</b></div>"),
     "<h2>Current offer</h2>" + _shadow("<div><span>Toaster</span> <span>Deluxe</span> <b>$46</b></div>") + "<h2>Expired offers</h2><p>Toaster Standard $82</p>",
     ("$75", "Kettle Standard $75"), (None, "$46")),
]


@pytest.mark.parametrize("ask, names, one, two, said, right", ROWS)
def test_a_row_that_is_refused_lets_no_other_answer_through(tmp_path, shop, page, ask, names, one, two, said, right):  # noqa: F811
    acts = AgentActions(_eng(tmp_path, Actor([])))

    def start(name, body):
        at, head = (f"/of/{name.lower()}", name) if ask.endswith("in {}?") else ("/list", "List")
        page(at, f"<title>{head}</title><h1>{head}</h1>{body}")
        return acts.start(ask.format(name), shop.url + at, values={"name": name})

    assert acts.done(start(names[0], one)["session_id"], *said)["ok"]
    out = start(names[1], two)
    assert out.get("answer") in right, out


ENTRY = "Type|Ticket|Price|Fee"
PLACES = {"Zurich": ("museums", ["Child|Regular|$14|$1", "Adult (18+)|Regular|$21|$3", "Senior|Regular|$15|$2"], 1), "London": ("tickets", ["Adult (16+)|Standard|$25|$5", "Senior|Standard|$15|$2"], 0)}


@pytest.mark.parametrize("both", [False, True])
@pytest.mark.parametrize("senior", ["$20", "$16"])
def test_a_route_that_is_refused_lets_no_older_one_answer(tmp_path, shop, page, senior, both):  # noqa: F811
    places = {**PLACES, "Paris": ("tickets", ["Adult|Regular|$20|$4", f"Senior|Regular|{senior}|$2"], 0)}
    acts = AgentActions(_eng(tmp_path, Actor([])))

    def start(city):
        where, rows, _ = places[city]
        page(f"/{where}/{city.lower()}", f"<title>{city}</title><h1>{city}</h1>{_grid(ENTRY, *rows)}")
        return acts.start(f"What {'are the adult admission price and fee' if both else 'is the adult admission price'} in {city}?", f"{shop.url}/{where}/{city.lower()}", values={"city": city})

    for city in ("Zurich", "Paris"):
        _, rows, n = places[city]
        cells = rows[n].split("|")
        got = start(city)
        assert (acts.done(got["session_id"], "", "", table={"names": ["price", "fee"], "rows": [cells[2:]]}) if both else acts.done(got["session_id"], cells[2], " ".join(cells)))["ok"]
    out = start("London")
    assert "$15" not in str(out.get("answer")) and (out.get("answer") is None or "$25" in str(out["answer"])), out


def test_what_was_read_before_the_row_changed_is_no_answer(tmp_path, shop, page):  # noqa: F811
    acts = AgentActions(_eng(tmp_path, Actor([])))

    def start(city, *rows, later=""):
        script = f"<script>setTimeout(() => document.querySelector('tbody tr').innerHTML = '{later}', 1300)</script>" if later else ""
        page(f"/in/{city.lower()}", f"<title>{city}</title><h1>{city}</h1>{_grid('Session|Time|Tickets', *rows)}{script}")
        return acts.start(f"How many tickets are available for the matinee in {city}?", f"{shop.url}/in/{city.lower()}", values={"city": city})

    assert acts.done(start("Paris", "Matinee|14:00|40", "Evening|20:00|55")["session_id"], "40", "Matinee 14:00 40")["ok"]
    out = start("London", "Matinee|14:30|0", "Evening|20:00|85", later="<td>Gala</td><td>14:30</td><td>27</td>")
    assert out.get("answer") is None, out  # neither the 0 of a moment ago nor what the gala has


@pytest.mark.parametrize("how", ["years", "later"])
def test_a_refusal_is_final(tmp_path, shop, page, how):  # noqa: F811
    acts = AgentActions(_eng(tmp_path, Actor([])))

    def start(city, *rows, later=()):
        at, body = f"/{'passes' if city == 'York' else 'entry'}/{city.lower()}", _grid("Category|Access|Amount", *rows)
        if how == "years":
            body = f"<h2>2027</h2>{body}<h2>2028</h2><p>Not yet published</p>"
        if later:
            body += f"<script>setTimeout(() => document.querySelector('table').outerHTML = '{_grid('Category|Access|Amount', *later)}', 1250)</script>"
        page(at, f"<title>{city} museum admission</title><h1>{'Admission' if how == 'years' else city}</h1>{body}")
        return acts.start(f"How much is adult admission in {city}{' in 2027' if how == 'years' else ''}?", shop.url + at, values={"city": city})

    if how == "years":  # an older route, by another address and with another row
        assert acts.done(start("York", "Child|General|$9", "Adults|General|$24", "Senior|General|$14")["session_id"], "$24", "Adults General $24")["ok"]
    assert acts.done(start("Dover", "Adult|Regular|$22", "Child|Regular|$11", "Senior|Regular|$16")["session_id"], "$22", "Adult Regular $22")["ok"]
    later = ["Adult companion|Standard|$8", "Grown-ups|Standard|$28", "Child|Standard|$12"] if how == "later" else ()
    out = start("Bath", "Grown-ups|Standard|$28", "Child|Standard|$12", "Senior|Standard|$19", later=later)
    assert out.get("answer") in (None, "$28"), out


def test_a_refusal_is_no_failure_of_the_route(tmp_path, shop, page):  # noqa: F811
    acts = AgentActions(_eng(tmp_path, Actor([])))

    def start(city, *rows):
        page(f"/in/{city.lower()}", f"<title>{city}</title><h1>{city}</h1>{_grid('Type|Zone|Amount', *rows)}")
        return acts.start(f"How much is a daily parking permit in {city}?", f"{shop.url}/in/{city.lower()}", values={"city": city})

    assert acts.done(start("Denver", "Daily|Blue|$21", "Hourly|Blue|$5", "Weekly|Blue|$80")["session_id"], "$21", "Daily Blue $21")["ok"]
    for city in ("Boston", "Chicago"):
        assert start(city, "Hourly|Red|$7", "Daily|Red|$24", "Weekly|Red|$96").get("answer") in (None, "$24")
    assert [s["failures"] for s in acts.eng.store.all_action_skills()] == [0]
    assert start("Austin", "Daily|Red|$33", "Hourly|Red|$9", "Weekly|Red|$120").get("answer") == "$33"
