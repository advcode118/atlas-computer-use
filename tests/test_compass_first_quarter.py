"""A number that the task writes as a word ("the first quarter") has to stand in the line that is read, like one in digits: a repeat took the line of Q4."""
from __future__ import annotations

import pytest

from benchmarks.actions_v1 import fixture
from compass import Compass
from tests.test_compass_actions import Actor

pytestmark = pytest.mark.filterwarnings("ignore")


@pytest.mark.parametrize("ask, line, later, free", [
    ("the first-quarter 2025 revenue of {}", "Q{}-2025 revenue: ${} bn", "4", False),
    ("the first-quarter 2025 revenue of {}", "Q{}-2025 revenue: ${} bn", "1", True),
    ("the Q1 2025 revenue of {}", "Q{}-2025 revenue: ${} bn", "4", False),
    ("how {} did in the third round", "Round {}: {} points", "2", False),
    ("the latest quarterly revenue of {}", "Q{}-2025 revenue: ${} bn", "4", True),  # here the quarter may move on
])
def test_a_number_in_words_keeps_its_line(tmp_path, monkeypatch, ask, line, later, free):
    first = "3" if "third" in ask else "1"
    for name, n, value in (("Acme", first, "12.4"), ("Beta", later, "9.8")):
        monkeypatch.setitem(fixture.EXTRA_PAGES, f"/f/{name.lower()}", (name, f"<h1>{name}</h1><p>{line.format(n, value)}</p>"))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/f", ("Firms", "<h1>Firms</h1><a href=/f/acme>Acme</a> <a href=/f/beta>Beta</a>"))
    fx = fixture.ShopFixture()
    actor = Actor([{"steps": [("click", ("link", "Acme"), "")], "params": {"firm": "Acme"}},
                   {"done": True, "answer": "12.4", "evidence": line.format(first, "12.4")}])
    eng = Compass(db_path=tmp_path / "c.sqlite", complete=actor, model="gpt-6.2-sol")
    say = f"On {fx.url}/f open {{0}} and give {ask}"
    try:
        r = eng.act(say.replace("{0}", "Acme").replace("{}", "Acme"), f"{fx.url}/f", fallback=False)
        assert r.answer == "12.4" and r.learned, r.metadata
        actor.turns += [{"impossible": "that quarter is not shown"}] * 4
        r = eng.act(say.replace("{0}", "Beta").replace("{}", "Beta"), f"{fx.url}/f", fallback=False)
        assert (r.answer, r.model_calls == 0) == (("9.8", True) if free else (None, False)), r.metadata
    finally:
        eng.close()
        fx.close()
