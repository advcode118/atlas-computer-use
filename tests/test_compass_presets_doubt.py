"""Pages on which a saved route could send or say something old. Each is done twice: by a task that books (as before presets: the
model is asked and nothing is sent), and by one that only looks up, which sends the new values, all of them, or asks the model."""
from __future__ import annotations

import calendar
from datetime import date, timedelta

import pytest

from compass.actions import same_but_bracket, says_place
from compass.guards import only_asks
from tests.test_compass_actions import Actor, _eng
from tests.test_compass_presets import _again
from tests.test_compass_replay_waits import LONG, site  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")

SEX = "<fieldset><legend>Sex</legend><label><input type=radio name=sex value=m checked> Male</label><label><input type=radio name=sex value=f> Female</label></fieldset>"
D = date.today().replace(day=1) + timedelta(40)
OLD, NEW, DEAD = D.replace(day=12), D.replace(day=21), D.replace(day=20)
LOOK = [("Book", "Book", "Name"), ("Find", "Calculate", "Ref")]  # what the task starts with, the button, the box


def _town(name, value, more=""):
    return f"<label>{name} <select name={name.lower()} {more}>" + "".join(f"<option value={x[0]}{' selected' if x == value else ''}>{x}" for x in ("Boston", "Seattle")) + "</select></label>"


def _said(x):
    return f"{x.day} {calendar.month_name[x.month]} {x.year}"


def _days(hidden=True, click="day.value='{}'; document.querySelectorAll('td').forEach(x => x.className = ''); this.parentElement.className = 'chosen'"):
    cells = "".join(f"<td><button type=button onclick=\"{'' if n == DEAD.day else click.format(D.replace(day=n))}\">{n}</button></td>" + ("</tr><tr>" if n % 7 == 0 else "")
                    for n in range(1, calendar.monthrange(D.year, D.month)[1] + 1))
    return f"<div>{calendar.month_name[D.month]} {D.year}</div><table><tr>{cells}</tr></table><input type=hidden name=day id=day value={date.today()}>"


def _answer(q):
    return " / ".join(f"{k}={v}" for k, v in sorted(q.items()))


def _repeat(tmp_path, srv, turns, first, other, **kw):
    """(what the second task was told without a model or "", what it sent)"""
    actor = Actor(turns)
    eng = _eng(tmp_path, actor)
    r = eng.act(first, srv.url + "/", fallback=False, **{"commit_approved": True, **kw})
    assert r.ok, (r.reason, r.metadata.get("trace"))
    srv.log.clear()
    got = _again(eng, actor, srv, other)
    eng.close()
    return got, [p for _, p in srv.log if p.startswith("/got")]


