"""Offline tests for fail-closed plain-table evidence lookup."""
from __future__ import annotations

from dataclasses import FrozenInstanceError

import pytest
from render_fixture import render_fixture

from atlas.compass.pagedoc import Page
from atlas.compass.table_evidence import TableHit, lookup_table

pytestmark = pytest.mark.usefixtures("rejected_table_candidate")

URL = "https://example.test/prices"

VALID_TABLE = """
<table>
  <thead>
    <tr><th>Name</th><th>Price</th></tr>
  </thead>
  <tbody>
    <tr><td>Alice Smith</td><td>£12</td></tr>
    <tr><td>Bob</td><td>£9</td></tr>
  </tbody>
</table>
"""


def make_page(body: str, *, status: int = 200, content_type: str = "text/html", asked: str = URL,
              url: str | None = None, rendered: bool = False, visible_text: str | None = None,
              hops: list[str] | None = None) -> Page:
    html = body if "<html" in body[:200].lower() else f"<html><body>{body}</body></html>"
    if status == 200 and content_type == "text/html" and url in (None, asked) and not (rendered or hops or visible_text):
        return render_fixture(asked, html)
    return Page(asked, asked if url is None else url, status, content_type, html,
                rendered=rendered, visible_text=visible_text, hops=hops)


def lookup_valid(page: Page, **kwargs) -> TableHit | None:
    arguments = {"key": "name", "value": "Alice Smith", "field": "price"}
    arguments.update(kwargs)
    return lookup_table(page, **arguments)


def test_static_or_visible_only_snapshots_cannot_authorize_an_answer():
    assert lookup_valid(Page(URL, URL, 200, "text/html", VALID_TABLE)) is None
    assert lookup_valid(Page(URL, URL, 200, "text/html", VALID_TABLE, rendered=True,
                             visible_text="Name\tPrice\nAlice Smith\t£12\nBob\t£9")) is None


def test_exact_single_row_lookup_with_inline_text_and_frozen_hit():
    body = """
    <table>
      <thead><tr><th>Name</th><th>Price</th></tr></thead>
      <tbody>
        <tr><td><span>Alice</span> <b>Smith</b></td><td>£<b>12</b></td></tr>
        <tr><td>Bob</td><td>£9</td></tr>
      </tbody>
    </table>
    """
    hit = lookup_table(make_page(body), key=" name ", value="Alice   Smith", field="PRICE",
                       expected_headers=("Name", "Price"))
    assert hit == TableHit(headers=("Name", "Price"), row_index=0, answer="£12")
    with pytest.raises(FrozenInstanceError):
        hit.answer = "changed"


def test_row_index_counts_only_data_rows_without_requiring_thead_or_tbody():
    body = """
    <table>
      <tr><th>Name</th><th>Price</th></tr>
      <tr><td>Alice Smith</td><td>£12</td></tr>
      <tr><td>Bob</td><td>£9</td></tr>
    </table>
    """
    assert lookup_valid(make_page(body)).row_index == 0
    assert lookup_valid(make_page(body), value="Bob").row_index == 1


def test_answer_is_preserved_as_displayed_with_whitespace_squashed():
    body = """
    <table>
      <tr><th>Name</th><th>Product</th></tr>
      <tr><td>Alice Smith</td><td>  Acme\n        <strong>Deluxe</strong>   Widget </td></tr>
    </table>
    """
    hit = lookup_valid(make_page(body), field="product")
    assert hit.answer == "Acme Deluxe Widget"


@pytest.mark.parametrize("expected", [
    ("name", "Price"),      # case is schema evidence, not a normalizable detail
    ("Price", "Name"),      # order changed
    ("Name",),              # column removed
    ("Name", "Price", "SKU"),
    ("Name", "Price ",),    # exact displayed schema has no trailing space
    [],
])
def test_stale_or_wrongly_typed_expected_headers_return_none(expected):
    assert lookup_valid(make_page(VALID_TABLE), expected_headers=expected) is None


