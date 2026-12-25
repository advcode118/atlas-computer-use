"""A repeat opens the page that a form only leads to by its address, and when it may not."""
from __future__ import annotations

import pytest

from tests.test_compass_actions import Actor, _eng
from tests.test_compass_replay_waits import site  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")
FEES = {"Rye": 3, "Naan": 4, "Oat": 5, "Corn": 6}
FORM = "<h1>Start</h1><form action=/r><input name=q aria-label=Find>%s<button>Search</button></form>%s"


def _pages(form="", script="", method="get", needs=(), result=lambda q: q.get("q")):
    def pages(path, q, cookie):
        if path == "/":
            return FORM.replace("<form", f"<form method={method}") % (form, script), "seen=1"
        if path != "/r" or needs and "seen=1" not in cookie:
            return f"<h1>{result(q)}</h1><p>Fee: $99</p>"  # the price for somebody it does not know
        return f"<h1>{result(q)}</h1><p>Fee: ${FEES.get(result(q), 0)}</p>"
    return pages


def _run(tmp_path, up, things, answers=(3, 4, 5, 6), steps=None):
    """Learn with the first thing, then the others without a model. What each run asked of the site."""
    turn = {"steps": steps or [("fill", ("textbox", "Find"), things[0]), ("click", ("button", "Search"), "")], "expect": "Fee: {answer}",
            "answer": f"${FEES[things[0]]}", "params": {"thing": things[0]}}
    eng, asked = _eng(tmp_path, Actor([turn])), []
    for n, thing in enumerate(things):
        up.log.clear()
        r = eng.act(f"On {up.url}/ what is the fee of {thing}?", f"{up.url}/", fallback=False)
        assert (r.answer, r.model_calls) == (f"${FEES[thing]}", 0 if n else 1), (thing, r.metadata)
        asked.append([p for _, p in up.log if p != "/favicon.ico"])
    eng.close()
    return asked


def test_the_same_again_goes_straight_and_another_value_once_the_address_is_proven(tmp_path, site):  # noqa: F811
    assert _run(tmp_path, site(_pages()), ["Rye", "Rye", "Naan", "Oat", "Corn"]) == [["/", "/r", "/r"], ["/r"], ["/", "/r"], ["/r"], ["/r"]]


def test_a_hidden_field_that_goes_with_the_value_keeps_the_steps(tmp_path, site):  # noqa: F811
    """The site shows what its own number stands for, whatever the words say."""
    ids = dict(enumerate(FEES))
    up = site(_pages("<input type=hidden name=n value=0>", "<script>document.querySelector('form').onsubmit = e => { const f = e.target; "
                     "f.n.value = ['Rye', 'Naan', 'Oat', 'Corn'].indexOf(f.q.value) }</script>", result=lambda q: ids[int(q["n"])]))
    assert _run(tmp_path, up, ["Rye", "Rye", "Naan", "Oat", "Corn"]) == [["/", "/r", "/r"], ["/r"], ["/", "/r"], ["/", "/r"], ["/", "/r"]]


def test_a_page_that_says_something_else_without_the_start_page_keeps_the_steps(tmp_path, site):  # noqa: F811
    assert _run(tmp_path, site(_pages(needs=[1])), ["Rye", "Rye", "Naan"]) == [["/", "/r", "/r"], ["/", "/r"], ["/", "/r"]]


def test_a_site_that_starts_to_need_the_start_page_gets_the_steps_again(tmp_path, site):  # noqa: F811
    needs, pages = [], _pages()
    up = site(lambda path, q, cookie: "<h1>Nothing</h1>" if needs and path == "/r" and "seen=1" not in cookie else pages(path, q, cookie))
    turn = {"steps": [("fill", ("textbox", "Find"), "Rye"), ("click", ("button", "Search"), "")], "expect": "Fee: {answer}", "answer": "$3", "params": {"thing": "Rye"}}
    eng = _eng(tmp_path, Actor([turn]))
    for want in (["/", "/r", "/r"], ["/r"], ["/r", "/", "/r"], ["/", "/r"]):
        up.log.clear()
        r = eng.act(f"On {up.url}/ what is the fee of Rye?", f"{up.url}/", fallback=False)
        assert r.answer == "$3" and [p for _, p in up.log if p != "/favicon.ico"] == want, r.metadata
        if want == ["/r"]:
            needs.append(1)
    eng.close()


def test_a_form_that_is_posted_is_filled_in(tmp_path, site):  # noqa: F811
    def pages(path, q, cookie):
        return "<h1>Rye</h1><p>Fee: $3</p>" if path == "/r" else FORM.replace("<form", "<form method=post") % ("", "")
    turn = {"steps": [("fill", ("textbox", "Find"), "Rye"), ("click", ("button", "Search"), "")], "expect": "Fee: {answer}", "answer": "$3"}
    up = site(pages)
    eng = _eng(tmp_path, Actor([turn, turn]))
    for _ in range(2):
        up.log.clear()
        eng.act(f"On {up.url}/ what is the fee of Rye?", f"{up.url}/", fallback=False, commit_approved=True)
        assert ("GET", "/") in up.log
    eng.close()


def test_what_was_set_on_the_way_and_is_not_in_the_address_is_set_again(tmp_path, site):  # noqa: F811
    """The size is kept by the site and not in the address."""
    size = "<label>Size <select onchange=\"document.cookie='size='+this.value\"><option>Small<option>Large</select></label>"

    def pages(path, q, cookie):
        if path == "/":
            return FORM % (size, "")
        return f"<h1>{q['q']}</h1><p>Fee: ${FEES[q['q']] if 'size=Large' in cookie else 1}</p>"
    steps = [("choose", ("combobox", "Size"), "Large"), ("fill", ("textbox", "Find"), "Rye"), ("click", ("button", "Search"), "")]
    assert _run(tmp_path, site(pages), ["Rye", "Rye", "Naan", "Oat"], steps=steps) == [["/", "/r"]] * 4
