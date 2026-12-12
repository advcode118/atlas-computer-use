"""Offline tests for compute provenance analysis and comparison-grounded conditionals."""

import pytest

from atlas.compass.compute import ComputeError, evaluate, evaluate_with_provenance


RELEASE_GOAL = (
    "Find the release date of curl version 8.0.0 on https://curl.se/docs/releases.html "
    "and the release date of go1.20 (the base 1.20 release, not 1.20.x) on "
    "https://go.dev/doc/devel/release. Then compute the exact number of calendar days "
    "between those two release dates and state which one was released earlier."
)


def release_inputs():
    return {
        "go_date": "2023-02-01",
        "curl_date": "2023-03-20",
    }


def release_origins():
    return {
        "go_date": frozenset({"go_release.output.date"}),
        "curl_date": frozenset({"curl_release.output.date"}),
    }


def release_label_binding(paths, label, peer_paths, contestant_labels):
    expected = {
        "go1.20": {"go_release.output.date"},
        "curl 8.0.0": {"curl_release.output.date"},
    }
    return set(paths) == expected.get(label, set())


def analyze_release(expression, **kwargs):
    kwargs.setdefault("label_binding", release_label_binding)
    return evaluate_with_provenance(
        expression,
        release_inputs(),
        input_origins=release_origins(),
        goal_text=RELEASE_GOAL,
        **kwargs,
    )


def test_release_comparison_label_conditional_is_grounded_with_origins():
    analysis = analyze_release('"go1.20" if go_date < curl_date else "curl 8.0.0"')

    assert analysis.value == "go1.20"
    assert analysis.provenance == "G"
    assert analysis.origin_shape == frozenset({"go_release.output.date", "curl_release.output.date"})


def test_release_comparison_label_conditional_can_select_the_other_branch():
    expression = '"curl 8.0.0" if curl_date < go_date else "go1.20"'
    analysis = analyze_release(expression)

    assert analysis.value == "go1.20"
    assert analysis.provenance == "G"
    assert analysis.origin_shape == frozenset({"go_release.output.date", "curl_release.output.date"})


def test_version_filler_and_normalized_label_spellings_match_goal_candidates():
    # The live goal says "curl version 8.0.0" while the planner's compact label is
    # "curl 8.0.0".  Normalized token matching also accepts leading-zero spelling variants.
    assert analyze_release('"go1.20" if go_date < curl_date else "curl 8.0.0"').provenance == "G"

    pep_goal = "Which of PEP 8 and PEP 20 is earlier?"
    inputs = {"year8": 2001, "year20": 2004}
    origins = {"year8": frozenset({"pep8.output.year"}), "year20": frozenset({"pep20.output.year"})}

    def bind(paths, label, peer_paths, contestant_labels):
        expected = {
            "PEP-0008": {"pep8.output.year"},
            "PEP-0020": {"pep20.output.year"},
        }
        return set(paths) == expected.get(label, set())

    analysis = evaluate_with_provenance(
        '"PEP-0008" if year8 < year20 else "PEP-0020"',
        inputs,
        input_origins=origins,
        goal_text=pep_goal,
        label_binding=bind,
    )
    assert analysis.value == "PEP-0008"
    assert analysis.provenance == "G"


def test_release_label_swapped_binding_is_rejected():
    def swapped_binding(paths, label, peer_paths, contestant_labels):
        expected = {
            "go1.20": {"curl_release.output.date"},
            "curl 8.0.0": {"go_release.output.date"},
        }
        return set(paths) == expected.get(label, set())

    analysis = analyze_release(
        '"go1.20" if go_date < curl_date else "curl 8.0.0"',
        label_binding=swapped_binding,
    )
    assert analysis.provenance == "U"


@pytest.mark.parametrize("expression", [
    '"go1.20" if go_date < go_date else "curl 8.0.0"',
    '"go1.20" if go_date == go_date else "curl 8.0.0"',
])
def test_self_comparison_cannot_ground_a_release_label(expression):
    assert analyze_release(expression).provenance == "U"


