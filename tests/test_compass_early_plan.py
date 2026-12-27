"""The next steps are asked for while a page still comes to rest, and used only when they hold for the page at rest."""
from __future__ import annotations

import re
import time

import pytest

from compass.act_runner import _explicit_nav_target
from compass.engine import Compass
from tests.test_compass_actions import shop  # noqa: F401
from tests.test_compass_several import page  # noqa: F401

FILLER = "<p>Plenty of other words about nothing much stand here.</p>" * 8
KEEP = "<script>setTimeout(() => 0, 1)</script>"  # a page with a script is watched until it is at rest


class Model:
    """Answers by what the prompt shows, after ``wait`` seconds."""

    def __init__(self, say, wait=0.6):
        self.say, self.wait, self.asked = say, wait, []

    def __call__(self, **kw):
        text = kw["messages"][0]["content"]
        self.asked.append((time.monotonic(), text))
        then = self.say(text)
        time.sleep(self.wait)
        return {"text": "", "json": {"note": "", "then": then}, "usd": 0.001, "attempts": 1}


def number(text, name):
    return int(re.search(rf'\[(\d+)\][^\n]*"{re.escape(name)}"', text)[1])


def eng(tmp_path, model):
    return Compass(db_path=tmp_path / "compass.sqlite", complete=model, api_key="test-key", headless=True)


def result(answer, evidence):
    return {"answer": answer, "evidence": evidence, "params": []}


def turns(r):
    return r.metadata["trace"]["turns"]


def test_the_first_question_overlaps_the_quiet_window(tmp_path, shop, page):  # noqa: F811
    page("/kettle", KEEP + f"<h1>Kettle</h1><p>Weight: 3 kg</p>{FILLER}<script>setTimeout(() => document.body.append(document.createElement('hr')), 250)</script>")
    model = Model(lambda t: result("3 kg", "Weight: 3 kg"))
    e = eng(tmp_path, model)
    r = e.act("How heavy is the kettle?", f"{shop.url}/kettle", fallback=False)
    assert r.answer == "3 kg" and r.model_calls == 1 and turns(r)[0].get("spec_hit")  # the page went on drawing, but says the same
    assert r.metadata["trace"]["phases"]["model"] < 0.5
    e.close()


@pytest.mark.parametrize("late", ["Weight: 4 kg", "Weight with lid: 4 kg"])
def test_a_page_that_goes_on_to_say_something_about_the_task_is_asked_about_again(tmp_path, shop, page, late):  # noqa: F811
    page("/kettle", KEEP + f"<h1>Kettle</h1><p>Weight: 3 kg</p>{FILLER}<p id=x></p><script>setTimeout(() => x.innerText = '{late}', 200)</script>")
    model = Model(lambda t: result("4 kg", late) if late in t else result("3 kg", "Weight: 3 kg"))
    e = eng(tmp_path, model)
    r = e.act("What is the weight of the kettle?", f"{shop.url}/kettle", fallback=False)
    assert r.answer == "4 kg" and len(model.asked) == 2 and r.model_calls == 2  # the early question is counted as well
    e.close()


def test_an_early_value_that_is_gone_is_never_an_answer(tmp_path, shop, page):  # noqa: F811
    page("/kettle", KEEP + f"<h1>Kettle</h1><p id=x>3 kg</p>{FILLER}<script>setTimeout(() => x.innerText = '4 kg', 200)</script>")
    model = Model(lambda t: result("4 kg", "4 kg") if "4 kg" in t else result("3 kg", "3 kg"))
    e = eng(tmp_path, model)
    r = e.act("How heavy is it?", f"{shop.url}/kettle", fallback=False)
    assert r.answer == "4 kg"
    e.close()


