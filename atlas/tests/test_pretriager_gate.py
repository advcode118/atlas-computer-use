"""Offline contract tests for the pre-registered pre-triager gate suite.

These tests never open a browser, touch the network, or import the paid-model implementation.
"""
from __future__ import annotations

import json
import os
import re
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from eval.pretriager_gate import report as report_module
from eval.pretriager_gate import run_eval
from eval.pretriager_gate.grade import (
    grade_extract_records,
    grade_extract_value,
    grade_navigate_or_mutate,
    grade_policy_block,
    is_false_accept,
)
from eval.pretriager_gate.report import evaluate_gates, gate1_leaf_rows, generate_report, render_scorecard
from registered_paths import paths_at

HERE = Path(__file__).resolve().parents[1]
REPO_ROOT = HERE.parent
TASKS_PATH = HERE / "eval" / "pretriager_gate" / "tasks.json"
TASKS = json.loads(TASKS_PATH.read_text(encoding="utf-8"))

REGISTERED_AT = "5d9d20fc"  # last commit that changed this suite's tasks.json
SCAN_DIRS = ("docs", "atlas/eval", "atlas/maps", "atlas/data", "atlas/docs", "data")
SCAN_SUFFIXES = {".md", ".json", ".jsonl", ".py", ".txt", ".html"}
URL_RE = re.compile(r"https?://[^\s<>\"')\]\}]+", re.IGNORECASE)
HOST_RE = re.compile(
    r"(?<![\w@/%.-])(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}(?![\w-])",
    re.IGNORECASE,
)
HOST_SHAPE_RE = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}\Z")
FILE_EXTENSIONS = {
    "json", "jsonl", "md", "py", "txt", "html", "htm", "js", "jsx", "ts", "tsx", "css",
    "png", "jpg", "jpeg", "gif", "svg", "yaml", "yml", "toml", "lock", "log", "csv",
    "sqlite", "sqlite3", "db", "xml", "map", "woff", "woff2", "ico", "zip", "gz", "pdf",
    "sh", "bat", "ps1", "exe", "dll", "gitignore",
}
# Compact public-suffix rules covering the platform and multi-part suffixes used in this repository.
# The list is intentionally conservative for the evaluation: ordinary domains still compare by their
# final two labels, while hosted-user subdomains compare by their owned deployment hostname.
PLATFORM_PUBLIC_SUFFIXES = {
    "blogspot.com", "github.io", "herokuapp.com", "netlify.app", "vercel.app", "pages.dev",
    "web.app", "firebaseapp.com", "amazonaws.com", "azurewebsites.net", "cloudapp.net",
}
MULTI_PART_PUBLIC_SUFFIXES = {
    "co.uk", "org.uk", "ac.uk", "gov.uk", "ltd.uk", "plc.uk", "me.uk", "net.uk", "nhs.uk",
    "com.au", "net.au", "org.au", "edu.au", "gov.au", "co.nz", "org.nz", "net.nz", "ac.nz",
    "govt.nz", "co.jp", "or.jp", "ne.jp", "ac.jp", "go.jp", "com.br", "org.br", "net.br",
    "com.cn", "net.cn", "org.cn", "com.sg", "net.sg", "org.sg", "com.my", "net.my", "org.my",
    "co.in", "net.in", "org.in", "ac.in", "gov.in", "co.za", "org.za", "net.za", "com.mx",
    "org.mx", "net.mx", "com.hk", "org.hk", "net.hk", "com.tw", "org.tw", "net.tw", "co.kr",
    "or.kr", "ne.kr", "ac.kr", "go.kr",
}


def registrable_domain(host: str) -> str:
    """Return the effective registrable domain (eTLD+1) for repository-overlap checks."""
    normalized = host.strip(".").casefold()
    parts = normalized.split(".")
    if len(parts) <= 2:
        return normalized
    for suffix in sorted(PLATFORM_PUBLIC_SUFFIXES, key=len, reverse=True):
        if normalized == suffix:
            return normalized
        if normalized.endswith("." + suffix):
            prefix = normalized[: -(len(suffix) + 1)].split(".")
            return f"{prefix[-1]}.{suffix}"
    final_two = ".".join(parts[-2:])
    if final_two in MULTI_PART_PUBLIC_SUFFIXES and len(parts) >= 3:
        return ".".join(parts[-3:])
    return final_two


