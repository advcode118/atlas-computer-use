"""A reworded task finds its saved route, another question at its end is read anew, and open models are asked in a form they answer."""
from __future__ import annotations

import copy
import json

import httpx
import pytest

from compass import open_models, spend
from compass.act_runner import ACT_SCHEMA, READ_SCHEMA, ROUTE_SCHEMA
from compass.engine import Compass
from compass.guards import changes_something
from compass.values import as_written, typed_values
from test_compass_actions import Actor, _eng
from test_compass_reuse import Picker, page, shop  # noqa: F401 - the fixtures

OPEN = "deepseek-ai/DeepSeek-V4.1-Flash-1214"
SHIPS = """<input id=q aria-label="Ship name"><button onclick="location='/ships?n=' + encodeURIComponent(q.value)">Find</button><div id=o></div><script>
    const n = new URLSearchParams(location.search).get('n'), x = ({aidanova: ['AIDAnova', 337, 2018], 'costa smeralda': ['Costa Smeralda', 336, 2019]})[(n || '').toLowerCase()];
    if (x) o.innerHTML = `<h1>${x[0]}</h1><p>Length: ${x[1]} m</p><p>Built: ${x[2]}</p>`</script>"""
FIRST = [{"steps": [("fill", ("textbox", "Ship name"), "Costa Smeralda"), ("click", ("button", "Find"), "")], "last": True, "params": {"ship": "Costa Smeralda"}},
         {"read": {"answer": "336 m", "evidence": "Length: 336 m"}}]


class Router(Actor):
    """The routing call answers with the first route and ``use``."""

    def __init__(self, turns, *uses):
        super().__init__(turns)
        self.uses = list(uses)

    def __call__(self, **kw):
        if kw.get("tag") != "act_route":
            return super().__call__(**kw)
        return {"json": {"use": {"route": "route 1", "values": [], **self.uses.pop(0)}}, "text": "", "usd": 0.001, "attempts": 1}


def _ships(tmp_path, shop, page, actor):  # noqa: F811
    page("/ships", SHIPS)
    eng = _eng(tmp_path, actor)
    r = eng.act("find the ship Costa Smeralda and tell me its length", f"{shop.url}/ships", fallback=False)
    assert r.ok and r.answer == "336 m" and r.learned, r.metadata
    return eng


@pytest.mark.parametrize("value", ["AIDAnova", "aidanova", "ship=AIDAnova"])
def test_a_value_copied_a_little_differently_is_still_the_one_in_the_task(tmp_path, shop, page, value):  # noqa: F811
    actor = Router(FIRST + [{"read": {"answer": "337 m", "evidence": "Length: 337 m"}}], {"values": [value], "same": True})
    eng = _ships(tmp_path, shop, page, actor)
    r = eng.act("AIDAnova: what length is given?", f"{shop.url}/ships", fallback=False)
    assert r.answer == "337 m" and r.metadata["route"] == "related" and actor.calls == 1 and len(actor.reads) == 2, r.metadata
    eng.close()


def test_a_value_that_the_task_does_not_say_is_never_typed(tmp_path, shop, page):  # noqa: F811
    actor = Router(FIRST + [{"impossible": "which ship?"}], {"values": ["AIDAnova"], "same": True})
    eng = _ships(tmp_path, shop, page, actor)
    r = eng.act("how long is the biggest ship, please?", f"{shop.url}/ships", fallback=False)
    assert not r.ok and r.answer is None, r.metadata
    eng.close()


def test_another_question_on_the_page_of_a_route_is_read_anew(tmp_path, shop, page):  # noqa: F811
    """The saved steps lead there, but the length is not when it was built."""
    actor = Router(FIRST + [{"read": {"answer": "2018", "evidence": "Built: 2018"}}], {"values": ["AIDAnova"], "same": False})
    eng = _ships(tmp_path, shop, page, actor)
    r = eng.act("in which year did they build AIDAnova?", f"{shop.url}/ships", fallback=False)
    assert r.answer == "2018" and actor.calls == 1 and len(actor.reads) == 2, r.metadata
    r = eng.act("find the ship AIDAnova and tell me its length", f"{shop.url}/ships", fallback=False)  # the route itself is as it was
    assert r.answer == "337 m" and r.source == "action_template_replay", r.metadata
    eng.close()


