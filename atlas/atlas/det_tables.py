"""Deterministic script generation for table-shaped extraction leaf steps.

The recognizer is conservative: it emits a writer-shaped payload only when the requested scalar fields can be
bound unambiguously to a table/fact/section shape visible in the preview HTML. The generated script repeats the
parse against the live DOM and returns only visible verbatim cell/label text (typed numbers are left to the normal
contract coercion path). Anything uncertain returns None and the ordinary LLM writer is used.
"""
from __future__ import annotations

import re
from html.parser import HTMLParser
from typing import Any

from . import contract, det_listing

MAX_TABLE_ROWS = contract.MAX_RECORDS

_VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param",
              "source", "track", "wbr"}


def _clean(text: Any) -> str:
    return " ".join(str(text or "").split())


def _norm(text: Any) -> str:
    text = _clean(text).casefold().replace("&", " and ")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


def _tokens(text: Any) -> set[str]:
    return {part for part in _norm(text).split() if part}


class _Node:
    __slots__ = ("tag", "attrs", "parent", "children")

    def __init__(self, tag: str, attrs: dict | None = None, parent: "_Node | None" = None):
        self.tag = tag
        self.attrs = attrs or {}
        self.parent = parent
        self.children: list[Any] = []

    def text_content(self) -> str:
        if self.tag in {"sup", "script", "style"}:
            return ""
        return "".join(child if isinstance(child, str) else child.text_content() for child in self.children)

    def text(self) -> str:
        return _clean(self.text_content())


class _DOMParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = _Node("root")
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        node = _Node(tag, dict(attrs), self.stack[-1])
        self.stack[-1].children.append(node)
        if tag not in _VOID_TAGS:
            self.stack.append(node)

    def handle_endtag(self, tag):
        tag = tag.lower()
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                return

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def _walk(node: _Node):
    for child in node.children:
        if isinstance(child, _Node):
            yield child
            yield from _walk(child)


def _closest(node: _Node | None, tag: str) -> _Node | None:
    while node is not None:
        if node.tag == tag:
            return node
        node = node.parent
    return None


def _parse_dom(html: str) -> _Node | None:
    parser = _DOMParser()
    try:
        parser.feed(str(html or "")[:2 * 1024 * 1024])
        parser.close()
    except Exception:
        return None
    return parser.root


def _direct_rows(table: _Node) -> list[_Node]:
    return [node for node in _walk(table)
            if node.tag == "tr" and _closest(node.parent, "table") is table]


def _cells(row: _Node) -> list[_Node]:
    return [child for child in row.children if isinstance(child, _Node) and child.tag in {"td", "th"}]


def _span(node: _Node, name: str) -> int:
    try:
        return max(1, min(100, int(str(node.attrs.get(name) or "1"))))
    except (TypeError, ValueError):
        return 1


def _expand_table(table: _Node) -> list[list[dict]]:
    """Approximate the browser table grid, expanding rowspan/colspan."""
    rows = [row for row in _direct_rows(table) if _closest(row.parent, "tfoot") is None]
    grid: list[list[dict | None]] = []
    serial = 0
    for r, row in enumerate(rows):
        while len(grid) <= r:
            grid.append([])
        c = 0
        for cell in _cells(row):
            while c < len(grid[r]) and grid[r][c] is not None:
                c += 1
            colspan, rowspan = _span(cell, "colspan"), _span(cell, "rowspan")
            serial += 1
            entry = {"text": cell.text(), "header": cell.tag == "th", "cell": serial,
                     "colspan": colspan, "rowspan": rowspan}
            need = r + rowspan
            while len(grid) < need:
                grid.append([])
            for dy in range(rowspan):
                rr = r + dy
                need_cols = c + colspan
                while len(grid[rr]) < need_cols:
                    grid[rr].append(None)
                for dx in range(colspan):
                    if grid[rr][c + dx] is None:
                        grid[rr][c + dx] = dict(entry)
            c += colspan
    width = max((len(row) for row in grid), default=0)
    out = []
    for row in grid:
        padded = list(row) + [None] * (width - len(row))
        out.append([cell or {"text": "", "header": False, "cell": 0, "colspan": 1, "rowspan": 1}
                    for cell in padded])
    return out


def _distinct_cells(row: list[dict]) -> int:
    return len({cell.get("cell") for cell in row if cell.get("text")})


def _caption(table: _Node) -> str:
    for child in table.children:
        if isinstance(child, _Node) and child.tag == "caption":
            return child.text()
    return ""


def _document_title(root: _Node) -> str:
    for node in _walk(root):
        if node.tag == "title":
            return node.text()
    return ""


def _inside_table(node: _Node) -> bool:
    return _closest(node.parent, "table") is not None


def _context_labels(root: _Node) -> dict[int, str]:
    """Best-effort nearest preceding heading/bold label for each table, in document order."""
    labels: dict[int, str] = {}
    current = ""
    for node in _walk(root):
        if _inside_table(node):
            continue
        if node.tag in {"h1", "h2", "h3", "h4", "h5", "h6", "p", "b", "strong"}:
            text = node.text()
            if not (2 <= len(text) <= 140):
                continue
            if re.fullmatch(r"\[?\s*\d+\s*\]?", text):
                continue
            letters = re.sub(r"[^A-Za-z]+", "", text)
            folded = _norm(text)
            if (letters and len(letters) >= 2 and (letters.isupper() or
                    any(word in folded for word in ("income", "ida", "blend", "ibrd", "region")))):
                current = text
        elif node.tag == "table" and current:
            labels[id(node)] = current
    return labels


def _table_infos(root: _Node) -> list[dict]:
    tables = [node for node in _walk(root) if node.tag == "table"]
    labels = _context_labels(root)
    infos = []
    for index, table in enumerate(tables):
        grid = _expand_table(table)
        infos.append({"index": index, "node": table, "grid": grid, "caption": _caption(table),
                      "context": labels.get(id(table), "")})
    return infos