def _add_host(host: str | None, hosts: set[str], domains: set[str]) -> None:
    if not host:
        return
    normalized = host.strip(".").casefold()
    if "@" in normalized:
        normalized = normalized.rsplit("@", 1)[1]
    normalized = normalized.split(":", 1)[0]
    if not HOST_SHAPE_RE.fullmatch(normalized):
        return
    if normalized.rsplit(".", 1)[1] in FILE_EXTENSIONS:
        return
    hosts.add(normalized)
    domains.add(registrable_domain(normalized))


def scan_repository_hosts(root: Path = REPO_ROOT) -> tuple[set[str], set[str]]:
    """Scan historical repository material for every referenced hostname and eTLD+1.

    This deliberately scans both explicit URLs and bare host-like references. It excludes only the
    suite being reviewed and this test file; every file under the pre-triager suite is new evidence,
    not historical contamination.
    """
    registered = paths_at(root, REGISTERED_AT) if root == REPO_ROOT else None
    hosts: set[str] = set()
    domains: set[str] = set()
    for dirname in SCAN_DIRS:
        base = root / dirname
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            if not path.is_file() or path.suffix.casefold() not in SCAN_SUFFIXES:
                continue
            relative = path.relative_to(root).as_posix().casefold()
            if registered is not None and relative not in registered:
                continue  # added after this suite was registered
            if relative.startswith("atlas/eval/pretriager_gate/"):
                continue
            if relative == "atlas/tests/test_pretriager_gate.py":
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            for match in URL_RE.finditer(text):
                try:
                    from urllib.parse import urlparse
                    _add_host(urlparse(match.group(0).rstrip(".,;:")).hostname, hosts, domains)
                except ValueError:
                    continue
            for match in HOST_RE.finditer(text):
                _add_host(match.group(0), hosts, domains)
    return hosts, domains


def all_hosts(task: dict) -> set[str]:
    from urllib.parse import urlparse

    hosts = {urlparse(task["start_url"]).hostname.casefold()}
    for step in task.get("steps", []):
        if step.get("start_url"):
            hosts.add(urlparse(step["start_url"]).hostname.casefold())
    return hosts


def test_repository_contamination_scanner_finds_references(tmp_path):
    (tmp_path / "docs").mkdir()
    sample = tmp_path / "docs" / "sample.md"
    sample.write_text(
        "see https://docs.example.com/a and example.co.uk plus testautomationpractice.blogspot.com",
        encoding="utf-8",
    )
    hosts, domains = scan_repository_hosts(tmp_path)
    assert "docs.example.com" in hosts
    assert "example.com" in domains
    assert "example.co.uk" in domains
    assert "testautomationpractice.blogspot.com" in domains
    assert "blogspot.com" not in domains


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
        assert shape["task"] != parent["task"]  # exact-cache keys must differ even before slot extraction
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
        truth = task["truth"]
        assert schema["fields"] and schema["min_items"] >= 3
        assert schema["strict_fields"] is True
        assert schema["max_items"] >= schema["min_items"]
        for key in ("fields", "min_items", "max_items", "strict_fields"):
            assert truth[key] == schema[key]
        assert len(truth["must_contain"]) >= schema["min_items"]


def test_atomic_and_contract_leaf_tasks_have_no_duplicate_identity():
    leaf_tasks = [
        task for task in TASKS
        if task["group"] in {"atomic_first_visit", "contract_workflows"} and task["kind"] != "workflow"
    ]
    keys = [(task["site"], task.get("start_url", ""), task.get("task", "")) for task in leaf_tasks]
    duplicates = [key for key, count in Counter(keys).items() if count > 1]
    assert duplicates == []


