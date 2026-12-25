"""A yes is a yes to one thing, and what only reads sends nothing."""

import asyncio
import sqlite3
from contextlib import closing, nullcontext

import httpx
import pytest

from compass import Compass
from compass.act_agent import AgentActions
from compass.actions import _path_matches, without_tokens
from compass.approvals import _RUNS
from compass.guards import commits_request
from compass.spend import BudgetedOpenAITransport, SpendLedger
from tests.test_compass_actions import Actor
from tests.test_compass_steps_that_fit import site  # noqa: F401

SEND = "fetch('{}',{{method:'{}',body:'x'}}).then(()=>o.textContent='Done it')"


@pytest.fixture
def run(tmp_path, site):  # noqa: F811
    """Does the steps on the page and gives what was asked first, and what reached the site but for pages."""
    def go(html, steps, *, path="page", **how):
        url, log = site(lambda p, q, _: html if p == "/" + path else "<h1>Done it</h1>")
        asked = []
        a = Actor([{"steps": steps}] * bool(steps) + [{"done": True, "answer": "Done it", "evidence": "Done it"}] * 3)
        with closing(Compass(db_path=tmp_path / "c.sqlite", complete=a)) as e:
            how = how or {"confirm": lambda about: asked.append(about) or False}
            e.act("Have a look at the page", url + path, fallback=False, **how)
        return asked, [x for x in log if path not in x and "favicon" not in x]
    return go


DELETE = "<button onclick=\"fetch('/api/items/{}',{{method:'DELETE'}})\">Delete</button>"


def click(name, role="button"):
    return [("click", (role, name), "")]


@pytest.mark.parametrize("html, steps", [
    ("<a href='/delete/42'>Remove it</a>", click("Remove it", "link")),
    ("<a href='/posts' onclick=\"event.preventDefault();{}\">Post</a>".format(SEND.format("/api/thing", "POST")), click("Post", "link")),
    ("<button onclick=\"{}\">Go</button>".format(SEND.format("/api/orders", "POST")), click("Go")),
    ("<label for=m>Message</label><textarea id=m onkeydown=\"if(event.key=='Enter'){}\"></textarea>".format(SEND.format("/api/thing", "POST")),
     [("fill", ("textbox", "Message"), "hello"), ("press", ("textbox", "Message"), "Enter")]),
    *[(f"<a href='{to}' onclick=\"event.preventDefault();{SEND.format('/api/thing', 'POST')}\">{name}</a>", [("press", ("link", name), "Enter")])
      for to, name in (("#", "Buy now"), ("/sent", "Send message"))],
    *[(f"<div role=menuitem tabindex=0 onkeydown=\"{SEND.format('/api/thing', 'POST')}\">Send</div>", [("press", ("menuitem", "Send"), key)]) for key in ("Enter", "Space")],
    ("<form action=/api/thing method=post><textarea aria-label=Words onkeydown=\"if(event.ctrlKey&&event.key=='Enter')this.form.submit()\">Hi</textarea><button>Send</button></form>",
     [("press", ("textbox", "Words"), "Control+Enter")]),
    *[(f"{form}<input placeholder='Type a message' onkeydown=\"if(event.key=='Enter'){SEND.format('/api/thing', 'POST')}\">",
       [("fill", ("textbox", "Type a message"), "hello"), ("press", ("textbox", "Type a message"), "Enter")]) for form in ("", "<form onsubmit='return false'>")],
    ("<form id=f action=/api/thing method=post><input aria-label=Words></form><button form=f>Send</button>", [("press", ("textbox", "Words"), "Enter")]),
    *[(f"<form action=/api/save method=post>{tag} onkeydown=\"{SEND.format('/api/thing', 'POST')}\">Buy now</div><button>Save</button></form>", [("press", (role, "Buy now"), "Enter")])
      for tag, role in (("<div role=link tabindex=0", "link"), ("<div role=button tabindex=0", "button"))],
    ("<form action=/api/thing method=post><div role=radio tabindex=0 aria-checked=true onkeydown=\"this.closest('form').submit()\">Express delivery</div><button>Place order</button></form>",
     [("press", ("radio", "Express delivery"), "Enter")]),
    (f"<form onsubmit='return false'><input placeholder='Message #research' onkeydown=\"if(event.key=='Enter'){SEND.format('/api/thing', 'POST')}\"><button>\u27a4</button></form>",
     [("press", ("textbox", "Message #research"), "Enter")]),
    *[(f"<button onclick=\"{SEND.format('/api/thing', 'POST')}\">Buy now</button>", [("press", ("button", "Buy now"), key)]) for key in ("Shift+Enter", "Shift+Space", "\n")],
])
def test_what_commits_is_asked_about_whatever_it_looks_like(run, html, steps):
    asked, sent = run(f"<h1>Page</h1>{html}<p id=o>Ready</p>", steps)
    assert len(asked) == 1 and not sent


