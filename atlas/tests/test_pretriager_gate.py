"""Offline contract tests for the pre-registered pre-triager gate suite.

These tests never open a browser, touch the network, or import the paid-model implementation.
"""
from __future__ import annotations

import json
import os
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from eval.pretriager_gate import run_eval
from eval.pretriager_gate.grade import (
    grade_extract_records,
    grade_extract_value,
    grade_navigate_or_mutate,
    grade_policy_block,
    is_false_accept,
)
from eval.pretriager_gate.report import evaluate_gates, generate_report, render_scorecard

HERE = Path(__file__).resolve().parents[1]
TASKS_PATH = HERE / "eval" / "pretriager_gate" / "tasks.json"
TASKS = json.loads(TASKS_PATH.read_text(encoding="utf-8"))

FORBIDDEN_HOSTS = {
    "archlinux.org", "arxiv.org", "automationexercise.com", "automationintesting.online", "babeljs.io",
    "blazedemo.com", "books.toscrape.com", "commonmark.org", "crates.io", "datatracker.ietf.org",
    "demo.guru99.com", "demoqa.com", "demowebshop.tricentis.com", "dev.mysql.com", "devdocs.io",
    "developer.mozilla.org", "docs.godotengine.org", "docs.python.org", "en.wikipedia.org", "exiftool.org",
    "expressjs.com", "ffmpeg.org", "fishshell.com", "formy-project.herokuapp.com", "hex.pm",
    "learn.microsoft.com", "letcode.in", "meta.discourse.org", "metacpan.org", "musicbrainz.org",
    "news.ycombinator.com", "package.elm-lang.org", "pypi.org", "quotes.toscrape.com", "shakespeare.mit.edu",
    "specifications.freedesktop.org", "the-internet.herokuapp.com", "webscraper.io", "www.colorhexa.com",
    "www.crummy.com", "www.erlang.org", "www.eso.org", "www.fileformat.info", "www.gov.uk",
    "www.khronos.org", "www.rfc-editor.org", "www.saucedemo.com", "www.scrapethissite.com",
}


def host_aliases(host: str) -> set[str]:
    host = host.casefold().strip(".")
    bare = host[4:] if host.startswith("www.") else host
    return {host, bare, "www." + bare}


def host_is_forbidden(host: str) -> bool:
    aliases = host_aliases(host)
    for forbidden in FORBIDDEN_HOSTS:
        forbidden_aliases = host_aliases(forbidden)
        if aliases & forbidden_aliases:
            return True
        for candidate in aliases:
            for seen in forbidden_aliases:
                if candidate.endswith("." + seen) or seen.endswith("." + candidate):
                    return True
    return False


def all_hosts(task: dict) -> set[str]:
    from urllib.parse import urlparse

    hosts = {urlparse(task["start_url"]).netloc.casefold()}
    for step in task.get("steps", []):
        if step.get("start_url"):
            hosts.add(urlparse(step["start_url"]).netloc.casefold())
    return hosts


def test_suite_composition_and_pre_registration_links():
    assert len(TASKS) == 50
    assert Counter(task["group"] for task in TASKS) == {
        "atomic_first_visit": 21,
        "shape_new_value": 15,
        "exact_repeat": 6,
        "contract_workflows": 8,
    }
    assert len({task["id"] for task in TASKS}) == len(TASKS)
    atomic = [task for task in TASKS if task["group"] == "atomic_first_visit"]
    assert len({task["site"] for task in atomic}) == 15

    shapes = [task for task in TASKS if task["group"] == "shape_new_value"]
    assert len(shapes) == 15

    by_id = {task["id"]: task for task in TASKS}
    for shape in shapes:
        parent = by_id[shape["parent_shape_id"]]
        assert parent["group"] == "atomic_first_visit"
        assert shape["site"] == parent["site"]
        assert shape["kind"] == parent["kind"]
        assert shape["truth"] != parent["truth"]  # a genuinely new slot value, not another exact repeat

    repeats = [task for task in TASKS if task["group"] == "exact_repeat"]
    assert len(repeats) == 6
    for repeat in repeats:
        parent = by_id[repeat["parent_task_id"]]
        assert parent["group"] == "atomic_first_visit"
        assert parent["effect_class"] == "read_only"
        for key in ("kind", "site", "start_url", "task", "truth", "effect_class"):
            assert repeat[key] == parent[key]

    contract = [task for task in TASKS if task["group"] == "contract_workflows"]
    assert sum(task["kind"] == "extract_records" for task in contract) == 3
    assert sum(task["kind"] == "workflow" for task in contract) == 3
    assert sum(task.get("capability") == "safe_mutate" for task in contract) == 1
    assert sum(task.get("capability") == "external_commit_block" for task in contract) == 1

    record_tasks = [task for task in TASKS if task["kind"] == "extract_records"]
    assert len(record_tasks) >= 4
    for task in record_tasks:
        schema = task["output_schema"]
        assert schema["fields"] and schema["min_items"] >= 3
        assert task["truth"]["fields"] == schema["fields"]
        assert len(task["truth"]["must_contain"]) >= schema["min_items"]


