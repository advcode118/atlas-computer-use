"""A number the task itself says must be on the link that a saved step clicks for it."""
import pytest

from compass.act_agent import AgentActions
from tests.test_compass_actions import Actor, _eng
from tests.test_compass_other_things import FORM, SEARCH, site  # noqa: F401


@pytest.mark.parametrize("task, saved, there, right", [
    ("Put the {thing} of 2025 in {color} in the basket", "Kettle 2025, Red", "Toaster 2023, Blue", False),
    ("Put the {thing} in {color}, size 12, in the basket", "Kettle, Red (12)", "Toaster, Blue (14)", False),
    ("Put the {thing} of 2025 in {color} in the basket", "Kettle 2025, Red", "Toaster 2025, Blue", True),
    ("Put the {thing} in {color} in the basket", "Kettle, Red (12 left)", "Toaster, Blue (14 left)", True),  # the task never spoke of 12
])
def test_a_number_the_task_says_is_on_the_link(tmp_path, site, task, saved, there, right):  # noqa: F811
    clicked = []

    def at(path, q):
        if path == "/":
            return FORM
        if path == "/r":
            return "<h1>Results</h1>" + (f"<p><a href='/put/{n}'>{n}</a></p>" if (n := {"Kettle": saved, "Toaster": there}.get(q["q"])) else "")
        clicked.append(path.removeprefix("/put/"))
        return f"<h1>Basket</h1><p>In it: {path.removeprefix('/put/')}</p>"
    url, acts, old, new = site(at), AgentActions(_eng(tmp_path, Actor([]))), {"thing": "Kettle", "color": "Red"}, {"thing": "Toaster", "color": "Blue"}
    sid = acts.start(task.format(**old), f"{url}/", values=old)["session_id"]
    for verb, name, value in (("fill", "Find", "Kettle"), SEARCH, ("click", saved, "")):
        acts.step(sid, [{"verb": verb, "el": next((e["i"] for e in acts._sessions[sid].obs["els"] if name and e.get("name") == name), -1), "value": value}])
    assert acts.done(sid, saved, f"In it: {saved}")["learned"]
    clicked.clear()
    acts.start(task.format(**new), f"{url}/", values=new)
    assert clicked == ([there] if right else [])