@pytest.mark.parametrize("box, name", [("<input placeholder='Post code'>", "Post code"), ("<input placeholder='Post title'>", "Post title"),
                                       ("<input placeholder='Choose a chat name'>", "Choose a chat name"), ("<input placeholder='Search messages'>", "Search messages")])
def test_enter_in_an_ordinary_box_is_not_asked_about(run, box, name):
    assert not run(f"<h1>Page</h1>{box}", [("fill", ("textbox", name), "SW7"), ("press", ("textbox", name), "Enter")])[0]


def test_a_link_that_only_opens_a_page_is_not_asked_about(run):
    asked, sent = run("<h1>Page</h1><a href='/reply/guide' onclick=\"fetch('/api/track',{method:'POST'})\">Reply</a>", click("Reply", "link"))
    assert not asked and sent


@pytest.mark.parametrize("how", [{}, {"commit_approved": False}])
def test_a_page_that_deletes_as_it_opens(run, how):
    asked, sent = run("<h1>Page</h1><p id=o>Done it</p><script>fetch('/api/account/1',{method:'DELETE'})</script>", [], **how)
    assert not asked and not sent


def test_nothing_that_acts_by_being_opened_without_leave(run):
    assert not run("<h1>Page</h1><a href='/items/42/delete'>More</a>", click("More", "link"), commit_approved=False)[1]


@pytest.mark.parametrize("url, acts", [
    ("/delete/42", True), ("/items/42/delete", True), ("/unsubscribe?user=7", True), ("/delete.php?id=4", True), ("/orders/A-17/cancel/", True),
    ("/vote?id=3&how=up", True), ("/cancel/9f2c-11", True), ("/help/cancel?hl=en", False), ("/docs/v2/delete", False), ("/blog/2025/publish", False),
    ("/cancel/2024-policy", False), ("/donate?utm_source=nav&utm_id=4", False), ("/wiki/Transfer?oldid=999", False), ("/vote?page=2", False),
    ("/filters/remove?item=red", False),
    ("/help/cancel", False), ("/unsubscribe", False), ("/wiki/Delete_(C%2B%2B)", False), ("/how-to-cancel-42", False), ("/cart/remove/3", False), ("/donate", False)])
def test_addresses_that_act(url, acts):
    assert commits_request("GET", "https://a.example" + url, True) is acts and not commits_request("GET", "https://a.example" + url, False)


@pytest.mark.parametrize("does", ["fetch('/api/items/{0}',{{method:'DELETE'}})", "if(confirm('Are you sure?'))fetch('/api/items/{0}',{{method:'POST'}})"])
@pytest.mark.parametrize("names", [("Draft note", "Production DB"), ("Copy", "Copy")])
def test_a_yes_to_one_row_is_none_to_the_next(tmp_path, site, does, names):  # noqa: F811
    rows = "".join(f"<div><span>{n}</span> <button onclick=\"{does.format(i)}\">Delete</button></div>" for i, n in enumerate(names))
    url, log = site(lambda p, q, _: "<h1>Items</h1>" + rows)
    with closing(Compass(db_path=tmp_path / "c.sqlite", complete=Actor([]))) as e:
        ag = AgentActions(e)
        sid = ag.start("Manage items", url, allow_sends=True)["session_id"]
        first = ag.step(sid, [{"verb": "click", "el": 0}])
        assert first["status"] == "approval_required" and names[0] in str(first)
        assert ag.step(sid, [{"verb": "click", "el": 1}], confirmed=True)["status"] == "approval_required"
        assert not [x for x in log if "items" in x]
        assert ag.step(sid, [{"verb": "click", "el": 1}], confirmed=True)["status"] != "approval_required"
        assert [x for x in log if "items/1" in x] and not [x for x in log if "items/0" in x]
        ag.close(sid)


