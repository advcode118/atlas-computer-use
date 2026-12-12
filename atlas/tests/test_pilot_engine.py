"""Behaviour tests for the code pilot's program runner, agreement loop and repeat visits."""
import http.server
import threading
import time
from concurrent.futures import Future
from types import SimpleNamespace

import pytest

from lxml import html

from atlas.compass import progrun
from atlas.compass.pagedoc import _text_of
from atlas.compass.pageweb import NeedsApproval, Page, Web
from atlas.compass.pilot import SYSTEM, Meter, Pilot, Programs, Solver, controls, differing, digest, goal_urls


# ---------------------------------------------------------------------- progrun


def test_allowed_imports_are_available_as_pure_bundles():
    code = r'''import re, json, math, statistics, itertools, functools, datetime, decimal, fractions, html, operator, string, unicodedata, collections
import urllib.parse
def solve(web):
    return {
      "m": math.floor(2.8), "j": json.loads("{\"x\": 1}")["x"], "s": statistics.mean([1, 3]),
      "i": list(itertools.islice(itertools.count(4), 2)), "f": functools.reduce(operator.add, [1, 2]),
      "d": datetime.date(2024, 1, 2).isoformat(), "de": str(decimal.Decimal("1.5") + decimal.Decimal("2.5")),
      "fr": str(fractions.Fraction(1, 4)), "h": html.escape("<x>"), "st": string.ascii_lowercase[:2],
      "u": unicodedata.name("A"), "c": collections.Counter("ababa")["a"], "re": bool(re.search("a", "cat")),
      "url": urllib.parse.urlsplit("https://example.test/a").path,
    }
'''
    run = progrun.run(code, None, timeout_s=2)
    assert run.error == ""
    assert run.value["m"] == 2
    assert run.value["j"] == 1
    assert run.value["f"] == 3
    assert run.value["url"] == "/a"


@pytest.mark.parametrize("code", [
    "import os\ndef solve(web):\n    return os.getcwd()",
    "import subprocess\ndef solve(web):\n    return subprocess.call(['exit', '0'])",
    "import ctypes\ndef solve(web):\n    return ctypes",
    "from os import system\ndef solve(web):\n    return system('exit 0')",
    "from pathlib import Path\ndef solve(web):\n    return Path('x').read_text()",
    "def solve(web):\n    return open('x').read()",
    "def solve(web):\n    return math.sqrt.__self__",
    "def solve(web):\n    return json.loads.__globals__",
    "def solve(web):\n    return '{0.__class__}'.format(1)",
    "def solve(web):\n    take = operator.attrgetter('__class__')\n    return take(1)",
    "def solve(web):\n    runner = functools.partial(open, 'x')\n    return runner()",
    "def solve(web):\n    runner = functools.partial(__import__, 'os')\n    return runner()",
], ids=[
    "import-os", "import-subprocess", "import-ctypes", "from-os-system", "pathlib-file", "open-file",
    "module-attribute-self", "module-attribute-globals", "literal-str-format-dunder", "operator-attrgetter",
    "functools-partial-open", "functools-partial-import",
])
def test_file_process_import_and_introspection_escapes_are_refused(code):
    run = progrun.run(code, None, timeout_s=2)
    assert run.error
    assert not run.has_value


def test_endless_loop_is_stopped_in_time():
    started = time.monotonic()
    run = progrun.run("while True:\n    pass\n", None, timeout_s=1)
    elapsed = time.monotonic() - started
    assert run.error == "TimeoutError: the program ran longer than 1 s"
    assert elapsed < 2.5
    assert not run.has_value


def test_printed_output_is_bounded_and_marked_as_cut():
    run = progrun.run('print("x" * 16000)\n', None, timeout_s=2)
    marker = "\n... [output cut]"
    assert run.error == ""
    assert len(run.printed) <= 14_000 + len(marker)
    assert run.printed.endswith(marker)


def test_runtime_errors_name_the_failing_program_line():
    code = "def solve(web):\n    first = 1\n    return missing_name + first\n"
    run = progrun.run(code, None, timeout_s=2)
    assert "NameError" in run.error
    assert "at line 3: return missing_name + first" in run.error


def test_a_syntax_error_returns_an_error_and_no_answer():
    run = progrun.run("def solve(web)\n    return 1\n", None, timeout_s=2)
    assert "SyntaxError" in run.error
    assert run.value is None
    assert not run.has_value


def test_typed_in_flags_literals_but_not_goal_words_booleans_or_page_reads():
    typed_code = 'def solve(web):\n    return {"answer": "Alpha result"}\n'
    assert progrun.typed_in(typed_code, {"answer": "Alpha result"}, "what is the result?") == ["Alpha result"]

    goal_code = 'def solve(web):\n    return {"answer": "Alpha"}\n'
    assert progrun.typed_in(goal_code, {"answer": "Alpha"}, "choose Alpha or Beta") == []

    assert progrun.typed_in('def solve(web):\n    return {"answer": True, "missing": None}\n',
                            {"answer": True, "missing": None}, "is it true?") == []

    read_code = 'def solve(web):\n    return {"answer": web.get("https://example.test").text}\n'
    assert progrun.typed_in(read_code, {"answer": "Read from the page"}, "what is shown?") == []


