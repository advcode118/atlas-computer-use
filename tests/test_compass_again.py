"""The same task again, word for word, where no route could be saved: no model while every page says the same, the model once one letter differs."""
from __future__ import annotations

import json
from unittest import mock

import pytest

from benchmarks.actions_v1 import fixture
from compass.act_runner import ActionRunner
from compass.browser_use import FallbackOutcome
from compass.spend import AuthenticationError, BudgetExceeded
from tests.test_compass_actions import Actor, _eng
from tests.test_compass_compared_answers import _go, branches  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")
SAY = "What is the smaller stock, Bristol's or Oxford's?"
CLICK = lambda name, role="link": ("click", (role, name), "")  # noqa: E731


def _smaller(answer="7", last="Oxford"):
    return [{"steps": [CLICK("Bristol")], "params": {"first": "Bristol", "second": "Oxford"}}, {"steps": [CLICK("All branches")]},
            {"steps": [CLICK(last)]}, {"done": True, "answer": answer, "evidence": f"Stock: {answer}"}]


def _saved(eng) -> list[str]:
    return [r["body_json"] for r in eng.store._conn.execute("SELECT body_json FROM action_again").fetchall()]


def test_a_comparison_is_repeated_without_a_model_while_its_pages_stay(tmp_path, branches):  # noqa: F811
    eng = _eng(tmp_path, Actor(_smaller()))
    first = _go(eng, branches, SAY)
    assert first.answer == "7" and not first.learned
    for _ in range(2):
        r = _go(eng, branches, SAY)
        assert (r.status, r.answer, r.model_calls, r.source, r.reused) == ("verified", "7", 0, "action_exact_replay", True), r.metadata
        assert "Stock: 7" in r.evidence[0].snippet
    saved, = _saved(eng)
    assert "stock" not in saved and "Oxford's" not in saved and '"7"' not in saved  # neither the answer nor the task
    eng.close()


@pytest.mark.parametrize("town, stock, smaller", [("Bristol", 3, "Bristol"), ("Oxford", 27, "Bristol"), ("Oxford", 8, "Oxford")])
def test_one_changed_page_and_the_model_looks_again(tmp_path, branches, town, stock, smaller):  # noqa: F811
    eng = _eng(tmp_path, actor := Actor(_smaller()))
    assert _go(eng, branches, SAY).answer == "7"
    branches.stock[town] = stock
    branches.rebuild()
    now = str(branches.stock[smaller])
    other = "Oxford" if smaller == "Bristol" else "Bristol"
    actor.turns = [{"steps": [CLICK(other)], "params": {"first": "Bristol", "second": "Oxford"}}, {"steps": [CLICK("All branches")]}, {"steps": [CLICK(smaller)]},
                           {"done": True, "answer": now, "evidence": f"Stock: {now}"}]
    r = _go(eng, branches, SAY)
    assert r.answer == now and r.model_calls == 4 and r.metadata["replay_failed"]["why"] == "page_changed", r.metadata
    assert _go(eng, branches, SAY).model_calls == 0  # saved anew
    eng.close()


def test_a_total_is_worked_out_again_from_the_pages(tmp_path, branches):  # noqa: F811
    """Leeds was looked at too, so no route is saved."""
    say = "How many do Bristol and Oxford have in stock together?"
    eng = _eng(tmp_path, Actor([
        {"steps": [CLICK("Bristol")]}, {"steps": [("keep", None, "stock of Bristol = 12"), CLICK("All branches")]}, {"steps": [CLICK("Leeds")]},
        {"steps": [("keep", None, "stock of Leeds = 5"), CLICK("All branches")]}, {"steps": [CLICK("Oxford")]},
        {"done": True, "worked": "19", "how": "total", "of": ["12", "7"], "evidence": "Stock: 12\nStock: 7"}]))
    first = _go(eng, branches, say)
    assert first.answer == "19" and not first.learned, first.reason
    r = _go(eng, branches, say)
    assert r.answer == "19" and r.model_calls == 0, r.metadata
    eng.close()