def test_a_click_goes_to_the_same_link_when_the_numbers_have_moved(tmp_path, shop, page):  # noqa: F811
    page("/list", KEEP + f"<div id=x></div><a href='/one'>Kettle</a> <a href='/two'>Toaster</a>{FILLER}"
         "<script>setTimeout(() => x.innerHTML = '<a href=/ad aria-label=Newest style=display:inline-block;width:9px;height:9px></a> <a href=/ad2 aria-label=Careers style=display:inline-block;width:9px;height:9px></a>', 200)</script>")
    page("/one", "<p>Colour: red</p>")
    page("/two", "<p>Colour: blue</p>")
    page("/ad", "<p>Colour: wrong</p>")
    model = Model(lambda t: result("blue", "Colour: blue") if "Colour: blue" in t else {"steps": [{"verb": "click", "el": number(t, "Toaster"), "value": ""}]})
    e = eng(tmp_path, model)
    r = e.act("Which colour has the toaster?", f"{shop.url}/list", fallback=False)
    assert r.answer == "blue" and not turns(r)[0].get("spec_hit")
    e.close()


def test_opening_a_named_page_takes_no_question_and_the_next_one_overlaps(tmp_path, shop, page):  # noqa: F811
    page("/home", KEEP + f"<a href='/about'>About</a> <a href='/news'>News</a>{FILLER}")
    page("/about", KEEP + f"<h1>About</h1><p>Founded: 1987</p>{FILLER}")
    model = Model(lambda t: result("1987", "Founded: 1987"))
    e = eng(tmp_path, model)
    r = e.act("Open the About page. When was it founded? Return the year only.", f"{shop.url}/home", fallback=False)
    assert r.answer == "1987" and len(model.asked) == 1 and any(t.get("spec_hit") for t in turns(r)) and any(t.get("fast_nav") for t in turns(r))
    again = e.act("Open the About page. When was it founded? Return the year only.", f"{shop.url}/home", fallback=False)
    assert again.answer == "1987" and again.model_calls == 0
    e.close()


@pytest.mark.parametrize("task,name", [
    ("Open the About page. Who runs it?", "About"), ("Open the Vision page (under About). From which editor?", ""),
    ("Go to the Node.js page. Which version?", "Node.js"), ("Open the About page only if it is new. Who runs it?", ""),
    ("Search the docs for layouts and open the Layouts page. What is it?", ""), ("Open the first result page. What is it?", "first result"),
    ("Open the Pricing page (if signed in). What is the Pro price?", ""), ("Open the Pricing page (in case it exists). What is the Pro price?", ""),
    ("Open Python docs and report the version", "Python docs"), ("On this page, who is the architect?", ""), ("Open the cheapest kettle. What does it cost?", ""),
    ("Open the Pricing page. Before you do, select Canada. What is the Pro price?", ""), ("Open the Pricing page. Select Canada first. What is the Pro price?", ""),
    ("Open the Pricing page. What is the Pro price? Pick Canada beforehand.", ""), ("Open the Pricing page. What is the Pro price with Canada selected?", ""),
    ("Open the Pricing page and report the Pro price with Canada selected.", ""), ("Open Pricing and report the Pro price. Select Canada first.", ""),
    ('Open "Pricing" and tell me the Pro price. Before you do, select Canada.', ""), ("Open Pricing and check the Pro price", "Pricing"),
    ("Open the FAQ page. According to it, which port is used? Answer with the number.", "FAQ")])
def test_which_page_is_named(task, name):
    assert _explicit_nav_target(task) == name


def test_a_click_is_chosen_again_when_another_thing_fits_by_then(tmp_path, shop, page):  # noqa: F811
    page("/kettles", KEEP + FILLER + "<h1>Kettles</h1><article><a href='/alto'>Alto</a><p id=a>$40</p></article><article><a href='/nova'>Nova</a><p id=b>$60</p></article>"
         "<script>setTimeout(() => { a.innerText = '$65'; b.innerText = '$35' }, 200)</script>")
    page("/alto", "<p>Colour: red</p>")
    page("/nova", "<p>Colour: blue</p>")

    def say(t):
        for x in ("red", "blue"):
            if f"Colour: {x}" in t:
                return result(x, f"Colour: {x}")
        return {"steps": [{"verb": "click", "el": number(t, "Alto" if "$40" in t else "Nova"), "value": ""}]}
    e = eng(tmp_path, Model(say))
    assert e.act("What colour is the kettle under $50?", f"{shop.url}/kettles", fallback=False).answer == "blue"
    e.close()