def test_partial_candidate_label_is_rejected_even_with_a_permissive_binding():
    analysis = evaluate_with_provenance(
        '"Alpha" if left < right else "Beta"',
        {"left": 1, "right": 2},
        input_origins={"left": frozenset({"left.output.n"}), "right": frozenset({"right.output.n"})},
        goal_text="Choose Alpha Prime or Beta Prime",
        label_binding=lambda *args: True,
    )
    assert analysis.provenance == "U"


def test_boolean_and_none_conditional_results_inherit_a_grounded_condition():
    inputs = {"count": 0}
    origins = {"count": frozenset({"read.output.count"})}

    boolean = evaluate_with_provenance(
        "True if count > 0 else False",
        inputs,
        input_origins=origins,
    )
    assert boolean.value is False
    assert boolean.provenance == "G"
    assert boolean.origin_shape == frozenset({"read.output.count"})

    missing = evaluate_with_provenance(
        "count if count > 0 else None",
        inputs,
        input_origins=origins,
    )
    assert missing.value is None
    assert missing.provenance == "G"
    assert missing.origin_shape == frozenset({"read.output.count"})


@pytest.mark.parametrize("expression,value", [
    ("unknown_flag if count > 0 else False", False),
    ("unknown_none if count > 0 else False", None),
])
def test_ungrounded_variables_do_not_inherit_condition_just_because_their_value_is_bool_or_none(expression, value):
    analysis = evaluate_with_provenance(
        expression,
        {"count": 1, "unknown_flag": False, "unknown_none": None},
        input_provenance={"count": "G", "unknown_flag": "U", "unknown_none": "U"},
        input_origins={
            "count": frozenset({"read.output.count"}),
            "unknown_flag": frozenset(),
            "unknown_none": frozenset(),
        },
    )
    assert analysis.value is value
    assert analysis.provenance == "U"


def test_explicit_compatibility_mode_can_ground_conditional_literals():
    analysis = evaluate_with_provenance(
        '"go1.20" if go_date < curl_date else "curl 8.0.0"',
        release_inputs(),
        input_origins=release_origins(),
        inherit_grounded_literals=True,
    )
    assert analysis.value == "go1.20"
    assert analysis.provenance == "G"
    # Compatibility mode affects only provenance.  Without label-binding validation these
    # arbitrary string constants still have no receipt origin.
    assert analysis.origin_shape == frozenset()


@pytest.mark.parametrize("expression", [
    '"fake"',
    '"fake" if 1 < 2 else "other"',
])
def test_bare_and_constant_selected_literals_remain_ungrounded(expression):
    analysis = evaluate_with_provenance(expression, {})
    assert analysis.provenance == "C"
    assert analysis.origin_shape == frozenset()


def test_arbitrary_literals_do_not_inherit_a_grounded_condition_by_default():
    analysis = evaluate_with_provenance(
        '"fake" if left < right else "other"',
        {"left": 1, "right": 2},
        input_origins={"left": frozenset({"left.output.n"}), "right": frozenset({"right.output.n"})},
    )
    assert analysis.value == "fake"
    assert analysis.provenance == "C"
    assert analysis.origin_shape == frozenset()


def test_compatibility_mode_still_rejects_literals_selected_by_constant_conditions():
    analysis = evaluate_with_provenance(
        '"fake" if 1 < 2 else "other"',
        {},
        inherit_grounded_literals=True,
    )
    assert analysis.provenance == "C"
    assert analysis.origin_shape == frozenset()


def test_date_difference_math_is_grounded_and_carries_both_origins():
    analysis = evaluate_with_provenance(
        "days_between(curl_date, go_date)",
        release_inputs(),
        input_origins=release_origins(),
    )
    assert analysis.value == 47
    assert analysis.provenance == "G"
    assert analysis.origin_shape == frozenset({"go_release.output.date", "curl_release.output.date"})


def test_non_json_scalar_literals_are_rejected():
    with pytest.raises(ComputeError, match="literal type ellipsis is not allowed"):
        evaluate("...")