@pytest.mark.parametrize("url, commits", [("/delete/42", True), ("/orders/42/cancel", True), ("/cart/pay", True), ("/search/payments", False), ("/research/purchase", True), ("/cart/delete/3", False), ("/cart/checkout", False)])
def test_what_a_post_commits_to(url, commits):
    assert commits_request("POST", "https://a.example" + url, True) is commits


def test_the_same_name_in_another_part_of_the_page(tmp_path, site):  # noqa: F811
    part = lambda n, i: f"<section><h2>{n}</h2>" + "".join(f"<div><span>{x}</span> {DELETE.format(i + x)}</div>" for x in ("api", "worker")) + "</section>"  # noqa: E731
    url, log = site(lambda p, q, _: "<h1>Servers</h1>" + part("Staging", "s-") + part("Production", "p-"))
    with closing(Compass(db_path=tmp_path / "c.sqlite", complete=Actor([]))) as e:
        ag = AgentActions(e)
        sid = ag.start("Manage servers", url, allow_sends=True)["session_id"]
        assert "Staging: api" in str(ag.step(sid, [{"verb": "click", "el": 0}]))
        assert ag.step(sid, [{"verb": "click", "el": 2}], confirmed=True)["status"] == "approval_required"
        assert not [x for x in log if "items" in x]
        ag.close(sid)


@pytest.mark.parametrize("clock", ["running ${n}s", "00:${n + 10}", "04:${n + 10} left", "updated ${n} seconds ago", "elapsed ${n > 2 ? '1m ' + n : 59}s"])
def test_a_clock_in_the_row_does_not_undo_a_yes(tmp_path, site, clock):  # noqa: F811
    rows = "".join(f"<div><span>Build</span> <i class=t></i> {DELETE.format(i)}</div>" for i in (0, 1))
    tick = f"<script>let n=1;const f=()=>{{n++;document.querySelectorAll('.t').forEach(x=>x.textContent=`{clock}`)}};f();setInterval(f,700)</script>"
    url, log = site(lambda p, q, _: "<h1>Jobs</h1>" + rows + tick)
    with closing(Compass(db_path=tmp_path / "c.sqlite", complete=Actor([]))) as e:
        ag = AgentActions(e)
        sid = ag.start("Manage jobs", url, allow_sends=True)["session_id"]
        ag.step(sid, [{"verb": "click", "el": 0}])
        assert ag.step(sid, [{"verb": "click", "el": 1}], confirmed=True)["status"] == "approval_required"  # it reads the same, but is the other one
        assert ag.step(sid, [{"verb": "click", "el": 1}], confirmed=True)["status"] != "approval_required"
        assert [x for x in log if "items" in x] == ["DELETE /api/items/1"]
        ag.close(sid)


@pytest.mark.parametrize("control, step", [
    ("<button aria-label=Delete onclick=\"fetch('/api/items/{0}',{{method:'DELETE'}})\">Remove {0}</button>", ("click", "")),
    ("<form action='/api/items/{0}' method=post><input aria-label=Name value={0}><button>Delete</button></form>", ("press", "Enter")),
    ("<form action='/api/items/{0}' method=post><input aria-label=Name value=x><button>Delete</button></form>", ("press", "Enter")),
])
def test_a_yes_to_one_control_however_it_is_named_and_used(tmp_path, site, control, step):  # noqa: F811
    cards = "".join(f"<div><h3>{n} base</h3><p>eu</p>{control.format(n)}</div>" for n in ("draft", "prod"))
    url, log = site(lambda p, q, _: "<h1>Items</h1>" + cards)
    with closing(Compass(db_path=tmp_path / "c.sqlite", complete=Actor([]))) as e:
        ag = AgentActions(e)
        s = ag.start("Manage items", url, allow_sends=True)
        sid, at = s["session_id"], [0, 1] if step[0] == "click" else [0, 2]
        first, other = ag.step(sid, [{"verb": step[0], "el": at[1], "value": step[1]}]), ag.step(sid, [{"verb": step[0], "el": at[0], "value": step[1]}], confirmed=True)
        assert first["status"] == other["status"] == "approval_required" and not [x for x in log if "items" in x]
        assert "Items: prod base eu" in str(first["confirm"]) and "draft" not in str(first["confirm"])
        ag.close(sid)