def test_expected_headers_match_exactly_in_order_and_case():
    hit = lookup_valid(make_page(VALID_TABLE), expected_headers=("Name", "Price"))
    assert hit is not None


@pytest.mark.parametrize("value", [
    "alice smith",  # row values are case-sensitive
    "Alice",        # never a substring
    "Alice Smith Jr",
    "Alice  Smith   extra",
])
def test_row_value_matching_is_exact_and_case_sensitive(value):
    assert lookup_valid(make_page(VALID_TABLE), value=value) is None


def test_row_value_whitespace_is_normalized_but_case_is_not_folded():
    body = """
    <table>
      <tr><th>Name</th><th>Price</th></tr>
      <tr><td>Alice   Smith</td><td>£12</td></tr>
    </table>
    """
    assert lookup_valid(make_page(body), value="Alice Smith") is not None
    assert lookup_valid(make_page(body), value="alice smith") is None


def test_numeric_text_is_never_coerced():
    body = """
    <table>
      <tr><th>Count</th><th>Token</th></tr>
      <tr><td>001</td><td>alpha</td></tr>
    </table>
    """
    page = make_page(body)
    assert lookup_table(page, key="count", value="1", field="token") is None
    assert lookup_table(page, key="count", value="001", field="token").answer == "alpha"


def test_pipe_data_is_literal_but_a_trailing_pipe_that_page_text_hides_is_uncertain():
    verifiable = """
    <table>
      <tr><th>Name</th><th>Price</th></tr>
      <tr><td>Alice Smith</td><td>x|</td></tr>
    </table>
    """
    assert lookup_valid(make_page(verifiable)).answer == "x|"

    ambiguous_at_row_end = """
    <table>
      <tr><th>Name</th><th>Price</th></tr>
      <tr><td>Alice Smith</td><td>x |</td></tr>
    </table>
    """
    assert lookup_valid(make_page(ambiguous_at_row_end)) is None


def test_duplicate_targets_are_ambiguous_but_case_variants_are_not_duplicates():
    duplicates = """
    <table>
      <tr><th>Name</th><th>Price</th></tr>
      <tr><td>Alice Smith</td><td>£12</td></tr>
      <tr><td>Alice Smith</td><td>£13</td></tr>
    </table>
    """
    assert lookup_valid(make_page(duplicates)) is None

    distinct_case = """
    <table>
      <tr><th>Name</th><th>Price</th></tr>
      <tr><td>Alice Smith</td><td>£12</td></tr>
      <tr><td>alice smith</td><td>£13</td></tr>
    </table>
    """
    assert lookup_valid(make_page(distinct_case)).answer == "£12"


def test_duplicate_casefolded_labels_and_same_key_field_are_rejected():
    duplicate_labels = """
    <table>
      <tr><th>Name</th><th>name</th></tr>
      <tr><td>Alice Smith</td><td>£12</td></tr>
    </table>
    """
    assert lookup_valid(make_page(duplicate_labels)) is None
    assert lookup_valid(make_page(VALID_TABLE), key=" Name ", field="name") is None