CLICK_12 = ("click", ("button", "12"), "")
CASES = {
    # name: (form, steps before the box is filled, what is said of it the first time and then, values, sent the first time, and wanted then or None: the model)
    "the value stands in another list outside": (_town("Return", "Seattle"), [], "in Seattle", "in Boston", {"city": "Seattle"}, {"return": "S"}, None),
    "a drawn list shows it": ("<div>Pickup <div><div>Seattle</div><input role=combobox aria-label=Pickup></div></div><input type=hidden name=pick value=S>" + _town("Return", "Seattle"),
                              [], "in Seattle", "in Boston", {"city": "Seattle"}, {"pick": "S", "return": "S"}, None),
    "a counter shows it": ("<div>Guests <button type=button>-</button><span>2</span><button type=button>+</button></div><input type=hidden name=guests value=2><label>Number of nights <input type=number name=nights value=2></label>",
                           [], "for 2 guests", "for 5 guests", {"number_of_guests": "2"}, {"guests": "2", "nights": "2"}, None),
    "a later click puts it back": ("<button type=button onclick=form.reset()>Metric units</button>" + SEX, [("click", ("button", "Metric units"), "")], "of a male", "of a female", {"sex": "male"}, {"sex": "m"}, None),
    "a later choice puts it back": (SEX + "<button type=button onclick=1>Metric units</button><label>Country <select name=c onchange=\"document.querySelector('[value=m]').checked = true\"><option>Chile<option>Norway</select></label>",
                                    [("click", ("button", "Metric units"), ""), ("choose", ("combobox", "Country"), "Norway")], "of a male", "of a female", {"sex": "male"}, {"sex": "m", "c": "Norway"}, None),
    "it puts back a drawn radio button": (
        "<div role=radiogroup aria-label=Size><div role=radio tabindex=0 aria-checked=true>Small</div><div role=radio tabindex=0 aria-checked=false>Large</div></div><input type=hidden name=size id=s value=Small>"
        "<script>const pick = e => { document.querySelectorAll('[role=radio]').forEach(x => x.setAttribute('aria-checked', x === e)); s.value = e.innerText }; document.querySelectorAll('[role=radio]').forEach(e => e.onclick = () => pick(e))</script>"
        + _town("Port", "Seattle", "onchange=\"pick(document.querySelector('[role=radio]'))\""), [("click", ("radio", "Large"), "")], "in Seattle", "in Boston", {"city": "Seattle"}, {"size": "Large", "port": "S"}, None),
    "it puts back the day": (_days() + _town("Port", "Seattle", f"onchange=\"day.value='{date.today()}'\""), [CLICK_12], f"in Seattle on {_said(OLD)}", f"in Boston on {_said(NEW)}", {"city": "Seattle"},
                             {"day": str(OLD), "port": "S"}, None),
    "a day beside a list": (_days() + _town("Port", "Seattle"), [CLICK_12], f"in Seattle on {_said(OLD)}", f"in Boston on {_said(NEW)}", {"city": "Seattle"}, {"day": str(OLD), "port": "S"}, {"day": str(NEW), "port": "B"}),
    "a day that cannot be clicked": (_days(), [CLICK_12], f"on {_said(OLD)}", f"on {_said(DEAD)}", {}, {"day": str(OLD)}, None),
    "a date that may be read two ways": ("<label>Arrival <input name=d value=05/05/2026></label>", [], "on 5 May 2026", "on 4 March 2027", {"day": "5 May 2026"}, {"d": "05/05/2026"}, None),
    "other numbers in the brackets": ("<label>Parcel <select name=size><option>Small box (1-5 kg/day)<option>Large box (6-9 kg/day)</select></label>", [("choose", ("combobox", "Parcel"), "Large box (6-9 kg/day)")],
                                      "in a large box (6-9 kg a day)", "in a small box (1.5 kg a day)", {"size": "large box (6-9 kg a day)"}, {"size": "Large box (6-9 kg/day)"}, None),
    "the same in the brackets": ("<label>Parcel <select name=size><option>Small box (1-5 kg/day)<option>Large box (6-9 kg/day)</select></label>", [("choose", ("combobox", "Parcel"), "Large box (6-9 kg/day)")],
                                 "in a large box (6-9 kg a day)", "in a small box (1-5 kg a day)", {"size": "large box (6-9 kg a day)"}, {"size": "Large box (6-9 kg/day)"}, {"size": "Small box (1-5 kg/day)"}),
}


@pytest.mark.parametrize(("verb", "button", "box"), LOOK, ids=["books", "asks"])
@pytest.mark.parametrize("case", CASES)
def test_the_new_values_are_sent_or_the_model_is_asked(tmp_path, site, case, verb, button, box):  # noqa: F811
    form, steps, was, now, params, sent, wanted = CASES[case]
    outside = "<div>" + _town("Pickup", "Seattle") + "</div>" if "outside" in case else ""
    srv = site(lambda p, q, c: f"<h1>Done</h1>{LONG}<p>You sent: {_answer(q)}</p>" if p == "/got" else
               f"<h1>Form</h1>{LONG}{outside}<form action=/got>{form}<label>{box} <input name=who></label><button>{button}</button></form>")
    said = _answer({**sent, "who": "Adalbert"})
    got, went = _repeat(tmp_path, srv, [{"steps": [*steps, ("fill", ("textbox", box), "Adalbert"), ("click", ("button", button), "")], "expect": f"You sent: {said}", "answer": said, "params": {"name": "Adalbert", **params}, "last": True}],
                        f"{verb} a place for Adalbert {was} and tell me what was sent", f"{verb} a place for Beatrice {now} and tell me what was sent")
    if wanted and verb != "Book":
        assert got == _answer({**wanted, "who": "Beatrice"})
    else:
        assert (got, went) == ("", [])  # nothing old was sent either