def test_date_parse_helpers_return_iso_dates():
    assert evaluate('parse_date("February 1, 2023")') == "2023-02-01"
    assert evaluate('fromisoformat("2023-02-01T10:20:30Z")') == "2023-02-01"
    assert evaluate('strptime("01 Feb 2023", "%d %b %Y")') == "2023-02-01"
    assert evaluate('date_diff_days("2023-03-20", parse_date("February 1, 2023"))') == 47
    with pytest.raises(ComputeError):
        evaluate('fromisoformat("February 1, 2023")')
    with pytest.raises(ComputeError):
        evaluate('strptime("not a date", "%d %b %Y")')


@pytest.mark.parametrize("helper", ("parse_date", "fromisoformat"))
@pytest.mark.parametrize("value", ("2026-W49", "2026W49", "2024-W01-12:00"))
def test_iso_week_dates_without_an_explicit_weekday_are_rejected(helper, value):
    with pytest.raises(ComputeError, match="incomplete ISO week date"):
        evaluate(f'{helper}("{value}")')


@pytest.mark.parametrize("helper", ("parse_date", "fromisoformat"))
@pytest.mark.parametrize("value", ("2026-W49-1", "2026W491"))
def test_complete_iso_week_dates_are_accepted(helper, value):
    assert evaluate(f'{helper}("{value}")') == "2026-11-30"


@pytest.mark.parametrize("helper", ("parse_date", "fromisoformat"))
@pytest.mark.parametrize("value", ("2024-W01-1T12:00", "2024-W01-1 12:00"))
def test_complete_iso_week_datetimes_with_an_explicit_separator_are_accepted(helper, value):
    assert evaluate(f'{helper}("{value}")') == "2024-01-01"


def test_comma_separated_integer_can_be_parsed_through_bounded_replace():
    analysis = evaluate_with_provenance(
        'int(count_text.replace(",", ""))',
        {"count_text": "144,697"},
        input_origins={"count_text": frozenset({"read.output.count_text"})},
    )
    assert analysis.value == 144697
    assert analysis.provenance == "G"
    assert analysis.origin_shape == frozenset({"read.output.count_text"})

    direct = evaluate_with_provenance(
        'int(replace(count_text, ",", ""))',
        {"count_text": "144,697"},
        input_origins={"count_text": frozenset({"read.output.count_text"})},
    )
    assert direct.value == 144697
    assert direct.provenance == "G"


def test_replace_expansion_is_bounded_before_allocation():
    with pytest.raises(ComputeError, match="replaced string exceeds safety size limit"):
        evaluate('"xx".replace("x", padding, 1)', {"padding": "y" * 25_000})
    with pytest.raises(ComputeError, match="replaced string exceeds safety size limit"):
        evaluate('replace("xx", "x", padding, 1)', {"padding": "y" * 25_000})


def test_dict_and_list_literals_preserve_per_leaf_provenance():
    analysis = analyze_release(
        '{"gap": days_between(curl_date, go_date),'
        ' "winner": "go1.20" if go_date < curl_date else "curl 8.0.0",'
        ' "constant": 47}'
    )
    assert analysis.value == {"gap": 47, "winner": "go1.20", "constant": 47}
    assert analysis.provenance == {"gap": "G", "winner": "G", "constant": "C"}
    assert analysis.origin_shape["gap"] == frozenset({"go_release.output.date", "curl_release.output.date"})

    as_list = analyze_release(
        '["go1.20" if go_date < curl_date else "curl 8.0.0", days_between(curl_date, go_date)]'
    )
    assert as_list.provenance == ["G", "G"]


def test_comparison_and_boolean_logic_derive_from_grounded_operands():
    comparison = evaluate_with_provenance(
        "go_date < curl_date",
        release_inputs(),
        input_origins=release_origins(),
    )
    assert comparison.value is True
    assert comparison.provenance == "G"

    constant_comparison = evaluate_with_provenance("1 < 2", {})
    assert constant_comparison.value is True
    assert constant_comparison.provenance == "C"

    boolean = evaluate_with_provenance(
        "left < right and right > 0",
        {"left": 1, "right": 2},
        input_origins={"left": frozenset({"left.output.n"}), "right": frozenset({"right.output.n"})},
    )
    assert boolean.value is True
    assert boolean.provenance == "G"


