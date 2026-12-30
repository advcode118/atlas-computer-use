"""The saved routes are named to the agent when it connects, and one it picks wrongly costs it nothing."""
from __future__ import annotations

import asyncio
import re

import pytest

from compass.act_agent import AgentActions
from compass.mcp_server import ROUTES, build_mcp, saved_ways
from tests.test_compass_actions import Actor, _eng
from tests.test_compass_several import page, shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")


def _route(n, site="shop.test", steps=None, summary="Find the price\n of {thing}"):
    return {"skill_id": f"act_{n}", "site": site, "summary": summary, "start_url": f"https://{site}/", "params": ["thing"],
            "steps": steps or [{"verb": "fill", "value": "{thing}", "target": {"name": "Search", "type": "text"}}]}


def test_the_saved_ways_are_named_to_the_agent(tmp_path):
    store = _eng(tmp_path, Actor([])).store
    assert saved_ways(store) == ("", set())
    press = {"verb": "click", "target": {"name": "Calculate"}, "sends": True}
    for r in (_route("reads"), _route("sends", steps=[press]), _route("mine", site="shop.test#me"), _route("broken"),
              _route("buys", steps=[{**press, "commits": "Buy"}])):
        store.save_action_skill(r)
    for _ in range(2):
        store.mark_action_skill("act_broken", False)
    told, ids = saved_ways(store)
    assert "act_reads shop.test: Find the price of {thing}" in told and "act_sends shop.test (allow_sends): " in told, told
    assert not any(x in told for x in ("act_mine", "act_broken", "act_buys")), told
    assert ids == {"act_reads", "act_sends"}
    tools = [asyncio.run(build_mcp(None, store, list_routes=on).list_tools()) for on in (True, False)]
    assert tools[0][-1].name == "act_start" and tools[0][-1].description.endswith(told) and "act_reads" not in tools[1][-1].description
    for _ in range(3):
        store.mark_action_skill("act_reads", True)
    for n in range(ROUTES + 5):
        store.save_action_skill(_route(n))
    told, ids = saved_ways(store)
    assert told.count("\nact_") == ROUTES and "act_reads " in told and f"act_{ROUTES + 4} " in told and "act_0 " not in told, told  # used often, or new


def test_a_way_that_does_not_fit_costs_no_turn(tmp_path, shop, page):  # noqa: F811
    page("/loan", "<title>Loan</title><h1>Loan</h1><p>Monthly payment: $426.13</p>")
    acts = AgentActions(_eng(tmp_path, Actor([])))
    for sid in ("act_gone", "act_1"):
        acts.eng.store.save_action_skill(_route(1, site="127.0.0.1"))
        out = acts.start("Tell me the monthly payment on the loan page", f"{shop.url}/loan", skill_id=sid, values={"thing": "a car"})
        assert out["status"] == "driving" and "426.13" in out["page"] and "not used" in out["note"], out
        acts.close(out["session_id"])
    acts.eng.store.save_action_skill(_route(2, site="127.0.0.1", steps=[{"verb": "click", "target": {"name": "Send"}, "sends": True}]))
    out = acts.start("Tell me the monthly payment on the loan page", f"{shop.url}/loan", allow_sends=True, skill_id="act_2", values={"thing": "a car"})
    assert out["status"] == "error", out  # nothing else is done in place of a route that sends


@pytest.mark.parametrize("listed",[True,False])
def test_a_route_the_agent_passed_over_is_not_guessed(tmp_path, shop, page, listed):  # noqa: F811
    """"which mass has 400 joules at 5 m/s" was answered with the joules of 400 kg at 5 m/s."""
    page("/energy", """<title>Kinetic energy</title><h1>Kinetic energy</h1><label>Mass <input id=m></label><label>Velocity <input id=v></label>
        <button type=button onclick="out.textContent='Energy: '+m.value*v.value*v.value/2+' J'">Calculate</button><p id=out></p>""")
    at = f"{shop.url}/energy"
    acts = AgentActions(_eng(tmp_path, Actor([])))
    one = acts.start("Use the calculator: what is the kinetic energy of 4 kg at 6 m/s?", at, values={"mass": "4", "velocity": "6"})
    acts.step(one["session_id"], [{"verb": "fill", "el": _el(one, "Mass"), "value": "4"}, {"verb": "fill", "el": _el(one, "Velocity"), "value": "6"},
                                  {"verb": "click", "el": _el(one, "Calculate"), "value": ""}])
    assert acts.done(one["session_id"], "72 J", "Energy: 72 J")["learned"]
    sid = acts.eng.store.all_action_skills()[0]["skill_id"]
    if listed:
        acts.listed = {sid}
    got = acts.start("How much kinetic energy do 50 kg have at 8 m/s?", at, skill_id=sid, values={"mass": "50", "velocity": "8"})
    assert got["status"] == "verified" and got["answer"] == "1600 J" and "50 kg at 8 m/s" in got["answers"], got
    other = acts.start("Use the calculator: which mass has a kinetic energy of 400 joules at 5 m/s?", at, values={"energy": "400", "velocity": "5"})
    assert other["status"] == "driving" and "answer" not in other, other
    acts.close(other["session_id"])


def _el(out, name):
    return int(re.search(rf'\[(\d+)\] \w+ "{name}"', out["page"])[1])