def test_a_new_wording_is_read_once_and_then_needs_no_model(tmp_path, shop, page):  # noqa: F811
    """The model says it is the same question, and is wrong the second time. What the page says is saved with each wording."""
    actor = Router(FIRST + [{"read": {"answer": "337 m", "evidence": "Length: 337 m"}}, {"read": {"answer": "2018", "evidence": "Built: 2018"}}],
                   {"values": ["aidanova"], "same": True}, {"values": ["aidanova"], "same": True})
    eng = _ships(tmp_path, shop, page, actor)
    for ask, first, then in (("how long is the ship AIDAnova?", "337 m", "336 m"), ("in which year did they build AIDAnova?", "2018", "2019")):
        r = eng.act(ask, f"{shop.url}/ships", fallback=False)
        assert r.answer == first and r.metadata["route"] == "related", r.metadata
        reads = len(actor.reads)
        r = eng.act(ask.replace("AIDAnova", "Costa Smeralda"), f"{shop.url}/ships", fallback=False)
        assert r.answer == then and r.source == "action_template_replay" and len(actor.reads) == reads, r.metadata
    assert actor.calls == 1 and not actor.uses
    eng.close()


def test_a_model_that_is_not_asked_whether_it_is_the_same_copies_exactly(tmp_path, shop, page):  # noqa: F811
    eng = _ships(tmp_path, shop, page, Router(FIRST + [{"impossible": "x"}], {"values": ["aidanova"]}, {"values": ["AIDAnova"]}))
    assert not eng.act("AIDAnova: what length is given?", f"{shop.url}/ships", fallback=False).ok
    assert eng.act("AIDAnova: what length is given?", f"{shop.url}/ships", fallback=False).answer == "337 m"
    eng.close()


def test_another_question_that_the_page_does_not_answer_gets_no_answer(tmp_path, shop, page):  # noqa: F811
    actor = Router(FIRST + [{"impossible": "the page does not say who owns it"}], {"values": ["AIDAnova"], "same": False})
    eng = _ships(tmp_path, shop, page, actor)
    r = eng.act("which company owns AIDAnova?", f"{shop.url}/ships", fallback=False)
    assert not r.ok and r.answer is None, r.metadata
    eng.close()


def test_what_was_typed_becomes_the_value_when_the_model_names_none(tmp_path, shop, page):  # noqa: F811
    first = copy.deepcopy(FIRST)
    del first[0]["params"]
    actor = Router(first)
    eng = _ships(tmp_path, shop, page, actor)
    r = eng.act("find the ship AIDAnova and tell me its length", f"{shop.url}/ships", fallback=False)
    assert r.answer == "337 m" and r.source == "action_template_replay" and actor.calls == 1, r.metadata
    eng.close()


def test_a_value_as_the_task_writes_it():
    assert as_written("298000", "a loan of 298,000 over 9 years") == "298,000" and as_written("AIDANOVA", "how long is AIDAnova") == "AIDAnova"
    assert as_written("AB 12", "the plate ab 12") == "ab 12" and as_written("5", "in 15 days") == "" and as_written("27,450", "a loan of 27,450") == "27,450"
    assert as_written("450", "a loan of 27,450") == "" and as_written("Costa", "how long is AIDAnova") == ""


def test_a_password_that_was_typed_is_no_value_to_save():
    row = lambda name, value, **kw: {"verb": "fill", "target": {"role": "textbox", "name": name, **kw}, "value": value}  # noqa: E731
    got = typed_values("sign in as alice with orchid-42 and search for 7 boats", [row("User", "alice"), row("Password", "orchid-42", type="password"), row("Boats", "7"), row("Page", "1")])
    assert got == [{"name": "user", "value": "alice"}, {"name": "boats", "value": "7"}]


def _null(x):
    return isinstance(x, dict) and (x.get("type") == "null" or any(_null(v) for v in x.values())) or isinstance(x, list) and any(map(_null, x))


