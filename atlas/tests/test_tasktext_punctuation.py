"""Numeric slot-value boundaries must allow sentence punctuation without matching inside longer numbers."""
import re

import pytest

from atlas.tasktext import unique_value_spans, value_match_pattern


def spans(value: str, text: str) -> list[tuple[int, int]]:
    return [(m.start(), m.end()) for m in re.finditer(value_match_pattern(value), text, re.I)]


@pytest.mark.parametrize("value,text", [
    ("14.0.0", "The specification uses Unicode 14.0.0."),
    ("14.0.0", 'The specification uses "Unicode 14.0.0."'),
    ("429", "The response status was 429, so retry later."),
    ("8.5.0", "Install version 8.5.0) before continuing"),
    ("15.01", "The price is 15.01 exactly."),
    ("15.01", "The price is 15.01."),
    ("1,000", "The count is 1,000 exactly."),
    ("1,000", "The count is 1,000."),
    ("2023-03-20", "The release date is 2023-03-20."),
])
def test_numeric_slot_allows_terminal_punctuation_and_matches_full_value(value, text):
    assert len(spans(value, text)) == 1
    assert unique_value_spans(text, [value]) is not None


@pytest.mark.parametrize("value,text", [
    ("15", "The price is 15.01 exactly."),
    ("1", "The count is 1,000 exactly."),
    ("8.0.0", "Install version 8.0.0.1 before continuing."),
    ("2023", "The release date is 2023-03-20."),
    ("03", "The release date is 2023-03-20."),
    ("20", "The release date is 2023-03-20."),
])
def test_numeric_slot_does_not_match_inside_a_longer_number(value, text):
    assert spans(value, text) == []
    assert unique_value_spans(text, [value]) is None


def test_version_prefix_is_not_accepted_before_a_numeric_dot_suffix():
    assert spans("14.0.0", "Unicode 14.0.0.1 is current.") == []
    assert len(spans("14.0.0", "Unicode 14.0.0. is current.")) == 1


def test_time_and_hyphenated_date_numeric_continuations_are_still_rejected():
    assert spans("14", "The meeting starts at 14:30.") == []
    assert spans("2023", "The date is 2023-03-20.") == []
    assert spans("20", "The date is 2023-03-20.") == []


def test_leading_numeric_time_and_date_components_are_not_slot_matches():
    assert spans("4", "The meeting starts at 3:4.") == []
    assert spans("30", "The meeting starts at 14:30.") == []
    assert spans("20", "The date is 2023/03/20.") == []


def test_numeric_colon_and_slash_labels_still_match():
    assert len(spans("429", "status: 429")) == 1
    assert len(spans("429", "/429")) == 1


def test_plain_sentence_commas_and_periods_do_not_block_numeric_slots():
    text = "Status 429, Unicode 14.0.0., and version 8.5.0) are shown."
    assert len(spans("429", text)) == 1
    assert len(spans("14.0.0", text)) == 1
    assert len(spans("8.5.0", text)) == 1
