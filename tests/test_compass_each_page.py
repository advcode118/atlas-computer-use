"""A list whose answers all stand on its start page: the page is opened once, and every answer is held to the same checks as before."""
from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from compass import act_runner, each
from compass.act_runner import SharedPage
from compass.engine import CompassResult
from tests.test_compass_actions import Actor, _eng
from tests.test_compass_several import page, shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")
STOCK = {"Kettle": ("$31.00", "12"), "Toaster": ("$22.50", "7"), "Blue Lamp": ("$9.99", "0"), "Mixer": ("$60.00", "3"), "Whisk": ("$4.25", "41")}
SAY = "in the price list, what is the price of {product}"


def table(rows=STOCK, head=("Product", "Price", "Left"), extra=""):
    cells = lambda xs, tag="td": "<tr>" + "".join(f"<{tag}>{x}</{tag}>" for x in xs) + "</tr>"  # noqa: E731
    return f"<h1>Price list</h1><table>{cells(head, 'th')}{''.join(cells((k, *v)) for k, v in rows.items())}</table>{extra}"


def reads(name="Kettle", rows=STOCK):
    return {"done": True, "answer": rows[name][0], "evidence": f"{name} {rows[name][0]} {rows[name][1]}", "params": {"product": name}}


@pytest.fixture
def opened(monkeypatch):
    """The addresses opened in a tab, in order."""
    seen, real = [], act_runner.Tab

    class Counted(real):
        def __init__(self, web, url, **kw):
            seen.append(url)
            super().__init__(web, url, **kw)
    monkeypatch.setattr(act_runner, "Tab", Counted)
    return seen


def prices(got):
    return [r.answer for r in got]


def test_the_page_is_opened_once_for_the_whole_list(tmp_path, shop, page, opened):  # noqa: F811
    page("/list", table())
    eng, url = _eng(tmp_path, Actor([reads()])), f"{shop.url}/list"
    got = eng.act_each(SAY, list(STOCK), url)
    assert prices(got) == [v[0] for v in STOCK.values()] and all(r.ok for r in got) and sum(r.model_calls for r in got) == 1
    assert len(opened) == 1
    again = eng.act_each(SAY, [*reversed(STOCK)], url)
    assert prices(again) == [v[0] for v in reversed(STOCK.values())] and not any(r.model_calls for r in again)
    assert len(opened) == 2, "a later call looks at the page anew"
    assert [r.metadata["thing"] for r in again] == [*reversed(STOCK)] and all(r.evidence[0].url == url for r in again)
    eng.close()


def test_a_later_call_sees_what_the_page_says_then(tmp_path, shop, page):  # noqa: F811
    page("/list", table())
    eng, url = _eng(tmp_path, Actor([reads()])), f"{shop.url}/list"
    assert all(r.ok for r in eng.act_each(SAY, list(STOCK), url))
    now = {k: ("$" + str(n) + ".10", v[1]) for n, (k, v) in enumerate(reversed(STOCK.items()), 70)}  # other prices, another order
    page("/list", table(now))
    got = eng.act_each(SAY, list(STOCK), url, saved_only=True)
    assert prices(got) == [now[k][0] for k in STOCK]
    eng.close()


def test_one_that_is_not_on_the_page_gets_no_answer_and_the_others_do(tmp_path, shop, page):  # noqa: F811
    page("/list", table())
    eng, url = _eng(tmp_path, Actor([reads()])), f"{shop.url}/list"
    assert eng.act_each(SAY, ["Kettle"], url)[0].ok
    got = eng.act_each(SAY, ["Toaster", "Wardrobe", "Mixer", "Whisk", "Blue Lamp"], url, saved_only=True)
    assert prices(got) == ["$22.50", None, "$60.00", "$4.25", "$9.99"]
    eng.close()


def test_what_comes_late_is_still_waited_for(tmp_path, shop, page):  # noqa: F811
    page("/list", table())
    eng, url = _eng(tmp_path, Actor([reads()])), f"{shop.url}/list"
    assert eng.act_each(SAY, ["Kettle"], url)[0].ok
    few, late = {k: STOCK[k] for k in ("Kettle", "Toaster")}, "<tr><td>Mixer</td><td>$60.00</td><td>3</td></tr>"
    page("/list", table(few, extra=f"<script>setTimeout(() => document.querySelector('table').tBodies[0].insertAdjacentHTML('beforeend', '{late}'), 1300)</script>"))
    assert prices(eng.act_each(SAY, ["Kettle", "Toaster", "Mixer"], url, saved_only=True)) == ["$31.00", "$22.50", "$60.00"]
    eng.close()


def test_a_way_with_a_click_opens_a_page_for_each(tmp_path, shop, page, opened):  # noqa: F811
    page("/goods", "".join(f"<p><a href='/g/{k.replace(' ', '-')}'>{k}</a></p>" for k in STOCK))
    for k, v in STOCK.items():
        page(f"/g/{k.replace(' ', '-')}", f"<h1>{k}</h1><p>Price: {v[0]}</p>")
    eng = _eng(tmp_path, Actor([{"steps": [("click", ("link", "Kettle"), "")], "last": True}, {"done": True, "answer": "$31.00", "evidence": "Price: $31.00"}]))
    got = eng.act_each("open the page of {product} and tell me its price", list(STOCK), f"{shop.url}/goods")
    assert prices(got) == [v[0] for v in STOCK.values()] and len(opened) == len(STOCK)
    eng.close()


