"""Regression tests for real-world compute accuracy and provenance precision."""

from datetime import date

import pytest

from atlas.compass.compute import ComputeError, evaluate, evaluate_with_provenance


RFC_GOAL = (
    "Count Standards Track cards (Internet Standard or Proposed Standard) and copy "
    "publication month/year values from the RFC document-summary cards."
)


def analyze(expression, inputs=None, origins=None, goal_text=""):
    return evaluate_with_provenance(
        expression,
        inputs or {},
        input_origins=origins or {},
        goal_text=goal_text,
    )


@pytest.mark.parametrize(("text", "expected"), [
    ("July 1997", "1997-07-01"),
    ("August 1982", "1982-08-01"),
    ("Nov 1987", "1987-11-01"),
    ("1997-07", "1997-07-01"),
])
@pytest.mark.parametrize("helper", ("date_iso", "parse_date"))
def test_month_year_dates_parse_to_the_first_of_the_month(helper, text, expected):
    assert evaluate(f"{helper}({text!r})") == expected


def test_month_year_dates_participate_in_date_differences():
    expected = (date(1997, 7, 1) - date(1987, 11, 1)).days
    assert evaluate('date_diff_days("1997-07", "Nov 1987")') == expected
    assert evaluate('days_between("July 1997", "1987-11")') == expected

    analysis = analyze(
        "date_diff_days(rfc2181_date, base_date)",
        {"base_date": "November 1987", "rfc2181_date": "July 1997"},
        {
            "base_date": frozenset({"rfc1034.output.publication_month"}),
            "rfc2181_date": frozenset({"rfc2181.output.publication_month"}),
        },
    )
    assert analysis.value == expected
    assert analysis.provenance == "G"
    assert analysis.origin_shape == frozenset({
        "rfc1034.output.publication_month",
        "rfc2181.output.publication_month",
    })


@pytest.mark.parametrize("helper", ("date_iso", "parse_date"))
@pytest.mark.parametrize("text", [
    "1997",
    "1997-00",
    "1997-13",
    "Smarch 1997",
    "2024-W01",
    "released during July 1997",
    "July 1997 and August 1997",
])
def test_month_year_dates_still_reject_non_dates_prose_and_incomplete_values(helper, text):
    with pytest.raises(ComputeError):
        evaluate(f"{helper}({text!r})")


@pytest.mark.parametrize("old", ["\u00a0", "\u202f", "\u2009", "\t", "\n", "\r", "  "])
@pytest.mark.parametrize("new", ["", " "])
def test_whitespace_normalizing_replace_preserves_grounded_provenance(old, new):
    text = "alpha" + old + "beta"
    inputs = {"identifier": text}
    origins = {"identifier": frozenset({"read.output.identifier"})}

    analysis = analyze(
        f"replace(identifier, {old!r}, {new!r})",
        inputs,
        origins,
    )

    assert analysis.value == text.replace(old, new)
    assert analysis.provenance == "G"
    assert analysis.origin_shape == frozenset({"read.output.identifier"})


def test_whitespace_normalizing_replace_method_preserves_receiver_origins():
    inputs = {"identifier": "RFC\u00a08259"}
    origins = {"identifier": frozenset({"read.output.identifier"})}

    analysis = analyze("identifier.replace('\\u00a0', ' ')", inputs, origins)

    assert analysis.value == "RFC 8259"
    assert analysis.provenance == "G"
    assert analysis.origin_shape == frozenset({"read.output.identifier"})


@pytest.mark.parametrize("expression", [
    'replace(identifier, "a", "fabricated")',
    'replace(identifier, "a", " ")',
])
def test_replace_does_not_launder_non_whitespace_edits(expression):
    inputs = {"identifier": "alpha"}
    origins = {"identifier": frozenset({"read.output.identifier"})}

    analysis = analyze(expression, inputs, origins)

    assert analysis.provenance != "G"
    assert analysis.origin_shape is None


def rfc_status_inputs():
    return {
        "a": {"status": "Internet Standard"},
        "b": {"status": "Proposed Standard"},
        "c": {"status": "Internet Standard"},
    }


def rfc_status_origins():
    return {
        "a": {"status": frozenset({"rfc1034.output.status"})},
        "b": {"status": frozenset({"rfc1035.output.status"})},
        "c": {"status": frozenset({"rfc2181.output.status"})},
    }


