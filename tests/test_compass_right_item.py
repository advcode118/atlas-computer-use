"""A repeat answers for the very thing the task names, on pages that show several alike."""

import json
from contextlib import closing

import pytest

from compass import Compass
from compass.actions import named_over, read_answer, said_aside, spare_params
from tests.test_compass_actions import Actor
from tests.test_compass_steps_that_fit import again, site  # noqa: F401


class Router(Actor):
    """Maps a reworded task onto the one saved route with these values."""
    said: dict = {}

    def __call__(self, **kw):
        if kw.get("tag") != "act_route":
            return super().__call__(**kw)
        route = json.loads(kw["messages"][-1]["content"])["routes"][0]
        self.optional = route.get("optional")
        return {"json": {"skill_id": route["skill_id"], "params": [{"name": k, "value": v} for k, v in self.said.items()], "pieces": [], "whole": False}, "text": "", "usd": 0.0, "attempts": 1}


@pytest.fixture
def made(tmp_path):
    return lambda a: closing(Compass(db_path=tmp_path / "c.sqlite", complete=a))


MATCH = "<table><tr><td>{0}</td><td>7.5 {1}</td><td>Sat {2}-Sep-{y} Crowd: {3} Venue: Oval</td></tr><tr><td>{4}</td><td>5.5 {5}</td><td>won</td></tr></table>"
FINALS = {"1970": (("Semi Final", "Carlton", 90, 12, "80,100", "Fitzroy", 80), ("Grand Final", "Collingwood", 101, 26, "121,696", "Carlton", 111)),
          "1971": (("Semi Final", "Carlton", 91, 11, "81,200", "Fitzroy", 70), ("Grand Final", "Collingwood", 95, 25, "118,192", "Hawthorn", 88)),
          "1956": (("Preliminary Final", "Collingwood", 95, 8, "94,104", "Footscray", 80), ("Grand Final", "Melbourne", 121, 15, "115,902", "Collingwood", 48))}


def test_another_match_of_the_same_team_is_not_the_grand_final(made, site):  # noqa: F811
    url, _ = site(lambda path, q, _: "<h1>Season</h1>" + "".join(f"<p><b>{n}</b></p>" + MATCH.format(a, p, d, c, b, r, y=path.strip("/")) for n, a, p, d, c, b, r in FINALS[path.strip("/")]) if path.strip("/") in FINALS else "<h1>Seasons</h1>")
    line = "Collingwood 7.5 101 Sat 26-Sep-1970 Crowd: 121,696 Venue: Oval"
    a = Actor([{"steps": [("goto", None, url + "1970")]}, {"done": True, "answer": "121,696", "evidence": line, "params": {"year": "1970"}}])
    with made(a) as e:
        assert e.act("What was the crowd at the 1970 Grand Final?", url, fallback=False).answer == "121,696"
        got = again(e, a, "What was the crowd at the 1971 Grand Final?", url)
        assert got.answer == "118,192" and not got.model_calls, got
        assert again(e, a, "What was the crowd at the 1956 Grand Final?", url).answer != "94,104"


def test_the_words_over_the_answer_are_the_tasks_own():
    text = "Season\nGrand Final\nA 101 Crowd: 12\nB 99\nSemi Final\nC 80 Crowd: 9"
    assert named_over("A 101 Crowd: 12", text, "What was the crowd at the {y} Grand Final?", {}) == ["grand final", 1]
    assert named_over("C 80 Crowd: 9", text, "What was the crowd at the Grand Final?", {}) is None  # "Semi" is not in the task
    assert named_over("A 101 Crowd: 12", text + "\nGrand Final", "What was the crowd at the Grand Final?", {}) is None


RIDES = {"Oblivion": ("777", "Alton Towers, England", "1,820"), "Montu": ("87", "Busch Gardens, Florida", "1,710"), "Nemo": ("91", "Alton Towers, England", "900")}


def rides(path, q, _asked):
    if path == "/s":
        name = next((n for n in RIDES if n.lower() == q["q"].lower()), "")
        if name != "Oblivion":  # the only one of its name: its page opens at once
            return f"<script>location.replace('/{RIDES[name][0]}.htm')</script>" if name else "<h1>Nothing found</h1>"
        return f"<h1>Search results</h1><ul><li><a href=/777.htm>Oblivion</a> {RIDES[name][1]}</li></ul>"
    ride = next((n for n, (i, *_) in RIDES.items() if path == f"/{i}.htm"), "")
    if ride:
        head = "Alton Towers" if ride == "Nemo" else ride
        return f"<h1>{head}</h1><p>{RIDES[ride][1]}</p><table><tr><th>Capacity</th><td>{RIDES[ride][2]} riders per hour</td></tr></table>"
    return "<h1>Rides</h1><form action=/s><input name=q type=search aria-label=Name><button>Search</button></form>"


