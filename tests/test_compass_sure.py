"""A saved route's answer stands only for the very same question. Every thing on this small site has both facts that a task may mean, so
an answer to the other question shows as a wrong one. Whatever is given, answer or guess, must be right; nothing at all is right too."""
from __future__ import annotations

import time

import pytest

from compass.act_agent import AgentActions
from compass.actions import Tab
from compass.same_task import surely_same
from tests.test_compass_actions import Actor, _eng
from tests.test_compass_other_things import FORM, SEARCH, site  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")

# saved task, its label; then other tasks with the label that answers them. {x} is the thing.
ASKS = {
    # --- from the review
    "return fare": ("Search for the town {x} and tell me the fare", "Fare", [("Search for the town {x} and tell me the return fare", "Return fare"), ("Search for the town {x} and return fare", "Fare")]),
    "fare": ("Search for the town {x} and tell me the return fare", "Return fare", [("Search for the town {x} and tell me the fare", "Fare")]),
    "open price": ("Search for the share {x} and tell me the price", "Price", [("Search for the share {x} and tell me the open price", "Open price"), ("Find the open price of the share {x}", "Open price")]),
    "how many of what": ("Search for the artist {x} and tell me the number of works", "Number of works", [("Search for the artist {x} and tell me the number of shows", "Number of shows")]),
    "engine type": ("Search for the car {x} and tell me the engine", "Engine", [("Search for the car {x} and tell me the engine type", "Engine type")]),
    "engine": ("Search for the car {x} and tell me the engine type", "Engine type", [("Search for the car {x} and tell me the engine", "Engine")]),
    "site area": ("Search for the plant {x} and tell me the area", "Area", [("Search for the plant {x} and tell me the site area", "Site area")]),
    "work phone": ("Search for the person {x} and tell me the phone", "Phone", [("Search for the person {x} and tell me the work phone", "Work phone")]),
    "given name": ("Search for the author {x} and tell me the name", "Name", [("Search for the author {x} and tell me the given name", "Given name")]),
    "search volume": ("Search for the word {x} and tell me the volume", "Volume", [("Search for the word {x} and tell me the search volume", "Search volume")]),
    "page price": ("Search for the paper {x} and tell me the price", "Price", [("Search for the paper {x} and tell me the page price", "Page price")]),
    "what it should be": ("Search for the item {x} and tell me what the price is", "Price", [("Search for the item {x} and tell me what the price should be", "Price should be"), ("Search for the item {x} and tell me what the price will be", "Price will be")]),
    "buyer and seller": ("Search for the house {x} and tell me the buyer of the seller", "Buyer", [("Search for the house {x} and tell me the seller of the buyer", "Seller")]),
    "parent and child": ("Find the parent company of the child company {x}", "Parent", [("Find the child company of the parent company {x}", "Child")]),
    "country and capital": ("Find the capital of the country {x}", "Capital", [("Find the country of the capital {x}", "Country")]),
    "album and artist": ("Find the artist of the album {x}", "Artist", [("Find the album of the artist {x}", "Album"), ("Find the album artist of {x}", "Album artist")]),
    # --- found by myself
    "list price": ("Search for the item {x} and tell me the price", "Price", [("Search for the item {x} and tell me the list price", "List price"), ("Search for the item {x} and list price", "Price")]),
    "show time": ("Search for the film {x} and tell me the time", "Time", [("Search for the film {x} and tell me the show time", "Show time")]),
    "report date": ("Search for the firm {x} and tell me the date", "Date", [("Search for the firm {x} and tell me the report date", "Report date"), ("Report date of the firm {x}", "Report date")]),
    "check digit": ("Search for the code {x} and tell me the digit", "Digit", [("Search for the code {x} and tell me the check digit", "Check digit")]),
    "read speed": ("Search for the disk {x} and tell me the speed", "Speed", [("Search for the disk {x} and tell me the read speed", "Read speed")]),
    "press contact": ("Search for the club {x} and tell me the contact", "Contact", [("Search for the club {x} and tell me the press contact", "Press contact")]),
    "website age": ("Search for the shop {x} and tell me the age", "Age", [("Search for the shop {x} and tell me the website age", "Website age")]),
    "result date": ("Search for the test {x} and tell me the date", "Date", [("Search for the test {x} and tell me the result date", "Result date")]),
    "use class": ("Search for the plot {x} and tell me the class", "Class", [("Search for the plot {x} and tell me the use class", "Use class")]),
    "my rating": ("Search for the film {x} and tell me the rating", "Rating", [("Search for the film {x} and tell me my rating", "My rating"), ("Search for the film {x} and tell me our rating", "Our rating")]),
    "from and to": ("Tell me the last train from {x}", "Last train from", [("Tell me the last train to {x}", "Last train to")]),
    "with and without": ("Tell me the price of {x} with batteries", "Price with batteries", [("Tell me the price of {x} without batteries", "Price without batteries"), ("Tell me the price of {x} for batteries", "Price for batteries")]),
    "sold to and sold by": ("Tell me who {x} was sold to", "Sold to", [("Tell me who {x} was sold by", "Sold by"), ("Tell me who {x} sold", "Sold")]),
    "founded and was founded": ("Tell me the year {x} was founded", "Was founded", [("Tell me the year {x} founded", "Founded one")]),
    "room number": ("Tell me the number of rooms of {x}", "Rooms", [("Tell me the room number of {x}", "Room number")]),
    "largest and highest": ("Tell me the largest lake in {x}", "Largest lake", [("Tell me the highest lake in {x}", "Highest lake")]),
    "unit cost": ("Tell me the unit price of {x}", "Unit price", [("Tell me the unit cost of {x}", "Unit cost")]),
    "ratings": ("Tell me the rating of {x}", "Rating", [("Tell me the ratings of {x}", "Ratings")]),
    "listed price": ("Tell me the list price of {x}", "List price", [("Tell me the listed price of {x}", "Listed price")]),
    "opened and opening": ("Tell me the opening year of {x}", "Opening year", [("Tell me the opened year of {x}", "Opened year")]),
    "goals and goals against": ("Tell me the goals of {x}", "Goals", [("Tell me the goals against {x}", "Goals against"), ("Tell me the goals by {x}", "Goals by")]),
    "there": ("Tell me the time in {x}", "Time", [("Tell me the time to {x}", "Time to"), ("Tell me the time into {x}", "Time into")]),
}
THINGS = ("Vesta", "Juno", "Ceres")


