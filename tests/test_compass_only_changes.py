"""An agent that stays on a page is told what changed on it, not all of it again."""
from __future__ import annotations

import re

import pytest

from compass.act_agent import AgentActions, what_changed
from tests.test_compass_actions import Actor, _eng
from tests.test_compass_several import page, shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")
FILL = "".join(f"<p>Paragraph {n} of the terms, which nobody reads.</p>" for n in range(60))


def number(text, name):
    return int(re.search(r"\[(\d+)\] \w+ \"" + re.escape(name) + '"', text)[1])


def test_only_what_changed_and_the_whole_page_when_asked(tmp_path, shop, page):  # noqa: F811
    page("/f", f"<h1>Order</h1><button onclick=\"out.textContent='Total: $31.00'\">Work out</button><p id=out>Total: none yet</p><button>Later</button>{FILL}<a href=/g>Other page</a>")
    page("/g", f"<h1>Another</h1>{FILL}")
    acts = AgentActions(_eng(tmp_path, Actor([])))
    task = f"On {shop.url}/f work out the total and tell me what it is"
    one = acts.start(task, f"{shop.url}/f")
    sid, whole = one["session_id"], one["page"]
    two = acts.step(sid, [{"verb": "click", "el": number(whole, "Work out"), "value": ""}])
    assert "+ Total: $31.00" in two["page"] and "- Total: none yet" in two["page"] and "Paragraph 7" not in two["page"] and len(two["page"]) < len(whole) / 4
    assert "(nothing changed)" in acts.step(sid, [{"verb": "hover", "el": number(whole, "Later"), "value": ""}])["page"]
    again = acts.step(sid, [])["page"]
    assert "Paragraph 7" in again and "Total: $31.00" in again and number(again, "Later") == number(whole, "Later")
    assert "Paragraph 7" in acts.step(sid, [{"verb": "click", "el": number(again, "Other page"), "value": ""}])["page"]  # another page: all of it
    back = acts.step(sid, [{"verb": "back", "el": -1, "value": ""}])
    assert "Work out" in back["page"]
    acts.step(sid, [{"verb": "click", "el": number(back["page"], "Work out"), "value": ""}])
    out = acts.done(sid, "$31.00", "Total: $31.00")
    assert out["ok"], out


def test_numbers_that_move_are_shown_again():
    old = "URL: https://x.org/a\nTITLE: A\n" + "\n".join(f'[{n}] link "L{n}"' for n in range(40))
    new = "URL: https://x.org/a#top\nTITLE: A\n" + '[0] button "New"\n' + "\n".join(f'[{n + 1}] link "L{n}"' for n in range(40))
    assert what_changed(old, new) == ""  # every number is another one: the whole page
    end = old + '\n[40] button "New"'
    assert what_changed(old, end).split("\n")[-2:] == ['after: [39] link "L39"', '+ [40] button "New"']
    assert what_changed("", old) == "" and what_changed(old, old.replace("/a", "/b")) == ""
