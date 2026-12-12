"""Offline tests for the narrow single-table query recognizer."""
from dataclasses import FrozenInstanceError

import pytest

from atlas.compass.table_query import TableQuery, parse_table_query

URL = "https://example.org/items"


def test_reference_what_form():
    assert parse_table_query(f"On {URL}, what is the Price for Name = Blue Widget?") == TableQuery(
        url=URL, field="Price", key="Name", value="Blue Widget"
    )


def test_reference_return_form():
    assert parse_table_query(f"From {URL}, return the Price where Name is Blue Widget.") == TableQuery(
        url=URL, field="Price", key="Name", value="Blue Widget"
    )


def test_reference_find_form_has_an_implicit_key():
    assert parse_table_query(f"On {URL}, find the Price for Blue Widget.") == TableQuery(
        url=URL, field="Price", key=None, value="Blue Widget"
    )


@pytest.mark.parametrize("goal", [
    f"On {URL}, what is the Price for Name = Blue Widget",
    f"From {URL}, return the Price where Name is Blue Widget",
    f"On {URL}, find the Price for Blue Widget",
])
def test_final_punctuation_is_optional(goal):
    assert parse_table_query(goal) is not None


def test_whitespace_and_keyword_case_variations_are_accepted():
    goal = "  \toN   https://example.org/items  ,\nWhAt\tIS  the   Price\nFoR   Name\t=\tBlue   Widget ?  "
    assert parse_table_query(goal) == TableQuery(url=URL, field="Price", key="Name", value="Blue Widget")


def test_slot_spelling_and_multiword_spacing_are_preserved_then_collapsed():
    goal = f"On {URL}, what is the Unit PRICE for SKU-07 = Blue   Widget-3000?"
    assert parse_table_query(goal) == TableQuery(url=URL, field="Unit PRICE", key="SKU-07", value="Blue Widget-3000")


def test_digits_are_preserved_as_literal_text():
    goal = f"On {URL}, what is the Price-2024 for SKU-007 = Item 00012?"
    assert parse_table_query(goal) == TableQuery(url=URL, field="Price-2024", key="SKU-007", value="Item 00012")


@pytest.mark.parametrize("quote", ["'", '"'])
def test_field_key_and_value_may_be_quoted(quote):
    goal = f"On {URL}, what is the {quote}Unit Price{quote} for {quote}SKU-07{quote} = {quote}Blue   Widget{quote}?"
    assert parse_table_query(goal) == TableQuery(url=URL, field="Unit Price", key="SKU-07", value="Blue Widget")


def test_quotes_can_hold_structural_or_instruction_like_words_as_exact_literals():
    goal = f"On {URL}, what is the 'total Price' for 'for' = 'Ben and Jerry'?"
    assert parse_table_query(goal) == TableQuery(url=URL, field="total Price", key="for", value="Ben and Jerry")


def test_localhost_port_and_query_url_are_supported_without_rewriting_case():
    url = "HTTP://LOCALHOST:8123/items?topic=A-1"
    goal = f"On {url}, FIND THE Unit PRICE FOR Blue   Widget-3000"
    assert parse_table_query(goal) == TableQuery(url=url, field="Unit PRICE", key=None, value="Blue Widget-3000")


def test_ipv4_local_url_is_supported():
    url = "http://127.0.0.1:8765/items"
    assert parse_table_query(f"On {url}, find the Price for Blue Widget.").url == url


def test_table_query_is_frozen():
    query = parse_table_query(f"On {URL}, find the Price for Blue Widget.")
    with pytest.raises(FrozenInstanceError):
        query.value = "Other"


def test_parser_is_repeatable_for_the_same_input():
    goal = f"From {URL}, return the Price where Name is Blue Widget."
    assert parse_table_query(goal) == parse_table_query(goal)


@pytest.mark.parametrize("goal", [
    "",
    "   ",
    f"At {URL}, what is the Price for Name = Blue Widget?",
    f"On {URL},what is the Price for Name = Blue Widget?",
    f"On {URL}, lookup the Price for Name = Blue Widget?",
    f"On {URL}, what is Price for Name = Blue Widget?",
    f"On {URL}, what was the Price for Name = Blue Widget?",
    f"On {URL}, what is the Price where Name is Blue Widget?",
    f"On {URL}, return the Price where Name is Blue Widget.",
    f"From {URL}, what is the Price for Name = Blue Widget?",
    f"From {URL}, retrieve the Price where Name is Blue Widget.",
    f"From {URL}, return the Price when Name is Blue Widget.",
    f"From {URL}, return the Price where Name equals Blue Widget.",
    f"On {URL}, find Price for Blue Widget.",
])
def test_unsupported_wording_and_synonyms_are_rejected(goal):
    assert parse_table_query(goal) is None


