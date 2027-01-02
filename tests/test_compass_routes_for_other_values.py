"""The same task with another value runs by the saved route: what belongs to the first value alone is not kept as if it were the site's."""
from __future__ import annotations

import re
import time

import pytest

from compass import act_runner
from compass.act_agent import AgentActions
from compass.actions import part_of, read_answer, went_to
from tests.test_compass_actions import Actor, _eng
from tests.test_compass_other_question import learned  # noqa: F401
from tests.test_compass_other_things import FORM, SEARCH, site  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")

ENTRIES = {"The Chinese Room Argument": ("chinese-room", "First published Fri Mar 19, 2004; substantive revision Wed Oct 23, 2024"),
           "Sorites Paradox": ("sorites-paradox", "First published Fri Jan 17, 1997; substantive revision Tue Aug 26, 2025"),
           "Two Histories": ("two-histories", "First published Mon Feb 3, 2003; substantive revision Tue Aug 26, 2025</p><p>First published Tue Feb 4, 2003; substantive revision Tue May 6, 2025")}


def _entries(path, q):
    if path == "/":
        return FORM
    if path == "/r" and "entry" in q:  # the site counts the click, and then sends on
        return (q["entry"],)
    if path == "/r":
        name = next((n for n in ENTRIES if n == q["q"]), None)
        return "<h1>Results</h1>" + (f"<p><a href='/r?entry=/entries/{ENTRIES[name][0]}/&rank=0'>{name}</a></p>" if name else "")
    name = next(n for n, (slug, _) in ENTRIES.items() if f"/entries/{slug}/" == path)
    return f"<h1>{name}</h1><p>{ENTRIES[name][1]}</p>"


ADDED = {"stats.trim_mean": "1.6.0", "stats.boschloo_exact": "1.7.0", "optimize.direct": "1.9.0"}


def _reference(path, q):
    if path == "/":
        return FORM
    if path == "/r":
        return "<h1>Results</h1>" + "".join(f"<p><a href='/api/{'mstats.other' if n == 'optimize.direct' else n}.html'>{n.split('.')[1]}</a></p>" for n in ADDED if n.endswith(q["q"]))
    name = path.removeprefix("/api/").removesuffix(".html")
    return f"<h1>{name.split('.')[1] if name in ADDED else 'direct'}</h1><p>Added in version: {ADDED.get(name, '0.1.0')}</p>"


@pytest.mark.parametrize("pages, task, steps, line, asked", [
    (_entries, 'When was the entry titled "{title}" first published?', [("fill", "Find", "The Chinese Room Argument"), SEARCH, ("click", "The Chinese Room Argument", "")],
     ("Fri Mar 19, 2004", ENTRIES["The Chinese Room Argument"][1]), [("The Chinese Room Argument", "Fri Mar 19, 2004"), ("Sorites Paradox", "Fri Jan 17, 1997"), ("Two Histories", None)]),
    (_reference, "Which version added the function {title}?", [("fill", "Find", "trim_mean"), SEARCH, ("click", "trim_mean", "")],
     ("1.6.0", "Added in version: 1.6.0"), [("stats.trim_mean", "1.6.0"), ("stats.boschloo_exact", "1.7.0"), ("optimize.direct", None)]),  # its link leads to another one's page
])
def test_the_route_does_another_value_without_a_model(tmp_path, site, pages, task, steps, line, asked):  # noqa: F811
    url, acts, values = site(pages), AgentActions(_eng(tmp_path, Actor([]))), {"title": asked[0][0]}
    sid = acts.start(task.format(**values), f"{url}/", values=values)["session_id"]
    for verb, name, value in steps:
        el = next(e["i"] for e in acts._sessions[sid].obs["els"] if e.get("name") == name)
        assert acts.step(sid, [{"verb": verb, "el": el, "value": value}])["ok"]
    assert acts.done(sid, *line)["learned"]
    for title, truth in asked:
        out = acts.start(task.format(title=title), f"{url}/", values={"title": title})
        assert out.get("answer") == truth, (title, out)
        if out.get("session_id"):
            acts.close(out["session_id"])


def test_a_link_says_itself_where_it_leads():
    was, before = "/entries/chinese-room", "https://s.test/search?q=x"
    for link, there, right in (("/r?entry=/entries/sorites/&rank=0", "/entries/sorites/", True), ("/r?to=https%3A%2F%2Fs.test%2Fentries%2Fsorites", "/entries/sorites", True),
                               ("/r?entry=/entries/sorites/&rank=0", "/entries/heaps/", False), ("/r?to=https%3A%2F%2Ft.test%2Fentries%2Fsorites", "/entries/sorites", False),
                               ("/r?entry=/entries/sorites/&rank=0", "/login", False), ("/r?q=sorites&rank=0", "/entries/sorites", False)):
        assert went_to("https://s.test" + link, was, before, "https://s.test" + there) is right, (link, there)
    for there, right in (("/compound/caffeine", True), ("/compound/theobromine", False), ("/login", False)):
        assert went_to("https://s.test/compound/2519", "/compound/3672", before, "https://s.test" + there, {"compound": "Caffeine"}) is right, there