_FIELD_ALIASES = {
    "points": {"pts", "points"},
    "count": {"count", "number"},
    "name": {"name", "storm name"},
    "date": {"date", "calendar date"},
    "type": {"type", "eclipse type", "type a"},
    "winner": {"winner", "winning driver"},
    "team": {"team", "winning team"},
    "driver": {"driver"},
    "grand_prix": {"grand prix"},
    "storm_number": {"storm number", "number"},
    "winds_kt": {"max winds kt", "maximum winds kt", "winds kt"},
    "pressure_mb": {"min pressure mb", "minimum pressure mb", "pressure mb"},
    "direct_deaths": {"direct deaths", "total direct deaths"},
    "direct_deaths_text": {"direct deaths", "total direct deaths"},
    "us_damage_million": {"u s damage million", "total u s damage million", "u s damage"},
    "us_damage_million_text": {"u s damage million", "total u s damage million", "u s damage"},
    "us_damage": {"u s damage", "u s damage million", "total u s damage million"},
    "us_damage_million_total": {"u s damage million", "total u s damage million", "u s damage"},
    "width": {"width", "path width"},
    "duration": {"duration", "central dur", "central duration"},
    "saros": {"saros", "saros num", "saros series"},
}
_STOP_TOKENS = {"the", "a", "an", "of", "in", "displayed", "text", "value", "exact", "table", "total"}
_UNIT_TOKENS = {"ft", "kt", "mb", "km", "million"}


def _field_forms(field: str) -> set[str]:
    base = _norm(str(field or "").replace("_", " "))
    forms = {base} if base else set()
    forms |= {_norm(alias) for alias in _FIELD_ALIASES.get(str(field or "").strip().casefold(), set())}
    words = base.split()
    if words and words[-1] in _UNIT_TOKENS | {"text"}:
        forms.add(" ".join(words[:-1]))
    if words and words[0] in {"max", "min", "total"}:
        forms.add(" ".join(words[1:]))
    return {form for form in forms if form}


def _header_matches(field: str, header: str) -> bool:
    header_norm = _norm(header)
    if not header_norm:
        return False
    forms = _field_forms(field)
    if header_norm in forms:
        return True
    header_tokens = {token for token in header_norm.split() if token not in _STOP_TOKENS}
    for form in forms:
        form_tokens = {token for token in form.split() if token not in _STOP_TOKENS}
        if not form_tokens:
            continue
        # Units matter when present, but unhelpful verbs/adjectives in a field name do not. A match must be a
        # conservative subset relation: `winds_kt` -> `max winds (kt)`, never an overlapping pair of columns.
        if form_tokens <= header_tokens or header_tokens <= form_tokens:
            return True
    return False


def _mapping_for_header(fields: list[str], header: list[dict]) -> dict[str, int] | None:
    """Bind fields to distinct columns, preferring the narrowest exact/token match.

    Backtracking matters for nested labels such as "Hurricanes" and "Major Hurricanes": the broad field is
    constrained away from the more specific column instead of failing as ambiguous.
    """
    choices: dict[str, list[int]] = {}
    for field in fields:
        matches = []
        for index, cell in enumerate(header):
            if cell.get("text") and _header_matches(field, cell.get("text")):
                matches.append(index)
        if not matches:
            return None
        choices[field] = matches

    def specificity(field: str, index: int) -> int:
        header_tokens = {token for token in _norm(header[index].get("text")).split() if token not in _STOP_TOKENS}
        best = 999
        for form in _field_forms(field):
            form_tokens = {token for token in form.split() if token not in _STOP_TOKENS}
            if form_tokens and (form_tokens <= header_tokens or header_tokens <= form_tokens):
                best = min(best, len(header_tokens - form_tokens))
        return best

    ordered = sorted(fields, key=lambda field: len(choices[field]))
    best_mapping = best_cost = None

    def search(position: int, used: set[int], mapping: dict[str, int], cost: int) -> None:
        nonlocal best_mapping, best_cost
        if best_cost is not None and cost >= best_cost:
            return
        if position == len(ordered):
            best_mapping, best_cost = dict(mapping), cost
            return
        field = ordered[position]
        for index in choices[field]:
            if index in used:
                continue
            mapping[field] = index
            used.add(index)
            search(position + 1, used, mapping, cost + specificity(field, index))
            used.remove(index)
            del mapping[field]

    search(0, set(), {}, 0)
    if best_mapping is None:
        return None
    return {field: best_mapping[field] for field in fields}


def _matrix_candidates(infos: list[dict], fields: list[str], task_text: str) -> list[dict]:
    candidates = []
    task_words = _tokens(task_text) - _STOP_TOKENS
    for info in infos:
        grid = info["grid"]
        if len(grid) < 2:
            continue
        best = None
        for header_index, header in enumerate(grid[:4]):
            if _distinct_cells(header) < 2:
                continue
            mapping = _mapping_for_header(fields, header)
            if mapping is None:
                continue
            data_rows = [row for row in grid[header_index + 1:]
                         if sum(1 for cell in row if cell.get("text")) >= max(1, min(2, len(fields)))]
            if not data_rows:
                continue
            context = " ".join([info.get("caption") or "", info.get("context") or "",
                                " ".join(cell.get("text") or "" for cell in grid[0][:8])])
            context_words = _tokens(context)
            cue = len(task_words & context_words)
            th_ratio = sum(1 for cell in header if cell.get("header")) / max(1, _distinct_cells(header))
            score = (len(mapping), cue, th_ratio, len(data_rows), -header_index)
            candidate = {"table_index": info["index"], "header_index": header_index, "mapping": mapping,
                         "row_count": len(data_rows), "score": score, "context": context}
            if best is None or candidate["score"] > best["score"]:
                best = candidate
        if best is not None:
            candidates.append(best)
    return candidates


def _select_matrix(infos: list[dict], fields: list[str], task_text: str) -> dict | None:
    candidates = _matrix_candidates(infos, fields, task_text)
    if not candidates:
        return None
    candidates.sort(key=lambda item: item["score"], reverse=True)
    best = candidates[0]
    if len(candidates) > 1 and candidates[1]["score"][:2] == best["score"][:2]:
        return None  # same fields and the same caption cue strength: choosing would be a guess
    return best


def _schema_fields(schema: dict | None) -> list[str]:
    shape = contract.normalized_output_schema(schema)
    if shape.get("error"):
        return []
    return list(shape.get("required") or [])


