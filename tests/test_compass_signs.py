"""What only a picture, a symbol or a tooltip says: ratings, stock marks, the ticks of a price table, exact dates."""
from __future__ import annotations

import pytest

from atlas.compass.pageweb import Web
from compass.actions import Tab
from tests.test_compass_actions import _asks
from tests.test_compass_reuse import page, shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")
STARS = "<span role=img aria-label='{} out of 5 stars'><i></i></span>"


def _signs(url: str) -> list[str]:
    tab = Tab(Web(url, fresh=True), url)
    try:
        tab.settle()
        return [x for x in tab.state()[1].split("\n") if x.startswith("Picture ")]
    finally:
        tab.close()


def test_pictures_speak_for_what_they_stand_beside(shop, page):  # noqa: F811
    tick = "<svg width=9 height=9><title>{}</title></svg>"
    page("/signs", "<h1>Kettles</h1>"
         f"<div><div><img src=x.png alt='Sold out' width=9 height=9><h3>Red Kettle</h3></div><div><h3>Blue Kettle</h3><p>{STARS.format(4.6)}(231)</p></div></div>"
         f"<table><tr><th>Plan<th>SSO<th>Logs<tr><td>Basic<td>{tick.format('Not included')}<td>7 days<tr><td>Pro<td>{tick.format('Included')}<td>1 year</table>"
         "<p>Updated <time datetime='2026-12-01T14:05'>3 weeks ago</time> <abbr title='Universal Coordinated Time'>UTC</abbr></p>")
    assert _signs(f"{shop.url}/signs") == [
        'Picture "Red Kettle": Sold out', 'Picture "Blue Kettle": 4.6 out of 5 stars', 'Picture "Basic, SSO": Not included', 'Picture "Pro, SSO": Included',
        'Picture "Updated UTC": 2026-12-01T14:05', 'Picture "Updated 3 weeks ago UTC": Universal Coordinated Time']


def test_pictures_that_say_nothing_new_are_left_out(shop, page):  # noqa: F811
    page("/plain", "<h1>Kettles</h1><img src=a.png alt=logo width=9 height=9><img src=b.png alt='IMG_2041.jpg' width=9 height=9><img src=c.png alt='' width=9 height=9>"
         "<div><h3>Red Kettle</h3><img src=d.png alt='Red Kettle' width=9 height=9></div><a href='/x'><img src=e.png alt='Basket' width=9 height=9></a>"
         "<span aria-hidden=true title='Hidden'></span><img src=f.png alt='Not drawn' style='display:none'><iframe title='Advert' width=9 height=9></iframe>"
         "<time datetime='2026-12-01'>1 December 2026</time><p title='In stock'>In stock</p>")
    assert _signs(f"{shop.url}/plain") == []


def test_a_rating_is_read_for_another_product_without_a_model(tmp_path, shop, page):  # noqa: F811
    page("/rated", "<h1>Kettles</h1>" + "".join(f"<div><h3>{n} Kettle</h3><p>{STARS.format(r)} (12)</p></div>" for n, r in (("Red", 3.9), ("Blue", 4.6), ("Green", 4.1))))
    _asks(tmp_path, shop, [{"done": True, "answer": "3.9 out of 5 stars", "evidence": 'Picture "Red Kettle": 3.9 out of 5 stars', "params": {"product": "Red Kettle"}},
                           {"impossible": "no such kettle"}],
          "/rated", "tell me the rating of the {0}",
          [(["Red Kettle"], "3.9 out of 5 stars", 1), (["Blue Kettle"], "4.6 out of 5 stars", 0), (["Green Kettle"], "4.1 out of 5 stars", 0), (["Pink Kettle"], None, 1)])
