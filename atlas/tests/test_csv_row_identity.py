"""A record read from a downloaded CSV must take all its table values from one row."""
import pytest

from atlas import scriptgen

LINES = ["State,2010,2020", "Alabama,4779736,5024279", "Alaska,710231,733391", "Arizona,\"6,392,017\",7151502"]


def res(**over):
    return {"downloads": [{"direct": True, "parse": "csv", "content_truncated": False, "content_lines": LINES, **over}]}


@pytest.mark.parametrize("record", [
    {"state": "Alabama", "pop": 5024279},
    {"state": "Arizona", "pop_2010": "6392017"},
    {"state": "Alaska", "year": 2020, "pop": "733391"},  # wide-to-long: the header cell is not a row value
    {"state": "Alaska", "change": 23160},  # a computed value is not in the table, so only the state is checked
    {"state": "Alaska", "seen": True, "pop": None},
])
def test_single_row_records_pass(record):
    assert scriptgen._csv_row_mix_error([record], res()) is None


def test_cells_stitched_from_two_rows_are_refused():
    why = scriptgen._csv_row_mix_error([{"state": "Alabama", "pop": 5024279}, {"state": "Alabama", "pop": 733391}], res())
    assert why and why.startswith("record 1") and "different rows" in why


@pytest.mark.parametrize("over", [{"content_truncated": True}, {"parse": "json"}, {"direct": False}])
def test_unverifiable_documents_are_not_checked(over):
    assert scriptgen._csv_row_mix_error([{"state": "Alabama", "pop": 733391}], res(**over)) is None


def test_two_documents_are_not_checked():
    two = res()
    two["downloads"] *= 2
    assert scriptgen._csv_row_mix_error([{"state": "Alabama", "pop": 733391}], two) is None
