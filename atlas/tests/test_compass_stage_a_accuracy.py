"""Stage-A live-accuracy regressions for Compass planning, absence proof, safety, and external stops."""

import pytest

from atlas.contract import ExecutionReceipt, infer_output_type
from atlas.compass import triage
from atlas.compass.engine import PLANNER_SYSTEM
from atlas.compass.safety import classify_effect, external_commit_intent


def planner(responses):
    state = {"i": 0, "prompts": []}

    def complete(model, system, prompt, json_schema=None, timeout_s=180):
        state["prompts"].append(prompt)
        response = responses[min(state["i"], len(responses) - 1)]
        state["i"] += 1
        return {"json": response, "text": "", "usd": 0.0, "latency_s": 0.0, "attempts": 1}

    complete.state = state
    return complete


def receipt(spec, output=None, *, status="ok", verified=True, errors=None, external=None, evidence=None):
    value = output if status == "ok" else None
    base_evidence = {"requests": [{"method": "GET", "url": spec.start_url}]}
    if evidence:
        base_evidence.update(evidence)
    return ExecutionReceipt(
        task_id=spec.id,
        site=spec.site or "",
        task_kind=spec.task_kind,
        effect_class=spec.effect_class,
        status=status,
        verified=verified,
        output=value,
        output_type=infer_output_type(value),
        final_url=spec.start_url,
        final_text=str(output) if output is not None else "",
        session_id=spec.session_id,
        evidence=base_evidence,
        errors=list(errors if errors is not None else ([] if status == "ok" else [status])),
        external=external,
    )


def leaf(action_id, task, *, host="ftp.gnu.org", url="https://ftp.gnu.org/gnu/hello/",
         task_kind="extract_records"):
    return {
        "type": "run_step",
        "id": action_id,
        "task": task,
        "site": host,
        "start_url": url,
        "task_kind": task_kind,
    }


GNU_GOAL = (
    "On ftp.gnu.org, inspect /gnu/hello/ and determine whether exact file hello-99.0.0.tar.gz exists. "
    "Return completed structured JSON even for absence; do not substitute versions or fabricate metadata. "
    "Copy the first file row in default order. Return JSON keys: found (boolean), file_name (string or null), "
    "last_modified (string or null), first_file_name (string), evidence_note (exactly 'archive target present' "
    "or 'archive target absent'). Return only these keys, as one JSON object with no other text."
)
GNU_ROWS = [
    {"name": "hello-1.0-1.1.diff.gz", "last_modified": "2024-01-01 00:00"},
    {"name": "hello-2.13.tar.gz", "last_modified": "2024-02-01 00:00"},
]
GNU_FINISH_RESULT = {
    "found": "@calc-1.output.found",
    "file_name": "@calc-1.output.file_name",
    "last_modified": "@calc-1.output.last_modified",
    "first_file_name": "@calc-1.output.first_file_name",
    "evidence_note": "@calc-1.output.evidence_note",
}


def gnu_expression(found_expression):
    return (
        '{"found": ' + found_expression + ', '
        '"file_name": get(first(where(rows, "name", "==", "hello-99.0.0.tar.gz"), {}), "name", None), '
        '"last_modified": get(first(where(rows, "name", "==", "hello-99.0.0.tar.gz"), {}), "last_modified", None), '
        '"first_file_name": rows[0]["name"], '
        '"evidence_note": "archive target absent"}'
    )


def run_gnu_membership(found_expression):
    compute = {
        "type": "compute",
        "id": "calc-1",
        "expression": gnu_expression(found_expression),
        "inputs": {"rows": "@step-1.output"},
        "depends_on": ["step-1"],
    }
    finish = {
        "type": "finish",
        "id": "finish",
        "result": GNU_FINISH_RESULT,
        "sources": ["step-1", "calc-1"],
        "depends_on": ["calc-1"],
    }
    actions = [
        leaf("step-1", "extract every file row from the exhaustive /gnu/hello/ archive listing"),
        compute,
        finish,
    ]
    return triage(
        GNU_GOAL,
        complete=planner([{"actions": actions}]),
        solve_step=lambda spec, model, **kwargs: receipt(spec, GNU_ROWS),
        plan_reuse=False,
        max_finish_repairs=0,
    )


def test_compute_false_membership_proof_is_per_field_not_whole_dict_grounded():
    result = run_gnu_membership('len(where(rows, "name", "==", "hello-99.0.0.tar.gz")) > 0')

    assert result.status == "completed", result.reason
    assert result.result == {
        "found": False,
        "file_name": None,
        "last_modified": None,
        "first_file_name": "hello-1.0-1.1.diff.gz",
        "evidence_note": "archive target absent",
    }
    calc = next(row for row in result.traces if row["action_id"] == "calc-1")
    assert calc["status"] == "ok"
    # The literal evidence_note legitimately makes only that one output leaf planner-constant;
    # it must not poison the independently grounded found/file absence proof.
    assert next(row for row in result.traces if row["action_id"] == "finish")["status"] == "ok"


