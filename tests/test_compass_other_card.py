"""What a page says on the card of another thing is no fact about the thing the page is about."""
import pytest

from compass.act_agent import AgentActions
from tests.test_compass_actions import Actor, _eng
from tests.test_compass_other_things import FORM, SEARCH, site  # noqa: F401

CARD = "<h2>People also buy</h2><div class=card><h3><a href='/r?q=Kettle'>Kettle</a></h3>%s</div>"
LINES, PAIRS = CARD % "<p>Stock: 4</p><p>Weight: 9 kg</p>", CARD % "<dl><dt>Stock</dt><dd>4</dd><dt>Weight</dt><dd>9 kg</dd></dl>"
INTRO = "<div><a href='/author/ann'><h3>Ann Lee</h3></a><p>This is what I would take along on every single one of my trips.</p></div><ul><li>Stock: 12</li></ul>"
TABLE = "<table><tr><td><h3>Type</h3></td><td><h3><a href='/types/7'>VII</a></h3></td></tr><tr><td colspan=2>Stock: 12</td></tr></table>"
WIKI = "<h2>In numbers <span>[<a href='/edit?s=1'>edit</a>]</span></h2><p>Stock: 12</p>"


@pytest.mark.parametrize("page, asked, right", [
    ("<p>Ask us how many there are</p>" + LINES, "stock", None),
    ("<p>Ask us what it weighs</p>" + LINES, "weight", None),
    ("<p>Ask us what it weighs</p>" + PAIRS, "weight", None),
    # its own facts stay its own, whatever stands around them
    ("<p>Stock: 12</p>", "stock", "12"), ("<p>Stock: 12</p>" + CARD % "<p>New</p>", "stock", "12"), (INTRO, "stock", "12"), (TABLE, "stock", "12"), (WIKI, "stock", "12"),
    ("<h2><a href='/r?q=Toaster&all=1'>Toaster</a></h2><p>Stock: 12</p>", "stock", "12"),
])
def test_only_the_things_own_facts_are_read(tmp_path, site, page, asked, right):  # noqa: F811
    pages = {"Kettle": "<h1>Kettle</h1><p>Stock: 4</p>", "Toaster": f"<header><h1>Toaster</h1></header><section>{page}</section>"}
    url, acts = site(lambda path, q: FORM if path == "/" else pages.get(q.get("q"))), AgentActions(_eng(tmp_path, Actor([])))
    sid = acts.start("Find Kettle and tell me its stock", f"{url}/", values={"item": "Kettle"})["session_id"]
    for verb, name, value in (("fill", "Find", "Kettle"), SEARCH):
        acts.step(sid, [{"verb": verb, "el": next((e["i"] for e in acts._sessions[sid].obs["els"] if name and e.get("name") == name), -1), "value": value}])
    assert acts.done(sid, "4", "Stock: 4")["learned"]
    out = acts.start(f"Find Toaster and tell me its {asked}", f"{url}/", values={"item": "Toaster"})
    assert (out.get("answer") or (out.get("saved_steps") or {}).get("its_answer")) == right, out