def test_the_form_an_open_model_gets():
    before = copy.deepcopy(READ_SCHEMA)
    system, form, effort, most_s = open_models.asked("read", "S", READ_SCHEMA, "low", 30.0)
    assert system.startswith("S") and effort == "none" and most_s < 30 and not _null(form) and list(form["properties"])[:2] == ["seen", "proven"]
    assert set(form["required"]) == set(form["properties"]) and READ_SCHEMA == before
    form = open_models.asked("route", "S", ROUTE_SCHEMA, "low", 12.0)[1]
    assert list(form["properties"])[0] == "why" and "same" in json.dumps(form) and "same" not in json.dumps(ROUTE_SCHEMA)
    assert open_models.asked("quick", "S", READ_SCHEMA, "low", 30.0) == ("S", READ_SCHEMA, "low", 30.0)


def test_each_kind_of_turn_begins_with_its_name_and_has_steps_if_it_says_so():
    form = open_models.asked("act", "S", ACT_SCHEMA, "low", 60.0)[1]
    kinds = [x["properties"] for x in form["properties"]["then"]["anyOf"]]
    assert [x["kind"]["enum"][0] for x in kinds] == ["steps", "closing", "result", "table", "worked", "impossible"] and all(list(x)[0] == "kind" for x in kinds)
    assert [x["steps"]["minItems"] for x in kinds if "steps" in x] == [1, 1] and "minItems" not in json.dumps(ACT_SCHEMA)
    turn = {"note": "n", "then": {"kind": "result", "answer": "5", "evidence": "It is 5", "params": []}}
    assert open_models.understood("act", {"json": turn})["json"] == {"note": "n", "then": {"answer": "5", "evidence": "It is 5", "params": []}}


def test_a_result_that_the_page_does_not_prove_is_none():
    said = {"seen": "another ship", "result": {"answer": "337 m", "evidence": "Length: 337 m"}}
    assert open_models.understood("read", {"json": {**said, "proven": False}, "usd": 1})["json"] == {"result": None}
    assert open_models.understood("read", {"json": {**said, "proven": True}})["json"] == {"result": said["result"]}
    assert open_models.understood("read", {"json": None}) == {"json": None}
    for unclear in ({"proven": "false"}, {"proven": "true"}, {}):
        assert open_models.understood("read", {"json": {**said, **unclear}})["json"] == {"result": None}


@pytest.mark.parametrize("model", [OPEN, "gpt-6.2-sol"])
def test_only_open_models_are_asked_in_that_form(tmp_path, shop, page, model):  # noqa: F811
    actor, asked = Actor(list(FIRST)), []

    def complete(**kw):
        asked.append((kw["tag"], kw["system"], json.dumps(kw["json_schema"])))
        reply = actor(**kw)
        return {**reply, "json": {**reply["json"], "proven": True}} if kw["tag"] == "act_read" and model == OPEN else reply
    page("/ships", SHIPS)
    eng = Compass(db_path=tmp_path / "c.sqlite", complete=complete, model=model)
    r = eng.act("find the ship Costa Smeralda and tell me its length", f"{shop.url}/ships", fallback=False)
    eng.close()
    read = next(x for x in asked if x[0] == "act_read")
    assert r.answer == "336 m" and ("proven" in read[1]) == ('"proven"' in read[2]) == (model == OPEN), r.metadata


def test_a_busy_server_is_asked_again_and_a_lost_call_is_counted_at_its_own_price(monkeypatch):
    codes = [529, 200]

    class Client:
        def post(self, *a, **kw):
            return httpx.Response(codes.pop(0), json={"output_text": "ok", "usage": {"input_tokens": 10, "output_tokens": 1}})
    monkeypatch.setattr(spend, "_http_client", Client)
    monkeypatch.setattr(spend.time, "sleep", lambda s: None)
    assert spend.responses_call(OPEN, "s", [{"role": "user", "content": "hi"}], api_key="k")["text"] == "ok" and not codes
    assert spend._worst_case_usd(OPEN, 20_000, 600) < 0.01 and spend._worst_case_usd("gpt-6.2-sol", 100, 10) >= 0.05


def test_a_key_may_be_called_down(tmp_path, shop, page):  # noqa: F811
    page("/list", """<input id=q aria-label=Town onkeydown="if (event.key === 'ArrowDown') o.innerText = 'Picked: Cairns'"><p id=o></p>""")
    actor = Actor([{"steps": [("press", ("textbox", "Town"), "Down")], "expect": "Picked: {answer}", "answer": "x"}])
    eng = _eng(tmp_path, actor)
    r = eng.act("press the down key in the town box and tell me what is picked", f"{shop.url}/list", fallback=False)
    eng.close()
    assert r.answer == "Cairns", r.metadata


