"""An example a page starts with is never given as the answer for other values."""
from __future__ import annotations

import pytest

from compass.act_agent import AgentActions
from tests.test_compass_actions import Actor, _eng
from tests.test_compass_several import page, shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")
AS_TYPED = """<h1>Circle</h1><label>Radius <input id=r value=5 aria-label=Radius></label><p>Area = <output id=o>78.54</output></p>
<script>setTimeout(()=>{r.oninput=()=>{o.textContent=(3.14159265*r.value**2).toFixed(2)}},%d)</script>"""


@pytest.mark.parametrize("late", [0, 1500])
def test_the_example_a_page_starts_with_is_no_answer_wherever_its_address_leads(tmp_path, shop, page, late):  # noqa: F811
    """The saved address leads to another one, and the page works its answer out while one types, once its script is there."""
    page("/circle", AS_TYPED % 0)
    page("/old", "<script>location.replace('/circle')</script>")
    acts, url = AgentActions(_eng(tmp_path, Actor([]))), f"{shop.url}/old"
    ask = lambda r: dict(task=f"What is the area of a circle with a radius of {r} m?", start_url=url, values={"radius": r})  # noqa: E731
    out = acts.start(**ask("7"))
    n = next(i for i, e in enumerate(acts._sessions[out["session_id"]].obs["els"]) if e.get("name") == "Radius")
    acts.step(out["session_id"], [{"verb": "fill", "el": n, "value": "7"}])
    assert acts.done(out["session_id"], "153.94", "Area = 153.94")["learned"]
    page("/circle", AS_TYPED % late)
    for r, area in (("3", "28.27"), ("12", "452.39"), ("5", "78.54")):
        got = acts.start(**ask(r))
        assert got.get("answer") in (None, area) and (late or r == "5" or got["status"] == "verified"), got
