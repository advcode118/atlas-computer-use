"""The next steps are asked for while a page still comes to rest, and used only when they hold for the page at rest."""
from __future__ import annotations

import json
import re
import time

import pytest

from compass.act_runner import _explicit_nav_target, carried_over, drifted, known_link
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
    page("/kettle", KEEP + f"<h1>Kettle</h1><p>Weight: 3 kg</p>{FILLER}<script>setTimeout(() => x.innerText = 'Seen today by some', 250)</script><p id=x>.</p>")
    model = Model(lambda t: result("3 kg", "Weight: 3 kg"))
    e = eng(tmp_path, model)
    r = e.act("How heavy is the kettle?", f"{shop.url}/kettle", fallback=False)
    assert r.answer == "3 kg" and r.model_calls == 1 and turns(r)[0].get("spec_hit")  # a line that has nothing to do with the task changed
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
         "<script>setTimeout(() => x.innerHTML = '<a href=/ad>Our newest</a> <a href=/ad2>Careers</a>', 200)</script>")
    page("/one", "<p>Colour: red</p>")
    page("/two", "<p>Colour: blue</p>")
    page("/ad", "<p>Colour: wrong</p>")
    model = Model(lambda t: result("blue", "Colour: blue") if "Colour: blue" in t else {"steps": [{"verb": "click", "el": number(t, "Toaster"), "value": ""}]})
    e = eng(tmp_path, model)
    r = e.act("Which colour has the toaster?", f"{shop.url}/list", fallback=False)
    assert r.answer == "blue" and turns(r)[0].get("spec_hit") and len(model.asked) == 2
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


def test_a_saved_link_is_followed_before_the_start_page_is_at_rest_but_only_to_where_it_led(tmp_path, shop, page):  # noqa: F811
    busy = "<p id=n></p><script>let i = 0; const t = setInterval(() => { n.innerText = 'x'.repeat(++i); if (i > 40) clearInterval(t) }, 50)</script>"
    page("/home", busy + f"<a href='/about'>About</a>{FILLER}")
    page("/about", "<p>Founded: 1987</p>")
    page("/other", "<p>Founded: 1999</p>")
    e = eng(tmp_path, Model(lambda t: result("1987", "Founded: 1987"), 0))
    task = "Open the About page. When was it founded?"
    assert e.act(task, f"{shop.url}/home", fallback=False).learned
    r = e.act(task, f"{shop.url}/home", fallback=False)
    assert r.answer == "1987" and r.model_calls == 0 and r.elapsed_s < 1.9  # the page goes on for two seconds
    page("/home", busy + f"<a href='/other'>About</a>{FILLER}")  # now it leads elsewhere: watched as ever
    r = e.act(task, f"{shop.url}/home", fallback=False)
    assert r.answer != "1987"
    e.close()


@pytest.mark.parametrize("task,name", [
    ("Open the About page. Who runs it?", "About"), ("Open the Vision page (under About). From which editor?", "Vision"),
    ("Go to the Node.js page. Which version?", "Node.js"), ("Open the About page only if it is new. Who runs it?", ""),
    ("Search the docs for layouts and open the Layouts page. What is it?", ""), ("Open the first result page. What is it?", "first result"),
    ("Open the Pricing page (if signed in). What is the Pro price?", ""), ("Open the Pricing page (in case it exists). What is the Pro price?", ""),
    ("Open Python docs and report the version", "Python docs"), ("On this page, who is the architect?", ""), ("Open the cheapest kettle. What does it cost?", "")])
def test_which_page_is_named(task, name):
    assert _explicit_nav_target(task) == name


def obs(lines, *els, **kw):
    return {"url": "https://x.org/a", "text": "\n".join(lines), "els": [{"i": n, "role": "link", "name": x, "href": "/" + x} for n, x in enumerate(els)], **kw}


def test_what_counts_as_drift():
    many = [f"line {n}" for n in range(100)]
    assert not drifted(obs(many, "a"), obs([*many, "12 online"], "a", "b"))
    assert drifted(obs(many), obs(many[:60]))
    assert drifted(obs(many), obs([many[1], many[0], *many[2:]])) and drifted(obs(many, "a", "b"), obs(many, "b", "a"))
    assert drifted(obs(many), obs(many, alerts=["Sold out"]))
    assert drifted(obs(many), {**obs(many), "url": "https://x.org/b"})
    assert drifted(obs(many), {**obs(many), "els": [{"i": 0, "role": "button", "name": "Accept", "in_dialog": True}]})


def test_a_reply_is_dropped_when_something_new_may_be_the_answer():
    words, said = ["price", "kettle"], ["Price of the kettle: 5"]
    done = {"json": {"then": result("5", said[0])}}
    assert carried_over(done, obs(said), obs([*said, "Why the price matters"], "All prices"), words) is done
    assert carried_over(done, obs(said), obs(["Price of the kettle: 6"]), words) is None
    assert carried_over(done, obs(said), obs([*said, "Sale price now: 3"]), words) is None
    assert carried_over(done, obs(said), obs([*said, "This kettle has no price"]), words) is None
    assert carried_over({"json": {"then": result("low", "Price of the kettle: low")}}, obs(said), obs([*said, "Why the price matters"]), words) is None
    step = {"json": {"then": {"steps": [{"verb": "click", "el": 0, "value": ""}]}}}
    assert carried_over(step, obs([], "Kettle"), obs([], "Kettle", "Mug"), words)
    assert carried_over(step, obs([], "Kettle"), obs([], "Kettle", "Kettle XL"), words) is None