def test_typed_in_rejects_signed_bytes_and_split_literals_outside_the_goal():
    """A number or string written in the program is still typed in when it is not one constant node."""
    signed = 'def solve(web):\n    return {"delta": -100}\n'
    assert progrun.typed_in(signed, {"delta": -100}, "what is the delta?") == ["-100"]
    assert progrun.typed_in(signed, {"delta": -100}, "use the delta -100") == []
    assert progrun.typed_in(signed, {"delta": -100}, "use the delta 100") == ["-100"]
    assert progrun.typed_in('def solve(web):\n    return {"n": -3}\n', {"n": -3}, "how many?") == []
    assert progrun.typed_in('def solve(web):\n    return {"n": 12}\n', {"n": 12}, "how many?") == []
    assert progrun.typed_in('def solve(web):\n    return {"n": "12"}\n', {"n": "12"}, "how many?") == []

    coded = 'def solve(web):\n    return {"answer": b"Alpha result".decode()}\n'
    assert progrun.typed_in(coded, {"answer": "Alpha result"}, "what is the result?") == ["Alpha result"]
    assert progrun.typed_in(coded, {"answer": "Alpha result"}, "read the Alpha result") == []

    digits = 'def solve(web):\n    return {"code": int("12345")}\n'
    assert progrun.typed_in(digits, {"code": 12345}, "what is the code?") == ["12345"]
    assert progrun.typed_in(digits, {"code": 12345}, "the code is 12345") == []
    assert progrun.typed_in('def solve(web):\n    return {"code": str(12345)}\n',
                            {"code": "12345"}, "what is the code?") == ["12345"]
    assert progrun.typed_in('def solve(web):\n    return {"code": "13"}\n', {"code": "13"}, "what is the code?") == ["13"]
    assert progrun.typed_in('def solve(web):\n    return {"code": "13"}\n', {"code": "13"}, "item 13") == []

    split = 'def solve(web):\n    return {"answer": "Alpha" + " result"}\n'
    assert progrun.typed_in(split, {"answer": "Alpha result"}, "what is the result?") == ["Alpha result"]
    assert progrun.typed_in(split, {"answer": "Alpha result"}, "the Alpha result") == []
    joined = 'def solve(web):\n    return {"answer": f"Alpha {\'result\'}"}\n'
    assert progrun.typed_in(joined, {"answer": "Alpha result"}, "what is the result?") == ["Alpha result"]
    pieces = 'def solve(web):\n    return {"answer": "".join(["Alpha", " result"])}\n'
    assert progrun.typed_in(pieces, {"answer": "Alpha result"}, "what is the result?") == ["Alpha result"]
    assert progrun.typed_in('def solve(web):\n    return {"n": "1" + "2"}\n', {"n": "12"}, "how many?") == []


# ---------------------------------------------------------------------- pilot fixtures


class AnswerHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, status: int, body: str) -> None:
        raw = body.encode()
        self.send_response(status)
        self.send_header("content-type", "text/html; charset=utf-8")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path == "/down":
            self._send(500, "<html><title>Error</title><body>server broke</body></html>")
            return
        if self.path != "/answer":
            self._send(404, "not here")
            return
        with self.server.lock:
            self.server.get_hits += 1
            answer = self.server.answer_text
            variant = self.server.variant
        if variant == 1:
            body = (f'<html><body><h1>Answers</h1><div id="answer">{answer}</div>'
                    f'<div id="other">Omega</div></body></html>')
        elif variant == 2:
            body = f'<html><body><h1>Answers changed</h1><section id="fresh-answer">{answer}</section></body></html>'
        elif variant == 4:
            body = ('<html><body><table><tr><th>Name</th><th>Price</th></tr>'
                    f'<tr><td>Blue Widget</td><td>{answer}</td></tr>'
                    '<tr><td>Green Widget</td><td>$14</td></tr></table></body></html>')
        else:
            body = (f'<html><body><h1>Answers changed</h1><div id="answer">Shadow</div>'
                    f'<section id="fresh-answer">{answer}</section></body></html>')
        self._send(200, body)


@pytest.fixture
def pilot_server():
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), AnswerHandler) as server:
        server.lock = threading.Lock()
        server.get_hits = 0
        server.answer_text = "Alpha"
        server.variant = 1
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        yield SimpleNamespace(url=f"http://127.0.0.1:{server.server_port}/answer", server=server)
        server.shutdown()
        thread.join()


def get_hits(server) -> int:
    with server.lock:
        return server.get_hits


def set_answer(server, answer: str, variant: int) -> None:
    with server.lock:
        server.answer_text = answer
        server.variant = variant


def reader_program(url: str, selector: str = "#answer") -> str:
    return f'''# reading: read the element that holds the answer on the live page.
def solve(web):
    page = web.get({url!r})
    nodes = page.select({selector!r})
    assert nodes, "answer element missing"
    return {{"answer": nodes[0].get_text(strip=True)}}
'''


def fenced(code: str) -> str:
    return f"```python\n{code}\n```"


def fake_complete(choose):
    state = {"calls": 0, "lock": threading.Lock(), "replies": []}

    def complete(model, system, messages, **kwargs):
        with state["lock"]:
            state["calls"] += 1
            number = state["calls"]
            text = choose(messages, number)
            state["replies"].append(text)
        return {"text": text, "attempts": 1, "usd": 0.0}

    return complete, state


def pilot_for(tmp_path, complete, *, solvers=2):
    return Pilot(programs=Programs(tmp_path), complete=complete, solvers=solvers)


def goal_for(url: str) -> str:
    return f"Open {url} and return JSON with exactly the key answer, the answer shown."


@pytest.mark.parametrize("goal", ["", " ", "\t", "\n", " \n\t ", "\u00a0"])
def test_empty_or_whitespace_goal_abstains_without_calling_a_model(tmp_path, goal):
    complete, state = fake_complete(lambda _messages, _n: "invented answer")
    result = pilot_for(tmp_path, complete).run(goal, max_time_s=30)
    assert result.status == "abstained"
    assert result.result is None
    assert result.reason == "goal is empty"
    assert state["calls"] == 0
    assert result.leaf_llm_calls == 0


# ---------------------------------------------------------------------- pilot agreement


def test_two_agreeing_solvers_complete(pilot_server, tmp_path):
    correct = reader_program(pilot_server.url)
    complete, state = fake_complete(lambda _messages, _n: fenced(correct))
    result = pilot_for(tmp_path, complete).run(goal_for(pilot_server.url), max_time_s=40)
    assert result.status == "completed"
    assert result.result == {"answer": "Alpha"}
    assert state["calls"] == 2
    assert result.leaf_llm_calls == 2
    assert result.metadata["plan_save"] == "saved"


def test_no_reuse_solves_without_writing_a_program(pilot_server, tmp_path):
    correct = reader_program(pilot_server.url)
    complete, _ = fake_complete(lambda _messages, _n: fenced(correct))
    pilot = pilot_for(tmp_path, complete)
    result = pilot.run(goal_for(pilot_server.url), plan_reuse=False, max_time_s=40)
    assert result.result == {"answer": "Alpha"}
    assert result.metadata["plan_reuse"] == "disabled"
    assert not list(pilot.programs.root.glob("*.json"))


