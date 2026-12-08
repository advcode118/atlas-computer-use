"""Deterministic script generation for simple directory-listing leaf steps.

The recognizer is deliberately narrow: it emits a script only for plain autoindex/table listings whose
columns and requested fields are unambiguous. Anything else returns None and the normal writer runs.
"""
from __future__ import annotations

import re
import urllib.parse
from html.parser import HTMLParser
from typing import Any

from . import contract

_INDEX_WORDS = ("index of", "directory listing")

_FILE_TOKEN_RX = re.compile(
    r"(?i)(?<![\w/.-])([A-Za-z0-9][A-Za-z0-9._+~%()-]*\."
    r"(?:tar(?:\.(?:gz|bz2|xz|zst|lz|lzma|z))?|tgz|tbz2?|txz|zip|gz|bz2|xz|zst|7z|rar|exe|msi|dmg|pkg|rpm|deb|"
    r"txt|pdf|asc|sigstore|sig|sign|crt|sha\d*|md5|iso|img|jar|whl|gem|csv|json|xml|shar|gsb))(?![\w/.-])"
)
_VERSION_RX = re.compile(r"(?<![\d.])(\d+\.\d+(?:\.\d+){0,3}(?:[-.]?(?:rc|alpha|beta)\d*)?)(?![\d.])", re.I)
_ARCHIVE_EXT_RX = re.compile(r"(?i)\.(tar\.gz|tar\.bz2|tar\.xz|tgz|tbz2?|txz|zip|tar)\b")
_BROAD_TOKEN_RX = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+~%()/=-]{2,}")
_PRE_ROW_DATE_SIZE_RX = re.compile(
    r"^((?:\d{2}-[A-Za-z]{3}-\d{4}|\d{4}-\d{2}-\d{2})\s+\d{2}:\d{2}(?::\d{2})?)\s+"
    r"(-|\d[\d,]*(?:\.\d+)?\s*(?:[KMGTPE]i?B?|B)?)\s*$",
    re.I,
)
_INTEGER_SIZE_RX = re.compile(r"\d+")
_UNSUPPORTED_TASK_RX = re.compile(r"(?i)(?:\bexcept\b|\bexcluding\b|\bother than\b|\binstead of\b|\brather than\b|\blatest\b|\boldest\b|\blargest\b|\bsmallest\b|\balphabetical\b|\btop\s+\d+\b|\bfirst\s+\d+\b|\bsort(?:ed|ing)?\b)")
_PAGE_ORDER_RX = re.compile(r"(?i)(?:order (?:in which )?they appear|as they appear|as listed|listing order|order shown|order in the listing)")


def _clean(text: Any) -> str:
    return " ".join(str(text or "").split())


def _header_norm(text: Any) -> str:
    text = _clean(text).casefold()
    text = re.sub(r"[↓↑↕↧↥:]", " ", text)
    text = re.sub(r"[^a-z0-9 ]+", " ", text)
    return " ".join(text.split())


def _header_semantic(text: Any) -> str | None:
    norm = _header_norm(text)
    if norm in {"name", "file name", "filename"}:
        return "name"
    if norm in {"date", "last modified", "modified", "date modified", "last modification", "modified date"}:
        return "date"
    if norm in {"size", "file size"}:
        return "size"
    if norm in {"type", "file type", "content type", "mime type"}:
        return "type"
    if norm in {"description", "desc"}:
        return "description"
    return None


def _field_semantic(field: Any) -> str | None:
    norm = _header_norm(str(field or "").replace("_", " "))
    if norm in {"name", "filename", "file name", "file"}:
        return "name"
    if norm in {"date", "last modified", "modified", "modification date", "modified date", "mtime",
                "displayed date", "release date"}:
        return "date"
    if norm in {"size", "file size", "displayed size", "size text", "bytes", "byte size", "size bytes"}:
        return "size"
    if norm in {"type", "file type", "content type", "mime type"}:
        return "type"
    if norm in {"description", "desc"}:
        return "description"
    return None