def row_inputs_and_origins():
    rows = [
        {"name": "Alpha", "price": 8},
        {"name": "Beta", "price": 2},
    ]
    origins = {
        "rows": [
            {
                "name": frozenset({"read.output.0.name"}),
                "price": frozenset({"read.output.0.price"}),
            },
            {
                "name": frozenset({"read.output.1.name"}),
                "price": frozenset({"read.output.1.price"}),
            },
        ]
    }
    return rows, origins


def test_min_max_and_sorted_preserve_selected_element_provenance():
    rows, origins = row_inputs_and_origins()
    highest = evaluate_with_provenance('max(rows, key="price")["name"]', {"rows": rows}, input_origins=origins)
    assert highest.value == "Alpha"
    assert highest.provenance == "G"
    assert "read.output.0.name" in highest.origin_shape
    assert "read.output.1.name" not in highest.origin_shape

    lowest = evaluate_with_provenance('min(rows, key="price")["name"]', {"rows": rows}, input_origins=origins)
    assert lowest.value == "Beta"
    assert lowest.provenance == "G"
    assert "read.output.1.name" in lowest.origin_shape

    ordered = evaluate_with_provenance('sorted(rows, key="price")[0]["name"]', {"rows": rows}, input_origins=origins)
    assert ordered.value == "Beta"
    assert ordered.provenance == "G"


def test_get_on_none_returns_default_without_engine_rewrite():
    assert evaluate('get(row, "file_name", None)', {"row": None}) is None
    assert evaluate('get(row, "file_name", "fallback")', {"row": None}) == "fallback"


def test_get_missing_none_and_split_results_follow_grounded_data():
    origins = {"row": frozenset({"read.output.row"})}
    missing = evaluate_with_provenance(
        'get(row, "missing", None)',
        {"row": {"present": 1}},
        input_origins=origins,
    )
    assert missing.value is None
    assert missing.provenance == "G"
    assert missing.origin_shape == frozenset({"read.output.row"})

    split = evaluate_with_provenance(
        'split(text, ",")',
        {"text": "a,b,c"},
        input_origins={"text": frozenset({"read.output.text"})},
    )
    assert split.value == ["a", "b", "c"]
    assert split.provenance == ["G", "G", "G"]


# ---------------------------------------------------------------- adversarial grounding regressions


def test_go120_and_go12_version_tokens_do_not_collide():
    inputs = release_inputs()
    origins = release_origins()
    for label, goal_label in (("go12.0", "go1.20"), ("go1.20", "go12.0")):
        analysis = evaluate_with_provenance(
            f'"{label}" if go_date < curl_date else "curl 8.0.0"',
            inputs,
            input_origins=origins,
            goal_text=f"Which of {goal_label} and curl version 8.0.0 was released earlier?",
            label_binding=lambda *args: True,
        )
        assert analysis.provenance != "G"


def release_record_inputs():
    return {
        "go": {"date": "2023-02-01"},
        "curl": {"date": "2023-03-20"},
    }


def release_record_origins():
    return {
        "go": {"date": frozenset({"go_release.output.date"})},
        "curl": {"date": frozenset({"curl_release.output.date"})},
    }


def analyze_release_records(expression):
    return evaluate_with_provenance(
        expression,
        release_record_inputs(),
        input_origins=release_record_origins(),
        goal_text=RELEASE_GOAL,
        label_binding=release_label_binding,
    )


def test_min_can_promote_a_candidate_label_only_when_binding_direction_and_origins_are_valid():
    analysis = analyze_release_records(
        'min([{"name": "go1.20", "date": go["date"]},'
        ' {"name": "curl 8.0.0", "date": curl["date"]}], key="date")["name"]'
    )
    assert analysis.value == "go1.20"
    assert analysis.provenance == "G"