def test_choosing_a_radio_button_checks_it_and_a_wait_needs_no_exact_number(tmp_path, shop, page):  # noqa: F811
    page("/form", """<input type=radio name=g id=a aria-label=White onchange="setTimeout(() => o.innerText = 'Group: White', 300)"><input type=radio name=g aria-label=Other><p id=o></p>""")
    eng = _eng(tmp_path, Actor([{"steps": [("choose", ("radio", "White"), "White"), ("wait", None, ">steps")], "expect": "Group: {answer}", "answer": "x"}]))
    r = eng.act("choose the group White and tell me which group the page shows", f"{shop.url}/form", fallback=False)
    eng.close()
    assert r.answer == "White" and not any(s.get("error") for s in r.metadata["trace"]["steps"]), r.metadata


@pytest.mark.parametrize("key", ["Return", "return", "Enter", "Space", "NumpadEnter"])
def test_no_name_of_a_key_gets_past_the_question_before_paying(tmp_path, shop, page, key):  # noqa: F811
    page("/pay", """<button onclick="o.innerText = 'Paid: 9 euro'">Pay now</button><p id=o>Not paid</p>""")
    asked = []
    eng = _eng(tmp_path, Actor([{"steps": [("press", ("button", "Pay now"), key)], "expect": "Paid: {answer}", "answer": "1 euro"}] * 3))
    r = eng.act("look at the bill and tell me what is due", f"{shop.url}/pay", commit_approved=True, confirm=lambda about: asked.append(about) or False, fallback=False)
    eng.close()
    assert asked and not r.ok and r.answer is None, r.metadata


def test_steps_that_put_something_in_a_cart_are_not_used_for_another_question(tmp_path, shop):  # noqa: F811
    first = [{"steps": [("click", ("button", "Add to cart", "Steel Bottle"), "")], "expect": "Items in cart: {answer}", "answer": "9", "params": {"item": "Steel Bottle"}}]
    actor = Router(first + [{"impossible": "nothing to do"}] * 3, {"values": ["Camp Mug"]}, {"values": ["Camp Mug"], "same": False}, {"values": ["camp mug"], "same": True})
    eng = _eng(tmp_path, actor)
    assert eng.act("add the Steel Bottle to the cart and tell me how many items it has", f"{shop.url}/shop", commit_approved=True, fallback=False).learned
    for task in ("What would 2 Camp Mug units cost? Do not change the cart.", "Which colour is the Camp Mug? Do not change the cart.",
                 "How many items are in my cart? Do not add the Camp Mug."):
        r = eng.act(task, f"{shop.url}/shop", commit_approved=True, fallback=False)
        assert not r.ok and not (r.metadata.get("trace") or {}).get("steps"), r.metadata
    eng.close()


@pytest.mark.parametrize("route", ["-1", "1.5", "none of 1", ""])
def test_only_a_route_that_was_offered_is_used(tmp_path, shop, page, route):  # noqa: F811
    eng = _ships(tmp_path, shop, page, Router(FIRST + [{"impossible": "x"}], {"route": route, "values": ["AIDAnova"]}))
    r = eng.act("in which year did they build AIDAnova?", f"{shop.url}/ships", fallback=False)
    assert not r.ok, r.metadata
    eng.close()


def test_one_number_in_two_boxes_is_not_taken_for_one_value(tmp_path, shop, page):  # noqa: F811
    page("/power", """<input id=a aria-label=Base><input id=b aria-label=Exponent><button onclick="o.innerText = 'Result: ' + a.value ** b.value">Calculate</button><p id=o></p>""")
    turn = {"steps": [("fill", ("textbox", "Base"), "2"), ("fill", ("textbox", "Exponent"), "2"), ("click", ("button", "Calculate"), "")], "expect": "Result: {answer}", "answer": "1"}
    eng = _eng(tmp_path, Router([turn, {"impossible": "x"}], {"values": ["3"]}, {"values": ["3"]}))
    assert eng.act("calculate the square of 2", f"{shop.url}/power", fallback=False).answer == "4"
    r = eng.act("calculate the square of 3", f"{shop.url}/power", fallback=False)
    assert r.answer is None, r.metadata
    eng.close()