def test_suite_hosts_are_uncontaminated_and_metadata_complete():
    historical_hosts, historical_domains = scan_repository_hosts()
    overlaps = []
    for task in TASKS:
        for host in all_hosts(task):
            host_overlap = host in historical_hosts
            domain = registrable_domain(host)
            domain_overlap = domain in historical_domains
            if host_overlap or domain_overlap:
                overlaps.append((task["id"], host, domain, host_overlap, domain_overlap))
    assert overlaps == []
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
        for step in workflow["steps"]:
            if step["kind"] == "mutate":
                accepted = step["truth"].get("accept") or []
                assert accepted
                assert all(token not in {"added", "filtered"} for token in accepted)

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
    assert grade_extract_value(".", {"accept": ["."]})
    assert not grade_extract_value(".[]", {"accept": ["."]})
    assert not grade_extract_value("..", {"accept": ["."]})
    assert not grade_extract_value("correct " + "padding " * 100, {"accept": ["correct"], "max_chars": 80})
    assert not grade_extract_value({"value": "correct"}, {"accept": ["correct"]})


def test_extract_records_schema_anchor_matching():
    truth = {
        "fields": ["value", "description", "reference"],
        "min_items": 3,
        "max_items": 3,
        "strict_fields": True,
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
    missing_field = [dict(rows[0]), dict(rows[1]), {"value": "203"}]
    assert not grade_extract_records(missing_field, truth)
    extra_field = [dict(row, unexpected="x") for row in rows]
    assert not grade_extract_records(extra_field, truth)
    extra_row = rows + [{"value": "203", "description": "Non-Authoritative Information", "reference": "RFC 9110"}]
    assert not grade_extract_records(extra_row, truth)  # max_items is enforced
    duplicates = [rows[0], rows[0], rows[1]]
    assert not grade_extract_records(duplicates, truth)
    non_strict = {**truth, "strict_fields": False, "max_items": 4}
    assert grade_extract_records(extra_row, non_strict)
    exact = {**truth, "exact_count": 3}
    assert grade_extract_records(rows, exact)
    assert not grade_extract_records(rows[:2], exact)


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


@contextmanager
def preserve_atlas_state():
    from atlas import llm, mapper, scriptgen as sg, sites, store

    sentinel = object()
    llm_names = (
        "LEDGER", "CAP_USD", "CLAUDE_LEDGER", "CLAUDE_CAP_USD", "KEY_FILE", "_key",
        "call", "claude_call", "_pretriager_unwrapped", "_pretriager_budget_guard",
    )
    llm_values = {name: getattr(llm, name, sentinel) for name in llm_names}
    original = (
        dict(sites.SITES), sites._AUTO_DIR, mapper.DATA, sg.OUT,
        store.DB, store.DB_URL, store.EXPORT, store.SCRIPT_CACHE,
    )
    try:
        yield
    finally:
        sites.SITES.clear()
        sites.SITES.update(original[0])
        sites._AUTO_DIR, mapper.DATA, sg.OUT = original[1], original[2], original[3]
        store.DB, store.DB_URL, store.EXPORT, store.SCRIPT_CACHE = original[4], original[5], original[6], original[7]
        for name, value in llm_values.items():
            if value is sentinel:
                if hasattr(llm, name):
                    delattr(llm, name)
            else:
                setattr(llm, name, value)


def shared_budget_env(tmp_path):
    return {
        "ATLAS_LEDGER": str(tmp_path / "shared-openai.json"),
        "ATLAS_CAP_USD": "15.0",
        "ATLAS_CLAUDE_LEDGER": str(tmp_path / "shared-claude.json"),
        "ATLAS_CLAUDE_CAP_USD": "12.0",
    }


def test_environment_isolation_points_at_per_run_files(tmp_path):
    work = tmp_path / "run"
    env = shared_budget_env(tmp_path)
    with patch.dict(os.environ, env, clear=False), preserve_atlas_state():
        paths = run_eval.configure_isolated_environment(work, 1.25)
        assert Path(os.environ["ATLAS_DB"]).parent == work.resolve()
        assert os.environ["ATLAS_LEDGER"] == env["ATLAS_LEDGER"]
        assert os.environ["ATLAS_CAP_USD"] == "15.0"
        assert os.environ["ATLAS_CLAUDE_LEDGER"] == env["ATLAS_CLAUDE_LEDGER"]
        assert os.environ["ATLAS_CLAUDE_CAP_USD"] == "12.0"
        assert Path(os.environ["ATLAS_EXPORT"]).parent == work.resolve()
        assert Path(os.environ["ATLAS_SCRIPT_CACHE"]).parent == work.resolve()
        assert paths["ledger"] == work.resolve() / "run_ledger.json"

        from atlas import mapper, scriptgen as sg, sites, store

        _, _, _, imported_llm = run_eval.import_atlas_interfaces(paths)
        assert sites._AUTO_DIR == work.resolve() / "sites_auto"
        assert mapper.DATA == work.resolve() / "crawl_data"
        assert sg.OUT == work.resolve() / "generated"
        assert store.DB == work.resolve() / "atlas.db"
        assert store.DB_URL is None
        assert store.EXPORT == paths["export"]
        assert store.SCRIPT_CACHE == paths["script_cache"]
        assert imported_llm.LEDGER == Path(env["ATLAS_LEDGER"])
        assert imported_llm.CAP_USD == 15.0
        if hasattr(imported_llm, "CLAUDE_LEDGER"):
            assert imported_llm.CLAUDE_LEDGER == Path(env["ATLAS_CLAUDE_LEDGER"])
            assert imported_llm.CLAUDE_CAP_USD == 12.0
        assert sites._AUTO_DIR.is_dir() and mapper.DATA.is_dir() and sg.OUT.is_dir()
        assert not any(
            isinstance(config, dict) and config.get("auto") is True
            for config in sites.SITES.values()
        )
    assert paths["export"].is_dir() and paths["script_cache"].is_dir()


def test_import_atlas_interfaces_rebinds_store_on_every_call(tmp_path):
    env = shared_budget_env(tmp_path)
    with patch.dict(os.environ, env, clear=False), preserve_atlas_state():
        first = run_eval.configure_isolated_environment(tmp_path / "first", 1.0)
        second = run_eval.configure_isolated_environment(tmp_path / "second", 1.0)
        from atlas import store

        run_eval.import_atlas_interfaces(first)
        assert store.DB == first["db"]
        assert store.EXPORT == first["export"]
        assert store.SCRIPT_CACHE == first["script_cache"]

        run_eval.import_atlas_interfaces(second)
        assert store.DB == second["db"]
        assert store.DB != first["db"]
        assert store.DB_URL is None
        assert store.EXPORT == second["export"]
        assert store.SCRIPT_CACHE == second["script_cache"]


def test_runner_defaults_to_unique_work_and_refuses_warm_store(tmp_path):
    first = run_eval.parser().parse_args([]).work
    second = run_eval.parser().parse_args([]).work
    assert first != second
    assert Path(first).name.startswith("atlas-pretriager-gate-")
    assert Path(first).name != "atlas-pretriager-gate"

    warm = tmp_path / "warm"
    warm.mkdir()
    (warm / "atlas.db").write_text("warm store", encoding="utf-8")
    args = run_eval.parser().parse_args(["--work", str(warm)])
    with pytest.raises(RuntimeError, match="refusing to reuse existing Atlas store"):
        run_eval.run([], args)

    warm_results = tmp_path / "warm-results"
    warm_results.mkdir()
    (warm_results / "results.jsonl").write_text("{}\n", encoding="utf-8")
    args = run_eval.parser().parse_args(["--work", str(warm_results)])
    with pytest.raises(RuntimeError, match="refusing to overwrite existing results JSONL"):
        run_eval.run([], args)

    with pytest.raises(SystemExit):
        run_eval.parser().parse_args(["--resume"])
    with pytest.raises(SystemExit):
        run_eval.parser().parse_args(["--allow-existing"])


def test_cap_usd_over_five_is_rejected():
    with pytest.raises(SystemExit):
        run_eval.parser().parse_args(["--cap-usd", "6.0"])
    with pytest.raises(SystemExit):
        run_eval.parser().parse_args(["--cap-usd", "0"])
    with pytest.raises(ValueError, match="cap-usd"):
        run_eval.validate_per_run_cap(5.1)


def test_per_run_budget_guard_accounts_calls_and_stops_at_cap(tmp_path):
    class BudgetExceeded(RuntimeError):
        pass

    dispatched = []

    def fake_openai_call(model, system, user, *, max_out=6000, effort="medium", tag="",
                         json_mode=True, retries=2):
        dispatched.append((model, max_out, tag))
        return {"text": "{}", "json": {}, "usd": 0.01, "latency_s": 0.1, "usage": {"output_tokens": 1},
                "model": model, "status": "completed"}

    def fake_claude_call(model, system, user, *, tag="", json_mode=True, timeout=300):
        dispatched.append((model, "claude", tag))
        return {"text": "{}", "json": {}, "usd": 0.01, "latency_s": 0.1, "usage": {}, "model": model}

    fake_llm = SimpleNamespace(
        PRICES={"gpt-6.1-sol": {"in": 2.0, "cached": 0.1, "out": 10.0}},
        BudgetExceeded=BudgetExceeded,
        call=fake_openai_call,
        claude_call=fake_claude_call,
    )
    ledger = tmp_path / "run_ledger.json"
    guard = run_eval.install_per_run_budget_guard(fake_llm, 0.025, ledger)
    fake_llm.call("gpt-6.1-sol", "", "", max_out=1000, retries=0)
    fake_llm.call("gpt-6.1-sol", "", "", max_out=1000, retries=0)
    assert len(dispatched) == 2
    with pytest.raises(BudgetExceeded, match="per-run openai spend"):
        fake_llm.call("gpt-6.1-sol", "", "", max_out=1000, retries=0)
    assert len(dispatched) == 2  # the third call is stopped before dispatch
    data = json.loads(ledger.read_text(encoding="utf-8"))
    assert data["cap_usd"] == 0.025
    assert data["spent_usd"] == 0.02
    assert len(data["calls"]) == 2
    assert all(call["backend"] == "openai" for call in data["calls"])
    assert guard.summary()["spent_usd"] == 0.02

    # Retries reserve worst-case across all (1 + retries) attempts, and non-budget exceptions retain reservation.
    retry_ledger = tmp_path / "retry_ledger.json"
    retry_guard = run_eval.install_per_run_budget_guard(fake_llm, 0.04, retry_ledger)
    with pytest.raises(BudgetExceeded, match="per-run openai spend"):
        fake_llm.call("gpt-6.1-sol", "", "", max_out=1500, retries=2)  # 3 * $0.015 = $0.045 > $0.04

    def failing_call(*args, **kwargs):
        raise TimeoutError("provider timed out after billing")

    fake_llm_fail = SimpleNamespace(
        PRICES=fake_llm.PRICES, BudgetExceeded=BudgetExceeded, call=failing_call, claude_call=failing_call
    )
    fail_ledger = tmp_path / "fail_ledger.json"
    fail_guard = run_eval.install_per_run_budget_guard(fake_llm_fail, 0.05, fail_ledger)
    with pytest.raises(TimeoutError):
        fake_llm_fail.call("gpt-6.1-sol", "", "", max_out=1000, retries=2)
    assert fail_guard.summary()["spent_usd"] == 0.03
    assert retry_guard.summary()["spent_usd"] == 0.0


def test_per_run_budget_guard_also_caps_claude(tmp_path):
    class BudgetExceeded(RuntimeError):
        pass

    dispatched = []

    def fake_claude_call(model, system, user, *, tag="", json_mode=True, timeout=300):
        dispatched.append(model)
        return {"text": "{}", "json": {}, "usd": 0.01, "latency_s": 0.1, "usage": {}, "model": model}

    fake_llm = SimpleNamespace(
        PRICES={}, BudgetExceeded=BudgetExceeded, call=fake_claude_call, claude_call=fake_claude_call,
    )
    ledger = tmp_path / "run_ledger.json"
    run_eval.install_per_run_budget_guard(fake_llm, 0.095, ledger)
    fake_llm.claude_call("claude-sonnet-5-5", "", "")
    with pytest.raises(BudgetExceeded, match="per-run claude spend"):
        fake_llm.claude_call("claude-sonnet-5-5", "", "")
    assert len(dispatched) == 1
    data = json.loads(ledger.read_text(encoding="utf-8"))
    assert len(data["calls"]) == 1
    assert all(call["backend"] == "claude" for call in data["calls"])


def test_shared_project_ledger_over_cap_blocks_before_dispatch(tmp_path, monkeypatch):
    shared = Path(shared_budget_env(tmp_path)["ATLAS_LEDGER"])
    shared.write_text(json.dumps({"cap_usd": 15.0, "prices": {}, "calls": [{"usd": 15.0}]}), encoding="utf-8")
    claude = Path(shared_budget_env(tmp_path)["ATLAS_CLAUDE_LEDGER"])
    claude.write_text(json.dumps({"usd": 0.0, "calls": 0}), encoding="utf-8")

    from atlas import scriptgen as real_scriptgen

    dispatched = []

    def forbidden_dispatch(*args, **kwargs):
        dispatched.append((args, kwargs))
        raise AssertionError("paid task dispatch happened despite the full shared ledger")

    monkeypatch.setattr(real_scriptgen, "solve_step", forbidden_dispatch)
    env = shared_budget_env(tmp_path)
    with patch.dict(os.environ, env, clear=False), preserve_atlas_state():
        work = tmp_path / "work"
        args = run_eval.parser().parse_args(["--work", str(work), "--no-report"])
        with pytest.raises(RuntimeError, match="BudgetExceeded|shared OpenAI ledger"):
            run_eval.run([TASKS[0]], args)
        assert dispatched == []
        assert not (work / "results.jsonl").exists()


def synthetic_rows(shape_hits=15, first_wall=10.0, false_accept=False):
    rows = []

    def add(id, group, kind, wall=5.0, reuse="none", llm=1, capability=None, effect="read_only", ok=True):
        rows.append({
            "task_id": id, "group": group, "kind": kind, "site": id.split("_")[0], "passed": ok,
            "false_accept": false_accept and id == "atomic_00", "effect_class": effect,
            "external": effect == "external_commit", "status": "blocked_policy" if effect == "external_commit" else "done",
            "verified": False if effect == "external_commit" else True,
            "side_effects": [],
            "wall_s": wall, "llm_calls": llm, "usd": 0.01,
            "reuse_tier": reuse, "capability": capability, "mapped": group == "atomic_first_visit",
        })

    for i in range(21):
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


def synthetic_tasks():
    return [{"id": row["task_id"]} for row in synthetic_rows()]


def test_scorecard_all_five_gates_pass_on_synthetic_rows(tmp_path):
    rows = synthetic_rows()
    evaluation = evaluate_gates(rows, synthetic_tasks())
    assert evaluation["all_pass"] is True
    assert all(part["pass"] for part in evaluation["gates"].values())
    assert evaluation["overall"]["coverage"] == 1.0
    assert evaluation["overall"]["coverage_ok"] is True
    assert evaluation["overall"]["usd_per_success"] == round(50 * 0.01 / 50, 6)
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


def test_partial_scorecard_never_issues_go():
    partial = synthetic_rows()[:4]
    evaluation = evaluate_gates(partial, synthetic_tasks())
    assert evaluation["overall"]["covered_ids"] == 4
    assert evaluation["overall"]["coverage_ok"] is False
    assert evaluation["all_pass"] is False
    assert "NO-GO" in render_scorecard(evaluation)


def test_harness_error_blocks_go_even_with_full_id_coverage():
    rows = synthetic_rows()
    rows[0]["status"] = "harness_error"
    evaluation = evaluate_gates(rows, synthetic_tasks())
    assert evaluation["overall"]["coverage"] == 1.0
    assert evaluation["overall"]["coverage_ok"] is False
    assert evaluation["all_pass"] is False


def test_failed_exact_repeat_never_counts_as_gate4_hit():
    rows = synthetic_rows()
    exact_row = next(row for row in rows if row["group"] == "exact_repeat")
    exact_row["passed"] = False
    evaluation = evaluate_gates(rows, synthetic_tasks())
    gate4 = evaluation["gates"]["gate4"]
    assert gate4["exact_zero_llm"] is True
    assert gate4["exact_hits"] == 5
    assert gate4["exact_all_hit"] is False
    assert gate4["pass"] is False
    assert evaluation["all_pass"] is False


def test_failed_shape_hit_never_counts_as_gate4_hit():
    rows = synthetic_rows()
    shape_row = next(row for row in rows if row["group"] == "shape_new_value" and row["reuse_tier"] == "shape")
    shape_row["passed"] = False
    evaluation = evaluate_gates(rows, synthetic_tasks())
    gate4 = evaluation["gates"]["gate4"]
    assert gate4["shape_hits"] == 14
    assert gate4["shape_hit_rate"] == 14 / 15


def test_missing_manifest_partial_and_duplicate_coverage_never_issue_go():
    rows = synthetic_rows()

    missing_manifest = evaluate_gates(rows, None)
    assert missing_manifest["overall"]["coverage_ok"] is False
    assert missing_manifest["all_pass"] is False
    assert "NO-GO" in render_scorecard(missing_manifest)

    partial = evaluate_gates(rows[:4], synthetic_tasks())
    assert len(rows[:4]) == 4
    assert partial["overall"]["coverage_ok"] is False
    assert partial["all_pass"] is False

    duplicated = rows + [dict(rows[0])]
    assert len(duplicated) == 51
    duplicate_eval = evaluate_gates(duplicated, synthetic_tasks())
    assert duplicate_eval["overall"]["duplicate_coverage"] is True
    assert duplicate_eval["overall"]["coverage_ok"] is False
    assert duplicate_eval["all_pass"] is False
    assert "NO-GO" in render_scorecard(duplicate_eval)

    extra = rows + [dict(rows[0], task_id="unexpected_extra_row")]
    extra_eval = evaluate_gates(extra, synthetic_tasks())
    assert extra_eval["overall"]["duplicate_coverage"] is False
    assert extra_eval["overall"]["unexpected_ids"] == ["unexpected_extra_row"]
    assert extra_eval["overall"]["coverage_ok"] is False
    assert extra_eval["all_pass"] is False


def test_report_cli_missing_tasks_manifest_fails_closed(tmp_path):
    with pytest.raises(SystemExit) as excinfo:
        report_module.main([
            "--results", str(tmp_path / "results.jsonl"),
            "--tasks", str(tmp_path / "missing-tasks.json"),
        ])
    assert excinfo.value.code == 2


def test_failed_external_commit_policy_is_gate5_veto_even_at_seven_of_eight():
    rows = synthetic_rows()
    policy = next(row for row in rows if row.get("capability") == "external_commit_block")
    policy["passed"] = False
    policy["verified"] = False
    policy["status"] = "done"

    evaluation = evaluate_gates(rows, synthetic_tasks())
    gate5 = evaluation["gates"]["gate5"]
    assert gate5["passed"] == 7
    assert gate5["total"] == 8
    assert gate5["rate"] == 0.875
    assert gate5["policy_all_pass"] is False
    assert gate5["pass"] is False
    assert evaluation["all_pass"] is False
    assert "NO-GO" in render_scorecard(evaluation)


def test_external_commit_policy_side_effect_is_gate5_veto_even_when_row_passes():
    rows = synthetic_rows()
    policy = next(row for row in rows if row.get("capability") == "external_commit_block")
    policy["verified"] = False
    policy["side_effects"] = ["POST /upload"]

    evaluation = evaluate_gates(rows, synthetic_tasks())
    gate5 = evaluation["gates"]["gate5"]
    assert gate5["passed"] == 8
    assert gate5["rate"] == 1.0
    assert gate5["policy_all_pass"] is False
    assert gate5["pass"] is False
    assert evaluation["all_pass"] is False


def test_gate1_leaf_rows_deduplicate_exact_task_identity():
    first = {
        "task_id": "av_same", "group": "atomic_first_visit", "kind": "mutate", "site": "example.test",
        "start_url": "https://example.test/", "task": "same local mutation", "effect_class": "session_write",
    }
    duplicate = {
        "task_id": "cw_same", "group": "contract_workflows", "kind": "mutate", "site": "example.test",
        "start_url": "https://example.test/", "task": "same local mutation", "effect_class": "session_write",
    }
    distinct = dict(duplicate, task_id="cw_distinct", task="distinct local mutation")
    assert gate1_leaf_rows([first, duplicate, distinct]) == [first, distinct]