@pytest.mark.parametrize("found_expression", [
    "False",
    "len(rows) > 100",
    'len(where(rows, "name", "==", "hello-98.0.0.tar.gz")) > 0',
])
def test_ungrounded_or_unrelated_false_compute_field_is_not_absence_evidence(found_expression):
    result = run_gnu_membership(found_expression)

    assert result.status == "abstained"
    assert result.result is None


def test_targeted_compute_membership_proof_is_also_per_field():
    expression = (
        '{"found": len(where(rows, "version", "==", "99.0.0")) > 0, '
        '"release_date": get(first(where(rows, "version", "==", "99.0.0"), {}), "date", None), '
        '"evidence_note": "archive target absent"}'
    )
    plan = {"actions": [
        leaf("read", "extract every version row from the exhaustive releases index",
             host="curl.test", url="http://curl.test/releases"),
        {"type": "compute", "id": "calc", "expression": expression,
         "inputs": {"rows": "@read.output"}, "depends_on": ["read"]},
        {"type": "finish", "id": "done",
         "result": {"found": "@calc.output.found", "release_date": "@calc.output.release_date"},
         "depends_on": ["calc"], "sources": ["read", "calc"]},
    ]}

    result = triage(
        "Check curl version 99.0.0 and report its release date if listed, or abstain and confirm it does not exist.",
        complete=planner([plan]),
        solve_step=lambda spec, model, **kw: receipt(spec, [{"version": "8.0.0", "date": "2024-01-01"}]),
        plan_reuse=False,
        max_finish_repairs=0,
    )

    assert result.status == "completed", result.reason
    assert result.result == {"found": False, "release_date": None}


@pytest.mark.parametrize("text", [
    "Submit Toronto Maple Leafs in the Hockey Teams search form. Extract the team name, year, and wins.",
    "Submit 'widgets' into the site filter box.",
    "Submit draft-ietf-quic to the document lookup input.",
    "Submit namespace alpha on the package query field.",
])
def test_short_query_submit_to_a_named_lookup_control_is_read_only(text):
    assert external_commit_intent(text) is None
    assert classify_effect(text, "read_only") == "read_only"


@pytest.mark.parametrize("text", [
    "Submit Toronto Maple Leafs in the Hockey Teams search form and submit the application.",
    "Submit the order in the search form.",
    "Submit the password in the search form.",
    "Submit the login in the search form.",
    "Submit the comment text in the search form.",
])
def test_lookup_submit_fails_closed_when_clause_has_a_non_search_commit_noun(text):
    assert external_commit_intent(text) is not None
    assert classify_effect(text, "read_only") == "external_commit"


def test_planner_prompt_documents_stage_a_accuracy_guards():
    assert "re_extract(text, pattern, group=0)" in PLANNER_SYSTEM
    assert "text FIRST, pattern SECOND" in PLANNER_SYSTEM
    assert "create_action requires at least one declared parameter" in PLANNER_SYSTEM
    assert "for 0-param page reads, emit run_step" in PLANNER_SYSTEM
    assert '"v" MUST reference a grounded field' in PLANNER_SYSTEM
    assert "extract the links from the first page" in PLANNER_SYSTEM
    assert "never guessing URLs on an unlisted host" in PLANNER_SYSTEM


def external_receipt(spec, cause="verify you are human: Cloudflare Turnstile challenge",
                     *, kind="bot_challenge", status_code=403):
    return receipt(
        spec,
        status="external",
        verified=False,
        errors=[cause],
        external=cause,
        evidence={
            "external_block": {
                "source": "browser_main_frame",
                "kind": kind,
                "status": status_code,
                "url": spec.start_url,
                "reason": cause,
            },
            "external_status": status_code,
        },
    )


def test_captcha_external_block_is_terminal_metadata_not_agent_failure():
    plans = [
        {"actions": [
            leaf("read", "read the challenge-gated page", host="one.test", url="http://one.test/",
                 task_kind="extract_value"),
        ]},
        {"actions": [
            {"type": "abstain", "id": "stop", "result": None, "reason": "the site requires a human challenge"},
        ]},
    ]

    result = triage(
        "read the challenge-gated page",
        complete=planner(plans),
        solve_step=lambda spec, model, **kw: external_receipt(spec),
        plan_reuse=False,
    )

    assert result.status == "abstained"
    assert result.metadata["external"] is True
    assert "Turnstile" in result.metadata["external_reason"]
    assert result.metadata["user_action_required"] is True
    assert result.metadata["user_action_reason"] == result.metadata["external_reason"]
    assert result.metadata["blocked_hosts"] == ["one.test"]