def _schema_bound(schema: dict | None, key: str) -> int | None:
    if not isinstance(schema, dict):
        return None
    value = schema.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _count_matches_schema(count: int, schema: dict | None) -> bool:
    minimum, maximum = _schema_bound(schema, "min_items"), _schema_bound(schema, "max_items")
    if minimum is not None and count < minimum:
        return False
    if maximum is not None and count > maximum:
        return False
    return True


def _array_fields(schema: dict | None) -> set[str]:
    return contract.schema_field_array_types(schema)


_CATALOG_FIELDS = {"catalog_number", "date", "year", "month", "day", "saros", "type", "type_code",
                   "width", "width_km", "duration", "central_duration"}
_CATALOG_ROW_RX = re.compile(r"^\s*\d{5}\s+\d{4}\s+[A-Za-z]{3}\s+\d{2}\s+")


def _catalog_pre_nodes(root: _Node) -> list[_Node]:
    return [node for node in _walk(root) if node.tag == "pre"]


def _catalog_pre_count(root: _Node) -> int:
    return sum(sum(1 for line in node.text_content().splitlines() if _CATALOG_ROW_RX.match(line))
               for node in _catalog_pre_nodes(root))


def _catalog_plan(root: _Node, fields: list[str], schema: dict | None) -> dict | None:
    if not ({"date", "year"} & set(fields)) or not set(fields) <= _CATALOG_FIELDS:
        return None
    count = _catalog_pre_count(root)
    if count < 3 or not _count_matches_schema(count, schema):
        return None
    if {"width", "width_km", "duration", "central_duration"} & set(fields):
        pre_text = "\n".join(node.text_content() for node in _catalog_pre_nodes(root))
        if not re.search(r"\bWidth\b", pre_text) or not re.search(r"\bDur", pre_text):
            return None
    types = contract.schema_field_types(schema)
    numeric = sorted(field for field in fields if types.get(field) in {"integer", "number"})
    return {"mode": "pre_catalog", "fields": list(fields), "numeric_fields": numeric,
            "expected_min_rows": min(count, 3)}


def _kv_rows(root: _Node) -> list[tuple[str, str]]:
    pairs = []
    for table in [node for node in _walk(root) if node.tag == "table"]:
        for row in _direct_rows(table):
            cells = _cells(row)
            if len(cells) < 2:
                continue
            label, value = cells[0].text(), cells[1].text()
            if label and value and label.rstrip().endswith(":") and len(label) < 100:
                pairs.append((_clean(label.rstrip(": ")), value))
    for dl in [node for node in _walk(root) if node.tag == "dl"]:
        pending = None
        for child in dl.children:
            if not isinstance(child, _Node):
                continue
            if child.tag == "dt":
                pending = child.text()
            elif child.tag == "dd" and pending:
                pairs.append((_clean(pending.rstrip(": ")), child.text()))
                pending = None
    return pairs


def _runway_section_count(root: _Node) -> int:
    return sum(1 for node in _walk(root)
               if node.tag in {"h3", "h4"} and re.match(r"(?i)^runway\s+\w+/\w+", node.text()))


def _group_tables(infos: list[dict]) -> list[dict]:
    out = []
    for info in infos:
        grid, label = info["grid"], str(info.get("context") or "").strip()
        if not label or len(grid) < 1 or len(grid) > 80:
            continue
        width = max((len(row) for row in grid), default=0)
        if width < 2 or width > 8:
            continue
        headerish = {_norm(cell.get("text")) for row in grid[:1] for cell in row}
        if {"by region", "by income", "by lending"} & headerish:
            continue
        cells = [cell.get("text") for row in grid for cell in row if cell.get("text")]
        if len(cells) < 2 or sum(len(str(text)) <= 80 for text in cells) / len(cells) < 0.85:
            continue
        out.append({"table_index": info["index"], "group": label,
                    "cell_count": len(cells), "row_count": len(grid)})
    return out


def _classification_group_kind(label: str) -> str | None:
    folded = _norm(label)
    if re.match(r"^(low|lower middle|upper middle|high) income economies\b", folded):
        return "income"
    if folded in {"ida", "blend", "ibrd"}:
        return "lending"
    return None


def _cell_group_plan(infos: list[dict], fields: list[str], schema: dict | None, task_text: str) -> dict | None:
    group_fields = {"group", "group_heading", "classification", "category"}
    group_field = next((field for field in fields if field in group_fields), None)
    if group_field is None or len(fields) != 2:
        return None
    item_field = next((field for field in fields if field != group_field), None)
    if item_field not in {"item", "economy", "country", "member", "value"}:
        return None
    groups = _group_tables(infos)
    task_folded = _norm(task_text)
    wants_income, wants_lending = "income" in task_folded, "lending" in task_folded
    if wants_income or wants_lending:
        allowed = ({"income"} if wants_income else set()) | ({"lending"} if wants_lending else set())
        groups = [group for group in groups if _classification_group_kind(group["group"]) in allowed]
    count = sum(group["cell_count"] for group in groups)
    minimum_groups = 7 if wants_income and wants_lending else 4 if wants_income else 3 if wants_lending else 2
    if len(groups) < minimum_groups or not count or not _count_matches_schema(count, schema):
        return None
    return {"mode": "cell_groups", "group_field": group_field, "item_field": item_field,
            "groups": groups, "expected_min_rows": count}


def _matrix_plan(infos: list[dict], fields: list[str], schema: dict | None, task_text: str,
                 *, first_row: bool = False) -> dict | None:
    if first_row and not re.search(r"(?i)\b(?:summary|total row|totals row|season-wide)\b", task_text or ""):
        return None
    title_fields: dict[str, str] = {}
    mapped_fields = list(fields)
    if first_row and "season" in mapped_fields:
        # Season-summary tables commonly carry the year only in a spanning title row, not in a data column.
        mapped_fields = [field for field in mapped_fields if field != "season"]
        if not mapped_fields:
            return None
        title_fields["season"] = "year"
    selected = _select_matrix(infos, mapped_fields, task_text)
    if selected is None:
        return None
    if title_fields:
        title_text = " ".join(cell.get("text") or "" for cell in infos[selected["table_index"]]["grid"][0])
        if not re.search(r"\b(?:19|20)\d{2}\b", title_text):
            return None
    count = 1 if first_row else selected["row_count"]
    if not first_row and not _count_matches_schema(count, schema):
        return None
    types = contract.schema_field_types(schema)
    numeric = sorted(field for field in fields if types.get(field) in {"integer", "number"})
    return {"mode": "matrix_first" if first_row else "matrix", "fields": list(fields),
            "mapped_fields": mapped_fields, "title_fields": title_fields, "numeric_fields": numeric,
            "table_index": selected["table_index"], "header_index": selected["header_index"],
            "mapping": {field: int(index) for field, index in selected["mapping"].items()},
            "expected_min_rows": min(selected["row_count"], 3)}