def test_an_address_for_each_thing_is_opened_for_each(tmp_path, shop, page, opened):  # noqa: F811
    for k, v in STOCK.items():
        page(f"/p/{k.replace(' ', '%20')}", f"<h1>{k}</h1><p>Price: {v[0]}</p>")
        page(f"/p/{k}", f"<h1>{k}</h1><p>Price: {v[0]}</p>")
    things = [k for k in STOCK if " " not in k]
    eng = _eng(tmp_path, Actor([{"done": True, "answer": "$31.00", "evidence": "Price: $31.00", "params": {"product": "Kettle"}}] + [
        {"done": True, "answer": STOCK[k][0], "evidence": f"Price: {STOCK[k][0]}", "params": {"product": k}} for k in things[1:]]))
    got = eng.act_each("the price of {product}", things, shop.url + "/p/{product}", at_once=1)
    assert prices(got) == [STOCK[k][0] for k in things] and len(set(opened)) == len(things)
    eng.close()


def test_a_page_that_was_open_too_long_is_opened_again(tmp_path, shop, page, opened, monkeypatch):  # noqa: F811
    page("/list", table())
    monkeypatch.setattr(SharedPage, "KEEP_S", 0.0)
    eng = _eng(tmp_path, Actor([reads()]))
    assert prices(eng.act_each(SAY, list(STOCK), f"{shop.url}/list")) == [v[0] for v in STOCK.values()] and len(opened) == len(STOCK)
    eng.close()


def test_when_each_needs_the_model_again_they_go_side_by_side(tmp_path, monkeypatch):
    """The first of them needed the model although its page can be kept: the next three are not left to wait for each other."""
    three = threading.Barrier(3, timeout=5.0)

    def run(self, task, url, *, given, page, **kw):  # noqa: F811
        if given["product"] in ("Toaster", "Blue Lamp", "Mixer"):
            three.wait()
        page.tab = SimpleNamespace(start_url=url, close=lambda: None, web=SimpleNamespace(close=lambda: None))
        return CompassResult(status="verified", answer=STOCK[given["product"]][0], source="action_repair", model_calls=1)

    monkeypatch.setattr(each, "_saved_route", lambda *_a: {"steps": []})
    monkeypatch.setattr(act_runner.ActionRunner, "run", run)
    eng = _eng(tmp_path, Actor([]))
    got = eng.act_each(SAY, list(STOCK), "https://example.test/list")
    assert prices(got) == [v[0] for v in STOCK.values()] and all(r.ok for r in got)
    eng.close()


def test_a_page_that_goes_away_is_opened_again(tmp_path, shop, page, opened, monkeypatch):  # noqa: F811
    page("/list", table())
    kept = SharedPage.keep

    def keep(self, tab, *a):
        kept(self, tab, *a)
        tab.session.close()
    monkeypatch.setattr(SharedPage, "keep", keep)
    eng = _eng(tmp_path, Actor([reads()]))
    got = eng.act_each(SAY, list(STOCK), f"{shop.url}/list")
    assert prices(got) == [v[0] for v in STOCK.values()] and len(opened) > 1
    eng.close()


def test_every_tab_is_closed_in_the_end(tmp_path, shop, page, monkeypatch):  # noqa: F811
    page("/list", table())
    tabs, real = [], act_runner.Tab.close
    kept = SharedPage.keep
    monkeypatch.setattr(SharedPage, "keep", lambda self, tab, *a: (tabs.append(tab), kept(self, tab, *a))[1])
    closed = []
    monkeypatch.setattr(act_runner.Tab, "close", lambda self: (closed.append(self), real(self))[1])
    eng = _eng(tmp_path, Actor([reads()]))
    eng.act_each(SAY, list(STOCK), f"{shop.url}/list")
    eng.act_each(SAY, ["Kettle", "Wardrobe", "Mixer"], f"{shop.url}/list", saved_only=True)
    assert tabs and {id(t) for t in tabs} <= {id(t) for t in closed} and all(t.session._closed for t in tabs)
    eng.close()


def test_signed_in_lists_never_share_a_page(tmp_path, monkeypatch):
    """Each thing of a signed-in list is done by itself, as before."""
    eng, pages = _eng(tmp_path, Actor([])), []
    monkeypatch.setattr(each, "_saved_route", lambda *_a: pytest.fail("not looked at when signed in"))
    monkeypatch.setattr(act_runner.ActionRunner, "run", lambda self, task, url, **kw: (pages.append(kw["page"].tab), CompassResult(status="verified", answer="x", source="s"))[1])
    assert all(r.ok for r in eng.act_each(SAY, list(STOCK), "https://example.test/list", session="me")) and pages == [None] * len(STOCK)
    eng.close()
