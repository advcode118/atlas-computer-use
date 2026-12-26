"""Lists that go on after the page: the model writes the first rows, the rest is read without it, and a repeat needs no model."""
from __future__ import annotations

import pytest

from compass.act_agent import AgentActions
from tests.test_compass_actions import Actor, _eng
from tests.test_compass_several import _go, page, shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")


def things(a, b, made="Thing", none=()):
    return [(f"{made} {n:02d}", "" if n in none else f"${n}.50") for n in range(a, b + 1)]


def cards(rows, gone=''):
    return "".join(f"<li class=card><h3>{n}</h3>{f'<p class=price>{p}</p>' if p else gone}</li>" for n, p in rows)


def paged(page, base, *pages, last="<li><span class=disabled>Next</span></li>", label="Next", other=""):  # noqa: F811
    for i, rows in enumerate(pages, 1):
        more = f"<li><a href='{base}-{i + 1}'>{label}</a></li>" if i < len(pages) else last
        nums = "".join(f"<li><a href='{base}-{k}'>{k}</a></li>" for k in range(1, len(pages) + 1))
        page(f"{base}-{i}", f"<h1>Things</h1><a href=/other>Next</a>{other}<ul class=grid>{cards(rows)}</ul><ul class=pager>{nums}{more}</ul>")


def said(rows, more="", want=0):
    return {"names": ["name", "price"], "rows": [list(r) for r in rows], "more": more, "want": want}


def words(rows):
    return "\n".join(", ".join(v for v in r if v) for r in rows)


@pytest.mark.parametrize("more, label", [("Next", "Next"), ("\u203a", "\u203a"), ("2", "Weiter")])
def test_a_list_over_several_pages_is_read_to_its_end_and_again_without_a_model(tmp_path, shop, page, more, label):  # noqa: F811
    first, new = things(1, 23), things(31, 57, "Other")
    paged(page, "/l", first[:10], first[10:20], first[20:], label=label, last="")
    eng = _eng(tmp_path, Actor([{"done": True, "table": said(first[:5], more)}]))
    say = "list the name and price of all things"
    r = _go(eng, shop, "/l-1", say)
    assert (r.answer, r.model_calls, len(r.metadata["data"])) == (words(first), 1, 23), r.reason
    paged(page, "/l", new[:10], new[10:20], new[20:], label=label, last="")
    r = _go(eng, shop, "/l-1", say)
    assert (r.answer, r.model_calls) == (words(new), 0), r.reason
    paged(page, "/l", new[:7])  # one short page and no way on
    r = _go(eng, shop, "/l-1", say)
    assert (r.answer, r.model_calls) == (words(new[:7]), 0), r.reason
    eng.close()


def test_a_list_whose_values_all_fit_the_expected_line_is_read_once(tmp_path, shop, page):  # noqa: F811
    """Reading it to its end turns the pages: that is not a page that changed while it was read."""
    rows = [(n, f"Fee: {p}") for n, p in things(1, 9)]
    page("/prices", "<h1>Things</h1><a href=/l-1>Prices</a>")
    paged(page, "/l", rows[:5], rows[5:])
    eng = _eng(tmp_path, Actor([{"steps": [("click", ("link", "Prices"), "")], "expect": "Fee: {answer}", "answer": "$1", "last": True},
                                {"read": {"table": said(rows[:5], "Next")}}, {"read": {"table": said(rows[5:])}}]))
    r = _go(eng, shop, "/prices", "list the name and fee of all things")
    assert r.answer == words(rows), r.reason
    eng.close()


def test_the_first_so_many_stop_there(tmp_path, shop, page):  # noqa: F811
    rows = things(1, 30, none=(8,))  # one has no price
    paged(page, "/l", rows[:10], rows[10:20], rows[20:])
    eng = _eng(tmp_path, Actor([{"done": True, "table": said(rows[:5], "Next", 14)}]))
    for calls in (1, 0):
        r = _go(eng, shop, "/l-1", "list the first 14 things with their prices")
        assert (r.answer, r.model_calls) == (words(rows[:14]), calls), r.reason
    assert r.metadata["data"][7] == {"name": "Thing 08", "price": ""}
    eng.close()


