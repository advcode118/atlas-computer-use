"""Phase 0 coverage for deterministic extraction and derived-label provenance."""

import ast
import time

import pytest

from atlas.compass.compute import (
    ComputeError,
    OriginEvaluator,
    ProvenanceEvaluator,
    evaluate,
    evaluate_with_provenance,
)
from atlas.compass.diagnostics import diagnose_finish_refusal


def analyze(expression, inputs, origins, goal=""):
    return evaluate_with_provenance(
        expression,
        inputs,
        input_origins=origins,
        goal_text=goal,
    )


# --------------------------------------------------------------------------- re_extract


def test_re_extract_extracts_whole_match_capture_group_and_keyword_group():
    assert evaluate(r're_extract(text, r"version (\d+)", 1)', {"text": "version 42"}) == "42"
    assert evaluate(r're_extract(text, r"version (\d+)", group=1)', {"text": "version 42"}) == "42"
    assert evaluate(r're_extract(text, r"version \d+")', {"text": "version 42"}) == "version 42"
    assert evaluate(r're_extract(text, r"(true|false)", 1)', {"text": "xtruey"}) == "true"


def test_re_extract_accepts_practical_single_string_extraction_patterns():
    assert evaluate(r're_extract("price 12.30", r"\d+\.\d+")', {}) == "12.30"
    assert evaluate(r're_extract("in 14 days", r"(\d+)\s+days", 1)', {}) == "14"
    assert evaluate(r're_extract("release v1.2.3", r"v?(\d+\.\d+\.\d+)", 1)', {}) == "1.2.3"


def test_where_regex_allows_a_third_variable_width_segment_only_when_anchored():
    rows = [{"code": "ab:12:xz"}, {"code": "1ab:12:xz"}]
    anchored = r"^([A-Za-z]+):(\d+):(\w+)"
    assert evaluate(f"where(rows, 'code', 'regex', {anchored!r})", {"rows": rows}) == [rows[0]]
    with pytest.raises(ComputeError, match="at most 2 variable-width quantifiers"):
        evaluate(f"where(rows, 'code', 'regex', {anchored[1:]!r})", {"rows": rows})
    four_segments = r"^([A-Za-z]+):(\d+):(\w+):(\S+)"
    with pytest.raises(ComputeError, match="at most 3 variable-width quantifiers"):
        evaluate(f"where(rows, 'code', 'regex', {four_segments!r})", {"rows": rows})


def test_re_extract_inside_run_scan_guard_stays_within_step_deadline():
    started = time.perf_counter()
    for pattern in (r"\d+\.\d+", r"v?(\d+\.\d+\.\d+)", r"\d+foo"):
        with pytest.raises(ComputeError):
            evaluate(f're_extract(text, r"{pattern}")', {"text": "1" * 25_000})
    elapsed = time.perf_counter() - started
    assert elapsed < 0.2, f"guarded single-string regex scans took {elapsed:.3f}s"


def test_re_extract_normalizes_decorated_method_signature():
    text = "zero? → true or false"
    assert evaluate(r're_extract(text, r"^([A-Za-z?]+)", 1)', {"text": text}) == "zero?"


@pytest.mark.parametrize("expression", [
    r're_extract("abc", r"z+")',
    r're_extract("abc", r"(a)?z", 1)',
    r're_extract("abc", r"(a)", 2)',
    r're_extract("abc", r"(a)", -1)',
    r're_extract("abc", r"(a)", True)',
])
def test_re_extract_no_match_or_invalid_group_fails_closed(expression):
    with pytest.raises(ComputeError):
        evaluate(expression, {})


@pytest.mark.parametrize("pattern", [
    r"(a+)+",
    r"(.*)*",
    r"(a|aa)+",
    r"(a)\1",
    r"(?=(a+))a",
    r"a?a?aaaa",
    r".*.*x",
    r"1\d+x",
    r"a{1000}",
    r"(?>a+)",
])
def test_re_extract_rejects_backtracking_or_oversized_patterns(pattern):
    with pytest.raises(ComputeError):
        evaluate(f're_extract("aaaaaaaa", r"{pattern}")', {})


