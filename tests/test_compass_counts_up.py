"""A number that a script runs up to its value ("$1,320" on the way to "$1,471") is read when it has got there."""
import time

import pytest

from compass.act_agent import AgentActions
from tests.test_compass_actions import Actor, _eng
from tests.test_compass_other_things import FORM, SEARCH, site  # noqa: F401

UP = "const t0 = performance.now(), f = () => { const x = Math.min(1, (performance.now() - t0) / MS); o.textContent = Math.round(N * (x < 1 ? 1 - 2 ** (-10 * x) : 1)) + ' cars'; if (x < 1) requestAnimationFrame(f); }; f();"
STEPS = "let n = 0; const t = setInterval(() => { o.textContent = (n += Math.ceil(N / 9)) >= N ? 'N cars' : n + ' cars'; if (n >= N) clearInterval(t); }, 200);"
ONCE = "o.textContent = 'N cars'; const u = document.createElement('p'); document.body.append(u); setInterval(() => { u.textContent = 'At ' + Date.now(); }, 50);"  # beside a clock
OVER = "setInterval(() => { o.textContent = 'N cars'; }, 40);"  # a page that is drawn again all the time, with the same number


def _pages(tmp_path, site, script):  # noqa: F811
    def at(path, q):  # three cars for one person: the number asked for stands in the heading, the answer is another one
        people = int(q.get("q") or 0)
        js = script.replace("'N cars'", f"'{3 * people} cars'").replace("MS", "2000").replace("N", str(3 * people)) if script else ""
        return FORM if path == "/" else f"<h1>Need of {people} people</h1><p>Needed: <b id=o>{0 if script else 3 * people} cars</b></p><script>{js}</script>"
    url = site(at)
    acts, task = AgentActions(_eng(tmp_path, Actor([]))), "How many cars for {people} people?"
    sid = acts.start(task.format(people="800"), f"{url}/", values={"people": "800"})["session_id"]
    for verb, name, value in (("fill", "Find", "800"), SEARCH):
        acts.step(sid, [{"verb": verb, "el": next((e["i"] for e in acts._sessions[sid].obs["els"] if name and e.get("name") == name), -1), "value": value}])
    for _ in range(20):  # the client looks late: no step of the route waits for the number
        time.sleep(0.5)
        if "Needed: 2400 cars" in acts._sessions[sid].tab.state()[1]:
            break
    assert acts.done(sid, "2400 cars", "Needed: 2400 cars")["learned"]
    return lambda n: acts.start(task.format(people=n), f"{url}/", values={"people": n})


@pytest.mark.parametrize("script", [UP, STEPS])
def test_it_is_not_read_on_its_way(tmp_path, site, script):  # noqa: F811
    ask = _pages(tmp_path, site, script)
    for n in ("12", "471"):
        assert ask(n).get("answer") == f"{3 * int(n)} cars"


@pytest.mark.parametrize("script", ["", ONCE, OVER])
def test_one_that_stands_still_is_read_as_before(tmp_path, site, script):  # noqa: F811
    ask = _pages(tmp_path, site, script)
    assert ask("471").get("answer") == "1413 cars"