@pytest.mark.parametrize("body", [
    # The sole table, a row, a cell, or inline content is hidden.
    '<table hidden><tr><th>Name</th><th>Price</th></tr><tr><td>Alice Smith</td><td>£12</td></tr></table>',
    '<table style="display:none"><tr><th>Name</th><th>Price</th></tr><tr><td>Alice Smith</td><td>£12</td></tr></table>',
    '<table><tr><th>Name</th><th>Price</th></tr><tr hidden><td>Alice Smith</td><td>£12</td></tr></table>',
    '<table><tr><th>Name</th><th>Price</th></tr><tr><td style="visibility:hidden">Alice Smith</td><td>£12</td></tr></table>',
    '<table><tr><th>Name</th><th>Price</th></tr><tr><td><span aria-hidden="true">Alice Smith</span></td><td>£12</td></tr></table>',
    '<details><summary>Prices</summary><table><tr><th>Name</th><th>Price</th></tr><tr><td>Alice Smith</td><td>£12</td></tr></table></details>',
    # Nested and additional tables make the one-table evidence ambiguous.
    '<table><tr><th>Name</th><th>Price</th></tr><tr><td>Alice Smith<table><tr><td>inner</td></tr></table></td><td>£12</td></tr></table>',
    VALID_TABLE + '<table hidden><tr><th>Hidden</th></tr><tr><td>x</td></tr></table>',
    VALID_TABLE + VALID_TABLE,
    # Spans, mixed cells, bad width, blank rows and repeated headers are malformed evidence.
    '<table><tr><th>Name</th><th>Price</th></tr><tr><td colspan="2">Alice Smith</td></tr></table>',
    '<table><tr><th>Name</th><th>Price</th></tr><tr><td rowspan="2">Alice Smith</td><td>£12</td></tr><tr><td>£13</td></tr></table>',
    '<table><tr><th>Name</th><th>Price</th></tr><tr><td>Alice Smith</td><th>£12</th></tr></table>',
    '<table><tr><th>Name</th><th>Price</th></tr><tr><td>Alice Smith</td></tr></table>',
    '<table><tr><th>Name</th><th>Price</th></tr><tr><td></td><td> </td></tr><tr><td>Alice Smith</td><td>£12</td></tr></table>',
    '<table><tr><th>Name</th><th>Price</th></tr><tr><th>Name</th><th>Price</th></tr><tr><td>Alice Smith</td><td>£12</td></tr></table>',
    '<table><thead><tr><th>Name</th><th>Price</th></tr></thead><tfoot><tr><td>Alice Smith</td><td>£12</td></tr></tfoot></table>',
    '<table><thead><tr><th>Name</th><th>Price</th></tr><tr><td>Alice Smith</td><td>£12</td></tr></thead></table>',
    '<table><tr><th>Name</th><th>Price</th></tr><tr><td>Alice Smith</td>stray<td>£12</td></tr></table>',
    '<table><tr><th>Name</th><th>Price</th></tr><tr><td style="opacity: 0!important">Alice Smith</td><td>£12</td></tr></table>',
    '<table><tr><th>Name</th><th>Price</th></tr><tr><td style="display:\tnone">Alice Smith</td><td>£12</td></tr></table>',
])
def test_hidden_nested_spanned_blank_or_malformed_tables_return_none(body):
    assert lookup_valid(make_page(body)) is None


def test_hidden_non_target_row_also_makes_the_table_uncertain():
    body = """
    <table>
      <tr><th>Name</th><th>Price</th></tr>
      <tr><td>Alice Smith</td><td>£12</td></tr>
      <tr hidden><td>Bob</td><td>£9</td></tr>
    </table>
    """
    assert lookup_valid(make_page(body)) is None


def test_blank_cell_is_not_a_blank_row_but_a_blank_answer_is_no_evidence():
    body = """
    <table>
      <tr><th>Name</th><th>Price</th></tr>
      <tr><td>Alice Smith</td><td>£12</td></tr>
      <tr><td>Bob</td><td></td></tr>
    </table>
    """
    page = make_page(body)
    assert lookup_valid(page).answer == "£12"
    assert lookup_valid(page, value="Bob") is None


@pytest.mark.parametrize("kwargs", [
    {"status": 404},
    {"content_type": "text/plain"},
    {"url": URL + "/final"},
    {"url": URL + "/"},
    {"hops": ["https://example.test/old"]},
    {"rendered": True},
    {"visible_text": "Name | Price\nAlice Smith | £12"},
])
def test_page_transport_and_snapshot_preconditions_are_fail_closed(kwargs):
    assert lookup_valid(make_page(VALID_TABLE, **kwargs)) is None


