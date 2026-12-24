"""The client asks to see the page: a picture of the window, of a part of it or of one element, and a click on a place in it."""
from __future__ import annotations

import asyncio
import json
import re
import struct

import pytest

from compass.act_agent import AgentActions
from tests.test_compass_actions import Actor, _eng
from tests.test_compass_agent_routes import _files
from tests.test_compass_several import page, shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")

MAP = """<body style="margin:0"><h1>Town map</h1><img id=i src="/dot.svg" width=40 height=40 alt=Dot><canvas id=c aria-label="Map" width=300 height=100 style="display:block"></canvas>
<p id=o>Nothing picked</p><button onclick="o.textContent='Button pressed'">Clear</button><script>const g=c.getContext('2d');g.fillStyle='#f00';g.fillRect(200,20,60,60);
c.onclick=e=>{const r=c.getBoundingClientRect(),x=e.clientX-r.x,y=e.clientY-r.y;o.textContent=x>200&&x<260&&y>20&&y<80?'Picked: Harbour':'Picked: sea'}</script>"""


def _size(jpeg: bytes) -> tuple[int, int]:
    at = 2
    while jpeg[at + 1] not in (0xC0, 0xC1, 0xC2):
        at += 2 + struct.unpack(">H", jpeg[at + 2:at + 4])[0]
    high, wide = struct.unpack(">HH", jpeg[at + 5:at + 9])
    return wide, high


@pytest.fixture()
def seen(tmp_path, shop, page):  # noqa: F811
    at = _files(shop, page, [("/map", "Map", MAP)])
    acts = AgentActions(_eng(tmp_path, Actor([])))
    out = acts.start("Which place is the red square on the map?", at("/map"))
    yield acts, out
    acts.close(out["session_id"])


def test_the_window_a_part_of_it_and_one_element(seen):
    acts, out = seen
    sid, n = out["session_id"], {e.get("name"): e["i"] for e in acts._sessions[out["session_id"]].obs["els"]}
    look = acts.step(sid, [{"verb": "see", "el": -1, "value": ""}])
    assert look["ok"] and _size(look["image"]) == (1280, 898) and "1280x1600" in look["picture"] and "0,898,1280x702" in look["picture"] and "page" not in look, look
    rect = re.search(r"rect=\((\d+),(\d+),(\d+)x(\d+)\)", out["page"])
    x, y, w, h = map(int, rect.groups())
    part = acts.step(sid, [{"verb": "see", "el": -1, "value": rect.group(0)}])
    assert _size(part["image"]) == (w, h) and part["picture"].endswith(f"from {x},{y}"), part
    assert _size(acts.step(sid, [{"verb": "see", "el": n["Clear"], "value": ""}])["image"])[0] < 200
    # a place in the picture is a place in the window, and the numbers of the page still hold
    got = acts.step(sid, [{"verb": "click_at", "el": -1, "value": f"{x + 230},{y + 50}"}])
    assert "Picked: Harbour" in json.dumps(got), got
    got = acts.step(sid, [{"verb": "click", "el": n["Clear"]}, {"verb": "see", "el": -1, "value": ""}])
    assert got["ok"] and got["image"] and "Button pressed" in got["page"] and not any("see" in x for x in got["did"]), got


def test_what_cannot_be_seen_is_said(seen):
    acts, out = seen
    for step in ({"el": 999}, {"el": -1, "value": "the map"}, {"el": -1, "value": "5000,5000,10x10"}):
        got = acts.step(out["session_id"], [{"verb": "see", **step}])
        assert not got["ok"] and "image" not in got and got["error"].startswith("see: "), got


def test_looking_loads_the_pictures_and_saves_nothing(seen):
    acts, out = seen
    s = acts._sessions[out["session_id"]]
    asked = []  # what reached the site
    s.tab.on(lambda tab: tab.on("requestfinished", lambda r: asked.append(r.url)))
    acts.step(s.sid, [{"verb": "see", "el": -1}])
    assert [x for x in asked if x.endswith("/dot.svg")] and s.recorded == [] and s.web.pictures is False


def test_an_mcp_client_gets_the_picture_beside_the_text(tmp_path, shop, page):  # noqa: F811
    from compass.mcp_server import build_mcp
    from compass.store import CompassStore

    at = _files(shop, page, [("/map", "Map", MAP)])
    mcp = build_mcp(None, CompassStore(tmp_path / "c.sqlite"))
    call = lambda tool, **args: asyncio.run(mcp.call_tool(tool, args)).content  # noqa: E731
    sid = json.loads(call("act_start", task="Which place is red on the map?", start_url=at("/map"))[0].text.partition("\n")[0])["session_id"]
    text, image = call("act_step", session_id=sid, steps=[{"verb": "see", "el": -1, "value": ""}])
    assert json.loads(text.text)["picture"].startswith("1280x898") and image.type == "image" and image.mime_type == "image/jpeg", image
    call("act_close", session_id=sid)


def test_looking_sends_nothing_and_says_what_is_missing(tmp_path, shop, page):  # noqa: F811
    dot = "<img src=/dot.svg width=9 height=9 onload=\"fetch('/opened',{method:'POST',body:'x'})\">"
    pixel = "<img src=/cart/add?id=1><img src=/log-out>"
    at = _files(shop, page, [("/a", "Reading", "<h1>Reading</h1>" + dot + pixel), ("/b", "Fallback", "<h1>Fallback</h1><img src=/red.svg width=9 height=9 onerror=\"this.onerror=null;this.src='/dot.svg'\">")])
    acts, asked = AgentActions(_eng(tmp_path, Actor([]))), []
    for path, missing in (("/a", False), ("/b", True)):
        sid = acts.start("Look at the page", at(path))["session_id"]
        acts._sessions[sid].tab.on(lambda tab: tab.on("requestfinished", lambda r: asked.append(f"{r.method} {r.url}")))
        got = acts.step(sid, [{"verb": "see", "el": -1}])
        assert got["ok"] and ("could not be loaded" in got["picture"]) is missing, got
        acts.close(sid)
    assert any("dot.svg" in x for x in asked) and not any(x.startswith("POST") or "add" in x or "out" in x for x in asked), asked