@pytest.mark.parametrize("say", ["What is the smaller stock today, Bristol's or Oxford's?", "What is the smaller stock since Monday, Bristol's or Oxford's?",
                                 "Was ist heute der kleinere Bestand, Bristol oder Oxford?"])
def test_a_task_that_depends_on_the_day_is_not_kept(tmp_path, branches, say):  # noqa: F811
    eng = _eng(tmp_path, Actor(_smaller()))
    assert _go(eng, branches, say).answer == "7" and not _saved(eng)
    eng.close()


def test_an_answer_that_no_page_shows_is_not_kept(tmp_path, branches):  # noqa: F811
    eng = _eng(tmp_path, Actor([*_smaller()[:3], {"done": True, "answer": "Oxford's stock", "evidence": "Stock: 7"}, {"impossible": "x"}, {"impossible": "x"}]))
    r = _go(eng, branches, SAY)
    assert not r.ok or not _saved(eng) or "Oxford's stock" in json.dumps(fixture.EXTRA_PAGES)
    eng.close()


@pytest.mark.parametrize("does", ["<button onclick=\"fetch('/p',{method:'POST',body:'x'})\">Hold one</button>", "<button onclick=\"fetch('/p')\">Vote</button>"])
def test_steps_that_may_do_something_are_not_kept(tmp_path, branches, monkeypatch, does):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/b/bristol", ("Bristol", f"<h1>Bristol</h1><p>Stock: 12</p>{does}<a href=/branches>All branches</a>"))
    turns = _smaller()
    turns[1]["steps"].insert(0, CLICK("Hold one" if "Hold" in does else "Vote", "button"))
    eng = _eng(tmp_path, Actor(turns))
    assert _go(eng, branches, SAY).answer == "7" and not _saved(eng)
    eng.close()


def test_a_visitor_counter_does_not_stand_in_the_way(tmp_path, branches, monkeypatch):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/b/bristol", ("Bristol", "<h1>Bristol</h1><p>Stock: 12</p><script>fetch('/cdn-cgi/rum',{method:'POST',body:'x'})</script><a href=/branches>All branches</a>"))
    eng = _eng(tmp_path, Actor(_smaller()))
    assert _go(eng, branches, SAY).answer == "7" and branches.writes
    assert _go(eng, branches, SAY).model_calls == 0
    eng.close()


def test_a_repeat_sends_nothing_even_if_the_site_has_changed(tmp_path, branches, monkeypatch):  # noqa: F811
    eng = _eng(tmp_path, actor := Actor(_smaller()))
    assert _go(eng, branches, SAY).answer == "7" and len(_saved(eng)) == 1
    was = fixture.EXTRA_PAGES["/branches"]
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/branches", (was[0], was[1] + "<script>addEventListener('click',()=>fetch('/p',{method:'POST',body:'x',keepalive:true}),true)</script>"))
    actor.turns = [{"impossible": "x"}] * 2
    r = _go(eng, branches, SAY)
    assert r.answer == "7" and r.model_calls == 0 and not branches.writes, r.metadata
    eng.close()


STATES = {
    "a tick": ("<label><input type=checkbox{}> Express</label>", "", " checked"),
    "a choice": ("<label>Status <select><option>Open</option><option{}>Closed</option></select></label>", "", " selected"),
    "a date": ("<label>Restock <input type=date value={}></label>", "2027-01-05", "2027-02-20"),
    "where a link goes": ("<a href=/terms{}>Terms</a>", "?v=1", "?v=2"),
    "a grey button": ("<button{}>Reserve</button>", "", " disabled"),
}


@pytest.mark.parametrize("what", [*STATES, "the title"])
def test_what_stands_beside_the_text_counts_too(tmp_path, branches, monkeypatch, what):  # noqa: F811
    def bristol(now):
        html, *its = STATES.get(what) or ("", "", "")
        monkeypatch.setitem(fixture.EXTRA_PAGES, "/b/bristol", ("Bristol" + " - closed" * (now and not html), f"<h1>Bristol</h1><p>Stock: 12</p>{html.format(its[now])}<a href=/branches>All branches</a>"))
    bristol(0)
    eng = _eng(tmp_path, actor := Actor(_smaller()))
    assert _go(eng, branches, SAY).answer == "7"
    assert _go(eng, branches, SAY).model_calls == 0
    bristol(1)
    actor.turns = _smaller()
    assert _go(eng, branches, SAY).model_calls == 4
    eng.close()