def test_grounded_membership_against_constant_status_list_is_grounded():
    analysis = analyze(
        "a['status'] in ['Internet Standard', 'Proposed Standard']",
        rfc_status_inputs(),
        rfc_status_origins(),
        goal_text=RFC_GOAL,
    )

    assert analysis.value is True
    assert analysis.provenance == "G"
    assert analysis.origin_shape == frozenset({"rfc1034.output.status"})


def test_int_of_grounded_membership_booleans_sums_with_all_receipt_origins():
    expression = (
        "int(a['status'] in ['Internet Standard', 'Proposed Standard'])"
        " + int(b['status'] in ['Internet Standard', 'Proposed Standard'])"
        " + int(c['status'] in ['Internet Standard', 'Proposed Standard'])"
    )

    analysis = analyze(expression, rfc_status_inputs(), rfc_status_origins(), goal_text=RFC_GOAL)

    assert analysis.value == 3
    assert analysis.provenance == "G"
    assert analysis.origin_shape == frozenset({
        "rfc1034.output.status",
        "rfc1035.output.status",
        "rfc2181.output.status",
    })


def test_standards_track_count_leaf_in_object_output_is_grounded():
    expression = (
        '{"standards_track_count": int(a["status"] in ["Internet Standard", "Proposed Standard"])'
        ' + int(b["status"] in ["Internet Standard", "Proposed Standard"])'
        ' + int(c["status"] in ["Internet Standard", "Proposed Standard"])}'
    )

    analysis = analyze(expression, rfc_status_inputs(), rfc_status_origins(), goal_text=RFC_GOAL)

    assert analysis.value == {"standards_track_count": 3}
    assert analysis.provenance == {"standards_track_count": "G"}
    assert analysis.origin_shape == {"standards_track_count": frozenset({
        "rfc1034.output.status",
        "rfc1035.output.status",
        "rfc2181.output.status",
    })}


@pytest.mark.parametrize("container", ("['a', 'b']", "('a', 'b')", "'abc'"))
def test_membership_constant_containers_do_not_become_goal_label_evidence(container):
    analysis = analyze(
        f"x in {container}",
        {"x": "a"},
        {"x": frozenset({"read.output.x"})},
        goal_text="choose a",
    )

    assert analysis.value is True
    assert analysis.provenance == "G"
    assert analysis.origin_shape == frozenset({"read.output.x"})


def test_constant_membership_comparison_remains_constant_even_when_labels_match_goal():
    analysis = analyze("'a' in ['a', 'b']", goal_text="choose a")

    assert analysis.value is True
    assert analysis.provenance == "C"
    assert analysis.origin_shape == frozenset()


def test_ungrounded_membership_input_remains_ungrounded():
    analysis = analyze(
        "x in ['a', 'b']",
        {"x": "a"},
        {"x": None},
    )

    assert analysis.value is True
    assert analysis.provenance == "U"
    assert analysis.origin_shape is None


def test_binary_indicator_ifexp_inherits_grounded_membership_provenance():
    expression = "1 if a['status'] in ['Internet Standard', 'Proposed Standard'] else 0"

    analysis = analyze(expression, rfc_status_inputs(), rfc_status_origins(), goal_text=RFC_GOAL)

    assert analysis.value == 1
    assert analysis.provenance == "G"
    assert analysis.origin_shape == frozenset({"rfc1034.output.status"})


def test_inverted_binary_indicator_ifexp_is_also_grounded():
    expression = "0 if a['status'] in ['Internet Standard', 'Proposed Standard'] else 1"

    analysis = analyze(expression, rfc_status_inputs(), rfc_status_origins(), goal_text=RFC_GOAL)

    assert analysis.value == 0
    assert analysis.provenance == "G"
    assert analysis.origin_shape == frozenset({"rfc1034.output.status"})


def test_arbitrary_integer_conditional_never_becomes_grounded():
    expression = "42 if a['status'] in ['Internet Standard', 'Proposed Standard'] else 99"

    analysis = analyze(expression, rfc_status_inputs(), rfc_status_origins(), goal_text=RFC_GOAL)

    assert analysis.value == 42
    assert analysis.provenance != "G"
    assert analysis.origin_shape == frozenset()


def test_binary_indicator_with_ungrounded_test_remains_ungrounded():
    analysis = analyze(
        "1 if x in ['a', 'b'] else 0",
        {"x": "a"},
        {"x": None},
    )

    assert analysis.value == 1
    assert analysis.provenance == "U"
    assert analysis.origin_shape is None


def test_binary_indicator_with_constant_test_remains_constant():
    analysis = analyze("1 if 'a' in ['a', 'b'] else 0", goal_text="choose a")

    assert analysis.value == 1
    assert analysis.provenance == "C"
    assert analysis.origin_shape == frozenset()