def _fact_rows_plan(root: _Node, fields: list[str], schema: dict | None, task_text: str) -> dict | None:
    if set(fields) != {"label", "value"}:
        return None
    pairs = _kv_rows(root)
    if len(pairs) < 3 or not _count_matches_schema(len(pairs), schema):
        return None
    scope = "before_runway_information" if re.search(r"(?i)runway information|airport facts", task_text or "") else ""
    return {"mode": "fact_rows", "label_field": "label", "value_field": "value", "scope": scope,
            "expected_min_rows": min(len(pairs), 3)}


_RUNWAY_FIELD_KINDS = {
    "designator": "designator", "runway": "designator", "heading": "heading",
    "length": "length", "length_ft": "length", "width": "width", "width_ft": "width",
    "dimensions": "dimensions", "dimensions_text": "dimensions",
    "airport_identifier": "identifier", "identifier": "identifier",
    "elevation": "elevation", "elevation_ft": "elevation", "elevation_text": "elevation_text",
}


def _runway_plan(root: _Node, fields: list[str], schema: dict | None, task_text: str) -> dict | None:
    if not re.search(r"(?i)runway", task_text or "") or re.search(r"(?i)helipad", task_text or ""):
        return None
    kinds = {}
    for field in fields:
        kind = _RUNWAY_FIELD_KINDS.get(field)
        if kind is None:
            return None
        kinds[field] = kind
    count = _runway_section_count(root)
    if not count or not _count_matches_schema(count, schema):
        return None
    types = contract.schema_field_types(schema)
    numeric = {field for field, kind in kinds.items()
               if kind in {"length", "width", "elevation"} and types.get(field) in {"integer", "number"}}
    return {"mode": "runway_rows", "fields": list(fields), "field_kinds": kinds,
            "numeric_fields": sorted(numeric), "expected_min_rows": count}


_FACT_FIELD_LABELS = {
    "artcc": "artcc", "fss": "fss", "attendance": "attendance",
    "elevation": "elevation", "elevation_ft": "elevation", "elevation_text": "elevation",
    "identifier": "faa identifier", "airport_identifier": "faa identifier",
    "airport_name": "<airport name>",
}


def _fact_object_plan(root: _Node, fields: list[str], schema: dict | None, task_text: str) -> dict | None:
    if not re.search(r"(?i)airport|facts?|elevation|artcc|fss|attendance", task_text or ""):
        return None
    pairs = dict(_kv_rows(root))
    folded_pairs = {_norm(key): value for key, value in pairs.items()}
    airport_name = None
    if any(_FACT_FIELD_LABELS.get(field) == "<airport name>" for field in fields):
        match = re.match(r"(?i)^airnav:\s*\S+\s+-\s+(.+)$", _document_title(root))
        if not match:
            return None
        airport_name = _clean(match.group(1))
    mapping = {}
    for field in fields:
        label = _FACT_FIELD_LABELS.get(field, _norm(field.replace("_", " ")))
        if label == "<airport name>":
            mapping[field] = {"kind": "airport_name", "expected": airport_name}
            continue
        if _norm(label) not in folded_pairs:
            return None
        mapping[field] = {"kind": "fact", "label": label}
    types = contract.schema_field_types(schema)
    numeric = {field for field in fields if types.get(field) in {"integer", "number"}}
    return {"mode": "fact_object", "fields": list(fields), "field_map": mapping,
            "numeric_fields": sorted(numeric)}


def _nested_array_field(schema: dict | None, fields: list[str]) -> tuple[str, dict | None, list[str]] | None:
    array_fields = sorted(_array_fields(schema) & set(fields))
    if len(array_fields) != 1:
        return None
    field = array_fields[0]
    item_schema = contract.schema_array_records_schema(schema, field)
    item_fields = _schema_fields(item_schema) if item_schema is not None else []
    return field, item_schema, item_fields


def _airnav_nested_object_plan(root: _Node, fields: list[str], schema: dict | None, task_text: str) -> dict | None:
    nested = _nested_array_field(schema, fields)
    if nested is None:
        return None
    list_field, item_schema, item_fields = nested
    if "runway" not in _norm(list_field) or not re.search(r"(?i)runway", task_text or ""):
        return None
    scalar_fields = [field for field in fields if field != list_field]
    if not scalar_fields:
        return None
    scalar = _fact_object_plan(root, scalar_fields, schema, task_text)
    if scalar is None:
        return None
    if not item_fields:
        item_fields = ["designator", "length_ft", "width_ft"]
    kinds = {}
    for field in item_fields:
        kind = _RUNWAY_FIELD_KINDS.get(field)
        if kind is None:
            return None
        kinds[field] = kind
    count = _runway_section_count(root)
    if not count or not _count_matches_schema(count, item_schema):
        return None
    types = contract.schema_field_types(item_schema)
    numeric = sorted(field for field, kind in kinds.items()
                     if kind in {"length", "width", "elevation"} and types.get(field) in {"integer", "number"})
    return {"mode": "airnav_object_runways", "fields": list(fields), "scalar_fields": scalar_fields,
            "field_map": scalar["field_map"], "numeric_fields": scalar["numeric_fields"],
            "list_field": list_field, "nested_fields": item_fields, "nested_field_kinds": kinds,
            "nested_numeric_fields": numeric, "expected_min_rows": count}


def _has_class(node: _Node, class_name: str) -> bool:
    return class_name in str(node.attrs.get("class") or "").split()


def _find_class(node: _Node, class_name: str) -> _Node | None:
    for child in _walk(node):
        if _has_class(child, class_name):
            return child
    return None


def _next_element(node: _Node) -> _Node | None:
    parent = node.parent
    if parent is None:
        return None
    try:
        index = parent.children.index(node)
    except ValueError:
        return None
    for sibling in parent.children[index + 1:]:
        if isinstance(sibling, _Node):
            return sibling
    return None