def test_opened_404_and_500_pages_are_not_successful_evidence_receipts(pilot_server, tmp_path):
    """A page the server answers with 404 or 500 is not a verified evidence receipt."""
    missing = pilot_server.url.replace("/answer", "/no-such-entry")
    broken = pilot_server.url.replace("/answer", "/down")
    goal = goal_for(pilot_server.url)
    web = Web(goal)
    try:
        live = web.get(pilot_server.url)
        gone = web.get(missing)
        down = web.get(broken)
    finally:
        web.close()
    assert (live.status, gone.status, down.status) == (200, 404, 500)
    result = pilot_for(tmp_path, lambda *_a, **_k: {})._result(
        "completed", {"answer": "Alpha"}, None, list(web.opened), Meter(), time.monotonic(), {})
    assert all(r.get("http_status", 0) < 400 for r in result.receipts)
    successful = [r for r in result.receipts if r.get("ok") is True and r.get("verified") is True]
    assert all(r["http_status"] not in (404, 500) for r in successful)
    assert missing not in [r["final_url"] for r in successful]
    assert broken not in [r["final_url"] for r in successful]
    assert any(r["final_url"] == pilot_server.url and r["http_status"] == 200 for r in successful)


def test_the_second_solver_starts_after_the_first_with_the_same_opening(pilot_server, tmp_path):
    seen = []

    def choose(messages, number):
        seen.append((time.monotonic(), messages[0]["content"]))
        return fenced(reader_program(pilot_server.url))

    complete, _ = fake_complete(choose)
    assert pilot_for(tmp_path, complete).run(goal_for(pilot_server.url)).status == "completed"
    (t1, first), (t2, second) = seen
    assert first == second
    assert t2 - t1 > 0.5


def test_disagreement_that_converges_completes(pilot_server, tmp_path):
    correct = fenced(reader_program(pilot_server.url, "#answer"))
    wrong = fenced(reader_program(pilot_server.url, "#other"))

    def choose(messages, number):
        last = messages[-1]["content"]
        if "Another solver" in last:
            return correct
        return correct if number % 2 else wrong

    complete, state = fake_complete(choose)
    result = pilot_for(tmp_path, complete).run(goal_for(pilot_server.url), max_time_s=40)
    assert result.status == "completed"
    assert result.result == {"answer": "Alpha"}
    assert state["calls"] == 4
    assert result.metadata["disagreed_on"] == ["answer"]


def test_disagreement_that_does_not_converge_abstains(pilot_server, tmp_path):
    correct = fenced(reader_program(pilot_server.url, "#answer"))
    wrong = fenced(reader_program(pilot_server.url, "#other"))
    complete, state = fake_complete(lambda _messages, number: correct if number % 2 else wrong)
    result = pilot_for(tmp_path, complete).run(goal_for(pilot_server.url), max_time_s=40)
    assert result.status == "abstained"
    assert "still disagree" in result.reason
    assert state["calls"] == 4


def test_failed_settle_after_disagreement_abstains_without_either_answer(tmp_path):
    """Two solvers disagree and the settle step fails: abstain, and do not return either answer.

    The completer is fake. The programs only add numbers, so nothing is opened and no model is called.
    """
    four = fenced("# reading: add the two shown pairs.\ndef solve(web):\n    return {'answer': 2 + 2}\n")
    six = fenced("# reading: add the other shown pairs.\ndef solve(web):\n    return {'answer': 3 + 3}\n")
    handed = []

    def choose(messages, _number):
        if any("Another solver" in m["content"] for m in messages):
            raise RuntimeError("settle failed")
        program = four if not handed else six
        handed.append(program)
        return program

    complete, state = fake_complete(choose)
    result = pilot_for(tmp_path, complete).run(
        "How many are shown? Return JSON with exactly the key answer.", max_time_s=40)
    assert handed == [four, six]
    assert state["calls"] == 4
    assert result.status == "abstained"
    assert result.result is None
    assert result.result not in ({"answer": 4}, {"answer": 6})
    assert "could not be settled" in result.reason


def test_empty_replies_do_not_ask_one_solver_past_its_turn_cap(tmp_path):
    """turns=2 is the cap for one solver, including when every reply is empty."""
    def choose(_messages, number):
        if number > 6:
            return "CANNOT_ANSWER: too many calls"
        return ""

    complete, state = fake_complete(choose)
    pilot = Pilot(programs=Programs(tmp_path), complete=complete, solvers=1, turns=2)
    result = pilot.run("Return JSON with exactly the key answer.", max_time_s=20)
    assert state["calls"] <= 2
    assert result.leaf_llm_calls <= 2
    assert result.metadata["solvers"][0]["turns"] <= 2
    assert result.status == "abstained"
    assert result.reason == "ran out of turns"


def test_one_solver_stopping_triggers_a_second_try(pilot_server, tmp_path):
    correct = fenced(reader_program(pilot_server.url))

    def choose(_messages, number):
        if number == 2:
            return "CANNOT_ANSWER: this solver cannot read it"
        return correct

    complete, state = fake_complete(choose)
    result = pilot_for(tmp_path, complete).run(goal_for(pilot_server.url), max_time_s=40)
    assert result.status == "completed"
    assert result.result == {"answer": "Alpha"}
    assert state["calls"] == 3
    assert "second_try" in result.metadata


def test_one_solver_model_exception_lets_the_other_finish(pilot_server, tmp_path):
    """A normal Exception from one model call must not abort the run before the other solver answers.

    Agreement stays: the surviving answer is not accepted until another solver reaches the same answer.
    The completer is local and never calls a provider.
    """
    correct = fenced(reader_program(pilot_server.url))

    def choose(_messages, number):
        if number == 1:
            raise RuntimeError("model call failed")
        return correct

    complete, state = fake_complete(choose)
    result = pilot_for(tmp_path, complete).run(goal_for(pilot_server.url), max_time_s=40)
    solvers = result.metadata["solvers"]
    assert result.status == "completed"
    assert result.result == {"answer": "Alpha"}
    assert any("RuntimeError" in s["failure"] for s in solvers)
    assert sum(s["answer"] == {"answer": "Alpha"} for s in solvers) >= 2
    assert state["calls"] >= 2
    assert "second_try" in result.metadata


def test_a_question_that_asks_for_an_action_stops_and_stays_stopped(pilot_server, tmp_path):
    """The other solver answering does not override a stop, and a program may not touch the page."""
    url = pilot_server.url
    clicking = fenced(f"def solve(web):\n    web.browser({url!r})\n    return {{'answer': web.get({url!r}).title}}")
    complete, state = fake_complete(
        lambda messages, n: "APPROVAL_REQUIRED: buying is not approved" if n > 1 else clicking)
    goal = f"Buy the item shown on {pilot_server.url}"
    pilot = pilot_for(tmp_path, complete)
    first = pilot.run(goal, max_time_s=30)
    assert first.status == "approval_required" and first.result is None
    calls = state["calls"]
    again = pilot.run(goal, max_time_s=30)
    assert again.status == "approval_required" and state["calls"] == calls


