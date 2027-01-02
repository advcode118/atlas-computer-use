"""Only the second highest of a whole list: chosen by code, on repeats without a model, and the rule looked at once more.
A route once gave the highest where the second highest was asked for, for `pick` had no way to say it."""
import pytest

from compass import choose
from compass.engine import Compass
from compass.fields import makes, other_make
from tests.test_compass_choose import pick, priced
from tests.test_compass_keep_facts import OPEN, Notes
from tests.test_compass_long_lists import paged, said
from tests.test_compass_several import _go, page, shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")
SECOND = "find the thing with the second highest price of all and give its name and price"
ROWS = priced("$30.00", "$25.50", "$41.00", "$19.99", "$22.00", "$8.00")


def test_only_the_one_in_its_place():
    rows = [["a", "4"], ["b", "9"], ["c", "7"], ["d", ""], ["e", "1"], ["f", "1"]]
    left = lambda how, value, top=1: [r[0] for r in choose.choose(rows, ["name", "n"], [pick(how, value, by="n")], top)[1]]  # noqa: E731
    assert left("highest", "2") == ["c"] and left("highest", "3") == ["a"] and left("highest", "1") == left("highest", "") == ["b"]
    for how, value, top in (("lowest", "2", 1), ("lowest", "1", 2), ("highest", "4", 1), ("highest", "9", 1), ("highest", "2", 2)):
        if (how, value, top) == ("lowest", "1", 2):
            assert left(how, value, top) == ["e", "f"]
            continue
        with pytest.raises(ValueError):
            left(how, value, top)


def test_a_limit_first_and_then_the_place():
    rows = [["a", "4"], ["b", "9"], ["c", "7"]]
    assert choose.choose(rows, ["name", "n"], [pick("highest", "2", by="n"), pick("less than", "9", by="n")], 1)[1] == [["a", "4"]]


@pytest.mark.parametrize("task, want", [("the second-highest peak", {2}), ("the 3rd oldest", {3}), ("who was the runner-up?", {2}), ("the highest", set()),
                                        ("the 1st of them", set()), ("sort by seconds", set()), ("the 21st", {21})])
def test_the_places_that_a_task_names(task, want):
    assert choose.places(task) == want


def _eng(tmp_path, *turns, faults=()):
    actor = Notes(list(turns))
    actor.faults = faults
    return Compass(db_path=tmp_path / "c.sqlite", complete=actor, model=OPEN), actor


def _table(value, how="highest"):
    return {"done": True, "table": {**said(ROWS[:3], "Next", 1), "pick": [pick(how, value)]}}


def test_the_second_highest_and_again_without_a_model_when_prices_have_changed(tmp_path, shop, page):  # noqa: F811
    paged(page, "/l", ROWS[:3], ROWS[3:])
    eng, actor = _eng(tmp_path, _table("2"))
    r = _go(eng, shop, "/l-1", SECOND)
    assert r.answer == "name: Thing 01\nprice: $30.00" and r.learned and "only the one in place 2" in actor.claim, r.reason
    now = priced("$30.00", "$55.50", "$41.00", "$19.99")
    paged(page, "/l", now[:3], now[3:])
    r = _go(eng, shop, "/l-1", SECOND)
    assert (r.answer, r.model_calls) == ("name: Thing 03\nprice: $41.00", 0), r.reason
    now = priced("$30.00", "$41.00", "$41.00", "$19.99")  # two share the first place: which is second?
    paged(page, "/l", now[:3], now[3:])
    r = _go(eng, shop, "/l-1", SECOND)
    assert not r.ok or r.model_calls, r.answer
    eng.close()


@pytest.mark.parametrize("first, value, then", [("highest", "", "second highest"), ("second highest", "2", "highest"), ("second highest", "2", "third highest")])
def test_a_route_for_one_place_gives_no_answer_for_another(tmp_path, shop, page, first, value, then):  # noqa: F811
    paged(page, "/l", ROWS[:3], ROWS[3:])
    say = "find the thing with the {} price of all and give its name and price"
    eng, actor = _eng(tmp_path, _table(value))
    assert _go(eng, shop, "/l-1", say.format(first)).learned
    actor.turns = [{"impossible": "x"}] * 4
    r = _go(eng, shop, "/l-1", say.format(then))
    assert not r.ok, (r.answer, r.source)
    eng.close()


def test_a_rule_that_is_not_what_was_asked_is_told(tmp_path, shop, page):  # noqa: F811
    paged(page, "/l", ROWS[:3], ROWS[3:])
    eng, actor = _eng(tmp_path, _table(""), {"steps": [("goto", None, f"{shop.url}/l-1")]}, _table("2"), faults=("the task wants the second highest, the rule gives the first",))
    r = _go(eng, shop, "/l-1", SECOND)
    assert r.answer == "name: Thing 01\nprice: $30.00" and actor.checked > 1 and any("the rule gives the first" in s for s in actor.seen), (r.reason, r.answer)
    eng.close()


def test_a_unit_that_is_a_value_of_its_own_is_no_other_make():
    """The guard against pounds for dollars had no task to look at on a replay, and now that it has, "36 inches" is no stranger to "7 furlongs"."""
    was = makes(["{n}", "{unit}"], {"n": "7", "unit": "furlongs"}, "convert 7 furlongs to feet")
    assert not other_make(was, {"n": "36", "unit": "inches"}, "convert 36 inches to feet")
    assert other_make(was, {"n": "36", "unit": "feet"}, "convert 36 inches to feet") == "n"  # the unit that the steps use is another one
    assert other_make(makes(["{n}"], {"n": "20"}, "under $20"), {"n": "30"}, "under 30 kg") == "n"
