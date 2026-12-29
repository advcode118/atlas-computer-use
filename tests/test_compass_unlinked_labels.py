"""A box is known by the label a person reads beside it, also when the page does not tie the two together and its name is made up anew each time."""
from __future__ import annotations

import pytest

from atlas.compass.pageweb import Web
from compass.actions import Tab
from tests.test_compass_several import page, shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")


def form(*boxes, wrap="<div><label>{}</label><input id={} name={}></div>"):
    return "<h1>People</h1><form>" + "".join(wrap.format(label, code, code) for label, code in boxes) + "</form>"


def names(tab):
    return [e["name"] for e in tab.observe()["els"] if e["role"] == "textbox"]


@pytest.fixture
def tab(shop):  # noqa: F811
    web = Web(f"labels {shop.url}", fresh=True)
    got = Tab(web, f"{shop.url}/form")
    yield got
    got.close()
    web.close()


@pytest.fixture(autouse=True)
def first(page):  # noqa: F811
    page("/form", form(("First Name", "a7Kq"), ("Email", "Zx3p")))


def test_a_box_is_found_again_when_its_place_and_its_id_are_new(tab, shop, page):  # noqa: F811
    assert names(tab) == ["First Name", "Email"]
    saved = next(e for e in tab.observe()["els"] if e["name"] == "Email")
    page("/form", form(("Email", "Qm9d"), ("First Name", "x2Lw")))
    tab.act("goto", "", f"{shop.url}/form")
    got = tab.resolve({k: saved.get(k) for k in ("role", "name", "near", "cands")})
    assert got["ok"]
    tab.act("fill", got["sel"], "ann@example.com")
    assert tab.on(lambda t: t.evaluate("() => [Qm9d.value, x2Lw.value]")) == ["ann@example.com", ""]


@pytest.mark.parametrize("html, said", [
    (form(("First Name", "a"), ("Email", "b"), wrap="<label>{}</label><input id={} name={}>"), ["a", "b"]),  # one block for both: whose is whose is a guess
    ("<div><label for=other>Email</label><input name=q></div><p><input id=other></p>", ["q", "Email"]),  # the label is another box's
    ("<div><label>Email</label><input name=q placeholder='Your address'></div>", ["Your address"]),
    ("<div><label>From</label><label>To</label><input name=q></div>", ["q"]),
])
def test_a_label_that_may_be_another_box_s_is_not_taken(tab, shop, page, html, said):  # noqa: F811
    page("/form", html)
    tab.act("goto", "", f"{shop.url}/form")
    assert names(tab) == said