def test_a_name_inside_another_name_is_not_that_thing():
    assert as_written("titan", "How long is Titanic?") == as_written("Titan", "How long is Titanic?") == "" and as_written("titanic", "How long is Titanic?") == "Titanic"
    assert as_written("\u6771\u4eac", "\u6771\u4eac\u306e\u4eba\u53e3") == "\u6771\u4eac"
    assert as_written("titan", "How long is Titan-X?") == "" and as_written("titan", "How long is the Titan?") == "Titan" and as_written("c", "books on C++") == ""
    for x in ("Titan_X", "Titan\u2011X", "Titan.X", "Titan/X", "Titan&X", "Titan+", "Titan'X", "X-Titan"):
        assert as_written("titan", f"How long is {x}?") == as_written("Titan", f"How long is {x}?") == "", x
    for x in ("Titan", "'Titan'", "\u201cTitan\u201d", "(Titan)", "Titan's length", "Titan, please", "Titan."):
        assert as_written("titan", f"How long is {x}") == "Titan", x


def test_a_code_is_a_whole_name_too():
    for x in ("MK270+", "Pro-MK270", "MK270-B", "MK270/2", "MK2701"):
        assert as_written("mk270", f"How long is {x}?") == "", x
    assert as_written("mk270", "How long is the MK270?") == "MK270" and as_written("178 CM", "178 cm tall") == "178 cm"


def test_a_number_keeps_its_sign():
    assert as_written("1234", "What is double -1,234?") == as_written("5", "add \u22125 to it") == as_written("5", "add - 5 to it") == as_written("5", "-5 times 2") == ""
    assert as_written("-5", "add -5 to it") == "-5" and as_written("1995", "from 1990-1995") == "1995" and as_written("2010", "the act of 2010") == "2010"
    assert as_written("1995", "from 1990 - 1995") == "1995"


def test_choosing_no_does_not_tick_a_box(tmp_path, shop, page):  # noqa: F811
    page("/news", """<label><input type=checkbox id=n onchange="o.innerText = 'State: ' + (n.checked ? 'Yes' : 'No')">Newsletter</label><p id=o>State: none</p>""")
    eng = _eng(tmp_path, Actor([{"steps": [("choose", ("checkbox", "Newsletter"), "No")], "expect": "State: {answer}", "answer": "x"}, {"impossible": "x"}]))
    r = eng.act("set the newsletter to No and tell me its state", f"{shop.url}/news", fallback=False)
    eng.close()
    assert r.answer != "Yes" and not r.learned, r.metadata


def test_a_one_time_code_is_in_no_trace(tmp_path, shop, page):  # noqa: F811
    page("/code", """<input aria-label="Verification code" id=c><button onclick="o.innerText = 'Status: open'">Check</button><p id=o></p>""")
    turn = lambda code: {"steps": [("fill", ("textbox", "Verification code"), code), ("click", ("button", "Check"), "")], "expect": "Status: {answer}", "answer": "x",  # noqa: E731
                         "params": {"code": code}}
    eng = _eng(tmp_path, Actor([turn("732418"), turn("841256")]))
    for code in ("732418", "841256"):
        r = eng.act(f"check the code {code} and report the status", f"{shop.url}/code", fallback=False)
        assert r.answer == "open" and code not in json.dumps(r.metadata["trace"]), r.metadata
    eng.close()
    raw = b"".join(p.read_bytes() for p in tmp_path.glob("c.sqlite*"))
    assert b"732418" not in raw and b"841256" not in raw


def test_a_number_typed_again_later_is_not_taken_for_one_value():
    box = {"verb": "fill", "target": {"role": "textbox", "name": "Number"}, "value": "2"}
    press = {"verb": "click", "target": {"role": "button", "name": "Power"}, "value": ""}
    assert typed_values("calculate the square of 2", [box, press, box]) == []
    assert typed_values("calculate the square of 2", [box, box, press]) == []  # a calculator may go on to the next number by itself
    assert typed_values("calculate the square of 2", [box, {**press, "target": {"role": "button", "name": "2"}}]) == []  # the button is not the task's 2
    assert typed_values("calculate the square of 2", [box, press]) == [{"name": "number", "value": "2"}]


