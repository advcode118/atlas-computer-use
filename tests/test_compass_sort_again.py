"""Table heads that sort: cells with a label for screen readers that changes with each click. The label was shown to the model as the name of
what it had clicked, and nothing on the page says it: it clicked that in vain until it was stuck, and no saved route with such a click worked."""
import pytest

from compass.engine import Compass
from tests.test_compass_keep_facts import OPEN, Notes
from tests.test_compass_several import _go, page, shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")
PAGE = """<h1>Hills</h1><table><thead><tr><th>Name</th><th id=h class=sorting tabindex=0 aria-label="Height: activate to sort column ascending">Height</th></tr></thead>
<tbody id=b></tbody></table><script>const rows = %s; let up = null;
const draw = r => b.innerHTML = r.map(x => '<tr><td>' + x[0] + '</td><td>' + x[1] + ' m</td></tr>').join(''); draw(rows);
h.addEventListener('click', () => { up = !up; draw([...rows].sort((x, y) => up ? x[1] - y[1] : y[1] - x[1]));
  h.setAttribute('aria-label', 'Height: activate to sort column ' + (up ? 'descending' : 'ascending')); });</script>"""
HILLS = [["Scafell", 978], ["Slioch", 981], ["Snowdon", 1085], ["Cadair", 893]]
CLICK = ("click", None, "Height")
SAY = "sort the hills by Height with the lowest at the top, then with the highest at the top, and give the name in the first row"


@pytest.mark.parametrize("model", [OPEN, "gpt-6.2-sol"])
def test_a_head_is_clicked_again_by_what_it_says_and_so_is_the_saved_route(tmp_path, shop, page, model):  # noqa: F811
    page("/hills", PAGE % HILLS)
    actor = Notes([{"steps": [CLICK]}, {"steps": [CLICK]}, {"done": True, "answer": "Snowdon", "evidence": "Snowdon 1085 m"}])
    eng = Compass(db_path=tmp_path / "c.sqlite", complete=actor, model=model)
    r = _go(eng, shop, "/hills", SAY)
    assert r.answer == "Snowdon" and "activate to sort" not in "\n".join(actor.seen), r.reason
    assert '"Height" -> ok' in actor.seen[1] and "nothing done" not in actor.seen[2]
    assert r.learned
    r = _go(eng, shop, "/hills", SAY)
    assert (r.answer, r.model_calls) == ("Snowdon", 0), r.metadata.get("replay_failed")
    page("/hills", PAGE % [["Ingleborough", 723], *HILLS, ["Nevis", 1345]])
    actor.turns = [{"read": {"answer": "Nevis", "evidence": "Nevis 1345 m"}}, {"done": True, "answer": "Nevis", "evidence": "Nevis 1345 m"}]
    r = _go(eng, shop, "/hills", SAY)  # both clicks are done again, and only which is first now is read
    assert r.answer == "Nevis" and r.metadata["replay_failed"] == {"at": 2, "why": "answer_missing"}, r.reason
    eng.close()