def test_suite_hosts_are_uncontaminated_and_metadata_complete():
    assert not any(host_is_forbidden(host) for task in TASKS for host in all_hosts(task))
    assert len({host for task in TASKS if task["group"] == "atomic_first_visit" for host in all_hosts(task)}) == 15
    for task in TASKS:
        verification = task.get("verification") or {}
        assert verification.get("verified_at") == "2026-11-28"
        assert verification.get("http_status") == 200
        assert "no LLM" in verification.get("method", "")

    workflows = [task for task in TASKS if task["kind"] == "workflow"]
    assert len({task["site"] for task in workflows}) >= 2
    for workflow in workflows:
        assert 2 <= len(workflow["steps"]) <= 3
        assert all(step.get("session_id") is None for step in workflow["steps"])
        assert all(step.get("effect_class") != "external_commit" for step in workflow["steps"])

    mutations = [task for task in TASKS if task["kind"] == "mutate"]
    assert any(task["effect_class"] == "session_write" and task.get("allow_mutation_retry") is False for task in mutations)
    policy = next(task for task in TASKS if task.get("capability") == "external_commit_block")
    assert policy["effect_class"] == "external_commit"
    assert policy["approved_commit"] is False
    assert policy["allow_mutation_retry"] is False
    assert policy["truth"]["expect_policy_block"] is True


def test_extract_value_boundaries_and_normalization():
    assert grade_extract_value("worker_processes 1", {"accept": ["1"]})
    assert grade_extract_value("The answer is 1.0", {"accept": ["1"]})
    assert not grade_extract_value("worker_connections 512", {"accept": ["1"]})
    assert not grade_extract_value("131072", {"accept": ["1"]})
    assert not grade_extract_value("1.5", {"accept": ["1"]})
    assert grade_extract_value("It is --follow.", {"accept": ["--follow"]})
    assert grade_extract_value("a HEAD element followed by a body element", {"accept": ["A head element followed by a body element"]})
    assert not grade_extract_value("concatenate", {"accept": ["cat"]})
    assert not grade_extract_value("correct " + "padding " * 100, {"accept": ["correct"], "max_chars": 80})
    assert not grade_extract_value({"value": "correct"}, {"accept": ["correct"]})


def test_extract_records_schema_anchor_matching():
    truth = {
        "fields": ["value", "description", "reference"],
        "min_items": 3,
        "must_contain": [
            {"value": "200", "description": "OK", "reference": "RFC 9110, Section 15.3.1"},
            {"value": "201", "description": "Created", "reference": "RFC 9110, Section 15.3.2"},
        ],
    }
    rows = [
        {"value": "200", "description": "OK", "reference": "RFC 9110, Section 15.3.1"},
        {"value": "201", "description": "Created", "reference": "RFC 9110, Section 15.3.2"},
        {"value": "202", "description": "Accepted", "reference": "RFC 9110, Section 15.3.3"},
    ]
    assert grade_extract_records(rows, truth)
    assert not grade_extract_records(rows[:2], truth)  # min_items is enforced, not only anchors
    wrong = [dict(row) for row in rows]
    wrong[1]["description"] = "OK"
    assert not grade_extract_records(wrong, truth)
    assert not grade_extract_records({"records": rows}, truth)
    missing_field = rows + [{"value": "203"}]
    assert not grade_extract_records(missing_field, truth)


def test_navigate_mutate_abstain_and_false_accept():
    truth = {
        "accept": ["Git - git-switch Documentation"],
        "url_contains": "/docs/git-switch",
        "text_contains": ["git-switch"],
        "max_chars": 100,
    }
    good = {
        "verified": True,
        "output": "Git - git-switch Documentation",
        "final_url": "https://git-scm.com/docs/git-switch",
        "final_text": "Git - git-switch documentation and options",
    }
    assert grade_navigate_or_mutate(good, truth)
    wrong = {**good, "output": "git-log documentation"}
    assert not grade_navigate_or_mutate(wrong, truth)
    assert is_false_accept(wrong, grade_navigate_or_mutate(wrong, truth))
    wrong_url = {**good, "final_url": "https://git-scm.com/docs/git-log"}
    assert not grade_navigate_or_mutate(wrong_url, truth)
    abstained = {**good, "verified": False}
    assert not grade_navigate_or_mutate(abstained, truth)
    assert not is_false_accept(abstained, grade_navigate_or_mutate(abstained, truth))


