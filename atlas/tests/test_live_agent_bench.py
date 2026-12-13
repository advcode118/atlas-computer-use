"""Integrity checks for the isolated cold/repeat pilot. No provider or public web access."""
import json
import shutil
from types import SimpleNamespace

import httpx
import pytest
from eval import live_agent_bench as pilot

START = "https://example.org/"
INDEX = START + "library/"
TARGET = START + "docs/alpha"
TASK = "Read Alpha docs"
PATH = (START, INDEX, TARGET)


def audit(events, **changes):
    stats = dict(navigation="matched", outcome="fresh", primary_heading=True, scope="page",
                 documents=len(events), route_documents=len(events), fallback=False)
    stats.update(changes)
    result = {"url": TARGET, "untrusted_text": "Alpha docs"}
    return pilot.audit_attempt(stats, result, events, START, TASK, "compass", "repeat", PATH)


def test_replay_requires_the_whole_confirmed_walk_and_no_model_help():
    walk = [("get", url) for url in PATH]
    assert audit(walk) == "passed"
    assert audit(walk[::2]) == "unconfirmed_replay"
    assert audit(walk[:-1]) == "missing_live_navigation"
    assert audit(walk, primary_heading=False) == "missing_primary_heading"
    assert audit(walk, scope="heading") == "invalid_heading_scope"
    assert audit(walk, navigation=None) == "inconsistent_navigation"
    assert audit(walk[:1] + [("plan", None)] + walk[1:], calls=1, planner_calls=1,
                 documents=3, route_documents=3) == "inconsistent_navigation"


def test_unrelated_recheck_or_agent_finish_does_not_prove_a_demonstration():
    events = [("get", START), ("agent", None), ("get", INDEX), ("get", TARGET),
              ("check", START), ("check", START + "other"), ("check", TARGET)]
    stats = dict(navigation=None, fallback=True, calls=1, documents=6, agent_status="completed",
                 verified=1, learning_submitted=1, handoff_at_start=True)
    assert audit(events, **stats) == "missing_browser_action"
    assert audit(events, python_actions=1, **stats) == "unproven_publication"
    events[-2] = ("check", INDEX)
    assert audit(events, python_actions=1, **stats) == "passed"
    events[1], events[2] = events[2], events[1]
    assert audit(events, python_actions=1, **stats) == "unproven_publication"


def test_interrupted_pilot_has_no_selective_score(tmp_path, monkeypatch):
    args = SimpleNamespace(expanded=True, repeat=True, ultrafast=True, planner=True, vision=False,
                           output=tmp_path / "report.json")

    def interrupt(args, report, cases, paid):
        report["rows"].append({"site": "one"})
        raise TimeoutError

    monkeypatch.setattr(pilot, "run_pairs", interrupt)
    with pytest.raises(TimeoutError):
        pilot.run(args, "offline")
    report = json.loads(args.output.read_text())
    assert not report["complete"] and report["expected_pairs"] == 24
    assert len(report["rows"]) == 1 and "summary" not in report and "repeat" not in report


@pytest.mark.skipif(not shutil.which("bwrap"), reason="requires the isolated Linux Browser Use worker")
@pytest.mark.parametrize("drift", [False, True])
def test_isolated_worker_proves_live_replay_with_changed_page_content(tmp_path, monkeypatch, drift):
    # Only HTML and model responses are simulated. Use both real browser paths,
    # including the separate verification browser and a new tab on each visit.
    args = SimpleNamespace(expanded=True, repeat=True, ultrafast=True, planner=True, vision=False,
                           output=tmp_path / "report.json")
    cases = [("synthetic", START, "Read {} docs", [("Alpha", TARGET, "edition")])]
    monkeypatch.setattr(pilot, "workload", lambda expanded: cases)
    reads = []
    observations = []
    grade = pilot.grade

    def observe(result, expected, evidence):
        observations.append(result.get("untrusted_text"))
        return grade(result, expected, evidence)

    def page(request):
        reads.append(str(request.url))
        title = "Other" if drift and reads.count(TARGET) > 3 else "Alpha docs"
        text = {START: '<a href="/library/">Library</a><a href="/misc/">Other</a>',
                INDEX: '<a href="/docs/alpha">Alpha</a>',
                TARGET: f'<h1>{title}</h1>edition {reads.count(TARGET)}'}[str(request.url)]
        return httpx.Response(200, headers={"content-type": "text/html"}, content=text.encode())

    def respond(request):
        body = json.loads(request.content)
        if "response_format" in body:
            message = {"role": "assistant", "content": '{"element_id":1}'}
        else:
            turns = sum(m["role"] == "tool" for m in body["messages"])
            # The simulated browser follows live links, never the grader's target.
            code = 'goto_url(js("document.links[0].href")); print(js("location.href"))'
            tool = {"name": "finish", "arguments": json.dumps({"success": True, "result": "Done"})} if turns >= 2 else {
                "name": "python", "arguments": json.dumps({"code": code})}
            message = {"role": "assistant", "tool_calls": [{"type": "function", "function": tool, "id": f"call{turns}"}]}
        reason = "tool_calls" if "tool_calls" in message else "stop"
        return httpx.Response(200, json={"id": "offline", "model": "offline", "object": "chat.completion", "created": 1,
                                        "usage": {"prompt_tokens": 100, "completion_tokens": 25, "total_tokens": 125},
                                        "choices": [{"index": 0, "message": message, "finish_reason": reason}]})

    client = httpx.Client
    monkeypatch.setattr(pilot, "grade", observe)
    with client(transport=httpx.MockTransport(page)) as web:
        monkeypatch.setattr(pilot, "_http_client", lambda: web)
        monkeypatch.setattr(httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(respond))
                            if "transport" not in kw else client(**kw))
        pilot.run(args, "offline")
    raw = args.output.read_text()
    report = json.loads(raw)
    assert report["complete"] and report["summary"]["paired_fresh"] == 2, reads
    assert report["summary"]["paired_audited"] == (1 if drift else 2)
    assert report["repeat"]["confirmed_replays"] == (0 if drift else 1)
    cold, repeat = (row["compass"] for row in report["rows"])
    assert cold["trace"] == ["get:0", "plan", "get:1", "get:2", "check:0", "check:1", "check:2"]
    if drift:
        assert repeat["fallback"] and not repeat["verified"] and repeat["audit"] == "missing_primary_heading"
        assert report["rows"][1]["browser_use"]["audit"] == "missing_primary_heading"
        assert reads == [*PATH, *PATH, *PATH, *PATH, INDEX, TARGET, *PATH]
        assert [text.split()[-1] for text in observations] == ["1", "2", "5", "6"]
    else:
        assert repeat["trace"] == ["get:0", "get:1", "get:2"]
        assert reads == list(PATH) * 5
        assert [text.split()[-1] for text in observations] == ["1", "2", "4", "5"]
    assert not any(value in raw for value in ("example.org", "edition", "Alpha", "goto_url"))