def test_min_cannot_promote_a_swapped_planner_written_candidate_label():
    analysis = analyze_release_records(
        'min([{"name": "curl 8.0.0", "date": go["date"]},'
        ' {"name": "go1.20", "date": curl["date"]}], key="date")["name"]'
    )
    assert analysis.value == "curl 8.0.0"
    assert analysis.provenance != "G"


def test_sorted_does_not_promote_planner_written_labels_without_a_unique_requested_extremum():
    analysis = analyze_release_records(
        'sorted([{"name": "go1.20", "date": go["date"]},'
        ' {"name": "curl 8.0.0", "date": curl["date"]}], key="date")[0]["name"]'
    )
    assert analysis.value == "go1.20"
    assert analysis.provenance != "G"


def test_replace_cannot_launder_an_invented_nonempty_constant():
    inputs = {"text": "release date: February 1, 2023"}
    origins = {"text": frozenset({"read.output.text"})}
    for expression in (
        'replace(text, text, "TOTALLY INVENTED")',
        'text.replace(text, "TOTALLY INVENTED")',
    ):
        analysis = evaluate_with_provenance(expression, inputs, input_origins=origins)
        assert analysis.value == "TOTALLY INVENTED"
        assert analysis.provenance != "G"
        assert analysis.origin_shape is None


def test_replace_noop_never_borrows_grounding_from_the_old_operand():
    analysis = evaluate_with_provenance(
        'replace("pending", x, "")',
        {"x": "complete"},
        input_origins={"x": frozenset({"read.output.x"})},
    )
    assert analysis.value == "pending"
    assert analysis.provenance == "C"
    assert analysis.origin_shape == frozenset()


def test_replace_exceptions_for_noop_removal_and_grounded_replacement():
    origins = {
        "text": frozenset({"read.output.text"}),
        "count_text": frozenset({"read.output.count_text"}),
        "replacement": frozenset({"read.output.replacement"}),
    }
    inputs = {"text": "alpha", "count_text": "144,697", "replacement": "beta"}

    noop = evaluate_with_provenance(
        'replace(text, "missing", "TOTALLY INVENTED")', inputs, input_origins=origins,
    )
    assert noop.value == "alpha"
    assert noop.provenance == "G"
    assert noop.origin_shape == frozenset({"read.output.text"})

    removal = evaluate_with_provenance(
        'int(count_text.replace(",", ""))', inputs, input_origins=origins,
    )
    assert removal.value == 144697
    assert removal.provenance == "G"
    assert removal.origin_shape == frozenset({"read.output.count_text"})

    grounded = evaluate_with_provenance(
        'replace(text, "alpha", replacement)', inputs, input_origins=origins,
    )
    assert grounded.value == "beta"
    assert grounded.provenance == "G"
    assert grounded.origin_shape == frozenset({"read.output.text", "read.output.replacement"})


def test_non_string_dict_keys_are_rejected_in_literals_and_inputs():
    with pytest.raises(ComputeError, match="dict keys must be strings"):
        evaluate('{"1": "fake", 1: text}["1"]', {"text": "page text"})
    with pytest.raises(ComputeError, match="non-string key"):
        evaluate("value", {"value": {"1": "fake", 1: "page text"}})


def test_strptime_rejects_formats_that_do_not_determine_a_complete_date():
    for fmt in ("%Y", "%H:%M", "%m-%d", "%j", "%V %u"):
        with pytest.raises(ComputeError, match="does not determine a complete date"):
            evaluate(f'strptime("2023", "{fmt}")')


def test_strptime_accepts_explicitly_complete_date_formats():
    assert evaluate('strptime("2024-02-03", "%F")') == "2024-02-03"
    assert evaluate('strptime("02/03/24", "%D")') == "2024-02-03"
    assert evaluate('strptime("2024 034", "%Y %j")') == "2024-02-03"
    assert evaluate('strptime("2020 53 5", "%G %V %u")') == "2021-01-01"
    assert evaluate('strptime("03 Feb 2024", "%d %b %Y")') == "2024-02-03"