class _ListingHTMLParser(HTMLParser):
    def __init__(self, base_url: str):
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.title_parts: list[str] = []
        self.heading_parts: list[str] = []
        self.tables: list[dict] = []
        self.pre_blocks: list[dict] = []
        self._title = False
        self._heading = False
        self._skip = 0
        self._table: dict | None = None
        self._row: list[dict] | None = None
        self._cell: dict | None = None
        self._link: dict | None = None
        self._pre: dict | None = None
        self._pre_len = 0

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        attrs = dict(attrs)
        if tag in {"script", "style", "noscript", "template", "svg"}:
            self._skip += 1
            return
        if self._skip:
            return
        if tag == "title":
            self._title = True
        elif tag in {"h1", "h2"}:
            self._heading = True
        elif tag == "pre" and self._pre is None:
            self._pre = {"text": [], "anchors": []}
            self._pre_len = 0
        elif tag == "table" and self._table is None:
            self._table = {"rows": []}
        elif self._table is not None and tag == "tr" and self._row is None:
            self._row = []
        elif self._row is not None and tag in {"td", "th"} and self._cell is None:
            self._cell = {"header": tag == "th", "text": [], "links": []}
        elif tag == "br" and self._pre is not None:
            self._pre["text"].append("\n")
        elif tag == "a" and self._link is None:
            href = str(attrs.get("href") or "").strip()
            if href and not href.startswith(("javascript:", "mailto:", "tel:", "#")):
                pos = self._pre_len if self._pre is not None else None
                self._link = {"href": urllib.parse.urljoin(self.base_url, href), "text": [], "pos": pos}

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in {"script", "style", "noscript", "template", "svg"} and self._skip:
            self._skip -= 1
            return
        if self._skip:
            return
        if tag == "title":
            self._title = False
        elif tag in {"h1", "h2"}:
            self._heading = False
        elif tag == "a" and self._link is not None:
            link = {**self._link, "text": "".join(self._link["text"])}
            if self._cell is not None:
                self._cell["links"].append(link)
            if self._pre is not None:
                self._pre["anchors"].append(link)
            self._link = None
        elif self._cell is not None and tag in {"td", "th"}:
            self._cell["text"] = "".join(self._cell["text"])
            if self._row is not None:
                self._row.append(self._cell)
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if self._table is not None and self._row:
                self._table["rows"].append(self._row)
            self._row = None
        elif tag == "table" and self._table is not None:
            self.tables.append(self._table)
            self._table = None
            self._row = None
            self._cell = None
        elif tag == "pre" and self._pre is not None:
            self._pre["text"] = "".join(self._pre["text"])
            self.pre_blocks.append(self._pre)
            self._pre = None

    def handle_data(self, data):
        if self._skip:
            return
        if self._title:
            self.title_parts.append(data)
        if self._heading:
            self.heading_parts.append(data)
        if self._pre is not None:
            self._pre["text"].append(data)
            self._pre_len += len(data)
        if self._link is not None:
            self._link["text"].append(data)
        if self._cell is not None:
            self._cell["text"].append(data)

    def title(self) -> str:
        return _clean("".join(self.title_parts))

    def headings(self) -> str:
        return _clean("".join(self.heading_parts))


def _parent_name(name: str) -> bool:
    return not name or name == "../" or _header_norm(name) in {"parent directory", "parent directory/", "to parent directory"}


def _table_plan(tables: list[dict], indexish: bool) -> dict | None:
    candidates = []
    for table in tables:
        rows = table.get("rows") or []
        header_i = None
        for i, row in enumerate(rows[:8]):
            if sum(1 for cell in row if cell.get("header")) >= 2:
                header_i = i
                break
        if header_i is None:
            for i, row in enumerate(rows[:4]):
                semantics = {_header_semantic(cell.get("text")) for cell in row}
                if "name" in semantics and ({"date", "size"} & semantics):
                    header_i = i
                    break
        if header_i is None or not rows:
            continue
        header_cells = rows[header_i]
        columns: dict[str, int] = {}
        header_texts: dict[str, str] = {}
        ambiguous = False
        for idx, cell in enumerate(header_cells):
            semantic = _header_semantic(cell.get("text"))
            if not semantic:
                continue
            if semantic in columns:
                ambiguous = True
                break
            columns[semantic] = idx
            header_texts[semantic] = _header_norm(cell.get("text"))
        if ambiguous or "name" not in columns or not ({"date", "size"} & set(columns)):
            continue
        needed_max = max(columns.values())
        data_rows = []
        names = []
        for row in rows[header_i + 1:]:
            if len(row) <= needed_max:
                continue
            name_cell = row[columns["name"]]
            links = name_cell.get("links") or []
            if len(links) != 1:
                continue
            name = _clean(links[0].get("text"))
            if _parent_name(name):
                continue
            values = {"name": name}
            for semantic, idx in columns.items():
                if semantic != "name":
                    values[semantic] = _clean(row[idx].get("text"))
            data_rows.append(values)
            names.append(name)
        if data_rows and (len(data_rows) >= 2 or indexish):
            candidate = {
                "kind": "table", "columns": columns, "header_texts": header_texts,
                "rows": data_rows, "names": names, "row_count": len(data_rows),
            }
            candidates.append(candidate)
    return candidates[0] if len(candidates) == 1 else None


