"""A reworded task finds its saved route, another question at its end is read anew, and open models are asked in a form they answer."""
from __future__ import annotations

import copy
import json

import httpx
import pytest

from compass import open_models, spend
from compass.act_runner import READ_SCHEMA, ROUTE_SCHEMA, _in_the_form
from compass.engine import Compass
from compass.values import as_written, typed_values
from test_compass_actions import Actor, _eng
from test_compass_reuse import page, shop  # noqa: F401 - the fixtures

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
        return {"json": {"use": {"route": "route 1", **self.uses.pop(0)}}, "text": "", "usd": 0.001, "attempts": 1}


def _ships(tmp_path, shop, page, actor):  # noqa: F811
    page("/ships", SHIPS)
    eng = _eng(tmp_path, actor)
    r = eng.act("find the ship Costa Smeralda and tell me its length", f"{shop.url}/ships", fallback=False)
    assert r.ok and r.answer == "336 m" and r.learned, r.metadata
    return eng


@pytest.mark.parametrize("value", ["AIDAnova", "aidanova", "ship=AIDAnova"])
def test_a_value_copied_a_little_differently_is_still_the_one_in_the_task(tmp_path, shop, page, value):  # noqa: F811
    actor = Router(list(FIRST), {"values": [value], "same": True})
    eng = _ships(tmp_path, shop, page, actor)
    r = eng.act("how long is AIDAnova, please?", f"{shop.url}/ships", fallback=False)
    assert r.answer == "337 m" and r.source == "action_routed_replay" and actor.calls == 1, r.metadata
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


def test_a_result_that_the_page_does_not_prove_is_none():
    said = {"seen": "another ship", "result": {"answer": "337 m", "evidence": "Length: 337 m"}}
    assert open_models.understood("read", {"json": {**said, "proven": False}, "usd": 1})["json"] == {"result": None}
    assert open_models.understood("read", {"json": {**said, "proven": True}})["json"] == {"result": said["result"]}
    assert open_models.understood("read", {"json": None}) == {"json": None}


@pytest.mark.parametrize("model", [OPEN, "gpt-6.2-sol"])
def test_only_open_models_are_asked_in_that_form(tmp_path, shop, page, model):  # noqa: F811
    actor, asked = Actor(list(FIRST)), []

    def complete(**kw):
        asked.append((kw["tag"], kw["system"], json.dumps(kw["json_schema"])))
        return actor(**kw)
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


def test_an_answer_in_the_form_the_task_asks_for(tmp_path, shop, page):  # noqa: F811
    """"29/2010" was refused three times beside the line "Number 29 of 2010"."""
    page("/act", "<h1>Dog Breeding Act</h1><p>Number 29 of 2010</p>")
    said = {"done": True, "answer": "29/2010", "evidence": "Number 29 of 2010"}
    for task, ok in (("give the number of the act as number/year", True), ("what is the number of the act?", False)):
        eng = Compass(db_path=tmp_path / f"{ok}.sqlite", complete=Actor([said] * 6))
        r = eng.act(task, f"{shop.url}/act", fallback=False)
        eng.close()
        assert r.ok == ok and r.answer == ("29/2010" if ok else None), r.metadata
    assert not any(_in_the_form(a, e, "as number/year") for a, e in (("2010/29", "Number 29 of 2010"), ("29/2010", "Number 29 of 2010, page 3"), ("1/5", "1.5 of it")))
    assert not _in_the_form("29/2010", "Number 29 of 2010", "see https://a.example/b/c")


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