@pytest.mark.parametrize("control, step", [
    ("<button onclick=\"fetch('/api/items/{0}',{{method:'DELETE'}})\">Delete {0}</button>", ("press", "Enter")),
    ("<div onclick=\"fetch('/api/items/{0}',{{method:'DELETE'}})\" style=cursor:pointer>Delete</div>", ("click", "")),
    ("<textarea aria-label=Message onkeydown=\"fetch('/api/items/{0}',{{method:'POST'}})\">For {0}</textarea>", ("press", "Enter")),
    ("<div contenteditable=true aria-label=Message onkeydown=\"fetch('/api/items/{0}',{{method:'POST'}})\">For {0}</div>", ("press", "Enter")),
])
def test_a_yes_to_what_is_no_button_or_is_pressed(tmp_path, site, control, step):  # noqa: F811
    cards = "".join(f"<div><h3>{n} base</h3>{control.format(n)}</div>" for n in ("draft", "prod"))
    url, log = site(lambda p, q, _: "<h1>Items</h1>" + cards)
    with closing(Compass(db_path=tmp_path / "c.sqlite", complete=Actor([]))) as e:
        ag = AgentActions(e)
        sid = ag.start("Manage items", url, allow_sends=True)["session_id"]
        do = lambda at, **how: ag.step(sid, [{"verb": step[0], "el": at, "value": step[1]}], **how)  # noqa: E731
        first, other = do(0), do(1, confirmed=True)
        assert first["status"] == other["status"] == "approval_required" and not [x for x in log if "items" in x]
        assert "prod" in other["confirm"]["item"] + other["confirm"]["control"] and "draft" not in other["confirm"]["item"] + other["confirm"]["control"]
        assert do(1, confirmed=True)["status"] != "approval_required" and [x[-4:] for x in log if "items" in x] == ["prod"]
        ag.close(sid)


def _agent(tmp_path, site, html):  # noqa: F811
    """An agent's steps on one page: do(name, ...) clicks the control of that name; and what reached the site."""
    url, log = site(lambda p, q, _: html(p) if callable(html) else html)
    ag = AgentActions(Compass(db_path=tmp_path / "c.sqlite", complete=Actor([])))
    sid = ag.start("Manage items", url, allow_sends=True)["session_id"]
    return url, [ag, sid], lambda *steps, **how: ag.step(sid, list(steps), **how), lambda: [x for x in log if "/api/" in x]


def test_a_payment_that_was_said_yes_to_goes(tmp_path, site):  # noqa: F811
    _, (ag, sid), do, sent = _agent(tmp_path, site, f"<h1>Ads</h1><button onclick=\"{SEND.format('/api/payments', 'POST')}\">Post ad & pay $5</button><p id=o></p>")
    pay = {"verb": "click", "el": 0}
    assert do(pay)["status"] == "approval_required" and not sent()
    assert "Done it" in str(do(pay, confirmed=True)) and sent() == ["POST /api/payments"]
    ag.close(sid)


def test_a_deletion_with_a_moment_to_undo_it_goes_while_the_agent_waits(tmp_path, site):  # noqa: F811
    _, (ag, sid), do, sent = _agent(tmp_path, site, "<h1>Items</h1><button onclick=\"o.textContent='Deleted. Undo';setTimeout(()=>fetch('/api/items/1',{method:'DELETE'}),1500)\">Delete</button><p id=o></p>")
    do({"verb": "click", "el": 0})
    do({"verb": "click", "el": 0}, confirmed=True)
    assert not sent() and do({"verb": "wait", "value": "2"})["status"] != "approval_required" and sent() == ["DELETE /api/items/1"]
    ag.close(sid)


def test_a_yes_is_none_to_what_the_same_lone_button_does_elsewhere(tmp_path, site):  # noqa: F811
    form = "<h1>{0} database</h1><form action=/api/remove method=post><input type=hidden name=id value={0}><button>Delete</button></form>"
    url, (ag, sid), do, sent = _agent(tmp_path, site, lambda p: form.format("prod" if "prod" in p else "draft"))
    asked = do({"verb": "click", "el": 0})["confirm"]
    do({"verb": "goto", "value": url + "prod"})
    again = do({"verb": "click", "el": 0}, approved=asked["binding_digest"])
    assert "draft" in asked["item"] and again["status"] == "approval_required" and "prod" in again["confirm"]["item"] and not sent()
    ag.close(sid)


