"""One fresh, visible table per request, not a cache or a guess at a nearby value."""
from contextlib import closing
import time

import pytest

from tests.test_compass_actions import Actor, _eng
from tests.test_compass_replay_waits import site  # noqa: F401


ASK = "What is the fare for {city}?"


def fares(extra="", price="$10"):
    return ("<h1>Fares</h1><table><tr><th>City</th><th>Fare</th><th>Change</th></tr>"
            f"<tr><td>Rome</td><td id=price>{price}</td><td>+$3</td></tr>"
            f"<tr><td>Paris</td><td>$42</td><td>-$3</td></tr>{extra}</table>")


def test_one_open_per_batch_not_per_row_or_across_requests(tmp_path, site):  # noqa: F811
    price = "$10"
    srv = site(lambda *_: fares(price=price))
    with closing(_eng(tmp_path, Actor([]))) as eng:
        for price in ("$10", "$20"):
            results = eng.act_each(ASK, ["Paris", "Rome", "paris"], srv.url)
            assert [r.answer for r in results] == ["$42", price]
            assert all(r.ok and r.model_calls == 0 and r.source == "action_table" for r in results)
            assert len({r.evidence[0].captured_at for r in results}) == 1
            assert results[1].evidence[0].snippet == f"Rome | Fare: {price}"
            assert results[1].evidence[0].url == srv.url + "/"
        assert all(not r.ok for r in eng.act_each(ASK, ["Paris", "Rome"], srv.url, saved_only=True))
        assert eng.act(ASK.format(city="Paris"), srv.url + "/checkout").status == "approval_required"
    assert srv.log.count(("GET", "/")) == 2


def test_an_ambiguous_row_alone_needs_the_model(tmp_path, site):  # noqa: F811
    srv = site(lambda *_: fares("<tr><td>Rome</td><td>$12</td><td>+$4</td></tr>"))
    actor = Actor([{"impossible": "two fares"}])
    with closing(_eng(tmp_path, actor)) as eng:
        paris, rome = eng.act_each(ASK, ["Paris", "Rome"], srv.url)
    assert paris.answer == "$42" and not paris.model_calls
    assert not rome.ok and rome.model_calls == 1 and actor.calls == 1


def test_indexed_articles_need_a_column_convention_and_no_collision(tmp_path, site):  # noqa: F811
    def serve(path, *_):
        rows = "<tr><td>Globe (the)</td><td>$7</td><td>+$1</td></tr>"
        if path != "/lone":
            rows += "<tr><td>Regent (the)</td><td>$9</td><td>+$1</td></tr>"
        if path == "/both":
            rows += "<tr><td>Globe</td><td>$8</td><td>+$2</td></tr>"
        return fares(rows)
    srv = site(serve)
    with closing(_eng(tmp_path, Actor([{"impossible": "unclear"}] * 2))) as eng:
        task = "Tell me the fare for Globe"
        got = eng.act(task, srv.url, fallback=False)
        assert got.answer == "$7" and got.model_calls == 0 and "Globe (the)" in got.evidence[0].snippet
        for path in ("/lone", "/both"):
            got = eng.act(task, srv.url + path, fallback=False)
            assert not got.ok and got.model_calls == 1


@pytest.mark.parametrize("html", [
    fares(price="<s>$20</s>"),
    fares().replace("<td id=price>", "<td hidden>"),
    fares().replace("<td id=price>", "<td rowspan=2>"),
    fares().replace("<th>Change", "<th>Fare"),
    fares(price="Loading..."),
    fares() + fares(price="$75"),
])
def test_uncertain_tables_fall_through_on_the_same_tab(tmp_path, site, html):  # noqa: F811
    srv = site(lambda *_: html)
    with closing(_eng(tmp_path, Actor([{"impossible": "unclear"}]))) as eng:
        got = eng.act(ASK.format(city="Rome"), srv.url, fallback=False)
    assert got.model_calls == 1 and not got.ok
    assert srv.log.count(("GET", "/")) == 1


def test_only_a_complete_question_about_exact_labels(tmp_path, site):  # noqa: F811
    srv = site(lambda *_: fares())
    tasks = ["What is the fare for Rom?", "What is the fare and change for Rome?",
             "What is the fare for Rome? Then book it.", "What was the fare for Rome?"]
    with closing(_eng(tmp_path, Actor([{"impossible": "not listed"}] * len(tasks)))) as eng:
        for task in tasks:
            got = eng.act(task, srv.url, fallback=False)
            assert not got.ok and (got.model_calls or got.status == "approval_required")


def test_same_names_on_distinct_pages_do_not_share_evidence(tmp_path, site):  # noqa: F811
    srv = site(lambda path, *_: fares(price="$19" if path == "/Rome" else "$99"))
    with closing(_eng(tmp_path, Actor([]))) as eng:
        results = eng.act_each(ASK, ["Paris", "Rome"], srv.url + "/{city}")
    assert [r.answer for r in results] == ["$42", "$19"]
    assert [r.evidence[0].url for r in results] == [srv.url + "/Paris", srv.url + "/Rome"]


def test_address_in_task_and_redirect_to_a_different_table(tmp_path, site):  # noqa: F811
    srv = site(lambda path, *_: "-> /archive" if path == "/today" else fares())
    with closing(_eng(tmp_path, Actor([{"impossible": "archived fares"}]))) as eng:
        results = eng.act_each(f"On {srv.url} {ASK}", ["Rome", "Paris"])
        assert [r.answer for r in results] == ["$10", "$42"]
        assert srv.log.count(("GET", "/")) == 1
        got = eng.act(ASK.format(city="Rome"), srv.url + "/today", fallback=False)
        assert not got.ok and got.model_calls == 1


def test_basic_auth_and_approved_runs_still_take_the_normal_path(tmp_path, site):  # noqa: F811
    srv = site(lambda *_: fares())
    with closing(_eng(tmp_path, Actor([{"impossible": "not public"}] * 2))) as eng:
        for url, approved in [(srv.url, True), (srv.url.replace("://", "://reader:example@"), False)]:
            got = eng.act(ASK.format(city="Rome"), url, commit_approved=approved, fallback=False)
            assert not got.ok and got.model_calls == 1


def test_a_pending_price_refresh_finishes_before_batch_proof(tmp_path, site):  # noqa: F811
    def serve(path, *_):
        if path == "/price":
            time.sleep(0.55)
            return "$31"
        return fares() + "<script>fetch('/price').then(r=>r.text()).then(v=>price.textContent=v)</script>"
    srv = site(serve)
    with closing(_eng(tmp_path, Actor([]))) as eng:
        results = eng.act_each(ASK, ["Paris", "Rome"], srv.url)
    assert [r.answer for r in results] == ["$42", "$31"]
    assert srv.log.count(("GET", "/price")) == 1


def test_a_timer_can_change_a_price_without_a_pending_request(tmp_path, site):  # noqa: F811
    srv = site(lambda *_: fares() + "<script>setTimeout(()=>price.textContent='$31',500)</script>")
    with closing(_eng(tmp_path, Actor([{"impossible": "still changing"}]))) as eng:
        got = eng.act(ASK.format(city="Rome"), srv.url, fallback=False)
    assert not got.ok or got.answer == "$31"