def test_another_day_beside_the_answer_is_another_day_only_where_one_line_says_so():
    spec = {"kind": "pattern", "pre": "First published ", "post": "; substantive revision Wed Oct 23, 2024", "answer": "Fri Mar 19, 2004"}
    line = "First published Fri Jan 17, 1997; substantive revision Tue Aug 26, 2025"
    assert read_answer(spec, line, {}) == ("Fri Jan 17, 1997", line)
    assert read_answer(spec, line + "\n" + line.replace("Aug", "May"), {}) == (None, "")
    assert read_answer({**spec, "said": {"23", "2024"}}, line, {}) == (None, "")  # that day is in the task
    row = {"kind": "pattern", "pre": "Oct 23, 2024 ", "post": "", "answer": "7.5"}  # a row of a list: each has its own day
    assert read_answer(row, "May 2, 2025 9.1", {}) == (None, "")


def test_another_code_before_the_name_that_the_task_gives():
    spec, want = {"kind": "pattern", "pre": "G04BD09 {drug} ", "post": " O", "answer": "40 mg"}, {"drug": "tizanidine"}
    line = "M03BX02 tizanidine 12 mg O"
    assert read_answer(spec, line + "\nM03BX03 pridinol 8 mg O", want) == ("12 mg", line)
    assert read_answer(spec, line + "\nM03BX52 tizanidine 20 mg O", want) == (None, "")  # two of them: nothing says which
    assert read_answer(spec, "M03BX02 tizanidine 12 mg P", want) == (None, "") == read_answer(spec, "M03BX03 pridinol 8 mg O", want)
    assert read_answer({**spec, "pre": "G04BD09 "}, line, want) == (None, "")  # no name in the line to hold on to


@pytest.mark.parametrize("label, right", [("Polar Area", True), ("Exact Mass", False)])
def test_the_value_under_the_label_that_the_task_asks_for(tmp_path, site, label, right):  # noqa: F811
    of = {"Ibuprofen": ("37.3", "206.1"), "Caffeine": ("58.4", "194.1")}
    url = site(lambda path, q: FORM if path == "/" else f"<h1>{q['q']}</h1><dl><dt>{label if q['q'] != 'Ibuprofen' else 'Polar Area'}</dt><dd>{of[q['q']][0]} \u00c5\u00b2</dd><dt>Mass</dt><dd>{of[q['q']][1]} Da</dd></dl>")
    actor = Actor([{"steps": [("fill", ("textbox", "Find"), "Ibuprofen"), ("click", ("button", "Search"), "")], "params": {"compound": "Ibuprofen"}},
                   {"done": True, "answer": "37.3", "evidence": "37.3 \u00c5\u00b2"}])
    eng, ask = _eng(tmp_path, actor), "What is the polar area of {}, number only?"
    assert eng.act(ask.format("Ibuprofen"), f"{url}/", fallback=False).learned
    r = eng.act(ask.format("Caffeine"), f"{url}/", fallback=False)
    assert ((r.answer, r.model_calls) == ("58.4", 0)) is right, (r.reason, r.metadata)


def test_a_finding_in_a_long_text_is_no_empty_result():
    found = "Body weight was reduced by 8% in both groups. No change was found in organ weights. " * 5
    assert not act_runner.found_none("Caffeine\n" + found)
    for none in ("No results found", "Your search for caffeine did not match any documents.", "0 results"):
        assert act_runner.found_none("Search\n" + none + "\n" + found), none


def test_the_last_part_of_a_dotted_name():
    assert part_of("trim_mean", {"f": "scipy.stats.trim_mean"}) == "{f:end}"
    for typed, value in (("com", "example.com/a b"), ("14", "1.14"), ("mean", "scipy.stats.trim_mean"), ("2", "v1.2")):
        assert part_of(typed, {"f": value}) in ("", "{f:digits}"), (typed, value)


@pytest.mark.parametrize("task, choice", [("its mass in MeV, without the uncertainty or unit", False), ("the integer with no commas or units", False), ("just the number no +- or unit", False),
                                          ("is the Nile or the Amazon longer?", True), ("Do not log in. Is red or blue cheaper?", True)])
def test_or_is_no_choice_between_things_to_leave_out(task, choice):
    assert bool(re.search(r"\bor\b", act_runner._NEITHER.sub(" ", task))) is choice


def test_another_question_waits_no_longer_than_the_reading_takes(learned, monkeypatch):  # noqa: F811
    _, actor, go = learned
    monkeypatch.setattr(act_runner, "ANSWER_WAIT_S", 25.0)
    actor.turns += [{"read": {"answer": "15,560", "evidence": "Majority in 2017: 15,560"}}]
    t0 = time.monotonic()
    r = go("how big was the majority in 2017 in the seat the Reds won most narrowly in 2010?")
    assert r.answer == "15,560" and time.monotonic() - t0 < 20, r.metadata


