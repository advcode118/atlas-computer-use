import pytest

from atlas.compass.compute import ComputeError, evaluate, evaluate_with_provenance


def test_compute_arithmetic_comparison_and_field_access():
    rows = [
        {"name": "a", "price": 2.25, "tags": ["x", "y"]},
        {"name": "b", "price": 7.5, "tags": ["z"]},
    ]
    assert evaluate("round(rows[0].price + rows[1].price, 2)", {"rows": rows}) == 9.75
    assert evaluate("rows[1].price > rows[0].price and len(rows) == 2", {"rows": rows}) is True
    assert evaluate("rows[0].tags[1]", {"rows": rows}) == "y"


def test_compute_aggregates_sorting_and_dict_literals():
    rows = [{"name": "low", "price": 2}, {"name": "high", "price": 9}, {"name": "mid", "price": 5}]
    assert evaluate("sum(values)", {"values": [1, 2, 3]}) == 6
    assert evaluate("max(rows, key='price')['name']", {"rows": rows}) == "high"
    assert [r["name"] for r in evaluate("sorted(rows, key='price')", {"rows": rows})] == ["low", "mid", "high"]
    assert evaluate("{'total': sum(v), 'n': len(v)}", {"v": [2, 4]}) == {"total": 6, "n": 2}
    assert evaluate("min(v) <= 2 <= max(v)", {"v": [2, 4]}) is True
    assert evaluate("sum(pluck(rows, 'price'))", {"rows": rows}) == 16
    assert evaluate("sum(rows, key='price')", {"rows": rows}) == 16
    assert evaluate("pluck(where(rows, 'price', '>', 2), 'name')", {"rows": rows}) == ["high", "mid"]
    assert evaluate("first(rows)['name']", {"rows": rows}) == "low"


def _operator_rows():
    return [
        {"name": "alpha-release", "version": "3.11", "channel": "stable"},
        {"name": "beta-release", "version": "3.12", "channel": "beta"},
        {"name": "alpha-archive", "version": "2.7", "channel": "archive"},
    ]


@pytest.mark.parametrize("field,op,target,expected", [
    ("name", "startswith", "alpha", ["alpha-release", "alpha-archive"]),
    ("name", "endswith", "release", ["alpha-release", "beta-release"]),
    ("name", "contains", "beta", ["beta-release"]),
    ("channel", "in", ["stable", "archive"], ["alpha-release", "alpha-archive"]),
    ("channel", "in", ("stable", "archive"), ["alpha-release", "alpha-archive"]),
    ("channel", "in", "stable", ["alpha-release"]),
    ("channel", "not_in", ["beta"], ["alpha-release", "alpha-archive"]),
    ("name", "regex", "^alpha-[a-z]+$", ["alpha-release", "alpha-archive"]),
])
def test_where_text_membership_and_regex_operators(field, op, target, expected):
    rows = _operator_rows()
    expression = f"pluck(where(rows, {field!r}, {op!r}, {target!r}), 'name')"
    assert evaluate(expression, {"rows": rows}) == expected


@pytest.mark.parametrize("pattern", [
    r"(a+)+",
    r"(a|aa)+",
    r".*.*x",
    pytest.param("a" * 161, id="oversized-pattern"),
])
def test_where_regex_rejects_unsafe_or_oversized_patterns(pattern):
    with pytest.raises(ComputeError):
        evaluate("where(rows, 'name', 'regex', pattern)", {"rows": _operator_rows(), "pattern": pattern})


@pytest.mark.parametrize("field,op,target,expected_indexes", [
    ("name", "startswith", "alpha", [0, 2]),
    ("name", "endswith", "release", [0, 1]),
    ("name", "contains", "beta", [1]),
    ("channel", "in", ["stable", "archive"], [0, 2]),
    ("channel", "not_in", ["beta"], [0, 2]),
    ("name", "regex", "^alpha-[a-z]+$", [0, 2]),
])
def test_where_new_operators_keep_grounded_provenance_and_origins(field, op, target, expected_indexes):
    rows = _operator_rows()
    origins = {"rows": [frozenset({"read.rows.0"}), frozenset({"read.rows.1"}), frozenset({"read.rows.2"})]}
    expression = f"where(rows, {field!r}, {op!r}, {target!r})"
    analysis = evaluate_with_provenance(expression, {"rows": rows}, input_origins=origins)
    assert analysis.value == [rows[index] for index in expected_indexes]
    assert analysis.provenance == "G"
    assert analysis.origin_shape == [frozenset({f"read.rows.{index}"}) for index in expected_indexes]