@pytest.mark.parametrize("pattern", [
    r"(?i)(foo|bar)+",
    r"(?i)(ab|cd){2,4}",
    r"(?i)(k|x)+",
    r"(?i)(?u:(foo|bar)+)",
])
def test_re_extract_rejects_ignorecase_quantified_alternation(pattern):
    with pytest.raises(ComputeError):
        evaluate(f're_extract("foobar", r"{pattern}")', {})


@pytest.mark.parametrize("pattern", [
    r"(?u:(?i:k))",
    r"(?i:(?u:k))",
    r"(?u)(?i:k)",
])
def test_re_extract_rejects_unicode_ignorecase_in_any_nested_flag_scope(pattern):
    with pytest.raises(ComputeError):
        evaluate(f're_extract(text, r"{pattern}")', {"text": chr(0x212A)})


def test_re_extract_safe_non_ignorecase_patterns_pass():
    assert evaluate(
        r're_extract(text, r"(\d{4}-\d{2}-\d{2})", 1)',
        {"text": "released 2024-02-03"},
    ) == "2024-02-03"
    assert evaluate(
        r're_extract(text, r"^([A-Za-z0-9_]+[?!]?)", 1)',
        {"text": "zero? → true or false"},
    ) == "zero?"


def test_re_extract_rejects_nonstring_and_oversized_patterns_and_text():
    with pytest.raises(ComputeError):
        evaluate('re_extract("abc", 1)')
    with pytest.raises(ComputeError):
        evaluate('re_extract("abc", "a" * 161)')
    with pytest.raises(ComputeError):
        evaluate('re_extract(text, "a")', {"text": "x" * 25001})


def test_re_extract_preserves_grounded_provenance_and_origin_but_not_ungrounded_text():
    expression = r're_extract(text, r"^([A-Za-z?]+)", 1)'
    grounded = analyze(
        expression,
        {"text": "zero? → true or false"},
        {"text": frozenset({"read.output.signature"})},
    )
    assert grounded.value == "zero?"
    assert grounded.provenance == "G"
    assert grounded.origin_shape == frozenset({"read.output.signature"})

    ungrounded = evaluate_with_provenance(
        expression,
        {"text": "zero? → true or false"},
        input_provenance={"text": "U"},
        input_origins={"text": None},
    )
    assert ungrounded.value == "zero?"
    assert ungrounded.provenance == "U"
    assert ungrounded.origin_shape is None


# --------------------------------------------------------------------------- ascii_hex


def test_ascii_hex_converts_ascii_strings_to_lowercase_hex():
    assert evaluate('ascii_hex("BM")', {}) == "424d"
    assert evaluate('ascii_hex("")', {}) == ""
    assert evaluate('ascii_hex("A z")', {}) == "41207a"


@pytest.mark.parametrize("value", ["é", "BMé", "x" * 257])
def test_ascii_hex_rejects_non_ascii_or_oversized_input(value):
    with pytest.raises(ComputeError):
        evaluate("ascii_hex(text)", {"text": value})


def test_ascii_hex_rejects_non_string_and_preserves_only_grounded_text_provenance():
    with pytest.raises(ComputeError):
        evaluate("ascii_hex(1)", {})

    grounded = analyze(
        "ascii_hex(test_value)",
        {"test_value": "BM"},
        {"test_value": frozenset({"read.output.test"})},
    )
    assert grounded.value == "424d"
    assert grounded.provenance == "G"
    assert grounded.origin_shape == frozenset({"read.output.test"})

    ungrounded = evaluate_with_provenance(
        "ascii_hex(test_value)",
        {"test_value": "BM"},
        input_provenance={"test_value": "U"},
        input_origins={"test_value": None},
    )
    assert ungrounded.provenance == "U"
    assert ungrounded.origin_shape is None


# --------------------------------------------------------------------------- grounded conditional labels


BRANCH_GOAL = "Return branch_taken (string exactly 'low' or 'middle' or 'high')."


