"""Links whose words do not name the thing ("Ga", a picture, "Read more"), but whose address does, beside the thing's own number."""
from __future__ import annotations

import pytest

from tests.test_compass_actions import Actor, _eng
from tests.test_compass_several import _go, page, shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")
THINGS = {"Gallium": ("Ga", 31, 1875), "Osmium": ("Os", 76, 1803), "Carbon": ("C", 6, 1789)}


def site(page, extra=""):  # noqa: F811
    page("/table", "<h1>Elements</h1>" + "".join(f"<a href='/element/{n}/{k.lower()}'>{s}</a> " for k, (s, n, _) in THINGS.items()) + extra)
    for k, (_, n, year) in THINGS.items():
        page(f"/element/{n}/{k.lower()}", f"<h1>{k}</h1><table><tr><td>Discovery date</td><td>{year}</td></tr></table>")


def first(name="Gallium", sym="Ga", year="1875"):
    return [{"steps": [("click", ("link", sym), "")], "last": True, "params": {"element": name}, "answer": year, "evidence": f"Discovery date {year}"},
            {"done": True, "answer": year, "evidence": f"Discovery date {year}", "params": {"element": name}}]


def test_another_things_link_is_found_by_its_address(tmp_path, shop, page):  # noqa: F811
    site(page)
    eng = _eng(tmp_path, Actor(first()))
    say = "open the element {} and tell me its discovery date"
    assert _go(eng, shop, "/table", say.format("Gallium")).answer == "1875"
    for name in ("Osmium", "Gallium", "Carbon"):
        r = _go(eng, shop, "/table", say.format(name))
        assert (r.answer, r.model_calls) == (str(THINGS[name][2]), 0), (name, r.reason)
    eng.close()


def test_no_link_or_two_of_them_is_no_guess(tmp_path, shop, page):  # noqa: F811
    site(page, "<a href='/element/77/osmium'>Os II</a>")
    eng = _eng(tmp_path, Actor(first()))
    say = "open the element {} and tell me its discovery date"
    assert _go(eng, shop, "/table", say.format("Gallium")).answer == "1875"
    for name in ("Osmium", "Iridium"):
        r = _go(eng, shop, "/table", say.format(name))
        assert r.answer is None and not any(s.get("ok") for s in r.metadata["trace"]["steps"]), (name, r.metadata["trace"]["steps"])
    eng.close()