def test_the_page_the_answer_came_from_counts_though_the_model_never_saw_it(tmp_path, branches, monkeypatch):  # noqa: F811
    """"The last step brings the answer": it is taken from the page that opens, without another look. The first page has a 7 too."""
    was = fixture.EXTRA_PAGES["/branches"]
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/branches", (was[0], was[1] + "<p>Open 7 days</p>"))
    turns = [*_smaller()[:2], {"steps": [CLICK("Oxford")], "expect": "Stock: {answer}"}]
    eng = _eng(tmp_path, actor := Actor(turns))
    assert _go(eng, branches, SAY).answer == "7" and len(actor.seen) == 3
    assert _go(eng, branches, SAY).model_calls == 0
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/b/oxford", ("Oxford", "<h1>Oxford</h1><p>Stock: 99</p><a href=/branches>All branches</a>"))
    actor.turns = [{"impossible": "x"}] * 3
    assert _go(eng, branches, SAY).answer != "7"
    eng.close()


def test_no_code_to_get_in_and_no_answer_is_kept(tmp_path, branches, monkeypatch):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/branches", ("Branches", "<h1>All branches</h1><a href='/b/bristol?token=sk_secret_9876543210abc'>Bristol</a> <a href=/b/oxford>Oxford</a>"))
    eng = _eng(tmp_path, actor := Actor(_smaller()))
    assert _go(eng, branches, SAY).answer == "7"
    assert "sk_secret" not in "".join(_saved(eng))
    branches.rebuild()
    actor.turns = [*_smaller()[:3], {"done": True, "answer": "Oxford", "evidence": "Oxford"}]
    _go(eng, branches, "Which branch has the smallest stock?")
    assert not any("Oxford" in x for x in _saved(eng)[1:])
    eng.close()


def test_one_of_several_buttons_of_the_same_name(tmp_path, branches, monkeypatch):  # noqa: F811
    for n, other in enumerate(("bristol", "oxford")):
        was = fixture.EXTRA_PAGES[f"/b/{other}"]
        monkeypatch.setitem(fixture.EXTRA_PAGES, f"/b/{other}", (was[0], was[1] + "<div id=o></div>" + "".join(f"<button onclick=\"o.innerText='Shelf {k}'\">Show</button>" for k in range(3))))
    turns = _smaller()
    turns[1]["steps"].insert(0, CLICK("Show", "button"))
    eng = _eng(tmp_path, Actor(turns))
    assert _go(eng, branches, SAY).answer == "7"
    r = _go(eng, branches, SAY)
    assert not _saved(eng) or r.answer == "7" and r.model_calls == 0, r.metadata
    eng.close()


def test_several_facts_that_a_model_had_to_read(tmp_path, branches, monkeypatch):  # noqa: F811
    """A route is saved here, but its answer is a choice of lines: without this it takes a model each time."""
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/falls", ("Falls", "<h1>Falls</h1><p>Ask for the list.</p><button onclick=\"o.innerText='Vinnu 2,870 feet Norway\\nTugela 3,110 feet South Africa\\nBalai 2,772 feet Norway'\">Show</button><p id=o></p>"))
    say = "Give the total height in feet of the two highest falls in Norway."
    eng = _eng(tmp_path, Actor([{"steps": [CLICK("Show", "button")]}, {"done": True, "worked": "5642", "how": "total", "of": ["2,870 feet", "2,772 feet"], "evidence": "Vinnu 2,870 feet Norway\nBalai 2,772 feet Norway"}]))
    assert _go(eng, branches, say, "/falls").answer == "5642"
    r = _go(eng, branches, say, "/falls")
    assert r.answer == "5642" and r.model_calls == 0, (r.reason, r.metadata)
    eng.close()


