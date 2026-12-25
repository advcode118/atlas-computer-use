"""An old site made of frames has no text of its own: what its frames say is what the page says."""
from __future__ import annotations

import time

from atlas.compass.pageweb import Web
from compass.actions import Tab
from tests.test_compass_replay_waits import site  # noqa: F401


def test_a_page_of_frames_is_not_taken_for_a_blank_one(site):  # noqa: F811
    words = "<p>Works by this painter, listed by year.</p><a href=/two>More</a>"
    up = site(lambda path, _q, _c: "<html><frameset cols='30%,70%'><frame src=/one><frame src=/two></frameset></html>" if path == "/" else words)
    web = Web(up.url, fresh=True)
    try:
        tab = Tab(web, up.url + "/")
        begun = time.monotonic()
        tab.settle()
        assert time.monotonic() - begun < 1.5  # a blank page is given 2.5 s
        assert "listed by year" in tab.state()[1]
    finally:
        web.close()