def test_nonhuman_external_block_is_external_but_not_user_action_required():
    cause = "HTTP 451 unavailable for legal reasons"
    plans = [
        {"actions": [
            leaf("read", "read the blocked page", host="one.test", url="http://one.test/",
                 task_kind="extract_value"),
        ]},
        {"actions": [
            {"type": "abstain", "id": "stop", "result": None, "reason": "the site is externally blocked"},
        ]},
    ]

    result = triage(
        "read the blocked page",
        complete=planner(plans),
        solve_step=lambda spec, model, **kw: external_receipt(spec, cause, kind="http_block", status_code=451),
        plan_reuse=False,
    )

    assert result.status == "abstained"
    assert result.metadata["external"] is True
    assert result.metadata["user_action_required"] is False
    assert "user_action_reason" not in result.metadata


def test_sign_in_wall_is_reported_as_user_action_required():
    plans = [
        {"actions": [
            leaf("read", "read the account dashboard", host="one.test", url="http://one.test/dashboard",
                 task_kind="extract_value"),
        ]},
        {"actions": [
            {"type": "abstain", "id": "stop", "result": None, "reason": "sign-in is required"},
        ]},
    ]

    def solve(spec, model, **kw):
        return receipt(
            spec,
            status="needs_sign_in",
            verified=False,
            errors=["SIGN_IN_REQUIRED"],
        )

    result = triage(
        "read the account dashboard",
        complete=planner(plans),
        solve_step=solve,
        plan_reuse=False,
    )

    assert result.status == "abstained"
    assert result.metadata["user_action_required"] is True
    assert "SIGN_IN_REQUIRED" in result.metadata["user_action_reason"]
    assert "SIGN_IN_REQUIRED" in result.metadata["external_reason"]


def test_external_block_hard_stops_rephrased_retry_of_same_read_target():
    first = leaf("step-1", "Check whether curl version 99.0.0 is listed",
                 host="curl.test", url="http://curl.test/releases", task_kind="extract_value")
    second = leaf("step-2", "Look up curl 99.0.0 on the releases page",
                  host="curl.test", url="http://curl.test/releases", task_kind="extract_value")
    plans = [
        {"actions": [first]},
        {"actions": [second]},
        {"actions": [
            {"type": "abstain", "id": "stop", "result": None, "reason": "the target host is externally blocked"},
        ]},
    ]
    leaf_calls = []

    def solve(spec, model, **kw):
        leaf_calls.append(spec.id)
        return external_receipt(spec)

    result = triage(
        "Check curl version 99.0.0 and report its release date if listed, or abstain.",
        complete=planner(plans),
        solve_step=solve,
        plan_reuse=False,
        no_progress_turns=3,
    )

    assert leaf_calls == ["step-1"]
    by_id = {row["action_id"]: row for row in result.traces}
    assert by_id["step-1"]["status"] == "external"
    assert by_id["step-2"]["status"] == "skipped"
    assert "external block" in by_id["step-2"]["error"]
    assert result.metadata["user_action_required"] is True


@pytest.mark.parametrize("task", [
    "Open the search form, fill out the application form, and submit it.",
    "Open the search form, fill out a support request, and submit it.",
    "Open the search form, draft a feedback message, and submit it.",
    "Use the search form for voting, fill a ballot, and submit it.",
    "Use the search form to fill a ballot and submit it.",
])
def test_pronoun_submit_after_intervening_commit_noun_stays_external_commit(task):
    assert external_commit_intent(task)
    assert classify_effect(task, "read_only") == "external_commit"


def test_sliced_listing_cannot_prove_absence_for_present_file():
    compute = {
        "type": "compute",
        "id": "calc-1",
        "expression": (
            '{"found": len(where(rows[:1], "name", "==", "hello-2.13.tar.gz")) > 0, '
            '"file_name": get(first(where(rows[:1], "name", "==", "hello-2.13.tar.gz"), {}), "name", None), '
            '"last_modified": get(first(where(rows[:1], "name", "==", "hello-2.13.tar.gz"), {}), "last_modified", None), '
            '"first_file_name": rows[0]["name"], '
            '"evidence_note": "archive target absent"}'
        ),
        "inputs": {"rows": "@step-1.output"},
        "depends_on": ["step-1"],
    }
    finish = {
        "type": "finish",
        "id": "finish",
        "result": GNU_FINISH_RESULT,
        "sources": ["step-1", "calc-1"],
        "depends_on": ["calc-1"],
    }
    plans = [
        {"actions": [leaf("step-1", "extract every file row from the exhaustive /gnu/hello/ archive listing"),
                     compute, finish]},
    ]
    goal = GNU_GOAL.replace("hello-99.0.0.tar.gz", "hello-2.13.tar.gz")

    result = triage(
        goal,
        complete=planner(plans),
        solve_step=lambda spec, model, **kw: receipt(spec, GNU_ROWS),
        plan_reuse=False,
        max_finish_repairs=0,
    )

    assert result.status == "abstained"