def test_a_task_with_a_date_is_repeated_on_the_same_day_only(tmp_path, branches, monkeypatch):  # noqa: F811
    """The model is then told what day it is."""
    from datetime import timedelta

    from compass import fields
    say, now = "What is the smaller stock on 14 March, Bristol's or Oxford's?", fields.today()
    eng = _eng(tmp_path, actor := Actor(_smaller()))
    assert _go(eng, branches, say).answer == "7" and _go(eng, branches, say).model_calls == 0
    monkeypatch.setattr(fields, "today", lambda: now + timedelta(days=1))
    actor.turns = _smaller()
    r = _go(eng, branches, say)
    assert r.model_calls == 4 and "replay_failed" not in r.metadata
    assert _go(eng, branches, say).model_calls == 0
    eng.close()


def test_a_start_page_that_does_not_open_is_tried_the_usual_way(tmp_path, branches, monkeypatch):  # noqa: F811
    from compass.act_runner import ActionRunner
    eng = _eng(tmp_path, actor := Actor(_smaller()))
    assert _go(eng, branches, SAY).answer == "7"
    opens, tries = ActionRunner._open, []

    def once_shut(self, web, url, **kw):
        tries.append(web)
        if len(tries) == 1:
            raise RuntimeError("net::ERR_CONNECTION_RESET")
        return opens(self, web, url, **kw)
    monkeypatch.setattr(ActionRunner, "_open", once_shut)
    actor.turns = _smaller()
    r = _go(eng, branches, SAY)
    assert r.answer == "7" and r.model_calls == 4 and "replay_failed" in r.metadata, r.reason
    eng.close()


def test_pages_that_never_stay_the_same_are_given_up_and_a_site_is_forgotten(tmp_path, branches):  # noqa: F811
    eng = _eng(tmp_path, Actor(_smaller()))
    _go(eng, branches, SAY)
    (key, site), = eng.store._conn.execute("SELECT goal_key, site FROM action_again").fetchall()
    for _ in range(2):
        assert eng.store.load_again(key)
        eng.store.mark_again(key, False)
    assert not eng.store.load_again(key)
    assert eng.store.forget(site=site) >= 1 and not _saved(eng)
    eng.close()


def _bristol(monkeypatch, html, step, asks_for="answer"):
    """Bristol's stock is there only after ``step``, which the page does with ``html``."""
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/b/bristol", ("Bristol", f"<h1>Bristol</h1>{html}<p id=o>-</p><a href=/branches>All branches</a>"))
    turns = _smaller()
    turns.insert(1, {"steps": [step]})
    actor = Actor(turns)
    actor.asks_for = asks_for
    return actor


LOOKS_UP = "fetch('/p',{method:'POST',body:'x'}).then(()=>o.textContent='Stock: 12')"


def test_a_search_that_posts_is_sent_again_for_a_task_that_only_asks(tmp_path, branches, monkeypatch):  # noqa: F811
    eng = _eng(tmp_path, actor := _bristol(monkeypatch, f"<button onclick=\"{LOOKS_UP}\">Show</button>", CLICK("Show", "button")))
    assert _go(eng, branches, SAY).answer == "7" and len(branches.writes) == len(_saved(eng)) == 1
    r = _go(eng, branches, SAY)
    assert r.answer == "7" and r.model_calls == 0 and len(branches.writes) == 2, r.metadata
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/b/oxford", ("Oxford", "<h1>Oxford</h1><p>Stock: 8</p>"))
    actor.turns = [{"impossible": "x"}] * 3
    assert _go(eng, branches, SAY).answer is None, "one letter changed: the model looks anew"
    eng.close()


@pytest.mark.parametrize("html, step, asks_for", [
    (f"<button onclick=\"{LOOKS_UP}\">Show</button>", CLICK("Show", "button"), "deed"),
    (f"<button onclick=\"{LOOKS_UP}\">Show</button>", CLICK("Show", "button"), None),
    (f"<button onclick=\"{LOOKS_UP}\">Buy now</button>", CLICK("Buy now", "button"), "answer"),
    (f"<input type=email aria-label=Mail oninput=\"{LOOKS_UP}\">", ("fill", ("textbox", "Mail"), "a@b.org"), "answer"),
], ids=["a deed", "no reply", "a button that buys", "a mail address"])
def test_what_sent_something_is_not_kept_in_doubt(tmp_path, branches, monkeypatch, html, step, asks_for):  # noqa: F811
    eng = _eng(tmp_path, _bristol(monkeypatch, html, step, asks_for))
    assert _go(eng, branches, SAY).answer == "7" and branches.writes and not _saved(eng)
    eng.close()


