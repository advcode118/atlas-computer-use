"""A saved route whose steps are fixed to another thing ("UK Pound") still shows an open model the way: it says what changes, and the rest is done without it."""
from __future__ import annotations

import json

import pytest

from benchmarks.actions_v1 import fixture
from compass import Compass
from compass.act_runner import _new_text, _only_routes
from tests.test_compass_keep_facts import OPEN, Notes

pytestmark = pytest.mark.filterwarnings("ignore")
RATES = {"UK Pound": 2, "Canadian Dollar": 3}
FORM = """<h1>%s</h1><input id=a aria-label=Amount><button onclick="o.textContent = 'Comes to: ' + a.value * %d + '.50'">Work out</button><p id=o></p>"""
FIRST = [{"steps": [("click", ("link", "UK Pound"), "")]}, {"steps": [("fill", ("textbox", "Amount"), "100"), ("click", ("button", "Work out"), "")], "params": {"amount": "100", "currency": "UK"}},
         {"done": True, "answer": "200.50", "evidence": "Comes to: 200.50"}]


class Router(Notes):
    use = None

    def __call__(self, **kw):
        if kw.get("tag") != "act_route":
            reply = super().__call__(**kw)
            return {**reply, "json": {**reply["json"], "proven": True}} if kw.get("tag") == "act_read" else reply
        self.form, self.routes = kw["json_schema"], json.loads(kw["messages"][-1]["content"])["routes"]
        return {"json": {"use": self.use}, "text": "", "usd": 0.001, "attempts": 1}


@pytest.fixture
def learned(tmp_path, monkeypatch):
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/rates", ("Rates", "<h1>Rates</h1>" + "".join(f"<a href='/rates/{n}'>{k}</a> " for n, k in enumerate(RATES))))
    for n, (k, rate) in enumerate(RATES.items()):
        monkeypatch.setitem(fixture.EXTRA_PAGES, f"/rates/{n}", (k, FORM % (k, rate)))
    fx, actor = fixture.ShopFixture(), Router(FIRST)
    eng = Compass(db_path=tmp_path / "c.sqlite", complete=actor, model=OPEN)
    r = eng.act("what do 100 UK pounds come to?", f"{fx.url}/rates", fallback=False)
    assert r.answer == "200.50" and r.learned, r.reason
    yield eng, actor, f"{fx.url}/rates"
    eng.close()
    fx.close()


@pytest.mark.parametrize("steps", [["Canadian Dollar", "400", ""], ['click link "Canadian Dollar"', "", 'click button "Work out" near "Amount"'],
                                   ['click link "Canadian Dollar"', 'fill textbox "Amount" = "400"', ""]])
def test_a_route_for_another_thing_is_followed_with_what_the_model_changes(learned, steps):
    eng, actor, url = learned
    actor.use = {"like": "1", "steps": steps, "params": ["amount=400", "currency=Canadian"], "whole": True}
    actor.turns += [{"read": {"answer": "1200.50", "evidence": "Comes to: 1200.50"}}]
    before = actor.calls
    r = eng.act("what do 400 Canadian dollars come to?", url, fallback=False)
    assert r.answer == "1200.50" and r.source == "action_like" and actor.calls == before, (r.reason, r.metadata)


def test_a_route_good_for_its_own_task_alone_cannot_be_named_as_fitting(learned):
    eng, actor, url = learned
    actor.turns += [{"impossible": "x"}] * 2
    eng.act("what do 400 Canadian dollars come to?", url, fallback=False)
    assert ["params" in r for r in actor.routes] == [False] and "route" not in json.dumps(actor.form)
    assert _only_routes(["2"])["properties"]["use"]["anyOf"][1]["properties"]["route"] == {"type": "string", "enum": ["2"]}


def test_what_a_step_becomes():
    fill = {"verb": "fill", "target": {"role": "textbox", "name": "Amount"}, "value": "{amount}"}
    assert _new_text(fill, "", {}) == "" and _new_text(fill, "", {"amount": "4"}) == "4" and _new_text(fill, "?", {"amount": "4"}) == "?" and _new_text(fill, 'fill textbox "Amount" = "5"', {"amount": "4"}) == "5"
    assert _new_text({"verb": "click", "target": {"role": "link", "name": "Click here"}}, "Click there", {}) == "Click there"