@pytest.mark.parametrize("ms", [0, 150])
def test_a_box_that_is_emptied_a_moment_later(tmp_path, site, ms):  # noqa: F811
    empties = f"setTimeout(() => town.value = '', {ms})"
    srv = site(lambda p, q, c: f"<h1>Done</h1>{LONG}<p>You sent: {_answer(q)}</p>" if p == "/got" else
               f"<h1>Form</h1><form action=/got><label>Town <input name=town id=town></label><label>Country <select name=c onchange=\"{empties}\"><option>Norway<option selected>Iceland</select></label><button>Calculate</button></form>")
    said = "c=Iceland / town=Vik"
    assert _repeat(tmp_path, srv, [{"steps": [("fill", ("textbox", "Town"), "Vik"), ("click", ("button", "Calculate"), "")], "expect": f"You sent: {said}", "answer": said, "params": {"town": "Vik", "country": "Iceland"}, "last": True}],
                   "What is sent for Vik, country Iceland", "What is sent for Moss, country Norway") == ("", [])


def _calories(form, turns_first):
    def page(p, q, c):
        return f"<h1>Result</h1>{LONG}<p>You need {int(q['age']) * 10 + (1000 if q['sex'] == 'm' else 500)} calories</p>" if p == "/got" else f"<h1>C</h1>{LONG}<form action=/got>{form}{SEX}<label>Age <input name=age></label><button>Calculate</button></form>"
    return page, [*turns_first, {"steps": [("fill", ("textbox", "Age"), "34"), ("click", ("button", "Calculate"), "")]}, {"done": True, "answer": "1340", "evidence": "You need 1340 calories", "params": {"age": "34", "sex": "male"}}]


def test_a_link_that_opens_the_form_again(tmp_path, site):  # noqa: F811
    page, turns = _calories("<a href='/?u=metric'>Metric units</a>", [{"steps": [("click", ("link", "Metric units"), "")]}])
    assert _repeat(tmp_path, site(page), turns, "What are the calories for a 34 year old male", "What are the calories for a 29 year old female") == ("", [])


@pytest.mark.parametrize(("verb", "button", "box"), LOOK, ids=["books", "asks"])
def test_a_second_page_that_starts_at_the_old_value(tmp_path, site, verb, button, box):  # noqa: F811
    on = "Continue" if verb == "Book" else "Show"
    page = lambda p, q, c: f"<h1>Done</h1>{LONG}<p>You sent: {_answer(q)}</p>" if p == "/got" else f"<h1>Page</h1>{LONG}<form action={'/got' if p == '/b' else '/b'}>{_town('Port', 'Seattle')}" + (  # noqa: E731
        f"<label>{box} <input name=who></label><button>{button}</button></form>" if p == "/b" else f"<button>{on}</button></form>")
    said = "port=S / who=Adalbert"
    turns = [{"steps": [("click", ("button", on), "")]}, {"steps": [("fill", ("textbox", box), "Adalbert"), ("click", ("button", button), "")], "expect": f"You sent: {said}", "answer": said, "params": {"name": "Adalbert", "port": "Seattle"}, "last": True}]
    assert _repeat(tmp_path, site(page), turns, f"{verb} a boat from Seattle for Adalbert and tell me what was sent", f"{verb} a boat from Boston for Beatrice and tell me what was sent") == ("", [])