def _adw_classification_table(root: _Node) -> tuple[_Node, int] | None:
    for heading in _walk(root):
        if heading.tag not in {"h1", "h2", "h3"} or _norm(heading.text()) != "scientific classification":
            continue
        sibling = _next_element(heading)
        while sibling is not None and sibling.tag != "table":
            sibling = _next_element(sibling)
        if sibling is None:
            continue
        grid = _expand_table(sibling)
        if not grid or len(grid[0]) < 2:
            continue
        if _norm(grid[0][0].get("text")) != "rank" or _norm(grid[0][1].get("text")) != "scientific name":
            continue
        rows = 0
        structured = 0
        for tr in _direct_rows(sibling):
            cells = _cells(tr)
            if len(cells) < 2 or cells[0].tag != "td":
                continue
            if not cells[0].text() or not cells[1].text():
                continue
            rows += 1
            if _find_class(cells[1], "taxon-link") is not None and _find_class(cells[1], "vernacular-name") is not None:
                structured += 1
        if rows >= 5 and rows == structured:
            return sibling, rows
    return None


_ADW_SCALAR_FIELD_KINDS = {
    "species": "scientific", "scientific_name": "scientific", "binomial": "scientific",
    "common_name": "common", "vernacular_name": "common",
}
_ADW_NESTED_FIELD_KINDS = {
    "rank": "rank", "name": "name", "taxon": "name", "scientific_name": "name",
    "common_name": "common", "vernacular_name": "common",
}


def _adw_nested_object_plan(root: _Node, fields: list[str], schema: dict | None, task_text: str) -> dict | None:
    nested = _nested_array_field(schema, fields)
    if nested is None:
        return None
    list_field, item_schema, item_fields = nested
    if "classification" not in _norm(list_field) or not re.search(r"(?i)classification|taxonomy", task_text or ""):
        return None
    scalar_fields = [field for field in fields if field != list_field]
    if not scalar_fields:
        return None
    scalar_kinds = {}
    for field in scalar_fields:
        kind = _ADW_SCALAR_FIELD_KINDS.get(field)
        if kind is None:
            return None
        scalar_kinds[field] = kind
    scientific = next((node for node in _walk(root) if node.tag == "h1" and _has_class(node, "rank--Species")), None)
    vernacular = next((node for node in _walk(root)
                       if node.tag == "p" and _has_class(node, "vernacular-name")), None)
    if scientific is None or not scientific.text() or vernacular is None or not vernacular.text():
        return None
    found = _adw_classification_table(root)
    if found is None:
        return None
    _table, count = found
    if not item_fields:
        item_fields = ["rank", "name"]
    if not 2 <= len(item_fields) <= 3:
        return None
    kinds = {}
    for field in item_fields:
        kind = _ADW_NESTED_FIELD_KINDS.get(field)
        if kind is None:
            return None
        kinds[field] = kind
    if not _count_matches_schema(count, item_schema):
        return None
    return {"mode": "adw_object_classification", "fields": list(fields), "scalar_fields": scalar_fields,
            "scalar_field_kinds": scalar_kinds, "list_field": list_field,
            "nested_fields": item_fields, "nested_field_kinds": kinds, "expected_min_rows": count}


def _payload_for_plan(plan: dict, start_url: str) -> dict:
    code = _emit_script(start_url, plan)
    shape = "extract table-shaped verbatim records deterministically"
    if plan["mode"] == "cell_groups":
        shape = "extract one verbatim record per multi-column table cell"
    elif plan["mode"] == "pre_catalog":
        shape = "extract fixed-width catalog rows verbatim"
    elif plan["mode"] == "runway_rows":
        shape = "extract runway key/value sections as verbatim records"
    elif plan["mode"] == "fact_rows":
        shape = "extract key/value fact rows verbatim"
    elif plan["mode"] in {"airnav_object_runways", "adw_object_classification"}:
        shape = "extract scalar facts plus one nested verbatim record list deterministically"
    return {"reasoning": "", "shape": shape, "params": {}, "code": code}


_UNSAFE_RECORD_TASK_RX = re.compile(
    r"(?i)(?:\bsort(?:ed|ing)?\b|\bfilter(?:ed|ing)?\b|\bmatching\b|\bwhose\b|\bwhere\b|\btop\s+\d+\b|"
    r"\bfirst\s+\d+\b|\blatest\b|\boldest\b|\blargest\b|\bsmallest\b|\bstrongest\b|\bdedup|\bunique\b|"
    r"\bcount(?:ed|ing)?\b|\bcalculat|\bcomput)"
)
_BROAD_RECORD_TASK_RX = re.compile(
    r"(?i)(?:\bevery\b|\ball\b|\beach\b|\bone(?: compact)? record per\b|\ba flat record for every\b|\bper subsection\b)"
)


def _record_task_compatible(mode: str, task_text: str) -> bool:
    if _UNSAFE_RECORD_TASK_RX.search(task_text or ""):
        return False
    target_restricted = re.sub(r"(?i)\bfor\s+(?:every|each|all)\b", "", task_text or "")
    if re.search(r"(?i)\bfor\b", target_restricted):
        return False
    if _BROAD_RECORD_TASK_RX.search(task_text or ""):
        return True
    # The fact-row shape is inherently bounded by its section and is often phrased "extract label/value rows".
    return mode == "fact_rows" and bool(re.search(r"(?i)label/value|fact rows|facts tables", task_text or ""))