def _pre_line(text: str, pos: int | None) -> str:
    if pos is None:
        return ""
    start = text.rfind("\n", 0, pos) + 1
    end = text.find("\n", pos)
    if end < 0:
        end = len(text)
    return text[start:end]


def _pre_plan(pre_blocks: list[dict], indexish: bool) -> dict | None:
    if len(pre_blocks) != 1:
        return None
    candidates = []
    for pre in pre_blocks:
        text = str(pre.get("text") or "")
        rows = []
        names = []
        for link in pre.get("anchors") or []:
            name = _clean(link.get("text"))
            if _parent_name(name):
                continue
            line = _pre_line(text, link.get("pos"))
            compact = _clean(line)
            pos = compact.find(name)
            if pos < 0:
                continue
            rest = compact[pos + len(name):].strip()
            match = _PRE_ROW_DATE_SIZE_RX.match(rest)
            if not match:
                continue
            rows.append({"name": name, "date": match.group(1), "size": match.group(2), "line": line.strip()})
            names.append(name)
        if len(rows) >= 2 or (rows and indexish):
            candidate = {
                "kind": "pre", "columns": {"name": 0, "date": 1, "size": 2}, "header_texts": {},
                "rows": rows, "names": names, "row_count": len(rows),
            }
            candidates.append(candidate)
    return candidates[0] if len(candidates) == 1 else None


def recognize_listing(html: str, base_url: str) -> dict | None:
    """Recognize a plain directory-listing HTML page, returning its table/pre column plan or None."""
    if not str(html or "").strip():
        return None
    parser = _ListingHTMLParser(str(base_url or ""))
    try:
        parser.feed(str(html)[:1024 * 1024])
        parser.close()
    except Exception:
        return None
    index_text = _header_norm(parser.title() + " " + parser.headings())
    indexish = any(words in index_text for words in _INDEX_WORDS)
    table = _table_plan(parser.tables, indexish)
    pre = _pre_plan(parser.pre_blocks, indexish)
    if table and pre:
        return table if len(table["rows"]) >= len(pre["rows"]) else pre
    return table or pre


def _strings_from_params(value) -> list[str]:
    out = []
    if isinstance(value, str):
        out.append(value)
    elif isinstance(value, (list, tuple)):
        for item in value:
            out.extend(_strings_from_params(item))
    elif isinstance(value, dict):
        for item in value.values():
            out.extend(_strings_from_params(item))
    return out


def _plausible_broad_target(token: str) -> bool:
    if len(token) < 4 or token.startswith(("?", "=")):
        return False
    return any(ch.isdigit() for ch in token) or "." in token or token.endswith("/")