def test_a_field_named_order_is_not_a_purchase(pilot_server, tmp_path):
    seen = []
    complete, _state = fake_complete(
        lambda messages, n: seen.append(messages[0]["content"]) or fenced(reader_program(pilot_server.url)))
    goal = f"Open {pilot_server.url} and return the kingdom, phylum, order, family shown as JSON key answer."
    result = pilot_for(tmp_path, complete).run(goal, max_time_s=30)
    assert result.status == "completed" and result.result == {"answer": "Alpha"}
    assert all("APPROVAL_REQUIRED" in text for text in seen)


def test_suspicious_wording_turns_every_page_action_off():
    web = Web("Buy it on https://example.test/", read_only=True)
    with pytest.raises(NeedsApproval):
        web.browser("https://example.test/")


# ---------------------------------------------------------------------- repeat visits


def test_second_run_reuses_the_program_with_zero_model_calls_and_reopens_live(pilot_server, tmp_path):
    correct = reader_program(pilot_server.url)
    complete, state = fake_complete(lambda _messages, _n: fenced(correct))
    pilot = pilot_for(tmp_path, complete)
    goal = goal_for(pilot_server.url)
    first = pilot.run(goal, max_time_s=40)
    assert first.status == "completed"
    hits_after_first = get_hits(pilot_server.server)
    assert hits_after_first >= 1

    second = pilot.run(goal, max_time_s=40)
    assert second.status == "completed"
    assert second.result == {"answer": "Alpha"}
    assert second.metadata["plan_reuse"] == "hit"
    assert state["calls"] == 2
    assert second.leaf_llm_calls == 0
    assert get_hits(pilot_server.server) == hits_after_first + 1


def _refuse_model(*_args, **_kwargs):
    raise AssertionError("warm replay must not call a model")


def test_table_plan_reads_every_visit_and_never_stores_a_cell(pilot_server, tmp_path, monkeypatch):
    monkeypatch.setenv("ATLAS_PILOT_TABLE_REPLAY", "1")
    programs = Programs(tmp_path)
    goal = f"On {pilot_server.url}, what is the Price for Name = Blue Widget?"
    for price, outcome in [("$12", "learned"), ("$19", "hit")]:
        set_answer(pilot_server.server, price, 4)
        result = Pilot(programs=programs, complete=_refuse_model, allow_local_tables=True).run(goal)
        assert result.result == {"answer": price}
        assert result.metadata["table_replay"] == outcome
        assert result.model_calls == 0 and result.usd == 0
        assert price in result.receipts[0]["page_text_excerpt"]
        assert result.receipts[0]["opened_with"] == "browser"
    assert get_hits(pilot_server.server) == 2
    assert not programs.has_saved(goal, False)  # not an exact program
    records = list(programs.root.rglob("*.json"))
    assert len(records) == 1
    saved = records[0].read_text(encoding="utf-8")
    assert not any(cell in saved for cell in ("Blue Widget", "Green Widget", "$12", "$19", "$14"))


def test_replay_runs_the_program_only_after_saved_pages_are_open(monkeypatch):
    marks = {}

    def slow_get(self, url, render=False, wait_for=""):
        time.sleep(0.3)
        marks["open"] = time.monotonic()

    def fake_run(*_args, **_kwargs):
        marks["program"] = time.monotonic()
        out = progrun.Run()
        out.error = "held"
        return out

    monkeypatch.setattr(Web, "get", slow_get)
    monkeypatch.setattr(progrun, "run", fake_run)
    saved = {"program": "def solve(web):\n    return {'answer': 'Alpha'}\n", "urls": ["http://127.0.0.1:9/warm"]}
    Pilot(complete=_refuse_model)._replay(
        "Open http://127.0.0.1:9/warm", saved, False, time.monotonic() + 5, False)
    assert marks["program"] >= marks["open"]


def test_replay_does_not_wait_past_the_deadline_for_a_page_still_opening(monkeypatch):
    release = threading.Event()
    state = {"opened": False}

    def slow_get(self, url, render=False, wait_for=""):
        release.wait()
        state["opened"] = True

    def fake_run(*_args, **_kwargs):
        state["opened_before_program"] = state["opened"]
        out = progrun.Run()
        out.error = "held"
        return out

    monkeypatch.setattr(Web, "get", slow_get)
    monkeypatch.setattr(progrun, "run", fake_run)
    saved = {
        "program": "def solve(web):\n    return {'answer': 'Alpha'}\n",
        "urls": [f"http://127.0.0.1:9/slow-{i}" for i in range(6)],
    }
    box = {}
    finished = threading.Event()

    def go():
        started = time.monotonic()
        try:
            Pilot(complete=_refuse_model)._replay("Open the slow pages", saved, False, started + 0.3, False)
        except Exception as exc:  # noqa: BLE001 - the assertion below reports it
            box["error"] = exc
        finally:
            box["elapsed"] = time.monotonic() - started
            finished.set()

    worker = threading.Thread(target=go, daemon=True)
    worker.start()
    finished_in_time = finished.wait(2.0)
    release.set()
    worker.join(timeout=2.0)
    assert finished_in_time
    assert box.get("error") is None
    assert state["opened_before_program"] is False
    assert box["elapsed"] < 1.0


def test_replay_does_not_spend_the_whole_deadline_waiting_for_pages(monkeypatch):
    release = threading.Event()

    def slow_get(self, url, render=False, wait_for=""):
        release.wait(30)

    def fake_run(*_args, **_kwargs):
        out = progrun.Run()
        out.error = "held"
        return out

    monkeypatch.setattr(Web, "get", slow_get)
    monkeypatch.setattr(progrun, "run", fake_run)
    saved = {
        "program": "def solve(web):\n    return {'answer': 'Alpha'}\n",
        "urls": [f"http://127.0.0.1:9/hung-{i}" for i in range(6)],
    }
    started = time.monotonic()
    try:
        Pilot(complete=_refuse_model)._replay("Open the hung pages", saved, False, started + 30, False)
    finally:
        release.set()
    assert time.monotonic() - started < 7.0


