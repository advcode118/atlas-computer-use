"""What a form already said when the first task was done ("Male", "Seattle", a day) is set again for the next one, or the model is asked.

Each page answers with what was really sent, so a repeat that sends an old value is seen."""
from __future__ import annotations

import pytest

from compass.act_runner import presets
from tests.test_compass_actions import Actor, _eng
from tests.test_compass_replay_waits import LONG, site  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")

GO = "<button>Work it out</button>"


def _pages(form, before=""):
    """A form at / that is sent to /got, which says every value it was sent."""
    return lambda path, q, cookie: "<h1>Result</h1>" + LONG + f"<p>You sent: {' / '.join(f'{k}={v}' for k, v in q.items())}</p>" if path == "/got" else (
        f"<h1>Calculator</h1>{before}<form action=/got>{form}</form>")


def _learn(tmp_path, srv, task, steps, answer, params):
    actor = Actor([{"steps": steps, "expect": f"You sent: {answer}", "answer": answer, "params": params, "last": True}])
    eng = _eng(tmp_path, actor)
    r = eng.act(task, srv.url + "/", commit_approved=True, fallback=False)
    assert r.ok, (r.reason, r.metadata.get("trace"))
    srv.log.clear()
    return eng, actor


def _again(eng, actor, srv, task):
    """What the next task was told without a model, or "" when the model was asked."""
    calls = actor.calls
    actor.turns = [{"impossible": "asked the model"}]
    r = eng.act(task, srv.url + "/", commit_approved=True, fallback=False)
    return str(r.answer) if r.ok and actor.calls == calls else ""


def _sent(srv):
    return [p for _, p in srv.log if p == "/got"]


SEX = "<fieldset><legend>Sex</legend><label><input type=radio name=sex value=m checked> Male</label><label><input type=radio name=sex value=f> Female</label></fieldset>"
AGE = "<label>Age <input name=age></label>"
CALM = "Work out the calories for a {} year old {} and tell me what was sent"


def _calories(tmp_path, site, form, params=None):  # noqa: F811
    srv = site(_pages(form))
    return srv, *_learn(tmp_path, srv, CALM.format(34, "male"), [("fill", ("textbox", "Age"), "34"), ("click", ("button", "Work it out"), "")],
                        "sex=m / age=34", params or {"age": "34", "gender": "male"})


def test_a_radio_button_that_stood_right_is_set_for_the_next_one(tmp_path, site):  # noqa: F811
    srv, eng, actor = _calories(tmp_path, site, SEX + AGE + GO)
    assert _again(eng, actor, srv, CALM.format(29, "female")) == "sex=f / age=29"
    assert _again(eng, actor, srv, CALM.format(51, "male")) == "sex=m / age=51"
    srv.log.clear()
    assert _again(eng, actor, srv, CALM.format(40, "nonbinary")) == "" and not _sent(srv)  # no such button
    eng.close()


def test_the_member_of_another_group_is_not_taken(tmp_path, site):  # noqa: F811
    pet = "<fieldset><legend>Pet</legend><label><input type=radio name=pet value=c checked> Cat</label><label><input type=radio name=pet value=n> Neuter</label></fieldset>"
    srv = site(_pages(SEX + AGE + pet + GO))
    eng, actor = _learn(tmp_path, srv, CALM.format(34, "male"), [("fill", ("textbox", "Age"), "34"), ("click", ("button", "Work it out"), "")],
                        "sex=m / age=34 / pet=c", {"age": "34", "gender": "male"})
    assert _again(eng, actor, srv, CALM.format(40, "neuter")) == "" and not _sent(srv)
    assert _again(eng, actor, srv, CALM.format(40, "female")) == "sex=f / age=40 / pet=c"
    eng.close()


