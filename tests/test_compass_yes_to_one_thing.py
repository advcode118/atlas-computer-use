"""A yes is a yes to one thing, and what only reads sends nothing."""

import asyncio
import sqlite3
from contextlib import closing, nullcontext

import httpx
import pytest

from compass import Compass
from compass.act_agent import AgentActions
from compass.actions import _path_matches, without_tokens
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


def click(name, role="button"):
    return [("click", (role, name), "")]


@pytest.mark.parametrize("html, steps", [
    ("<a href='/delete/42'>Remove it</a>", click("Remove it", "link")),
    ("<a href='/posts' onclick=\"event.preventDefault();{}\">Post</a>".format(SEND.format("/api/thing", "POST")), click("Post", "link")),
    ("<button onclick=\"{}\">Go</button>".format(SEND.format("/api/orders", "POST")), click("Go")),
    ("<label for=m>Message</label><textarea id=m onkeydown=\"if(event.key=='Enter'){}\"></textarea>".format(SEND.format("/api/thing", "POST")),
     [("fill", ("textbox", "Message"), "hello"), ("press", ("textbox", "Message"), "Enter")]),
])
def test_what_commits_is_asked_about_whatever_it_looks_like(run, html, steps):
    asked, sent = run(f"<h1>Page</h1>{html}<p id=o>Ready</p>", steps)
    assert len(asked) == 1 and not sent


def test_a_link_that_only_opens_a_page_is_not_asked_about(run):
    asked, sent = run("<h1>Page</h1><a href='/reply/guide'>Reply</a>", click("Reply", "link"))
    assert not asked and sent


@pytest.mark.parametrize("how", [{}, {"commit_approved": False}])
def test_a_page_that_deletes_as_it_opens(run, how):
    asked, sent = run("<h1>Page</h1><p id=o>Done it</p><script>fetch('/api/account/1',{method:'DELETE'})</script>", [], **how)
    assert not asked and not sent


def test_nothing_that_acts_by_being_opened_without_leave(run):
    assert not run("<h1>Page</h1><a href='/items/42/delete'>More</a>", click("More", "link"), commit_approved=False)[1]


@pytest.mark.parametrize("url, acts", [
    ("/delete/42", True), ("/items/42/delete", True), ("/unsubscribe?user=7", True), ("/delete.php?id=4", True), ("/orders/A-17/cancel/", True),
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
        assert r.answer == "Active" and "99" not in str(r.evidence)
        ag = AgentActions(e)
        got = ag.start(task + " now", url, allow_sends=True)
        got = ag.step(got["session_id"], [{"verb": "fill", "el": 0, "value": "alice"}, {"verb": "fill", "el": 1, "value": word}, {"verb": "click", "el": 2}])
        assert "Active" in str(got) and "p%40ss" not in str(got)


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
    kept = without_tokens("/dash?token=" + code + "&tab=2")
    assert _path_matches(kept, "https://a.example/dash?token=b92f0c77b2e94d5c&tab=2", {}) and not _path_matches(kept, "https://a.example/dash?token=b92f0c77b2e94d5c&tab=3", {})


@pytest.mark.parametrize("times_out", [False, True])
def test_a_call_is_never_counted_for_less_than_it_may_cost(tmp_path, times_out):
    ledger, held = SpendLedger(tmp_path / "l.json", cap_usd=50.0), []

    def answer(request):
        held.append(ledger.summary()["reserved_usd"])
        if times_out:
            raise httpx.ReadTimeout("slow", request=request)
        return httpx.Response(500, request=request)

    async def call(most):
        transport = BudgetedOpenAITransport(ledger)
        transport._inner = httpx.MockTransport(answer)
        async with httpx.AsyncClient(transport=transport) as client:
            await client.post("https://api.openai.com/v1/chat/completions", json={"model": "gpt-6.2-sol", "max_completion_tokens": most})
    for most in (20_000, 200_000):
        with pytest.raises(httpx.ReadTimeout) if times_out else nullcontext():
            asyncio.run(call(most))
    assert held[1] > 5 * held[0]
    assert ledger.summary()["spent_usd"] == pytest.approx(sum(held) if times_out else 0) and not ledger.summary()["reserved_usd"]