AIRPORTS = {"EGLL": ("Heathrow Airport", "EGLL-LHR", "1946"), "WSSS": ("Changi Airport", "WSSS-SIN", "1981"), "ZZZZ": ("Nowhere Field", "nowhere", "1900")}


def _airports(path, q):
    if path == "/":
        return FORM
    if path == "/r":
        name, at, _ = AIRPORTS[q["q"]]
        return (f"<h1>Airports</h1><table><tr><th>Code<th>Name</tr><tr><td>{q['q']}</td><td><a href='/airports/{at}/'>{name}</a></td></tr>"
                f"<tr><td>{q['q']}X</td><td><a href='/airports/{q['q']}-old/'>Old {name}</a></td></tr></table>")
    name, _, year = next(x for x in AIRPORTS.values() if f"/airports/{x[1]}/" == path)
    return f"<h1>{name}</h1><p>Opened in: {year}</p>"


def test_the_row_of_another_code_has_its_link_under_another_name(tmp_path, site):  # noqa: F811
    url, acts, task, values = site(_airports), AgentActions(_eng(tmp_path, Actor([]))), "When was the airport with the code {code} opened?", {"code": "EGLL"}
    sid = acts.start(task.format(**values), f"{url}/", values=values)["session_id"]
    for verb, name, value in (("fill", "Find", "EGLL"), SEARCH, ("click", "Heathrow Airport", "")):
        assert acts.step(sid, [{"verb": verb, "el": next(e["i"] for e in acts._sessions[sid].obs["els"] if e.get("name") == name), "value": value}])["ok"]
    assert acts.done(sid, "1946", "Opened in: 1946")["learned"]
    assert acts.start(task.format(code="WSSS"), f"{url}/", values={"code": "WSSS"}).get("answer") == "1981"
    assert "answer" not in acts.start(task.format(code="ZZZZ"), f"{url}/", values={"code": "ZZZZ"})  # its link does not say the code


def test_a_value_that_the_task_says_in_another_form_is_one_of_its_words(tmp_path, site):  # noqa: F811
    pages = {n: f"<h1>{n}</h1><p>{n}, oral route</p><p>Daily dose: {d}</p>" for n, d in (("Trospium", "40 mg"), ("Tizanidine", "12 mg"))}
    url = site(lambda path, q: FORM if path == "/" else pages[q["q"]])
    actor = Actor([{"steps": [("fill", ("textbox", "Find"), "Trospium"), ("click", ("button", "Search"), "")], "params": {"drug": "Trospium", "way": "oral"}},
                   {"done": True, "answer": "40 mg", "evidence": "Daily dose: 40 mg"}])
    eng, ask = _eng(tmp_path, actor), "What is the daily dose of {} taken orally?"
    assert eng.act(ask.format("Trospium"), f"{url}/", fallback=False).learned
    r = eng.act(ask.format("Tizanidine"), f"{url}/", fallback=False)
    assert (r.answer, r.model_calls) == ("12 mg", 0), (r.reason, r.metadata)
    actor.turns += [{"impossible": "not this one"}]
    assert eng.act("What is the daily dose of Tizanidine taken rectally?", f"{url}/", fallback=False).answer is None


@pytest.mark.parametrize("opens, right", [(True, True), (False, False)])
def test_a_button_did_its_work_when_the_box_of_the_next_step_came(tmp_path, site, opens, right):  # noqa: F811
    """What came up with it the first time were the pictures of the day."""
    visits = []

    def at(path, q):
        if path == "/r":
            return f"<h1>Results</h1><p>Works by {q['q']}: {len(q['q']) * 7}</p>"
        visits.append(path)
        box = "<form action=/r><label>Artist <input name=q></label><button>Search</button></form>" if opens or len(visits) == 1 else "<p>Closed today</p>"
        today = "".join(f"<p>{x}</p>" for x in (("Piazzetta in Venice", "A water wheel", "Studies of roofs") if len(visits) == 1 else ("Undergrowth", "Landscape by a river", "Three apples")))
        return (f"<h1>Collection</h1><p>12 works</p><button onclick=\"o.innerHTML='{today}'+b.innerHTML\">Filters</button>"
                f"<div id=o></div><template id=b>{box}</template>")
    url, acts, task = site(at), AgentActions(_eng(tmp_path, Actor([]))), "How many works by {artist} are there?"
    sid = acts.start(task.format(artist="Canaletto"), f"{url}/", values={"artist": "Canaletto"})["session_id"]
    for verb, name, value in (("click", "Filters", ""), ("fill", "Artist", "Canaletto"), SEARCH):
        assert acts.step(sid, [{"verb": verb, "el": next(e["i"] for e in acts._sessions[sid].obs["els"] if e.get("name") == name), "value": value}])["ok"]
    assert acts.done(sid, "63", "Works by Canaletto: 63")["learned"]
    out = acts.start(task.format(artist="Cezanne"), f"{url}/", values={"artist": "Cezanne"})
    assert (out.get("answer") == "49") is right, out