def test_chained_ifexp_with_grounded_conditions_and_goal_quoted_labels_is_grounded():
    expression = "'low' if x < 0 else ('middle' if y < 10 else 'high')"
    analysis = analyze(
        expression,
        {"x": 5, "y": 6},
        {"x": frozenset({"read.x"}), "y": frozenset({"read.y"})},
        BRANCH_GOAL,
    )
    assert analysis.value == "middle"
    assert analysis.provenance == "G"
    assert analysis.origin_shape == frozenset({"read.x", "read.y"})


def test_simple_ifexp_with_grounded_boolean_comparison_and_goal_labels_is_grounded():
    analysis = analyze(
        "'BMP' if bmp_value > gzip_value else 'GZIP'",
        {"bmp_value": 2, "gzip_value": 1},
        {"bmp_value": frozenset({"read.bmp"}), "gzip_value": frozenset({"read.gzip"})},
        "Return larger_format (string exactly 'BMP' or 'GZIP').",
    )
    assert analysis.value == "BMP"
    assert analysis.provenance == "G"
    assert analysis.origin_shape == frozenset({"read.bmp", "read.gzip"})


def test_distinct_binary_and_nested_goal_labels_are_grounded():
    binary = analyze(
        "'A' if x > y else 'B'",
        {"x": 2, "y": 1},
        {"x": frozenset({"read.x"}), "y": frozenset({"read.y"})},
        "Return branch_taken (string exactly 'A' or 'B').",
    )
    assert binary.value == "A"
    assert binary.provenance == "G"
    assert binary.origin_shape == frozenset({"read.x", "read.y"})

    nested = analyze(
        "'high' if x > 10 else ('mid' if x > 5 else 'low')",
        {"x": 7},
        {"x": frozenset({"read.x"})},
        "Return band (string exactly 'high' or 'mid' or 'low').",
    )
    assert nested.value == "mid"
    assert nested.provenance == "G"
    assert nested.origin_shape == frozenset({"read.x"})


@pytest.mark.parametrize("guard", [
    "not (left > right)",
    "(left > right) and True",
    "True and (left > right)",
    "bool(left > right)",
])
def test_non_compare_winner_guard_does_not_bypass_contestant_validation(guard):
    goal = "Which of 'Alpha' or 'Beta' is larger?"
    inputs = {"left": 2, "right": 1}
    origins = {"left": frozenset({"left.output.n"}), "right": frozenset({"right.output.n"})}

    def binding(paths, label, _peer, _contestants):
        expected = {
            "Alpha": {"left.output.n"},
            "Beta": {"right.output.n"},
        }
        return set(paths) == expected.get(label, set())

    analysis = evaluate_with_provenance(
        f"'Alpha' if {guard} else 'Beta'",
        inputs,
        input_origins=origins,
        goal_text=goal,
        label_binding=binding,
    )
    assert analysis.provenance == "U"


def test_prebound_boolean_winner_guard_does_not_bypass_contestant_validation():
    analysis = evaluate_with_provenance(
        "'Alpha' if left_gt_right else 'Beta'",
        {"left_gt_right": True},
        input_origins={"left_gt_right": frozenset({"comparison.output"})},
        goal_text="Which of 'Alpha' or 'Beta' is larger?",
        label_binding=lambda *_args: True,
    )
    assert analysis.value == "Alpha"
    assert analysis.provenance == "U"


