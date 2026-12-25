"""A repeat answers for the very thing the task names, on pages that show several alike."""

from contextlib import closing

import pytest

from compass import Compass
from compass.actions import named_over, read_answer, said_aside
from tests.test_compass_actions import Actor
from tests.test_compass_steps_that_fit import again, site  # noqa: F401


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


def test_ordinals_weekdays_and_the_sentence_beside():
    spec = {"kind": "pattern", "pre": "{day}{*:th} of {month}, {year} = {*:day}, ", "post": "", "answer": "13 August 1940"}
    for line, day in (("3rd of Tevet, 5722 = Sun, 10 December 1961", "10 December 1961"), ("3rd of Tevet, 5722 = Wednesday, 24 April 1929", "24 April 1929"), ("3rd of Adar, 5722 = Sun, 1 May 1961", None),
                      ("4th of Tevet, 5722 = Mon, 11 December 1961", None), ("3rd of Tevet, 5722 = Sunset, 10 December 1961", None)):
        assert read_answer(spec, line, {"day": "3", "month": "Tevet", "year": "5722"})[0] == day, line
    assert read_answer({**spec, "pre": "1st place: "}, "2nd place: Brown", {})[0] is None
    bmi, text = {"kind": "pattern", "pre": "Your BMI is ", "post": "", "answer": "25.9"}, "Your BMI is {}\nYour BMI is in the {} category."
    assert said_aside(bmi, "Your BMI is 25.9", text.format("25.9", "overweight"), {}) == "in the "
    assert said_aside({**bmi, "pre": ""}, "Your BMI is 25.9", text.format("25.9", "overweight"), {}) == ""
    for page, lines in ((text.format("31.2", "obese"), 1), ("Your BMI is in the news\nYour BMI is 31.2", 2), ("Your BMI is 31.2\nToday\nYour BMI is in the news", 2)):
        every: list[str] = []
        read_answer({**bmi, "aside": "in the ", "fresh": True}, page, {}, "Today", every_one=every)
        assert len(every) == lines, page  # elsewhere than right under it, which of them is meant is not known


@pytest.mark.parametrize("task, new, line, answer, page, wrong", [
    ("Who finished in 1st place in race {} in {}?", ("2", "1982"), "1970 1st place: Adams", "Adams", "1982 2nd place: Brown", "Brown"),
    ("Who finished in first place in race {} in {}?", ("2", "1982"), "1970 1st place: Adams", "Adams", "1982 2nd place: Brown", "Brown"),
    ("What was the opening balance for account {}? The month is {}.", ("2", "May"), "1st of April: $1,200", "$1,200", "2nd of May: $850", "$850"),
    ("What was the revenue in Australia for store {} in {}?", ("NZ", "1982"), "1970 revenue in AU, 1000s: 120", "120", "1982 revenue in NZ, 1000s: 250", "250")])
def test_words_that_only_look_like_a_value_stay(made, site, task, new, line, answer, page, wrong):  # noqa: F811
    old = ("AU" if "store" in task else "1", "April" if "month" in task else "1970")
    url, _ = site(lambda path, q, _: f"<h1>Archive</h1><p>{line if old[1] in path else page if new[1] in path else ''}</p>")
    a = Actor([{"steps": [("goto", None, f"{url}{old[1]}/{old[0]}")]}, {"done": True, "answer": answer, "evidence": line, "params": {"which": old[0], "when": old[1]}}])
    with made(a) as e:
        assert e.act(task.format(*old), url, fallback=False).answer == answer
        assert again(e, a, task.format(*new), url).answer != wrong


def test_a_date_with_another_day_and_month(made, site):  # noqa: F811
    days = {"/9/Av/5700": "9th of Av, 5700 = Tue, 13 August 1940", "/3/Tevet/5722": "3rd of Tevet, 5722 = Sun, 10 December 1961"}
    url, _ = site(lambda path, q, _: f"<h1>Dates</h1><p>{days.get(path, '')}</p>")
    a = Actor([{"steps": [("goto", None, url + "9/Av/5700")]}, {"done": True, "answer": "13 August 1940", "evidence": days["/9/Av/5700"], "params": {"day": "9", "month": "Av", "year": "5700"}}])
    with made(a) as e:
        assert e.act("Which date is 9 Av 5700?", url, fallback=False).answer == "13 August 1940"
        got = again(e, a, "Which date is 3 Tevet 5722?", url)
        assert (got.answer, got.model_calls) == ("10 December 1961", 0), got


def test_a_line_that_holds_the_same_words_is_not_the_line(made, site):  # noqa: F811
    pages = {"1970": "<p>Grand Final</p><p>Crowd: 101</p>", "1971": "<p>Semi Final</p><p>Crowd: 200</p><p>Grand Final</p><p>Previous Crowd: 200; Attendance: 330</p>"}
    url, _ = site(lambda path, q, _: "<h1>Season</h1>" + pages.get(path.strip("/"), ""))
    a = Actor([{"steps": [("goto", None, url + "1970")]}, {"done": True, "answer": "101", "evidence": "Crowd: 101", "params": {"year": "1970"}}])
    with made(a) as e:
        assert e.act("What was the crowd at the 1970 Grand Final?", url, fallback=False).answer == "101"
        assert again(e, a, "What was the crowd at the 1971 Grand Final?", url).answer != "200"