def test_a_search_that_opens_the_only_hit_and_a_country_nobody_named(made, site):  # noqa: F811
    url, _ = site(rides)
    a = Router([{"steps": [("fill", ("textbox", "Name"), "Oblivion"), ("click", ("button", "Search"), "")]}, {"steps": [("click", ("link", "Oblivion"), "")]},
                {"done": True, "answer": "1,820 riders per hour", "evidence": "Capacity 1,820 riders per hour", "params": {"ride": "Oblivion", "country": "England"}}])
    with made(a) as e:
        assert e.act("Look up the ride Oblivion in England. What capacity does its page give?", url, fallback=False).answer == "1,820 riders per hour"
        a.said = {"ride": "Montu"}
        got = again(e, a, "how many people an hour can Montu carry", url)
        assert a.optional == ["country"] and got.answer == "1,710 riders per hour", got
        got = again(e, a, "how many people an hour can Montu carry", url)
        assert (got.answer, got.model_calls) == ("1,710 riders per hour", 0), got  # the same words again need no router
        a.said = {"ride": "Montu", "country": "england"}  # not as the task writes it: not taken for a task that names none
        assert again(e, a, "how many people an hour can the England one called Montu carry", url).answer != "1,710 riders per hour"
        a.said = {"ride": "Montu", "country": "England"}
        assert again(e, a, "how many people an hour does Montu, the one in England, carry", url).answer != "1,710 riders per hour"
        a.said = {"ride": "Nemo"}  # its number leads to a page about something else
        assert again(e, a, "how many people an hour can Nemo carry", url).answer != "900 riders per hour"


def test_what_a_task_may_leave_out():
    link = {"verb": "click", "target": {"role": "link", "name": "{ride}", "near": "{ride} {park}"}, "after": {"url": "/7.htm"}}
    skill = {"params": ["ride", "park"], "steps": [link], "start_url": "http://x/", "answer": {"pre": "Capacity "}}
    assert spare_params(skill) == ["park"]
    for ans in ({"pre": "{park} "}, {"beside": {"param": "park"}}, {"cross": {"row": "ride", "col": "park"}}):
        assert spare_params({**skill, "answer": ans}) == []
    assert spare_params({**skill, "steps": [{**link, "target": {**link["target"], "name": "Details", "by_near": True}}]}) == []


def test_ordinals_weekdays_and_the_sentence_beside():
    spec = {"kind": "pattern", "pre": "{day}{*:th} of {month}, {year} = {*:day}, ", "post": "", "answer": "13 August 1940"}
    for line, day in (("3rd of Tevet, 5722 = Sun, 10 December 1961", "10 December 1961"), ("3rd of Tevet, 5722 = Wednesday, 24 April 1929", "24 April 1929"), ("3rd of Adar, 5722 = Sun, 1 May 1961", None),
                      ("4th of Tevet, 5722 = Mon, 11 December 1961", None), ("3rd of Tevet, 5722 = Sunset, 10 December 1961", None)):
        assert read_answer(spec, line, {"day": "3", "month": "Tevet", "year": "5722"})[0] == day, line
    assert read_answer({**spec, "pre": "1st place: "}, "2nd place: Brown", {})[0] is None
    bmi, text = {"kind": "pattern", "pre": "Your BMI is ", "post": "", "answer": "25.9"}, "Your BMI is {}\nYour BMI is in the {} category."
    assert said_aside(bmi, text.format("25.9", "overweight"), {}) == ["in the "]
    every: list[str] = []
    assert read_answer({**bmi, "aside": ["in the "]}, text.format("31.2", "obese"), {}, every_one=every)[0] == "31.2" and every == ["31.2"]
    every = []
    read_answer({**bmi, "aside": ["in the "]}, "Your BMI is in the news\nYour BMI is 31.2", {}, every_one=every)
    assert len(every) == 2  # not in the learned order: which of them is meant is not known
    assert said_aside({**bmi, "pre": ""}, text.format("25.9", "overweight"), {}) == []
