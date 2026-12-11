"""Site skills replay a saved program on a new question only when the page checks still pass."""
import ast
import http.server
import json
import re
import threading

from atlas.compass.pilot import Pilot, Programs
from atlas.compass.skills import (
    align_slots, answer_echoes_inputs, answer_is_empty, answer_strings_grounded, extract_slots,
    has_page_check, intent_tokens, normalize_answer_dates, parse_skill_choice, substitute,
    substitution_applied, value_in_question,
)


def cost_program(url: str, item: str) -> str:
    return f'''def solve(web):
    page = web.get({url!r})
    assert {item!r} in page.text, "missing item"
    row = [line for line in page.lines if {item!r} in line]
    assert row and "costs" in row[0], "missing cost"
    return {{"answer": row[0].split("costs", 1)[1].strip()}}
'''


def cost_goal(url: str, item: str) -> str:
    return f'On {url} return the cost of "{item}" as JSON with exactly the key answer.'


PROGRAM = cost_program("http://x.test/a", "Alpha")
GOAL = cost_goal("http://x.test/a", "Alpha")


def fenced(code: str) -> str:
    return f"```python\n{code}\n```"


def fake_complete(choose):
    state = {"calls": 0, "lock": threading.Lock()}

    def complete(model, system, messages, **kwargs):
        with state["lock"]:
            state["calls"] += 1
            text = choose(messages, state["calls"])
        return {"text": text, "attempts": 1, "usd": 0.0}

    return complete, state


def pilot_for(tmp_path, complete, *, solvers=2, turns=8):
    return Pilot(programs=Programs(tmp_path), complete=complete, solvers=solvers, turns=turns)


def test_slots_are_question_inputs_and_not_the_answer_key():
    assert extract_slots(GOAL, PROGRAM) == ["http://x.test/a", "Alpha"]


def test_skeleton_fills_a_sibling_and_refuses_a_rewording():
    slots = extract_slots(GOAL, PROGRAM)
    sibling = cost_goal("http://x.test/a", "Beta")
    binding = align_slots(GOAL, slots, sibling)
    assert binding == {"http://x.test/a": "http://x.test/a", "Alpha": "Beta"}
    rebound = substitute(PROGRAM, binding)
    assert rebound is not None
    assert "Beta" in rebound and "Alpha" not in rebound
    tree = ast.parse(rebound)
    keys = [key.value for node in ast.walk(tree) if isinstance(node, ast.Dict) for key in node.keys]
    assert keys == ["answer"]
    assert align_slots(GOAL, slots, f'On http://x.test/a what is the cost of "Alpha"?') is None


def test_a_parameter_cannot_become_code():
    nasty = "'); import os; os.system('echo owned')"
    rebound = substitute(PROGRAM, {"http://x.test/a": "http://x.test/a", "Alpha": nasty})
    assert rebound is not None
    tree = ast.parse(rebound)
    assert not any(isinstance(node, (ast.Import, ast.ImportFrom)) for node in ast.walk(tree))
    constants = [node.value for node in ast.walk(tree) if isinstance(node, ast.Constant)]
    assert nasty in constants


def test_reworded_intent_matches_and_a_different_field_does_not():
    slots = ["http://x.test/a", "Alpha"]
    same = intent_tokens(GOAL, slots)
    reworded = f'On http://x.test/a what is the cost of "Alpha"? Return JSON with exactly the key answer.'
    assert intent_tokens(reworded, slots) == same
    titled = f'On http://x.test/a what is the title of "Alpha"? Return JSON with exactly the key answer.'
    assert intent_tokens(titled, slots) != same


def test_a_constant_or_status_assert_is_not_a_page_check():
    assert not has_page_check('def solve(web):\n    assert True\n    return {"answer": 1}\n')
    assert not has_page_check('def solve(web):\n    assert 1\n    return {"answer": 1}\n')
    assert not has_page_check('def solve(web):\n    page = web.get("http://x.test")\n    assert page.status == 200\n    return {"answer": 1}\n')
    assert has_page_check(PROGRAM)


