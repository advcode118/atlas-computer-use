"""A saved answer from a table is read again only under the column name it was saved with: sites do change the order of their columns."""
from __future__ import annotations

import threading

import pytest

from atlas.compass.pageweb import Web
from compass.actions import Tab
from tests.test_compass_actions import Actor, _eng
from tests.test_compass_several import page, shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")
PRICES = {"Kettle": "$31.00", "Toaster": "$22.50"}


def table(head, *rows):
    line = lambda xs, tag: "<tr>" + "".join(f"<{tag}>{x}</{tag}>" for x in xs) + "</tr>"  # noqa: E731
    return f"<h1>Catalog</h1><table>{line(head, 'th')}{''.join(line(r, 'td') for r in rows)}</table>"


@pytest.mark.parametrize("old, new, answer, name", [
    (table(("Item", "Old price", "Price"), ("Widget", "$50", "$31")), table(("Item", "Price", "Old price"), ("Widget", "$31", "$50")), "$31", "Widget"),
    (table(("Region", "2025", "2026"), ("EMEA", "$12M", "$19M")), table(("Region", "2026", "2025"), ("EMEA", "$19M", "$12M")), "$19M", "EMEA"),
])
def test_neither_way_of_reading_a_cell_takes_another_column(shop, page, old, new, answer, name):  # noqa: F811
    page("/list", old)
    web = Web(f"columns {shop.url}", fresh=True)
    tab = Tab(web, f"{shop.url}/list")
    try:
        cell, row = tab.answer_el(answer, ["price", name.lower()]), tab.beside(answer, name)
        assert (tab.read_el(cell), tab.read_beside(name, row)) == (answer, answer)
        page("/list", new)
        tab.act("goto", "", f"{shop.url}/list")
        assert (tab.read_el(cell), tab.read_beside(name, row)) == (None, None)
        page("/list", old)
        tab.act("goto", "", f"{shop.url}/list")
        assert (tab.read_el(cell), tab.read_beside(name, row)) == (answer, answer)
    finally:
        tab.close()
        web.close()


class Reader(Actor):
    """Reads the price in the row of the thing that the task names."""
    one, names = threading.Lock(), True

    def __call__(self, **kw):
        with self.one:  # the things of a list are asked for side by side
            return self.reply(**kw)

    def reply(self, **kw):
        text = kw["messages"][-1]["content"]
        name = next(k for k in PRICES if k in text.split("TASK: ", 1)[1].split("\n")[0])
        line = next(x.strip() for x in text.split("PAGE TEXT", 1)[-1].split("\n") if name in x and PRICES[name] in x)
        said = {"done": True, "answer": PRICES[name], "evidence": line, "params": {"product": name} if self.names else {}}
        self.turns = [{"read": said} if kw.get("tag") == "act_read" else said]
        return super().__call__(**kw)


WAS = {"Kettle": "$50.00", "Toaster": "$41.75"}
PLAIN = table(("Product", "Price", "Left"), *((k, v, "5") for k, v in PRICES.items()))
BOTH = table(("Product", "Old price", "Price"), *((k, WAS[k], v) for k, v in PRICES.items()))


@pytest.mark.parametrize("params", [True, False])
@pytest.mark.parametrize("old, new", [
    (BOTH, table(("Product", "Price", "Old price"), *((k, v, WAS[k]) for k, v in PRICES.items()))),  # two columns change places
    (PLAIN, BOTH),  # one is put in before the price
])
def test_a_saved_route_never_gives_the_price_of_the_other_column(tmp_path, shop, page, old, new, params):  # noqa: F811
    # the heading stands right beside the table and the task says it, so that it is the name the answer is known by
    show = lambda t: page("/list", f"<section>{t.replace('Catalog', 'Price list')}</section>")  # noqa: E731
    actor = Reader([])
    actor.names = params
    eng = _eng(tmp_path, actor)
    say, asked = "in the price list, what is the price of {product}", lambda: actor.calls + len(actor.reads)
    ask = lambda: [r.answer for r in eng.act_each(say, list(PRICES), f"{shop.url}/list")]  # noqa: E731
    show(old)
    try:
        assert ask() == list(PRICES.values())
        before = asked()
        assert ask() == list(PRICES.values()) and asked() == before  # an unchanged page needs no model
        show(new)
        assert ask() == list(PRICES.values()) and asked() > before
    finally:
        eng.close()