@pytest.mark.parametrize("asks_for", ["answer", "deed"])
def test_an_address_that_sounds_like_a_deed_is_opened_again(tmp_path, branches, monkeypatch, asks_for):  # noqa: F811
    """"/pay-leave/2024" with "2024 pay tables" is a page about salaries."""
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/pay-leave/2024", ("Pay", "<h1>Pay</h1><p>Stock: 12</p><a href=/branches>All branches</a>"))
    actor = _bristol(monkeypatch, "<a href=/pay-leave/2024>2024 pay tables</a>", CLICK("2024 pay tables"), asks_for)
    eng = _eng(tmp_path, actor)
    assert _go(eng, branches, SAY).answer == "7" and len(_saved(eng)) == (asks_for == "answer")
    actor.turns = [{"impossible": "x"}] * 3
    r = _go(eng, branches, SAY)
    assert (r.answer == "7" and r.model_calls == 0) == (asks_for == "answer"), r.metadata
    eng.close()


@pytest.mark.parametrize("exc", [BudgetExceeded("cap reached"), AuthenticationError("OpenAI HTTP 401")], ids=["budget", "auth"])
def test_error_in_save_again_act_deed_does_not_destroy_verified_answer(tmp_path, branches, monkeypatch, exc):  # noqa: F811
    actor = _bristol(monkeypatch, f"<button onclick=\"{LOOKS_UP}\">Show</button>", CLICK("Show", "button"))
    play = actor.__call__

    def complete(**kw):
        if kw.get("tag") == "act_deed":
            raise exc
        return play(**kw)

    eng = _eng(tmp_path, complete)
    try:
        r = _go(eng, branches, SAY)
    finally:
        eng.close()
    assert r.status == "verified" and r.answer == "7", f"verified answer destroyed: status={r.status!r}, answer={r.answer!r}, reason={r.reason!r}"


@pytest.mark.parametrize("html, step", [
    (
        f"<div role=dialog><p>Order total: $50. Are you sure?</p><button onclick=\"{LOOKS_UP}\">Confirm</button></div>",
        CLICK("Confirm", "button"),
    ),
    (
        f"<textarea aria-label=Message onkeydown=\"if(event.key==='Enter'){{{LOOKS_UP};}}\"></textarea>",
        ("press", ("textbox", "Message"), "Enter"),
    ),
], ids=["confirm_in_grave_dialog", "enter_in_message_box"])
def test_committing_steps_are_not_saved_and_replayed(tmp_path, branches, monkeypatch, html, step):  # noqa: F811
    eng = _eng(tmp_path, _bristol(monkeypatch, html, step, asks_for="answer"))
    try:
        r1 = _go(eng, branches, SAY)
        assert r1.answer == "7" and len(branches.writes) == 1
        saved = _saved(eng)
        r2 = _go(eng, branches, SAY) if saved else None
    finally:
        eng.close()
    assert not saved, (
        f"committing step was saved in action_again and replayed without a model: "
        f"writes={len(branches.writes)}, r2_model_calls={r2.model_calls if r2 else None}"
    )


def test_failed_asks_repeat_does_not_hide_sent_data_or_bypass_deed_gate(tmp_path, branches, monkeypatch):  # noqa: F811
    actor = _bristol(monkeypatch, f"<button onclick=\"{LOOKS_UP}\">Show</button>", CLICK("Show", "button"), asks_for="answer")
    eng = _eng(tmp_path, actor)
    try:
        assert _go(eng, branches, SAY).answer == "7" and len(branches.writes) == 1 and len(_saved(eng)) == 1
        # Page 2 changes so again.repeat fails AFTER sending POST /p on Bristol.
        monkeypatch.setitem(fixture.EXTRA_PAGES, "/b/oxford", ("Oxford", "<h1>Oxford</h1><p>Stock: 8</p>"))
        actor.turns = [{"impossible": "x"}] * 3
        actor.asks_for = "deed"
        handed = []
        r = eng.act(
            f"On {branches.url}/branches {SAY}",
            f"{branches.url}/branches",
            commit_approved=True,
            fallback=True,
            fallback_runner=lambda task, url, **k: (
                handed.append(task),
                FallbackOutcome(ok=True, answer="wrong", visited_urls=[], final_url=url, elapsed_s=0.1, model_calls=1, usd=0.0),
            )[1],
        )
    finally:
        eng.close()
    assert len(branches.writes) == 2, "again.repeat did send POST /p"
    assert not handed and "after sending data" in (r.reason or ""), (
        f"POST was sent during failed again.repeat, yet handed={handed!r}, status={r.status!r}, answer={r.answer!r}, reason={r.reason!r}"
    )