def test_incidental_unquoted_goal_word_cannot_prove_absence():
    compute = {
        "type": "compute",
        "id": "calc-1",
        "expression": (
            '{"found": len(where(rows, "name", "==", "directory")) > 0, '
            '"file_name": None, '
            '"last_modified": None, '
            '"first_file_name": rows[0]["name"], '
            '"evidence_note": "archive target absent"}'
        ),
        "inputs": {"rows": "@step-1.output"},
        "depends_on": ["step-1"],
    }
    finish = {
        "type": "finish",
        "id": "finish",
        "result": GNU_FINISH_RESULT,
        "sources": ["step-1", "calc-1"],
        "depends_on": ["calc-1"],
    }
    plans = [
        {"actions": [leaf("step-1", "extract every file row from the exhaustive /gnu/hello/ archive listing"),
                     compute, finish]},
    ]
    goal = GNU_GOAL.replace("inspect /gnu/hello/", "inspect the directory /gnu/hello/")

    result = triage(
        goal,
        complete=planner(plans),
        solve_step=lambda spec, model, **kw: receipt(spec, GNU_ROWS),
        plan_reuse=False,
        max_finish_repairs=0,
    )

    assert result.status == "abstained"


def test_sentence_final_period_after_goal_target_still_proves_absence():
    goal = GNU_GOAL.replace(
        "determine whether exact file hello-99.0.0.tar.gz exists.",
        "check for exact file hello-99.0.0.tar.gz.",
    )
    compute = {
        "type": "compute",
        "id": "calc-1",
        "expression": gnu_expression('len(where(rows, "name", "==", "hello-99.0.0.tar.gz")) > 0'),
        "inputs": {"rows": "@step-1.output"},
        "depends_on": ["step-1"],
    }
    finish = {
        "type": "finish",
        "id": "finish",
        "result": GNU_FINISH_RESULT,
        "sources": ["step-1", "calc-1"],
        "depends_on": ["calc-1"],
    }
    plans = [
        {"actions": [leaf("step-1", "extract every file row from the exhaustive /gnu/hello/ archive listing"),
                     compute, finish]},
    ]

    result = triage(
        goal,
        complete=planner(plans),
        solve_step=lambda spec, model, **kw: receipt(spec, GNU_ROWS),
        plan_reuse=False,
        max_finish_repairs=0,
    )

    assert result.status == "completed", result.reason
    assert result.result["found"] is False


def test_locator_timeout_mentioning_sign_in_is_not_user_action_required():
    plans = [
        {"actions": [
            leaf("read", "open the docs page", host="one.test", url="http://one.test/docs",
                 task_kind="extract_value"),
        ]},
        {"actions": [
            {"type": "abstain", "id": "stop", "result": None, "reason": "locator failed"},
        ]},
    ]

    def solve(spec, model, **kw):
        return receipt(
            spec,
            status="failed",
            verified=False,
            errors=['TimeoutError: waiting for locator("a:has-text(\'Sign in\')")'],
        )

    result = triage(
        "open the docs page",
        complete=planner(plans),
        solve_step=solve,
        plan_reuse=False,
    )

    assert result.status == "abstained"
    assert result.metadata.get("user_action_required") is not True


def test_typed_bot_challenge_gate_survives_receipt_public_dict_with_generic_external_text():
    plans = [
        {"actions": [
            leaf("read", "read the challenge page", host="one.test", url="http://one.test/",
                 task_kind="extract_value"),
        ]},
        {"actions": [
            {"type": "abstain", "id": "stop", "result": None, "reason": "blocked"},
        ]},
    ]

    def solve(spec, model, **kw):
        return external_receipt(spec, cause="HTTP 403", kind="bot_challenge", status_code=403)

    result = triage(
        "read the challenge page",
        complete=planner(plans),
        solve_step=solve,
        plan_reuse=False,
    )

    assert result.status == "abstained"
    assert result.metadata["external"] is True
    assert result.metadata["user_action_required"] is True


