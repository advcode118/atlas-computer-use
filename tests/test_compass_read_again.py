"""Where a saved route finds the answer for another thing: in the heading, in quotes, in a pair after its label."""
from __future__ import annotations

import pytest

from compass.actions import _path_matches, check_after, cuts_a_word, templatize
from tests.test_compass_actions import Actor, _eng
from tests.test_compass_several import _go, page, shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")


def run(tmp_path, shop, pages, say, first, answer, line, then, wanted):  # noqa: F811
    links = "".join(f"<a href='/{k}'>{k}</a> " for k in pages)
    shop_page, texts = pages.pop("_page"), pages
    shop_page("/all", links.replace("<a href='/_page'>_page</a>", ""))
    for k, v in texts.items():
        shop_page(f"/{k}", v)
    eng = _eng(tmp_path, Actor([{"steps": [("click", ("link", first), "")], "last": True, "params": {"thing": first}, "answer": answer, "evidence": line},
                                {"done": True, "answer": answer, "evidence": line, "params": {"thing": first}}]))
    assert _go(eng, shop, "/all", say.format(first)).answer == answer
    r = _go(eng, shop, "/all", say.format(then))
    eng.close()
    assert r.answer == wanted, (r.answer, r.reason)
    assert r.model_calls == 0 or wanted is None


def status(n, name, more=""):
    return f"<h1>{n} {name}</h1><p>The server says no.</p><pre>{n} HttpStatus.{name.replace(' ', '')}\n{n} status: {name.lower()} code</pre><h1>{n} References</h1>{more}"


def test_the_heading_before_lines_that_begin_like_it(tmp_path, shop, page):  # noqa: F811
    run(tmp_path, shop, {"_page": page, "409": status(409, "Conflict"), "425": status(425, "Too Early")},
        "open the page for the status code {} and tell me the name of that status", "409", "Conflict", "409 Conflict", "425", "Too Early")


def test_another_first_name_in_the_same_heading(tmp_path, shop, page):  # noqa: F811
    life = lambda name, years: f"<h2>{name} ({years})</h2><p>A composer.</p>"  # noqa: E731
    run(tmp_path, shop, {"_page": page, "Holst": life("Gustav Holst", "1874-1934"), "Sibelius": life("Jean Sibelius", "1865-1957")},
        "open the composer {} and tell me the year he was born", "Holst", "1874", "Gustav Holst (1874-1934)", "Sibelius", "1865")


def test_a_whole_line_in_quotes(tmp_path, shop, page):  # noqa: F811
    box = lambda t: f"<h2>Schedule</h2><div id=hr>\u201c{t}\u201d</div><p>next run soon</p>"  # noqa: E731
    run(tmp_path, shop, {"_page": page, "nightly": box("At 04:05"), "weekly": box("At 22:00, on Monday")},
        "open the job {} and tell me the description it shows", "nightly", "At 04:05", "\u201cAt 04:05\u201d", "weekly", "At 22:00, on Monday")


MEANS = "<h1>{}</h1><p>Means \"{}\", derived from {}</p>"


@pytest.mark.parametrize("other, wanted", [
    (MEANS.format("Ursula", "little bear", "a diminutive form of the Latin word ursa. Saint Ursula was a legendary princess."), "little bear"),
    ("<h1>Ursula</h1><p>The meaning of this name is unknown, maybe \"bear\".</p>", None),
    (MEANS.format("Ursula", "little bear", "Latin.") + "<p>Means \"she-bear\", others say.</p>", None)])
def test_a_fact_in_quotes_after_its_label(tmp_path, shop, page, other, wanted):  # noqa: F811
    say = "brave lion\", derived from the Old German elements lewo and hart. This was the name of a saint from Noblac."
    first = f"<h1>Leonard</h1><p>Means \"{say}</p>"
    run(tmp_path, shop, {"_page": page, "Leonard": first, "Ursula": other}, "open the name {} and tell me what its page says it means",
        "Leonard", "brave lion", f"Means \"{say}", "Ursula", wanted)



@pytest.mark.parametrize("part, line, cut", [
    ("USH", 'You searched for "Ushuaia"', True), ("USH", "Ushuaia, code USH", False), ("France", "CountryFranceCapitalParis", False), ("cal", "586cal", False),
    ("Plantae", "Kingdom:Plantae", False), ("sun", "sunrise at 6", True), ("O'Brien", "Miles O'Brien's", False), ("42", "42nd", False), ("\u6771\u4eac", "\u6771\u4eac\u90fd", False)])
def test_part_of_a_word_is_no_proof(part, line, cut):
    assert cuts_a_word(part, line) is cut


def test_an_answer_that_is_still_loading_is_not_seen_in_another_word(tmp_path, shop, page):  # noqa: F811
    page("/all", "<p>You looked for \"Ushuaia\"</p><table id=t></table><script>setTimeout(() => { t.innerHTML = '<tr><th>City</th><th>Code</th></tr><tr><td>Ushuaia</td><td>USH</td></tr>'; }, 1500)</script>")
    actor = Actor([{"done": True, "answer": "USH", "evidence": "You looked for \"Ushuaia\""}, {"steps": [("wait", None, "2")]},
                   {"done": True, "answer": "USH", "evidence": "Ushuaia USH"}])
    eng = _eng(tmp_path, actor)
    r = _go(eng, shop, "/all", "tell me the airport code of Ushuaia")
    assert r.answer == "USH" and "longer word" in actor.seen[1], r.reason
    eng.close()


def test_a_name_split_over_folders_and_a_sign_beside_the_name():
    was = templatize("https://x.org/Varanus/komodoensis?p=%28%27Varanus+komodoensis%27%29", {"v": "Varanus komodoensis"}, url=True)
    assert was == "https://x.org/{v:path}?p=%28%27{v}%27%29"
    was = was.replace("https://x.org", "")
    assert _path_matches(was, "https://x.org/Naja/naja?p=%28%27Naja+naja%27%29", {"v": "Naja naja"})
    assert not _path_matches(was, "https://x.org/Naja/naja?p=%28%27Naja+naja%27%29", {"v": "Naja atra"})
    sign = "/kanji/321-{v}-%E7%AB%B9"
    assert _path_matches(sign, "https://x.org/kanji/1091-horse-%E9%A6%AC", {"v": "horse"}, ids_follow=True)
    assert not _path_matches(sign, "https://x.org/kanji/1091-cow-%E9%A6%AC", {"v": "horse"}, ids_follow=True)
    assert not _path_matches("/wiki/{v}", "https://x.org/wiki/%E5%A4%A7%E9%98%AA", {"v": "\u6771\u4eac"}, ids_follow=True)  # Osaka for Tokyo
    step = {"verb": "click", "typed": ["v"], "after": {"url": sign}}
    assert check_after(step, "https://x.org/kanji/1091-horse-%E9%A6%AC", "Meaning: a horse", {"v": "horse"})
    assert not check_after(step, "https://x.org/kanji/1091-cow-%E9%A6%AC", "Meaning: a cow", {"v": "horse"})
