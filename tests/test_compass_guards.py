"""Offline tests for the guards: what counts as a commit, and that nothing commits without its own yes."""
from __future__ import annotations

import pytest

from compass.act_agent import AgentActions
from compass.guards import commits, commits_request, grave_question
from test_compass_actions import Actor, _els, _eng, shop  # noqa: F401 - the fixture

NOTE = [{"steps": [("fill", ("textbox", "Note"), "hello"), ("click", ("button", "Post"), "")], "expect": "Posted: {answer}",
         "answer": "x", "params": {"note": "hello"}}]


def _task(shop, note="hello"):  # noqa: F811
    return f"On {shop.url}/notes post the note {note} and tell me what it says was posted", f"{shop.url}/notes"


def _posted(shop):  # noqa: F811
    return [w["form"]["text"] for w in shop.writes if w["path"] == "/notes"]


@pytest.mark.parametrize("name", ["Buy now", "Pay $20.00", "Place order", "Place your order", "Confirm and pay", "Complete purchase", "Post", "Reply",
                                  "Send message", "Delete", "Yes, delete it", "Delete draft", "Book now", "Cancel subscription",
                                  "Submit application", "Submit review", "Transfer money", "Publish", "Confirm booking", "Close my account"])
def test_controls_that_commit(name):
    assert commits("click", "", {"name": name})


@pytest.mark.parametrize("name", ["Sign in", "Add to cart", "Search", "Remove", "Postcode lookup", "Orders", "Order by price", "Bookmarks",
                                  "Next", "Submit", "Save settings", "Sender", "Accept all cookies", "Continue", "Filter",
                                  "Books", "Review", "Review details", "Show deleted", "Checkout", "Convert"])
def test_controls_that_do_not(name):
    assert not commits("click", "", {"name": name})


def test_what_a_control_stands_in_and_enter_and_links():
    assert commits("click", "", {"name": "Submit", "card": True}) and commits("click", "", {"name": "Yes", "box": "Are you sure? This cannot be undone"})
    assert not commits("click", "", {"name": "Accept", "box": "We use cookies. You can delete them later"})
    assert not commits("click", "", {"name": "Delete account help", "link": True})  # a link opens a page
    assert commits("press", "Enter", {"form": True, "submit": "Post"}) and not commits("press", "Enter", {"form": True, "submit": "Search"})
    assert commits("press", "Enter", {"text": True, "field": "Message Sam"}) and not commits("press", "Tab", {"form": True, "submit": "Post"})
    assert commits_request("DELETE", "https://a.example/items/3", False) and commits_request("POST", "https://a.example/api/place-order", False)
    assert commits_request("POST", "https://a.example/orders", True) and not commits_request("POST", "https://a.example/orders", False)
    assert not commits_request("DELETE", "https://a.example/cart/3", False) and not commits_request("POST", "https://a.example/login", True)
    assert grave_question("Delete the draft?") and not grave_question("Leave this page?")


def test_a_commit_is_asked_about_each_time_and_only_yes_lets_it_go(tmp_path, shop):  # noqa: F811
    asked: list[dict] = []
    say = {"yes": False}

    def confirm(about):
        asked.append(about)
        return say["yes"]
    eng = _eng(tmp_path, Actor(NOTE * 2))
    r = eng.act(*_task(shop), confirm=confirm)
    assert r.status == "approval_required" and not _posted(shop) and r.metadata["confirm"]["control"] == "Post", r.metadata
    say["yes"] = True
    assert eng.act(*_task(shop), confirm=confirm).learned and _posted(shop) == ["hello"]
    say["yes"], before = False, len(asked)
    again = eng.act(*_task(shop, "bye"), confirm=confirm)  # the saved route: asked about before it starts
    assert again.status == "approval_required" and _posted(shop) == ["hello"] and not again.metadata["trace"]["steps"]
    assert len(asked) == before + 1 and 'click button "Post"' in asked[-1]["steps"][0] and "bye" in asked[-1]["task"]
    say["yes"] = True
    again = eng.act(*_task(shop, "bye"), confirm=confirm)
    assert again.ok and again.answer == "bye" and again.model_calls == 0 and len(asked) == before + 2 and _posted(shop) == ["hello", "bye"]
    eng.act(*_task(shop, "bye"), commit_approved=True)  # everything approved: nobody is asked
    assert len(asked) == before + 2 and _posted(shop) == ["hello", "bye", "bye"]
    eng.close()