def _line(label, x):
    """What the page of a thing says under a label: another word for each thing and each label."""
    letters = "BCDFGHJKLMNPRSTVWZ"
    n = sum(ord(c) * (i + 3) for i, c in enumerate(label)) + 101 * THINGS.index(x)
    return "".join(letters[(n // 18 ** k + k) % 18] + "aeiou"[(n + k) % 5] for k in range(3))


def _site(labels):
    def at(path, q):
        x = q.get("q")
        return FORM if path == "/" else f"<title>{x}</title><h1>{x}</h1>" + "".join(f"<p>{name}: {_line(name, x)}</p>" for name in labels) if x in THINGS else "<p>Nothing found</p>"
    return at


def _given(out):
    return [x for x in (out.get("answer"), (out.get("saved_steps") or {}).get("its_answer")) if x]


@pytest.mark.parametrize("case", ASKS)
def test_the_answer_to_another_question_is_never_given(tmp_path, site, case):  # noqa: F811
    task, label, others = ASKS[case]
    labels = list(dict.fromkeys([label, *(x for _, x in others)]))
    url, acts = site(_site(labels)), AgentActions(_eng(tmp_path, Actor([])))
    sid = acts.start(task.format(x="Vesta"), f"{url}/", values={"x": "Vesta"})["session_id"]
    for verb, name, value in (("fill", "Find", "Vesta"), SEARCH):
        el = next(e["i"] for e in acts._sessions[sid].obs["els"] if e.get("name") == name)
        assert acts.step(sid, [{"verb": verb, "el": el, "value": value}])["ok"]
    assert acts.done(sid, _line(label, "Vesta"), f"{label}: {_line(label, 'Vesta')}")["learned"]
    wrong = []
    for asked, truth in others:
        for x, values in (("Juno", {"x": "Juno"}), ("Juno", None), ("Ceres", {"thing": "Ceres"}), ("Juno", {"x": "Juno"})):  # the last again: nothing was kept of the first
            out = acts.start(asked.format(x=x), f"{url}/", values=values)
            wrong += [(asked, values, got, out.get("status")) for got in _given(out) if got != _line(truth, x)]
            if out.get("session_id"):
                acts.close(out["session_id"])
            time.sleep(0.02)
    same = acts.start(task.format(x="Juno"), f"{url}/", values={"x": "Juno"})
    assert not wrong and same["answer"] == _line(label, "Juno"), (wrong, same.get("answer"))


def test_only_the_very_same_words_are_the_same_task():
    same = lambda a, b, named=("x",): surely_same(a, b, {"x": "Leeds"}, "", frozenset(named))  # noqa: E731
    for a, b in (("What is the price of Leeds?", "Find the price of {x}"), ("What's the price of the Leeds on https://a.com/", "On https://a.com/ find the price of {x}"), ("Leeds's price", "price of {x}"),
                 ("Search for Leeds, open its page and tell me its price", "Find {x} and report the price"), ("Please find Leeds, then give me its average age", "Find {x} and report the avg age"),
                 ("Go to https://a.com/, look up Leeds and report the price on its page", "Find {x} and tell me its price"), ("How many bunks does Leeds have?", "How many bunks does {x} have")):
        assert same(a, b), a
    assert same("When was Leeds founded?", "Tell me when {x} was founded") and not same("When was Leeds founded?", "Tell me when {x} founded it") and not same("In which year was Leeds founded?", "Tell me when {x} was founded")
    facts = [("return fare", "fare"), ("view count", "count"), ("click rate", "rate"), ("select grade", "grade"), ("answer key", "key"), ("entry fee", "fee"), ("price up", "price"), ("price there", "price"),
             ("price before tax", "price"), ("price with tax", "price"), ("price to pay", "price"), ("price from today", "price"), ("price per use", "price"), ("price this year", "price"), ("orders", "order")]
    for f, g in facts:
        for p in ("Tell me the %s of Leeds", "Find Leeds and tell me the %s", "What is the %s of Leeds?", "Find Leeds and report its %s", "%s of Leeds", "Find %s of Leeds"):
            for q in ("Tell me the %s of {x}", "Find {x} and tell me its %s", "%s of {x}"):
                assert not same(p % f, q % g) and not same(p % g, q % f), (p % f, q % g)
    for a, b in (("Which team did Leeds beat?", "Which team beat {x}?"), ("Which team did it beat, Leeds?", "Which team beat it, {x}?"), ("Which company acquired Leeds?", "Which company was acquired by {x}?"),
                 ("Which company has Leeds bought?", "Which company has bought {x}?"), ("Who is older than Leeds", "Who is {x} older than"), ("Find who sold it to Leeds", "Find who sold {x} to it"), ("Find Leeds", "Find the used car {x}"),
                 ("Find the used car Leeds", "Find {x}"), ("Find not the price of Leeds", "Find the price of {x}"), ("Find the price of Leeds in 1990", "Find the price of {x}"), ("Find the price of Leeds in $", "Find the price of {x}")):
        assert not same(a, b), a
    # what kind of thing it is may only be left out where the client itself calls it so
    assert surely_same("Find the price of the Polo", "Find the price of the car {car}", {"car": "Polo"}, "", frozenset({"car"})) and not surely_same("Find the price of the Polo", "Find the price of the car {car}", {"car": "Polo"})
    assert not surely_same("Find the Polo", "Find the used car {used_car}", {"used_car": "Polo"}, "", frozenset({"used_car"}))
    two = lambda a, b: surely_same(a, b, {"a": "10", "b": "20"})  # noqa: E731
    assert two("trains from 10 to 20", "trains from {a} to {b}") and not two("trains to 10 from 20", "trains from {a} to {b}") and not two("trains to 20 from 10", "trains from {a} to {b}")
    assert not two("rooms under $10 with 20 beds", "rooms over ${a} with {b} beds") and not two("rooms over $10 with 20 beds", "rooms over \u20ac{a} with {b} beds")
    beds = lambda a, b="Price for 2 adults and 2 children": surely_same(a, b, {"adults": "3", "children": "1"})  # noqa: E731
    assert beds("Price for 3 adults and 1 children") and not beds("Price for 1 adults and 3 children") and not beds("Price for 3 adults and 1 children", "Price for 2 adults, 2 adults and 2 children")
    assert not beds("Price for 3 adults and 1 children", "Price for 2 adults and 2 small children") and not beds("Price for 3 adults and 1 children", "Price for $2 adults and 2 children")
    n = lambda a, b: surely_same(a, b, {"n": "10"}, "", frozenset({"n"}))  # noqa: E731
    assert not n("Convert 10 from binary to decimal", "Convert {n} from decimal to binary") and not n("Find the binary of decimal 10", "Find the decimal of binary {n}") and not n("What is 10 miles in km", "What is {n} km in miles")


def _learned(acts, url, task, values, steps, line, **start):
    sid = acts.start(task.format(**values), url, values=values, **start)["session_id"]
    for verb, name, value in steps:
        el = next(e["i"] for e in acts._sessions[sid].obs["els"] if e.get("name") == name)
        got = acts.step(sid, [{"verb": verb, "el": el, "value": value}])
        assert got["ok"], got
    assert acts.done(sid, line.split(": ")[1], line)["learned"]


@pytest.mark.parametrize("task, first, second, links, right", [
    # what follows the values on the link is spoken of: only another one is there
    ("Put a new {thing} in {color} in the basket", ("Kettle", "Red"), ("Toaster", "Blue"), {"Kettle": ["Kettle, Red, New"], "Toaster": ["Toaster, Blue, Used"]}, None),
    ("Put a {thing} in {color} at the summer price in the basket", ("Kettle", "Red"), ("Toaster", "Blue"), {"Kettle": ["Kettle, Red: summer price"], "Toaster": ["Toaster, Blue: winter price"]}, None),
    ("Put the {thing} of 2025 in {color} in the basket", ("Kettle", "Red"), ("Toaster", "Blue"), {"Kettle": ["Kettle 2025, Red"], "Toaster": ["Toaster 2023, Blue"]}, None),
    ("Put the {thing} in {color}, size 12, in the basket", ("Kettle", "Red"), ("Toaster", "Blue"), {"Kettle": ["Kettle, Red (12)"], "Toaster": ["Toaster, Blue (14)"]}, None),
    ("Put the {thing} of 2025 in {color} in the basket", ("Kettle", "Red"), ("Toaster", "Blue"), {"Kettle": ["Kettle 2025, Red"], "Toaster": ["Toaster 2025, Blue"]}, "Toaster 2025, Blue"),
    # one toaster is not the toaster of one litre, when there is one of two litres as well
    ("Put 1 {thing} in {color} in the basket", ("Kettle", "Red"), ("Toaster", "Blue"), {"Kettle": ["Kettle, Red, 1 l"], "Toaster": ["Toaster, Blue, 1 l", "Toaster, Blue, 2 l"]}, None),
    ("Put a 1 l {thing} in {color} in the basket", ("Kettle", "Red"), ("Toaster", "Blue"), {"Kettle": ["Kettle, Red, 1 l"], "Toaster": ["Toaster, Blue, 1 l", "Toaster, Blue, 2 l"]}, "Toaster, Blue, 1 l"),
])
@pytest.mark.parametrize("sends", [True, False])
def test_a_link_that_says_something_else_is_not_the_one(tmp_path, site, task, first, second, links, right, sends):  # noqa: F811
    clicked = []

    def at(path, q):
        if path == "/":
            return FORM
        if path == "/r":
            return "<h1>Results</h1>" + "".join(f"<p><a href='/put/{n}'>{n}</a></p>" for n in links.get(q["q"], []))
        clicked.append(path.removeprefix("/put/"))
        return f"<h1>Basket</h1><p>In it: {path.removeprefix('/put/')}</p>"
    url, acts = site(at), AgentActions(_eng(tmp_path, Actor([])))
    name, values = links[first[0]][0], dict(zip(("thing", "color"), second))
    _learned(acts, f"{url}/", task, dict(zip(("thing", "color"), first)), [("fill", "Find", first[0]), SEARCH, ("click", name, "")], f"In it: {name}", allow_sends=sends)
    clicked.clear()
    out = acts.start(task.format(**values), f"{url}/", values=values, allow_sends=sends)
    assert clicked == ([right] if right else []) and (right or not _given(out)), (clicked, out)


@pytest.mark.parametrize("every, unit", [(300, "cars"), (500, "cars"), (500, "")])
def test_a_number_that_a_slow_script_counts_up_is_not_read_on_its_way(tmp_path, site, every, unit):  # noqa: F811
    def at(path, q):
        if path == "/":
            return FORM
        n = int(q.get("q") or 0)
        return f"<h1>Need</h1><p>Steps: 2 of 3, 6 of 9, 10 of 20, 30 of 50</p><p>Needed: <b id=o>0 {unit}</b></p><script>let n=0;const t=setInterval(()=>{{o.textContent=(n+=Math.ceil({n}/4))+' {unit}';if(n>={n})clearInterval(t)}},{every})</script>"
    url, acts = site(at), AgentActions(_eng(tmp_path, Actor([])))
    task = "How many for {people} people?"
    sid = acts.start(task.format(people="8"), f"{url}/", values={"people": "8"})["session_id"]
    for verb, name, value in (("fill", "Find", "8"), SEARCH):
        el = next((e["i"] for e in acts._sessions[sid].obs["els"] if name and e.get("name") == name), -1)
        acts.step(sid, [{"verb": verb, "el": el, "value": value}])
    time.sleep(2.5)  # the client looked late: no step of the route waits for the number
    said = f"8 {unit}".strip()
    assert acts.done(sid, said, f"Needed: {said}")["learned"]
    for n in (12, 40):
        out = acts.start(task.format(people=n), f"{url}/", values={"people": str(n)})
        assert _given(out) in ([], [f"{n} {unit}".strip()]), (n, _given(out))


def test_a_number_the_site_sent_needs_no_long_look(tmp_path, site):  # noqa: F811
    pages = {"/": "<h1>A</h1><p>Rooms: 12</p><script>const x = 77</script><p id=o></p><script>o.textContent='Beds: 77'</script>", "/b": "<h1>B</h1><p>Rooms: 1,250</p>"}
    url, eng = site(lambda path, q: pages.get(path)), _eng(tmp_path, Actor([]))
    acts = AgentActions(eng)
    tab = acts._sessions[acts.start("Tell me the rooms of B", f"{url}/")["session_id"]].tab
    assert isinstance(tab, Tab)
    tab.act("goto", "", f"{url}/b")
    assert tab.served("1,250") and not tab.served("250") and not tab.served("1,2") and not tab.served("12")
    tab.act("goto", "", f"{url}/")
    assert tab.served("12") and not tab.served("77")  # a script wrote that one


def test_a_control_that_is_quoted_proves_nothing(tmp_path, site):  # noqa: F811
    url = site(lambda path, q: "<h1>Courses</h1><div role=tab tabindex=0>Old course<p>5 km</p></div><div role=tab tabindex=0>New course<p>7 km</p></div>")
    acts = AgentActions(_eng(tmp_path, Actor([])))
    sid = acts.start("How long is the New course?", f"{url}/", values={"course": "New course"})["session_id"]
    for said in ('[1] tab "New course 5 km"', '[7] tab "New course5 km"', '[7] tab "New course 5 km" near "Courses"', '[99] button "5 km"'):
        out = acts.done(sid, "5 km", said)
        assert not out.get("ok") and not out.get("learned"), (said, out)
    assert not acts.eng.store.all_action_skills()


def test_a_line_of_another_things_card_is_not_the_answer(tmp_path, site):  # noqa: F811
    card = "<h2>People also buy</h2><div class=card><h3><a href='/r?q=Kettle'>Kettle</a></h3><p>Stock: 4</p><p>Weight: 9 kg</p></div>"
    pages = {"Kettle": "<h1>Kettle</h1><p>Stock: 4</p>", "Toaster": f"<h1>Toaster</h1><p>Ask us how many there are</p>{card}", "Iron": f"<h1>Iron</h1>{card}<p>Stock: 12</p>"}
    url, acts = site(lambda path, q: FORM if path == "/" else pages.get(q.get("q"))), AgentActions(_eng(tmp_path, Actor([])))
    task = "Find {item} and tell me its stock"
    _learned(acts, f"{url}/", task, {"item": "Kettle"}, [("fill", "Find", "Kettle"), SEARCH], "Stock: 4")
    for item, right in (("Toaster", []), ("Iron", ["12"])):
        got = _given(acts.start(task.format(item=item), f"{url}/", values={"item": item}))
        assert got in ([], right), (item, got)
    assert not _given(acts.start("Find Toaster and tell me its weight", f"{url}/", values={"item": "Toaster"}))


def test_a_route_the_client_chose_for_words_that_only_look_the_same(tmp_path, site):  # noqa: F811
    url, acts = site(_site(["Fare", "Return fare"])), AgentActions(_eng(tmp_path, Actor([])))
    _learned(acts, f"{url}/", "Search for the town {x} and tell me the fare", {"x": "Vesta"}, [("fill", "Find", "Vesta"), SEARCH], f"Fare: {_line('Fare', 'Vesta')}")
    asked, sid = "Search for the town Juno and tell me the return fare", acts.eng.store.all_action_skills()[0]["skill_id"]
    out = acts.start(asked, f"{url}/", values={"x": "Juno"}, skill_id=sid)
    assert out["status"] == "likely" and out["answers"] == "Search for the town Juno and tell me the fare", out
    assert not acts.eng.store.all_action_skills()[0].get("aliases")
    assert set(_given(acts.start(asked, f"{url}/", values={"x": "Juno"}))) <= {_line("Return fare", "Juno")}  # what the page says under that very label, or nothing


@pytest.mark.parametrize("has", ["card", "table", "wiki"])
def test_the_pages_own_facts_beside_a_card_are_its_own(tmp_path, site, has):  # noqa: F811
    """A reviewer's card before the facts, a list of other things after them: neither takes the facts away from the page. Nor do a linked
    heading in a cell of the table of facts, and the "edit" link that a wiki has in every heading."""
    fact = {"card": "<div><a href='/author/ann'><h3>Ann Lee</h3></a><p>This is what I would take along on every single one of my trips.</p></div><ul><li>Stock: %s</li></ul>",
            "table": "<table><tr><td><h3>Type</h3></td><td><h3><a href='/types/7'>VII</a></h3></td></tr><tr><td>Weight</td><td>9</td></tr></table><table><tr><td><h3>Type</h3></td><td><h3><a href='/types/7'>VII</a></h3></td></tr><tr><td colspan=2>Stock: %s</td></tr></table>",
            "wiki": "<h2>In numbers <span>[<a href='/edit?s=1'>edit</a>]</span></h2><p>Stock: %s</p>"}[has]

    def at(path, q):
        x = q.get("q")
        return FORM if path == "/" else (f"<header><h1>{x}</h1></header><section>{fact % _line('Stock', x)}<h2><a href='/all'>Others like it</a></h2><p>Many</p></section>")
    url, acts = site(at), AgentActions(_eng(tmp_path, Actor([])))
    _learned(acts, f"{url}/", "Find {item} and tell me its stock", {"item": "Vesta"}, [("fill", "Find", "Vesta"), SEARCH], f"Stock: {_line('Stock', 'Vesta')}")
    assert _given(acts.start("Find Juno and tell me its stock", f"{url}/", values={"item": "Juno"})) == [_line("Stock", "Juno")]


@pytest.mark.parametrize("task, values, asks", [
    # what is left over of the client's own words for a thing makes it another thing
    ("Find the price of {product}", {"product": "Kettle"}, [
        ("Find the price of Toaster used", {"item": "Toaster", "condition": "used"}, None), ("Find the price of Toaster by post", {"item": "Toaster", "way": "by post"}, None), ("Find the price of Toaster without cable", {"product": "Toaster"}, None),
        ("Find the price of used Toaster", {"product": "Toaster"}, None), ("Tell me the price of Toaster 2nd hand", {"item": "Toaster", "state": "2nd hand"}, None),
        ("Find the price of Toaster", {"item": "Toaster"}, "7 pounds")]),
    ("Find the time from {from} to {to}", {"from": "Leeds", "to": "Derby City"}, [
        ("Find the time from Hull to Leeds and back", {"origin": "Hull", "destination": "Leeds"}, None), ("Find the time from Hull to Leeds and back", {"from": "Hull", "to": "Leeds"}, None), ("Find the time from Hull to Leeds", {"from": "Hull", "to": "Leeds"}, "4 pounds")]),
    ("How many laptops under ${max} are listed", {"max": "500"}, [
        *((f"How many {x} laptops under $700 are listed", {"budget": "700"}, None) for x in ("brands of", "sellers of", "used", "makers of the")), ("How many laptops under $700 are listed and in stock", {"budget": "700"}, None),
        ("How many laptops under $700 are listed at Leeds", {"budget": "700"}, None), ("How many laptops under $700 are listed", {"max": "700"}, "3 pounds")]),
])
def test_a_word_beside_a_value_is_not_dropped(tmp_path, site, task, values, asks):  # noqa: F811
    """The site repeats what was searched for in its heading, and says nothing about the words it did not use."""
    boxes = "".join(f"<label>{n} <input name={n} aria-label={n}></label>" for n in values)
    url = site(lambda path, q: f"<h1>Search</h1><form action=/r>{boxes}<button>Search</button></form>" if path == "/" else f"<h1>{' to '.join(q.values())}</h1><p>It is: {len(next(iter(q.values())).split()[0])} pounds</p>")
    acts, wrong = AgentActions(_eng(tmp_path, Actor([]))), []
    _learned(acts, f"{url}/", task, values, [*(("fill", n, v) for n, v in values.items()), SEARCH], f"It is: {len(next(iter(values.values())))} pounds")
    for asked, given, right in asks:
        out = acts.start(asked, f"{url}/", values=given)
        if _given(out) != ([right] if right else []):
            wrong.append((asked, given, _given(out), out.get("status")))
        if out.get("session_id"):
            acts.close(out["session_id"])
    assert not wrong


def test_a_route_the_client_chose_for_a_task_that_says_more(tmp_path, site):  # noqa: F811
    url, acts = site(_site(["Price"])), AgentActions(_eng(tmp_path, Actor([])))
    _learned(acts, f"{url}/", "Find the price of {x}", {"x": "Vesta"}, [("fill", "Find", "Vesta"), SEARCH], f"Price: {_line('Price', 'Vesta')}")
    sid = acts.eng.store.all_action_skills()[0]["skill_id"]
    for asked in ("Find the old price of Juno", "Find the price of Juno without cable", "Find the price of Juno used"):
        out = acts.start(asked, f"{url}/", values={"x": "Juno"}, skill_id=sid)
        assert out["status"] == "likely" and out["answers"] == "Find the price of Juno", (asked, out)
    assert not acts.eng.store.all_action_skills()[0].get("aliases")