def test_drawn_radio_buttons(tmp_path, site):  # noqa: F811
    drawn = ("<div role=radiogroup aria-label=Sex><div role=radio tabindex=0 aria-checked=true>Male</div><div role=radio tabindex=0 aria-checked=false>Female</div></div>"
             "<input type=hidden name=sex value=Male id=sex><script>document.querySelectorAll('[role=radio]').forEach(e => e.onclick = () => {"
             "document.querySelectorAll('[role=radio]').forEach(x => x.setAttribute('aria-checked', x === e)); sex.value = e.innerText; })</script>")
    srv = site(_pages(drawn + AGE + GO))
    eng, actor = _learn(tmp_path, srv, CALM.format(34, "Male"), [("fill", ("textbox", "Age"), "34"), ("click", ("button", "Work it out"), "")],
                        "sex=Male / age=34", {"age": "34", "gender": "Male"})
    assert _again(eng, actor, srv, CALM.format(29, "Female")) == "sex=Female / age=29"
    eng.close()


FARE = "What is the fare from {} to {} for {} years of age"
PLACES = "".join(f"<option value={x[0]}>{x}" for x in ("Bainbridge", "Seattle", "Clinton", "Mukilteo"))
TO = f"<label>Arriving <select name=to>{PLACES.replace('value=S', 'value=S selected')}</select></label>"
FROM = f"<label>Departing <select name=from><option value=''>Choose{PLACES}</select></label>"


def test_a_list_that_stood_right_is_set_for_the_next_one(tmp_path, site):  # noqa: F811
    srv = site(_pages(FROM + TO + GO))
    eng, actor = _learn(tmp_path, srv, "What is the fare from Bainbridge to Seattle", [("choose", ("combobox", "Departing"), "Bainbridge"), ("click", ("button", "Work it out"), "")],
                        "from=B / to=S", {"a": "Bainbridge", "b": "Seattle"})
    assert _again(eng, actor, srv, "What is the fare from Mukilteo to Clinton") == "from=M / to=C"
    srv.log.clear()
    assert _again(eng, actor, srv, "What is the fare from Mukilteo to Paris") == "" and not _sent(srv)
    eng.close()


def test_a_list_nobody_set_that_has_the_value_too_makes_it_unsure(tmp_path, site):  # noqa: F811
    """"Seattle" may have been meant for the first list, and the model did not see that it says something else."""
    srv = site(_pages(FROM + TO + AGE + GO))
    eng, actor = _learn(tmp_path, srv, "What is the fare to Seattle for 34", [("fill", ("textbox", "Age"), "34"), ("click", ("button", "Work it out"), "")],
                        "to=S / age=34", {"age": "34", "b": "Seattle"})
    assert _again(eng, actor, srv, "What is the fare to Clinton for 29") == "" and not _sent(srv)
    eng.close()


def test_a_choice_the_busy_page_did_not_take_but_shows(tmp_path, site):  # noqa: F811
    """The list says Seattle already, and cannot be used while the page works on the first choice."""
    form = FROM.replace("<select", "<select onchange=\"to.disabled = true; setTimeout(() => to.disabled = false, 3900)\"") + TO.replace("<select", "<select id=to") + GO
    srv = site(_pages(form))
    eng, actor = _learn(tmp_path, srv, "What is the fare from Bainbridge to Seattle", [
        ("choose", ("combobox", "Departing"), "Bainbridge"), ("choose", ("combobox", "Arriving"), "Seattle"), ("click", ("button", "Work it out"), "")],
        "from=B / to=S", {"a": "Bainbridge", "b": "Seattle"})
    assert _again(eng, actor, srv, "What is the fare from Bainbridge to Seattle") == "from=B / to=S"
    eng.close()


BOOK = "Book the hall for {} {} and tell me what was sent"
NAME = "<label>Name <input name=who></label>"