def extract_targets(task_text: str, params: dict | None, listing_names: list[str]) -> list[str]:
    """Exact filename targets in task order, supplemented by explicit params and exact listing-link matches."""
    found: dict[str, tuple[int, int]] = {}

    def note(token: Any, pos: int, order: int) -> None:
        text = str(token or "").strip().strip(" ,;:)]}.\"'")
        if not text or len(text) > 240 or any(ch.isspace() for ch in text):
            return
        if text not in found:
            found[text] = (pos, order)

    order = 0
    for match in _FILE_TOKEN_RX.finditer(str(task_text or "")):
        note(match.group(1), match.start(), order)
        order += 1
    names = set(listing_names or [])
    for match in _BROAD_TOKEN_RX.finditer(str(task_text or "")):
        token = match.group(0).strip(" ,;:)]}.\"'")
        if token in names and _plausible_broad_target(token):
            note(token, match.start(), order)
            order += 1
    param_strings = _strings_from_params(params or {})
    for value in param_strings:
        for match in _FILE_TOKEN_RX.finditer(value):
            note(match.group(1), len(str(task_text or "")) + 1000 + order, order)
            order += 1
        cleaned = value.strip().strip(" ,;:)]}.\"'")
        if cleaned in names and _plausible_broad_target(cleaned):
            note(cleaned, len(str(task_text or "")) + 1000 + order, order)
            order += 1
    if found:
        return [token for token, _pos_order in sorted(found.items(), key=lambda item: item[1])]

    names_list = list(listing_names or [])
    versions: dict[str, tuple[int, int]] = {}
    order = 0
    for match in _VERSION_RX.finditer(str(task_text or "")):
        versions.setdefault(match.group(1), (match.start(), order))
        order += 1
    for value in param_strings:
        for match in _VERSION_RX.finditer(value):
            versions.setdefault(match.group(1), (len(str(task_text or "")) + 1000 + order, order))
            order += 1
    if not versions:
        return []
    extensions = {match.group(1).casefold() for match in _ARCHIVE_EXT_RX.finditer(str(task_text or ""))}
    extension = next(iter(extensions)) if len(extensions) == 1 else None
    resolved = []
    for version, _pos_order in sorted(versions.items(), key=lambda item: item[1]):
        boundary = re.compile(r"(?<![\d.])" + re.escape(version) + r"(?!\d|\.\d)", re.I)
        candidates = [name for name in names_list if boundary.search(name)]
        if extension:
            candidates = [name for name in candidates if name.casefold().endswith("." + extension)]
        if len(candidates) != 1:
            return []
        resolved.append(candidates[0])
    return resolved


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


def _byte_sizes_confident(plan: dict) -> bool:
    values = [row.get("size") for row in plan.get("rows") or [] if row.get("size") and row.get("size") != "-"]
    return bool(values) and all(_INTEGER_SIZE_RX.fullmatch(str(value).replace(",", "")) for value in values)


def _emit_script(start_url: str, plan: dict, fields: list[str], field_map: dict[str, str], targets: list[str],
                   integer_fields: set[str] | None = None) -> str:
    cfg = {
        "kind": plan["kind"],
        "columns": plan["columns"],
        "header_texts": plan.get("header_texts") or {},
        "field_map": field_map,
        "integer_fields": sorted(integer_fields or set()),
    }
    target_refs = ", ".join(f"params['target_{i}']" for i in range(1, len(targets) + 1))
    js = r"""(cfg) => {
  const clean = (s) => (s || '').replace(/\s+/g, ' ').trim();
  const normHeader = (s) => clean(s).toLowerCase().replace(/[↓↑↕↧↥:]/g, ' ').replace(/[^a-z0-9 ]+/g, ' ').replace(/\s+/g, ' ').trim();
  const text = (el) => clean(el ? (el.innerText || el.textContent || '') : '');
  const rawText = (el) => (el ? (el.innerText || el.textContent || '') : '');
  const isParent = (name) => !name || name === '../' || normHeader(name) === 'parent directory';
  const rows = [];
  if (cfg.kind === 'table') {
    let table = null;
    for (const candidate of document.querySelectorAll('table')) {
      const headRow = [...candidate.querySelectorAll('tr')].find((tr) => {
        const cells = [...tr.children].filter((c) => ['TD', 'TH'].includes(c.tagName));
        return Object.entries(cfg.columns).every(([sem, idx]) => idx < cells.length &&
          normHeader(text(cells[idx])) === cfg.header_texts[sem]);
      });
      if (headRow) { table = candidate; break; }
    }
    if (!table) return [];
    for (const tr of table.querySelectorAll('tr')) {
      const cells = [...tr.children].filter((c) => ['TD', 'TH'].includes(c.tagName));
      const nameIndex = cfg.columns.name;
      if (!cells[nameIndex]) continue;
      const a = cells[nameIndex].querySelector('a[href]');
      if (!a) continue;
      const name = text(a);
      if (isParent(name)) continue;
      const row = {name, line: rawText(tr)};
      for (const [sem, idx] of Object.entries(cfg.columns)) {
        if (sem !== 'name') row[sem] = cells[idx] ? text(cells[idx]) : null;
      }
      rows.push(row);
    }
    return rows;
  }
  const pre = document.querySelector('pre');
  if (!pre) return [];
  const lines = (pre.innerText || pre.textContent || '').split(/\r?\n/);
  const used = new Set();
  for (const a of pre.querySelectorAll('a[href]')) {
    const name = text(a);
    if (isParent(name)) continue;
    let found = null;
    for (let i = 0; i < lines.length; i++) {
      if (used.has(i)) continue;
      const rawLine = lines[i].trim();
      const compact = clean(rawLine);
      const pos = compact.indexOf(name);
      if (pos < 0) continue;
      const rest = compact.slice(pos + name.length).trim();
      const match = rest.match(/^((?:\d{2}-[A-Za-z]{3}-\d{4}|\d{4}-\d{2}-\d{2})\s+\d{2}:\d{2}(?::\d{2})?)\s+(\S+)\s*$/);
      if (match) { found = {lineIndex: i, rawLine, match}; break; }
    }
    if (!found) continue;
    used.add(found.lineIndex);
    rows.push({name, date: found.match[1], size: found.match[2], line: found.rawLine});
  }
  return rows;
}"""
    return f"""def run(page, params):
    goto(page, {start_url!r})
    cfg = {cfg!r}
    targets = [{target_refs}]
    rows = page.evaluate(r\"\"\"{js}\"\"\", cfg)
    by_name = {{}}
    for row in rows or []:
        name = str(row.get('name') or '')
        if name and name not in by_name:
            by_name[name] = row
    out = []
    for target in targets:
        row = by_name.get(target)
        if row is None:
            raise RuntimeError('missing directory row: ' + target)
        item = {{}}
        for field, semantic in cfg['field_map'].items():
            value = row.get(semantic)
            if value is None or not str(value).strip():
                raise RuntimeError('missing directory field ' + field + ' for ' + target)
            text_value = ' '.join(str(value).split())
            if field in cfg['integer_fields']:
                digits = text_value.replace(',', '')
                if not digits.isdigit():
                    raise RuntimeError('non-integer directory size for ' + target)
                item[field] = int(digits)
            else:
                item[field] = text_value
        quote = str(row.get('line') or '').strip()
        if not quote:
            raise RuntimeError('missing row evidence for ' + target)
        record_evidence(page, ('directory row ' + target)[:180], quote)
        out.append(item)
    return out"""