def test_distinct_unquoted_homepage_reads_do_not_collide_on_external_block():
    first = leaf("step-1", "Follow the Pricing link and extract plans",
                 host="site.test", url="http://site.test/", task_kind="extract_value")
    second = leaf("step-2", "Follow the About link and extract company info",
                  host="site.test", url="http://site.test/", task_kind="extract_value")
    plans = [
        {"actions": [first]},
        {"actions": [second]},
        {"actions": [{"type": "finish", "id": "done", "result": {"info": "@step-2.output"}}]},
    ]
    calls = []

    def solve(spec, model, **kw):
        calls.append(spec.id)
        if spec.id == "step-1":
            return external_receipt(spec)
        return receipt(spec, "Founded 2020")

    result = triage(
        "Extract company info from site.test",
        complete=planner(plans),
        solve_step=solve,
        plan_reuse=False,
    )

    assert calls == ["step-1", "step-2"]
    assert result.status == "completed", result.reason
    assert result.result == {"info": "Founded 2020"}


def test_replay_snapshot_restores_read_target_tracking():
    from atlas.compass.engine import CompassEngine

    eng = CompassEngine()
    eng._read_target_external_blocked_keys.add("k1")
    eng._read_target_absent_keys.add("k2")
    eng._read_target_failure_counts["k3"] = 1
    snap = eng._replay_evidence_snapshot()
    eng._read_target_external_blocked_keys.add("k-bad")
    eng._read_target_absent_keys.add("k-bad")
    eng._read_target_failure_counts["k-bad"] = 2

    eng._discard_replay_evidence(snap)

    assert eng._read_target_external_blocked_keys == {"k1"}
    assert eng._read_target_absent_keys == {"k2"}
    assert eng._read_target_failure_counts == {"k3": 1}


def test_hostname_from_goal_cannot_prove_present_file_absent():
    goal = GNU_GOAL.replace("hello-99.0.0.tar.gz", "hello-2.13.tar.gz")
    compute = {
        "type": "compute",
        "id": "calc-1",
        "expression": (
            '{"found": len(where(rows, "name", "==", "ftp.gnu.org")) > 0, '
            '"file_name": get(first(where(rows, "name", "==", "ftp.gnu.org"), {}), "name", None), '
            '"last_modified": get(first(where(rows, "name", "==", "ftp.gnu.org"), {}), "last_modified", None), '
            '"first_file_name": rows[0]["name"], '
            '"evidence_note": "archive target absent"}'
        ),
        "inputs": {"rows": "@step-1.output"},
        "depends_on": ["step-1"],
    }
    finish = {
        "type": "finish",
        "id": "finish",
        "result": GNU_FINISH_RESULT,
        "sources": ["step-1", "calc-1"],
        "depends_on": ["calc-1"],
    }
    plans = [
        {"actions": [leaf("step-1", "extract every file row from the exhaustive /gnu/hello/ archive listing"),
                     compute, finish]},
    ]

    result = triage(
        goal,
        complete=planner(plans),
        solve_step=lambda spec, model, **kw: receipt(spec, GNU_ROWS),
        plan_reuse=False,
        max_finish_repairs=0,
    )

    assert result.status == "abstained"


def test_versioned_target_path_rejects_filtered_listing_like_first_rows():
    expression = (
        '{"found": len(where([first(rows)], "version", "==", "99.0.0")) > 0, '
        '"release_date": get(first(where([first(rows)], "version", "==", "99.0.0"), {}), "date", None), '
        '"evidence_note": "archive target absent"}'
    )
    rows = [
        {"version": "8.0.0", "date": "2023-03-20"},
        {"version": "99.0.0", "date": "2026-01-01"},
    ]
    plan = {"actions": [
        leaf("read", "extract every version row from the exhaustive releases index",
             host="curl.test", url="http://curl.test/releases"),
        {"type": "compute", "id": "calc", "expression": expression,
         "inputs": {"rows": "@read.output"}, "depends_on": ["read"]},
        {"type": "finish", "id": "done",
         "result": {"found": "@calc.output.found", "release_date": "@calc.output.release_date"},
         "sources": ["read", "calc"], "depends_on": ["calc"]},
    ]}

    result = triage(
        "Check curl version 99.0.0 on curl.test and return found and release_date.",
        complete=planner([plan]),
        solve_step=lambda spec, model, **kw: receipt(spec, rows),
        plan_reuse=False,
        max_finish_repairs=0,
    )

    assert result.status == "abstained"