def test_a_yes_is_none_to_another_entry_opened_on_the_same_page(tmp_path, site):  # noqa: F811
    _, (ag, sid), do, sent = _agent(tmp_path, site, "<h1>Mail</h1><button onclick=\"h.textContent='contract'\">Open contract</button><h2 id=h>draft</h2>"
                                    "<button onclick=\"fetch('/api/mail/'+h.textContent,{method:'DELETE'})\">Delete</button>")
    asked = do({"verb": "click", "el": 1})["confirm"]
    assert do({"verb": "click", "el": 0}, {"verb": "click", "el": 1}, approved=asked["binding_digest"])["confirm"]["item"].startswith("contract") and not sent()
    ag.close(sid)


@pytest.mark.parametrize("does", ["fetch('/api/pay',{method:'POST'})", "if(confirm('Delete your whole account?'))fetch('/api/account',{method:'POST'})"])
def test_a_yes_does_not_last_for_what_comes_much_later(tmp_path, site, monkeypatch, does):  # noqa: F811
    monkeypatch.setattr("compass.actions.YES_S", 1.0 if "pay" in does else 10.0)
    _, (ag, sid), do, sent = _agent(tmp_path, site, f"<h1>Mail</h1><button onclick=\"fetch('/api/mail',{{method:'POST'}});setTimeout(()=>{{{does}}},2500)\">Send</button>")
    do({"verb": "click", "el": 0})
    do({"verb": "click", "el": 0}, confirmed=True)
    do({"verb": "wait", "value": "1"})
    do({"verb": "wait", "value": "3"})
    assert sent() == ["POST /api/mail"]
    ag.close(sid)


@pytest.mark.parametrize("words", ["<p>Held for <b id=c>598</b> seconds</p>", "<p><b id=c>21</b> people are looking at this</p>"])
def test_words_that_change_beside_a_lone_button_ask_no_second_time(tmp_path, site, words):  # noqa: F811
    _, (ag, sid), do, sent = _agent(tmp_path, site, f"<h1>Your tickets</h1>{words}<button onclick=\"fetch('/api/pay',{{method:'POST'}})\">Pay now</button>"
                                    "<script>setInterval(()=>c.textContent=+c.textContent+1,200)</script>")
    asked = do({"verb": "click", "el": 0})["confirm"]
    assert asked["item"] == "Your tickets" and do({"verb": "click", "el": 0}, confirmed=True)["status"] != "approval_required" and sent()
    ag.close(sid)


def test_a_page_opened_by_a_link_that_says_book_may_load_while_the_agent_waits(tmp_path, site):  # noqa: F811
    _, (ag, sid), do, sent = _agent(tmp_path, site, lambda p: "<h1>Rooms</h1><script>setTimeout(()=>fetch('/api/recommendations',{method:'POST'}),1500)</script>" if p == "/rooms"
                                    else "<h1>Hotel</h1><a href=/rooms>Book now</a>")
    do({"verb": "click", "el": 0})
    assert do({"verb": "wait", "value": "2"})["status"] != "approval_required" and sent() == ["POST /api/recommendations"]
    ag.close(sid)


def test_a_replay_does_not_hurry_past_what_was_said_yes_to(tmp_path, site):  # noqa: F811
    url, log = site(lambda p, q, _: "<h1>Items</h1><button onclick=\"o.textContent='Deleted. Undo';setTimeout(()=>fetch('/api/items/1',{method:'DELETE'}),1500)\">Delete</button>"
                    "<p id=o></p><button onclick=\"o.textContent='All: 7 left'\">Show more</button>")
    a = Actor([{"steps": [*click("Delete"), ("wait", None, "3"), *click("Show more")]}, {"done": True, "answer": "7 left", "evidence": "All: 7 left"}])
    with closing(Compass(db_path=tmp_path / "c.sqlite", complete=a)) as e:
        for n in (1, 2):
            r = e.act("Delete the item and tell me how many are left", url, confirm=lambda about: True, fallback=False)
            assert r.ok and len([x for x in log if x.startswith("DELETE")]) == n, r