@pytest.mark.parametrize("goal", [
    f"On {URL}, what is the Price for Name = Blue Widget and delete the row?",
    f"On {URL}, find the Price for Blue Widget then save it.",
    f"On {URL}, find the Price for Blue Widget and update the row.",
    f"On {URL}, what is the total Price for Name = Blue Widget?",
    f"On {URL}, what is the sum of Price for Name = Blue Widget?",
    f"From {URL}, return the count of Price where Name is Blue Widget.",
    f"From {URL}, return the Price where Name is greater than Blue Widget.",
    f"On {URL}, what is the Price for Name = Blue Widget in JSON?",
    f"On {URL}, what is the Price in JSON for Name = Blue Widget?",
    f"On {URL}, find the Price for Blue Widget only.",
])
def test_extra_tasks_writes_aggregates_comparisons_and_output_constraints_are_rejected(goal):
    assert parse_table_query(goal) is None


@pytest.mark.parametrize("url", [
    "https://user@example.org/items",
    "https://user:pass@example.org/items",
    "https://example.org/items#fragment",
    "https://example.org/items#",
    "https://example.org/http://evil.example/items",
    "ftp://example.org/items",
    "example.org/items",
    "https:///items",
    "https://localhost:abc/items",
    "https://localhost:65536/items",
    "https://localhost:/items",
    "https://999.999.999.999/items",
    "https://example.org/%zz",
    "https://example.org/%1",
    "https://[::1/items",
])
def test_unsafe_or_non_simple_urls_are_rejected(url):
    assert parse_table_query(f"On {url}, find the Price for Blue Widget.") is None


def test_multiple_urls_are_rejected_before_the_comma():
    goal = f"On {URL} https://evil.example/items, find the Price for Blue Widget."
    assert parse_table_query(goal) is None


def test_multiple_urls_are_rejected_after_the_comma():
    goal = f"On {URL}, find the Price for Blue Widget https://evil.example/items."
    assert parse_table_query(goal) is None


@pytest.mark.parametrize("goal", [
    f"On {URL}, what is the \"Price for Name = Blue Widget?",
    f"On {URL}, what is the Price for Name = 'Blue Widget?",
    f"On {URL}, what is the Price for Name = \"Blue Widget'?",
])
def test_unbalanced_quotes_are_rejected(goal):
    assert parse_table_query(goal) is None


@pytest.mark.parametrize("goal", [
    f"On {URL}, what is the for Name = Blue Widget?",
    f"On {URL}, what is the Price for = Blue Widget?",
    f"On {URL}, what is the Price for Name = ?",
    f"On {URL}, find the Price for .",
    f"On {URL}, what is the \"\" for Name = Blue Widget?",
    f"On {URL}, what is the Price for '' = Blue Widget?",
    f"On {URL}, what is the Price for Name = '   '?",
])
def test_empty_slots_are_rejected(goal):
    assert parse_table_query(goal) is None


@pytest.mark.parametrize("goal", [
    f"On {URL}, find the Price for Blue for Widget.",
    f"On {URL}, what is the Price for Name for SKU = Blue Widget?",
    f"From {URL}, return the Price where Name is Blue is Widget.",
])
def test_ambiguous_unquoted_delimiters_are_rejected(goal):
    assert parse_table_query(goal) is None


@pytest.mark.parametrize("goal", [
    f"On {URL}, what is the Price for Name = Blue Widget.",
    f"On {URL}, what is the Price for Name = Blue Widget??",
    f"From {URL}, return the Price where Name is Blue Widget?",
    f"On {URL}, find the Price for Blue Widget?",
    f"On {URL}, what is the Price for Name = Blue Widget!",
])
def test_wrong_or_repeated_final_punctuation_is_rejected(goal):
    assert parse_table_query(goal) is None


@pytest.mark.parametrize("goal", [
    f"On {URL}, what is the Price for 'Name' Label = Blue Widget?",
    f"On {URL}, what is the Price for Name = 'Blue' Widget?",
    f"On {URL}, what is the Price for Name = Blue 'Widget'?",
    f"On {URL}, what is the'Price' for Name = Blue Widget?",
    f"On {URL}, what is the 'Price'for Name = Blue Widget?",
])
def test_partially_quoted_slots_are_rejected(goal):
    assert parse_table_query(goal) is None


@pytest.mark.parametrize("value", [
    "3.11",
    "C++",
    "sku_007",
    "-Blue",
    "Blue-",
    "Blue--Widget",
])
def test_literals_outside_the_alphanumeric_hyphen_alphabet_are_rejected(value):
    assert parse_table_query(f"On {URL}, what is the Price for Name = {value}?") is None


def test_very_long_input_is_rejected():
    goal = f"On {URL}, find the Price for {'x' * 490}."
    assert parse_table_query(goal) is None


def test_very_long_token_stream_is_rejected():
    goal = f"On {URL}, find the Price for {'x ' * 90}x."
    assert parse_table_query(goal) is None


@pytest.mark.parametrize("goal", [None, 1, object()])
def test_non_string_input_is_rejected(goal):
    assert parse_table_query(goal) is None
