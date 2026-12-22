"""One task for many things: the first finds the way, the others go it side by side with no model; nothing is ever sent."""
from __future__ import annotations

import pytest

from compass import cli
from compass.each import tasks_for
from tests.test_compass_actions import Actor, _eng, _mcp_call
from tests.test_compass_several import _go, page, shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")
PRICES = {"Kettle": "$31.00", "Toaster": "$22.50", "Blue Lamp": "$9.99", "Mixer": "$60.00"}
SAY = "open the page of {product} and tell me its price"


@pytest.fixture
def goods(page):  # noqa: F811
    page("/goods", "<h1>Goods</h1>" + "".join(f"<p><a href='/g/{k.replace(' ', '-')}'>{k}</a></p>" for k in PRICES))
    for k, v in PRICES.items():
        page(f"/g/{k.replace(' ', '-')}", f"<h1>{k}</h1><p>Price: {v}</p><form method=post action=/buy><button>Buy now</button></form>")


def first(name="Kettle", **more):
    return [{"steps": [("click", ("link", name), "")], "last": True}, {"done": True, "answer": PRICES[name], "evidence": f"Price: {PRICES[name]}", **more}]


def test_the_first_finds_the_way_for_the_others(tmp_path, shop, goods):  # noqa: F811
    eng = _eng(tmp_path, Actor(first()))  # the model does not say that the product is a value: the caller did
    got = eng.act_each(f"On {shop.url}/goods {SAY}", [*PRICES, "kettle"], f"{shop.url}/goods")
    assert [(r.metadata["thing"], r.answer) for r in got] == list(PRICES.items())  # once each, in order
    assert got[0].model_calls and not any(r.model_calls for r in got[1:])
    eng.close()


def test_one_that_is_not_there_does_not_stop_the_others(tmp_path, shop, goods):  # noqa: F811
    eng = _eng(tmp_path, Actor(first()))
    assert eng.act_each(SAY, ["Kettle"], f"{shop.url}/goods")[0].ok
    got = eng.act_each(SAY, ["Toaster", "Wardrobe", "Mixer"], f"{shop.url}/goods", saved_only=True)
    assert [r.answer for r in got] == ["$22.50", None, "$60.00"] and sum(r.model_calls for r in got) == 0
    assert "saved route" in got[1].reason
    late = eng.act_each(SAY, ["Toaster", "Mixer"], f"{shop.url}/goods", saved_only=True, total_s=1)
    assert [r.status for r in late] == ["skipped", "skipped"]
    eng.close()


def test_nothing_is_sent_for_a_whole_list(tmp_path, shop, goods):  # noqa: F811
    eng = _eng(tmp_path, Actor([{"steps": [("click", ("link", "Kettle"), "")], "last": True}, {"steps": [("click", ("button", "Buy now"), "")]}] * 3))
    got = eng.act_each("open {product} and get one", ["Kettle", "Toaster"], f"{shop.url}/goods")
    assert not any(r.ok for r in got) and all(r.status == "approval_required" for r in got), [(r.status, r.reason) for r in got]
    with pytest.raises(TypeError):
        eng.act_each(SAY, ["Kettle"], f"{shop.url}/goods", commit_approved=True)
    eng.close()


def test_the_tasks_that_are_made():
    got = tasks_for("On https://x.org/s?q={city} find {city}, {country}", "https://x.org/s?q={city}", [{"city": "S\u00e3o Paulo", "country": "Brazil"}])
    assert got[0][2:] == ("On https://x.org/s?q=S%C3%A3o%20Paulo find S\u00e3o Paulo, Brazil", "https://x.org/s?q=S%C3%A3o%20Paulo")
    for task, url, things in (("the price", "", ["a"]), (SAY, "", []), (SAY, "", [""]), (SAY, "https://x.org/{other}", ["a"]), (SAY, "", [{"b": 1}]), (SAY, "", range(201))):
        with pytest.raises(ValueError):
            tasks_for(task, url, things)


def test_an_agent_does_one_and_gets_the_rest_in_one_call(tmp_path, shop, goods):  # noqa: F811
    call, store = _mcp_call(tmp_path)
    url = f"{shop.url}/goods"
    out = call("act_each", task=SAY, things=["Toaster", "Mixer"], start_url=url)
    assert not out["ok"] and "act_start" in out["hint"], out
    sid = call("act_start", task=SAY.replace("{product}", "Kettle"), start_url=url)
    el = next(line for line in sid["page"].split("\n") if '"Kettle"' in line)
    call("act_step", session_id=sid["session_id"], steps=[{"verb": "click", "el": int(el[1:el.index("]")]), "value": ""}])
    assert call("act_done", session_id=sid["session_id"], answer="$31.00", evidence="Price: $31.00", params=[{"name": "product", "value": "Kettle"}])["ok"]
    out = call("act_each", task=SAY, things=["Toaster", "Blue Lamp", "Mixer"], start_url=url)
    assert out["ok"] and [(r["thing"], r["answer"]) for r in out["rows"]] == [(k, PRICES[k]) for k in ("Toaster", "Blue Lamp", "Mixer")], out
    store.close()


def test_the_command_line(tmp_path, shop, goods, capsys):  # noqa: F811
    eng = _eng(tmp_path, Actor(first()))
    eng.act_each(SAY, ["Kettle"], f"{shop.url}/goods")
    db = str(eng.store.path)
    eng.close()
    with pytest.raises(SystemExit) as end:
        cli.main(["act", SAY, "--url", f"{shop.url}/goods", "--each", "Toaster", "--each", "Mixer", "--db", db])
    assert end.value.code == 0 and capsys.readouterr().out == "Toaster\t$22.50\nMixer\t$60.00\n"
    with pytest.raises(SystemExit) as end:
        cli.main(["act", SAY, "--each", "Toaster", "--allow-sends", "--db", db])
    assert end.value.code == 2