@pytest.mark.parametrize(("form", "first", "other", "param", "sent", "now"), [
    # the box itself: another day, number or kind is set there
    ("<label>Arrival <input type=date name=d value=2026-08-04></label>", "on 4 August 2026", "on 18 March 2027", ("day", "4 August 2026"), "d=2026-08-04", "d=2027-03-18"),
    ("<label>Arrival <input name=d value=04.08.2026></label>", "on 4 August 2026", "on 18 March 2027", ("day", "4 August 2026"), "d=04.08.2026", "d=18.03.2027"),
    ("<label>Start <input type=time name=t value=19:00></label>", "at 7 pm", "at 9:30 pm", ("start", "7 pm"), "t=19:00", "t=21:30"),
    ("<label>Nights <input type=number name=n value=2></label>", "for 2 nights", "for 5 nights", ("nights", "2"), "n=2", "n=5"),
    ("<label>Room <select name=r><option>Single<option selected>Double</select></label>", "in a Double room", "in a Single room", ("room", "Double"), "r=Double", "r=Single"),
    # two that say it, or one that is not called so: nobody can tell, and the model is asked
    ("<label>Arrival <input type=date name=d value=2026-08-04></label><label>Leaving <input type=date name=e value=2026-08-04></label>",
     "on 4 August 2026", "on 18 March 2027", ("day", "4 August 2026"), "d=2026-08-04 / e=2026-08-04", ""),
    ("<label>Adults <input type=number name=a value=2></label><label>Rooms <input type=number name=r value=2></label>", "for 2 adults", "for 5 adults", ("adults", "2"), "a=2 / r=2", ""),
    ("<label>Nights <input type=number name=n value=2></label>", "for 2 guests", "for 5 guests", ("guests", "2"), "n=2", ""),
    ("<label>Nights <input type=number name=n value=2></label>", "for 2 guests", "for 5 guests", ("v1", "2"), "n=2", ""),
    ("<label>Country <input name=c value=Orange></label><label>Colour <input name=k value=Red></label>", "in Orange", "in Green", ("colour", "Orange"), "c=Orange / k=Red", ""),
    # only the month of the day: the day itself is nowhere
    ("<label>Month <input type=month name=m value=2026-08></label>", "on 4 August 2026", "on 18 March 2027", ("day", "4 August 2026"), "m=2026-08", ""),
    # a tick for something else would leave this one ticked
    ("<label><input type=checkbox name=x value=l checked> Late supper</label><label><input type=checkbox name=x value=b> Breakfast</label>", "with Late supper", "with Breakfast",
     ("extra", "Late supper"), "x=l", ""),
    # read only: it can not be another one
    ("<label>Room <input name=r value=Double readonly></label>", "in a Double room", "in a Single room", ("room", "Double"), "r=Double", "")])
def test_nothing_is_booked_with_the_old_value(tmp_path, site, form, first, other, param, sent, now):  # noqa: F811
    srv = site(_pages(form + NAME + "<button>Book</button>"))
    eng, actor = _learn(tmp_path, srv, BOOK.format("Adalbert", first), [("fill", ("textbox", "Name"), "Adalbert"), ("click", ("button", "Book"), "")],
                        f"{sent} / who=Adalbert", {"name": "Adalbert", param[0]: param[1]})
    assert _again(eng, actor, srv, BOOK.format("Beatrice", other)) == (f"{now} / who=Beatrice" if now else "")
    assert bool(_sent(srv)) == bool(now)
    eng.close()


def test_a_control_that_empties_another_box_stops_the_repeat(tmp_path, site):  # noqa: F811
    """The country is set after the town was typed, and the page then empties the town."""
    form = ("<label>Town <input name=town id=town></label><label>Country <select name=c onchange=\"town.value=''\"><option>Norway<option selected>Iceland</select></label>" + GO)
    srv = site(_pages(form))
    eng, actor = _learn(tmp_path, srv, "Weather in Vik, country Iceland", [("fill", ("textbox", "Town"), "Vik"), ("click", ("button", "Work it out"), "")],
                        "town=Vik / c=Iceland", {"town": "Vik", "country": "Iceland"})
    assert _again(eng, actor, srv, "Weather in Hofn, country Iceland") == "town=Hofn / c=Iceland"
    srv.log.clear()
    assert _again(eng, actor, srv, "Weather in Moss, country Norway") == "" and not _sent(srv)
    eng.close()


def test_the_button_in_the_row_of_the_value_is_still_chosen_by_that_row(tmp_path, site):  # noqa: F811
    """The filter says "Seattle" as well as the row whose button was clicked: setting the filter would not choose the row."""
    srv = site(lambda path, q, cookie: f"<h1>Result</h1>{LONG}<p>You sent: {q.get('go')} / who={q.get('who')}</p>" if path == "/got" else (
        "<h1>Boats</h1><form action=/got>" + NAME + "<label>Port <select><option selected>Seattle<option>Clinton</select></label><table>" + "".join(
            f"<tr><td>{x}</td><td><button name=go value={x}>Take it</button></td></tr>" for x in ("Seattle", "Clinton")) + "</table></form>"))
    eng, actor = _learn(tmp_path, srv, "Seat for Adalbert on the boat of Seattle", [("fill", ("textbox", "Name"), "Adalbert"), ("click", ("button", "Take it"), "")],
                        "Seattle / who=Adalbert", {"name": "Adalbert", "port": "Seattle"})
    assert _again(eng, actor, srv, "Seat for Beatrice on the boat of Clinton") in ("Clinton / who=Beatrice", "")
    eng.close()


