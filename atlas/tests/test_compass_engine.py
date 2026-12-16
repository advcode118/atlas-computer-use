import json
import threading
import time

import pytest

from atlas import store
from atlas.contract import FINAL_TEXT_EXPORT_CHARS, ExecutionReceipt, output_contract_key
from atlas.compass import run as compass_run
from atlas.compass.engine import CompassEngine, triage
from atlas.compass.models import receipt_public_dict


@pytest.fixture
def isolated_store(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB", tmp_path / "atlas.db")
    monkeypatch.setattr(store, "DB_URL", None)
    return tmp_path


def receipt(spec, output=None, *, status="ok", verified=True, url=None, text=None, actions=None, errors=None):
    return ExecutionReceipt(
        task_id=spec.id,
        site=(spec.site or "") + ("#" + spec.auth_state if getattr(spec, "auth_state", None) and getattr(spec, "auth_state", None) != "anon" else ""),
        task_kind=spec.task_kind,
        effect_class=spec.effect_class,
        status=status,
        verified=verified,
        output=output if status == "ok" else None,
        output_type="dict" if isinstance(output, dict) else ("records" if isinstance(output, list) else ("str" if output is not None else "none")),
        final_url=url or spec.start_url,
        final_text=text if text is not None else (str(output) if output is not None else ""),
        session_id=spec.session_id,
        script_actions=list(actions or []),
        errors=list(errors or ([] if status == "ok" else ["leaf failed"])),
        evidence={"requests": [{"method": "GET", "url": url or spec.start_url or ""}]},
    )


def planner(responses):
    state = {"i": 0, "prompts": []}

    def complete(model, system, prompt, json_schema=None, timeout_s=180):
        state["prompts"].append(prompt)
        idx = min(state["i"], len(responses) - 1)
        state["i"] += 1
        return {"json": responses[idx], "text": "", "usd": 0.0, "latency_s": 0.0,
                "provider": "fake", "billing_mode": "test", "model": "fake"}

    complete.state = state
    return complete


def test_legacy_triager_names_and_model_keyword_remain_compatible():
    import atlas.triager as legacy  # noqa: PLC0415

    assert legacy.TriagerEngine is CompassEngine
    assert legacy.TriagerAction is not None
    assert legacy.TriagerResult is not None
    assert compass_run is triage
    engine = CompassEngine(
        triager_model="legacy-planner",
        complete=lambda *args, **kwargs: None,
        solve_step=lambda *args, **kwargs: None,
    )
    assert engine.compass_model == "legacy-planner"


def test_plan_execute_compute_finish_in_one_dependency_batch():
    plan = {"actions": [
        {"type": "run_step", "id": "read", "task": "read the two values", "site": "one.test",
         "start_url": "http://one.test/", "task_kind": "extract_value"},
        {"type": "compute", "id": "diff", "expression": "round(v['a'] - v['b'], 2)",
         "inputs": {"v": "@read.output"}, "depends_on": ["read"]},
        {"type": "finish", "id": "done", "result": {"diff": "@diff", "source": "@read.output"},
         "depends_on": ["diff"], "sources": ["read", "diff"]},
    ]}
    seen = []

    def solve(spec, model, **kwargs):
        seen.append((spec.id, spec.task))
        return receipt(spec, {"a": 5.5, "b": 2.25})

    result = triage("compute a difference", complete=planner([plan]), solve_step=solve, max_turns=2)
    assert result.status == "completed"
    assert result.result["diff"] == 3.25
    assert result.result["source"] == {"a": 5.5, "b": 2.25}
    assert [x[0] for x in seen] == ["read"]
    assert result.receipts[0]["ok"] is True
    assert result.receipts[0]["verified"] is True
    assert result.receipts[0]["final_url"] == "http://one.test/"


def test_dependent_step_receives_verified_output_in_next_planning_turn():
    first = {"actions": [{"type": "run_step", "id": "find", "task": "find the item",
                          "site": "one.test", "start_url": "http://one.test/"}]}
    second = {"actions": [{"type": "run_step", "id": "detail", "task": "open {{find.output}} and read it",
                           "site": "one.test", "start_url": "http://one.test/item", "depends_on": ["find"]}]}
    third = {"actions": [{"type": "finish", "id": "done", "result": {"answer": "@detail.output"},
                          "depends_on": ["detail"], "sources": ["detail"]}]}
    tasks = []

    def solve(spec, model, **kwargs):
        tasks.append(spec.task)
        return receipt(spec, "target-slug" if spec.id == "find" else "verified detail")

    result = triage("chain two lookups", complete=planner([first, second, third]), solve_step=solve, max_turns=4)
    assert result.status == "completed"
    assert result.result == {"answer": "verified detail"}
    assert tasks[1] == "open target-slug and read it"


def test_independent_read_only_steps_on_different_hosts_run_in_parallel():
    plan = {"actions": [
        {"type": "run_step", "id": "a", "task": "read a", "site": "a.test", "start_url": "http://a.test/"},
        {"type": "run_step", "id": "b", "task": "read b", "site": "b.test", "start_url": "http://b.test/"},
        {"type": "finish", "id": "done", "result": {"a": "@a.output", "b": "@b.output"},
         "depends_on": ["a", "b"], "sources": ["a", "b"]},
    ]}
    thread_names = []
    lock = threading.Lock()

    def solve(spec, model, **kwargs):
        with lock:
            thread_names.append(threading.current_thread().name)
        time.sleep(0.05)
        return receipt(spec, spec.id)

    result = triage("compare two sites", complete=planner([plan]), solve_step=solve, max_parallel=2)
    assert result.status == "completed"
    assert result.result == {"a": "a", "b": "b"}
    assert len(set(thread_names)) == 2


def test_finish_without_verified_receipt_is_converted_to_abstention():
    plan = {"actions": [{"type": "finish", "id": "done", "result": {"made_up": 1}}]}
    result = triage("answer something", complete=planner([plan]), solve_step=lambda s, m, **k: receipt(s, 1))
    assert result.status == "abstained"
    assert "no successful verified leaf receipt" in result.reason


def test_failed_leaf_then_planner_can_abstain_without_fabricating():
    first = {"actions": [{"type": "run_step", "id": "missing", "task": "find a nonexistent value",
                          "site": "one.test", "start_url": "http://one.test/"}]}
    second = {"actions": [{"type": "abstain", "id": "stop", "result": {"found": False},
                           "reason": "not found in verified evidence"}]}

    def solve(spec, model, **kwargs):
        return receipt(spec, status="abstained", verified=False, errors=["not found"])

    result = triage("find a nonexistent value", complete=planner([first, second]), solve_step=solve, max_turns=3)
    assert result.status == "abstained"
    assert result.result is None
    assert result.receipts[0]["status"] == "abstained"


def test_goal_level_external_commit_requires_approval_before_any_planner_or_leaf_call():
    def forbidden_complete(*args, **kwargs):
        raise AssertionError("planner should not run")

    def forbidden_solve(*args, **kwargs):
        raise AssertionError("leaf should not run")

    result = triage("buy this item and submit the purchase", complete=forbidden_complete,
                    solve_step=forbidden_solve, commit_approved=False)
    assert result.status == "approval_required"
    assert "external-commit" in result.reason
    assert result.planner_calls == 0
    assert result.receipts == []


def test_step_level_external_commit_is_blocked_even_if_planner_mislabels_it():
    plan = {"actions": [{"type": "run_step", "id": "pay", "task": "submit the payment and complete the purchase",
                         "site": "shop.test", "start_url": "http://shop.test/",
                         "task_kind": "mutate", "effect_class": "read_only"}]}
    calls = []

    def solve(spec, model, **kwargs):
        calls.append(spec)
        return receipt(spec)

    result = triage("continue the neutral workflow", complete=planner([plan]), solve_step=solve)
    assert result.status == "approval_required"
    assert calls == []
    assert result.traces[0]["status"] == "blocked_policy"


def test_failed_mutation_triggers_action_free_reread_and_exact_repeat_is_refused():
    first = {"actions": [{"type": "run_step", "id": "mut", "task": "set the quantity to 2",
                          "site": "shop.test", "start_url": "http://shop.test/cart",
                          "task_kind": "mutate", "effect_class": "session_write", "session": "cart"}]}
    second = {"actions": [{"type": "run_step", "id": "mut-again", "task": "set the quantity to 2",
                           "site": "shop.test", "start_url": "http://shop.test/cart",
                           "task_kind": "mutate", "effect_class": "session_write", "session": "cart"}]}
    third = {"actions": [{"type": "abstain", "id": "stop", "result": {"found": False}, "reason": "mutation failed"}]}
    calls = []

    def solve(spec, model, **kwargs):
        calls.append(spec)
        if spec.id == "mut":
            return receipt(spec, status="failed", verified=False, errors=["write failed"])
        return receipt(spec, {"state": "quantity remains 1"}, actions=[])

    result = triage("change a cart value", complete=planner([first, second, third]), solve_step=solve, max_turns=4,
                    granted_hosts=["shop.test"])
    assert result.status in ("abstained", "not_found")
    ids = [s.id for s in calls]
    assert ids[0] == "mut"
    assert len(ids) == 2, "the exact failed mutation must not be blindly reissued; only the reread may run"
    assert "reread" in ids[1]
    assert calls[1].session_id == calls[0].session_id
    repeat = next(t for t in result.traces if t["action_id"] == "mut-again")
    assert repeat["status"] == "skipped"
    assert "single-shot" in repeat["error"]


def test_host_guard_rejects_offsite_start_url_before_leaf_execution():
    plan = {"actions": [{"type": "run_step", "id": "bad", "task": "read", "site": "one.test",
                         "start_url": "http://two.test/"}]}
    calls = []
    result = triage("read", complete=planner([plan]), solve_step=lambda s, m, **k: calls.append(s))
    assert result.status == "abstained"
    assert result.reason == "no progress"
    assert calls == []
    assert "does not match" in result.traces[0]["error"]


def test_compute_action_failure_is_visible_and_blocks_dependents():
    plan = {"actions": [
        {"type": "compute", "id": "bad", "expression": "__import__('os')", "inputs": {}},
        {"type": "compute", "id": "after", "expression": "1+1", "inputs": {}, "depends_on": ["bad"]},
    ]}
    result = triage("compute", complete=planner([plan]), solve_step=lambda s, m, **k: receipt(s, 1))
    assert result.status == "abstained"
    assert result.reason == "no progress"
    statuses = {t["action_id"]: t["status"] for t in result.traces}
    assert statuses["bad"] == "failed"
    assert statuses["after"] == "skipped"


def test_one_shot_turn_one_batch_finishes_with_one_planner_call():
    plan = {"actions": [
        {"type": "run_step", "id": "read", "task": "read the value", "site": "one.test",
         "start_url": "http://one.test/", "task_kind": "extract_value",
         "output_schema": {"value": "str"}},
        {"type": "compute", "id": "calc", "expression": "v['value']",
         "inputs": {"v": "@read.output"}, "depends_on": ["read"]},
        {"type": "finish", "id": "done", "result": {"answer": "@calc.output"},
         "depends_on": ["calc"], "sources": ["read", "calc"]},
    ]}
    fake = planner([plan])
    result = triage("read and return the value", complete=fake,
                    solve_step=lambda spec, model, **kw: receipt(spec, {"value": "verified"}), max_turns=3)
    assert result.status == "completed", result.reason
    assert result.result == {"answer": "verified"}
    assert len(fake.state["prompts"]) == 1


def test_failed_speculative_turn_one_compute_continues_with_leaf_receipt():
    first = {"actions": [
        {"type": "run_step", "id": "read", "task": "read values", "site": "one.test",
         "start_url": "http://one.test/", "task_kind": "extract_value"},
        {"type": "compute", "id": "badcalc", "expression": "v['wrong']",
         "inputs": {"v": "@read.output"}, "depends_on": ["read"]},
        {"type": "finish", "id": "early", "result": {"answer": "@badcalc.output"},
         "depends_on": ["badcalc"], "sources": ["read", "badcalc"]},
    ]}
    second = {"actions": [
        {"type": "compute", "id": "goodcalc", "expression": "v['a']",
         "inputs": {"v": "@read.output"}, "depends_on": ["read"]},
        {"type": "finish", "id": "done", "result": {"answer": "@goodcalc.output"},
         "depends_on": ["goodcalc"], "sources": ["read", "goodcalc"]},
    ]}
    calls = []
    fake = planner([first, second])

    def solve(spec, model, **kwargs):
        calls.append(spec.id)
        return receipt(spec, {"a": 7})

    result = triage("compute value", complete=fake, solve_step=solve, max_turns=4)
    assert result.status == "completed", result.reason
    assert result.result == {"answer": 7}
    assert result.planner_calls == 2
    assert calls == ["read"]
    statuses = {trace["action_id"]: trace["status"] for trace in result.traces}
    assert statuses["badcalc"] == "failed"
    assert statuses["early"] == "failed"
    assert "@read.output" in fake.state["prompts"][-1]


def test_planner_prompt_documents_one_shot_batching_absence_finish_and_where_operators():
    from atlas.compass.engine import PLANNER_SYSTEM

    assert "One-shot batching for speed" in PLANNER_SYSTEM
    assert "SAME Turn 1 batch" in PLANNER_SYSTEM
    assert "finish` (NOT `abstain`)" in PLANNER_SYSTEM
    for operator in ("startswith", "endswith", "contains", "in", "not_in", "regex"):
        assert f"`{operator}`" in PLANNER_SYSTEM


def _overlap_solver():
    lock = threading.Lock()
    state = {"active": 0, "max_active": 0, "calls": []}

    def solve(spec, model, **kwargs):
        with lock:
            state["calls"].append(spec.id)
            state["active"] += 1
            state["max_active"] = max(state["max_active"], state["active"])
        try:
            time.sleep(0.04)
            return receipt(spec, spec.id)
        finally:
            with lock:
                state["active"] -= 1

    return solve, state


def _parallel_read_plan(first_url, second_url, *, second_effect="read_only", second_session=None):
    second = {"type": "run_step", "id": "b", "task": "read b", "site": "same.test",
              "start_url": second_url, "task_kind": "extract_value", "effect_class": second_effect}
    if second_session:
        second["session"] = second_session
    return {"actions": [
        {"type": "run_step", "id": "a", "task": "read a", "site": "same.test",
         "start_url": first_url, "task_kind": "extract_value", "effect_class": "read_only"},
        second,
        {"type": "finish", "id": "done", "result": {"a": "@a.output", "b": "@b.output"},
         "depends_on": ["a", "b"], "sources": ["a", "b"]},
    ]}


def test_same_host_read_only_steps_with_distinct_urls_run_in_parallel():
    plan = _parallel_read_plan("http://same.test/3.8.0/", "http://same.test/3.9.0/")
    solve, state = _overlap_solver()
    result = triage("compare two same-host pages", complete=planner([plan]), solve_step=solve, max_parallel=2)
    assert result.status == "completed", result.reason
    assert state["max_active"] == 2


def test_same_host_read_only_steps_with_same_url_but_distinct_requests_run_in_parallel():
    plan = _parallel_read_plan("http://same.test/3.8.0/", "http://same.test/3.8.0/")
    solve, state = _overlap_solver()
    result = triage("read two different tables on one page", complete=planner([plan]), solve_step=solve, max_parallel=2)
    assert result.status == "completed", result.reason
    assert state["max_active"] == 2


def test_exact_duplicate_read_only_steps_with_same_url_stay_sequential():
    plan = _parallel_read_plan("http://same.test/3.8.0/", "http://same.test/3.8.0/")
    plan["actions"][1]["task"] = "read a"
    solve, state = _overlap_solver()
    result = triage("compare duplicate reads", complete=planner([plan]), solve_step=solve, max_parallel=2)
    assert result.status == "completed", result.reason
    assert state["max_active"] == 1


def test_mutating_and_sessioned_same_host_steps_stay_sequential():
    mutating_plan = _parallel_read_plan(
        "http://same.test/3.8.0/", "http://same.test/3.9.0/", second_effect="session_write")
    solve, state = _overlap_solver()
    result = triage("update same.test draft state", complete=planner([mutating_plan]), solve_step=solve,
                    max_parallel=2, granted_hosts=["same.test"])
    assert result.status == "completed", result.reason
    assert state["max_active"] == 1

    sessioned_plan = _parallel_read_plan(
        "http://same.test/3.8.0/", "http://same.test/3.9.0/", second_session="account")
    solve, state = _overlap_solver()
    result = triage("compare two same-host pages", complete=planner([sessioned_plan]), solve_step=solve, max_parallel=2)
    assert result.status == "completed", result.reason
    assert state["max_active"] == 1


def test_receipt_public_dict_preserves_final_text_to_contract_export_cap():
    class Spec:
        id = "read"
        site = "one.test"
        task_kind = "extract_value"
        effect_class = "read_only"
        start_url = "http://one.test/"
        session_id = None
        auth_state = None

    answer = "late-answer-token"
    final_text = "x" * 29401 + answer
    final_text += "y" * (FINAL_TEXT_EXPORT_CHARS + 500 - len(final_text))

    public = receipt_public_dict(receipt(Spec(), "output", text=final_text))

    assert len(public["page_text_excerpt"]) == FINAL_TEXT_EXPORT_CHARS
    assert public["page_text_excerpt"][29401:29401 + len(answer)] == answer
    assert public["page_excerpt"][29401:29401 + len(answer)] == answer


def test_create_action_plan_cache_filters_demoted_fixed_params_for_warm_replay(isolated_store, tmp_path):
    class Registry:
        def inspect_site(self, host, refresh=False):
            return type("Report", (), {
                "host": host,
                "error": None,
                "base_url": f"http://{host}/",
                "to_dict": lambda self: {"host": host, "mapped": True},
            })()

        def ensure_map(self, host, start_url=None, stale=False, **kwargs):
            return {"site": host, "version": 1}, {"mapped": True, "cached": True, "cost": 0.0, "error": None}

    params = {"filename": "busybox-1.0.tar.bz2", "start_url": "http://new.test/downloads/"}

    def solve(spec, model, **kwargs):
        if not getattr(spec, "forced_params", None):
            script = tmp_path / "created_fixed_params.py"
            script.write_text("def run(page, params):\n    return params\n", encoding="utf-8")
            contract = {"task_kind": spec.task_kind, "effect_class": spec.effect_class, "start_url": spec.start_url}
            key = store.save_shape(spec.site, "read the fixed archive row", None, {}, str(script),
                                   {"kind": "str"}, spec.task, fixed=params, step_contract=contract)
            assert key is not None
            store.index_task(
                spec.site, spec.task, key, params, {"kind": "str", "_start_url": spec.start_url},
                contract_key=output_contract_key(spec), start_url=spec.start_url or "")
        return receipt(spec, "created")

    goal = "make a reusable archive-row action and report its answer"
    create = {"actions": [
        {"type": "create_action", "id": "make", "site": "new.test", "start_url": params["start_url"],
         "task": "read the archive row for busybox-1.0.tar.bz2", "task_kind": "extract_value", "params": params},
        {"type": "finish", "id": "done", "result": {"answer": "@make.output"},
         "depends_on": ["make"], "sources": ["make"]},
    ]}
    first = triage(goal, complete=planner([create]), solve_step=solve, registry=Registry())
    assert first.status == "completed", first.reason
    make_receipt = next(row["receipt"] for row in first.traces if row["action_id"] == "make")
    assert make_receipt["reuse_tier"] == "action_created"

    cache_files = list((isolated_store / "compass-plan-cache").rglob("*.json"))
    assert cache_files
    stored_actions = [action for path in cache_files for action in json.loads(path.read_text(encoding="utf-8"))["actions"]]
    stored = next(action for action in stored_actions if action.get("id") == "make")
    assert stored["type"] == "call_action"
    assert stored["action_id"].startswith("new.test:")
    assert stored["params"] == {}

    def forbidden_planner(*args, **kwargs):
        raise AssertionError("warm replay must not need planner repair")

    second = triage(goal, complete=forbidden_planner, solve_step=solve, registry=Registry())
    assert second.status == "completed", second.reason
    assert second.result == {"answer": "created"}
    assert second.planner_calls == 0
    assert second.metadata["plan_reuse"] == "hit"


def test_grounded_absence_dict_with_null_fields_passes_finish():
    expression = (
        '{"found": len(where(rows, "version", "==", target)) > 0, '
        '"filename": None, "date": None, "size_text": None}'
    )
    plan = {"actions": [
        {"type": "run_step", "id": "read", "task": "extract every version row from the exhaustive releases index",
         "site": "curl.test", "start_url": "http://curl.test/releases", "task_kind": "extract_records"},
        {"type": "compute", "id": "calc", "expression": expression,
         "inputs": {"rows": "@read.output", "target": "99.0.0"}, "depends_on": ["read"]},
        {"type": "finish", "id": "done",
         "result": {"found": "@calc.output.found", "filename": "@calc.output.filename",
                    "date": "@calc.output.date", "size_text": "@calc.output.size_text"},
         "depends_on": ["calc"], "sources": ["read", "calc"]},
    ]}
    goal = "Check curl version 99.0.0 and report its release date if listed, or abstain and confirm it does not exist."
    result = triage(
        goal,
        complete=planner([plan]),
        solve_step=lambda spec, model, **kw: receipt(spec, [{"version": "8.0.0", "date": "2024-01-01"}]),
        plan_reuse=False,
        max_finish_repairs=0,
    )
    assert result.status == "completed", result.reason
    assert result.result == {"found": False, "filename": None, "date": None, "size_text": None}


def test_busybox_exact_file_absence_accepts_target_url_membership_and_grounded_note():
    target_url = "https://www.busybox.net/downloads/busybox-99.0.0.tar.bz2"
    matches = f'where(rows, "href", "==", "{target_url}")'
    expression = (
        '{"found": len(' + matches + ') > 0, '
        '"file_name": "busybox-99.0.0.tar.bz2" if len(' + matches + ') > 0 else None, '
        '"last_modified": None, "first_busybox_file": rows[0]["href"], '
        '"evidence_note": f"archive target present; first row is {rows[0][\'href\']}" '
        'if len(' + matches + ') > 0 '
        'else f"archive target absent; first row is {rows[0][\'href\']}"}'
    )
    plan = {"actions": [
        {"type": "run_step", "id": "read", "task": "extract every file row from the exhaustive downloads index",
         "site": "www.busybox.net", "start_url": "https://www.busybox.net/downloads/", "task_kind": "extract_records"},
        {"type": "compute", "id": "calc", "expression": expression,
         "inputs": {"rows": "@read.output"}, "depends_on": ["read"]},
        {"type": "finish", "id": "done", "result": "@calc.output",
         "depends_on": ["calc"], "sources": ["read", "calc"]},
    ]}
    goal = (
        "On www.busybox.net, inspect /downloads/ and determine whether exact file busybox-99.0.0.tar.bz2 exists. "
        "Return completed structured JSON even for absence; do not substitute versions or fabricate metadata. "
        "Copy the first busybox file row in default listing order (starting with 'busybox-'). Return JSON keys: "
        "found (boolean), file_name (string or null), last_modified (string or null), first_busybox_file (string), "
        "evidence_note (state whether the archive target is present or absent and cite the first row). Return only these keys."
    )
    rows = [{"href": "https://www.busybox.net/downloads/busybox-0.60.3.tar.bz2", "last_modified": "2002-04-27"}]
    result = triage(goal, complete=planner([plan]), solve_step=lambda spec, model, **kw: receipt(spec, rows),
                    plan_reuse=False, max_finish_repairs=0)
    assert result.status == "completed", result.reason
    assert result.result["found"] is False
    assert result.result["file_name"] is None
    assert result.result["evidence_note"].startswith("archive target absent;")
    assert rows[0]["href"] in result.result["evidence_note"]