def listing_writer_payload(task: dict, html: str, base_url: str) -> dict | None:
    """A writer-shaped payload for a confident directory-listing extract_records step, or None."""
    try:
        spec = contract.StepSpec.from_task(task)
    except (TypeError, ValueError):
        return None
    if spec.task_kind != "extract_records" or spec.effect_class != "read_only" or spec.session_id:
        return None
    if _UNSUPPORTED_TASK_RX.search(spec.task or ""):
        return None
    schema = spec.output_schema or {}
    fields = _schema_fields(schema)
    if not fields or len(fields) > contract.MAX_RECORD_FIELDS:
        return None
    start_url = str(spec.start_url or task.get("start_url") or "").strip()
    if not start_url:
        return None
    plan = recognize_listing(html, base_url or start_url)
    if not plan:
        return None
    params_in = {}
    if isinstance(task.get("params"), dict):
        params_in.update(task.get("params") or {})
    if isinstance(task.get("forced_params"), dict):
        params_in.update(task.get("forced_params") or {})
    targets = extract_targets(spec.task, params_in, plan.get("names") or [])
    if not targets or len(targets) > 200:
        return None
    if _PAGE_ORDER_RX.search(spec.task or ""):
        order = {name: i for i, name in enumerate(plan.get("names") or [])}
        if any(name not in order for name in targets):
            return None
        targets = sorted(targets, key=lambda name: order[name])
    minimum = _schema_bound(schema, "min_items")
    maximum = _schema_bound(schema, "max_items")
    if minimum is not None and len(targets) < minimum:
        return None
    if maximum is not None and len(targets) > maximum:
        return None
    field_map: dict[str, str] = {}
    for field in fields:
        semantic = _field_semantic(field)
        if semantic is None or semantic not in plan["columns"]:
            return None
        field_map[field] = semantic
    types = contract.schema_field_types(schema)
    integer_fields = {field for field, semantic in field_map.items()
                      if semantic == "size" and types.get(field) == "integer"}
    if integer_fields and (plan["kind"] != "pre" or not _byte_sizes_confident(plan)):
        return None
    params = {f"target_{i}": target for i, target in enumerate(targets, 1)}
    slots = ", ".join("{target_%d}" % i for i in range(1, len(targets) + 1))
    shape = f"extract exact directory rows for {slots}"
    code = _emit_script(start_url, plan, fields, field_map, targets, integer_fields)
    return {"reasoning": "", "shape": shape, "params": params, "code": code}