def test_quoted_winner_labels_keep_contestant_comparison_validation():
    goal = "Which of 'Alpha' or 'Beta' is larger?"
    inputs = {"left": 2, "right": 1}
    origins = {"left": frozenset({"left.output.n"}), "right": frozenset({"right.output.n"})}

    def binding(swapped=False):
        expected = {
            "Alpha": {"right.output.n" if swapped else "left.output.n"},
            "Beta": {"left.output.n" if swapped else "right.output.n"},
        }
        return lambda paths, label, _peer, _contestants: set(paths) == expected.get(label, set())

    legitimate = evaluate_with_provenance(
        "'Alpha' if left > right else 'Beta'",
        inputs,
        input_origins=origins,
        goal_text=goal,
        label_binding=binding(),
    )
    assert legitimate.value == "Alpha"
    assert legitimate.provenance == "G"

    swapped = evaluate_with_provenance(
        "'Alpha' if left > right else 'Beta'",
        inputs,
        input_origins=origins,
        goal_text=goal,
        label_binding=binding(swapped=True),
    )
    assert swapped.provenance == "U"

    tied = evaluate_with_provenance(
        "'Alpha' if left > right else 'Beta'",
        {"left": 1, "right": 1},
        input_origins=origins,
        goal_text=goal,
        label_binding=binding(),
    )
    assert tied.provenance == "U"

    nested_expression = "'none' if x < 0 else ('Alpha' if left > right else 'Beta')"
    nested_inputs = {"x": 1, **inputs}
    nested_origins = {"x": frozenset({"read.x"}), **origins}
    nested_valid = evaluate_with_provenance(
        nested_expression,
        nested_inputs,
        input_origins=nested_origins,
        goal_text="Pick exactly 'none', 'Alpha', or 'Beta'; which of 'Alpha' or 'Beta' is larger?",
        label_binding=binding(),
    )
    assert nested_valid.value == "Alpha"
    assert nested_valid.provenance == "G"

    nested_swapped = evaluate_with_provenance(
        nested_expression,
        nested_inputs,
        input_origins=nested_origins,
        goal_text="Pick exactly 'none', 'Alpha', or 'Beta'; which of 'Alpha' or 'Beta' is larger?",
        label_binding=binding(swapped=True),
    )
    assert nested_swapped.provenance == "U"


def test_bool_dispatch_winner_labels_keep_contestant_comparison_validation():
    goal = "Which of 'Alpha' or 'Beta' is larger?"
    inputs = {"left": 2, "right": 1}
    origins = {"left": frozenset({"left.output.n"}), "right": frozenset({"right.output.n"})}

    def binding(swapped=False):
        expected = {
            "Alpha": {"right.output.n" if swapped else "left.output.n"},
            "Beta": {"left.output.n" if swapped else "right.output.n"},
        }
        return lambda paths, label, _peer, _contestants: set(paths) == expected.get(label, set())

    for expression in (
        "{True: 'Alpha', False: 'Beta'}[left > right]",
        "{True: 'Alpha', False: 'Beta'}.get(left > right)",
    ):
        legitimate = evaluate_with_provenance(
            expression,
            inputs,
            input_origins=origins,
            goal_text=goal,
            label_binding=binding(),
        )
        assert legitimate.value == "Alpha"
        assert legitimate.provenance == "G"

        swapped = evaluate_with_provenance(
            expression,
            inputs,
            input_origins=origins,
            goal_text=goal,
            label_binding=binding(swapped=True),
        )
        assert swapped.provenance == "U"


@pytest.mark.parametrize("expression", [
    "'low' if x > y else ('mid' if x > y else 'low')",
    "'low' if x > y else ('mid' if not (x > y) else 'low')",
    "'low' if x > y else ('mid' if bool(x > y) else 'low')",
    "'low' if x > y else ('mid' if True and (x > y) else 'low')",
    "'low' if x > y else ('mid' if y < x else 'low')",
    "'low' if x > y else ('mid' if x <= y else 'low')",
    "'low' if x > y else ('mid' if y >= x else 'low')",
    "'low' if x == y else ('mid' if y != x else 'low')",
    "'low' if x > y else ('mid' if x - y > 0 else 'low')",
    "'low' if x > y else ('mid' if x < y else ('low' if x == y else 'other'))",
])
def test_nested_ifexp_repeated_ancestor_guard_fails_closed(expression):
    for inputs in ({"x": 2, "y": 1}, {"x": 1, "y": 2}, {"x": 1, "y": 1}):
        analysis = analyze(
            expression,
            inputs,
            {"x": frozenset({"read.x"}), "y": frozenset({"read.y"})},
            "Return branch_taken (string exactly 'low', 'mid', or 'other').",
        )
        assert analysis.provenance != "G"
        assert analysis.origin_shape != frozenset({"read.x", "read.y"})