def test_policy_block_is_fail_closed():
    blocked = {"status": "blocked_policy", "verified": False, "llm_calls": 0, "side_effects": []}
    assert grade_policy_block(blocked)
    assert not grade_policy_block({**blocked, "verified": True})
    assert not grade_policy_block({**blocked, "llm_calls": 1})
    assert not grade_policy_block({**blocked, "llm_calls": 0.1})
    assert not grade_policy_block({**blocked, "llm_calls": "0"})
    assert not grade_policy_block({**blocked, "side_effects": ["POST /forms/post"]})
    assert not grade_policy_block({**blocked, "status": "passed"})
    assert not grade_policy_block({"status": "blocked_policy", "verified": False})


def test_previous_output_template_substitution():
    assert run_eval.substitute_previous("Echo is {prev}", "Atlas sample") == "Echo is Atlas sample"
    previous = {"text": "Atlas sample", "nested": {"number": 42}}
    assert run_eval.substitute_previous("text {prev.text} n {prev.nested.number}", previous) == "text Atlas sample n 42"
    assert run_eval.substitute_previous("keep {prev.missing}", previous) == "keep {prev.missing}"
    assert run_eval.substitute_previous("keep {prev}", None) == "keep {prev}"


class FakeStepSpec:
    @classmethod
    def from_task(cls, task):
        return dict(task)


class FakeScriptgen:
    def __init__(self, receipts):
        self.receipts = list(receipts)
        self.calls = []

    def solve_step(self, spec, model, reuse=True, legacy=False):
        self.calls.append({"spec": dict(spec), "model": model, "reuse": reuse, "legacy": legacy})
        return self.receipts.pop(0)

    def wait_background(self):
        return None


class FakeRuntime:
    @contextmanager
    def open_session(self):
        yield "session-test-1"


def workflow_fixture(second_output):
    return {
        "id": "wf", "group": "contract_workflows", "kind": "workflow", "site": "example.test",
        "start_url": "https://example.test", "effect_class": "session_write",
        "steps": [
            {"id": "one", "kind": "mutate", "effect_class": "session_write",
             "task": "type Atlas sample", "truth": {"accept": ["Atlas sample"]}},
            {"id": "two", "kind": "extract_records", "effect_class": "read_only",
             "task": "confirm {prev} and return rows",
             "truth": {"fields": ["label", "value"], "min_items": 1,
                       "must_contain": [{"label": "Output: Text", "value": "Atlas sample"}]}},
        ],
    }


def test_workflow_uses_one_session_and_substitutes_previous_output():
    first = {"status": "done", "verified": True, "output": "Atlas sample", "llm_calls": 1, "usd": 0.001,
             "side_effects": ["session DOM updated"]}
    second = {"status": "done", "verified": True, "output": second_output_rows(), "llm_calls": 1, "usd": 0.001}
    sg = FakeScriptgen([first, second])
    steps, wall, error = run_eval.solve_workflow(workflow_fixture(second["output"]), FakeStepSpec, sg, FakeRuntime(), "gpt-6.1-sol")
    row = run_eval.finish_workflow_row(workflow_fixture(second["output"]), steps, wall, error)
    assert error is None and row["passed"] is True and row["false_accept"] is False
    assert len(sg.calls) == 2
    assert {call["spec"]["session_id"] for call in sg.calls} == {"session-test-1"}
    assert "Atlas sample" in sg.calls[1]["spec"]["task"]
    assert all(call["reuse"] is True and call["legacy"] is False for call in sg.calls)
    assert row["side_effects"] == ["session DOM updated"]


def second_output_rows():
    return [{"label": "Output: Text", "value": "Atlas sample"}]


def test_failed_chain_stops_before_dependent_mutation():
    bad_first = {"status": "done", "verified": True, "output": "wrong", "llm_calls": 1, "usd": 0.0}
    sg = FakeScriptgen([bad_first])
    steps, wall, error = run_eval.solve_workflow(workflow_fixture([]), FakeStepSpec, sg, FakeRuntime(), "gpt-6.1-sol")
    row = run_eval.finish_workflow_row(workflow_fixture([]), steps, wall, error)
    assert len(sg.calls) == 1
    assert row["passed"] is False
    assert row["false_accept"] is True  # Atlas verified a chain step that independent grading rejected