def test_a_field_word_is_not_an_input_and_a_leftover_literal_rejects_the_binding():
    program = '''def solve(web):
    page = web.get("http://x.test/a")
    assert "cost" in page.text
    assert "Alpha" in page.text
    found = re.search(r"Alpha costs (\\d+)", page.text)
    return {"answer": found.group(1)}
'''
    goal = 'On http://x.test/a return the cost of "Alpha" as JSON with exactly the key answer.'
    assert extract_slots(goal, program) == ["http://x.test/a", "Alpha"]
    binding = {"http://x.test/a": "http://x.test/a", "Alpha": "Beta"}
    rebound = substitute(program, binding)
    assert rebound is not None and not substitution_applied(rebound, binding)


def test_wording_keeps_short_and_task_changing_words_and_urls_are_not_prefixes():
    assert intent_tokens('when was "Alpha" built?', ["Alpha"]) != intent_tokens('where was "Alpha" built?', ["Alpha"])
    assert intent_tokens('what is the age of "Alpha"?', ["Alpha"]) != intent_tokens('what is the url of "Alpha"?', ["Alpha"])
    assert intent_tokens('what is "Alpha"?', ["Alpha"]) == ()
    assert value_in_question("http://x.test/a", "see http://x.test/a today")
    assert not value_in_question("http://x.test/a", "see http://x.test/a/b today")
    assert not value_in_question("http://x.test/a", "see http://x.test/a?page=2 today")


def test_a_named_date_format_is_left_alone_and_a_second_spelling_blocks_a_rewrite():
    page = "Published 19 March 2024"
    assert normalize_answer_dates({"answer": "March 19, 2024"}, "return the date as Month DD, YYYY", page) == {
        "answer": "March 19, 2024"}
    both = "Mar. 19, 2024 and 19 March 2024"
    assert normalize_answer_dates({"answer": "2024-03-19"}, "return the published date", both) == {
        "answer": "2024-03-19"}
    assert normalize_answer_dates({"answer": "19 March 2024"}, "return the published date", "2024-03-19") == {
        "answer": "2024-03-19"}
    assert normalize_answer_dates({"answer": "19 March 2024"}, "return the date in ISO", page) == {
        "answer": "2024-03-19"}
    assert answer_is_empty({"answer": ""}) and answer_is_empty({"answer": None})
    assert not answer_is_empty({"answer": 0}) and not answer_is_empty({"answer": "5"})


def test_matcher_reply_is_used_only_when_it_says_it_is_sure():
    assert parse_skill_choice('{"confident": false}') is None
    assert parse_skill_choice("I think skill 1") is None
    assert parse_skill_choice('{"confident": true, "skill": "abc", "params": {"Alpha": "Beta"}}') == {
        "skill": "abc", "params": {"Alpha": "Beta"}}
    assert parse_skill_choice('{"confident": true, "skill": "abc", "params": {}}') is None


def test_dates_copy_the_page_unless_the_question_asks_for_iso_or_the_page_shows_two_forms():
    page = "Published 19 March 2024"
    assert normalize_answer_dates({"answer": "2024-03-19"}, "return the published date", page) == {
        "answer": "19 March 2024"}
    asked = "return the published date as YYYY-MM-DD"
    assert normalize_answer_dates({"answer": "19 March 2024"}, asked, page) == {"answer": "2024-03-19"}
    assert normalize_answer_dates({"answer": "2024-03-19"}, asked, page) == {"answer": "2024-03-19"}
    both = "19 March 2024 (March 19, 2024)"
    assert normalize_answer_dates({"answer": "2024-03-19"}, "return the published date", both) == {
        "answer": "2024-03-19"}
    assert normalize_answer_dates({"answer": "2024-03-19"}, "return the published date", "no date here") == {
        "answer": "2024-03-19"}
    assert normalize_answer_dates({"answer": "Alpha"}, "return the name", page) == {"answer": "Alpha"}
    later = "19 March 2024\n2 April 2024"
    assert normalize_answer_dates({"answer": "2024-03-19"}, "return the published date", later) == {
        "answer": "19 March 2024"}


