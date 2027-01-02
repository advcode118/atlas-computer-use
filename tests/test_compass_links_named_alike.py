"""Every row of a long table has the same links ("Web file"): the model is shown those of the row that the task names."""
from __future__ import annotations

import pytest

from compass.actions import MAX_OBSERVATION_CHARS, render_observation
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