def _setup_bristol(monkeypatch):
    monkeypatch.setitem(
        fixture.EXTRA_PAGES,
        "/b/bristol",
        ("Bristol", f"<h1>Bristol</h1><button onclick=\"{LOOKS_UP}\">Show</button><p id=o>-</p><a href=/branches>All branches</a>"),
    )
    turns = _smaller()
    turns.insert(1, {"steps": [CLICK("Show", "button")]})
    actor = Actor(turns)
    actor.asks_for = "answer"
    return actor


def test_auth_error_on_cold_turn0_after_failed_asks_repeat_still_says_data_was_sent(tmp_path, branches, monkeypatch):  # noqa: F811
    actor = _setup_bristol(monkeypatch)
    fail_auth = False
    play = actor.__call__

    def complete(**kw):
        if fail_auth:
            raise AuthenticationError("OpenAI HTTP 401: key revoked")
        return play(**kw)

    eng = _eng(tmp_path, complete)
    try:
        assert _go(eng, branches, SAY).answer == "7" and len(branches.writes) == 1
        monkeypatch.setitem(fixture.EXTRA_PAGES, "/b/oxford", ("Oxford", "<h1>Oxford</h1><p>Stock: 8</p>"))
        fail_auth = True
        writes_before = len(branches.writes)
        r = _go(eng, branches, SAY)
    finally:
        eng.close()
    sent_on_visit2 = len(branches.writes) - writes_before
    if sent_on_visit2:
        assert r.status == "unsure" and "after sending data" in (r.reason or ""), (
            f"visit 2 sent {sent_on_visit2} POST(s), yet returned status={r.status!r}, reason={r.reason!r}"
        )


def test_open_error_after_failed_asks_repeat_does_not_bypass_sent_before_gate(tmp_path, branches, monkeypatch):  # noqa: F811
    actor = _setup_bristol(monkeypatch)
    eng = _eng(tmp_path, actor)
    try:
        assert _go(eng, branches, SAY).answer == "7" and len(branches.writes) == 1
        monkeypatch.setitem(fixture.EXTRA_PAGES, "/b/oxford", ("Oxford", "<h1>Oxford</h1><p>Stock: 8</p>"))
        actor.asks_for = "deed"
        writes_before = len(branches.writes)
        handed = []
        real_open = ActionRunner._open
        calls = [0]

        def flaky_open(self, web, url):
            calls[0] += 1
            if calls[0] == 2:
                raise RuntimeError("connection reset on reopen")
            return real_open(self, web, url)

        with mock.patch.object(ActionRunner, "_open", flaky_open):
            r = eng.act(
                f"On {branches.url}/branches {SAY}",
                f"{branches.url}/branches",
                commit_approved=True,
                fallback=True,
                fallback_runner=lambda task, url, **k: (
                    handed.append(task),
                    FallbackOutcome(ok=True, answer="wrong", visited_urls=[], final_url=url, elapsed_s=0.1, model_calls=1, usd=0.0),
                )[1],
            )
    finally:
        eng.close()
    sent_on_visit2 = len(branches.writes) - writes_before
    if sent_on_visit2:
        assert not handed and "after sending data" in (r.reason or ""), (
            f"visit 2 sent {sent_on_visit2} POST(s), yet bypassed _sent_before: handed={handed!r}, status={r.status!r}, reason={r.reason!r}"
        )
