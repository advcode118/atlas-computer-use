"""Structured multi-source evidence, provenance tracking, and deterministic computation for Compass.

Unifies records extracted from HTML tables, nested JSON payloads, and reopened browser-exported CSV/JSON artifacts,
preserving per-field provenance (source kind, URL/path, SHA-256, observation time, completeness) through arithmetic
and comparisons. Refuses unsupported totals on truncated files, missing values (never coercing TBD shipping to free),
and mixed currencies.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import time
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable

from bs4 import BeautifulSoup

_MISSING_RE = re.compile(
    r"^\s*(?:tbd|unknown|missing|n/?a|not\s+(?:disclosed|available|listed|specified)|none|null|-+|—|\?+)\b",
    re.I,
)
_FREE_RE = re.compile(r"^\s*free(?:\s+shipping)?\s*$", re.I)
_CURRENCY_SYMBOLS = {"$": "USD", "€": "EUR", "£": "GBP", "¥": "JPY"}
_CURRENCY_CODES = re.compile(r"\b(USD|EUR|GBP|CAD|AUD|JPY|NZD|HKD|SGD|TWD|MXN|BRL|CHF|CNY|INR|SEK|NOK|DKK)\b", re.I)
_DOLLARS = {"us": "USD", "c": "CAD", "ca": "CAD", "a": "AUD", "au": "AUD", "nz": "NZD", "hk": "HKD", "s": "SGD", "nt": "TWD", "mx": "MXN", "r": "BRL"}
_DOLLARS_RE = re.compile(r"(?<![^\W\d_])(?<!['\u2019])(?:((?i:us|ca?|au?|nz|hk|s|nt|mx|r))|(US|CA|AU|NZ|HK|NT|MX) )\$")  # "C$12", "HK $90"
_NUMBER_RE = re.compile(r"-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?")


class RefusalError(ValueError):
    """Typed shift-left refusal when a requested calculation cannot be proven from the available evidence."""

    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True)
class ProvenanceRef:
    """Traces one extracted or computed datum back to its exact observed source."""

    source_kind: str  # "html" | "json" | "csv"
    source_ref: str  # URL or file path
    record_key: str
    field: str
    raw_value: str
    observed_at: float
    sha256: str = ""
    complete: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_kind": self.source_kind,
            "source_ref": self.source_ref,
            "record_key": self.record_key,
            "field": self.field,
            "raw_value": self.raw_value,
            "observed_at": round(self.observed_at, 3),
            "sha256": self.sha256,
            "complete": self.complete,
        }


@dataclass(frozen=True)
class MoneyValue:
    """Exact decimal monetary amount paired with an explicit currency code (or empty if unitless/free)."""

    amount: Decimal
    currency: str
    raw: str

    def format(self) -> str:
        sym = {"$": "$", "USD": "$", "EUR": "€", "GBP": "£"}.get(self.currency, "")
        q = self.amount.quantize(Decimal("0.01"))
        if sym:
            return f"{sym}{q}"
        return f"{q} {self.currency}".strip()


def parse_money(raw: Any, *, default_currency: str = "") -> MoneyValue | None:
    """Parse a price or shipping field into ``MoneyValue``.

    Explicitly distinguishes ``"Free"`` / ``"$0.00"`` (amount 0) from missing/unknown values
    (``None``, ``""``, ``"TBD"``, ``"Unknown (shipping missing)"``, ``"N/A"`` -> returns ``None``).
    """
    if raw is None:
        return None
    if isinstance(raw, (int, float, Decimal)) and not isinstance(raw, bool):
        return MoneyValue(Decimal(str(raw)), default_currency.upper(), str(raw))
    text = " ".join(str(raw).split()).strip()
    if not text or _MISSING_RE.match(text):
        return None
    if _FREE_RE.match(text):
        return MoneyValue(Decimal("0.00"), default_currency.upper(), text)
    if m_code := _CURRENCY_CODES.search(text):  # "CAD $12": the code says which dollar it is
        currency = m_code.group(1).upper()
    elif m_code := _DOLLARS_RE.search(text):
        currency = _DOLLARS[(m_code.group(1) or m_code.group(2)).lower()]
    else:
        currency = next((code for sym, code in _CURRENCY_SYMBOLS.items() if sym in text), default_currency.upper())
    found = list(_NUMBER_RE.finditer(text))
    if len(found) != 1:  # "2 for $30", "1.234,50", "$10 - $20": which number is the price is a guess
        return None
    m_num = found[0]
    try:
        amount = Decimal(m_num.group(0).replace(",", ""))
    except InvalidOperation:
        return None
    return MoneyValue(amount, currency, text)


@dataclass
class EvidenceRecord:
    """One entity row normalized from HTML, JSON, or CSV with full source metadata."""

    record_key: str
    fields: dict[str, Any]
    source_kind: str
    source_ref: str
    observed_at: float = field(default_factory=time.time)
    sha256: str = ""
    complete: bool = True

    def prov(self, field_name: str) -> ProvenanceRef:
        return ProvenanceRef(
            source_kind=self.source_kind,
            source_ref=self.source_ref,
            record_key=self.record_key,
            field=field_name,
            raw_value="" if self.fields.get(field_name) is None else str(self.fields.get(field_name)),
            observed_at=self.observed_at,
            sha256=self.sha256,
            complete=self.complete,
        )


@dataclass
class DatasetEvidence:
    """Collection of records loaded from one HTML page, JSON payload, or reopened file artifact."""

    source_kind: str
    source_ref: str
    records: list[EvidenceRecord]
    sha256: str = ""
    size_bytes: int = 0
    truncated: bool = False
    complete: bool = True
    observed_at: float = field(default_factory=time.time)


@dataclass
class ComparisonResult:
    """Deterministic computation result with explicit tie handling and full source provenance."""

    op: str
    value: MoneyValue | None
    ranked: list[tuple[str, MoneyValue]]
    tied_keys: list[str]
    provenance: list[ProvenanceRef]
    duplicates_removed: int = 0
    excluded_keys: list[str] = field(default_factory=list)
    skipped_keys: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "op": self.op,
            "value": self.value.format() if self.value is not None else None,
            "currency": self.value.currency if self.value is not None else "",
            "ranked": [{"key": k, "value": v.format(), "currency": v.currency} for k, v in self.ranked],
            "tied_keys": list(self.tied_keys),
            "duplicates_removed": self.duplicates_removed,
            "excluded_keys": list(self.excluded_keys),
            "skipped_keys": dict(self.skipped_keys),
            "provenance": [p.to_dict() for p in self.provenance],
        }


def _norm_key(key: Any) -> str:
    return " ".join(("" if key is None else str(key)).split()).strip()


def _get_dotted(obj: Any, path: str) -> Any:
    if not path:
        return obj
    cur = obj
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return None
    return cur


def load_csv_evidence(
    path: str | os.PathLike,
    *,
    key_column: str,
    max_bytes: int = 2_000_000,
    source_ref: str = "",
) -> DatasetEvidence:
    """Reopen and verify a CSV/TSV export on disk, explicitly marking truncation if size exceeds ``max_bytes``."""
    p = Path(path)
    if not p.exists() or not p.is_file():
        raise RefusalError("invalid_artifact", f"artifact file does not exist: {p}")
    raw = p.read_bytes()
    size = len(raw)
    digest = hashlib.sha256(raw).hexdigest()[:16]
    truncated = size > max_bytes
    chunk = raw[:max_bytes]
    try:
        text = chunk.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise RefusalError("invalid_artifact", f"artifact is not valid UTF-8: {exc}") from None
    if truncated and "\n" in text:
        text = text.rsplit("\n", 1)[0]
    delimiter = "\t" if p.suffix.lower() == ".tsv" else ","
    reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
    if not reader.fieldnames or key_column not in reader.fieldnames:
        raise RefusalError("invalid_artifact", f"CSV missing required key column {key_column!r} (got {reader.fieldnames})")
    now = time.time()
    ref = source_ref or str(p)
    records: list[EvidenceRecord] = []
    for row in reader:
        key = _norm_key(row.get(key_column))
        if not key:
            continue
        records.append(EvidenceRecord(
            record_key=key,
            fields={k: (v.strip() if isinstance(v, str) else v) for k, v in row.items() if k is not None},
            source_kind="csv",
            source_ref=ref,
            observed_at=now,
            sha256=digest,
            complete=not truncated,
        ))
    return DatasetEvidence(
        source_kind="csv",
        source_ref=ref,
        records=records,
        sha256=digest,
        size_bytes=size,
        truncated=truncated,
        complete=not truncated,
        observed_at=now,
    )


def load_json_evidence(
    source: str | os.PathLike | dict[str, Any] | list[Any],
    *,
    items_path: str = "",
    key_path: str = "id",
    field_paths: dict[str, str],
    max_bytes: int = 2_000_000,
    source_ref: str = "",
) -> DatasetEvidence:
    """Load nested JSON from a reopened file or in-memory object into provenance-tracked ``EvidenceRecord``s."""
    now = time.time()
    truncated = False
    if isinstance(source, (str, os.PathLike)):
        p = Path(source)
        if not p.exists() or not p.is_file():
            raise RefusalError("invalid_artifact", f"JSON artifact does not exist: {p}")
        raw = p.read_bytes()
        size = len(raw)
        digest = hashlib.sha256(raw).hexdigest()[:16]
        ref = source_ref or str(p)
        if size > max_bytes:
            return DatasetEvidence(
                source_kind="json",
                source_ref=ref,
                records=[],
                sha256=digest,
                size_bytes=size,
                truncated=True,
                complete=False,
                observed_at=now,
            )
        try:
            payload = json.loads(raw.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RefusalError("invalid_artifact", f"invalid JSON artifact: {exc}") from None
    else:
        payload = source
        encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
        size = len(encoded)
        digest = hashlib.sha256(encoded).hexdigest()[:16]
        ref = source_ref or "memory://json"
        if size > max_bytes:
            truncated = True

    items = _get_dotted(payload, items_path) if items_path else payload
    if not isinstance(items, list):
        raise RefusalError("invalid_artifact", f"JSON items_path {items_path!r} did not resolve to a list")
    records: list[EvidenceRecord] = []
    for item in items:
        key = _norm_key(_get_dotted(item, key_path))
        if not key:
            continue
        extracted = {fname: _get_dotted(item, fpath) for fname, fpath in field_paths.items()}
        records.append(EvidenceRecord(
            record_key=key,
            fields=extracted,
            source_kind="json",
            source_ref=ref,
            observed_at=now,
            sha256=digest,
            complete=not truncated,
        ))
    return DatasetEvidence(
        source_kind="json",
        source_ref=ref,
        records=records,
        sha256=digest,
        size_bytes=size,
        truncated=truncated,
        complete=not truncated,
        observed_at=now,
    )


def load_html_table_evidence(
    html: str,
    *,
    key_column: str,
    source_url: str,
    complete: bool = True,
) -> DatasetEvidence:
    """Parse an HTML table into provenance-tracked ``EvidenceRecord``s."""
    now = time.time()
    raw = (html or "").encode("utf-8", "replace")
    digest = hashlib.sha256(raw).hexdigest()[:16]
    soup = BeautifulSoup(html or "", "lxml")
    table = soup.find("table")
    if table is None:
        raise RefusalError("invalid_artifact", f"no HTML <table> found in {source_url}")
    rows_tr = table.find_all("tr")
    if not rows_tr:
        raise RefusalError("empty_dataset", f"HTML table in {source_url} has no rows")
    headers = [" ".join(c.get_text(" ", strip=True).split()) for c in rows_tr[0].find_all(["th", "td"])]
    if key_column not in headers:
        raise RefusalError("invalid_artifact", f"HTML table missing key column {key_column!r} (got {headers})")
    records: list[EvidenceRecord] = []
    for tr in rows_tr[1:]:
        cells = [" ".join(c.get_text(" ", strip=True).split()) for c in tr.find_all(["td", "th"])]
        if not cells:
            continue
        row = {headers[i]: cells[i] if i < len(cells) else "" for i in range(len(headers))}
        key = _norm_key(row.get(key_column))
        if not key:
            continue
        records.append(EvidenceRecord(
            record_key=key,
            fields=row,
            source_kind="html",
            source_ref=source_url,
            observed_at=now,
            sha256=digest,
            complete=complete,
        ))
    return DatasetEvidence(
        source_kind="html",
        source_ref=source_url,
        records=records,
        sha256=digest,
        size_bytes=len(raw),
        truncated=not complete,
        complete=complete,
        observed_at=now,
    )


def deduplicate_records(records: list[EvidenceRecord]) -> tuple[list[EvidenceRecord], int]:
    """Deduplicate virtualized / infinite-scroll rows by normalized key, preserving order and preferring complete records."""
    by_key: dict[str, EvidenceRecord] = {}
    order: list[str] = []
    dups = 0
    for rec in records:
        k = rec.record_key.casefold()
        if k not in by_key:
            by_key[k] = rec
            order.append(k)
        else:
            dups += 1
            prev = by_key[k]
            if (rec.complete and not prev.complete) or (rec.complete == prev.complete and rec.observed_at >= prev.observed_at):
                by_key[k] = rec
    return [by_key[k] for k in order], dups


def compute_delivered_total(
    record: EvidenceRecord,
    *,
    price_field: str = "price",
    shipping_field: str = "shipping",
    total_field: str = "delivered_total",
) -> tuple[MoneyValue, list[ProvenanceRef]]:
    """Compute exact delivered total for one offer, never treating missing shipping as free and refusing currency mismatches."""
    if total_field in record.fields and record.fields.get(total_field) not in (None, ""):
        explicit = parse_money(record.fields.get(total_field))
        if explicit is not None:
            return explicit, [record.prov(total_field)]
    price = parse_money(record.fields.get(price_field))
    if price is None:
        raise RefusalError("missing_value", f"record {record.record_key!r} has missing or unparseable {price_field!r}")
    shipping = parse_money(record.fields.get(shipping_field), default_currency=price.currency)
    if shipping is None:
        raise RefusalError("missing_value", f"record {record.record_key!r} has missing {shipping_field!r} (do not assume free)")
    if price.currency and shipping.currency and price.currency != shipping.currency:
        raise RefusalError(
            "currency_mismatch",
            f"record {record.record_key!r} mixes {price.currency} ({price_field}) and {shipping.currency} ({shipping_field})",
        )
    currency = price.currency or shipping.currency
    total = MoneyValue(price.amount + shipping.amount, currency, f"{price.raw} + {shipping.raw}")
    return total, [record.prov(price_field), record.prov(shipping_field)]


def compare_datasets(
    *datasets: DatasetEvidence,
    metric_fn: Callable[[EvidenceRecord], tuple[MoneyValue, list[ProvenanceRef]]] = compute_delivered_total,
    op: str = "min",
    exclude_keys: tuple[str, ...] | list[str] | set[str] = (),
    require_complete: bool = True,
    skip_missing: bool = False,
) -> ComparisonResult:
    """Compare or aggregate records across HTML, JSON, and CSV datasets with strict shift-left refusals and provenance."""
    if not datasets:
        raise RefusalError("empty_dataset", "at least one DatasetEvidence is required")
    for ds in datasets:
        if require_complete and (ds.truncated or not ds.complete):
            raise RefusalError(
                "truncated_source",
                f"refusing {op!r} over truncated/incomplete {ds.source_kind} source {ds.source_ref!r}",
            )
    combined = [rec for ds in datasets for rec in ds.records]
    unique, dups = deduplicate_records(combined)
    excluded_norm = {_norm_key(k).casefold() for k in exclude_keys if _norm_key(k)}
    excluded_actual: list[str] = []
    skipped: dict[str, str] = {}
    scored: list[tuple[str, MoneyValue, list[ProvenanceRef]]] = []
    currencies: set[str] = set()

    for rec in unique:
        if rec.record_key.casefold() in excluded_norm:
            excluded_actual.append(rec.record_key)
            continue
        try:
            mv, provs = metric_fn(rec)
        except RefusalError as exc:
            if skip_missing and exc.code == "missing_value":
                skipped[rec.record_key] = str(exc)
                continue
            raise
        if mv.currency:
            currencies.add(mv.currency)
        scored.append((rec.record_key, mv, provs))

    if len(currencies) > 1:
        raise RefusalError("currency_mismatch", f"cannot compare mixed currencies: {sorted(currencies)}")
    if not scored:
        raise RefusalError("empty_dataset", "no comparable records remain after exclusions/filtering")

    currency = next(iter(currencies), "")
    if op == "sum":
        total_amount = sum((mv.amount for _, mv, _ in scored), Decimal("0.00"))
        all_provs = [p for _, _, ps in scored for p in ps]
        ranked = [(k, mv) for k, mv, _ in scored]
        return ComparisonResult(
            op="sum",
            value=MoneyValue(total_amount, currency, "sum"),
            ranked=ranked,
            tied_keys=[],
            provenance=all_provs,
            duplicates_removed=dups,
            excluded_keys=excluded_actual,
            skipped_keys=skipped,
        )

    reverse = op == "max"
    scored.sort(key=lambda item: (item[1].amount, item[0].casefold()), reverse=reverse)
    best_amount = scored[0][1].amount
    tied = [k for k, mv, _ in scored if mv.amount == best_amount]
    all_provs = [p for _, _, ps in scored for p in ps]
    return ComparisonResult(
        op=op,
        value=scored[0][1] if op in ("min", "max") else None,
        ranked=[(k, mv) for k, mv, _ in scored],
        tied_keys=tied if len(tied) > 1 else [],
        provenance=all_provs,
        duplicates_removed=dups,
        excluded_keys=excluded_actual,
        skipped_keys=skipped,
    )
