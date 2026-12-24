"""A number that a script runs up to its value ("$1,320" on the way to "$1,471") is read when it has got there."""
import time

import pytest

from compass.act_agent import AgentActions
from tests.test_compass_actions import Actor, _eng
from tests.test_compass_other_things import FORM, SEARCH, site  # noqa: F401

UP = "const t0 = performance.now(), f = () => { const x = Math.min(1, (performance.now() - t0) / MS); o.textContent = Math.round(N * (x < 1 ? 1 - 2 ** (-10 * x) : 1)).toLocaleString('en') + ' cars'; if (x < 1) requestAnimationFrame(f); }; f();"
STEPS = "let n = 0; const t = setInterval(() => { o.textContent = (n += Math.ceil(N / 9)) >= N ? 'N cars' : n + ' cars'; if (n >= N) clearInterval(t); }, 200);"
ONCE = "o.textContent = 'N cars'; const u = document.createElement('p'); document.body.append(u); setInterval(() => { u.textContent = 'Now ' + Date.now(); }, 50);"  # beside a clock


def _pages(tmp_path, site, script):  # noqa: F811
    url = site(lambda path, q: FORM if path == "/" else f"<h1>Need</h1><p>Needed: <b id=o>0 cars</b></p><script>{script.replace('MS', '2000').replace('N', q.get('q') or '0', 9) if script else ''}</script>".replace("0 cars", "0 cars" if script else f"{q.get('q')} cars"))
    acts, task = AgentActions(_eng(tmp_path, Actor([]))), "How many cars for {people} people?"
    sid = acts.start(task.format(people="800"), f"{url}/", values={"people": "800"})["session_id"]
    for verb, name, value in (("fill", "Find", "800"), SEARCH):
        acts.step(sid, [{"verb": verb, "el": next((e["i"] for e in acts._sessions[sid].obs["els"] if name and e.get("name") == name), -1), "value": value}])
    time.sleep(2.5)  # the client looked late: no step of the route waits for the number
    assert acts.done(sid, "800 cars", "Needed: 800 cars")["learned"]
    return lambda n: acts.start(task.format(people=n), f"{url}/", values={"people": n})


@pytest.mark.parametrize("script", [UP, STEPS])
def test_it_is_not_read_on_its_way(tmp_path, site, script):  # noqa: F811
    ask = _pages(tmp_path, site, script)
    for n in ("12", "471"):
        assert ask(n).get("answer") == f"{n} cars"


@pytest.mark.parametrize("script", ["", ONCE])
def test_one_that_stands_still_is_read_as_before(tmp_path, site, script):  # noqa: F811
    ask = _pages(tmp_path, site, script)
    assert ask("471").get("answer") == "471 cars"
