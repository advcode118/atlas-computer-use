"""Saved routes: every one on a site can be found again, and any can be listed and deleted."""
from __future__ import annotations

import pytest

from compass import cli
from compass.actions import likeliest
from compass.store import CompassStore


def _route(i, summary, site="shop.test", params=()):
    return {"skill_id": f"act_{i}", "site": site, "start_url": "https://shop.test/", "summary": summary, "params": list(params), "steps": [{"verb": "click"}], "answer": {}}


@pytest.fixture
def store(tmp_path):
    s = CompassStore(tmp_path / "c.sqlite")
    yield s
    s.close()


def test_a_new_route_is_found_on_a_site_with_many_older_ones(store):
    for i in range(40):
        store.save_action_skill(_route(i, f"open page number {i}"))
        store.mark_action_skill(f"act_{i}", True)
    store.save_action_skill(_route("new", "find the price of {product}", params=["product"]))
    assert "act_new" in [r["skill_id"] for r in store.action_skills_for_site("shop.test")]


def test_the_routes_a_model_chooses_from_are_the_ones_about_the_same_thing():
    routes = [_route(i, f"add {{product}} to basket {i}") for i in range(20)] + [
        _route("ship", "tell me the shipping cost to {country}"), {**_route("said", "x {country}"), "aliases": ["what does delivery to {country} cost"]}]
    got = [r["skill_id"] for r in likeliest(routes, "how much is the shipping cost for Norway at https://shop.test/basket", 3)]
    assert got[0] == "act_ship" and "act_said" in got and len(got) == 3
    assert [r["skill_id"] for r in likeliest(routes[:3], "nothing alike", 8)] == ["act_0", "act_1", "act_2"]  # else as they came


def test_routes_are_listed_and_forgotten(store, tmp_path, capsys):
    db = str(tmp_path / "c.sqlite")
    store.save_action_skill(_route(1, "one"))
    store.save_action_skill(_route(2, "two"))
    store.save_action_skill(_route(3, "three", site="other.test"))
    store.save_action_pointer("key", "act_1", {})
    cli.main(["skills", "--db", db])
    assert "act_1  [shop.test]" in capsys.readouterr().out
    cli.main(["forget", "act_1", "--db", db])
    assert store.load_action_skill("act_1") is None and store.load_action_pointer("key") is None and store.load_action_skill("act_2")
    cli.main(["forget", "--site", "shop.test", "--db", db])
    assert [r["skill_id"] for r in store.all_action_skills()] == ["act_3"]
    for bad in (["forget", "act_1"], ["forget"], ["forget", "act_3", "--site", "other.test"]):
        with pytest.raises(SystemExit):
            cli.main([*bad, "--db", db])
    assert store.load_action_skill("act_3")