def test_values_must_appear_together_in_the_visible_row_text_not_elsewhere():
    page = make_page(VALID_TABLE)
    page.text  # populate the memo, then simulate a stale/inconsistent visible-text snapshot
    page._cache["text"] = "Name | Price\nAlice Smith\n£12\nBob | £9"
    assert lookup_valid(page) is None


def test_values_absent_from_visible_page_text_return_none():
    page = make_page(VALID_TABLE)
    page.text
    page._cache["text"] = "Name | Price\nBob | £9"
    assert lookup_valid(page) is None


def test_a_price_prefix_or_crossed_out_old_price_is_not_an_answer():
    page = make_page(VALID_TABLE)
    page._cache["text"] = page.text.replace("£9", "£90")
    assert lookup_valid(page, value="Bob") is None
    discounted = make_page(VALID_TABLE.replace("£9", "<del>£19</del>£9"))
    assert lookup_valid(discounted, value="Bob") is None


def test_table_beyond_the_receipt_excerpt_is_not_verified():
    assert lookup_valid(make_page("<p>" + "x" * 300_000 + "</p>" + VALID_TABLE)) is None


@pytest.mark.parametrize("argument", ["key", "value", "field"])
def test_overlarge_lookup_inputs_return_none(argument):
    assert lookup_valid(make_page(VALID_TABLE), **{argument: "x" * 2049}) is None


@pytest.mark.parametrize("argument", ["key", "value", "field"])
def test_non_string_and_blank_lookup_inputs_return_none(argument):
    assert lookup_valid(make_page(VALID_TABLE), **{argument: None}) is None
    assert lookup_valid(make_page(VALID_TABLE), **{argument: "  \n\t  "}) is None


def test_overlarge_page_rows_and_cells_return_none():
    padded = f"<p>{'x' * 2_000_100}</p>{VALID_TABLE}"
    assert lookup_valid(make_page(padded)) is None

    many_rows = "".join(f"<tr><td>Name{i}</td><td>{i}</td></tr>" for i in range(5001))
    many = f"<table><tr><th>Name</th><th>Price</th></tr>{many_rows}</table>"
    assert lookup_table(make_page(many), key="name", value="Name5000", field="price") is None

    large_cell = "x" * 2049
    large = ("<table><tr><th>Name</th><th>Price</th></tr>"
             "<tr><td>Alice Smith</td><td>£12</td></tr>"
             f"<tr><td>Bob</td><td>{large_cell}</td></tr></table>")
    assert lookup_valid(make_page(large)) is None


def test_fresh_value_is_read_only_from_the_current_page_fixture():
    token = "zzq fresh value 992"
    body = f"""
    <table>
      <tr><th>Name</th><th>Price</th></tr>
      <tr><td>{token}</td><td>£37</td></tr>
    </table>
    """
    hit = lookup_table(make_page(body), key="name", value=token, field="price")
    assert hit == TableHit(headers=("Name", "Price"), row_index=0, answer="£37")


def test_open_details_can_contain_the_single_visible_table():
    body = """
    <details open><summary>Prices</summary>
    <table><tr><th>Name</th><th>Price</th></tr><tr><td>Alice Smith</td><td>£12</td></tr></table>
    </details>
    """
    assert lookup_valid(make_page(body)) is not None


def test_multiple_tbody_sections_keep_document_order():
    body = """
    <table>
      <thead><tr><th>Name</th><th>Price</th></tr></thead>
      <tbody><tr><td>Alice Smith</td><td>£12</td></tr></tbody>
      <tbody><tr><td>Bob</td><td>£9</td></tr></tbody>
    </table>
    """
    assert lookup_valid(make_page(body)).row_index == 0
    assert lookup_valid(make_page(body), value="Bob").row_index == 1


def test_missing_key_or_field_label_returns_none():
    page = make_page(VALID_TABLE)
    assert lookup_valid(page, key="missing") is None
    assert lookup_valid(page, field="missing") is None