def test_what_is_carried_over():
    a, b = obs([], "x", "y", "z"), obs([], "new", "x", "z", "y")
    step = lambda i, verb="click": {"json": {"note": "", "then": {"steps": [{"verb": verb, "el": i, "value": ""}]}}}  # noqa: E731
    assert carried_over(step(1), a, b, [])["json"]["then"]["steps"][0]["el"] == 3
    assert carried_over(step(1), a, obs([], "x", "z"), []) is None and carried_over(step(1), a, obs([], "y", "y"), []) is None
    assert carried_over(step(0, "wait"), a, b, []) is None and carried_over(step(9), a, b, []) is None
    assert carried_over({"json": {"then": {"impossible": "no such page"}}}, a, b, []) is None
    near = lambda *xs: {**obs([]), "els": [{"i": n, "role": "button", "name": name, "near": by} for n, (name, by) in enumerate(xs)]}  # noqa: E731
    assert carried_over(step(0), near(("Search", "Choose version")), near(("Menu", ""), ("Search", "3.11")), [])["json"]["then"]["steps"][0]["el"] == 1
    assert carried_over(step(0), near(("Buy", "Mug"), ("Buy", "Pot")), near(("Buy", "Pot"), ("Buy", "Cup")), []) is None
    done = {"json": {"then": result("1", "1")}}
    assert carried_over(done, a, b, []) is done and json.dumps(step(1))


def test_which_saved_link_is_followed_at_once():
    link = {"verb": "click", "target": {"role": "link", "name": "About"}, "after": {"url": "/about"}}
    route = lambda **kw: {"start_url": "https://x.org/", "steps": [{**link, **kw}]}  # noqa: E731
    assert known_link(route(), {}) == ("About", "/about")
    assert known_link(route(after={"url": "/c/{city}"}, target={"role": "link", "name": "{city}"}), {"city": "rome"}) == ("rome", "/c/rome")
    for kw in ({"verb": "fill"}, {"after": {}}, {"after": {"url": ""}}, {"commits": "x"}, {"sends": ["POST"]}, {"target": {"role": "button", "name": "About"}},
               {"after": {"url": "/c/{id}"}}):
        assert known_link(route(**kw), {}) is None
    assert known_link({"start_url": "https://x.org/", "steps": []}, {}) is None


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


def test_a_saved_link_in_a_list_that_still_grows_is_followed_at_once(tmp_path, shop, page):  # noqa: F811
    page("/look", f"<h1>Search</h1><form action='/found'><input name=q aria-label=Word><button>Go</button></form>{FILLER}")
    slow = "<script>let n = 0; const t = setInterval(() => { const p = document.createElement('p'); p.innerText = 'Another result ' + n; document.body.append(p); if (n++ > 18) clearInterval(t) }, 100)</script>"
    page("/found", f"<h1>Results</h1>{FILLER}<p><a href='/kettle-page'>Kettle</a></p>{slow}")
    page("/kettle-page", "<h1>Kettle</h1><p>Weight: 3 kg</p>")

    def say(t):
        if "Weight: 3 kg" in t:
            return result("3 kg", "Weight: 3 kg")
        if "Results" in t:
            return {"steps": [{"verb": "click", "el": number(t, "Kettle"), "value": ""}]}
        return {"steps": [{"verb": "fill", "el": number(t, "Word"), "value": "kettle"}, {"verb": "click", "el": int(re.search(r'\[(\d+)\] button "Go"', t)[1]), "value": ""}]}
    e = eng(tmp_path, Model(say, 0))
    task = "Search for kettle and open its page. What is its weight?"
    assert e.act(task, f"{shop.url}/look", fallback=False).answer == "3 kg"
    t0 = time.monotonic()
    again = e.act(task, f"{shop.url}/look", fallback=False)
    assert again.answer == "3 kg" and again.model_calls == 0 and time.monotonic() - t0 < 2.0
    e.close()


def test_a_later_link_is_known_for_the_same_values_or_by_its_address():
    go = {"verb": "press", "after": {"url": "/s?q={q}"}}
    link = lambda to, **kw: {"start_url": "https://x.org/", "steps": [go, {"verb": "click", "target": {"role": "link", "name": "Spec"}, "after": {"url": to}, "before": "/s?q={q}", **kw}]}  # noqa: E731
    assert known_link(link("/a/spec"), {"q": "a"}, 1) == ("Spec", "/a/spec") and known_link(link("/a/spec"), {"q": "b"}, 1, False) is None
    assert known_link(link("/{q}/spec"), {"q": "b"}, 1, False) == ("Spec", "/b/spec") and known_link(link("/a/spec", of="x"), {"q": "a"}, 1) is None
    assert known_link(link("/a/spec"), {"q": "a"}, 2) is None