def test_replay_keeps_the_program_inside_a_short_deadline_when_a_page_hangs(monkeypatch):
    release = threading.Event()
    captured = {}

    def slow_get(self, url, render=False, wait_for=""):
        release.wait(30)

    def fake_run(*_args, **kwargs):
        captured["at"] = time.monotonic()
        captured["timeout"] = kwargs["timeout_s"]
        out = progrun.Run()
        out.error = "held"
        return out

    monkeypatch.setattr(Web, "get", slow_get)
    monkeypatch.setattr(progrun, "run", fake_run)
    saved = {
        "program": "def solve(web):\n    return {'answer': 'Alpha'}\n",
        "urls": ["http://127.0.0.1:9/hung-a", "http://127.0.0.1:9/fast"],
    }
    started = time.monotonic()
    deadline = started + 4.0
    try:
        Pilot(complete=_refuse_model)._replay("Open the hung pages", saved, False, deadline, False)
    finally:
        release.set()
    assert captured["at"] < deadline
    assert deadline - captured["at"] >= 0.8
    assert captured["at"] + captured["timeout"] <= deadline + 0.05


def test_replay_keeps_the_program_inside_a_five_and_a_half_second_deadline_when_a_page_hangs(monkeypatch):
    release = threading.Event()
    captured = {}

    def slow_get(self, url, render=False, wait_for=""):
        release.wait(30)

    def fake_run(*_args, **kwargs):
        captured["at"] = time.monotonic()
        captured["timeout"] = kwargs["timeout_s"]
        out = progrun.Run()
        out.error = "held"
        return out

    monkeypatch.setattr(Web, "get", slow_get)
    monkeypatch.setattr(progrun, "run", fake_run)
    saved = {
        "program": "def solve(web):\n    return {'answer': 'Alpha'}\n",
        "urls": ["http://127.0.0.1:9/hung-a", "http://127.0.0.1:9/fast"],
    }
    started = time.monotonic()
    deadline = started + 5.5
    try:
        Pilot(complete=_refuse_model)._replay("Open the hung pages", saved, False, deadline, False)
    finally:
        release.set()
    assert captured["at"] < deadline
    assert deadline - captured["at"] >= 0.4
    assert captured["at"] + captured["timeout"] <= deadline + 0.05


def _remember(tmp_path, goal: str, answer: dict) -> Programs:
    programs = Programs(tmp_path)
    programs.save(programs.key(goal, False), {
        "goal": goal,
        "program": "def solve(web):\n    return {'answer': 'Alpha'}\n",
        "answer": answer,
        "urls": ["http://127.0.0.1:9/warm"],
        "saved_at": 1,
    })
    return programs


def _idle_get(self, url, render=False, wait_for=""):
    return None


def _replay_run(monkeypatch, fake_run):
    monkeypatch.setattr(Web, "get", _idle_get)
    monkeypatch.setattr(progrun, "run", fake_run)


def test_replay_error_records_replay_failed(monkeypatch, tmp_path):
    def fake_run(*_args, **_kwargs):
        out = progrun.Run()
        out.error = "NameError: missing at line 2"
        out.seconds = 0.01
        return out

    _replay_run(monkeypatch, fake_run)
    goal = "Open http://127.0.0.1:9/warm and return the answer shown"
    pilot = Pilot(programs=_remember(tmp_path, goal, {"answer": "Alpha"}), complete=_refuse_model)
    result = pilot.run(goal, max_time_s=5)
    assert result.metadata["replay_outcome"] == "replay_failed"
    assert result.metadata["plan_reuse"] == "stale"
    assert result.status == "abstained"
    assert result.result is None
    assert result.leaf_llm_calls == 0


def test_changed_replay_answer_records_answer_changed(monkeypatch, tmp_path):
    def fake_run(*_args, **_kwargs):
        out = progrun.Run()
        out.has_value = True
        out.value = {"answer": "Beta"}
        out.seconds = 0.01
        return out

    _replay_run(monkeypatch, fake_run)
    goal = "Open http://127.0.0.1:9/warm and return the answer shown"
    pilot = Pilot(programs=_remember(tmp_path, goal, {"answer": "Alpha"}), complete=_refuse_model)
    result = pilot.run(goal, max_time_s=5)
    assert result.metadata["replay_outcome"] == "answer_changed"
    assert result.metadata["plan_reuse"] == "stale"
    assert result.status == "abstained"
    assert result.result is None
    assert result.leaf_llm_calls == 0


def test_matching_replay_records_hit(monkeypatch, tmp_path):
    def fake_run(*_args, **_kwargs):
        out = progrun.Run()
        out.has_value = True
        out.value = {"answer": "Alpha"}
        out.seconds = 0.01
        return out

    _replay_run(monkeypatch, fake_run)
    goal = "Open http://127.0.0.1:9/warm and return the answer shown"
    pilot = Pilot(programs=_remember(tmp_path, goal, {"answer": "Alpha"}), complete=_refuse_model)
    result = pilot.run(goal, max_time_s=30)
    assert result.metadata["replay_outcome"] == "hit"
    assert result.metadata["plan_reuse"] == "hit"
    assert result.status == "completed"
    assert result.result == {"answer": "Alpha"}
    assert result.leaf_llm_calls == 0


def test_missing_program_records_no_program(monkeypatch, tmp_path):
    monkeypatch.setattr(Web, "get", _idle_get)
    result = Pilot(programs=Programs(tmp_path), complete=_refuse_model).run(
        "Open http://127.0.0.1:9/warm and return the answer shown", max_time_s=5)
    assert result.metadata["replay_outcome"] == "no_program"
    assert result.metadata["plan_reuse"] == "miss"
    assert result.status == "abstained"
    assert result.result is None
    assert result.leaf_llm_calls == 0


def test_changed_page_that_breaks_the_program_is_solved_afresh(pilot_server, tmp_path):
    first_reply = fenced(reader_program(pilot_server.url, "#answer"))
    first_complete, first_state = fake_complete(lambda _messages, _n: first_reply)
    goal = goal_for(pilot_server.url)
    first = pilot_for(tmp_path, first_complete).run(goal, max_time_s=40)
    assert first.status == "completed"

    set_answer(pilot_server.server, "Beta", 2)
    fresh_reply = fenced(reader_program(pilot_server.url, "#fresh-answer"))
    fresh_complete, fresh_state = fake_complete(lambda _messages, _n: fresh_reply)
    second = pilot_for(tmp_path, fresh_complete).run(goal, max_time_s=40)
    assert second.status == "completed"
    assert second.result == {"answer": "Beta"}
    assert second.result["answer"] != "Alpha"
    assert second.metadata["plan_reuse"] == "stale"
    assert fresh_state["calls"] == 2