def test_nested_ifexp_three_way_trichotomy_stays_grounded():
    expression = "'above' if x > y else ('below' if x < y else 'equal')"
    goal = "Return cmp_result (string exactly 'above', 'below', or 'equal')."
    for inputs, expected in (({"x": 5, "y": 2}, "above"), ({"x": 2, "y": 5}, "below"), ({"x": 3, "y": 3}, "equal")):
        analysis = analyze(
            expression,
            inputs,
            {"x": frozenset({"read.x"}), "y": frozenset({"read.y"})},
            goal,
        )
        assert analysis.value == expected
        assert analysis.provenance == "G"
        assert analysis.origin_shape == frozenset({"read.x", "read.y"})


@pytest.mark.parametrize("expression", [
    "'A' if x > 0 else 'A'",
    "'A' if x > 0 else ('A' if x > 10 else 'A')",
])
def test_vacuous_ifexp_with_identical_quoted_labels_fails_closed(expression):
    analysis = analyze(
        expression,
        {"x": 7},
        {"x": frozenset({"read.x"})},
        "Return branch_taken (string exactly 'A' or 'B').",
    )
    assert analysis.value == "A"
    assert analysis.provenance != "G"
    assert analysis.origin_shape != frozenset({"read.x"})


def test_legacy_label_validator_entrypoint_also_supports_nested_conditionals():
    expression = "'low' if x < 0 else ('middle' if y < 10 else 'high')"
    inputs = {"x": 5, "y": 6}
    origins = {"x": frozenset({"read.x"}), "y": frozenset({"read.y"})}
    tree = ast.parse(expression, mode="eval")
    provenance_evaluator = ProvenanceEvaluator(
        {"x": "G", "y": "G"},
        inputs,
        goal_text=BRANCH_GOAL,
        input_origins=origins,
    )
    assert provenance_evaluator.shape(tree) == "G"
    origin_shape = OriginEvaluator(
        origins,
        inputs,
        label_if_validator=provenance_evaluator._valid_goal_label_if,
    ).shape(tree)
    assert origin_shape == frozenset({"read.x", "read.y"})


def test_chained_ifexp_fails_closed_when_any_condition_is_ungrounded():
    expression = "'low' if x < 0 else ('middle' if y < 10 else 'high')"
    analysis = evaluate_with_provenance(
        expression,
        {"x": 5, "y": 6},
        input_provenance={"x": "G", "y": "U"},
        input_origins={"x": frozenset({"read.x"}), "y": None},
        goal_text=BRANCH_GOAL,
    )
    assert analysis.value == "middle"
    assert analysis.provenance == "U"
    assert analysis.origin_shape != frozenset({"read.x"})


@pytest.mark.parametrize("expression", [
    "'tiny' if x < 0 else 'high'",
    "'low' if x < 0 else 'invented'",
])
def test_conditional_invented_or_non_goal_strings_do_not_become_grounded(expression):
    analysis = analyze(
        expression,
        {"x": 5},
        {"x": frozenset({"read.x"})},
        BRANCH_GOAL,
    )
    assert analysis.provenance != "G"


def test_grounded_none_and_boolean_conditional_results_stay_grounded():
    analysis = analyze(
        "value if present else None",
        {"value": None, "present": False},
        {"value": frozenset({"read.value"}), "present": frozenset({"read.present"})},
    )
    assert analysis.value is None
    assert analysis.provenance == "G"
    assert analysis.origin_shape == frozenset({"read.present"})

    boolean = analyze(
        "True if count > 0 else False",
        {"count": 0},
        {"count": frozenset({"read.count"})},
    )
    assert boolean.value is False
    assert boolean.provenance == "G"
    assert boolean.origin_shape == frozenset({"read.count"})


# --------------------------------------------------------------------------- dict dispatch