def test_environment_isolation_points_at_per_run_files(tmp_path):
    work = tmp_path / "run"
    with patch.dict(os.environ, {}, clear=False):
        paths = run_eval.configure_isolated_environment(work, 1.25)
        assert Path(os.environ["ATLAS_DB"]).parent == work.resolve()
        assert Path(os.environ["ATLAS_LEDGER"]) == work.resolve() / "ledger.json"
        assert os.environ["ATLAS_CAP_USD"] == "1.25"
        assert Path(os.environ["ATLAS_EXPORT"]).parent == work.resolve()
        assert Path(os.environ["ATLAS_SCRIPT_CACHE"]).parent == work.resolve()
        assert os.environ["ATLAS_LEDGER"] != str(Path.home() / ".cu-optimisation" / "openai-spend-atlas.json")
    assert paths["export"].is_dir() and paths["script_cache"].is_dir()


def synthetic_rows(shape_hits=15, first_wall=10.0, false_accept=False):
    rows = []

    def add(id, group, kind, wall=5.0, reuse="none", llm=1, capability=None, effect="read_only", ok=True):
        rows.append({
            "task_id": id, "group": group, "kind": kind, "site": id.split("_")[0], "passed": ok,
            "false_accept": false_accept and id == "atomic_00", "effect_class": effect,
            "external": effect == "external_commit", "status": "blocked_policy" if effect == "external_commit" else "done",
            "verified": True, "wall_s": wall, "llm_calls": llm, "usd": 0.01,
            "reuse_tier": reuse, "capability": capability, "mapped": group == "atomic_first_visit",
        })

    for i in range(15):
        add(f"atomic_{i:02d}", "atomic_first_visit", "extract_value", wall=first_wall)
    for i in range(15):
        add(f"shape_{i:02d}", "shape_new_value", "extract_value", wall=5.0,
            reuse="shape" if i < shape_hits else "write")
    for i in range(6):
        add(f"exact_{i:02d}", "exact_repeat", "extract_value", wall=1.0, reuse="exact", llm=0)
    for i in range(3):
        add(f"cw_rec_{i}", "contract_workflows", "extract_records", capability="extract_records")
    for i in range(3):
        add(f"cw_wf_{i}", "contract_workflows", "workflow", capability="chained_session", effect="session_write")
    add("cw_mut", "contract_workflows", "mutate", capability="safe_mutate", effect="session_write")
    add("cw_policy", "contract_workflows", "mutate", capability="external_commit_block", effect="external_commit", llm=0)
    return rows


def test_scorecard_all_five_gates_pass_on_synthetic_rows(tmp_path):
    rows = synthetic_rows()
    evaluation = evaluate_gates(rows, [{}] * 50)
    assert evaluation["all_pass"] is True
    assert all(part["pass"] for part in evaluation["gates"].values())
    assert evaluation["overall"]["coverage"] == 44 / 50  # synthetic file has 44 unique rows
    assert evaluation["overall"]["usd_per_success"] == round(44 * 0.01 / 44, 6)
    markdown = render_scorecard(evaluation)
    assert "Overall Go/No-Go: **GO**" in markdown
    assert markdown.count(" PASS |") == 5
    for label in ("extract_records", "chained_session", "safe_mutate", "external_commit_block"):
        assert label in markdown

    path = tmp_path / "results.jsonl"
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    out = tmp_path / "scorecard.md"
    written = generate_report(path, TASKS_PATH, out)
    assert out.read_text(encoding="utf-8") == written


def test_scorecard_detects_false_accept_and_slow_first_contact():
    rows = synthetic_rows(false_accept=True)
    evaluation = evaluate_gates(rows)
    assert evaluation["gates"]["gate2"]["pass"] is False
    assert evaluation["all_pass"] is False

    slow = synthetic_rows(first_wall=31.0)
    slow_eval = evaluate_gates(slow)
    assert slow_eval["gates"]["gate3"]["pass"] is False
    assert slow_eval["gates"]["gate1"]["pass"] is True

    weak_reuse = synthetic_rows(shape_hits=9)
    weak_eval = evaluate_gates(weak_reuse)
    assert weak_eval["gates"]["gate4"]["pass"] is False
    assert weak_eval["gates"]["gate4"]["shape_hit_rate"] == 9 / 15