def test_what_needs_a_yes_is_not_made_a_step(tmp_path, site):  # noqa: F811
    """A radio button that says "Pay now" is something the user is asked about, whoever chose it at first."""
    form = ("<fieldset><legend>Paying</legend><label><input type=radio name=p value=n checked> Pay now</label><label><input type=radio name=p value=l> Pay at the door</label></fieldset>")
    srv = site(_pages(form + NAME + GO))
    eng, actor = _learn(tmp_path, srv, "Seat for Adalbert, Pay now", [("fill", ("textbox", "Name"), "Adalbert"), ("click", ("button", "Work it out"), "")],
                        "p=n / who=Adalbert", {"name": "Adalbert", "pays": "Pay now"})
    assert _again(eng, actor, srv, "Seat for Beatrice, Pay at the door") == "" and not _sent(srv)
    eng.close()


def test_the_first_form_that_is_sent_counts(tmp_path, site):  # noqa: F811
    """The page of the result has the form again: setting the value there would leave what was sent before as it was."""
    c = {"i": 0, "kind": "list", "shows": "Seattle", "on": False, "type": "", "group": "", "field": "Arriving to", "offers": ["Seattle"], "used": False, "off": False, "personal": False,
         "about": {}, "spec": {"role": "combobox", "name": "Arriving", "near": "", "tag": "select", "type": "", "cands": []}}
    click = lambda held, **kw: {"verb": "click", "target": {"role": "button", "name": "Go"}, "before": "/", "held": held, **kw}  # noqa: E731
    got = presets.with_presets([click([c]), click([c])], {"b": "Seattle"})
    assert [r["verb"] for r in got] == ["choose", "click", "click"] and got[0]["gap"] == "{b}"
    assert presets.with_presets([click([c]), click([{**c, "field": "Home port"}])], {"b": "Seattle"}) is None  # by then it was another one
    assert presets.with_presets([click([], commits="buy"), click([c])], {"b": "Seattle"}) is None
    assert presets.with_presets([click(None), click([c])], {"b": "Seattle"}) is None  # a form too large to tell


def test_an_option_that_says_the_same_in_its_own_words(tmp_path, site):  # noqa: F811
    often = "".join(f"<option value={v}>{x}" for v, x in ((1, "None"), (2, "Light Exercise (1-2 days/week)"), (3, "Moderate Exercise (3-5 days/week)"), (4, "Heavy Exercise (6-7 days/week)"),
                                                          (5, "Swimming (2 hours/week)"), (6, "Swimming (2 hours / week)")))
    srv = site(_pages(f"<label>Activity <select name=act>{often}</select></label>{SEX}{AGE}{GO}"))
    ask = "Work out the calories for a {} at age {} with {} (metric units) and tell me what was sent"
    eng, actor = _learn(tmp_path, srv, ask.format("male", 34, "moderate exercise (3-5 days a week)"), [
        ("choose", ("combobox", "Activity"), "Moderate Exercise (3-5 days/week)"), ("fill", ("textbox", "Age"), "34"), ("click", ("button", "Work it out"), "")],
        "act=3 / sex=m / age=34", {"sex": "male", "age": "34", "activity": "moderate exercise (3-5 days a week)", "units": "metric"})
    assert _again(eng, actor, srv, ask.format("female", 29, "light exercise (1-2 days a week)")) == "act=2 / sex=f / age=29"
    srv.log.clear()
    for other in ("light exercise (3-5 days a week)", "light exercise (1-2 hours a week)", "swimming (2 hours a week)", "yoga (1-2 days a week)"):
        assert _again(eng, actor, srv, ask.format("male", 29, other)) == "" and not _sent(srv), other  # not offered, or twice
    eng.close()