def test_the_time_of_a_slot_is_what_is_said_yes_to():
    assert _RUNS.sub("~", "Dr. Smith 09:00 AM Book") == "Dr. Smith 09:00 AM Book" and _RUNS.sub("~", "Slot 10:30 - 11:00") == "Slot 10:30 - 11:00"
    assert _RUNS.sub("~", "Job 42 running 1h 2m 3s Stop") == "Job 42 running ~ Stop" and _RUNS.sub("~", "Lot 7, 3 days left") == "Lot 7, ~ left"


@pytest.mark.parametrize("does", ["fetch('/api/search/orders',{method:'POST'})", "fetch('/api/consent/accept?uid=123',{method:'POST'})"])
def test_a_search_or_a_cookie_notice_is_not_asked_about(run, does):
    asked, sent = run(f"<h1>Page</h1><button onclick=\"{does}\">Go</button>", click("Go"))
    assert not asked and sent


def test_a_link_in_an_app_may_ask_for_its_page(run):
    link = "<a href='/subscribe' onclick=\"event.preventDefault();fetch('/api/graphql',{{method:'POST',body:'{}'}})\">Subscribe</a>"
    asked, sent = run("<h1>Page</h1>" + link.format("query Plans"), click("Subscribe", "link"))
    assert not asked and sent
    asked, sent = run("<h1>Page</h1>" + link.format("mutation Join"), click("Subscribe", "link"))
    assert asked and not sent


def test_going_to_an_address_that_acts_is_asked_about(tmp_path, site):  # noqa: F811
    url, log = site(lambda p, q, _: "<h1>Items</h1>")
    with closing(Compass(db_path=tmp_path / "c.sqlite", complete=Actor([]))) as e:
        ag = AgentActions(e)
        sid = ag.start("Manage items", url, allow_sends=True)["session_id"]
        go = [{"verb": "goto", "value": url + "delete/42"}]
        first = ag.step(sid, go)
        assert first["status"] == "approval_required" and "/delete/42" not in log and "Items" in first["page"]
        other = [{"verb": "goto", "value": url + "delete/43"}]
        assert ag.step(sid, other, confirmed=True)["status"] == ag.step(sid, go)["status"] == "approval_required" and "/delete/43" not in log
        assert ag.step(sid, go, confirmed=True)["status"] != "approval_required" and "/delete/42" in log
        ag.close(sid)


def test_act_each_posts_no_form_that_makes_something(tmp_path, site):  # noqa: F811
    url, log = site(lambda p, q, _: "<h1>Form</h1><form action='/api/posts' method=POST><input name=title placeholder=Title><button>Go</button></form>")
    a = Actor([{"steps": [("fill", ("textbox", "Title"), "Alpha"), ("click", ("button", "Go"), "")]}, {"done": False, "impossible": "no"}])
    with closing(Compass(db_path=tmp_path / "c.sqlite", complete=a)) as e:
        e.act_each("Check {item}", ["Alpha"], url, at_once=1)
    assert not [x for x in log if "api/posts" in x]


def test_a_password_in_an_address_is_not_given_back(tmp_path, site):  # noqa: F811
    form = "<h1>Login</h1><form action='/in' method=GET><input name=user placeholder=User><input type=password name=pw placeholder=Password><button>Sign in</button></form>"
    url, _ = site(lambda p, q, _: form if p == "/" else "<h1>Welcome</h1><p>Status: Active</p>")
    word, task = "p@ss!99", "Sign in as alice with password p@ss!99 and tell me the status"
    fill = [("fill", ("textbox", "User"), "alice"), ("fill", ("textbox", "Password"), word), ("click", ("button", "Sign in"), "")]
    a = Actor([{"steps": fill}, {"done": True, "answer": "Active", "evidence": "Status: Active", "params": {"user": "alice", "password": word}}])
    with closing(Compass(db_path=tmp_path / "c.sqlite", complete=a)) as e:
        r = e.act(task, url, commit_approved=True, fallback=False)
        assert r.answer == "Active" and "p%40ss" not in str(r.evidence)
        ag = AgentActions(e)
        got = ag.start(task + " now", url, allow_sends=True)
        got = ag.step(got["session_id"], [{"verb": "fill", "el": 0, "value": "alice"}, {"verb": "fill", "el": 1, "value": word}, {"verb": "click", "el": 2}])
        assert "Active" in str(got) and "p%40ss" not in str(got)
        got = ag.done(got["session_id"], "Active", "Status: Active")
        assert got["status"] == "verified" and "p%40ss" not in str(got)


