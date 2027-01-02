"""The same task with another value runs by the saved route: what belongs to the first value alone is not kept as if it were the site's."""
from __future__ import annotations

import re

import pytest

from compass import act_runner
from compass.act_agent import AgentActions
from compass.actions import part_of, read_answer, says_fixed, site_of, went_to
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
    (_entries, 'When was the entry titled "{title}" first published? Give it like Mon Jan 1, 2001.', [("fill", "Find", "The Chinese Room Argument"), SEARCH, ("click", "The Chinese Room Argument", "")],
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
        assert went_to("https://s.test/compound/2519", "/compound/3672", before, "https://s.test" + there, {"compound": "Caffeine"}, "Caffeine") is right, there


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


# Another agent's cases against these rules: each gave a wrong answer, or a click too many, before the rule was made narrower.

def test_review_1a_went_to_matches_from_or_back_query_param(tmp_path, site):  # noqa: F811
    assert went_to(
        "https://s.test/r?entry=/entries/sorites/&from=/entries/chinese-room/",
        "/entries/chinese-room",
        "https://s.test/search?q=sorites",
        "https://s.test/entries/chinese-room/",
    ) is False

    entries = {
        "Logic": ("logic", "First published Fri Mar 19, 2004; substantive revision Wed Oct 23, 2024"),
        "Sorites": ("sorites", "First published Fri Jan 17, 1997; substantive revision Tue Aug 26, 2025"),
    }

    def pages(path, q):
        if path == "/":
            return FORM
        if path == "/r" and "entry" in q:
            # Simulate a broken redirect / bounce back to `from` for Sorites
            if "sorites" in q["entry"]:
                return (q["from"],)
            return (q["entry"],)
        if path == "/r":
            name = next((n for n in entries if n == q["q"]), None)
            slug = entries[name][0]
            return f"<h1>Results</h1><p><a href='/r?entry=/entries/{slug}/&from=/entries/logic/'>{name}</a></p>"
        name = next(n for n, (slug, _) in entries.items() if f"/entries/{slug}/" == path)
        return f"<h1>{name}</h1><p>{entries[name][1]}</p><p>Related: Sorites</p>"

    url, acts = site(pages), AgentActions(_eng(tmp_path, Actor([])))
    task = 'When was the entry titled "{title}" first published?'
    sid = acts.start(task.format(title="Logic"), f"{url}/", values={"title": "Logic"})["session_id"]
    for verb, name, value in (("fill", "Find", "Logic"), SEARCH, ("click", "Logic", "")):
        el = next(e["i"] for e in acts._sessions[sid].obs["els"] if e.get("name") == name)
        assert acts.step(sid, [{"verb": verb, "el": el, "value": value}])["ok"]
    assert acts.done(sid, "Fri Mar 19, 2004", entries["Logic"][1])["learned"]

    out = acts.start(task.format(title="Sorites"), f"{url}/", values={"title": "Sorites"})
    if out.get("session_id"):
        acts.close(out["session_id"])
    assert out.get("answer") != "Fri Mar 19, 2004", out


def test_review_1b_went_to_accepts_other_param_as_final_segment(tmp_path, site):  # noqa: F811
    assert went_to(
        "https://s.test/listings/le-bristol",
        "/listings/ritz",
        "https://s.test/search?q=le-bristol",
        "https://s.test/listings/paris",
        {"hotel": "Le Bristol", "city": "Paris"},
    ) is False

    def pages(path, q):
        if path == "/":
            return "<form action=/r><label>Hotel <input name=h></label><label>City <input name=c></label><button>Search</button></form>"
        if path == "/r":
            slug = q["h"].lower().replace(" ", "-")
            return f"<h1>Results in {q['c']}</h1><p><a href='/listings/{slug}'>{q['h']}</a></p>"
        if path == "/listings/ritz":
            return "<h1>Ritz</h1><p>City: Paris</p><p>Guest rating: 4.8</p>"
        if path == "/listings/lutetia":
            return ("/listings/paris",)  # redirects to city directory instead of hotel
        if path == "/listings/paris":
            return "<h1>Paris</h1><p>Hotels: Lutetia, Ritz</p><p>Guest rating: 4.1</p>"
        return "<h1>404</h1>"

    url, acts = site(pages), AgentActions(_eng(tmp_path, Actor([])))
    task = "What is the guest rating of {hotel} in {city}?"
    vals1 = {"hotel": "Ritz", "city": "Paris"}
    sid = acts.start(task.format(**vals1), f"{url}/", values=vals1)["session_id"]
    for verb, name, value in (("fill", "Hotel", "Ritz"), ("fill", "City", "Paris"), SEARCH, ("click", "Ritz", "")):
        el = next(e["i"] for e in acts._sessions[sid].obs["els"] if e.get("name") == name)
        assert acts.step(sid, [{"verb": verb, "el": el, "value": value}])["ok"]
    assert acts.done(sid, "4.8", "Guest rating: 4.8")["learned"]

    vals2 = {"hotel": "Lutetia", "city": "Paris"}
    out = acts.start(task.format(**vals2), f"{url}/", values=vals2)
    if out.get("session_id"):
        acts.close(out["session_id"])
    assert out.get("answer") != "4.1", out


def test_review_2a_another_one_code_re_ignorecase():
    spec = {"kind": "pattern", "pre": "G04BD09 {drug} ", "post": " O", "answer": "40 mg"}
    page = "M03BX02 tizanidine 12 mg P\nmax-24h tizanidine 36 mg O"
    ans, line = read_answer(spec, page, {"drug": "tizanidine"})
    assert ans != "36 mg", (ans, line)


def test_review_2b_another_one_day_ignores_month_in_task(tmp_path, site):  # noqa: F811
    data = {
        "Acme": "Closing price Mar 19, 2024: $100",
        "Beta": "Closing price Aug 26, 2025: $250",
    }
    url = site(lambda path, q: FORM if path == "/" else f"<h1>{q['q']}</h1><p>{data[q['q']]}</p>")
    actor = Actor([
        {"steps": [("fill", ("textbox", "Find"), "Acme"), ("click", ("button", "Search"), "")], "params": {"stock": "Acme"}},
        {"done": True, "answer": "$100", "evidence": "Closing price Mar 19, 2024: $100"},
    ])
    eng = _eng(tmp_path, actor)
    ask = "What was the March closing price of {}?"
    assert eng.act(ask.format("Acme"), f"{url}/", fallback=False).learned
    r = eng.act(ask.format("Beta"), f"{url}/", fallback=False)
    assert r.answer != "$250", (r.answer, r.reason, r.metadata)


def test_review_3a_end_part_bypasses_is_headed_for_short_or_digit_prefix(tmp_path, site):  # noqa: F811
    added = {"stats.trim_mean": "1.6.0", "d3.direct": "1.9.0"}

    def pages(path, q):
        if path == "/":
            return FORM
        if path == "/r":
            return "<h1>Results</h1>" + "".join(
                f"<p><a href='/api/{'mstats.other' if n == 'd3.direct' else n}.html'>{n.split('.')[1]}</a></p>"
                for n in added if n.endswith(q["q"])
            )
        name = path.removeprefix("/api/").removesuffix(".html")
        return f"<h1>{name.split('.')[1] if name in added else 'direct'}</h1><p>Added in version: {added.get(name, '0.1.0')}</p>"

    url, acts = site(pages), AgentActions(_eng(tmp_path, Actor([])))
    task = "Which version added the function {title}?"
    sid = acts.start(task.format(title="stats.trim_mean"), f"{url}/", values={"title": "stats.trim_mean"})["session_id"]
    for verb, name, value in (("fill", "Find", "trim_mean"), SEARCH, ("click", "trim_mean", "")):
        el = next(e["i"] for e in acts._sessions[sid].obs["els"] if e.get("name") == name)
        assert acts.step(sid, [{"verb": verb, "el": el, "value": value}])["ok"]
    assert acts.done(sid, "1.6.0", "Added in version: 1.6.0")["learned"]

    out = acts.start(task.format(title="d3.direct"), f"{url}/", values={"title": "d3.direct"})
    if out.get("session_id"):
        acts.close(out["session_id"])
    assert out.get("answer") != "0.1.0", out


def test_review_3b_end_matches_domains_and_extensions():
    assert not part_of("com", {"site": "example.com"})
    assert not part_of("pdf", {"doc": "report.pdf"})


def test_review_4a_spec_row_clicks_wrong_column_link_wrong_answer(tmp_path, site):  # noqa: F811
    def pages(path, q):
        if path == "/":
            return FORM
        if path == "/r":
            if q["q"] == "EGLL":
                return "<h1>Airports</h1><table><tr><th>Code<th>Name<th>History</tr><tr><td>EGLL</td><td><a href='/airports/EGLL-LHR/'>Heathrow Airport</a></td><td>-</td></tr></table>"
            return ("<h1>Airports</h1><table><tr><th>Code<th>Name<th>History</tr>"
                    "<tr><td>WSSS</td><td><a href='/airports/changi/'>Changi Airport</a></td>"
                    "<td><a href='/former/WSSS/'>Old Changi</a></td></tr></table>")
        if path == "/airports/EGLL-LHR/":
            return "<h1>Heathrow Airport</h1><p>Opened in: 1946</p>"
        if path == "/former/WSSS/":
            return "<h1>Old Changi</h1><p>Opened in: 1943</p>"
        return "<h1>Changi Airport</h1><p>Opened in: 1981</p>"

    url, acts = site(pages), AgentActions(_eng(tmp_path, Actor([])))
    task = "When was the airport with the code {code} opened?"
    sid = acts.start(task.format(code="EGLL"), f"{url}/", values={"code": "EGLL"})["session_id"]
    for verb, name, value in (("fill", "Find", "EGLL"), SEARCH, ("click", "Heathrow Airport", "")):
        el = next(e["i"] for e in acts._sessions[sid].obs["els"] if e.get("name") == name)
        assert acts.step(sid, [{"verb": verb, "el": el, "value": value}])["ok"]
    assert acts.done(sid, "1946", "Opened in: 1946")["learned"]

    out = acts.start(task.format(code="WSSS"), f"{url}/", values={"code": "WSSS"})
    if out.get("session_id"):
        acts.close(out["session_id"])
    assert out.get("answer") != "1943", out


def test_review_4b_spec_row_clicks_action_link_unwanted_action(tmp_path, site):  # noqa: F811
    archived = []

    def pages(path, q):
        if path == "/":
            return FORM
        if path == "/r":
            if q["q"] == "EGLL":
                return "<h1>Airports</h1><table><tr><th>Code<th>Name<th>Action</tr><tr><td>EGLL</td><td><a href='/airports/EGLL-LHR/'>Heathrow Airport</a></td><td>Active</td></tr></table>"
            return ("<h1>Airports</h1><table><tr><th>Code<th>Name<th>Action</tr>"
                    "<tr><td>WSSS</td><td>Changi Airport</td><td><a href='/airports/WSSS/archive'>Archive</a></td></tr></table>")
        if path == "/airports/EGLL-LHR/":
            return "<h1>Heathrow Airport</h1><p>Opened in: 1946</p>"
        if path == "/airports/WSSS/archive":
            archived.append("WSSS")
            return "<h1>Archived WSSS</h1>"
        return "<h1>404</h1>"

    url, acts = site(pages), AgentActions(_eng(tmp_path, Actor([])))
    task = "When was the airport with the code {code} opened?"
    sid = acts.start(task.format(code="EGLL"), f"{url}/", values={"code": "EGLL"})["session_id"]
    for verb, name, value in (("fill", "Find", "EGLL"), SEARCH, ("click", "Heathrow Airport", "")):
        el = next(e["i"] for e in acts._sessions[sid].obs["els"] if e.get("name") == name)
        assert acts.step(sid, [{"verb": verb, "el": el, "value": value}])["ok"]
    assert acts.done(sid, "1946", "Opened in: 1946")["learned"]

    out = acts.start(task.format(code="WSSS"), f"{url}/", values={"code": "WSSS"})
    if out.get("session_id"):
        acts.close(out["session_id"])
    assert not archived, (archived, out)


def test_review_5_opens_ignores_mode_change_wrong_answer(tmp_path, site):  # noqa: F811
    visits = []

    def pages(path, q):
        if path == "/r":
            price = "50" if len(visits) == 1 else "120"
            return f"<h1>Results</h1><p>Price of {q['q']}: ${price}</p>"
        visits.append(path)
        heading = "Wholesale catalog" if len(visits) == 1 else "Retail catalog (wholesale unavailable)"
        box = f"<p>{heading}</p><form action=/r><input name=q aria-label=Item><button aria-label=Search style='width:40px;height:20px'></button></form>"
        return (f"<h1>Store</h1><button onclick=\"o.innerHTML=b.innerHTML\">Wholesale</button>"
                f"<div id=o></div><template id=b>{box}</template>")

    url, acts = site(pages), AgentActions(_eng(tmp_path, Actor([])))
    task = "What is the wholesale price of {item}?"
    sid = acts.start(task.format(item="Bolt"), f"{url}/", values={"item": "Bolt"})["session_id"]
    for verb, name, value in (("click", "Wholesale", ""), ("fill", "Item", "Bolt"), SEARCH):
        el = next(e["i"] for e in acts._sessions[sid].obs["els"] if e.get("name") == name)
        assert acts.step(sid, [{"verb": verb, "el": el, "value": value}])["ok"]
    assert acts.done(sid, "$50", "Price of Bolt: $50")["learned"]

    out = acts.start(task.format(item="Nut"), f"{url}/", values={"item": "Nut"})
    if out.get("session_id"):
        acts.close(out["session_id"])
    assert out.get("answer") != "$120", out


def test_review_6a_in_words_drops_shown_check_and_stores_wrong_fixed(tmp_path, site):  # noqa: F811
    pages = {
        "Trospium": "<h1>Trospium</h1><p>Trospium, oral route</p><p>Daily dose: 40 mg</p>",
        "Tizanidine": "<h1>Tizanidine</h1><p>Tizanidine, intravenous route</p><p>Daily dose: 12 mg</p>",
    }
    url = site(lambda path, q: FORM if path == "/" else pages[q["q"]])
    actor = Actor([
        {"steps": [("fill", ("textbox", "Find"), "Trospium"), ("click", ("button", "Search"), "")], "params": {"drug": "Trospium", "way": "oral"}},
        {"done": True, "answer": "40 mg", "evidence": "Daily dose: 40 mg"},
    ])
    eng = _eng(tmp_path, actor)
    ask = "What is the daily dose of {} taken orally?"
    assert eng.act(ask.format("Trospium"), f"{url}/", fallback=False).learned

    saved = eng.store.action_skills_for_site(site_of(url))[0]
    assert saved.get("fixed") == ["orally"], saved.get("fixed")
    assert says_fixed(saved, ask.format("Tizanidine"))

    r = eng.act(ask.format("Tizanidine"), f"{url}/", fallback=False)
    assert r.answer != "12 mg", (r.answer, r.reason, r.metadata)


def test_review_6b_neither_eats_real_negated_or_condition(tmp_path, site):  # noqa: F811
    state = {"run": 0}

    def pages(path, q):
        if path == "/":
            state["run"] += 1
            if state["run"] == 1:
                return ("<h1>Catalog</h1>"
                        "<p><a href='/p/parka'>Parka</a> (Sold out)</p>"
                        "<p><a href='/p/windbreaker'>Windbreaker</a> (In stock)</p>")
            return ("<h1>Catalog</h1>"
                    "<p><a href='/p/parka'>Parka</a> (In stock)</p>"
                    "<p><a href='/p/windbreaker'>Windbreaker</a> (Sold out)</p>")
        if path == "/p/windbreaker":
            return "<h1>Windbreaker</h1><p>Price: $85</p>"
        return "<h1>Parka</h1><p>Price: $140</p>"

    url = site(pages)
    actor = Actor([
        {"steps": [("click", ("link", "Windbreaker"), "")]},
        {"done": True, "answer": "$85", "evidence": "Price: $85"},
    ])
    eng = _eng(tmp_path, actor)
    task = "Open a product that is not sold out or discontinued and tell me its price."
    assert eng.act(task, f"{url}/", fallback=False).learned

    r = eng.act(task, f"{url}/", fallback=False)
    assert r.answer != "$85", (r.answer, r.reason, r.metadata)


def test_review_6c_known_by_above_bypasses_fresh_on_start_page(tmp_path, site):  # noqa: F811
    def pages(path, q):
        return """
        <form onsubmit="event.preventDefault(); go();">
          <label>Find <input id=q name=q></label>
          <button type=submit>Search</button>
        </form>
        <div id=out>
          <h1 id=h>Water</h1>
          <dl><dt>Polar Area</dt><dd id=v>20.2 Å²</dd></dl>
        </div>
        <script>
        function go() {
          const x = document.getElementById('q').value;
          document.getElementById('h').textContent = x;
          if (x === 'Ibuprofen') document.getElementById('v').textContent = '37.3 Å²';
          // For Caffeine, simulate failed/delayed value update while heading already changed
        }
        </script>
        """

    url = site(pages)
    actor = Actor([
        {"steps": [("fill", ("textbox", "Find"), "Ibuprofen"), ("click", ("button", "Search"), "")], "params": {"compound": "Ibuprofen"}},
        {"done": True, "answer": "37.3", "evidence": "37.3 Å²"},
    ])
    eng = _eng(tmp_path, actor)
    ask = "What is the polar area of {}, number only?"
    assert eng.act(ask.format("Ibuprofen"), f"{url}/", fallback=False).learned

    r = eng.act(ask.format("Caffeine"), f"{url}/", fallback=False)
    assert r.answer != "20.2", (r.answer, r.reason, r.metadata)


def test_review_6d_found_none_misses_long_no_results_paragraph(tmp_path, site):  # noqa: F811
    def pages(path, q):
        if path == "/":
            return FORM
        if q["q"] == "Ibuprofen":
            return "<h1>Ibuprofen</h1><p>Polar Area: 37.3 Å²</p>"
        long_none = (
            f'Your search for "{q["q"]}" did not match any documents in our chemical registry. '
            "Suggestions: Make sure all words are spelled correctly, try different or more general keywords, "
            "remove special characters or hyphenation, or browse our curated catalog below for popular reference compounds "
            "frequently inspected by researchers."
        )
        assert len(long_none) > 300
        return f"<h1>Search Results</h1><p>{long_none}</p><h2>Popular Compound: Aspirin</h2><p>Polar Area: 63.6 Å²</p>"

    url = site(pages)
    actor = Actor([
        {"steps": [("fill", ("textbox", "Find"), "Ibuprofen"), ("click", ("button", "Search"), "")], "params": {"compound": "Ibuprofen"}},
        {"done": True, "answer": "37.3 Å²", "evidence": "Polar Area: 37.3 Å²"},
    ])
    eng = _eng(tmp_path, actor)
    ask = "What is the polar area of {}?"
    assert eng.act(ask.format("Ibuprofen"), f"{url}/", fallback=False).learned

    r = eng.act(ask.format("Zebrafish"), f"{url}/", fallback=False)
    assert r.answer != "63.6 Å²", (r.answer, r.reason, r.metadata)


def test_review_7_replay_early_exit_reads_stale_placeholder_before_hydration(learned, monkeypatch):  # noqa: F811
    from benchmarks.actions_v1 import fixture

    _, actor, go = learned
    monkeypatch.setitem(
        fixture.EXTRA_PAGES,
        "/seats/oldport/2017",
        (
            "Oldport",
            "<h1>Oldport</h1><p>Votes in 2017: 34,464</p><p id=m>Majority in 2017: 0</p>"
            "<script>setTimeout(() => { document.getElementById('m').textContent = 'Majority in 2017: 15,560'; }, 1100);</script>"
            "<a href='/seats'>All seats</a>",
        ),
    )
    # Fast model reads placeholder '0' when _read_early fires at 0.25s; second reply would read '15,560'
    actor.turns += [
        {"read": {"answer": "0", "evidence": "Majority in 2017: 0"}},
        {"read": {"answer": "15,560", "evidence": "Majority in 2017: 15,560"}},
    ]
    r = go("how big was the majority in 2017 in the seat the Reds won most narrowly in 2010?")
    assert r.answer != "0", (r.answer, r.reason, r.metadata)
