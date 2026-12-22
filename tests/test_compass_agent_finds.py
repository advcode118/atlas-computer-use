"""Found by driving real sites as an agent does: late suggestions, a page's own log, and a button that something slid in beside."""
from __future__ import annotations

import time

import pytest

from compass.act_agent import AgentActions
from tests.test_compass_actions import Actor, _eng
from tests.test_compass_several import page, shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")

# Suggestions come 350 ms after the typing, between the box and the button. A click writes to the site's heat map.
HOMES = """<h1>Homes</h1><input id=q aria-label=Place><div id=s></div><p>Draw your search area</p><button id=go>Search</button><p id=o></p><script>
q.oninput = () => setTimeout(() => { s.innerHTML = ['York, North Yorkshire', 'York Station'].map(t => '<button>' + t + '</button>').join(''); }, 350);
s.onclick = e => { q.value = e.target.innerText; s.innerHTML = ''; }; go.onclick = () => { fetch('/scripts/logheatmap.php', {method: 'POST', body: 'x'}).catch(() => 0); o.innerText = '41 homes in ' + q.value; };</script>"""


@pytest.fixture
def agent(tmp_path, shop, page):  # noqa: F811
    a = AgentActions(_eng(tmp_path, Actor([])))
    yield lambda path, html, task: (page(path, html), a, a.start(f"On {shop.url}{path} {task}", f"{shop.url}{path}"))[1:]


def at(shown, name):
    return next(int(x[1:x.index("]")]) for x in shown["page"].split("\n") if x.startswith("[") and f'"{name}"' in x)


def test_suggestions_are_in_the_same_look(agent):
    a, s = agent("/homes", HOMES, "tell me how many homes there are in York")
    r = a.step(s["session_id"], [{"verb": "fill", "el": at(s, "Place"), "value": "York"}])
    assert "York Station" in r["page"], r["page"]


def test_a_button_that_something_slid_in_beside(agent):
    a, s = agent("/homes", HOMES.replace("350", "900"), "tell me how many homes there are in York")
    r = a.step(s["session_id"], [{"verb": "fill", "el": at(s, "Place"), "value": "York"}])
    time.sleep(1.8)
    r = a.step(s["session_id"], [{"verb": "click", "el": at(s, "Search"), "value": ""}])
    assert r["ok"] and "41 homes in York" in r["page"], r  # and the site's own log of the click did not stop it


def test_the_same_button_beside_another_thing_is_still_refused(agent):
    card = "<h1>Shop</h1><div><p id=n>Kettle one</p><button onclick=\"o.innerText = 'Took ' + n.innerText\">Take</button></div><p id=o></p><script>setTimeout(() => n.innerText = 'Toaster two', 700)</script>"
    a, s = agent("/card", card, "take the kettle")
    time.sleep(1.8)
    r = a.step(s["session_id"], [{"verb": "click", "el": at(s, "Take"), "value": ""}])
    assert not r["ok"] and "Took" not in r["page"], r


def test_a_closed_drawer_is_not_on_the_page(agent):
    drawer = "<div style='position:fixed;top:0;%s;width:300px;height:100%%'><div><button>Bakerloo</button><a href=/x>My lines</a></div></div>"
    far = "<div style='height:3000px'></div><button>Far down</button>"
    for side, there in (("left:100%", False), ("right:100%", False), ("top:100%", False), ("right:0", True)):
        _a, s = agent("/drawer", "<h1>Trains</h1>" + drawer % side + far, "tell me the heading")
        assert ('"Bakerloo"' in s["page"], '"Far down"' in s["page"]) == (there, True), side