def test_an_ordinary_send_is_not_asked_about(tmp_path, shop):  # noqa: F811
    def confirm(about):
        raise AssertionError(about)
    eng = _eng(tmp_path, Actor([{"steps": [("fill", ("textbox", "User name"), "alice"), ("fill", ("textbox", "Password"), "orchid-42"),
                                           ("click", ("button", "Sign in"), "")], "expect": "Welcome back, alice!",
                                 "answer": "Welcome back, alice!", "params": {"username": "alice", "password": "orchid-42"}}]))
    r = eng.act(f"Sign in to {shop.url}/login as alice with password orchid-42 and tell me the welcome message", f"{shop.url}/login", confirm=confirm)
    assert r.ok and r.answer == "Welcome back, alice!", r.metadata
    eng.close()


@pytest.mark.parametrize("button, said", [("X", "Draft is gone"), ("Tidy", "Second is gone")])
def test_controls_that_do_not_say_what_they_do_are_held_back_by_what_they_ask_or_send(tmp_path, shop, button, said):  # noqa: F811
    task, url = f"On {shop.url}/bins press {button} and tell me what the page says", f"{shop.url}/bins"
    turns = [{"steps": [("click", ("button", button), "")], "expect": said, "answer": said}]
    for yes in (False, True):
        (tmp_path / str(yes)).mkdir()
        eng = _eng(tmp_path / str(yes), Actor(list(turns)))
        asked = []
        r = eng.act(task, url, confirm=lambda about: asked.append(about) or yes)  # noqa: B023
        assert len(asked) == 1 and r.ok is yes and len(shop.writes) == int(yes), (r.metadata, shop.writes)
        eng.close()


def test_the_time_someone_takes_to_answer_is_not_the_runs(tmp_path, shop, monkeypatch):  # noqa: F811
    import time

    eng = _eng(tmp_path, Actor(NOTE))
    r = eng.act(*_task(shop), confirm=lambda about: time.sleep(13) or True, max_time_s=20)
    assert r.ok and r.answer == "hello", r.metadata
    eng.close()


def test_an_agent_must_come_back_with_the_users_yes(tmp_path, shop):  # noqa: F811
    eng = _eng(tmp_path, Actor([]))
    acts = AgentActions(eng)

    def el(page, name):
        return next(e["i"] for e in _els(page) if e["name"] == name)
    got = acts.start(*_task(shop), allow_sends=True)
    sid, steps = got["session_id"], [{"verb": "fill", "el": el(got["page"], "Note"), "value": "hello"},
                                     {"verb": "click", "el": el(got["page"], "Post"), "value": ""}]
    out = acts.step(sid, steps)
    assert out["status"] == "approval_required" and out["confirm"]["control"] == "Post" and not _posted(shop)
    post = {"verb": "click", "el": el(out["page"], "Post"), "value": ""}
    assert acts.step(sid, [post])["status"] == "approval_required"  # asking again is not a yes
    out = acts.step(sid, [post], confirmed=True)
    assert out["ok"] and _posted(shop) == ["hello"]
    done = acts.done(sid, "hello", "Posted: hello", [{"name": "note", "value": "hello"}])
    assert done["ok"] and done["learned"], done
    held = acts.start(*_task(shop, "bye"), allow_sends=True)
    assert held["status"] == "approval_required" and "session_id" not in held and _posted(shop) == ["hello"]
    sent = acts.start(*_task(shop, "bye"), allow_sends=True, confirmed=True)
    assert sent["ok"] and sent["answer"] == "bye" and _posted(shop) == ["hello", "bye"], sent
    assert acts.start(*_task(shop, "bye"), confirmed=True)["status"] == "approval_required"  # a yes does not stand in for allow_sends
    assert _posted(shop) == ["hello", "bye"]
    eng.close()


def test_a_run_that_may_not_send_is_never_handed_to_browser_use(tmp_path, shop):  # noqa: F811
    def hand_over(*a, **k):
        raise AssertionError("nothing there stops it from sending")
    for kw in ({}, {"confirm": lambda about: True}):
        eng = _eng(tmp_path, Actor([{"impossible": "no"}]))
        r = eng.act(f"On {shop.url}/notes read the heading {len(kw)}", f"{shop.url}/notes", fallback_runner=hand_over, **kw)
        assert not r.ok and "Browser Use" in r.metadata["no_fallback"]
        eng.close()