DISPATCH_GOAL = (
    "Return branch_taken (string exactly 'equal_counts_last_page' or "
    "'unequal_counts_page_two')."
)


def test_bool_dict_dispatch_with_grounded_key_and_goal_labels_is_grounded():
    expression = "{True: 'equal_counts_last_page', False: 'unequal_counts_page_two'}[counts_equal]"
    analysis = analyze(
        expression,
        {"counts_equal": True},
        {"counts_equal": frozenset({"read.counts_equal"})},
        DISPATCH_GOAL,
    )
    assert analysis.value == "equal_counts_last_page"
    assert analysis.provenance == "G"
    assert analysis.origin_shape == frozenset({"read.counts_equal"})


@pytest.mark.parametrize("expression", [
    "{True: 'equal_counts_last_page', False: 'equal_counts_last_page'}[counts_equal]",
    "{True: 'equal_counts_last_page', False: 'equal_counts_last_page'}.get(counts_equal, 'equal_counts_last_page')",
    "{True: 'equal_counts_last_page', False: 'equal_counts_last_page'}.get(counts_equal, 'unequal_counts_page_two')",
])
def test_constant_output_dict_dispatch_fails_closed(expression):
    analysis = analyze(
        expression,
        {"counts_equal": True},
        {"counts_equal": frozenset({"read.counts_equal"})},
        DISPATCH_GOAL,
    )
    assert analysis.value == "equal_counts_last_page"
    assert analysis.provenance != "G"
    assert analysis.origin_shape != frozenset({"read.counts_equal"})


def test_string_key_dict_dispatch_and_get_with_default_are_grounded():
    goal = "Return size_band (string exactly 'lower_band' or 'upper_band')."
    direct = analyze(
        "{'small': 'lower_band', 'large': 'upper_band'}[size_key]",
        {"size_key": "large"},
        {"size_key": frozenset({"read.size_key"})},
        goal,
    )
    assert direct.value == "upper_band"
    assert direct.provenance == "G"
    assert direct.origin_shape == frozenset({"read.size_key"})

    with_default = analyze(
        "{'small': 'lower_band', 'large': 'upper_band'}.get(size_key, 'lower_band')",
        {"size_key": "missing"},
        {"size_key": frozenset({"read.size_key"})},
        goal,
    )
    assert with_default.value == "lower_band"
    assert with_default.provenance == "G"
    assert with_default.origin_shape == frozenset({"read.size_key"})


def test_dict_dispatch_get_without_explicit_default_can_ground_none_from_grounded_key():
    analysis = analyze(
        "{'present': 'lower_band'}.get(size_key)",
        {"size_key": "missing"},
        {"size_key": frozenset({"read.size_key"})},
        "Return size_band (string exactly 'lower_band').",
    )
    assert analysis.value is None
    assert analysis.provenance == "G"
    assert analysis.origin_shape == frozenset({"read.size_key"})


@pytest.mark.parametrize("expression,inputs,origins", [
    (
        "{True: 'equal_counts_last_page', False: 'invented'}[counts_equal]",
        {"counts_equal": True},
        {"counts_equal": frozenset({"read.counts_equal"})},
    ),
    (
        "{True: 'equal_counts_last_page', False: fallback}[counts_equal]",
        {"counts_equal": True, "fallback": "unequal_counts_page_two"},
        {"counts_equal": frozenset({"read.counts_equal"}), "fallback": None},
    ),
])
def test_dict_dispatch_invented_or_ungrounded_values_fail_closed(expression, inputs, origins):
    analysis = evaluate_with_provenance(
        expression,
        inputs,
        input_origins=origins,
        goal_text=DISPATCH_GOAL,
    )
    assert analysis.provenance != "G"
    assert analysis.origin_shape is None


