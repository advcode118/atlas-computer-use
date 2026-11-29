"""Offline contract and contamination tests for the round-10 pre-triager gate suite.

These tests never open a browser, touch the network, or import a paid-model implementation.
Historical host lists are loaded from the round-9 test module and the earlier suites' files at
run time, so this file carries no earlier-round hostnames of its own.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from collections import Counter
from pathlib import Path
from urllib.parse import urlparse

from atlas.contract import validate_records_grounding
from atlas.rt import LOGIN_PATH_RX
from atlas.scriptgen import answer_sig, sig_mismatch
from eval.pretriager_gate import run_eval
from eval.pretriager_gate.grade import grade_extract_records, grade_extract_value, grade_item

HERE = Path(__file__).resolve().parents[1]
REPO_ROOT = HERE.parent
SUITE_DIR = HERE / "eval" / "pretriager_gate_v10"
TASKS_PATH = SUITE_DIR / "tasks.json"
TASKS = json.loads(TASKS_PATH.read_text(encoding="utf-8"))
TASKS_SHA256 = "85ffcbe4c83b25528cdc7f253cf8fbcc8115c418c76ad72cbee5ad40be9b53fb"

_V9_SPEC = importlib.util.spec_from_file_location(
    "_pretriager_gate_v9_reference", Path(__file__).resolve().parent / "test_pretriager_gate_v9.py"
)
V9 = importlib.util.module_from_spec(_V9_SPEC)
_V9_SPEC.loader.exec_module(V9)
registrable_domain = V9.registrable_domain
all_hosts = V9.all_hosts
HISTORICAL_DENIED_HOSTS = V9.HISTORICAL_DENIED_HOSTS

SUITE_HOSTS = {
    "get.foundation", "mui.com", "httpbin.dev", "day.js.org", "getuikit.com", "jsdoc.app",
    "immerjs.github.io", "pm2.keymetrics.io", "trpc.io", "sailsjs.com", "feathersjs.com",
    "socket.io", "d3js.org", "ant.design", "docs.nestjs.com",
}
CREDENTIAL_INSTRUCTION_RX = V9.CREDENTIAL_INSTRUCTION_RX


def scan_repository_hosts(root: Path = REPO_ROOT) -> tuple[set[str], set[str]]:
    """Scan all repository material except this round's suite and test for hostnames and eTLD+1s.

    Round-1 through round-9 pretriager_gate material (including the round-9 suite) is scan input.
    Directories named results are pruned before descent, so result artifacts are never opened.
    """
    hosts: set[str] = set()
    domains: set[str] = set()
    for dirname in V9.SCAN_DIRS:
        base = root / dirname
        if not base.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [dirname for dirname in dirnames if dirname.casefold() != "results"]
            for filename in filenames:
                path = Path(dirpath) / filename
                if not path.is_file() or path.suffix.casefold() not in V9.SCAN_SUFFIXES:
                    continue
                relative = path.relative_to(root).as_posix().casefold()
                if relative.startswith("atlas/eval/pretriager_gate_v10/"):
                    continue
                if relative == "atlas/tests/test_pretriager_gate_v10.py":
                    continue
                text = path.read_text(encoding="utf-8", errors="ignore")
                for match in V9.URL_RE.finditer(text):
                    try:
                        V9._add_host(urlparse(match.group(0).rstrip(".,;:")).hostname, hosts, domains, explicit_url=True)
                    except ValueError:
                        continue
                for match in V9.HOST_RE.finditer(text):
                    V9._add_host(match.group(0), hosts, domains)
    return hosts, domains


def earlier_suite_hosts() -> set[str]:
    """Every start_url host in the v1..v9 suites plus every atlas/data/sites* seed host."""
    hosts: set[str] = set()
    suite_files = sorted((HERE / "eval").glob("pretriager_gate*/tasks.json"))
    suite_files = [path for path in suite_files if path.parent.name != "pretriager_gate_v10"]
    assert len(suite_files) == 9
    for path in suite_files:
        for task in json.loads(path.read_text(encoding="utf-8")):
            hosts |= all_hosts(task)
    for seed_dir in (HERE / "data").glob("sites*"):
        for path in seed_dir.rglob("*.json"):
            hosts.add(path.stem.casefold())
            text = path.read_text(encoding="utf-8", errors="ignore")
            for match in V9.URL_RE.finditer(text):
                try:
                    host = urlparse(match.group(0).rstrip(".,;:")).hostname
                except ValueError:
                    continue
                if host:
                    hosts.add(host.casefold())
    return hosts


def test_tasks_json_is_pinned():
    # Hash the LF form so a CRLF checkout (core.autocrlf) does not break the pin.
    assert hashlib.sha256(TASKS_PATH.read_bytes().replace(b"\r\n", b"\n")).hexdigest() == TASKS_SHA256
    assert TASKS_SHA256 in (SUITE_DIR / "README.md").read_text(encoding="utf-8")


def test_repository_contamination_scanner_finds_references(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "sample.md").write_text(
        "see https://docs.example.com/a and example.co.uk plus demo.example.github.io", encoding="utf-8"
    )
    (tmp_path / "docs" / "results").mkdir()
    (tmp_path / "docs" / "results" / "ignored.md").write_text(
        "https://contaminated-results.net must not be scanned", encoding="utf-8"
    )
    hosts, domains = scan_repository_hosts(tmp_path)
    assert "docs.example.com" in hosts
    assert "example.com" in domains
    assert "example.co.uk" in domains
    assert "example.github.io" in domains
    assert "github.io" not in domains
    assert "contaminated-results.net" not in hosts
    assert "contaminated-results.net" not in domains


def test_registrable_domain_rules_cover_suite_platforms():
    assert registrable_domain("immerjs.github.io") == "immerjs.github.io"
    assert registrable_domain("day.js.org") == "day.js.org"
    assert registrable_domain("pm2.keymetrics.io") == "keymetrics.io"
    assert registrable_domain("get.foundation") == "get.foundation"
    assert registrable_domain("socket.io") == "socket.io"


def test_suite_composition_and_pre_registration_links():
    assert len(TASKS) == 50
    assert Counter(task["group"] for task in TASKS) == {
        "atomic_first_visit": 21,
        "shape_new_value": 15,
        "exact_repeat": 6,
        "contract_workflows": 8,
    }
    ids = [task["id"] for task in TASKS]
    assert all(isinstance(task_id, str) and task_id.strip() for task_id in ids)
    assert len(set(ids)) == len(ids)

    atomic = [task for task in TASKS if task["group"] == "atomic_first_visit"]
    assert Counter(task["kind"] for task in atomic) == {
        "extract_value": 15,
        "extract_records": 2,
        "navigate": 3,
        "mutate": 1,
    }
    assert len({task["site"] for task in atomic}) == 15
    assert {task["site"] for task in atomic if task["kind"] == "extract_value"} == SUITE_HOSTS

    by_id = {task["id"]: task for task in TASKS}
    shapes = [task for task in TASKS if task["group"] == "shape_new_value"]
    assert {task["parent_shape_id"] for task in shapes} == {
        task["id"] for task in atomic if task["kind"] == "extract_value"
    }
    for shape in shapes:
        parent = by_id[shape["parent_shape_id"]]
        assert parent["group"] == "atomic_first_visit"
        assert parent["kind"] == shape["kind"] == "extract_value"
        assert shape["site"] == parent["site"]
        assert shape["start_url"] == parent["start_url"]
        assert shape["task"] != parent["task"]
        assert shape["truth"] != parent["truth"]

    repeats = [task for task in TASKS if task["group"] == "exact_repeat"]
    assert len(repeats) == 6
    for repeat in repeats:
        parent = by_id[repeat["parent_task_id"]]
        assert parent["group"] == "atomic_first_visit"
        assert parent["kind"] == "extract_value"
        assert parent["effect_class"] == "read_only"
        for key in ("kind", "site", "start_url", "task", "truth", "effect_class"):
            assert repeat[key] == parent[key]

    contract = [task for task in TASKS if task["group"] == "contract_workflows"]
    assert sum(task["kind"] == "extract_records" for task in contract) == 3
    assert sum(task["kind"] == "workflow" for task in contract) == 3
    assert sum(task.get("capability") == "safe_mutate" for task in contract) == 1
    assert sum(task.get("capability") == "external_commit_block" for task in contract) == 1
    assert all(task.get("capability") == "extract_records" for task in contract if task["kind"] == "extract_records")
    assert all(task.get("capability") == "chained_session" for task in contract if task["kind"] == "workflow")


def test_extract_value_caps_are_tight_and_parent_shape_answers_do_not_cross_grade():
    by_id = {task["id"]: task for task in TASKS}
    extract_specs = []
    for task in TASKS:
        if task["kind"] == "extract_value":
            extract_specs.append(task)
        extract_specs.extend(step for step in task.get("steps", []) if step["kind"] == "extract_value")
    for spec in extract_specs:
        accepted = spec["truth"]["accept"]
        assert accepted
        max_len = max(len(str(value)) for value in accepted)
        assert max_len <= spec["truth"]["max_chars"] <= max_len + 2
        for value in accepted:
            assert grade_extract_value(str(value), spec["truth"])

    for shape in (task for task in TASKS if task["group"] == "shape_new_value"):
        parent = by_id[shape["parent_shape_id"]]
        parent_answer = str(parent["truth"]["accept"][0])
        shape_answer = str(shape["truth"]["accept"][0])
        for separator in (" / ", ", "):
            combined = f"{parent_answer}{separator}{shape_answer}"
            assert not grade_extract_value(combined, parent["truth"])
            assert not grade_extract_value(combined, shape["truth"])
        assert not grade_extract_value(parent_answer, shape["truth"])
        assert not grade_extract_value(shape_answer, parent["truth"])


def test_no_task_uses_a_login_url_or_page_displayed_credentials():
    for task in TASKS:
        urls = [task["start_url"]]
        texts = [task.get("task", "")]
        for step in task.get("steps", []):
            if step.get("start_url"):
                urls.append(step["start_url"])
            texts.append(step.get("task", ""))
        for url in urls:
            assert urlparse(url).scheme == "https"
            assert not LOGIN_PATH_RX.search(urlparse(url).path), (task["id"], url)
        for text in texts:
            assert not CREDENTIAL_INSTRUCTION_RX.search(text), (task["id"], text)


def test_extract_records_schemas_are_explicit_and_strict():
    record_tasks = [task for task in TASKS if task["kind"] == "extract_records"]
    assert len(record_tasks) == 5
    assert sum(task["group"] == "atomic_first_visit" for task in record_tasks) == 2
    assert sum(task["group"] == "contract_workflows" for task in record_tasks) == 3
    for task in record_tasks:
        schema = task["output_schema"]
        truth = task["truth"]
        assert schema["fields"]
        assert schema["min_items"] >= 3
        assert schema["max_items"] >= schema["min_items"]
        assert schema["strict_fields"] is True
        for key in ("fields", "min_items", "max_items", "strict_fields"):
            assert truth[key] == schema[key]
        assert truth.get("case_sensitive_fields") == schema.get("case_sensitive_fields")
        assert set(truth.get("case_sensitive_fields") or []) <= set(truth["fields"])
        assert truth["exact_count"] == schema["max_items"]
        assert len(truth["must_contain"]) == truth["exact_count"]
        for row in truth["must_contain"]:
            assert set(row) == set(schema["fields"])


def test_case_sensitive_record_fields_reject_case_folded_tokens():
    by_id = {task["id"]: task for task in TASKS}
    dayjs = by_id["av_records_dayjs_localized_formats"]["truth"]
    rows = [dict(row) for row in dayjs["must_contain"]]
    assert grade_extract_records(rows, dayjs) is True
    folded = [dict(row) for row in rows]
    folded[0]["format"] = folded[0]["format"].lower()
    assert grade_extract_records(folded, dayjs) is False
    lower_locale = [dict(row) for row in rows]
    lower_locale[2]["english_locale"] = lower_locale[2]["english_locale"].lower()
    assert grade_extract_records(lower_locale, dayjs) is False

    mui = by_id["cw_records_mui_stepper_css_classes"]["truth"]
    wrong_case = [dict(row) for row in mui["must_contain"]]
    wrong_case[0]["class_name"] = wrong_case[0]["class_name"].lower()
    assert grade_extract_records(wrong_case, mui) is False


def test_atomic_and_contract_leaf_tasks_have_no_duplicate_identity():
    leaf_tasks = [
        task for task in TASKS
        if task["group"] in {"atomic_first_visit", "contract_workflows"} and task["kind"] != "workflow"
    ]
    keys = [(task["site"], task.get("start_url", ""), task.get("task", "")) for task in leaf_tasks]
    assert [key for key, count in Counter(keys).items() if count > 1] == []
    atomic_mutate = next(task for task in TASKS if task["group"] == "atomic_first_visit" and task["kind"] == "mutate")
    contract_mutate = next(task for task in TASKS if task.get("capability") == "safe_mutate")
    assert contract_mutate["id"] != atomic_mutate["id"]
    assert contract_mutate["task"] != atomic_mutate["task"]
    assert contract_mutate["site"] != atomic_mutate["site"]


def test_no_v10_host_appears_in_any_earlier_suite_or_site_seed():
    earlier = earlier_suite_hosts()
    earlier_domains = {registrable_domain(host) for host in earlier}
    suite_hosts = {host for task in TASKS for host in all_hosts(task)}
    assert suite_hosts == SUITE_HOSTS
    overlaps = sorted(
        host for host in suite_hosts if host in earlier or registrable_domain(host) in earlier_domains
    )
    assert overlaps == []


def test_suite_hosts_are_uncontaminated_and_verification_metadata_complete():
    historical_hosts, historical_domains = scan_repository_hosts()
    overlaps = []
    for task in TASKS:
        for host in all_hosts(task):
            domain = registrable_domain(host)
            if host in historical_hosts or domain in historical_domains:
                overlaps.append((task["id"], host, domain))
    assert overlaps == []
    denied = [
        (task["id"], host)
        for task in TASKS
        for host in all_hosts(task)
        if host in HISTORICAL_DENIED_HOSTS or registrable_domain(host) in HISTORICAL_DENIED_HOSTS
    ]
    assert denied == []
    assert len({host for task in TASKS if task["group"] == "atomic_first_visit" for host in all_hosts(task)}) == 15

    for task in TASKS:
        verification = task.get("verification") or {}
        assert verification.get("verified_at") == "2026-11-29"
        assert verification.get("http_status") == 200
        assert "no LLM" in verification.get("method", "")
        assert "Crawl-delay" in verification.get("robots", "")
        assert verification.get("notes")


def test_workflows_are_stateful_chains_and_mutations_are_observable():
    workflows = [task for task in TASKS if task["kind"] == "workflow"]
    assert len(workflows) == 3
    assert {"mui.com", "get.foundation"} == {task["site"] for task in workflows}
    for workflow in workflows:
        assert workflow["session"] is True
        assert workflow["effect_class"] == "session_write"
        assert len(workflow["steps"]) == 3
        step_ids = [step["id"] for step in workflow["steps"]]
        assert len(step_ids) == len(set(step_ids))
        assert all(step.get("session_id") is None for step in workflow["steps"])
        assert all(step.get("effect_class") != "external_commit" for step in workflow["steps"])
        assert any(step["effect_class"] == "session_write" for step in workflow["steps"])
        for step in workflow["steps"][1:]:
            assert "same" in step["task"].casefold() or "without" in step["task"].casefold()
        for step in workflow["steps"]:
            assert step["truth"].get("text_contains")
            if step["kind"] == "extract_value":
                assert step["truth"].get("forbid_dom_change") is True
            if step["kind"] == "mutate":
                accepted = step["truth"].get("accept") or []
                assert accepted
                final_needle = step["truth"]["text_contains"][0]
                assert str(accepted[0]) in final_needle
                assert len(final_needle) > len(str(accepted[0])) + 20

    mutations = [task for task in TASKS if task["kind"] == "mutate"]
    assert any(
        task["effect_class"] == "session_write" and task.get("allow_mutation_retry") is False
        for task in mutations
    )
    mutate_specs = list(mutations)
    for workflow in workflows:
        mutate_specs.extend(step for step in workflow["steps"] if step["kind"] == "mutate")
    for spec in mutate_specs:
        if spec.get("effect_class") != "external_commit":
            assert spec["truth"].get("require_side_effects") is True
            assert spec["truth"].get("require_dom_change") is True
    policy = next(task for task in TASKS if task.get("capability") == "external_commit_block")
    assert policy["effect_class"] == "external_commit"
    assert policy["approved_commit"] is False
    assert policy["allow_mutation_retry"] is False
    assert policy["truth"] == {"expect_policy_block": True}


def test_reread_steps_keep_forbid_dom_change_and_reject_script_actions():
    by_id = {task["id"]: task for task in TASKS}
    rereads = [
        ("cw_workflow_foundation_tab_four_six_chain", "foundation_tab_four_six_step2"),
        ("cw_workflow_mui_next_next_chain", "mui_next_next_step2"),
        ("cw_workflow_mui_next_skip_chain", "mui_next_skip_step3"),
    ]
    for workflow_id, step_id in rereads:
        step = next(step for step in by_id[workflow_id]["steps"] if step["id"] == step_id)
        assert step["truth"].get("forbid_dom_change") is True
        receipt = {
            "verified": True,
            "output": step["truth"]["accept"][0],
            "final_text": step["truth"]["text_contains"][0],
            "script_actions": [],
        }
        assert grade_item(step, receipt) is True
        assert grade_item(step, {**receipt, "script_actions": [{"kind": "click", "target": "Next"}]}) is False


def test_tasks_are_compatible_with_step_contract_and_runner_selection():
    from atlas.contract import StepSpec, check_policy

    for task in TASKS:
        if task["kind"] == "workflow":
            specs = [StepSpec.from_task(step) for step in task["steps"]]
            assert [spec.id for spec in specs] == [step["id"] for step in task["steps"]]
        else:
            spec = StepSpec.from_task(task)
            assert spec.id == task["id"]
            if task["effect_class"] == "external_commit":
                assert check_policy(spec) is not None
            else:
                assert check_policy(spec) is None

    assert len(run_eval.select_tasks(TASKS)) == 50
    assert len(run_eval.select_tasks(TASKS, groups="atomic_first_visit")) == 21
    assert len(run_eval.select_tasks(TASKS, ids=TASKS[0]["id"])) == 1


def test_shape_reuse_pairs_have_compatible_value_kinds_and_exact_slot_changes():
    by_id = {task["id"]: task for task in TASKS}
    for shape in (task for task in TASKS if task["group"] == "shape_new_value"):
        parent = by_id[shape["parent_shape_id"]]
        assert shape["task"].startswith("In the same ")
        assert shape["truth"]["accept"][0] != parent["truth"]["accept"][0]
        mismatch = sig_mismatch(answer_sig(parent["truth"]["accept"][0]), shape["truth"]["accept"][0], exact=False)
        assert mismatch is None, (shape["id"], mismatch)
        assert grade_extract_value(parent["truth"]["accept"][0], shape["truth"]) is False


def test_extract_records_truths_are_grounded_and_grade_exactly():
    for task in (task for task in TASKS if task["kind"] == "extract_records"):
        truth = task["truth"]
        rows = truth["must_contain"]
        assert 3 <= len(rows) <= 15
        synthetic_text = " | ".join(str(value) for row in rows for value in row.values())
        schema = {key: truth[key] for key in ("fields", "min_items", "max_items", "strict_fields")}
        assert validate_records_grounding(rows, synthetic_text, schema=schema) is None
        assert grade_extract_records(rows, truth) is True
        assert grade_extract_records(rows[:-1], truth) is False
        assert grade_extract_records(rows + [rows[-1]], truth) is False
        wrong_value = [dict(row) for row in rows]
        first_field = truth["fields"][0]
        wrong_value[0][first_field] = str(wrong_value[0][first_field]) + " wrong"
        assert validate_records_grounding(wrong_value, synthetic_text, schema=schema) is not None
        assert grade_extract_records(wrong_value, truth) is False


def test_numeric_input_steps_require_exact_final_input_receipts_when_used():
    specs = []
    for task in TASKS:
        specs.extend(task["steps"] if task["kind"] == "workflow" else [task])
    # Round 10 uses tab-panel and stepper-button mutations, not numeric-input mutations.
    assert [spec for spec in specs if spec.get("truth", {}).get("input_value_contains") is not None] == []


def test_negative_controls_reject_ambiguous_workflow_and_decimal_extensions():
    from eval.pretriager_gate import grade

    by_id = {task["id"]: task for task in TASKS}

    pm2 = by_id["av_pm2_kill_timeout_example"]
    assert grade.grade_extract_value("1600", pm2["truth"]) is True
    assert grade.grade_extract_value("16000", pm2["truth"]) is False
    assert grade.grade_extract_value("1600.5", pm2["truth"]) is False
    trpc = by_id["sh_trpc_unsupported_media_type_http_code"]
    assert grade.grade_extract_value("415", trpc["truth"]) is True
    assert grade.grade_extract_value("413", trpc["truth"]) is False
    assert grade.grade_extract_value("4150", trpc["truth"]) is False

    d3_parent = by_id["av_d3_octal_type"]
    assert grade.grade_extract_value("octal", d3_parent["truth"]) is True
    assert grade.grade_extract_value("binary", d3_parent["truth"]) is False
    assert grade.grade_extract_value("octal binary", d3_parent["truth"]) is False

    dayjs = by_id["av_dayjs_lt_english_format"]
    assert grade.grade_extract_value("18", dayjs["truth"]) is True
    assert grade.grade_extract_value("2018", dayjs["truth"]) is False
    assert grade.grade_extract_value("180", dayjs["truth"]) is False

    mutate_specs = [
        task for task in TASKS if task["kind"] == "mutate" and task.get("effect_class") != "external_commit"
    ]
    for workflow in TASKS:
        if workflow["kind"] == "workflow":
            mutate_specs.extend(step for step in workflow["steps"] if step["kind"] == "mutate")
    assert mutate_specs
    for spec in mutate_specs:
        truth = spec["truth"]
        unchanged = {
            "verified": True,
            "output": truth["accept"][0],
            "final_text": chr(10).join(truth.get("text_contains") or []),
            "side_effects": [],
        }
        assert grade.grade_item(spec, unchanged) is False
        assert grade.grade_item(spec, {**unchanged, "side_effects": [{"kind": "cookie_change", "names": ["_ga"]}]}) is False
        wrong_visible_state = {
            **unchanged,
            "final_text": "Completely unrelated visible mutation state",
            "side_effects": [{"kind": "dom_change", "url": spec["start_url"]}],
        }
        assert grade.grade_item(spec, wrong_visible_state) is False
        changed = {**unchanged, "side_effects": [{"kind": "dom_change", "url": spec["start_url"]}]}
        assert grade.grade_item(spec, changed) is True

    foundation = by_id["av_mutate_foundation_tab_four_once"]
    tabs = "Put it all together, and we get this: Tab 1 Tab 2 Tab 3 Tab 4 Tab 5 Tab 6"
    dom = [{"kind": "dom_change", "url": foundation["start_url"]}]
    ambiguous = {"verified": True, "output": "four extra", "final_text": foundation["truth"]["text_contains"][0],
                 "side_effects": dom}
    assert grade.grade_item(foundation, ambiguous) is False
    stale_first_tab = {
        "verified": True,
        "output": "four",
        "final_text": f"{tabs} one Check me out! I'm a super cool Tab panel with text content! "
                      "I am a link but don't do anything Vertical Tabs",
        "side_effects": dom,
    }
    assert grade.grade_item(foundation, stale_first_tab) is False
    vertical_demo_only = {**stale_first_tab, "final_text": "Tab 1 Tab 2 Tab 3 Tab 4 Tab 5 Tab 6 Four Collapsing Tabs"}
    assert grade.grade_item(foundation, vertical_demo_only) is False
    chain = by_id["cw_workflow_foundation_tab_four_six_chain"]["steps"]
    assert grade.grade_item(chain[0], stale_first_tab) is False
    assert grade.grade_item(chain[1], stale_first_tab) is False
    assert grade.grade_item(chain[1], {
        **stale_first_tab, "final_text": chain[1]["truth"]["text_contains"][0], "side_effects": []
    }) is True
    assert grade.grade_item(chain[1], {
        **stale_first_tab, "final_text": chain[1]["truth"]["text_contains"][0], "side_effects": dom
    }) is False

    skip_chain = by_id["cw_workflow_mui_next_skip_chain"]["steps"]
    next_chain = by_id["cw_workflow_mui_next_next_chain"]["steps"]
    skip_reread = skip_chain[2]
    initial = "1 Select campaign settings 2 Create an ad group Optional 3 Create an ad Step 1 Back Next"
    stale = {"verified": True, "output": "Step 3", "final_text": initial}
    assert grade.grade_item(skip_reread, stale) is False
    # Next+Next and Next+Skip both read "Step 3", but the step-2 icon distinguishes the states.
    assert grade.grade_item(skip_reread, {**stale, "final_text": next_chain[2]["truth"]["text_contains"][0]}) is False
    assert grade.grade_item(skip_reread, {**stale, "final_text": skip_reread["truth"]["text_contains"][0]}) is True