@pytest.mark.parametrize("ports", [{"Bainbridge": "3", "Seattle": "7", "Clinton": "5", "Mukilteo": "14"}, {"Bainbridge": "BAI", "Seattle": "SEA", "Clinton": "CLI", "Mukilteo": "MUK"}])
@pytest.mark.parametrize("buys", [False, True])
def test_a_page_that_changes_the_other_list(tmp_path, site, ports, buys):  # noqa: F811
    """From Seattle boats go to Bainbridge only, whatever was chosen: the numbers in the address have to be those of the task's own places."""
    ok = [[ports[a], ports[b]] for a, b in (("Bainbridge", "Seattle"), ("Seattle", "Bainbridge"), ("Clinton", "Mukilteo"), ("Mukilteo", "Clinton"))]
    lists = "<option value=''>Choose" + "".join(f"<option value={v}>{k}" for k, v in ports.items())
    names = {v: k for k, v in ports.items()}

    def page(p, q, c):
        if p == "/got":
            return f"<h1>Done</h1>{LONG}<p>Your trip: {q['a']} to {q['b']}</p>"
        if p == "/fare":
            a, b = names[q["depterm"]], names[q["arrterminal"]]
            return f"<h1>Fares</h1>{LONG}" + (f"<button onclick=\"location='/got?a={a}&b={b}'\">Reserve</button>" if buys else f"<p>Your trip: {a} to {b}</p>")
        return (f"<h1>Fares</h1><label>To <select name=ddlArrterminalList id=b>{lists}</select></label><label>From <select name=ddlDeptermList id=a>{lists}</select></label>"
                f"<script>const ok={ok}; a.onchange = () => {{ if (!ok.some(x => x[0] === a.value && x[1] === b.value)) b.value = ok.find(x => x[0] === a.value)[1]; }}</script>"
                "<button onclick=\"location='/fare?depterm='+a.value+'&arrterminal='+b.value\">Get fares</button>")
    ask = ("Reserve a boat to {} from {} and tell me the trip" if buys else "What is the trip to {} from {}").format
    turns = [{"steps": [("choose", ("combobox", "To"), "Seattle"), ("choose", ("combobox", "From"), "Bainbridge"), ("click", ("button", "Get fares"), "")]}, *([{"steps": [("click", ("button", "Reserve"), "")]}] if buys else []),
             {"done": True, "answer": "Bainbridge to Seattle", "evidence": "Your trip: Bainbridge to Seattle", "params": {"from": "Bainbridge", "to": "Seattle"}}]
    (tmp_path / "2").mkdir()
    assert _repeat(tmp_path, site(page), turns, ask("Seattle", "Bainbridge"), ask("Clinton", "Seattle")) == ("", [])
    if not buys:
        assert _repeat(tmp_path / "2", site(page), turns, ask("Seattle", "Bainbridge"), ask("Clinton", "Mukilteo"))[0] == "Mukilteo to Clinton"


def test_a_choice_that_saves_itself_still_needs_a_yes(tmp_path, site):  # noqa: F811
    srv = site(lambda p, q, c: f"<h1>Price</h1>{LONG}<p>Price: ${len(q['town']) + (90 if q['d'] == 'Express' else 10)}</p>" if p == "/got" else
               f"<h1>Shop</h1>{LONG}<form action=/got><label>Delivery <select name=d onchange=\"fetch('/save?d=' + value, {{method: 'POST'}})\"><option>Express<option selected>Standard</select></label><label>Town <input name=town></label><button>Show price</button></form>")
    actor = Actor([{"steps": [("fill", ("textbox", "Town"), "Bergen"), ("click", ("button", "Show price"), "")]}, {"done": True, "answer": "$16", "evidence": "Price: $16", "params": {"town": "Bergen", "delivery": "Standard"}}])
    eng = _eng(tmp_path, actor)
    assert eng.act("What is the price to Bergen with Standard delivery", srv.url + "/", fallback=False).ok
    srv.log.clear()
    actor.turns = [{"impossible": "asked the model"}]
    r = eng.act("What is the price to Oslo with Express delivery", srv.url + "/", fallback=False)
    assert not r.ok and {p for _, p in srv.log} <= {"/", "/favicon.ico"}  # nothing saved, nothing sent
    eng.close()