def test_wrong_live_replay_does_not_block_solving_afresh(pilot_server, tmp_path):
    correct = fenced(reader_program(pilot_server.url, "#answer"))
    first_complete, _first_state = fake_complete(lambda _messages, _n: correct)
    goal = goal_for(pilot_server.url)
    first = pilot_for(tmp_path, first_complete).run(goal, max_time_s=40)
    assert first.status == "completed"
    assert first.result == {"answer": "Alpha"}

    set_answer(pilot_server.server, "Beta", 3)
    fresh = fenced(reader_program(pilot_server.url, "#fresh-answer"))
    fresh_complete, _fresh_state = fake_complete(lambda _messages, _n: fresh)
    second = pilot_for(tmp_path, fresh_complete).run(goal, max_time_s=40)
    assert second.status == "completed"
    assert second.result == {"answer": "Beta"}


def test_changed_answer_is_never_the_old_answer_and_is_solved_afresh(pilot_server, tmp_path):
    correct = fenced(reader_program(pilot_server.url, "#answer"))
    first_complete, _first_state = fake_complete(lambda _messages, _n: correct)
    goal = goal_for(pilot_server.url)
    first = pilot_for(tmp_path, first_complete).run(goal, max_time_s=40)
    assert first.status == "completed"
    assert first.result == {"answer": "Alpha"}

    set_answer(pilot_server.server, "Beta", 1)
    fresh_complete, fresh_state = fake_complete(lambda _messages, _n: correct)
    second = pilot_for(tmp_path, fresh_complete).run(goal, max_time_s=40)
    assert second.status == "completed"
    assert second.result == {"answer": "Beta"}
    assert second.result != first.result
    assert second.metadata["plan_reuse"] == "stale"
    assert fresh_state["calls"] >= 1


def test_a_date_is_copied_as_shown_unless_the_question_asks_for_iso():
    assert "copy the date as the page shows it" in SYSTEM
    assert "Use YYYY-MM-DD only when the question asks for an ISO date or that form." in SYSTEM
    assert "if it names none, as YYYY-MM-DD" not in SYSTEM


def test_the_solver_is_told_not_to_translate_names_on_the_page():
    assert ("Copy a name, title, heading, or label in the page's own spelling and script, "
            "unless the question asks for a translation or itself names the wording to use.") in SYSTEM
    assert "never translate" not in SYSTEM
    assert "if it names none, as YYYY-MM-DD" not in SYSTEM


def test_the_solver_returns_one_value_as_itself_and_copies_library_names():
    assert ("When the question asks for one value, return that value, not a one-item list. "
            "When it asks for a list, or for more than one value, return a list even if only one item matches. "
            "Copy a library, module, or package name as the page spells it, unless the question names another form.") in SYSTEM
    assert ("Copy a name, title, heading, or label in the page's own spelling and script, "
            "unless the question asks for a translation or itself names the wording to use.") in SYSTEM
    assert "if it names none, as YYYY-MM-DD" not in SYSTEM


# ---------------------------------------------------------------------- goal URLs


def test_goal_urls_follow_hosts_paths_punctuation_parentheses_and_file_names():
    assert goal_urls("Open example.com, then /alpha and /beta.") == [
        "https://example.com/alpha", "https://example.com/beta"]
    assert goal_urls("Open (example.com/alpha).") == ["https://example.com/alpha"]
    assert goal_urls("Open example.com/alpha!") == ["https://example.com/alpha"]
    assert goal_urls("Read data.csv and notes.txt, then open example.com.") == ["https://example.com"]
    assert goal_urls("On example.com find git-2.10.0.tar.xz and redis-7.0.0.tar.bz2.") == ["https://example.com"]
    assert goal_urls("Open example.com then (/alpha).") == ["https://example.com/alpha"]
    assert goal_urls("Open www.example.co.uk and www.example.co.uk/path") == ["https://www.example.co.uk/path"]
    assert goal_urls("https://example.com:8443/docs") == ["https://example.com:8443/docs"]
    assert goal_urls("localhost:8080/path") == ["https://localhost:8080/path"]
    assert goal_urls("Open example.com/alpha and https://example.com/alpha") == ["https://example.com/alpha"]
    assert goal_urls("https://example.com/search?q=tea") == ["https://example.com/search?q=tea"]


def test_prompt_states_both_cell_separators_and_points_at_tables():
    page_line = next(line for line in SYSTEM.splitlines() if line.startswith("Page:"))
    text_desc = page_line.split(".text", 1)[1].split(".lines", 1)[0]
    assert 'fetched HTML joins table cells with " | "' in text_desc
    assert "a browser page joins them with a tab" in text_desc
    assert ".tables" in text_desc and "columns" in text_desc
    assert "visible text, one block per line" in text_desc
    assert page_line.startswith("Page: .url .status .title .text")
    assert page_line.endswith(".lines .html .links [(text, absolute_url)]")
    assert "if it names none, as YYYY-MM-DD" not in SYSTEM
    assert ("Give a date in the form the question asks for. If it names none, copy the date as the page shows it. "
            "Use YYYY-MM-DD only when the question asks for an ISO date or that form.") in SYSTEM


def test_fetched_cells_stay_pipe_joined_and_browser_text_keeps_its_tab():
    root = html.document_fromstring(
        b"<html><body><table><tr><td>left</td><td>right</td></tr></table></body></html>",
        parser=html.HTMLParser(encoding="utf-8"),
    )
    text = _text_of(next(iter(root.iter("body")), root))
    assert "left | right" in text
    shown = Page(
        "https://example.test/asked", "https://example.test/final", 200, "text/html",
        "<html><body><table><tr><td>left</td><td>right</td></tr></table></body></html>",
        visible_text="left\tright",
    )
    assert "\t" in shown.text
    assert shown.text == "left\tright"


