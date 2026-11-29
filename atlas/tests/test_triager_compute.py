import pytest

from atlas.triager.compute import ComputeError, evaluate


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
        evaluate("'" + ("x" * 10050) + "'", {})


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
    inputs = {"parts": ["x" * 5000, "y" * 5000, "z"]}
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