def test_a_town_of_that_name_that_only_a_link_leads_to(tmp_path, site):  # noqa: F811
    head = {"Reykjavik": "<h1>Sunrise in Reykjavik, Iceland</h1>", "Paris": "<h1>Sunrise in Paris</h1><h2>Capital of France</h2><p>Looking for another one? <a href=/tx>Paris, Texas</a></p>", "Oslo": "<h1>Sunrise in Oslo, Norway</h1>"}
    srv = site(lambda p, q, c: head[q["to"]] + LONG + f"<p>Sunrise: {len(q['to'])}:44 am</p>" if p == "/got" else "<h1>Sun</h1><form action=/got><label>Town <input name=to></label><button>Show</button></form>")
    turns = [{"steps": [("fill", ("textbox", "Town"), "Reykjavik"), ("click", ("button", "Show"), "")]}, {"done": True, "answer": "9:44 am", "evidence": "Sunrise: 9:44 am", "params": {"place": "Reykjavik, Iceland"}}]
    ask = "When is sunrise in {}".format
    for n, (place, answer) in enumerate((("Paris, Texas", ""), ("Oslo, Norway", "4:44 am"))):
        (tmp_path / str(n)).mkdir()
        assert _repeat(tmp_path / str(n), srv, turns, ask("Reykjavik, Iceland"), ask(place))[0] == answer


def test_a_parcel_to_the_other_town(tmp_path, site):  # noqa: F811
    srv = site(lambda p, q, c: f"<h1>Booked: {q['to']}, Iceland</h1>{LONG}<p>Your number: 7741</p>" if p == "/got" else "<h1>Parcel</h1><form action=/got><label>Town <input name=to></label><button>Book</button></form>")
    turns = [{"steps": [("fill", ("textbox", "Town"), "Reykjavik"), ("click", ("button", "Book"), "")], "expect": "Your number: 7741", "answer": "7741", "params": {"place": "Reykjavik, Iceland"}, "last": True}]
    assert _repeat(tmp_path, srv, turns, "Book a parcel to Reykjavik, Iceland and tell me the number", "Book a parcel to Paris, Texas and tell me the number") == ("", [])


@pytest.mark.parametrize(("cell", "days"), [
    (lambda n, t: f"<div>{n}: <b>{t}</b></div>", {}),  # which is which goes by the words beside them, and their order changes
    (lambda n, t: f"<b class={n.lower()}>{t}</b> ", {8: "5:28 pm", 20: "5:40 pm"}),  # the page names them itself
    (lambda n, t: f"<b class=value{'' if n == 'Moonrise' else '2'}>{t}</b> ", {})])
def test_two_times_in_the_cell_of_a_day(tmp_path, site, cell, days):  # noqa: F811
    def page(p, q, c):
        if p == "/":
            return "<h1>Moon</h1><form action=/cal><label>Month <input type=month name=month value=2026-12></label><button>Show</button></form>"
        y, m = map(int, q["month"].split("-"))
        first, n = calendar.monthrange(y, m)
        both = lambda d: "".join(cell(*x) for x in [("Moonrise", f"5:{d + 20} pm"), ("Moonset", f"6:{d + 10} am")][::1 if d < 16 else -1])  # noqa: E731
        cells = ["<td></td>"] * ((first + 1) % 7) + [f"<td><p>{d}</p>{both(d)}</td>" for d in range(1, n + 1)]
        cells += ["<td></td>"] * (-len(cells) % 7)
        return f"<h1>Moon calendar</h1>{LONG}<h2>{calendar.month_name[m]} {y}</h2><table>" + "".join("<tr>" + "".join(cells[i:i + 7]) + "</tr>" for i in range(0, len(cells), 7)) + "</table>"
    turns = [{"steps": [("fill", ("textbox", "Month"), "2027-03"), ("click", ("button", "Show"), "")]}, {"done": True, "answer": "5:25 pm", "evidence": "5:25 pm", "params": {"date": "5 March 2027"}}]
    for day in (8, 20):
        (tmp_path / str(day)).mkdir()
        assert _repeat(tmp_path / str(day), site(page), turns, "When is moonrise on 5 March 2027", f"When is moonrise on {day} April 2027")[0] == days.get(day, "")