def test_where_operator_with_an_ungrounded_comparison_value_fails_provenance_closed():
    rows = _operator_rows()
    analysis = evaluate_with_provenance(
        "where(rows, 'name', 'contains', target)",
        {"rows": rows, "target": "alpha"},
        input_provenance={"rows": ["G", "G", "G"], "target": "U"},
        input_origins={"rows": [frozenset({"read.rows.0"}), frozenset({"read.rows.1"}), frozenset({"read.rows.2"})],
                       "target": None},
    )
    assert analysis.value == [rows[0], rows[2]]
    assert analysis.provenance == "U"


def test_compute_handles_four_thousand_row_inputs():
    rows = [{"name": f"pkg-{index:04d}", "channel": "stable" if index % 2 == 0 else "beta"}
            for index in range(4000)]
    assert evaluate("len(rows)", {"rows": rows}) == 4000
    assert evaluate("len(where(rows, 'name', 'startswith', 'pkg-3'))", {"rows": rows}) == 1000
    assert evaluate("len(where(rows, 'channel', 'in', ['stable']))", {"rows": rows}) == 2000


def test_compute_collection_limit_accepts_contract_cap_and_rejects_above_it():
    assert evaluate("len(rows)", {"rows": [{"index": index} for index in range(5000)]}) == 5000
    with pytest.raises(ComputeError):
        evaluate("len(rows)", {"rows": [{"index": index} for index in range(5001)]})


def test_join_uses_the_raised_text_budget():
    assert len(evaluate("join(parts)", {"parts": ["x" * 12000, "y" * 13000]})) == 25000
    with pytest.raises(ComputeError, match="joined string exceeds safety size limit"):
        evaluate("join(parts)", {"parts": ["x" * 12000, "y" * 13001]})


def test_zip_total_cell_budget_accepts_30000_cells_and_rejects_more():
    accepted = evaluate("zip(*rows)", {"rows": [[0] * 100 for _ in range(300)]})
    assert len(accepted) == 100
    assert len(accepted[0]) == 300
    with pytest.raises(ComputeError, match="total cell"):
        evaluate("zip(*rows)", {"rows": [[0] * 100 for _ in range(301)]})


@pytest.mark.parametrize("expr", [
    "__import__('os')",
    "open('x')",
    "().__class__",
    "x.__dict__",
    "[v for v in values]",
    "(lambda x: x)(1)",
    "2 ** 999",
    "unknown_name + 1",
])
def test_compute_rejects_unsafe_or_unknown_syntax(expr):
    with pytest.raises(ComputeError):
        evaluate(expr, {"values": [1, 2]})


def test_compute_requires_expression_and_bounds_string_size():
    with pytest.raises(ComputeError):
        evaluate("", {})
    with pytest.raises(ComputeError):
        evaluate("text", {"text": "x" * 25001})


def test_compute_allows_bounded_shifts_formatting_and_joins():
    assert evaluate("1 << 12") == 4096
    assert evaluate("'%s-%03d' % ('part', 7)") == "part-007"
    assert evaluate("join(parts, sep='-')", {"parts": ["a", "b", "c"]}) == "a-b-c"
    assert evaluate("','.join(parts)", {"parts": ["a", "b"]}) == "a,b"


@pytest.mark.parametrize("expr", [
    "[0] * 10**9",
    "'a' * 10**9",
    "[0] * 1000 * 1000",
    "([0] * 1000) * 1000",
    "10**10**10",
    "2**2**2**2**2",
    "1 << 10**9",
    "'%1000000000s' % 'a'",
    "join(parts)",
])
def test_compute_rejects_oversized_results_before_allocation(expr):
    inputs = {"parts": ["x" * 5000, "y" * 5000, "z" * 15001]}
    with pytest.raises(ComputeError):
        evaluate(expr, inputs)


@pytest.mark.parametrize("expr", [
    "sum(parts, start=[])",
    "sum(parts, [])",
    "sum(lists, [])",
    "sum(words)",
    "sum(rows, key='tags')",
    "sum(v, start='')",
    "sum(flags)",
])
def test_compute_sum_rejects_non_numeric_operands(expr):
    inputs = {
        "parts": [[0] * 900] * 20,
        "lists": [[1], [2]],
        "words": ["a", "b"],
        "rows": [{"tags": ["x"]}, {"tags": ["y"]}],
        "v": [1, 2],
        "flags": [True, False],
    }
    with pytest.raises(ComputeError, match="numeric"):
        evaluate(expr, inputs)


def test_compute_sum_accepts_ints_and_floats():
    assert evaluate("sum(v, 0.5)", {"v": [1, 2.25]}) == 3.75


def test_compute_caps_integer_bit_length():
    assert evaluate("1 << 4095") == 2 ** 4095
    with pytest.raises(ComputeError):
        evaluate("1 << 4096")
    with pytest.raises(ComputeError):
        evaluate("(1 << 4095) + (1 << 4095)")
    with pytest.raises(ComputeError):
        evaluate("(1 << 2048) * (1 << 2049)")
