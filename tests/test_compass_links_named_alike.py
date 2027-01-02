"""Every row of a long table has the same links ("Web file"): the model is shown those of the row that the task names."""
from __future__ import annotations

import time

import pytest

from atlas.compass import pageweb
from compass.actions import MAX_OBSERVATION_CHARS, Tab, render_observation, task_words
from tests.test_compass_actions import Actor, _els, _eng
from tests.test_compass_other_things import site  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")

TOWNS = [f"{a}{b}" for a in ("Ash", "Birch", "Cedar", "Elm", "Fir", "Hazel", "Larch", "Maple", "Oak", "Pine") for b in ("bury", "field", "ham", "mere", "ton", "wick")]


def _tables(path, q):
    if path == "/":
        rows = "".join(f"<tr><td>{t}, county no. {n}</td>" + "".join(f"<td><a href='/pay/a/very/long/way/to/the/table/of/{t.lower()}/{k}'>({'Web' if k % 2 else 'PDF'} file)</a></td>" for k in range(5)) + "</tr>"
                       for n, t in enumerate(TOWNS))
        return f"<h1>Pay tables</h1><table>{rows}</table>"
    return f"<h1>Pay in {path.split('/')[-2].title()}</h1><p>Grade 5: {path[-1]}00</p>"


@pytest.mark.parametrize("town", ["Oakwick", "Pinewick"])
def test_the_links_of_the_row_that_the_task_names_are_shown(tmp_path, site, town):  # noqa: F811
    class Picks(Actor):
        def __call__(self, **kw):
            row = [e for e in _els(kw["messages"][-1]["content"]) if e["role"] == "link" and town in e["near"]]
            if row and self.calls == 0:
                self.turns.insert(0, {"steps": [("click", ("link", row[0]["name"], row[0]["near"]), "")]})
            return super().__call__(**kw)
    eng = _eng(tmp_path, actor := Picks([{"done": True, "answer": "Grade 5", "evidence": "Grade 5"}]))
    r = eng.act(f"What is the pay of grade 5 in {town}?", f"{site(_tables)}/", fallback=False)
    assert r.answer == "Grade 5" and f"Pay in {town}" in actor.seen[-1]


def test_what_speaks_of_the_task_is_cut_last():
    els = [{"i": n, "role": "link", "name": "(Web file)", "near": f"{'Pinewick' if n == 158 else 'Another town'} " + "x" * 80, "href": f"/pay/{n}?ref=" + "z" * 90} for n in range(160)]
    said = render_observation({"url": "https://s.test/", "title": "Pay", "els": els, "text": "Pay tables\n" * 2000, "words": ["pay", "pinewick"]})
    assert len(said) <= MAX_OBSERVATION_CHARS and "[158] link" in said and "[0] link" in said and "[157] link" not in said and "omitted for prompt budget" in said


def _seen(url, task):
    web = pageweb.Web(url, commit_approved=True, deadline=time.monotonic() + 30, fresh=True)
    tab = Tab(web, url)
    try:
        tab.words = task_words(task)
        return tab.observe()
    finally:
        tab.close()
        web.close()


def test_boxes_are_not_cut_for_links(site):  # noqa: F811
    def page(path, q):
        rows = "".join(f"<tr><td>Town {n}, county of example region</td>" + "".join(f"<td><a href='/pay/schedule/2025/very/long/path/for/town-{n}/{k}?ref={'x' * 50}'>({k} file)</a></td>" for k in ("Web", "PDF")) + "</tr>"
                       for n in range(90))
        return (f"<a href='/home'>Home</a> <a href='/page/2'>Next page</a><form><input aria-label=Search><select aria-label='Jump to'><option>All</option><option>Pinewick</option></select><button>Go</button></form>"
                f"<table>{rows}</table><p>{'Pay table notes. ' * 400}</p>")
    said = render_observation(_seen(f"{site(page)}/", "Open the Web file for Pinewick"))
    assert "omitted for prompt budget" in said and all(x in said for x in ('textbox "Search"', 'combobox "Jump to"', 'button "Go"', 'link "Next page"'))


ICONS = "".join(f"<button aria-label='{x} item'><svg width=16 height=16></svg></button>" for x in ("Share", "Bookmark", "Like", "Print", "Flag"))
FILES = "".join(f"<a href='/row/{x}'>{x}</a> " for x in ("PDF", "CSV", "XML", "Notes", "Print"))


@pytest.mark.parametrize("row", [ICONS, FILES], ids=["icons", "files"])
def test_the_link_that_the_task_names_itself_stays_before_those_of_rows(site, row):  # noqa: F811
    others = "".join(f"<p><a href='/item/{n}'>Catalog entry {n}</a></p>" for n in range(170)) + "".join(f"<p><a href='/guide/{n}'>Pay guide {n}</a></p>" for n in range(40))
    obs = _seen(f"{site(lambda path, q: f'<div style=height:1400px>Top</div>{others}<ul>' + ''.join(f'<li>Pinewick {n} {row}</li>' for n in range(10)) + '</ul><p><a href=/office>Pinewick</a></p>')}/",
                "What is the pay for Pinewick?")
    assert "Pinewick" in [e["name"] for e in obs["els"]]