def test_an_order_that_asks_first(tmp_path, site):  # noqa: F811
    srv = site(lambda p, q, c: f"<h1>Done</h1>{LONG}<p>You sent: {_answer(q)}</p>" if p == "/got" else f"<h1>Form</h1>{LONG}<form action=/got><button type=button onclick=form.reset()>Large print</button>"
               "<label>Room <select name=room><option>Single<option selected>Double</select></label><label>Name <input name=who></label><button>Place order</button></form>")
    said, asked = "room=Double / who=Adalbert", []
    turns = [{"steps": [("click", ("button", "Large print"), ""), ("fill", ("textbox", "Name"), "Adalbert"), ("click", ("button", "Place order"), "")], "expect": f"You sent: {said}", "answer": said, "params": {"name": "Adalbert", "room": "Double"}, "last": True}]
    assert _repeat(tmp_path, srv, turns, "Order a Double room for Adalbert and tell me what was sent", "Order a Single room for Beatrice and tell me what was sent",
                   commit_approved=False, confirm=lambda about: asked.append(about) or True) == ("", [])
    assert len(asked) == 1


def test_what_says_the_same():
    same = [("Light Exercise (1-2 days/week)", "light exercise (1-2 days a week)"), ("Swim (2 hours / week)", "swim (2 hours per week)"), ("Box (6-9 kg/day)", "box (6-9 kg a day)")]
    other = [("Box (1-5 kg)", "box (1.5 kg)"), ("Box (-5 kg/day)", "box (5 kg a day)"), ("Loan ($5/week)", "loan (\u20ac5 a week)"), ("Mix (2 eggs, 3 cups/day)", "mix (3 eggs, 2 cups a day)"), ("Run (1-2 days/week)", "walk (1-2 days a week)"),
             ("Light (1-2 days/week)", "light (1-2 days a month)"), ("Plan (5 days/week)", "plan (5 days)")]
    assert all(same_but_bracket(a, b) for a, b in same) and not any(same_but_bracket(a, b) for a, b in other)
    assert says_place("March 2027 - Reykjav\u00edk, Iceland", "Reykjavik, Iceland") and says_place("Sun in Paris, France (Europe)", "Paris, France") and says_place("anything", "Paris")
    for text, value in (("Bissau, Guinea-Bissau", "Bissau, Guinea"), ("Malabo, Equatorial Guinea", "Malabo, Guinea"), ("Bissau, Guinea Bissau", "Bissau, Guinea"), ("Paris", "Paris, Texas"), ("Paris, France\nNot Paris, Texas", "Paris, Texas"), ("", "Paris, Texas")):
        assert not says_place(text, value), text


def test_which_tasks_only_ask():
    step = lambda verb, name, **kw: {"verb": verb, "target": {"name": name}, **kw}  # noqa: E731
    go = step("click", "Get fares", asks=True, sends=["POST /fares"])
    assert only_asks("What is the fare", "https://a.org/", [step("choose", "From", sends=["POST /count"]), go])
    for task, rows in (("Book a seat", [go]), ("Please reserve a seat", [go]), ("Rent a car", [go]), ("What is the fare", [step("click", "Go on", asks=False)]), ("What is the fare", [{**go, "commits": "pay"}]),
                       ("What is the fare", [step("click", "Calculate and save", asks=True)]), ("What is the fare", [step("fill", "Your name"), go]), ("What is the fare", [step("upload", "File"), go])):
        assert not only_asks(task, "https://a.org/", rows), (task, rows)