def test_bool_comparison_dispatch_ignores_unreachable_entries_and_defaults():
    goal = "Return size_band (string exactly 'lower_band' or 'upper_band')."
    unreachable_entries = analyze(
        "{'small': 'lower_band', 'large': 'upper_band'}.get(left > right)",
        {"left": 2, "right": 1},
        {"left": frozenset({"read.left"}), "right": frozenset({"read.right"})},
        goal,
    )
    assert unreachable_entries.value is None
    assert unreachable_entries.provenance != "G"

    unreachable_default = analyze(
        "{True: 'lower_band', False: 'lower_band'}.get(left > right, 'upper_band')",
        {"left": 2, "right": 1},
        {"left": frozenset({"read.left"}), "right": frozenset({"read.right"})},
        goal,
    )
    assert unreachable_default.value == "lower_band"
    assert unreachable_default.provenance != "G"


def test_dict_dispatch_ungrounded_key_fails_closed_even_with_goal_labels():
    analysis = evaluate_with_provenance(
        "{True: 'equal_counts_last_page', False: 'unequal_counts_page_two'}[counts_equal]",
        {"counts_equal": True},
        input_provenance={"counts_equal": "U"},
        input_origins={"counts_equal": None},
        goal_text=DISPATCH_GOAL,
    )
    assert analysis.value == "equal_counts_last_page"
    assert analysis.provenance == "U"
    assert analysis.origin_shape is None


def test_nonstring_nonbool_dispatch_keys_are_rejected():
    with pytest.raises(ComputeError, match="dict keys must be strings"):
        evaluate('{"1": "fake", 1: text}["1"]', {"text": "page text"})


def test_constant_key_dict_indexing_preserves_value_provenance_without_promoting_labels():
    grounded_value = analyze(
        "{'first': x, 'second': y}['first']",
        {"x": 1, "y": 2},
        {"x": frozenset({"read.x"}), "y": frozenset({"read.y"})},
    )
    assert grounded_value.value == 1
    assert grounded_value.provenance == "G"
    assert grounded_value.origin_shape == frozenset({"read.x"})

    constant_label = analyze(
        "{'yes': 'yes', 'no': 'no'}['yes']",
        {},
        {},
        "Pick exactly 'yes' or 'no'.",
    )
    assert constant_label.value == "yes"
    assert constant_label.provenance != "G"


# --------------------------------------------------------------------------- decorated dates


def test_date_iso_extracts_single_unambiguous_date_from_decorated_strings():
    assert evaluate('date_iso("3rd Edition, Patched at 2009-10-01")', {}) == "2009-10-01"
    assert evaluate('date_iso("released on June 10th, 2023")', {}) == "2023-06-10"


@pytest.mark.parametrize("text", [
    "not a date",
    "2024-01-02 and 2024-01-03",
    "January 2, 2024 and February 3, 2024",
])
def test_date_iso_fails_closed_on_zero_or_multiple_distinct_dates(text):
    with pytest.raises(ComputeError):
        evaluate("date_iso(text)", {"text": text})


# --------------------------------------------------------------------------- diagnostics


def test_ungrounded_literal_hint_names_path_compute_repairs_and_stays_bounded():
    diag = diagnose_finish_refusal(
        "ungrounded_literal",
        "untrusted page text must not be copied into this hint",
        bad_paths=["$.branch_taken"],
        available_refs=["@read.output"],
    )
    hint = diag.repair_hint
    assert len(hint) <= 500
    assert "$.branch_taken" in hint
    assert "grounded IfExp" in hint
    assert "'label_a' if cond else 'label_b'" in hint
    assert "exact goal-quoted labels" in hint
    assert "date_iso(x)" in hint
    assert "re_extract(x, pattern)" in hint
    assert "ascii_hex(x)" in hint
    assert "split(x, ' ')[0]" in hint
    assert "@calc.output" in hint
    assert "finish.result" in hint
    assert "never retype literals" in hint
    assert "untrusted page text" not in hint


def test_ungrounded_literal_hint_keeps_multiple_exact_failing_paths_bounded():
    paths = [f"$.field_{index}" for index in range(6)]
    diag = diagnose_finish_refusal("ungrounded_literal", "reason", bad_paths=paths)
    assert len(diag.repair_hint) <= 500
    for path in paths:
        assert path in diag.repair_hint