def table_writer_payload(task: dict, html: str, base_url: str) -> dict | None:
    """A writer-shaped payload for a confident table extraction step, or None for the LLM writer."""
    try:
        spec = contract.StepSpec.from_task(task)
    except (TypeError, ValueError):
        return None
    if spec.task_kind not in {"extract_records", "extract_value"} or spec.effect_class != "read_only" or spec.session_id:
        return None
    schema = spec.output_schema or {}
    fields = _schema_fields(schema)
    if not fields or len(fields) > contract.MAX_RECORD_FIELDS:
        return None
    declared_array_fields = _array_fields(schema)
    if declared_array_fields - set(fields):
        return None
    array_fields = declared_array_fields & set(fields)
    nested_object = bool(array_fields)
    if nested_object and (spec.task_kind != "extract_value" or len(array_fields) != 1):
        return None
    start_url = str(spec.start_url or task.get("start_url") or "").strip()
    if not start_url:
        return None
    # Directory listings have their own opt-in writer. Do not let the table path silently change the
    # semantics of ATLAS_DETERMINISTIC_LISTING=off.
    if det_listing.recognize_listing(html, base_url) is not None:
        return None
    root = _parse_dom(html)
    if root is None:
        return None
    infos = _table_infos(root)

    plan = None
    if nested_object:
        plan = (_airnav_nested_object_plan(root, fields, schema, spec.task)
                or _adw_nested_object_plan(root, fields, schema, spec.task))
    elif spec.task_kind == "extract_records":
        # Specific record shapes first; the generic matrix path is intentionally last.
        plan = (_runway_plan(root, fields, schema, spec.task)
                or _cell_group_plan(infos, fields, schema, spec.task)
                or _catalog_plan(root, fields, schema)
                or _fact_rows_plan(root, fields, schema, spec.task)
                or _matrix_plan(infos, fields, schema, spec.task))
    else:
        plan = (_fact_object_plan(root, fields, schema, spec.task)
                or _matrix_plan(infos, fields, schema, spec.task, first_row=True))
    if plan is None:
        return None
    if spec.task_kind == "extract_records" and not _record_task_compatible(plan["mode"], spec.task):
        return None
    return _payload_for_plan(plan, start_url)