def test_an_approved_skill_is_not_offered_for_an_unapproved_question(tmp_path):
    programs = Programs(tmp_path)
    programs.save("approved", {
        "program": "def solve(web):\n    return {'answer': 1}\n", "slots": ["Alpha"], "goal": "approved",
        "sites": ["example.test"], "commit_approved": True, "saved_at": 2,
    })
    programs.save("plain", {
        "program": "def solve(web):\n    return {'answer': 2}\n", "slots": ["Beta"], "goal": "plain",
        "sites": ["example.test"], "commit_approved": False, "saved_at": 1,
    })
    plain = programs.skill_candidates({"example.test"}, "other", commit_approved=False)
    approved = programs.skill_candidates({"example.test"}, "other", commit_approved=True)
    assert [item[0] for item in plain] == ["plain"]
    assert [item[0] for item in approved] == ["approved"]


def test_an_answer_string_must_be_on_the_page_and_not_just_the_input():
    goal = cost_goal("http://x.test/a", "Beta")
    assert answer_strings_grounded({"answer": "9"}, "Alpha costs 9", goal)
    assert not answer_strings_grounded({"answer": "Beta"}, "Alpha costs 9", goal)
    assert answer_strings_grounded({"answer": "Beta"}, "Beta costs 9", goal)
    assert answer_echoes_inputs({"answer": "Beta"}, ["Beta", "http://x.test/a"])
    assert not answer_echoes_inputs({"answer": "9"}, ["Beta", "http://x.test/a"])
    assert not answer_strings_grounded({"answer": "Omega"}, "Alpha costs 9", goal)


# ---------------------------------------------------------------------- live replay


class ShopHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path != "/items":
            self.send_error(404)
            return
        body = ("<html><body><p>Alpha costs 5</p><p>Beta costs 9</p>"
                "<p id=title>Alpha is a river</p><p>Published 19 March 2024</p></body></html>").encode()
        self.send_response(200)
        self.send_header("content-type", "text/html; charset=utf-8")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def shop_server():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), ShopHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, f"http://127.0.0.1:{server.server_port}/items"


def test_exact_repeat_still_costs_no_model_call_and_a_sibling_replays(tmp_path):
    server, thread, url = shop_server()
    try:
        program = cost_program(url, "Alpha")
        complete, state = fake_complete(lambda _messages, _n: fenced(program))
        pilot = pilot_for(tmp_path, complete)
        first = pilot.run(cost_goal(url, "Alpha"), max_time_s=40)
        assert first.status == "completed" and first.result == {"answer": "5"}
        assert state["calls"] == 2

        again = pilot.run(cost_goal(url, "Alpha"), max_time_s=40)
        assert again.metadata["plan_reuse"] == "hit"
        assert again.result == {"answer": "5"}
        assert state["calls"] == 2

        sibling = pilot.run(cost_goal(url, "Beta"), max_time_s=40)
        assert sibling.status == "completed"
        assert sibling.result == {"answer": "9"}
        assert sibling.metadata["plan_reuse"] == "skill"
        assert sibling.metadata["skill"]["match"] == "skeleton"
        assert sibling.leaf_llm_calls == 0
        assert state["calls"] == 2

        repeated = pilot.run(cost_goal(url, "Beta"), max_time_s=40)
        assert repeated.metadata["plan_reuse"] == "hit"
        assert repeated.result == {"answer": "9"}
        assert state["calls"] == 2
    finally:
        server.shutdown()
        thread.join()


def test_a_reworded_question_replays_when_the_matcher_is_sure_and_not_when_the_field_changes(tmp_path):
    server, thread, url = shop_server()
    try:
        program = cost_program(url, "Alpha")

        def choose(messages, number):
            text = messages[-1]["content"]
            if "Saved skills:" in text:
                skill = re.search(r"skill: (\w+)", text).group(1)
                return json.dumps({"confident": True, "skill": skill, "params": {url: url, "Alpha": "Alpha"}})
            if number > 2:
                return fenced(
                    f'''def solve(web):
    page = web.get({url!r})
    row = [line for line in page.lines if "Alpha is" in line]
    assert row, "missing title"
    return {{"answer": row[0].split()[-1]}}
''')
            return fenced(program)

        complete, state = fake_complete(choose)
        pilot = pilot_for(tmp_path, complete)
        assert pilot.run(cost_goal(url, "Alpha"), max_time_s=40).result == {"answer": "5"}
        calls = state["calls"]

        reworded = f'On {url} what is the cost of "Alpha"? Return JSON with exactly the key answer.'
        second = pilot.run(reworded, max_time_s=40)
        assert second.status == "completed"
        assert second.result == {"answer": "5"}
        assert second.metadata["plan_reuse"] == "skill"
        assert second.metadata["skill"]["match"] == "model"
        assert state["calls"] == calls + 1

        titled = f'On {url} what is the title of "Alpha"? Return JSON with exactly the key answer.'
        third = pilot.run(titled, max_time_s=40)
        assert third.metadata["skill_fallback"] == "binding_rejected"
        assert third.metadata["plan_reuse"] == "miss"
        assert third.result == {"answer": "river"}
        assert third.result != {"answer": "5"}
    finally:
        server.shutdown()
        thread.join()


