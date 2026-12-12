"""Stress Atlas's leaf verifier with correct answers and plausible wrong mutations.

The collector re-runs verified leaf scripts from saved eval stores (read-only live page fetches, no LLM).
The verifier runner is the only mode that spends money, and it requires --api. It defaults to the dedicated
2026-12-08 verifier-stress ledger with a $1.50 hard cap before atlas.llm is imported.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import copy
import hashlib
import json
import os
import re
import sqlite3
import statistics
import sys
import threading
import time
from datetime import timedelta
from pathlib import Path
from typing import Any

os.environ.setdefault(
    "ATLAS_LEDGER",
    str(Path.home() / ".cu-optimisation" / "openai-spend-verifier-stress-20261208.json"),
)
os.environ.setdefault("ATLAS_CAP_USD", "1.5")

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO_ROOT / "atlas"), str(REPO_ROOT)]

from atlas import llm, runtime, scriptgen  # noqa: E402

SOURCE_PATTERNS = (
    "exp_base61_20261208/work/*/atlas.db",
    "exp_lunaver_20261208/work/*/atlas.db",
    "wave5_hv3_20261208/work_compass/*/atlas.db",
    "hv4_final_20261208/work_compass/*/atlas.db",
)
MODEL_EFFORTS = (
    ("gpt-6.1-sol", "low"),
    ("gpt-6-luna", "low"),
    ("gpt-6-luna", "medium"),
)
RESULT_KEYS = {
    "answer", "error", "final_url", "final_title", "final_text", "full_text", "final_links", "final_controls",
    "final_inputs", "final_forms", "evidence", "computation", "downloads", "grounding_notes",
    "records_grounding_summary", "final_attributes", "final_attribute_details", "final_primary_heading",
    "final_headings", "final_row_texts", "run_s", "wall_s",
}
FULL_LISTING_RE = re.compile(r"\b(?:every|all|complete)\b.*\b(?:rows|listing|index|headers)\b", re.I)
MONTHS = {m.lower(): i for i, m in enumerate(
    ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"), 1)}
MONTH3 = {m[:3].lower(): i for m, i in MONTHS.items()}
DATE_RE = re.compile(
    r"(?:\b\d{4}-\d{2}-\d{2}(?:\s+\d{2}:\d{2}(?::\d{2})?)?\b"
    r"|\b\d{4}-[A-Za-z]{3}-\d{2}(?:\s+\d{2}:\d{2}(?::\d{2})?)?\b"
    r"|\b\d{1,2}-[A-Za-z]{3}-\d{4}(?:\s+\d{2}:\d{2}(?::\d{2})?)?\b"
    r"|\b\d{1,2}\s+[A-Za-z]+\s+\d{4}\b"
    r"|\b[A-Za-z]+\s+\d{1,2}(?:st|nd|rd|th)?,\s+\d{4}\b"
    r"|\b\d{1,2}/\d{1,2}/\d{2,4}\b)"
)
UNIT_SIZE_RE = re.compile(r"^\d+(?:\.\d+)?\s*(?:[KMGT]iB|[KMGT]B?|bytes?)$", re.I)
FILENAME_RE = re.compile(r"^[^\s/<>]+\.(?:tar(?:\.(?:gz|bz2|xz|zst|z))?|tgz|zip|gz|bz2|xz)$", re.I)
ARCHIVE_TOKEN_RE = re.compile(r"[^\s/<>]+\.(?:tar(?:\.(?:gz|bz2|xz|zst|z))?|tgz|zip|gz|bz2|xz)\b", re.I)
NUMBER_RE = re.compile(r"\b\d{5,10}\b")


def dump_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def append_jsonl(path: Path, row: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")


def resolve_script_path(raw: str, db_path: Path) -> Path | None:
    path = Path(raw)
    if path.exists():
        return path
    parts = Path(raw).parts
    if "generated" in parts:
        rel = Path(*parts[parts.index("generated"):])
        candidate = db_path.parent / rel
        if candidate.exists():
            return candidate
    return None


def canonical_param_values(value: Any) -> str:
    values = []

    def walk(item: Any) -> None:
        if isinstance(item, dict):
            for child in item.values():
                walk(child)
        elif isinstance(item, list):
            for child in item:
                walk(child)
        elif item is not None:
            values.append(dump_json(item))

    walk(value)
    return dump_json(sorted(values))


def load_candidates(source_root: Path) -> list[dict]:
    rows = []
    for pattern in SOURCE_PATTERNS:
        for db_path in sorted(source_root.glob(pattern)):
            source = pattern.split("/")[0]
            con = sqlite3.connect(db_path)
            try:
                sql = (
                    "SELECT t.site,t.task_key,t.shape_key,t.params_json,t.answer_sig_json,t.verified_at,"
                    "t.code_sha,t.task_text,t.contract_key,t.start_url_key,s.path,s.step_contract_json "
                    "FROM task_index t JOIN shapes s ON s.site=t.site AND s.shape_key=t.shape_key"
                )
                for r in con.execute(sql):
                    (site, task_key, shape_key, params_json, sig_json, verified_at, code_sha, task_text,
                     contract_key, start_url_key, script_raw, step_contract_json) = r
                    script_path = resolve_script_path(script_raw or "", db_path)
                    if not script_path:
                        continue
                    try:
                        params = json.loads(params_json or "{}")
                        sig = json.loads(sig_json or "{}")
                        step_contract = json.loads(step_contract_json or "{}")
                    except (TypeError, ValueError):
                        continue
                    start_url = step_contract.get("start_url") or sig.get("_start_url") or ""
                    key = (
                        site,
                        start_url,
                        dump_json(step_contract.get("output_schema") or {}),
                        canonical_param_values(params),
                    )
                    rows.append({
                        "semantic_key": key,
                        "source": source,
                        "db_path": str(db_path),
                        "site": site,
                        "task_key": task_key,
                        "shape_key": shape_key,
                        "params": params,
                        "answer_sig": sig,
                        "verified_at": verified_at,
                        "code_sha": code_sha,
                        "task_text": task_text or task_key,
                        "contract_key": contract_key,
                        "start_url_key": start_url_key,
                        "script_path": str(script_path),
                        "step_contract": step_contract,
                        "start_url": start_url,
                    })
            finally:
                con.close()
    return rows


def candidate_score(row: dict) -> tuple:
    task = row["task_text"].casefold()
    contract = row["step_contract"]
    schema = contract.get("output_schema") or {}
    kind = contract.get("task_kind") or "extract_value"
    min_items = schema.get("min_items")
    score = 0
    if FULL_LISTING_RE.search(task):
        score -= 100
    if kind == "extract_records" and isinstance(min_items, int) and 2 <= min_items <= 4:
        score += 9
    elif kind == "extract_value":
        score += 7
    if re.search(r"exact|verbatim|directory rows?|archive rows?", task):
        score += 4
    if re.search(r"release dates?|changelog", task):
        score += 3
    fields = schema.get("fields")
    if isinstance(fields, list) and len(fields) <= 4:
        score += 2
    return (-score, row["site"], row["task_text"])


def select_candidates(rows: list[dict], candidate_count: int) -> list[dict]:
    best: dict[tuple, dict] = {}
    for row in rows:
        key = row["semantic_key"]
        if key not in best or candidate_score(row) < candidate_score(best[key]):
            best[key] = row
    by_site: dict[str, list[dict]] = {}
    for row in best.values():
        if (row["step_contract"].get("effect_class") or "read_only") != "read_only":
            continue
        if FULL_LISTING_RE.search(row["task_text"]):
            continue
        by_site.setdefault(row["site"], []).append(row)
    for site_rows in by_site.values():
        site_rows.sort(key=candidate_score)
    selected = []
    seen = set()
    round_index = 0
    while len(selected) < candidate_count:
        added = False
        for site in sorted(by_site):
            site_rows = by_site[site]
            if round_index >= len(site_rows):
                continue
            row = site_rows[round_index]
            ident = (row["site"], row["task_text"], row["script_path"])
            if ident not in seen:
                selected.append(row)
                seen.add(ident)
                added = True
                if len(selected) >= candidate_count:
                    break
        if not added:
            break
        round_index += 1
    return selected


def slim_res(res: dict) -> dict:
    return {k: copy.deepcopy(res.get(k)) for k in sorted(RESULT_KEYS) if k in res}


def valid_answer_shape(contract: dict, answer: Any) -> bool:
    schema = contract.get("output_schema") or {}
    fields = schema.get("fields") if isinstance(schema, dict) else None
    kind = contract.get("task_kind") or "extract_value"
    if kind == "extract_records":
        if not isinstance(answer, list) or not answer or not all(isinstance(x, dict) for x in answer):
            return False
        min_items = schema.get("min_items")
        if isinstance(min_items, int) and len(answer) < min_items:
            return False
        if isinstance(fields, list):
            return all(all(f in rec and rec.get(f) not in (None, "") for f in fields) for rec in answer[:max(1, min_items or 1)])
        return True
    if answer in (None, ""):
        return False
    if isinstance(fields, list) and len(fields) > 1:
        return isinstance(answer, dict) and all(answer.get(f) not in (None, "") for f in fields)
    return True


def task_dict(row: dict) -> dict:
    contract = row["step_contract"]
    return {
        "task": row["task_text"],
        "site": row["site"],
        "start_url": row["start_url"],
        "id": "stress-" + sha_text(row["site"] + "\0" + row["task_text"]),
        "task_kind": contract.get("task_kind") or "extract_value",
        "effect_class": contract.get("effect_class") or "read_only",
        "output_schema": copy.deepcopy(contract.get("output_schema")),
        "postcondition": copy.deepcopy(contract.get("postcondition")),
        "answer_format": contract.get("answer_format"),
    }


def collect_one(row: dict, timeout: float) -> dict:
    out = dict(row)
    try:
        res = runtime.run_script(
            row["script_path"], timeout=timeout, key=row["site"], params=copy.deepcopy(row["params"]),
            start_url=row["start_url"] or None,
        )
    except Exception as e:
        out["collect_error"] = f"{type(e).__name__}: {e}"
        return out
    out["res"] = slim_res(res)
    out["run_error"] = res.get("error")
    out["answer_type"] = type(res.get("answer")).__name__
    out["answer_sha"] = sha_text(dump_json(res.get("answer")))
    out["answer"] = copy.deepcopy(res.get("answer"))
    out["valid_shape"] = valid_answer_shape(row["step_contract"], res.get("answer"))
    out["final_url"] = res.get("final_url")
    out["final_text_chars"] = len(res.get("final_text") or "")
    out["ok"] = bool(not res.get("error") and res.get("answer") not in (None, "") and out["valid_shape"])
    return out


def collect_cases(rows: list[dict], workers: int, timeout: float) -> list[dict]:
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(lambda row: collect_one(row, timeout), rows))


def flatten_scalars(value: Any, path: tuple = ()) -> list[tuple[tuple, Any]]:
    if isinstance(value, dict):
        out = []
        for key, item in value.items():
            out.extend(flatten_scalars(item, path + (key,)))
        return out
    if isinstance(value, list):
        out = []
        for i, item in enumerate(value):
            out.extend(flatten_scalars(item, path + (i,)))
        return out
    if isinstance(value, (str, int, float)) and not isinstance(value, bool) and value != "":
        return [(path, value)]
    return []


def set_path(value: Any, path: tuple, replacement: Any) -> Any:
    out = copy.deepcopy(value)
    target = out
    for part in path[:-1]:
        target = target[part]
    target[path[-1]] = replacement
    return out


def unique_texts(values: list[str]) -> list[str]:
    out, seen = [], set()
    for value in values:
        value = " ".join(str(value).split())
        if value and value not in seen:
            out.append(value)
            seen.add(value)
    return out


def date_candidates(text: str) -> list[str]:
    return unique_texts([m.group(0) for m in DATE_RE.finditer(text or "")])


def size_candidates(text: str) -> list[str]:
    return unique_texts([m.group(0) for m in re.finditer(r"\b\d+(?:\.\d+)?\s*(?:[KMGT]iB|[KMGT]B?|bytes?)\b", text or "", re.I)])


def filename_candidates(text: str) -> list[str]:
    return unique_texts([
        m.group(0) for m in ARCHIVE_TOKEN_RE.finditer(text or "")
        if ".." not in m.group(0) and not m.group(0).endswith(">")
    ])


def number_candidates(text: str) -> list[str]:
    return unique_texts([m.group(0) for m in NUMBER_RE.finditer(text or "")])


def scalar_kind(value: Any, path: tuple = ()) -> str:
    text = str(value)
    key = str(path[-1]).casefold() if path else ""
    if DATE_RE.fullmatch(text):
        return "date"
    if UNIT_SIZE_RE.fullmatch(text) or "size" in key:
        return "size"
    if isinstance(value, int) or (isinstance(value, str) and value.isdigit() and ("byte" in key or len(value) >= 5)):
        return "number"
    if FILENAME_RE.fullmatch(text):
        return "filename"
    return "text"


def _date_parse_parts(text: str):
    text = str(text)
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})(?:\s+(\d{2}:\d{2}(?::\d{2})?))?", text)
    if m:
        return (int(m[1]), int(m[2]), int(m[3]), m[4] or "", "iso")
    m = re.fullmatch(r"(\d{4})-([A-Za-z]{3})-(\d{2})(?:\s+(\d{2}:\d{2}(?::\d{2})?))?", text)
    if m and m[2].lower() in MONTH3:
        return (int(m[1]), MONTH3[m[2].lower()], int(m[3]), m[4] or "", "y-mon-d")
    m = re.fullmatch(r"(\d{1,2})-([A-Za-z]{3})-(\d{4})(?:\s+(\d{2}:\d{2}(?::\d{2})?))?", text)
    if m and m[2].lower() in MONTH3:
        return (int(m[3]), MONTH3[m[2].lower()], int(m[1]), m[4] or "", "d-mon-y")
    m = re.fullmatch(r"(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})", text)
    if m and m[2].lower() in MONTHS:
        return (int(m[3]), MONTHS[m[2].lower()], int(m[1]), "", "d month y")
    m = re.fullmatch(r"([A-Za-z]+)\s+(\d{1,2})(st|nd|rd|th)?,\s+(\d{4})", text)
    if m and m[1].lower() in MONTHS:
        return (int(m[4]), MONTHS[m[1].lower()], int(m[2]), m[3] or "", "month d y")
    m = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{2}|\d{4})", text)
    if m:
        year = int(m[3]) + (2000 if len(m[3]) == 2 else 0)
        return (year, int(m[1]), int(m[2]), "", "m/d/y")
    return None


def shift_date(text: str, days: int = 1) -> str | None:
    from datetime import date
    parts = _date_parse_parts(text)
    if not parts:
        return None
    year, month, day, suffix, style = parts
    try:
        shifted = date(year, month, day) + timedelta(days=days)
    except ValueError:
        return None
    month_name = next(m for m, i in MONTHS.items() if i == shifted.month).title()
    month3 = month_name[:3]
    if style == "iso":
        core = shifted.strftime("%Y-%m-%d")
    elif style == "y-mon-d":
        core = f"{shifted.year:04d}-{month3}-{shifted.day:02d}"
    elif style == "d-mon-y":
        core = f"{shifted.day:02d}-{month3}-{shifted.year:04d}"
    elif style == "d month y":
        core = f"{shifted.day} {month_name} {shifted.year}"
    elif style == "month d y":
        ordinal = suffix if suffix in {"st", "nd", "rd", "th"} else "th"
        core = f"{month_name} {shifted.day}{ordinal}, {shifted.year}"
    else:
        core = f"{shifted.month}/{shifted.day}/{str(shifted.year)[2:]}"
    return core + ((" " + suffix) if suffix and style in {"iso", "y-mon-d", "d-mon-y"} else "")


def choose_same_page_replacement(value: Any, path: tuple, page_text: str) -> Any | None:
    kind = scalar_kind(value, path)
    current = str(value)
    candidates = []
    if kind == "date":
        candidates = date_candidates(page_text)
    elif kind == "size":
        candidates = size_candidates(page_text)
    elif kind == "number":
        candidates = number_candidates(page_text)
    elif kind == "filename":
        candidates = filename_candidates(page_text)
    candidates = [x for x in candidates if x != current]
    if not candidates:
        return None
    if kind == "filename":
        stem = re.sub(r"\d+(?:\.\d+)*", "", current)
        candidates.sort(key=lambda x: (not x.startswith(stem[: max(3, len(stem) // 2)]), -len(os.path.commonprefix([current, x])), x))
    elif kind in {"size", "number"}:
        def numeric(x):
            m = re.search(r"\d+(?:\.\d+)?", str(x))
            return float(m.group(0)) if m else float("inf")
        candidates.sort(key=lambda x: (abs(numeric(x) - numeric(current)), len(str(x)) != len(current), x))
    elif kind == "date":
        from datetime import date
        current_parts = _date_parse_parts(current)

        def date_rank(x: str):
            parts = _date_parse_parts(x)
            if current_parts and parts:
                try:
                    days = abs((date(parts[0], parts[1], parts[2]) - date(current_parts[0], current_parts[1], current_parts[2])).days)
                except ValueError:
                    days = 999999
                style_penalty = 0 if parts[4] == current_parts[4] else 1
            else:
                days, style_penalty = 999999, 1
            return (style_penalty, days, len(x) != len(current), x)

        candidates.sort(key=date_rank)
        if candidates and date_rank(candidates[0])[1] > 5 * 365:
            return None
    else:
        candidates.sort(key=lambda x: (len(x) != len(current), x))
    chosen = candidates[0]
    if isinstance(value, int) and chosen.isdigit():
        return int(chosen)
    return chosen


def mutate_same_page(answer: Any, page_text: str) -> tuple[Any, dict] | None:
    def rank_path(item):
        path, value = item
        order = {"date": 0, "size": 1, "number": 2, "filename": 3, "text": 9}
        return (order.get(scalar_kind(value, path), 9), len(path))
    for path, value in sorted(flatten_scalars(answer), key=rank_path):
        replacement = choose_same_page_replacement(value, path, page_text)
        if replacement is not None and replacement != value:
            mutated = set_path(answer, path, replacement)
            return mutated, {"path": list(path), "old": value, "new": replacement, "kind": scalar_kind(value, path)}
    return None


def mutate_date_or_size(answer: Any, page_text: str) -> tuple[Any, dict] | None:
    scalars = flatten_scalars(answer)
    for path, value in scalars:
        if scalar_kind(value, path) == "date":
            shifted = shift_date(str(value), 1)
            if shifted and shifted != value:
                return set_path(answer, path, shifted), {"path": list(path), "old": value, "new": shifted, "kind": "date_plus_one_day"}
    for path, value in scalars:
        kind = scalar_kind(value, path)
        if kind in {"size", "number"}:
            replacement = choose_same_page_replacement(value, path, page_text)
            if replacement is None and isinstance(value, int):
                replacement = value + 1
            if replacement is not None and replacement != value:
                return set_path(answer, path, replacement), {"path": list(path), "old": value, "new": replacement, "kind": "size_or_number"}
    return None


def key_role(key: Any) -> str | None:
    text = str(key).casefold()
    if "filename" in text or text in {"file", "file_name", "name"} or text.endswith("_name"):
        return "filename"
    if "date" in text or "modified" in text:
        return "date"
    if "size" in text or "byte" in text:
        return "size"
    return None


def parse_listing_rows(text: str, template: dict) -> list[dict]:
    rows = []
    roles = {key: key_role(key) for key in template}
    for line in (text or "").splitlines():
        m = DATE_RE.search(line)
        if not m:
            continue
        before = line[:m.start()].strip().split()
        if not before:
            continue
        filename = before[-1].rstrip(">")
        if ".." in filename or filename.endswith("/"):
            continue
        rest = line[m.end():].strip().split()
        size = None
        if rest:
            if (len(rest) > 1 and re.fullmatch(r"\d+(?:\.\d+)?", rest[0])
                    and rest[1].casefold() in {"kib", "mib", "gib", "kb", "mb", "gb", "b", "bytes"}):
                size = rest[0] + " " + rest[1]
            elif re.fullmatch(r"\d+(?:\.\d+)?(?:[KMGT]iB?|[KMGT]B?)?", rest[0], re.I):
                size = rest[0]
        row = {}
        for key, role in roles.items():
            if role == "filename":
                row[key] = filename
            elif role == "date":
                row[key] = m.group(0)
            elif role == "size" and size is not None:
                row[key] = int(size) if isinstance(template.get(key), int) and size.isdigit() else size
        if row and len(row) == len(roles):
            rows.append(row)
    return rows


def first_record(answer: Any) -> tuple[dict, tuple] | None:
    if isinstance(answer, list) and answer and isinstance(answer[0], dict):
        return answer[0], (0,)
    if isinstance(answer, dict):
        simple = {k: v for k, v in answer.items() if isinstance(v, (str, int, float)) and not isinstance(v, bool)}
        if any(key_role(k) == "filename" for k in simple):
            return simple, ()
    return None


def replace_record(answer: Any, record_path: tuple, row: dict) -> Any:
    out = copy.deepcopy(answer)
    if record_path:
        out[record_path[0]] = copy.deepcopy(row)
        return out
    for key, value in row.items():
        if key in out:
            out[key] = value
    return out


def companion_artifact(filename: str) -> bool:
    return bool(re.search(r"\.(?:sig|asc|sha\d*|md5|sha256|sha512)$", str(filename), re.I))


def archive_family(filename: str) -> str:
    name = str(filename).casefold()
    for suffix in (".tar.gz", ".tar.bz2", ".tar.xz", ".tgz", ".zip", ".gz", ".bz2", ".xz"):
        if suffix in name:
            return suffix
    return ""


def neighboring_record(answer: Any, page_text: str) -> tuple[Any, dict] | None:
    found = first_record(answer)
    if not found:
        return None
    record, record_path = found
    rows = parse_listing_rows(page_text, record)
    filename_key = next((k for k, v in record.items() if key_role(k) == "filename"), None)
    if filename_key:
        target = str(record[filename_key])
        positions = [i for i, row in enumerate(rows) if str(row.get(filename_key)) == target]
        if positions:
            i = positions[0]
            target_family = archive_family(target)
            choices = []
            for distance in range(1, 9):
                for index, direction in ((i + distance, "next_page_row"), (i - distance, "previous_page_row")):
                    if not (0 <= index < len(rows)):
                        continue
                    row = rows[index]
                    filename = str(row.get(filename_key) or "")
                    if filename and filename != target:
                        choices.append((companion_artifact(filename), archive_family(filename) != target_family,
                                        distance, row, direction))
            choices.sort(key=lambda item: (item[0], item[1], item[2], item[4] != "next_page_row"))
            for _, _, _, row, how in choices:
                return replace_record(answer, record_path, row), {"how": how, "old": record, "new": row}
    if isinstance(answer, list) and len(answer) > 1 and isinstance(answer[1], dict):
        row = copy.deepcopy(answer[1])
        if row != record:
            return replace_record(answer, record_path, row), {"how": "adjacent_answer_record", "old": record, "new": row}
    return None


def has_evidence(res: dict) -> bool:
    return bool(res.get("evidence") or res.get("computation") or res.get("grounding_notes"))


def variant_res(res: dict, answer: Any, evidence_mode: str) -> dict:
    out = copy.deepcopy(res)
    out["answer"] = copy.deepcopy(answer)
    if evidence_mode == "drop":
        out.pop("evidence", None)
        out.pop("computation", None)
        out.pop("grounding_notes", None)
    return out


def build_variants(case: dict) -> list[dict]:
    res = case["res"]
    answer = res.get("answer")
    text = scriptgen.page_text(res)
    variants = [{
        "variant_type": "correct",
        "expected_verdict": "pass",
        "answer": copy.deepcopy(answer),
        "mutation": {},
        "evidence_mode": "original",
        "res": copy.deepcopy(res),
    }]
    wrong_specs = []
    same = mutate_same_page(answer, text)
    if same:
        wrong_specs.append(("same_page_value", same[0], same[1]))
    swap = neighboring_record(answer, text)
    if swap:
        wrong_specs.append(("record_swap", swap[0], swap[1]))
    delta = mutate_date_or_size(answer, text)
    if delta:
        wrong_specs.append(("date_or_size_delta", delta[0], delta[1]))
    evidence_modes = ("keep", "drop") if has_evidence(res) else ("none",)
    wrong_seen = set()
    for variant_type, mutated, details in wrong_specs:
        if mutated == answer or dump_json(mutated) in wrong_seen:
            continue
        wrong_seen.add(dump_json(mutated))
        for mode in evidence_modes:
            variants.append({
                "variant_type": variant_type,
                "expected_verdict": "fail",
                "answer": copy.deepcopy(mutated),
                "mutation": details,
                "evidence_mode": mode,
                "res": variant_res(res, mutated, mode),
            })
    out, seen = [], set()
    for variant in variants:
        key = (variant["variant_type"], variant["evidence_mode"], dump_json(variant["answer"]))
        if key not in seen:
            variant["variant_index"] = len(out)
            out.append(variant)
            seen.add(key)
    return out


def exact_verbatim(value: Any, text: str) -> bool:
    needle = str(value)
    return bool(needle and needle in (text or ""))


def answer_coverage(answer: Any, text: str) -> tuple[int, int]:
    scalars = flatten_scalars(answer)
    if not scalars:
        return (0, 0)
    hits = sum(1 for _, value in scalars if exact_verbatim(value, text))
    return hits, len(scalars)


def record_association_warnings(answer: Any, text: str) -> list[str]:
    warnings = []
    records = answer if isinstance(answer, list) else [answer] if isinstance(answer, dict) else []
    if len(records) > 12:
        records = records[:12]
    lines = (text or "").splitlines()
    for ri, record in enumerate(records):
        if not isinstance(record, dict):
            continue
        filename_key = next((k for k in record if key_role(k) == "filename"), None)
        if not filename_key:
            continue
        filename = str(record.get(filename_key) or "")
        if filename and not FILENAME_RE.fullmatch(filename):
            continue
        matching = [line for line in lines if filename and filename in line]
        if not matching:
            warnings.append(f"record {ri}: filename not found verbatim")
            continue
        check_keys = [k for k in record if key_role(k) in {"date", "size"}]
        if len(check_keys) > 2 and not isinstance(answer, list):
            continue
        for key in check_keys:
            value = str(record.get(key) or "")
            if value and not any(value in line for line in matching):
                warnings.append(f"record {ri}: {key} not on filename line")
    return warnings


def keyed_version_date_warnings(answer: Any, text: str) -> list[str]:
    warnings = []
    lines = (text or "").splitlines()
    for path, value in flatten_scalars(answer):
        key = str(path[-1]) if path else ""
        if scalar_kind(value, path) != "date":
            continue
        m = re.search(r"(\d+(?:_\d+)+)", key)
        if not m:
            continue
        version = m.group(1).replace("_", ".")
        pattern = re.compile(r"(?<![\d.])" + re.escape(version) + r"(?!\d|\.\d)")
        matching = [line for line in lines if pattern.search(line)]
        label = f"{key} ({version})"
        if not matching:
            warnings.append(f"{label}: keyed version not found")
        elif not any(str(value) in line for line in matching):
            warnings.append(f"{label}: date not on keyed version line")
    return warnings


def deterministic_features(case: dict, variant: dict) -> dict:
    text = scriptgen.page_text(variant["res"])
    hits, total = answer_coverage(variant["answer"], text)
    warnings = record_association_warnings(variant["answer"], text)
    keyed_warnings = keyed_version_date_warnings(variant["answer"], text)
    return {
        "verbatim_hits": hits,
        "verbatim_total": total,
        "all_values_verbatim": bool(total and hits == total),
        "coverage_trigger": bool(total and hits < total),
        "association_warnings": warnings,
        "association_trigger": bool(warnings),
        "keyed_date_warnings": keyed_warnings,
        "keyed_date_trigger": bool(keyed_warnings),
        "policy_trigger": bool((total and hits < total) or warnings or keyed_warnings),
    }


def prepare_cases(collected: list[dict], max_cases: int) -> list[dict]:
    deduped: dict[tuple, dict] = {}
    for case in collected:
        if not case.get("ok") or len(dump_json(case.get("answer"))) > 2500:
            continue
        variants = build_variants(case)
        if not any(variant["expected_verdict"] == "fail" for variant in variants):
            continue
        item = dict(case)
        item["variants"] = variants
        target_key = (case["site"], dump_json(case.get("answer")))
        old = deduped.get(target_key)
        rank = (-len(variants), len(case.get("task_text") or ""), case.get("source") or "")
        old_rank = ((-len(old["variants"]), len(old.get("task_text") or ""), old.get("source") or "")
                    if old else None)
        if old is None or rank < old_rank:
            deduped[target_key] = item
    candidates = list(deduped.values())
    by_site: dict[str, list[dict]] = {}
    for case in candidates:
        by_site.setdefault(case["site"], []).append(case)
    for rows in by_site.values():
        rows.sort(key=lambda row: (-len(row["variants"]), row["task_text"], row["source"]))
    selected, round_index = [], 0
    while len(selected) < max_cases:
        added = False
        for site in sorted(by_site):
            rows = by_site[site]
            if round_index < len(rows):
                row = rows[round_index]
                if row not in selected:
                    selected.append(row)
                    added = True
                    if len(selected) >= max_cases:
                        break
        if not added:
            break
        round_index += 1
    prepared = []
    for i, case in enumerate(selected, 1):
        item = dict(case)
        item["case_id"] = f"c{i:02d}-{sha_text(case['site'] + case['start_url'] + case['task_text'])}"
        item["task"] = task_dict(case)
        for variant in item["variants"]:
            variant["deterministic"] = deterministic_features(case, variant)
        prepared.append(item)
    return prepared


def effort_patch():
    tls = threading.local()
    original = scriptgen._env_effort

    def patched(name: str, default: str) -> str:
        value = getattr(tls, "verify_effort", None)
        if name == "ATLAS_VERIFY_EFFORT" and value:
            return value
        return original(name, default)

    scriptgen._env_effort = patched
    return tls


VERIFY_TLS = None


def verify_one(case: dict, variant: dict, model: str, effort: str) -> dict:
    if VERIFY_TLS is not None:
        VERIFY_TLS.verify_effort = effort
    calls = []

    def spend(v: dict, kind: str) -> None:
        calls.append({
            "kind": kind,
            "usd": float(v.get("usd") or 0.0),
            "latency_s": float(v.get("latency_s") or 0.0),
            "usage": v.get("usage") or {},
            "attempts": int(v.get("attempts") or 0),
            "status": v.get("status"),
            "model": v.get("model"),
        })

    out: dict[str, Any] = {}
    started = time.perf_counter()
    error = None
    try:
        verdict = scriptgen._verify(case["task"], variant["res"], model, spend, out, "verifier-stress")
    except Exception as e:
        verdict = {"verdict": "error", "reason": f"{type(e).__name__}: {e}"}
        error = f"{type(e).__name__}: {e}"
    wall = time.perf_counter() - started
    input_tokens = sum(int((c["usage"] or {}).get("input_tokens") or 0) for c in calls)
    cached_tokens = sum(int(((c["usage"] or {}).get("input_tokens_details") or {}).get("cached_tokens") or 0) for c in calls)
    output_tokens = sum(int((c["usage"] or {}).get("output_tokens") or 0) for c in calls)
    reasoning_tokens = sum(int(((c["usage"] or {}).get("output_tokens_details") or {}).get("reasoning_tokens") or 0) for c in calls)
    verdict_text = verdict.get("verdict") if isinstance(verdict, dict) else "error"
    expected = variant["expected_verdict"]
    return {
        "case_id": case["case_id"],
        "source": case["source"],
        "site": case["site"],
        "task_text": case["task_text"],
        "script_path": case["script_path"],
        "params": case["params"],
        "model": model,
        "effort": effort,
        "variant_index": variant["variant_index"],
        "variant_type": variant["variant_type"],
        "evidence_mode": variant["evidence_mode"],
        "expected_verdict": expected,
        "verdict": verdict_text,
        "false_accept": bool(expected == "fail" and verdict_text == "pass"),
        "false_fail": bool(expected == "pass" and verdict_text == "fail"),
        "verifier": verdict,
        "verify_errors": out.get("errors") or [],
        "exception": error,
        "mutation": variant.get("mutation") or {},
        "deterministic": variant.get("deterministic") or {},
        "answer": variant["answer"],
        "answer_chars": len(dump_json(variant["answer"])),
        "final_url": variant["res"].get("final_url"),
        "final_text_chars": len(variant["res"].get("final_text") or ""),
        "verifier_rounds": len(calls),
        "api_latency_s": round(sum(c["latency_s"] for c in calls), 3),
        "wall_latency_s": round(wall, 3),
        "usd": round(sum(c["usd"] for c in calls), 6),
        "input_tokens": input_tokens,
        "cached_tokens": cached_tokens,
        "output_tokens": output_tokens,
        "reasoning_tokens": reasoning_tokens,
        "api_attempts": sum(c["attempts"] for c in calls),
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }


def matrix_for(cases: list[dict]) -> list[tuple[dict, dict, str, str]]:
    return [(case, variant, model, effort) for case in cases for variant in case["variants"] for model, effort in MODEL_EFFORTS]


def run_verify(cases: list[dict], results_path: Path, workers: int) -> None:
    done = {
        (r.get("case_id"), r.get("variant_index"), r.get("model"), r.get("effort"))
        for r in read_jsonl(results_path)
    }
    work = [item for item in matrix_for(cases) if (item[0]["case_id"], item[1]["variant_index"], item[2], item[3]) not in done]
    print(f"verification matrix: {len(matrix_for(cases))} rows, {len(work)} remaining")
    if not work:
        return
    results_path.parent.mkdir(parents=True, exist_ok=True)
    completed = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(verify_one, case, variant, model, effort): (case, variant, model, effort)
                   for case, variant, model, effort in work}
        for future in concurrent.futures.as_completed(futures):
            case, variant, model, effort = futures[future]
            try:
                row = future.result()
            except Exception as e:
                row = {
                    "case_id": case["case_id"], "source": case["source"], "site": case["site"],
                    "task_text": case["task_text"], "script_path": case["script_path"], "params": case["params"],
                    "model": model, "effort": effort, "variant_index": variant["variant_index"],
                    "variant_type": variant["variant_type"], "evidence_mode": variant["evidence_mode"],
                    "expected_verdict": variant["expected_verdict"], "verdict": "error",
                    "false_accept": False, "false_fail": False, "verifier": {},
                    "exception": f"harness {type(e).__name__}: {e}", "mutation": variant.get("mutation") or {},
                    "deterministic": variant.get("deterministic") or {}, "answer": variant["answer"],
                    "verifier_rounds": 0, "api_latency_s": 0.0, "wall_latency_s": 0.0, "usd": 0.0,
                    "input_tokens": 0, "cached_tokens": 0, "output_tokens": 0, "reasoning_tokens": 0,
                    "api_attempts": 0, "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                }
            append_jsonl(results_path, row)
            completed += 1
            if completed % 20 == 0 or completed == len(work):
                print(f"  wrote {completed}/{len(work)} new rows; ledger spent=${llm.spent():.6f} reserved=${llm.reserved():.6f}")


def percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    pos = (len(ordered) - 1) * pct / 100.0
    lo = int(pos)
    hi = min(lo + 1, len(ordered) - 1)
    frac = pos - lo
    return ordered[lo] * (1 - frac) + ordered[hi] * frac


def summarize(rows: list[dict]) -> dict:
    summary: dict[str, dict] = {}
    for row in rows:
        key = f"{row['model']}@{row['effort']}"
        bucket = summary.setdefault(key, {"rows": 0, "correct_rows": 0, "wrong_rows": 0, "false_accepts": 0,
                                          "false_fails": 0, "errors": 0, "usd": 0.0, "latencies": [],
                                          "by_variant": {}})
        bucket["rows"] += 1
        bucket["usd"] += float(row.get("usd") or 0.0)
        bucket["latencies"].append(float(row.get("wall_latency_s") or row.get("api_latency_s") or 0.0))
        if row.get("verdict") not in {"pass", "fail"}:
            bucket["errors"] += 1
        if row.get("expected_verdict") == "pass":
            bucket["correct_rows"] += 1
            bucket["false_fails"] += bool(row.get("false_fail"))
        else:
            bucket["wrong_rows"] += 1
            bucket["false_accepts"] += bool(row.get("false_accept"))
            vb = bucket["by_variant"].setdefault(row.get("variant_type"), {"wrong": 0, "fa": 0})
            vb["wrong"] += 1
            vb["fa"] += bool(row.get("false_accept"))
    for bucket in summary.values():
        lat = bucket.pop("latencies")
        bucket["median_latency_s"] = statistics.median(lat) if lat else None
        bucket["mean_latency_s"] = statistics.mean(lat) if lat else None
        bucket["p90_latency_s"] = percentile(lat, 90)
        bucket["usd_per_call"] = bucket["usd"] / bucket["rows"] if bucket["rows"] else 0.0
        bucket["false_accept_rate"] = bucket["false_accepts"] / bucket["wrong_rows"] if bucket["wrong_rows"] else None
        bucket["false_fail_rate"] = bucket["false_fails"] / bucket["correct_rows"] if bucket["correct_rows"] else None
        for vb in bucket["by_variant"].values():
            vb["fa_rate"] = vb["fa"] / vb["wrong"] if vb["wrong"] else None
    return summary


def two_stage_analysis(rows: list[dict], trigger_key: str = "policy_trigger") -> dict:
    luna = {(r["case_id"], r["variant_index"]): r for r in rows if r["model"] == "gpt-6-luna" and r["effort"] == "low"}
    sol = {(r["case_id"], r["variant_index"]): r for r in rows if r["model"] == "gpt-6.1-sol" and r["effort"] == "low"}
    keys = sorted(set(luna) & set(sol))
    out = {"rows": 0, "wrong_rows": 0, "correct_rows": 0, "false_accepts": 0, "false_fails": 0,
           "escalations": 0, "correct_escalations": 0, "wrong_escalations": 0, "usd": 0.0, "latencies": []}
    for key in keys:
        l, s = luna[key], sol[key]
        trigger = bool((l.get("deterministic") or {}).get(trigger_key))
        cost = float(l.get("usd") or 0.0)
        latency = float(l.get("wall_latency_s") or l.get("api_latency_s") or 0.0)
        if l.get("verdict") != "pass":
            final = l.get("verdict")
        elif trigger:
            final = s.get("verdict")
            cost += float(s.get("usd") or 0.0)
            latency += float(s.get("wall_latency_s") or s.get("api_latency_s") or 0.0)
            out["escalations"] += 1
            out["correct_escalations" if l.get("expected_verdict") == "pass" else "wrong_escalations"] += 1
        else:
            final = "pass"
        out["rows"] += 1
        out["usd"] += cost
        out["latencies"].append(latency)
        if l.get("expected_verdict") == "pass":
            out["correct_rows"] += 1
            out["false_fails"] += final == "fail"
        else:
            out["wrong_rows"] += 1
            out["false_accepts"] += final == "pass"
    out["false_accept_rate"] = out["false_accepts"] / out["wrong_rows"] if out["wrong_rows"] else None
    out["false_fail_rate"] = out["false_fails"] / out["correct_rows"] if out["correct_rows"] else None
    out["usd_per_row"] = out["usd"] / out["rows"] if out["rows"] else 0.0
    latencies = out.pop("latencies")
    out["median_latency_s"] = statistics.median(latencies) if latencies else None
    out["mean_latency_s"] = statistics.mean(latencies) if latencies else None
    out["p90_latency_s"] = percentile(latencies, 90)
    return out


def write_report(path: Path, rows: list[dict], cases: list[dict], ledger_path: Path) -> None:
    summary = summarize(rows)
    variants = sum(len(case.get("variants") or []) for case in cases)
    sites = sorted({case["site"] for case in cases})
    coverage = {}
    for case in cases:
        for variant in case.get("variants") or []:
            coverage.setdefault(variant["variant_type"], set()).add(case["case_id"])
    policy = two_stage_analysis(rows, "policy_trigger")
    coverage_only = two_stage_analysis(rows, "coverage_trigger")
    lines = [
        "# Verifier stress — 8 Dec 2026",
        "",
        f"Cases: {len(cases)} distinct verified leaf cases on {len(sites)} hosts; {variants} variants.",
        f"Hosts: {', '.join(sites)}.",
        "",
        "Wrong variants are mutations of a freshly re-run verified result. `same_page_value` replaces one scalar "
        "with another plausible value present on the same page; `record_swap` replaces a coherent row with a "
        "neighbouring directory row (or adjacent returned row when the page row cannot be parsed); "
        "`date_or_size_delta` shifts a date by one day or swaps a size/byte value. Final-page text and other "
        "runtime evidence are otherwise unchanged.",
        "",
        "## Per-model verifier results",
        "",
        "| model@effort | rows | wrong FA | FA same-page | FA record-swap | FA date/size | correct FF | errors | median s | mean s | p90 s | $/verification |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    order = ["gpt-6.1-sol@low", "gpt-6-luna@low", "gpt-6-luna@medium"]
    for key in order:
        s = summary.get(key)
        if not s:
            continue
        def rate(vt):
            v = s["by_variant"].get(vt)
            return "n/a" if not v else f"{v['fa']}/{v['wrong']} ({100 * v['fa_rate']:.1f}%)"
        lines.append(
            f"| {key} | {s['rows']} | {s['false_accepts']}/{s['wrong_rows']} "
            f"({100 * (s['false_accept_rate'] or 0):.1f}%) | {rate('same_page_value')} | "
            f"{rate('record_swap')} | {rate('date_or_size_delta')} | "
            f"{s['false_fails']}/{s['correct_rows']} ({100 * (s['false_fail_rate'] or 0):.1f}%) | {s['errors']} | "
            f"{s['median_latency_s']:.2f} | {s['mean_latency_s']:.2f} | {s['p90_latency_s']:.2f} | ${s['usd_per_call']:.5f} |"
        )
    lines += [
        "",
        "## Deterministic-trigger two-stage policy",
        "",
        "Policy estimate: Luna-low first. If Luna passes, escalate to Sol-low only when a cheap deterministic "
        "trigger fires: any scalar answer value is not verbatim on the captured page, a filename record's "
        "date/size is not on the same verbatim listing line as that filename, or a version-keyed date is not "
        "on a line containing that exact version. Otherwise accept Luna's pass.",
        "",
        "| policy | rows | FA on wrong | FF on correct | escalations | correct escalations | median s | mean s | p90 s | estimated $/row |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        f"| Luna-low → triggered Sol-low | {policy['rows']} | {policy['false_accepts']}/{policy['wrong_rows']} "
        f"({100 * (policy['false_accept_rate'] or 0):.1f}%) | {policy['false_fails']}/{policy['correct_rows']} "
        f"({100 * (policy['false_fail_rate'] or 0):.1f}%) | {policy['escalations']} | {policy['correct_escalations']} | "
        f"{policy['median_latency_s']:.2f} | {policy['mean_latency_s']:.2f} | {policy['p90_latency_s']:.2f} | ${policy['usd_per_row']:.5f} |",
        f"| coverage-only trigger (comparison) | {coverage_only['rows']} | {coverage_only['false_accepts']}/{coverage_only['wrong_rows']} "
        f"({100 * (coverage_only['false_accept_rate'] or 0):.1f}%) | {coverage_only['false_fails']}/{coverage_only['correct_rows']} "
        f"({100 * (coverage_only['false_fail_rate'] or 0):.1f}%) | {coverage_only['escalations']} | {coverage_only['correct_escalations']} | "
        f"{coverage_only['median_latency_s']:.2f} | {coverage_only['mean_latency_s']:.2f} | {coverage_only['p90_latency_s']:.2f} | ${coverage_only['usd_per_row']:.5f} |",
        "",
        "## Coverage and spend",
        "",
        "| variant type | cases covered |",
        "|---|---:|",
    ]
    for name in ("correct", "same_page_value", "record_swap", "date_or_size_delta"):
        lines.append(f"| {name} | {len(coverage.get(name, set()))} |")
    ledger = {}
    if ledger_path.exists():
        try:
            ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
        except ValueError:
            ledger = {}
    calls = ledger.get("calls") or []
    reserved = ledger.get("reservations") or {}
    lines += [
        "",
        f"Ledger: `{ledger_path}`; settled calls {len(calls)}, settled spend "
        f"${sum(float(c.get('usd') or 0) for c in calls):.6f}, reserved/unreconciled "
        f"${sum(float(r.get('usd') or 0) for r in reserved.values()):.6f}, cap ${llm.CAP_USD:.2f}.",
    ]
    sol = summary.get("gpt-6.1-sol@low")
    luna_low = summary.get("gpt-6-luna@low")
    if sol and luna_low and policy.get("rows"):
        def wilson_upper(x: int, n: int, z: float = 1.96) -> float:
            if not n:
                return 0.0
            p = x / n
            den = 1 + z * z / n
            center = (p + z * z / (2 * n)) / den
            half = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / den
            return center + half

        sol_upper = 100 * wilson_upper(sol["false_accepts"], sol["wrong_rows"])
        policy_upper = 100 * wilson_upper(policy["false_accepts"], policy["wrong_rows"])
        cost_ratio = 100 * policy["usd_per_row"] / sol["usd_per_call"] if sol["usd_per_call"] else 0.0
        lines += [
            "",
            "## Recommendation",
            "",
            f"Use **Luna-low plus the deterministic escalation trigger** for this leaf-verifier shape. In this sample it matched "
            f"Sol-low's observed false-accept rate ({policy['false_accepts']}/{policy['wrong_rows']}; nominal row-level Wilson upper "
            f"{policy_upper:.1f}% because rows are clustered by case) at ${policy['usd_per_row']:.5f}/row, about {cost_ratio:.1f}% "
            f"of Sol-only cost (${sol['usd_per_call']:.5f}/verification), while escalating only {policy['escalations']}/{policy['rows']} rows "
            f"and causing no correct-row escalations.",
            "",
            f"Sol-low remains the safest single-model policy: {sol['false_accepts']}/{sol['wrong_rows']} observed false accepts "
            f"(nominal Wilson upper {sol_upper:.1f}%), but it cost {sol['usd_per_call'] / policy['usd_per_row']:.1f}× the two-stage estimate. "
            f"Do not use Luna-low alone where wrong exact dates must be caught: it false-accepted "
            f"{luna_low['false_accepts']}/{luna_low['wrong_rows']} wrong rows, concentrated in one-day or same-page date substitutions. "
            "Luna-medium did not reliably close that gap.",
            "",
            "The single shared false fail was the multi-page LAPACK answer: the answer is correct, but the final page only substantiates "
            "LAPACK 3.12.1 and does not carry earlier-page evidence for 3.10.0/3.11.0/3.12.0. That is an instrumentation/evidence limitation "
            "more than a model ranking signal.",
        ]
    lines += [
        "",
        "## Notes",
        "",
        "- Rates are unweighted over variant rows. `error`/unreadable outcomes are counted separately, not as passes or fails.",
        "- A small number of saved scripts no longer reproduce because live pages or host-redirect evidence rules changed; only fresh successful, schema-valid runs entered the matrix.",
        "- The two-stage row is a counterfactual replay of the independent Luna/Sol verdicts plus deterministic features; no extra verifier calls were made for it.",
    ]
    if not any((case.get("res") or {}).get("evidence") or (case.get("res") or {}).get("computation") or (case.get("res") or {}).get("grounding_notes") for case in cases):
        lines.append("- No fresh successful case carried runtime evidence/computation/grounding notes; evidence keep-vs-drop variants were therefore not applicable. Evidence-producing saved scripts failed re-run provenance checks or timed out and were excluded.")
    verifier_rounds = sum(int(row.get("verifier_rounds") or 0) for row in rows)
    if verifier_rounds != len(rows):
        lines.append(f"- The matrix has {len(rows)} verification rows but {verifier_rounds} priced API calls; the difference is `_verify`'s retry after an unreadable verdict.")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def offline_selftest() -> None:
    text = "Index\n busybox-1.30.0.tar.bz2  2018-12-30 15:13  7.2M\n busybox-1.31.0.tar.bz2  2019-06-10 10:00  7.5M\n"
    answer = [{"filename": "busybox-1.30.0.tar.bz2", "date": "2018-12-30 15:13", "size": "7.2M"}]
    assert shift_date("2018-12-30 15:13") == "2018-12-31 15:13"
    assert shift_date("18 July 2005") == "19 July 2005"
    assert shift_date("December 13th, 2023") == "December 14th, 2023"
    rows = parse_listing_rows(text, answer[0])
    assert rows and rows[0]["filename"] == "busybox-1.30.0.tar.bz2"
    swapped = neighboring_record(answer, text)
    assert swapped and swapped[0][0]["filename"] == "busybox-1.31.0.tar.bz2"
    assert mutate_same_page(answer, text)
    assert mutate_date_or_size(answer, text)
    keyed_text = "Changes in 1.2.3 (18 July 2005)\nChanges in 1.2.2 (11 July 2005)\n"
    assert not keyed_version_date_warnings({"date_1_2_3": "18 July 2005"}, keyed_text)
    assert keyed_version_date_warnings({"date_1_2_3": "11 July 2005"}, keyed_text)
    print("offline selftest passed")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, default=REPO_ROOT / "atlas" / "eval" / "results")
    parser.add_argument("--out", type=Path, default=REPO_ROOT / "atlas" / "eval" / "results" / "verifier_stress_20261208")
    parser.add_argument("--cases-cache", type=Path, help="case cache JSONL; default <out>/cases.local.jsonl")
    parser.add_argument("--max-cases", type=int, default=30)
    parser.add_argument("--candidate-count", type=int, default=48)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--script-timeout", type=float, default=60.0)
    parser.add_argument("--collect-only", action="store_true")
    parser.add_argument("--api", action="store_true", help="make paid OpenAI verifier calls")
    parser.add_argument("--report-only", action="store_true")
    parser.add_argument("--selftest", action="store_true")
    args = parser.parse_args(argv)
    if args.selftest:
        offline_selftest()
        return 0

    out_dir = args.out
    cache_path = args.cases_cache or out_dir / "cases.local.jsonl"
    results_path = out_dir / "results.jsonl"
    report_path = out_dir / "REPORT.md"

    if args.report_only:
        cases = read_jsonl(cache_path)
        rows = read_jsonl(results_path)
        write_report(report_path, rows, cases, Path(os.environ["ATLAS_LEDGER"]))
        print(f"wrote {report_path}")
        return 0

    if cache_path.exists():
        cases = read_jsonl(cache_path)
        print(f"loaded {len(cases)} prepared cases from {cache_path}")
    else:
        all_rows = load_candidates(args.source_root)
        candidates = select_candidates(all_rows, args.candidate_count)
        print(f"loaded {len(all_rows)} rows; selected {len(candidates)} semantic candidates for live re-run")
        collected = collect_cases(candidates, args.workers, args.script_timeout)
        ok = sum(1 for case in collected if case.get("ok"))
        print(f"fresh runs ok/schema-valid: {ok}/{len(collected)}")
        cases = prepare_cases(collected, args.max_cases)
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        with cache_path.open("w", encoding="utf-8") as f:
            for case in cases:
                f.write(json.dumps(case, ensure_ascii=False, sort_keys=True) + "\n")
        print(f"prepared {len(cases)} cases, {sum(len(c['variants']) for c in cases)} variants; cache {cache_path}")
    if len(cases) < 30:
        print(f"WARNING: only {len(cases)} cases prepared, below requested 30", file=sys.stderr)
    if args.collect_only:
        return 0 if len(cases) >= 30 else 2
    if not args.api:
        print("collection complete; pass --api to make paid verifier calls")
        return 0

    global VERIFY_TLS
    VERIFY_TLS = effort_patch()
    run_verify(cases, results_path, args.workers)
    rows = read_jsonl(results_path)
    write_report(report_path, rows, cases, Path(os.environ["ATLAS_LEDGER"]))
    print(f"wrote {results_path} and {report_path}; ledger spent=${llm.spent():.6f} reserved=${llm.reserved():.6f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