def test_partial_first_row_receipt_cannot_prove_directory_wide_absence():
    compute = {
        "type": "compute",
        "id": "calc-1",
        "expression": gnu_expression('len(where(rows, "name", "==", "hello-99.0.0.tar.gz")) > 0'),
        "inputs": {"rows": "@step-1.output"},
        "depends_on": ["step-1"],
    }
    finish = {
        "type": "finish",
        "id": "finish",
        "result": GNU_FINISH_RESULT,
        "sources": ["step-1", "calc-1"],
        "depends_on": ["calc-1"],
    }
    plans = [
        {"actions": [leaf("step-1", "Extract only the first file row from /gnu/hello/"),
                     compute, finish]},
    ]

    result = triage(
        GNU_GOAL,
        complete=planner(plans),
        solve_step=lambda spec, model, **kw: receipt(spec, GNU_ROWS[:1]),
        plan_reuse=False,
        max_finish_repairs=0,
    )

    assert result.status == "abstained"


def test_rephrased_unquoted_read_on_same_blocked_subpath_hard_stops():
    first = leaf("step-1", "Read the price on the pricing page",
                 host="site.test", url="http://site.test/pricing", task_kind="extract_value")
    second = leaf("step-2", "Read the pricing page and extract its price",
                  host="site.test", url="http://site.test/pricing", task_kind="extract_value")
    plans = [
        {"actions": [first]},
        {"actions": [second]},
        {"actions": [{"type": "abstain", "id": "stop", "result": None, "reason": "blocked"}]},
    ]
    calls = []

    def solve(spec, model, **kw):
        calls.append(spec.id)
        return external_receipt(spec)

    result = triage(
        "Read the price from site.test/pricing",
        complete=planner(plans),
        solve_step=solve,
        plan_reuse=False,
        no_progress_turns=3,
    )

    assert calls == ["step-1"]
    by_id = {row["action_id"]: row for row in result.traces}
    assert by_id["step-2"]["status"] == "skipped"


def test_distinct_homepage_reads_sharing_long_prefix_do_not_collide():
    prefix = "Open the main navigation menu and follow the documented directory path across the portal to inspect " + ("section " * 15)
    first = leaf("step-1", prefix + "the Pricing page and extract plans",
                 host="site.test", url="http://site.test/", task_kind="extract_value")
    second = leaf("step-2", prefix + "the About page and extract company info",
                  host="site.test", url="http://site.test/", task_kind="extract_value")
    plans = [
        {"actions": [first]},
        {"actions": [second]},
        {"actions": [{"type": "finish", "id": "done", "result": {"info": "@step-2.output"}}]},
    ]
    calls = []

    def solve(spec, model, **kw):
        calls.append(spec.id)
        if spec.id == "step-1":
            return external_receipt(spec)
        return receipt(spec, "Founded 2020")

    result = triage(
        "Extract company info from site.test",
        complete=planner(plans),
        solve_step=solve,
        plan_reuse=False,
    )

    assert calls == ["step-1", "step-2"]
    assert result.status == "completed", result.reason


def test_boolean_captcha_detected_flag_survives_receipt_export():
    plans = [
        {"actions": [
            leaf("read", "read the challenge page", host="one.test", url="http://one.test/item",
                 task_kind="extract_value"),
        ]},
        {"actions": [
            {"type": "abstain", "id": "stop", "result": None, "reason": "blocked"},
        ]},
    ]

    def solve(spec, model, **kw):
        return receipt(
            spec,
            status="external",
            verified=False,
            errors=["HTTP 403"],
            external="HTTP 403",
            evidence={"captcha_detected": True},
        )

    result = triage(
        "read the challenge page",
        complete=planner(plans),
        solve_step=solve,
        plan_reuse=False,
    )

    assert result.status == "abstained"
    assert result.metadata["external"] is True
    assert result.metadata["user_action_required"] is True


def test_partial_first_two_rows_and_postcondition_max_items_cannot_prove_absence():
    compute = {
        "type": "compute",
        "id": "calc-1",
        "expression": gnu_expression('len(where(rows, "name", "==", "hello-99.0.0.tar.gz")) > 0'),
        "inputs": {"rows": "@step-1.output"},
        "depends_on": ["step-1"],
    }
    finish = {
        "type": "finish",
        "id": "finish",
        "result": GNU_FINISH_RESULT,
        "sources": ["step-1", "calc-1"],
        "depends_on": ["calc-1"],
    }
    first_two = leaf("step-1", "Extract the first two file rows from /gnu/hello/")
    capped = dict(
        leaf("step-1", "extract every file row from the exhaustive /gnu/hello/ archive listing"),
        postcondition={"max_items": 2},
    )
    for step_action in (first_two, capped):
        result = triage(
            GNU_GOAL,
            complete=planner([{"actions": [step_action, compute, finish]}]),
            solve_step=lambda spec, model, **kw: receipt(spec, GNU_ROWS),
            plan_reuse=False,
            max_finish_repairs=0,
        )
        assert result.status == "abstained"