@pytest.mark.parametrize("was,late,task", [
    ("Kettle price: 40 USD", "Now 25 USD", "What is the current price of the kettle?"), ("Kettle price: $40", "Now free", "What is the current price of the kettle?"),
    ("Weight: 3 kg", "Updated: 4 kg", "What is the weight?"), ("Stock: in stock", "Sold out", "Is it in stock?")])
def test_an_early_answer_is_not_used_when_the_page_says_anything_else_by_then(tmp_path, shop, page, was, late, task):  # noqa: F811
    page("/kettle", KEEP + f"<h1>Kettle</h1><p>{was}</p>{FILLER}<p id=x></p><script>setTimeout(() => x.innerText = '{late}', 200)</script>")
    e = eng(tmp_path, Model(lambda t: result(late, late) if late in t else result(was.split(": ")[1], was)))
    assert e.act(task, f"{shop.url}/kettle", fallback=False).answer == late
    e.close()


def test_a_row_is_known_by_a_cell_that_is_not_its_first(tmp_path, shop, page):  # noqa: F811
    rows = "".join(f"<tr><td>[img]</td><td><a href='/{n}'>{n}</a></td><td>2024</td><td>{size}</td><td>{about}</td></tr>"
                   for n, size, about in (("CHANGES", "711K", ""), ("LICENSE", "16K", ""), ("app.tar.xz", "5.3M", "Source Code"), ("NEWS", "16K", "The LICENSE")))
    page("/files", f"<h1>Files</h1><table><tr><th></th><th>Name</th><th>Date</th><th>Size</th><th>Description</th></tr>{rows}</table>")
    sizes = {"CHANGES": "711K", "LICENSE": "16K", "app.tar.xz": "5.3M", "NEWS": "16K"}

    def say(t):
        name = next(n for n in sizes if n in t.split("\n")[0])
        return {"answer": sizes[name], "evidence": next(x for x in t.split("\n") if name in x and sizes[name] in x and "\t" in x), "params": ["file=" + name]}
    model = Model(say, 0)
    e = eng(tmp_path, model)
    for _ in range(2):
        got = e.act_each("What size is listed for {file}?", list(sizes), f"{shop.url}/files")
        assert [r.answer for r in got] == list(sizes.values())
    assert len(model.asked) == 1
    page("/files", f"<table><tr><th>Name</th><th>Size</th></tr>{rows.replace('CHANGES', 'LICENSE')}</table>")  # two rows of that name
    assert e.act_each("What size is listed for {file}?", ["LICENSE"], f"{shop.url}/files")[0].model_calls > 0
    e.close()


def test_the_row_that_the_task_names_is_shown_from_far_down_a_long_page():
    from compass.actions import excerpt, task_words
    noise = "\n".join(f"The jitter variable of section {n} is described at length in the text of another chapter of this book." for n in range(120))
    text = "Intro\n" * 900 + noise + "\nPeer Variables\nVariable\tDescription\nflash\tflash status word\njitter\tfilter jitter\n" + noise
    assert "jitter\tfilter jitter".replace("\t", " ") in excerpt(text, task_words("In the Peer Variables table, what is the description of jitter?"), 5000).replace("\t", " ")