def test_an_unsure_matcher_and_a_failed_page_check_do_not_answer(tmp_path):
    server, thread, url = shop_server()
    try:
        program = cost_program(url, "Alpha")

        def choose(messages, _number):
            text = messages[-1]["content"]
            if "Saved skills:" in text:
                return '{"confident": false}'
            if "Gamma" in text:
                return "CANNOT_ANSWER: Gamma is not on the page"
            return fenced(program)

        complete, state = fake_complete(choose)
        pilot = Pilot(programs=Programs(tmp_path), complete=complete, solvers=2, turns=2)
        assert pilot.run(cost_goal(url, "Alpha"), max_time_s=40).result == {"answer": "5"}
        calls = state["calls"]
        unsure = pilot.run(f'On {url} what is the cost of "Alpha"? Return JSON with exactly the key answer.',
                           max_time_s=40)
        assert unsure.metadata["skill_fallback"] == "matcher_not_confident"
        assert unsure.metadata["plan_reuse"] == "miss"
        assert unsure.result == {"answer": "5"}
        assert state["calls"] > calls

        missing = pilot.run(cost_goal(url, "Gamma"), max_time_s=40)
        assert missing.result is None
        assert missing.metadata.get("plan_reuse") != "skill"
        assert missing.metadata.get("skill_fallback") == "replay_failed"
    finally:
        server.shutdown()
        thread.join()


def test_a_program_that_only_echoes_the_input_is_not_replayed(tmp_path):
    server, thread, url = shop_server()
    try:
        program = f'''def solve(web):
    page = web.get({url!r})
    assert "Alpha" in page.text
    return {{"answer": "Alpha"}}
'''
        complete, _state = fake_complete(lambda _messages, _n: fenced(program))
        pilot = pilot_for(tmp_path, complete, turns=2)
        first = pilot.run(cost_goal(url, "Alpha"), max_time_s=40)
        assert first.status == "completed" and first.result == {"answer": "Alpha"}
        sibling = pilot.run(cost_goal(url, "Beta"), max_time_s=40)
        assert sibling.metadata["skill_fallback"] == "echoed_input"
        assert sibling.metadata["plan_reuse"] == "miss"
    finally:
        server.shutdown()
        thread.join()


def test_an_iso_date_is_rewritten_to_the_page_spelling_and_the_replay_stays_a_hit(tmp_path):
    server, thread, url = shop_server()
    try:
        program = f'''def solve(web):
    page = web.get({url!r})
    assert "19 March 2024" in page.text
    months = {{"March": 3}}
    line = [row for row in page.lines if "March" in row][0]
    day, month, year = line.replace("Published", "").split()
    return {{"answer": f"{{int(year):04d}}-{{months[month]:02d}}-{{int(day):02d}}"}}
'''
        complete, state = fake_complete(lambda _messages, _n: fenced(program))
        pilot = pilot_for(tmp_path, complete)
        goal = f"On {url} return the published date as JSON with exactly the key answer."
        first = pilot.run(goal, max_time_s=40)
        assert first.status == "completed"
        assert first.result == {"answer": "19 March 2024"}
        assert first.metadata["date_form"] == "rewritten"
        calls = state["calls"]
        second = pilot.run(goal, max_time_s=40)
        assert second.metadata["plan_reuse"] == "hit"
        assert second.result == {"answer": "19 March 2024"}
        assert state["calls"] == calls
    finally:
        server.shutdown()
        thread.join()