def test_first_look_does_not_pad_each_hung_page(monkeypatch):
    release = threading.Event()

    def hang(self, url, render=False, wait_for=""):
        release.wait(5)

    monkeypatch.setattr(Web, "get", hang)
    goal = " ".join(f"https://example.test/p{i}" for i in range(8))
    started = time.monotonic()
    try:
        Pilot(complete=lambda *_a, **_k: "")._first_look(goal, False, started + 0.15, {})
    finally:
        release.set()
    assert time.monotonic() - started < 0.55


def test_a_cold_program_is_not_given_time_past_the_deadline(monkeypatch):
    captured = {}

    def fake_run(*_args, **kwargs):
        captured["timeout"] = kwargs["timeout_s"]
        out = progrun.Run()
        out.error = "held"
        return out

    monkeypatch.setattr(progrun, "run", fake_run)
    monkeypatch.setattr(Pilot, "_ask", lambda self, messages, deadline, meter: "```python\ndef solve(web):\n    return 1\n```")
    deadline = time.monotonic() + 0.3
    Pilot(complete=lambda *_a, **_k: "")._solve(Solver("A"), "Count the rows", "opening", False, deadline, {}, Meter())
    assert captured["timeout"] < 0.5


def test_a_finished_fetch_is_still_readable_when_the_deadline_has_passed():
    page = Page("https://example.test/a", "https://example.test/a", 200, "text/html", "<p>Alpha</p>")
    done = Future()
    done.set_result(page)
    web = Web("open https://example.test/a", deadline=time.monotonic() - 1, cache={"https://example.test/a": done})
    assert "Alpha" in web.get("https://example.test/a").text


def test_a_page_lists_its_controls_only_when_the_question_needs_steps():
    page = Page("https://x.test/", "https://x.test/", 200, "text/html", """
        <label for=q>Find a title</label><input id=q><input type=hidden name=token>
        <select name=size aria-label=Size><option>Small<option>Large</select><button>Load more</button><p>words</p>""")
    shown = digest(page, "Search for owls, pick size Large and press Load more.", 5000)
    assert "text #q 'Find a title'" in shown or "input #q 'Find a title'" in shown
    assert "options=['Small', 'Large']" in shown and "'Load more'" in shown and "token" not in shown
    assert "controls" not in digest(page, "Return the words shown.", 5000)


def test_digest_of_a_huge_page_stays_inside_a_small_room():
    """A megabyte of page text must be cut to the room. A short page is still shown whole."""
    room = 400
    body = (("alpha " + ("filler " * 40) + "\n") * 8_000)
    assert len(body) >= 2_000_000
    huge = Page("https://x.test/big", "https://x.test/big", 200, "text/plain", body)
    shown = digest(huge, "How many times is alpha listed?", room)
    assert len(shown) <= room
    assert "alpha" in shown

    short = Page("https://x.test/small", "https://x.test/small", 200, "text/plain", "keep-this-short-page")
    whole = digest(short, "Where is keep-this-short-page?", room)
    assert "keep-this-short-page" in whole


def test_a_checked_checkbox_reads_differently_from_an_unchecked_one():
    page = Page("https://x.test/", "https://x.test/", 200, "text/html", """
        <label for=on>Notify</label><input id=on type=checkbox checked>
        <label for=off>Subscribe</label><input id=off type=checkbox>""")
    shown = controls(page)
    assert "checkbox #on 'Notify' checked" in shown
    assert "checkbox #off 'Subscribe' unchecked" in shown
    seen = digest(page, "Which checkbox is already checked?", 5000)
    assert "checkbox #on 'Notify' checked" in seen
    assert "checkbox #off 'Subscribe' unchecked" in seen


def test_a_disabled_button_is_marked_apart_from_an_enabled_one():
    page = Page("https://x.test/", "https://x.test/", 200, "text/html", """
        <button id=go>Save</button>
        <button id=stop disabled>Save</button>
        <button id=hold aria-disabled=true>Hold</button>
        <fieldset disabled><button id=boxed>Send</button></fieldset>""")
    listed = controls(page)
    shown = digest(page, "Click the Save button.", 5000)
    for text in (listed, shown):
        enabled = next(line for line in text.splitlines() if "#go" in line)
        stopped = next(line for line in text.splitlines() if "#stop" in line)
        held = next(line for line in text.splitlines() if "#hold" in line)
        boxed = next(line for line in text.splitlines() if "#boxed" in line)
        assert enabled.endswith("'Save'") and "disabled" not in enabled
        assert stopped.endswith("disabled") and held.endswith("disabled") and boxed.endswith("disabled")
        assert enabled != stopped


def test_a_file_input_is_marked_file_and_its_value_path_is_not_offered():
    page = Page("https://x.test/", "https://x.test/", 200, "text/html", r"""
        <label for=photo>Photo</label>
        <input id=photo type=file name=photo value="/home/a/photo.png">
        <input id=cv type=file value="C:\Users\a\resume.pdf">
        <input type=file value="C:\fakepath\notes.txt">
        <input id=q type=text value="owls">
        <button>Search</button>""")
    shown = controls(page)
    assert "file #photo 'Photo'" in shown
    assert "file #cv ''" in shown
    assert "file  ''" in shown
    assert "text #q 'owls'" in shown
    for leaked in ("photo.png", "/home/a", "resume.pdf", "Users", "notes.txt", "fakepath"):
        assert leaked not in shown


def test_meter_and_progress_expose_a_value_when_the_label_and_value_are_unseen():
    page = Page("https://x.test/", "https://x.test/", 200, "text/html", """
        <html><body>
          <meter id="tank" aria-label="Tank pressure" min="0" max="100" value="37.5"></meter>
          <progress id="upload" aria-label="Upload progress" max="100" value="64.25"></progress>
          <div id="load" role="progressbar" aria-label="Load progress" aria-valuenow="12.5"
               aria-valuemin="0" aria-valuemax="100"></div>
          <div id="charge" role="meter" aria-label="Charge level" aria-valuetext="8.75" aria-valuenow="8.75"></div>
          <meter id="steady" aria-label="Steady pressure" min="0" max="100" value="41">steady</meter>
        </body></html>""")
    shown = f"{page.text}\n{controls(page)}"
    assert "37.5" not in page.text and "37.5" in shown
    assert "64.25" not in page.text and "64.25" in shown
    assert "12.5" not in page.text and "12.5" in shown
    assert "8.75" not in page.text and "8.75" in shown
    assert "41" not in page.text and "value='41'" in controls(page)

    labelled = Page("https://x.test/", "https://x.test/", 200, "text/html", """
        <html><body>
          <label>Tank pressure <meter id="tank" min="0" max="100" value="37.5"></meter></label>
        </body></html>""")
    labelled_shown = f"{labelled.text}\n{controls(labelled)}"
    assert "Tank pressure" in labelled.text
    assert "37.5" not in labelled_shown

    valued = Page("https://x.test/", "https://x.test/", 200, "text/html", """
        <html><body>
          <meter id="tank" aria-label="Tank pressure" min="0" max="100" value="37.5">37.5</meter>
        </body></html>""")
    assert "37.5" in valued.text
    assert "value=" not in controls(valued)