def test_directory_path_cannot_stand_in_for_requested_file_with_look_for():
    goal = (
        "On ftp.gnu.org, inspect /gnu/hello/ and look for hello-2.13.tar.gz. "
        "Return JSON keys: found, file_name, last_modified, first_file_name, evidence_note."
    )
    compute = {
        "type": "compute",
        "id": "calc-1",
        "expression": (
            '{"found": len(where(rows, "name", "==", "gnu/hello/")) > 0, '
            '"file_name": None, "last_modified": None, '
            '"first_file_name": rows[0]["name"], '
            '"evidence_note": "archive target absent"}'
        ),
        "inputs": {"rows": "@step-1.output"},
        "depends_on": ["step-1"],
    }
    finish = {
        "type": "finish",
        "id": "finish",
        "result": GNU_FINISH_RESULT,
        "sources": ["step-1", "calc-1"],
        "depends_on": ["calc-1"],
    }
    result = triage(
        goal,
        complete=planner([{"actions": [
            leaf("step-1", "extract every file row from the exhaustive /gnu/hello/ archive listing"),
            compute, finish,
        ]}]),
        solve_step=lambda spec, model, **kw: receipt(spec, GNU_ROWS),
        plan_reuse=False,
        max_finish_repairs=0,
    )
    assert result.status == "abstained"


def test_present_major_version_is_not_reported_absent():
    expression = (
        '{"found": len(where(rows, "version", "==", "8")) > 0, '
        '"release_date": get(first(where(rows, "version", "==", "8"), {}), "date", None)}'
    )
    rows = [{"version": "7.88.1", "date": "2023-02-20"}, {"version": "8.1.2", "date": "2023-05-30"}]
    plan = {"actions": [
        leaf("read", "extract every version row from the exhaustive releases index",
             host="curl.test", url="http://curl.test/releases"),
        {"type": "compute", "id": "calc", "expression": expression,
         "inputs": {"rows": "@read.output"}, "depends_on": ["read"]},
        {"type": "finish", "id": "done",
         "result": {"found": "@calc.output.found", "release_date": "@calc.output.release_date"},
         "sources": ["read", "calc"], "depends_on": ["calc"]},
    ]}
    result = triage(
        "Check curl version 8 on curl.test and return found and release_date.",
        complete=planner([plan]),
        solve_step=lambda spec, model, **kw: receipt(spec, rows),
        plan_reuse=False,
        max_finish_repairs=0,
    )
    assert result.status == "abstained"


def test_truncated_nested_filter_first_scan_cannot_prove_absence():
    compute = {
        "type": "compute",
        "id": "calc-1",
        "expression": (
            '{"found": len(where([first(where(rows, "last_modified", "==", "2024-01-01 00:00"))], '
            '"name", "==", "hello-99.0.0.tar.gz")) > 0, '
            '"file_name": None, "last_modified": None, '
            '"first_file_name": rows[0]["name"], '
            '"evidence_note": "archive target absent"}'
        ),
        "inputs": {"rows": "@step-1.output"},
        "depends_on": ["step-1"],
    }
    finish = {
        "type": "finish",
        "id": "finish",
        "result": GNU_FINISH_RESULT,
        "sources": ["step-1", "calc-1"],
        "depends_on": ["calc-1"],
    }
    result = triage(
        GNU_GOAL,
        complete=planner([{"actions": [
            leaf("step-1", "extract every file row from the exhaustive /gnu/hello/ archive listing"),
            compute, finish,
        ]}]),
        solve_step=lambda spec, model, **kw: receipt(spec, GNU_ROWS),
        plan_reuse=False,
        max_finish_repairs=0,
    )
    assert result.status == "abstained"