_EXTRACT_JS = r"""(cfg) => {
  const clean = (s) => (s || '').replace(/\s+/g, ' ').trim();
  const norm = (s) => clean(s).toLowerCase().replace(/&/g, ' and ').replace(/[^a-z0-9]+/g, ' ').replace(/\s+/g, ' ').trim();
  const text = (el) => {
    if (!el) return '';
    const responsive = [...el.querySelectorAll('*')].some((node) =>
      node.classList && node.classList.contains('md:hidden') &&
      !node.classList.contains('max-md:hidden'));
    if (responsive && window.matchMedia && window.matchMedia('(min-width: 768px)').matches) {
      const clone = el.cloneNode(true);
      [...clone.querySelectorAll('*')].forEach((node) => {
        if (node.classList && node.classList.contains('md:hidden') && !node.classList.contains('max-md:hidden')) node.remove();
      });
      return clean(clone.textContent || '');
    }
    return clean(el.innerText || el.textContent || '');
  };
  const matchText = (el) => {
    if (!el) return '';
    const clone = el.cloneNode(true);
    clone.querySelectorAll('sup,script,style').forEach((node) => node.remove());
    return clean(clone.textContent || '');
  };
  const directRows = (table) => [...table.querySelectorAll('tr')].filter((tr) => tr.closest('table') === table);
  const cellsOf = (tr) => [...tr.children].filter((c) => ['TD', 'TH'].includes(c.tagName));
  const expand = (table) => {
    const rows = directRows(table).filter((tr) => !tr.closest('tfoot'));
    const grid = [];
    let serial = 0;
    rows.forEach((tr, r) => {
      while (grid.length <= r) grid.push([]);
      let c = 0;
      for (const cellNode of cellsOf(tr)) {
        while (grid[r][c]) c++;
        const colspan = Math.max(1, Math.min(100, parseInt(cellNode.getAttribute('colspan') || '1', 10) || 1));
        const rowspan = Math.max(1, Math.min(100, parseInt(cellNode.getAttribute('rowspan') || '1', 10) || 1));
        serial++;
        const entry = {text: text(cellNode), match: matchText(cellNode), header: cellNode.tagName === 'TH',
                       cell: serial, colspan, rowspan};
        for (let dy = 0; dy < rowspan; dy++) {
          const rr = r + dy;
          while (grid.length <= rr) grid.push([]);
          for (let dx = 0; dx < colspan; dx++) {
            while (grid[rr].length <= c + dx) grid[rr].push(null);
            if (!grid[rr][c + dx]) grid[rr][c + dx] = entry;
          }
        }
        c += colspan;
      }
    });
    const width = Math.max(0, ...grid.map((row) => row.length));
    return grid.map((row) => Array.from({length: width}, (_, i) => row[i] || {text: '', header: false, cell: 0}));
  };
  const distinctCells = (row) => new Set(row.filter((c) => c.text).map((c) => c.cell)).size;
  const headerMatches = (field, header) => {
    const aliases = cfg.aliases && cfg.aliases[field] ? cfg.aliases[field] : [];
    const forms = new Set([norm(field.replace(/_/g, ' ')), ...aliases.map(norm)]);
    const hn = norm(header);
    if (!hn) return false;
    if (forms.has(hn)) return true;
    const stop = new Set(['the','a','an','of','in','displayed','text','value','exact','table','total']);
    const ht = new Set(hn.split(' ').filter((x) => x && !stop.has(x)));
    for (const form of forms) {
      const ft = new Set(form.split(' ').filter((x) => x && !stop.has(x)));
      if (!ft.size) continue;
      const subset = (a, b) => [...a].every((x) => b.has(x));
      if (subset(ft, ht) || subset(ht, ft)) return true;
    }
    return false;
  };
  const findHeader = (grid) => {
    const mappedFields = cfg.mapped_fields || cfg.fields;
    for (let hi = 0; hi < Math.min(4, grid.length); hi++) {
      if (distinctCells(grid[hi]) < 2) continue;
      let ok = true;
      for (const field of mappedFields) {
        const cell = grid[hi][cfg.mapping[field]];
        if (!cell || !cell.match || !headerMatches(field, cell.match)) { ok = false; break; }
      }
      if (ok) return {headerIndex: hi, mapping: cfg.mapping};
    }
    return null;
  };
  const tables = () => [...document.querySelectorAll('table')];
  const matrix = (firstRow) => {
    const table = tables()[cfg.table_index];
    if (!table) throw new Error('deterministic table index missing');
    const grid = expand(table);
    const found = findHeader(grid);
    if (!found || found.headerIndex !== cfg.header_index) throw new Error('deterministic table headers changed');
    if (JSON.stringify(found.mapping) !== JSON.stringify(cfg.mapping)) throw new Error('deterministic table column mapping changed');
    const rows = [];
    const titleText = ((grid[0] || []).map((cell) => cell.text || '').join(' '));
    const titleYear = (titleText.match(/\b(?:19|20)\d{2}\b/) || [''])[0];
    const mappedFields = cfg.mapped_fields || cfg.fields;
    for (const row of grid.slice(found.headerIndex + 1)) {
      if (row.filter((c) => c.text).length < Math.max(1, Math.min(2, mappedFields.length))) continue;
      const out = {};
      let empty = 0;
      for (const field of cfg.fields) {
        let value;
        if (cfg.title_fields && cfg.title_fields[field] === 'year') {
          value = titleYear;
        } else {
          value = clean((row[found.mapping[field]] || {}).text || '');
        }
        if (value === '') empty++;
        out[field] = (cfg.numeric_fields || []).includes(field) && value !== '' ? numeric(value) : value;
      }
      if (empty < cfg.fields.length) rows.push(out);
    }
    if (rows.length < (cfg.expected_min_rows || 1)) throw new Error('deterministic table rows missing');
    return firstRow ? rows[0] : rows;
  };
  const elementOrderBefore = (a, b) => !!(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
  const kvPairs = (beforeRunway) => {
    let anchor = null;
    if (beforeRunway) {
      anchor = [...document.querySelectorAll('h1,h2,h3,h4')].find((h) => norm(text(h)).includes('runway information')) || null;
    }
    const pairs = [];
    const add = (k, v) => {
      k = clean(k).replace(/:+$/, '').trim();
      v = clean(v);
      if (k && v) pairs.push({label: k, value: v});
    };
    for (const table of tables()) {
      if (anchor && !elementOrderBefore(table, anchor)) continue;
      for (const tr of directRows(table)) {
        if (anchor && !elementOrderBefore(tr, anchor)) continue;
        const cells = cellsOf(tr);
        if (cells.length >= 2 && /:\s*$/.test(text(cells[0]))) add(text(cells[0]), text(cells[1]));
      }
    }
    for (const dl of document.querySelectorAll('dl')) {
      if (anchor && !elementOrderBefore(dl, anchor)) continue;
      let pending = null;
      for (const child of dl.children) {
        if (child.tagName === 'DT') pending = text(child);
        else if (child.tagName === 'DD' && pending) { add(pending, text(child)); pending = null; }
      }
    }
    return pairs;
  };
  const factRows = () => {
    const rows = kvPairs(cfg.scope === 'before_runway_information');
    if (rows.length < (cfg.expected_min_rows || 1)) throw new Error('deterministic fact rows missing');
    return rows.map((row) => ({[cfg.label_field]: row.label, [cfg.value_field]: row.value}));
  };
  const firstNumber = (value) => {
    const match = String(value || '').replace(/,/g, '').match(/-?\d+(?:\.\d+)?/);
    return match ? match[0] : '';
  };
  const numeric = (raw) => {
    const token = firstNumber(raw);
    if (!token) throw new Error('numeric fact missing');
    return token.includes('.') ? parseFloat(token) : parseInt(token, 10);
  };
  const factObject = () => {
    const pairs = kvPairs(true);
    const byNorm = new Map(pairs.map((row) => [norm(row.label), row.value]));
    const out = {};
    for (const field of (cfg.scalar_fields || cfg.fields)) {
      const spec = cfg.field_map[field];
      let value = '';
      if (spec.kind === 'airport_name') {
        const wanted = norm(spec.expected || '');
        const before = [...document.querySelectorAll('td b, td strong, b, strong')]
          .map((el) => text(el))
          .filter((t) => t.length >= 5 && t.length <= 100 && norm(t) === wanted);
        value = before[0] || '';
      } else {
        value = byNorm.get(norm(spec.label)) || '';
      }
      if (!value) throw new Error('deterministic fact missing: ' + field);
      out[field] = cfg.numeric_fields.includes(field) ? numeric(value) : value;
    }
    return out;
  };
  const contextLabel = (table) => {
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_ELEMENT);
    let current = '';
    let node = walker.currentNode;
    while (node) {
      if (node === table) return current;
      if (!node.closest || !node.closest('table')) {
        if (['H1','H2','H3','H4','H5','H6','P','B','STRONG'].includes(node.tagName)) {
          const t = text(node);
          const letters = t.replace(/[^A-Za-z]+/g, '');
          const n = norm(t);
          if (t.length >= 2 && t.length <= 140 && !/^\[?\s*\d+\s*\]?$/.test(t) &&
              letters.length >= 2 && (letters === letters.toUpperCase() || /income|ida|blend|ibrd|region/.test(n))) {
            current = t;
          }
        }
      }
      node = walker.nextNode();
    }
    return current;
  };
  const cellGroups = () => {
    const all = tables();
    const rows = [];
    for (const group of cfg.groups) {
      const table = all[group.table_index];
      if (!table) throw new Error('deterministic classification table missing');
      const liveLabel = contextLabel(table);
      if (norm(liveLabel) !== norm(group.group)) throw new Error('deterministic classification group changed');
      for (const tr of directRows(table)) {
        for (const cell of cellsOf(tr)) {
          const value = text(cell);
          if (!value) continue;
          rows.push({[cfg.group_field]: liveLabel, [cfg.item_field]: value});
          if (rows.length > 5000) throw new Error('deterministic classification rows above maximum');
        }
      }
    }
    if (rows.length < (cfg.expected_min_rows || 1)) throw new Error('deterministic classification rows missing');
    return rows;
  };
  const preCatalog = () => {
    const rows = [];
    for (const pre of document.querySelectorAll('pre')) {
      const lines = (pre.innerText || pre.textContent || '').split(/\r?\n/);
      for (const rawLine of lines) {
        const line = rawLine;
        if (!/^\d{5}\s+\d{4}\s+[A-Za-z]{3}\s+\d{2}\s+/.test(line)) continue;
        const rec = {
          catalog_number: clean(line.slice(0, 5)),
          date: clean(line.slice(7, 18)),
          saros: clean(line.slice(42, 47)),
          type: clean(line.slice(49, 52)),
          width: clean(line.slice(88, 93)),
          duration: clean(line.slice(93, 100)),
        };
        rec.year = rec.date.slice(0, 4);
        rec.month = rec.date.slice(5, 8);
        rec.day = rec.date.slice(9);
        rec.type_code = rec.type.charAt(0);
        rec.width_km = rec.width;
        rec.central_duration = rec.duration;
        if (!rec.date) continue;
        const out = {};
        for (const field of cfg.fields) {
          const value = rec[field] || '';
          out[field] = (cfg.numeric_fields || []).includes(field) && value !== '' ? numeric(value) : value;
        }
        rows.push(out);
      }
    }
    if (rows.length < (cfg.expected_min_rows || 1)) throw new Error('deterministic catalog rows missing');
    return rows;
  };
  const runwayRows = () => {
    const pairs = kvPairs(true);
    const byNorm = new Map(pairs.map((row) => [norm(row.label), row.value]));
    const headings = [...document.querySelectorAll('h3,h4')]
      .filter((h) => /^runway\s+\S+\/\S+/i.test(text(h)));
    const rows = [];
    for (const heading of headings) {
      let table = heading.nextElementSibling;
      while (table && table.tagName !== 'TABLE') table = table.nextElementSibling;
      if (!table) continue;
      const kv = new Map();
      for (const tr of directRows(table)) {
        const cells = cellsOf(tr);
        if (cells.length >= 2 && /:\s*$/.test(text(cells[0]))) {
          kv.set(norm(text(cells[0]).replace(/:+$/, '')), text(cells[1]));
        }
      }
      const dimensions = kv.get('dimensions') || '';
      const dim = dimensions.replace(/,/g, '').match(/(\d+(?:\.\d+)?)\s*x\s*(\d+(?:\.\d+)?)\s*ft/i);
      const headingText = text(heading);
      const designator = clean(headingText.replace(/^runway\s+/i, ''));
      const base = {designator, heading: headingText, dimensions, length: '', width: '',
                    identifier: byNorm.get('faa identifier') || '', elevation: byNorm.get('elevation') || '',
                    elevation_text: byNorm.get('elevation') || ''};
      if (dim) { base.length = dim[1]; base.width = dim[2]; }
      const out = {};
      const rowFields = cfg.nested_fields || cfg.fields;
      const rowKinds = cfg.nested_field_kinds || cfg.field_kinds;
      const rowNumeric = cfg.nested_numeric_fields || cfg.numeric_fields || [];
      for (const field of rowFields) {
        const kind = rowKinds[field];
        let value = base[kind] || '';
        if (!value) throw new Error('runway field missing: ' + field);
        if (rowNumeric.includes(field)) value = numeric(value);
        out[field] = value;
      }
      rows.push(out);
    }
    if (rows.length < (cfg.expected_min_rows || 1)) throw new Error('runway rows missing');
    return rows;
  };
  const airnavObjectRunways = () => {
    const out = factObject();
    const rows = runwayRows();
    if (!rows.length) throw new Error('nested runway rows missing');
    out[cfg.list_field] = rows;
    return out;
  };
  const adwClassificationRows = () => {
    const heading = [...document.querySelectorAll('h1,h2,h3')]
      .find((h) => norm(text(h)) === 'scientific classification');
    if (!heading) throw new Error('scientific classification heading missing');
    let table = heading.nextElementSibling;
    while (table && table.tagName !== 'TABLE') table = table.nextElementSibling;
    if (!table) throw new Error('scientific classification table missing');
    const grid = expand(table);
    const header = grid[0] || [];
    if (norm((header[0] || {}).text || '') !== 'rank' || norm((header[1] || {}).text || '') !== 'scientific name') {
      throw new Error('scientific classification headers changed');
    }
    const rows = [];
    for (const tr of directRows(table)) {
      const cells = cellsOf(tr);
      if (cells.length < 2 || cells[0].tagName !== 'TD') continue;
      const rank = text(cells[0]);
      const taxonNode = cells[1].querySelector('.taxon-link');
      const commonNode = cells[1].querySelector('.vernacular-name');
      const taxon = text(taxonNode);
      const common = text(commonNode);
      if (!rank || !taxon || !common) throw new Error('scientific classification row malformed');
      const out = {};
      for (const field of cfg.nested_fields) {
        const kind = cfg.nested_field_kinds[field];
        out[field] = kind === 'rank' ? rank : kind === 'common' ? common : taxon;
      }
      rows.push(out);
    }
    if (rows.length < (cfg.expected_min_rows || 1)) throw new Error('scientific classification rows missing');
    return rows;
  };
  const adwObjectClassification = () => {
    const scientificNode = [...document.querySelectorAll('h1')]
      .find((h) => (h.getAttribute('class') || '').split(/\s+/).includes('rank--Species'));
    const commonNode = document.querySelector('hgroup p.vernacular-name') || document.querySelector('p.vernacular-name');
    const scientific = text(scientificNode);
    const common = text(commonNode);
    if (!scientific || !common) throw new Error('species identity missing');
    const out = {};
    for (const field of cfg.scalar_fields) {
      out[field] = cfg.scalar_field_kinds[field] === 'scientific' ? scientific : common;
    }
    out[cfg.list_field] = adwClassificationRows();
    return out;
  };
  if (cfg.mode === 'matrix') return matrix(false);
  if (cfg.mode === 'matrix_first') return matrix(true);
  if (cfg.mode === 'cell_groups') return cellGroups();
  if (cfg.mode === 'pre_catalog') return preCatalog();
  if (cfg.mode === 'fact_rows') return factRows();
  if (cfg.mode === 'fact_object') return factObject();
  if (cfg.mode === 'runway_rows') return runwayRows();
  if (cfg.mode === 'airnav_object_runways') return airnavObjectRunways();
  if (cfg.mode === 'adw_object_classification') return adwObjectClassification();
  throw new Error('unknown deterministic table mode');
}"""


def _emit_script(start_url: str, plan: dict) -> str:
    cfg = dict(plan)
    cfg["aliases"] = {field: sorted(_field_forms(field)) for field in plan.get("fields") or []}
    return f"""def run(page, params):
    goto(page, {start_url!r})
    cfg = {cfg!r}
    answer = page.evaluate(r\"\"\"{_EXTRACT_JS}\"\"\", cfg)
    if answer is None:
        raise RuntimeError('deterministic table extraction returned no answer')
    return answer"""