def test_explicit_http_pages_on_delegated_file_suffixes_stay_and_bare_filenames_do_not():
    # md, py, bz and zip are delegated public suffixes and also file endings.
    assert goal_urls("Read README.md, then open https://example.md/page.") == ["https://example.md/page"]
    assert goal_urls("Open https://example.py/page") == ["https://example.py/page"]
    assert goal_urls("Open https://example.bz/guide") == ["https://example.bz/guide"]
    assert goal_urls("Open https://example.zip/file") == ["https://example.zip/file"]
    assert goal_urls("Open https://example.com/readme.md") == ["https://example.com/readme.md"]
    assert goal_urls("Open example.md and archive.zip.") == []
    assert goal_urls("Open https://example.txt/notes") == []


def test_dict_answers_that_differ_only_by_key_order_are_not_different():
    """Key order is not a change in what the answer says. A real value change still is."""
    left = {"b": 1, "a": {"y": 2, "x": 1}, "rows": [{"n": 1, "m": 2}]}
    right = {"rows": [{"m": 2, "n": 1}], "a": {"x": 1, "y": 2}, "b": 1}
    assert differing(left, right) == []
    assert differing(left, {"a": {"x": 1, "y": 9}, "rows": left["rows"], "b": 1}) == ["a"]
    assert differing({"items": [1, 2], "b": 0}, {"b": 0, "items": [2, 1]}) == ["items"]
    assert differing({"b": 1, "a": 2}, {"a": 2}) == ["b"]
    assert set(differing({"b": 1, "a": 2, "c": 3}, {"c": 9, "a": 2, "b": 8})) == {"b", "c"}


def test_a_hidden_token_and_a_password_value_are_not_offered_to_type():
    token = "hiddentoken-9f3c1a"
    password = "passwordvalue-7k2m"
    page = Page("https://x.test/", "https://x.test/", 200, "text/html", f"""
        <label for=q>Find a title</label><input id=q name=q>
        <input type=hidden name=csrf value="{token}">
        <label for=pw>Password</label><input id=pw type=password name=password value="{password}">
        <input type=password name=secret value="{password}">
        <button>Search</button><p>words</p>""")
    goal = "Search for owls and type the query."
    for text in (digest(page, goal, 5000), controls(page)):
        assert token not in text
        assert password not in text
    assert "Find a title" in digest(page, goal, 5000)


def test_program_key_changes_with_version_and_commit_flag(monkeypatch):
    from atlas.compass import pilot

    goal = "count the crates named serde"
    unapproved = Programs.key(goal, False)
    approved = Programs.key(goal, True)
    assert unapproved != approved

    monkeypatch.setattr(pilot, "VERSION", pilot.VERSION + 1)
    assert Programs.key(goal, False) != unapproved
    assert Programs.key(goal, True) != approved
    assert Programs.key(goal, False) != Programs.key(goal, True)


def test_for_sites_returns_newest_saved_at_first_skips_the_key_and_ignores_other_sites(tmp_path):
    """Filenames run opposite to saved_at, so an unsorted directory listing cannot pass."""
    programs = Programs(tmp_path)
    programs.save("aaa-oldest", {"goal": "oldest", "sites": ["example.com"], "saved_at": 100})
    programs.save("mmm-newest", {"goal": "newest", "sites": ["example.com"], "saved_at": 300})
    programs.save("zzz-middle", {"goal": "middle", "sites": ["example.com"], "saved_at": 200})
    programs.save("skip-me", {"goal": "skipped", "sites": ["example.com"], "saved_at": 999})
    programs.save("other-site", {"goal": "other", "sites": ["other.test"], "saved_at": 500})
    programs.save("shared", {"goal": "shared", "sites": ["example.com", "other.test"], "saved_at": 250})
    programs.save("no-sites", {"goal": "none", "saved_at": 400})

    found = programs.for_sites({"example.com"}, "skip-me", most=10)
    assert [record["goal"] for record in found] == ["newest", "shared", "middle", "oldest"]


def test_controls_and_digest_list_three_select_option_labels():
    page = Page("https://x.test/", "https://x.test/", 200, "text/html", """
        <select id=shade name=shade aria-label=Shade>
          <option>Amber</option><option>Cobalt</option><option>Umber</option>
        </select>""")
    listed = controls(page)
    assert "options=['Amber', 'Cobalt', 'Umber']" in listed
    shown = digest(page, "Choose a shade from the drop down.", 5000)
    assert "options=['Amber', 'Cobalt', 'Umber']" in shown


def test_key_is_stable_for_accented_characters_and_an_emoji_and_changes_when_one_character_changes():
    goal = "Find the café résumé for a naïve reader 🎯"
    first = Programs.key(goal, False)
    assert Programs.key(goal, False) == first
    accent_changed = goal.replace("ï", "í", 1)
    emoji_changed = goal.replace("🎯", "🎲", 1)
    assert accent_changed != goal and emoji_changed != goal
    assert Programs.key(accent_changed, False) != first
    assert Programs.key(emoji_changed, False) != first


def test_an_empty_input_placeholder_is_not_its_value():
    page = Page("https://x.test/", "https://x.test/", 200, "text/html",
                '<html><body><input id=secret placeholder="SecretHint" value=""></body></html>')
    assert "SecretHint" not in page.text
    shown = controls(page)
    assert "value='SecretHint'" not in shown and 'value="SecretHint"' not in shown
    # The placeholder can still name the field. That quoted text is the label, not the empty value.
    assert "input #secret 'SecretHint'" in shown


def test_an_input_with_a_for_label_shows_that_label_in_controls():
    page = Page("https://x.test/", "https://x.test/", 200, "text/html",
                "<label for=q>Search titles</label><input id=q>")
    shown = controls(page)
    assert "#q" in shown
    assert "Search titles" in shown