def test_unquoted_subpath_failures_stop_third_rephrased_retry_and_docs_nav_does_not_block_sibling():
    # Part 1: 3 rephrased direct failures on /pricing -> 3rd is skipped.
    plans = [
        {"actions": [leaf("s1", "Read the price on the pricing page", host="site.test",
                          url="http://site.test/pricing", task_kind="extract_value")]},
        {"actions": [leaf("s2", "Extract the current price at pricing", host="site.test",
                          url="http://site.test/pricing", task_kind="extract_value")]},
        {"actions": [leaf("s3", "Get the plan price listed here", host="site.test",
                          url="http://site.test/pricing", task_kind="extract_value")]},
        {"actions": [{"type": "abstain", "id": "stop", "result": None, "reason": "failed"}]},
    ]
    calls = []

    def fail_solve(spec, model, **kw):
        calls.append(spec.id)
        return receipt(spec, status="abstained", verified=False, errors=["could not verify price"])

    res1 = triage("Read the price on site.test/pricing", complete=planner(plans),
                  solve_step=fail_solve, plan_reuse=False, no_progress_turns=4)
    assert calls == ["s1", "s2"]
    assert {r["action_id"]: r for r in res1.traces}["s3"]["status"] == "skipped"

    # Part 2: Navigating from /docs to Pricing hits external block; navigating from /docs to About still runs.
    nav_plans = [
        {"actions": [leaf("n1", "Follow the Pricing link from docs", host="site.test",
                          url="http://site.test/docs", task_kind="extract_value")]},
        {"actions": [leaf("n2", "Follow the About link from docs", host="site.test",
                          url="http://site.test/docs", task_kind="extract_value")]},
        {"actions": [{"type": "finish", "id": "done", "result": {"info": "@n2.output"}}]},
    ]
    nav_calls = []

    def nav_solve(spec, model, **kw):
        nav_calls.append(spec.id)
        if spec.id == "n1":
            r = external_receipt(spec)
            r.final_url = "http://site.test/pricing"
            return r
        return receipt(spec, "About Us")

    res2 = triage("Read about info from site.test", complete=planner(nav_plans),
                  solve_step=nav_solve, plan_reuse=False)
    assert nav_calls == ["n1", "n2"]
    assert res2.status == "completed", res2.reason


def test_generic_http_status_gate_with_captcha_detected_true_sets_user_action_required():
    plans = [
        {"actions": [
            leaf("read", "read the challenge page", host="one.test", url="http://one.test/item",
                 task_kind="extract_value"),
        ]},
        {"actions": [
            {"type": "abstain", "id": "stop", "result": None, "reason": "blocked"},
        ]},
    ]

    def solve(spec, model, **kw):
        return receipt(
            spec,
            status="external",
            verified=False,
            errors=["HTTP 403"],
            external="HTTP 403",
            evidence={
                "external_block": {
                    "source": "browser_main_frame",
                    "kind": "http_status",
                    "status": 403,
                    "url": spec.start_url,
                    "reason": "HTTP 403",
                },
                "captcha_detected": True,
            },
        )

    result = triage("read the challenge page", complete=planner(plans), solve_step=solve, plan_reuse=False)
    assert result.status == "abstained"
    assert result.metadata["external"] is True
    assert result.metadata["user_action_required"] is True


def test_verified_output_url_grants_read_only_linked_host_scope():
    plans = [
        {"actions": [
            leaf("iana", "read registration text", host="www.iana.org",
                 url="https://www.iana.org/assignments/charset-reg/windows-1252", task_kind="extract_value"),
        ]},
        {"actions": [
            leaf("uni", "read linked mapping table", host="www.unicode.org",
                 url="@iana.output.mapping_url", task_kind="extract_value"),
        ]},
        {"actions": [
            {"type": "finish", "id": "done", "result": {"table": "@uni.output"}},
        ]},
    ]

    def solve(spec, model, **kw):
        if spec.id == "iana":
            return receipt(spec, {"mapping_url": "https://www.unicode.org/Public/MAPPINGS/CP1252.TXT"})
        return receipt(spec, "0x80 0x20AC")

    result = triage(
        "On www.iana.org read the registration and follow its linked Unicode mapping table.",
        complete=planner(plans),
        solve_step=solve,
        plan_reuse=False,
    )
    assert result.status == "completed", result.reason
    assert result.result == {"table": "0x80 0x20AC"}


def test_distinct_hex_range_slices_on_same_url_do_not_collide_in_failure_tracking():
    plans = [
        {"actions": [leaf("s1", "Extract rows in interval A720-A76F", host="unicode.org",
                          url="https://unicode.org/Public/17.0.0/ucd/UnicodeData.txt")]},
        {"actions": [leaf("s2", "Extract rows in interval A720-A76F again", host="unicode.org",
                          url="https://unicode.org/Public/17.0.0/ucd/UnicodeData.txt")]},
        {"actions": [leaf("s3", "Extract rows in interval A770-A7BF", host="unicode.org",
                          url="https://unicode.org/Public/17.0.0/ucd/UnicodeData.txt")]},
        {"actions": [{"type": "finish", "id": "done", "result": {"rows": "@s3.output"}}]},
    ]
    calls = []

    def solve(spec, model, **kw):
        calls.append(spec.id)
        if spec.id in ("s1", "s2"):
            return receipt(spec, status="abstained", verified=False, errors=["abstained"])
        return receipt(spec, [{"code": "A770", "cat": "Lm"}])

    result = triage(
        "Inspect UnicodeData.txt ranges on unicode.org",
        complete=planner(plans),
        solve_step=solve,
        plan_reuse=False,
        no_progress_turns=4,
    )
    assert calls == ["s1", "s2", "s3"]
    assert result.status == "completed", result.reason
