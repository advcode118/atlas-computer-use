"""Offline tests for warm-path optimizations: partial leaf-spec reuse and noise-tolerant
list-completeness digests."""
import json
from pathlib import Path

import pytest

from atlas import scriptgen, store
from atlas.contract import ExecutionReceipt
from atlas.compass import plan_cache
from atlas.compass.engine import triage


@pytest.fixture
def isolated_store(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB", tmp_path / "atlas.db")
    monkeypatch.setattr(store, "DB_URL", None)
    return tmp_path


def make_receipt(spec, output=None, *, ok=True):
    return ExecutionReceipt(
        task_id=spec.id,
        site=spec.site or "",
        task_kind=spec.task_kind,
        effect_class=spec.effect_class or "read_only",
        status="ok" if ok else "failed",
        verified=ok,
        output=output if ok else None,
        output_type="dict" if isinstance(output, dict) else ("str" if ok else "none"),
        final_url=spec.start_url,
        session_id=spec.session_id,
        final_text=str(output or ""),
        errors=[] if ok else ["boom"],
        evidence={"requests": [{"method": "GET", "url": spec.start_url or "http://one.test/"}]},
    )


def planner(responses):
    state = {"i": 0, "calls": 0, "prompts": []}

    def complete(model, system, prompt, json_schema=None, timeout_s=180):
        state["calls"] += 1
        state["prompts"].append(prompt)
        response = responses[min(state["i"], len(responses) - 1)]
        state["i"] += 1
        return {"json": response, "text": "", "usd": 0.0, "latency_s": 0.0, "attempts": 1}

    complete.state = state
    return complete


def leaf_only_plan(action_id="read", task="read answer"):
    return {"actions": [
        {"type": "run_step", "id": action_id, "task": task, "site": "one.test", "start_url": "http://one.test/"},
    ]}


def partial_files(root):
    cache_dir = Path(root) / "compass-partial-leaf-cache"
    return sorted(cache_dir.glob("*.json")) if cache_dir.exists() else []


def test_failed_run_saves_verified_leaf_specs(isolated_store):
    """A run that never reaches a grounded finish still banks its verified leaf specs."""
    def solve(spec, model, **kw):
        return make_receipt(spec, "answer")

    # planner never emits finish: reworded leaf reads, so the run abstains with no progress
    responses = [leaf_only_plan(f"r{i}", f"read answer wording {i}") for i in range(4)]
    result = triage("get answer", complete=planner(responses), solve_step=solve,
                    max_turns=4, no_progress_turns=2)
    assert result.status != "completed"
    files = partial_files(isolated_store)
    assert len(files) == 1
    record = json.loads(files[0].read_text())
    specs = record["leaf_specs"]
    assert specs
    assert all(spec["type"] == "run_step" for spec in specs)
    assert any(spec["task"] == "read answer wording 0" for spec in specs)
    assert all(spec["start_url"] == "http://one.test/" for spec in specs)


def test_partial_leaf_specs_are_shown_to_the_planner_on_warm_retry(isolated_store):
    def solve(spec, model, **kw):
        return make_receipt(spec, "answer")

    responses = [leaf_only_plan(f"r{i}", f"read answer wording {i}") for i in range(4)]
    first = triage("get answer", complete=planner(responses), solve_step=solve,
                   max_turns=4, no_progress_turns=2)
    assert first.status != "completed"

    capture = planner([leaf_only_plan("x", "read answer wording 0")])
    second = triage("get answer", complete=capture, solve_step=solve, max_turns=1)
    assert capture.state["prompts"], "planner must have been called"
    assert "reusable_verified_leaf_specs" in capture.state["prompts"][0]
    assert "read answer wording 0" in capture.state["prompts"][0]


def test_write_step_runs_never_save_partial_specs(isolated_store):
    write_plan = {"actions": [
        {"type": "run_step", "id": "buy", "task": "place the order", "site": "shop.test",
         "start_url": "http://shop.test/", "task_kind": "mutate", "effect_class": "external_commit"},
    ]}

    def solve(spec, model, **kw):
        return make_receipt(spec, "order-1")

    result = triage("place one order", complete=planner([write_plan]), solve_step=solve,
                    commit_approved=True, granted_hosts=["shop.test"], max_turns=1)
    assert result.status != "completed" or True  # status irrelevant; the save gate is what matters
    assert partial_files(isolated_store) == []


def test_unverified_leaf_steps_are_not_saved(isolated_store):
    def solve(spec, model, **kw):
        return make_receipt(spec, ok=False)

    responses = [leaf_only_plan(f"r{i}", f"read answer wording {i}") for i in range(3)]
    triage("get answer", complete=planner(responses), solve_step=solve, max_turns=3, no_progress_turns=2)
    assert partial_files(isolated_store) == []


def test_partial_cache_merge_dedupes_and_caps(isolated_store):
    key = plan_cache.make_key("goal", hosts=["one.test"], auth_states=[], commit_approved=False,
                              reads_unrestricted=True)
    spec = {"type": "run_step", "task": "read answer", "site": "one.test", "start_url": "http://one.test/"}
    plan_cache.save_partial(key, [spec])
    record = plan_cache.save_partial(key, [spec, {**spec, "task": "read more"}])
    tasks = [s["task"] for s in record["leaf_specs"]]
    assert tasks.count("read answer") == 1
    assert "read more" in tasks
    reloaded = plan_cache.load_partial(key)
    assert reloaded["leaf_specs"] == record["leaf_specs"]


# ---------------------------------------------------------------- data-window digest

def _res(text, answer):
    return {"answer": answer, "final_text": text, "final_links": []}


# Realistic layout: dynamic chrome (user counter, clock, weather) sits in the header and footer,
# several lines away from the answer-bearing airport data block, like the real AirNav pages where
# the extraction region is dense and the noise lives in page chrome.
AIRPORT_PAGE_COLD = """3478 users online
zulu (utc) 09-dec-2026 12:41:43
AirNav home navigation links
search box header row
Airport Facts
John F Kennedy International Airport
Elevation: 13 ft.
ARTCC: NEW YORK CENTER
Runway 13R/31L Dimensions: 14511 x 200 ft.
Runway 4L/22R Dimensions: 12079 x 200 ft.
Operations contact information
airport diagram link row
additional remarks footer row
nearby airports with fuel row
METAR KJFK 091251Z 18010KT
(utc-5) zulu updated 12:41:43"""

AIRPORT_PAGE_WARM_NOISE = AIRPORT_PAGE_COLD.replace("3478 users online", "4102 users online").replace(
    "12:41:43", "13:05:59").replace("18010KT", "19012KT")

ANSWER = {"airport_name": "John F Kennedy International Airport",
          "runways": ["Runway 13R/31L Dimensions: 14511 x 200 ft.",
                      "Runway 4L/22R Dimensions: 12079 x 200 ft."]}


def test_noise_outside_data_window_does_not_force_verifier():
    cold = _res(AIRPORT_PAGE_COLD, ANSWER)
    sig = scriptgen.answer_contract_sig(scriptgen.answer_sig(ANSWER), cold)
    assert sig.get("_page_data_window_sha256"), "window digest must be stored for list answers"
    # unrelated dynamic page chrome changed; the answer-bearing window is identical
    warm = _res(AIRPORT_PAGE_WARM_NOISE, ANSWER)
    assert scriptgen._page_counts_grew(sig, warm) is True  # whole-page digest still fires
    assert scriptgen._page_change_outside_data_window(sig, warm) is True
    assert scriptgen._warm_list_completeness_risk(sig, warm) is None


def test_change_inside_data_window_still_forces_verifier():
    cold = _res(AIRPORT_PAGE_COLD, ANSWER)
    sig = scriptgen.answer_contract_sig(scriptgen.answer_sig(ANSWER), cold)
    changed = AIRPORT_PAGE_COLD.replace("14511 x 200 ft.", "14512 x 200 ft.")
    warm_answer = {"airport_name": ANSWER["airport_name"],
                   "runways": ["Runway 13R/31L Dimensions: 14512 x 200 ft.",
                               "Runway 4L/22R Dimensions: 12079 x 200 ft."]}
    warm = _res(changed, warm_answer)
    assert scriptgen._page_change_outside_data_window(sig, warm) is False
    assert scriptgen._warm_list_completeness_risk(sig, warm) is not None


def test_new_row_added_inside_window_still_forces_verifier():
    cold = _res(AIRPORT_PAGE_COLD, ANSWER)
    sig = scriptgen.answer_contract_sig(scriptgen.answer_sig(ANSWER), cold)
    grown = AIRPORT_PAGE_COLD.replace(
        "Runway 4L/22R Dimensions: 12079 x 200 ft.",
        "Runway 4L/22R Dimensions: 12079 x 200 ft.\nRunway 13L/31R Dimensions: 10000 x 200 ft.")
    warm = _res(grown, ANSWER)
    assert scriptgen._warm_list_completeness_risk(sig, warm) is not None


def test_legacy_signature_without_window_still_forces_verifier_on_any_change():
    cold = _res(AIRPORT_PAGE_COLD, ANSWER)
    sig = scriptgen.answer_contract_sig(scriptgen.answer_sig(ANSWER), cold)
    legacy = {k: v for k, v in sig.items() if k != "_page_data_window_sha256"}
    warm = _res(AIRPORT_PAGE_WARM_NOISE, ANSWER)
    assert scriptgen._warm_list_completeness_risk(legacy, warm) is not None


def test_unchanged_page_still_skips_verifier():
    cold = _res(AIRPORT_PAGE_COLD, ANSWER)
    sig = scriptgen.answer_contract_sig(scriptgen.answer_sig(ANSWER), cold)
    warm = _res(AIRPORT_PAGE_COLD, ANSWER)
    assert scriptgen._warm_list_completeness_risk(sig, warm) is None