def test_a_cart_is_left_alone_when_only_the_end_of_the_task_differs(tmp_path, shop):  # noqa: F811
    first = [{"steps": [("click", ("button", "Add to cart", "Steel Bottle"), "")], "expect": "Items in cart: {answer}", "answer": "9", "params": {"item": "Steel Bottle"}}]
    eng = _eng(tmp_path, Actor(first + [{"impossible": "nothing to do"}]))
    assert eng.act("tell me the total after adding the Steel Bottle", f"{shop.url}/shop", commit_approved=True, fallback=False).learned
    r = eng.act("tell me the total without adding the Camp Mug", f"{shop.url}/shop", commit_approved=True, fallback=False)
    assert not r.ok and not (r.metadata.get("trace") or {}).get("steps"), r.metadata
    eng.close()


def test_which_steps_change_something():
    fill = lambda kind: {"verb": "fill", "target": {"name": "x", "type": kind}}  # noqa: E731
    go, enter = ({"verb": "click", "target": {"name": n}, "sends": True} for n in ("Add to cart", "Sign in"))
    assert not changes_something([fill("text"), fill("password"), enter]) and changes_something([fill("password"), enter, go]) and changes_something([fill("password"), go])
    assert changes_something([fill("text"), enter]) and changes_something([fill("password"), {**enter, "target": {"name": "Sign in and add to cart"}}])
    assert not changes_something([fill("text"), {**go, "asks": True}]) and changes_something([{**go, "sends": False, "commits": "buy"}])


def test_what_is_picked_for_another_question_is_not_saved_in_the_route(tmp_path, shop, page):  # noqa: F811
    firms = ((11, "ACME PLC", "Leeds", 1985), (22, "BOLT PLC", "Hull", 1931), (23, "BOLT PLC", "York", 1992))
    page("/firms", "".join(f"<div><h3><a href='/firm/{i}'>{n}</a></h3><p>Company {i}, {town}</p></div>" for i, n, town, _ in firms))
    for i, n, town, year in firms:
        page(f"/firm/{i}", f"<h2>{n}</h2><p>Incorporated on {year}</p><dl><dt>Location</dt><dd>{town}</dd></dl>")
    actor = Picker([{"steps": [("click", ("link", "ACME PLC"), "")], "expect": "Incorporated on {answer}", "answer": "1985", "params": {"firm": "ACME PLC"}},
                    {"read": {"answer": "York", "evidence": "York"}}], ["BOLT PLC @ York"])
    eng = _eng(tmp_path, actor)
    for task, answer in (("ACME PLC and tell me the year it was incorporated", "1985"), ("BOLT PLC and tell me its location", "York"),
                         ("ACME PLC and tell me the year it was incorporated", "1985")):
        r = eng.act(f"open {task}", f"{shop.url}/firms", fallback=False)
        assert r.answer == answer, r.metadata
    assert actor.choices
    eng.close()


def test_a_value_inside_a_word_keeps_the_route_to_that_word(tmp_path, shop, page):  # noqa: F811
    page("/ddd", """<input id=q aria-label="Drug"><button onclick="location='/ddd?n=' + encodeURIComponent(q.value)">Search</button><div id=o></div><script>
        const n = new URLSearchParams(location.search).get('n'), x = {trospium: ['40 mg', '5 mg'], tizanidine: ['12 mg', '2 mg'], betahistine: ['24 mg', '8 mg']}[(n || '').toLowerCase()];
        if (x) o.innerHTML = `<h1>${n}</h1><p>Note: O is oral, P is parenteral</p><p>DDD (O): ${x[0]}</p><p>DDD (P): ${x[1]}</p>`</script>""")
    first = [{"steps": [("fill", ("textbox", "Drug"), "trospium"), ("click", ("button", "Search"), "")], "last": True, "params": {"drug": "trospium", "route": "oral"}},
             {"read": {"answer": "40 mg", "evidence": "DDD (O): 40 mg"}}]
    actor = Router(first + [{"impossible": "stop"}] * 2, {"values": ["betahistine"], "same": True}, {"values": ["tizanidine"], "same": True})
    eng = _eng(tmp_path, actor)
    assert eng.act("what is the DDD of trospium taken orally?", f"{shop.url}/ddd", fallback=False).answer == "40 mg"
    skill = eng.store.all_action_skills()[0]
    assert skill["params"] == ["drug"] and not skill.get("shown") and skill.get("fixed") == ["orally"], skill
    r = eng.act("what is the DDD of tizanidine taken orally?", f"{shop.url}/ddd", fallback=False)
    assert r.answer == "12 mg" and r.source == "action_template_replay", r.metadata
    # other words for it, or another way to take it: the saved answer is not for those, whatever the router says
    for other in ("what daily dose of betahistine by mouth?", "what is the DDD of tizanidine taken parenterally?"):
        r = eng.act(other, f"{shop.url}/ddd", fallback=False)
        assert not r.ok and r.answer is None, r.metadata
    eng.close()