def test_two_rows_that_differ_in_case_and_two_tables_with_the_same_row(tmp_path, shop, page):  # noqa: F811
    table = lambda name, *rows: f"<h2>{name}</h2><table><tr><th>Key</th><th>Meaning</th><th>Command</th></tr>" + "".join(  # noqa: E731
        "<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows) + "</table>"
    page("/keys", table("Normal keys", ("w", "Next word", "go_word"), ("W", "Next WORD", "go_long"), ("e", "End", "go_end"))
         + table("Select keys", ("w", "Next word", "extend_word"), ("e", "End", "go_end")))
    right = {"End": "go_end", "Next word": "go_word", "Next WORD": "go_long"}

    def say(t):
        name = next(n for n in right if n in t.split("\n")[0])
        return {"answer": right[name], "evidence": next(x for x in t.split("\n") if f"\t{name}\t{right[name]}" in x), "params": ["what=" + name]}
    model = Model(say, 0)
    e = eng(tmp_path, model)
    for _ in range(2):
        got = [r.answer for names in (("End", "Next word"), ("Next WORD",)) for r in e.act_each(
            "In the Normal keys table, which command has the meaning {what}?", names, f"{shop.url}/keys")]
        assert got == list(right.values())
    assert len(model.asked) == 1
    e.close()


def test_a_link_that_changes_where_it_leads_is_followed_once_the_page_is_at_rest(tmp_path, shop, page):  # noqa: F811
    page("/home", f"<h1>Shop</h1><a id=docs href='/old'>Documentation</a>{FILLER}<script>setTimeout(() => docs.href = '/new', 235)</script>")
    page("/old", f"{FILLER}<p>Version: 1.0</p>")
    page("/new", f"{FILLER}<p>Version: 2.0</p>")
    model = Model(lambda t: result("2.0" if "Version: 2.0" in t else "1.0", "Version: 2.0" if "Version: 2.0" in t else "Version: 1.0"), 0)
    e = eng(tmp_path, model)
    for _ in range(2):
        assert e.act("Open the Documentation page. What is the version?", f"{shop.url}/home", fallback=False).answer == "2.0"
    assert len(model.asked) == 1
    e.close()


def test_who_is_first_is_read_after_the_list_was_put_in_order(tmp_path, shop, page):  # noqa: F811
    page("/people", f"<h1>Search results</h1>{FILLER}<div id=l><p><a href='/alice'>Alice</a></p><p id=b><a href='/brian'>Brian</a></p></div><script>setTimeout(() => l.prepend(b), 200)</script>")
    page("/alice", f"{FILLER}<p>Department: Biology</p>")
    page("/brian", f"{FILLER}<p>Department: Physics</p>")

    def say(t):
        for x in ("Biology", "Physics"):
            if f"Department: {x}" in t:
                return result(x, f"Department: {x}")
        return {"steps": [{"verb": "click", "el": min(number(t, "Alice"), number(t, "Brian")), "value": ""}]}
    e = eng(tmp_path, Model(say, 0.3))
    assert e.act("What is the department of the first search result?", f"{shop.url}/people", fallback=False).answer == "Physics"
    e.close()


SETTINGS = "<h2>{}</h2><table><tr><th>Setting</th><th>Default</th><th>Owner</th></tr>{}</table>"


@pytest.mark.parametrize("before,after", [
    # the name stands in another column too, there in the very same letters
    (("Production", ("Alpha", 10, "A"), ("beta", 20, "B"), ("Gamma", 99, "Beta")), None),
    # the name stands in two columns: the one that the task names counts
    (("Production", ("Alpha", 10, "Alpha"), ("Gamma", 99, "Beta"), ("Beta", 20, "B")), None),
    # another table has taken the place of the one that the task names
    (("Production", ("Alpha", 10, "A")), ("Staging", ("Alpha", 10, "A"), ("Beta", 99, "B")))])
def test_a_saved_table_is_read_by_its_own_column_and_name(tmp_path, shop, page, before, after):  # noqa: F811
    show = lambda name, *rows: page("/defaults", SETTINGS.format(name, "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)))  # noqa: E731
    show(*before)
    model = Model(lambda t: {"answer": "10", "evidence": next(x for x in t.split("\n") if "Alpha" in x and "10" in x), "params": ["setting=Alpha"]}
                  if "setting Alpha" in t else {"impossible": "not here"}, 0)
    e = eng(tmp_path, model)
    ask = lambda x: e.act(f"In the Production table, what is the Default for setting {x}?", f"{shop.url}/defaults", fallback=False)  # noqa: E731
    assert ask("Alpha").answer == "10"
    if after:
        show(*after)
    r = ask("Beta")
    assert (r.answer == "20" and r.model_calls == 0) if not after else r.status != "verified", (r.status, r.answer)
    e.close()


def test_two_tables_of_one_name_in_two_parts_of_a_page(tmp_path, shop, page):  # noqa: F811
    part = lambda name, *rows: f"<h2>{name}</h2><table><caption>Settings</caption><tr><th>Setting</th><th>Default</th><th>Owner</th></tr>" + "".join(  # noqa: E731
        "<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows) + "</table>"
    page("/both", part("Production", ("Alpha", 10, "A"), ("beta", 20, "D")) + part("Staging", ("Alpha", 10, "A"), ("Beta", 99, "B")))
    model = Model(lambda t: {"answer": "10", "evidence": next(x for x in t.split("\n") if "Alpha" in x and "10" in x), "params": ["setting=Alpha"]}
                  if "setting Alpha" in t else {"impossible": "not here"}, 0)
    e = eng(tmp_path, model)
    got = [e.act(f"In the Production table, what is the Default for setting {x}?", f"{shop.url}/both", fallback=False).answer for x in ("Alpha", "Beta")]
    assert got == ["10", "20"]
    e.close()


def test_a_page_whose_name_ends_in_page(tmp_path, shop, page):  # noqa: F811
    page("/home", f"<h1>Shop</h1><a href='/status'>Status</a> <a href='/status-page'>Status Page</a>{FILLER}")
    page("/status", "<p>Last updated: May 10</p>")
    page("/status-page", "<p>Last updated: May 15</p>")
    say = lambda t: result("May 15", "Last updated: May 15") if "May 15" in t else result("May 10", "Last updated: May 10") if "May 10" in t else {  # noqa: E731
        "steps": [{"verb": "click", "el": number(t, "Status Page"), "value": ""}]}
    for n, task in enumerate(("Open the Status Page link. When was it last updated?", "Open Status Page and tell me when it was last updated")):
        (tmp_path / str(n)).mkdir()
        e = eng(tmp_path / str(n), Model(say, 0))
        assert e.act(task, f"{shop.url}/home", fallback=False).answer == "May 15"
        e.close()


@pytest.mark.parametrize("task,body,late,first,then", [
    ("What is the cost of the selected shipping method?", "<h2>Shipping</h2><p><label><input type=radio name=ship checked>Standard: $5</label></p><p><label><input type=radio name=ship id=b>Express: $15</label></p>", "b.checked = true", "$5", "$15"),
    ("Which size is available?", "<p>Sizes: Small, Large</p><button id=s>Small</button><button id=l disabled>Large</button>", "s.disabled = true; l.disabled = false", "Small", "Large")])
def test_an_early_answer_is_not_used_when_only_a_control_is_other_by_then(tmp_path, shop, page, task, body, late, first, then):  # noqa: F811
    page("/buy", KEEP + FILLER + body + f"<script>setTimeout(() => {{ {late} }}, 200)</script>")

    def say(t):  # goes by what is checked, or can be clicked
        line = next(x for x in t.split("\n") if x.lstrip().startswith("[") and ("Standard" in x or "Small" in x))
        now = first if ("unchecked" not in line if first == "$5" else "disabled" not in line) else then
        return result(now, {"$5": "Standard: $5", "$15": "Express: $15"}.get(now, "Sizes: Small, Large"))
    e = eng(tmp_path, Model(say))
    assert e.act(task, f"{shop.url}/buy", fallback=False).answer == then
    e.close()


@pytest.mark.parametrize("learn", ["Alpha", "Gamma"])
def test_a_row_that_the_task_knows_by_two_cells_is_not_saved_by_one(tmp_path, shop, page, learn):  # noqa: F811
    rows = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in (
        ("Production", "Alpha", "10", "A"), ("Production", "beta", "20", "D"), ("Production", "Gamma", "30", "E"), ("Staging", "Alpha", "10", "A"), ("Staging", "Beta", "99", "B")))
    page("/env", f"<h1>Settings</h1><table><tr><th>Environment</th><th>Setting</th><th>Default</th><th>Owner</th></tr>{rows}</table>")
    said = {"Alpha": "10", "Beta": "20", "Gamma": "30"}

    def say(t):
        name = next(n for n in said if f"setting {n}?" in t)
        line = next(x for x in t.split("\n") if "Production" in x and name.lower() in x.lower() and said[name] in x)
        return {**result(said[name], line), "params": [f"setting={name}"]}
    e = eng(tmp_path, Model(say))
    for name in (learn, "Beta"):
        r = e.act(f"In Production, what is the Default for setting {name}?", f"{shop.url}/env", fallback=False)
        assert r.answer == said[name], (r.status, r.answer)
    e.close()


@pytest.mark.parametrize("country,opens", [('<button onclick="dest.href=\'/ca\'">Canada</button>', "$15"), ('<select onchange="dest.href=\'/ca\'"><option>USA<option>Canada</select>', "$15"),
                                           ("<button>Menu</button>", "$10")])
def test_a_named_page_waits_for_the_model_when_the_task_speaks_of_another_control(tmp_path, shop, page, country, opens):  # noqa: F811
    page("/start", f"<h1>Country</h1>{country}<p>Choose where you are.</p><a id=dest href='/us'>Pricing</a>")
    page("/us", "<h1>Pricing</h1><p>Pro price: $10</p>")
    page("/ca", "<h1>Pricing</h1><p>Pro price: $15</p>")

    def say(t):
        for x in ("$10", "$15"):
            if f"Pro price: {x}" in t:
                return result(x, f"Pro price: {x}")
        first = {"verb": "click", "el": number(t, "Canada"), "value": ""} if "<button" in country else {"verb": "choose", "el": next(int(x.split("]")[0][1:]) for x in t.split("\n") if x.startswith("[") and "options=" in x), "value": "Canada"}
        return {"steps": [first, {"verb": "click", "el": number(t, "Pricing"), "value": ""}]}
    e = eng(tmp_path, Model(say))
    r = e.act("Open the Pricing page and report the Pro price in Canada.", f"{shop.url}/start", fallback=False)
    assert r.answer == opens and any(t.get("fast_nav") for t in turns(r)) == (opens == "$10"), (r.status, r.answer)
    e.close()


def test_a_repeat_waits_for_what_a_choice_changes_last(tmp_path, shop, page):  # noqa: F811
    show = lambda day, ms: page("/ship", '<h2>Shipping calculator</h2><select aria-label="Destination" onchange="area.innerText=`Shipping to ${this.value}`; '  # noqa: E731
                                f'setTimeout(() => eta.innerText=`Estimated delivery: {day}`, {ms})"><option>United States</option><option>Canada</option></select>'
                                "<p id=area>Shipping to United States</p><p id=eta>Estimated delivery: Friday</p>")
    show("Friday", 0)
    e = eng(tmp_path, Model(lambda t: result("Friday", "Estimated delivery: Friday") if "Shipping to Canada" in t else
                            {"steps": [{"verb": "choose", "el": number(t, "Destination"), "value": "Canada"}]}))
    ask = lambda: e.act("Select Canada and tell me the estimated delivery day.", f"{shop.url}/ship", fallback=False)  # noqa: E731
    assert ask().answer == "Friday"
    show("Monday", 920)
    r = ask()
    assert r.answer == "Monday" and r.model_calls == 0, (r.status, r.answer, r.model_calls)
    e.close()


@pytest.mark.parametrize("task,answer,line,body", [
    ("Who wrote this article?", "Maya Chen", "By Maya Chen", "<header><h1>Tracing the Tides</h1><p>By Maya Chen</p></header><main><p>{}</p></main>"),
    ("Which static site generator does this blog use?", "Hugo", "Built with Hugo", "<main><p>{}</p></main><footer>Built with Hugo</footer>")])
def test_what_the_head_and_foot_of_a_page_say_is_shown(tmp_path, shop, page, task, answer, line, body):  # noqa: F811
    page("/post", body.format("The shoreline shifts with each passing season, changing which communities can use these paths."))
    e = eng(tmp_path, Model(lambda t: result(answer, line) if line in t.partition("PAGE TEXT")[2] else {"impossible": "not said"}))
    assert e.act(task, f"{shop.url}/post", fallback=False).answer == answer
    e.close()