@pytest.mark.parametrize("expr", [
    "1 if row == row else 0",
    "1 if [row] else 0",
    "1 if (row,) else 0",
    "1 if {'k': row} else 0",
    "1 if f'prefix-{row}' else 0",
    "1 if (row or True) else 0",
    "1 if (row or [row]) else 0",
    "1 if row and False else 0",
    "1 if row in [] else 0",
    "1 if row not in [] else 0",
    "1 if not (row and False) else 0",
    "1 if row or not row else 0",
    "1 if row and not row else 0",
    "1 if row in () else 0",
    "1 if row in {} else 0",
])
def test_binary_indicator_rejects_tautological_guards(expr):
    for row_val in ("alpha", ""):
        analysis = analyze(expr, {"row": row_val}, {"row": frozenset({"step-1"})})
        assert analysis.provenance == "C"
        assert analysis.origin_shape == frozenset()


def test_whitespace_replace_merges_grounded_count_origin():
    analysis = analyze(
        "replace(a['name'], '\\u00a0', ' ', b['limit'])",
        {"a": {"name": "a\u00a0b\u00a0c"}, "b": {"limit": 1}},
        {"a": {"name": frozenset({"step-a"})}, "b": {"limit": frozenset({"step-b"})}},
    )

    assert analysis.value == "a b\u00a0c"
    assert analysis.provenance == "G"
    assert analysis.origin_shape == frozenset({"step-a", "step-b"})


def test_re_extract_allows_finite_fixed_literal_month_alternation():
    pat = "(January|February|March|April|May|June|July|August|September|October|November|December) [0-9]{4}"
    assert evaluate(f"re_extract(text, {pat!r})", {"text": "Published: November 1987 (RFC 1035)"}) == "November 1987"
    assert evaluate(f"re_extract(text, {pat!r})", {"text": "Published: July 1997"}) == "July 1997"


def test_strptime_accepts_month_year_formats():
    assert evaluate('strptime("November 1987", "%B %Y")') == "1987-11-01"
    assert evaluate('strptime("Jul 1997", "%b %Y")') == "1997-07-01"


def test_canonical_month_lookup_dict_dispatch_stays_grounded():
    expr = (
        "get({'January':1,'February':2,'March':3,'April':4,'May':5,'June':6,"
        "'July':7,'August':8,'September':9,'October':10,'November':11,'December':12}, "
        "split(doc['publication_month'], ' ')[0])"
    )
    analysis = analyze(
        expr,
        {"doc": {"publication_month": "July 1997"}},
        {"doc": {"publication_month": frozenset({"read-2181"})}},
    )
    assert analysis.value == 7
    assert analysis.provenance == "G"
    assert analysis.origin_shape == frozenset({"read-2181"})

    # Arbitrary non-calendar numeric dict lookup still fails closed.
    bad = analyze(
        "get({'alpha': 42, 'beta': 99}, doc['kind'])",
        {"doc": {"kind": "alpha"}},
        {"doc": {"kind": frozenset({"read-1"})}},
    )
    assert bad.provenance != "G"
    assert bad.origin_shape is None


def test_constant_in_grounded_list_equality_and_dynamic_key_dedup_dict_len_stay_grounded():
    rows = [{"protocol": "tcp", "date": "2008-03-06"}, {"protocol": "udp", "date": "2008-03-06"}]
    origins = {"rows": [{"protocol": frozenset({"r1"}), "date": frozenset({"r1"})},
                        {"protocol": frozenset({"r1"}), "date": frozenset({"r1"})}]}
    goal = "Count how many services have both tcp and udp pairs and distinct registration dates."

    a = analyze("int('tcp' in pluck(rows, 'protocol') and 'udp' in pluck(rows, 'protocol'))",
                {"rows": rows}, origins, goal_text=goal)
    assert a.value == 1 and a.provenance == "G" and a.origin_shape == frozenset({"r1"})

    b = analyze("int(sorted(pluck(rows, 'protocol')) == ['tcp', 'udp'])",
                {"rows": rows}, origins, goal_text=goal)
    assert b.value == 1 and b.provenance == "G" and b.origin_shape == frozenset({"r1"})

    c = analyze("len({rows[0]['date']: True, rows[1]['date']: True})",
                {"rows": rows}, origins, goal_text=goal)
    assert c.value == 1 and c.provenance == "G" and c.origin_shape == frozenset({"r1"})