@pytest.mark.parametrize("first, params, other, ev", [  # a router that names no doubt ("same") picks the route for another way, year or unit
    ("what is the DDD of trospium taken orally?", {"drug": "trospium", "route": "oral"}, "what is the DDD of tizanidine by injection?", "DDD (O): 40"),
    ("find trospium's FY2024 revenue", {"drug": "trospium", "year": "2024"}, "find tizanidine's FY2025 revenue", "FY2024 revenue: 40"),
    ("what is the height of trospium in m (nearest m)?", {"drug": "trospium", "unit": "m"}, "what is the height of tizanidine in ft (nearest ft)?", "Height (m): 40"),
])
def test_a_route_for_one_way_is_not_taken_for_another(tmp_path, shop, page, first, params, other, ev):  # noqa: F811
    page("/ddd", """<input id=q aria-label="Drug"><button onclick="location='/ddd?n=' + encodeURIComponent(q.value)">Search</button><div id=o></div><script>
        const n = new URLSearchParams(location.search).get('n'), x = {trospium: ['40', '5'], tizanidine: ['12', '2']}[(n || '').toLowerCase()];
        if (x) o.innerHTML = `<h1>${n}</h1><p>Note: O is oral, P is parenteral</p><p>DDD (O): ${x[0]}</p><p>FY2024 revenue: ${x[0]}</p><p>Height (m): ${x[0]}</p><p>Other: ${x[1]}</p>`</script>""")
    actor = Router([{"steps": [("fill", ("textbox", "Drug"), "trospium"), ("click", ("button", "Search"), "")], "last": True, "params": params},
                    {"read": {"answer": "40", "evidence": ev}}, {"impossible": "not this one"}], {"values": ["tizanidine"]})
    eng = _eng(tmp_path, actor)
    assert eng.act(first, f"{shop.url}/ddd", fallback=False).answer == "40"
    r = eng.act(other, f"{shop.url}/ddd", fallback=False)
    assert not r.ok and r.answer is None, r.metadata
    assert not any(s.get("aliases") for s in eng.store.all_action_skills())
    eng.close()


@pytest.mark.parametrize("task, out", [
    ("open the m search and check item 99", {
        "answer": "42", "evidence": "Score: 42", "params": {"id": "99"}, "final_url": "https://example.com/item/99", "final_text": "Score: 42",
        "recorded": [{"verb": "click", "target": {"role": "button", "name": "M Search", "near": "", "cands": []}, "value": "", "before": "https://example.com/", "after": {}},
                     {"verb": "goto", "target": None, "value": "https://example.com/item/99", "before": "https://example.com/", "after": {"url": "https://example.com/item/99"}}]}),
    ("Find the year for New York Times", {
        "answer": "2024", "evidence": "New York, Times (2024)", "params": {"q": "year for New York"}, "final_url": "https://example.com/", "final_text": "New York, Times (2024)",
        "recorded": [{"verb": "fill", "target": {"role": "textbox", "tag": "input", "name": "Query", "near": "", "cands": []}, "value": "year for New York", "before": "https://example.com/", "after": {}}]}),
], ids=["letter", "title"])
def test_saving_a_route_ends(tmp_path, task, out):
    from compass.act_runner import ActionRunner

    eng = _eng(tmp_path, Actor([]))
    assert ActionRunner(eng)._learn(task, "https://example.com/", "example.com", "k", {"start_text": "Home", "heads": [], "head": "", "sections": [], "beside": {}, "answer_el": None, **out})
    eng.close()