def test_a_button_that_adds_more_and_a_page_that_grows_when_scrolled(tmp_path, shop, page):  # noqa: F811
    rows = things(1, 26)
    script = """<script>const all = %s; let n = 10; const ul = document.querySelector('ul');
      const add = () => setTimeout(() => { for (const c of all.slice(n, n + 10)) ul.insertAdjacentHTML('beforeend', c); n += 10; if (n >= all.length && window.more) more.remove(); }, 300);
      %s</script>"""
    html = [cards([r]) for r in rows]
    page("/add", f"<ul class=grid>{cards(rows[:10])}</ul><button id=more onclick='add()'>Load more</button>" + script % (html, ""))
    page("/grow", f"<ul class=grid style='padding-bottom:3000px'>{cards(rows[:10])}</ul>" + script % (
        html, "let at = 0; onscroll = () => { const h = document.documentElement; if (h.scrollHeight - innerHeight - scrollY < 50 && Date.now() - at > 500) { at = Date.now(); scrollTo(0, 0); add(); } }"))
    for path, more in (("/add", "Load more"), ("/grow", "here")):
        eng = _eng(tmp_path / path[1:], Actor([{"done": True, "table": said(rows[:5], more)}]))
        for calls in (1, 0):
            r = _go(eng, shop, path, "list the name and price of all things")
            assert (r.answer, r.model_calls) == (words(rows), calls), (path, r.reason)
        eng.close()


def test_a_list_with_a_hole_in_it_is_no_answer(tmp_path, shop, page):  # noqa: F811
    rows = things(1, 20)
    paged(page, "/l", rows[:10], rows[10:])
    page("/l-2", "<h1>Something went wrong</h1>")
    eng = _eng(tmp_path, Actor([{"done": True, "table": said(rows[:5], "Next")}]))
    r = _go(eng, shop, "/l-1", "list the name and price of all things")
    assert r.answer is None and r.metadata.get("data") is None
    eng.close()


def test_the_model_is_asked_once_whether_a_list_with_a_way_on_is_really_all(tmp_path, shop, page):  # noqa: F811
    rows = things(1, 9)
    paged(page, "/l", rows[:5], rows[5:])
    actor = Actor([{"done": True, "table": said(rows[:5])}, {"done": True, "table": said(rows[:5], "Next")}])
    eng = _eng(tmp_path, actor)
    r = _go(eng, shop, "/l-1", "list the things with their prices")
    assert (r.answer, r.model_calls) == (words(rows), 2) and "'Next' follows the list" in actor.seen[-1]
    r = _go(eng, shop, "/l-1", "list the things with their prices")
    assert (r.answer, r.model_calls) == (words(rows), 0)
    eng.close()
    actor = Actor([{"done": True, "table": said(rows[:5])}])  # a task that says "all" means the next page too
    eng = _eng(tmp_path / "a", actor)
    assert _go(eng, shop, "/l-1", "list the name and price of all things").answer == words(rows)
    eng.close()
    actor = Actor([{"done": True, "table": said(rows[:5])}] * 2)
    eng = _eng(tmp_path / "b", actor)
    assert _go(eng, shop, "/l-1", "list the name and price of all things on the first page").model_calls == 1
    eng.close()


def test_an_agent_gives_the_first_rows_and_gets_them_all(tmp_path, shop, page):  # noqa: F811
    rows = things(1, 23)
    paged(page, "/l", rows[:10], rows[10:20], rows[20:])
    eng = _eng(tmp_path, Actor([]))
    acts, task = AgentActions(eng), f"On {shop.url}/l-1 list the name and price of all things"
    out = acts.done(acts.start(task, f"{shop.url}/l-1")["session_id"], "", "", table=said(rows[:3], "Next"))
    assert out["ok"] and out["answer"] == words(rows), out
    again = acts.start(task, f"{shop.url}/l-1")
    assert again["ok"] and again["answer"] == words(rows) and len(again["metadata"]["data"]) == 23
    eng.close()


def test_whole_titles_that_the_page_cuts_short(tmp_path, shop, page):  # noqa: F811
    names = [f"The long story of thing number {n}" for n in range(1, 13)]
    card = lambda n: f"<li class=card><h3><a href=/x title='{n}'>{n[:18]} ...</a></h3><p class=price>$5.00</p></li>"  # noqa: E731
    page("/cut-1", f"<ul class=grid>{''.join(map(card, names[:8]))}</ul><a href='/cut-2'>next</a>")
    page("/cut-2", f"<ul class=grid>{''.join(map(card, names[8:]))}</ul>")
    rows = [(n, "$5.00") for n in names]
    eng = _eng(tmp_path, Actor([{"done": True, "table": said(rows[:5], "next")}]))
    for calls in (1, 0):
        r = _go(eng, shop, "/cut-1", "list the title and price of every story in it")
        assert (r.answer, r.model_calls) == (words(rows), calls), r.reason
    eng.close()


@pytest.mark.parametrize("line", ["The long story of a thing", "The long story ..."])
def test_one_title_that_the_page_cuts_short(tmp_path, shop, page, line):  # noqa: F811
    page("/one", "<h1>Stories</h1><p><a href=/x title='The long story of a thing'>The long story ...</a></p><p>Other</p>")
    eng = _eng(tmp_path, Actor([{"done": True, "answer": "The long story of a thing", "evidence": line}]))
    for calls in (1, 0):
        r = _go(eng, shop, "/one", "tell me the title of the first story")
        assert (r.answer, r.model_calls) == ("The long story of a thing", calls), r.reason
    eng.close()
