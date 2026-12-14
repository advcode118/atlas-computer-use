"""Shared zero-logic data transfer types for native_lookup and host-side evaluators."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

__all__ = [
    "LookupTrace",
    "NativeLookupResult",
    "RankedBinding",
    "TableBinding",
    "VerifiedBinding",
]


@dataclass(frozen=True)
class TableBinding:
    url: str
    structure: Literal["html_table"]
    table_index: int
    headers: tuple[str, ...]
    key_column: int
    field_column: int
    row_index: int
    key_label: str
    key_value: str
    field_label: str
    answer: str
    route_volatility: str
    reusable: bool
    ax_verified: bool
    visibility_verified: bool
    stability_verified: bool
    captured_at: float


@dataclass(frozen=True)
class RankedBinding:
    url: str
    structure: Literal["ranked_list"]
    series_kind: Literal["ol_list", "ranked_rows"]
    root_index: int
    series_length: int
    observed_ordinal: str
    item_index: int
    answer: str
    route_volatility: str
    reusable: Literal[False]
    ax_verified: bool
    visibility_verified: bool
    stability_verified: bool
    captured_at: float


VerifiedBinding = TableBinding | RankedBinding


@dataclass(frozen=True)
class LookupTrace:
    url: str
    final_url: str
    http_status: int | None
    document_bytes: int
    route_volatility: str
    resource_policy: str
    stylesheets_requested: int
    stylesheets_loaded: int
    stylesheets_failed: int
    candidate_tables: int
    matching_tables: int
    elapsed_ms: float
    error_category: str | None
    rejection_reason: str | None


@dataclass(frozen=True)
class NativeLookupResult:
    status: Literal["answer", "abstained"]
    answer: str | None
    binding: VerifiedBinding | None
    reason: str | None
    trace: LookupTrace
