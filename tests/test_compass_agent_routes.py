"""A saved route is followed for another thing only when the page, its heading or its address says it is that one's."""
from __future__ import annotations

from pathlib import Path

import pytest

from compass import told
from compass.act_agent import AgentActions, as_said, typed_values
from compass.spend import SpendLedger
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
    out = acts.start("Look up the city Bergen and say how large its area is", at("/find"), values={"city": "Bergen"})
    assert out["status"] == "driving" and out["saved_routes"][0]["params"] == ["city"] and "City" in out["page"], out
    assert set(out["saved_routes"][0]) == {"skill_id", "task", "params", "steps"}, out
    acts.start("Look up the city Bergen and say how large its area is", at("/find"), values={"city": "Bergen"}, skill_id=out["saved_routes"][0]["skill_id"])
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