def test_a_code_to_get_in_is_not_kept(tmp_path, site):  # noqa: F811
    code = "a81f0c77b2e94d5c"
    url, _ = site(lambda p, q, _: f"<h1>Portal</h1><a href='/dash?token={code}&tab=2'>Open</a>" if p == "/" else "<h1>Dashboard</h1><p>Balance: $42</p>")
    a = Actor([{"steps": click("Open", "link")}, {"done": True, "answer": "$42", "evidence": "Balance: $42"}])
    with closing(Compass(db_path=tmp_path / "c.sqlite", complete=a)) as e:
        assert e.act("Open the dashboard and tell me the balance", url, fallback=False).learned
        with closing(sqlite3.connect(tmp_path / "c.sqlite")) as db:
            assert code not in str(db.execute("SELECT body_json FROM action_skills").fetchall())
        a.turns = [{"done": False, "impossible": "asked"}]
        assert e.act("Open the dashboard and tell me the balance", url, fallback=False).answer == "$42"
        a.turns = [{"done": True, "answer": "$42", "evidence": "Balance: $42"}]
        assert not e.act("What is the balance?", f"{url}dash?token={code}", fallback=False).learned
    jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.SflKxwRJSMeKKF2QT4"
    assert all("{*}" in without_tokens(f"/x?{k}={jwt}") for k in ("token", "auth_token", "session_token", "sid", "auth"))
    for value, hidden in (("abc123def456.sig789xyz", True), ("abc%2Bdef%2F123%3D", True), ("ethereum", False)):
        assert ("{*}" in without_tokens("/x?token=" + value)) is hidden
    assert without_tokens("/x?session=2024-25-winter") == "/x?session=2024-25-winter"
    kept = without_tokens("/dash?token=" + code + "&tab=2")
    assert _path_matches(kept, "https://a.example/dash?token=b92f0c77b2e94d5c&tab=2", {}) and not _path_matches(kept, "https://a.example/dash?token=b92f0c77b2e94d5c&tab=3", {})


@pytest.mark.parametrize("times_out", [None, httpx.ReadTimeout, httpx.ReadError])
def test_a_call_is_never_counted_for_less_than_it_may_cost(tmp_path, times_out):
    ledger, held = SpendLedger(tmp_path / "l.json", cap_usd=50.0), []

    def answer(request):
        held.append(ledger.summary()["reserved_usd"])
        if times_out:
            raise times_out("lost", request=request)
        return httpx.Response(500, request=request)

    async def call(most):
        transport = BudgetedOpenAITransport(ledger)
        transport._inner = httpx.MockTransport(answer)
        async with httpx.AsyncClient(transport=transport) as client:
            await client.post("https://api.openai.com/v1/chat/completions", json={"model": "gpt-6.2-sol", "max_completion_tokens": most})
    for most in (20_000, 200_000):
        with pytest.raises(times_out) if times_out else nullcontext():
            asyncio.run(call(most))
    assert held[1] > 5 * held[0]
    assert ledger.summary()["spent_usd"] == pytest.approx(sum(held) if times_out else 0) and not ledger.summary()["reserved_usd"]


def test_a_paid_answer_is_not_lost_when_the_list_of_calls_cannot_be_written(tmp_path, monkeypatch):
    ledger = SpendLedger(tmp_path / "l.json", cap_usd=1.0)
    call = {"model": "gpt-6.2-sol", "tag": "act", "input_tokens": 10, "cached_tokens": 0, "output_tokens": 5, "usd": 0.25}
    ledger.settle(ledger.reserve(0.5), **call)
    log = tmp_path / "l.json.calls.jsonl"
    log.write_text(log.read_text() + '\n{"ts": 17', encoding="utf-8")  # cut off
    ledger.settle(ledger.reserve(0.5), **call)
    assert log.read_text().split("\n")[-1].endswith('"usd": 0.25}')
    monkeypatch.setattr(SpendLedger, "_log", lambda *a: (_ for _ in ()).throw(OSError("in use")))
    ledger.settle(ledger.reserve(0.5), **call)
    assert (ledger.summary()["spent_usd"], ledger.summary()["calls"], ledger.summary()["reserved_usd"]) == (0.75, 3, 0)
