"""Safe deterministic expression evaluation for compass compute actions.

This is intentionally a small calculator over JSON-like values, not a Python interpreter.  It supports
arithmetic, comparisons, boolean logic, list/dict literals, indexing/key access, and a fixed set of aggregate
or conversion functions.  Names resolve only from the explicit input mapping supplied by the planner.
"""
from __future__ import annotations

import ast
import math
import operator
import re
import warnings
from dataclasses import dataclass
from datetime import date, datetime
from email.utils import parsedate_to_datetime
from typing import Any

from .compact_syntax import CompactSyntaxError, expand_compact_expression


class ComputeError(ValueError):
    """An expression is outside the safe compute subset or cannot be evaluated."""


_MAX_ITEMS = 5000
MAX_TOTAL_CELLS = 30_000
_MAX_TEXT = 25_000
_MAX_WHERE_REGEX_FIELD_CHARS = 2048
_MAX_WHERE_REGEX_TOTAL_CHARS = 250_000
_MAX_INT_BITS = 4096
_MAX_ABS_EXPONENT = 12
_MAX_DEPTH = 32
_LAZY_FUNCTION_NAMES = frozenset({"map", "filter", "sum_by", "count_by", "dict_by"})

_BINOPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
    ast.LShift: operator.lshift,
}
_UNARYOPS = {ast.UAdd: operator.pos, ast.USub: operator.neg, ast.Not: operator.not_}
_CMPOPS = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
    ast.In: lambda a, b: a in b,
    ast.NotIn: lambda a, b: a not in b,
}


def _plain_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _check_size(value: Any) -> Any:
    if _plain_int(value) and value.bit_length() > _MAX_INT_BITS:
        raise ComputeError("computed integer exceeds safety bit-length limit")
    if isinstance(value, float) and not math.isfinite(value):
        raise ComputeError("computed float is not finite")
    if isinstance(value, str) and len(value) > _MAX_TEXT:
        raise ComputeError("computed string exceeds safety size limit")
    if isinstance(value, (list, tuple, dict)) and len(value) > _MAX_ITEMS:
        raise ComputeError("computed collection exceeds safety size limit")
    return value


def _validate_input_value(value: Any, path: str = "input", depth: int = 0) -> None:
    """Validate planner-supplied data before any operator or conversion can act on it."""
    if depth > _MAX_DEPTH:
        raise ComputeError(f"{path} exceeds safety nesting limit")
    if value is None or isinstance(value, bool):
        return
    if _plain_int(value):
        if value.bit_length() > _MAX_INT_BITS:
            raise ComputeError(f"{path} integer exceeds safety bit-length limit")
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ComputeError(f"{path} float is not finite")
        return
    if isinstance(value, str):
        if len(value) > _MAX_TEXT:
            raise ComputeError(f"{path} string exceeds safety size limit")
        return
    if isinstance(value, (list, tuple)):
        if len(value) > _MAX_ITEMS:
            raise ComputeError(f"{path} collection exceeds safety size limit")
        for index, item in enumerate(value):
            _validate_input_value(item, f"{path}[{index}]", depth + 1)
        return
    if isinstance(value, dict):
        if len(value) > _MAX_ITEMS:
            raise ComputeError(f"{path} collection exceeds safety size limit")
        for key, item in value.items():
            if not isinstance(key, str):
                raise ComputeError(f"{path} has a non-string key")
            _validate_input_value(item, f"{path}.{key}", depth + 1)
        return
    raise ComputeError(f"{path} type {type(value).__name__} is not allowed")


def _bounded_sequence(values: Any, caller: str) -> list | tuple:
    if not isinstance(values, (list, tuple)):
        raise ComputeError(f"{caller} expects a list")
    if len(values) > _MAX_ITEMS:
        raise ComputeError(f"{caller} input exceeds safety size limit")
    return values


class _PathMissing(ComputeError):
    """A syntactically valid object/list path does not exist."""


def _path_parts(value: Any, path: str) -> list[str]:
    """Canonical parts for one safe path, raising only for invalid/nonexistent traversal."""
    parts = []
    cur = value
    for part in str(path).split("."):
        if part == "" or part.startswith("_"):
            raise ComputeError(f"invalid key path {path!r}")
        if isinstance(cur, dict):
            if part not in cur:
                raise _PathMissing(f"missing key {part!r} in {path!r}")
            parts.append(part)
            cur = cur[part]
        elif isinstance(cur, (list, tuple)):
            try:
                idx = int(part)
            except ValueError as e:
                raise ComputeError(f"list key {part!r} in {path!r} is not an index") from e
            canonical = idx + len(cur) if idx < 0 else idx
            if canonical < 0 or canonical >= len(cur):
                raise _PathMissing(f"index {idx} out of range in {path!r}")
            parts.append(str(canonical))
            cur = cur[idx]
        else:
            raise ComputeError(f"cannot access key {part!r} on {type(cur).__name__}")
    return parts


def _path_value(value: Any, path: str) -> Any:
    cur = value
    for part in _path_parts(value, path):
        if isinstance(cur, dict):
            cur = cur[part]
        else:
            cur = cur[int(part)]
    return cur


def _path_value_or_default(value: Any, path: str, default: Any = None) -> tuple[Any, bool]:
    """Return ``(value, True)`` for an existing path, or ``(default, False)`` when it is absent."""
    try:
        return _path_value(value, path), True
    except _PathMissing:
        return default, False


_ORDER_CONTAINERS = (list, tuple, dict, set, frozenset)


def _key_function(path: Any):
    if path is None:
        return None
    if not isinstance(path, str):
        raise ComputeError("key must be a field path string")

    def key(item):
        value = _path_value(item, path)
        if isinstance(value, _ORDER_CONTAINERS):
            # max(rows, key='events') would compare the event lists lexicographically, never by size.
            raise ComputeError(f"key {path!r} selects a {type(value).__name__}, which has no meaningful order; "
                               "rank by a scalar field or by a count such as len(row['field']) instead")
        return value

    return key


def _ordered_values(values, name):
    values = _bounded_sequence(values, name)
    if any(isinstance(value, _ORDER_CONTAINERS) and not isinstance(value, dict) for value in values):
        raise ComputeError(f"{name} over lists compares them lexicographically; rank by len(...) or a scalar key")
    return values


def _refuse_numeric_text_order(seq, key, name):
    """Ordering number-like strings compares text: max('8400', '14511') is '8400' (dev v6 S4 false accept)."""
    keyf = _key_function(key)
    ranked = [keyf(item) if keyf else item for item in seq]
    texts = [value for value in ranked if isinstance(value, str)]
    if len(texts) < 2 or len(texts) != len(ranked):
        return
    if all(_NUMERIC_TEXT_RE.fullmatch(text) for text in texts) and len({len(text.strip()) for text in texts}) > 1:
        field = f" key {key!r}" if key is not None else ""
        raise ComputeError(f"{name}{field} would compare number-like text alphabetically ('8400' > '14511'); "
                           "convert with num(...) first, e.g. max(map(rows, 'x', num(x['field'])))")


def _sorted(values, key=None, reverse=False):
    seq = _bounded_sequence(values, "sorted") if key is not None else _ordered_values(values, "sorted")
    _refuse_numeric_text_order(seq, key, "sorted")
    return sorted(seq, key=_key_function(key), reverse=bool(reverse))


def _minmax_sequence(args: tuple[Any, ...], key: Any, name: str) -> tuple[Any, Any]:
    """Python-compatible single-iterable or variadic-scalar min/max inputs.

    A two-argument ``max(rows, 'field')`` call is kept as the historical positional-key
    spelling only when the first argument really is a sequence and the second is text.
    Otherwise multiple positional arguments are the candidates, as in Python.
    """
    if len(args) == 1:
        return args[0], key
    if len(args) == 2 and key is None and isinstance(args[0], (list, tuple)) and isinstance(args[1], str):
        return args[0], args[1]
    if len(args) >= 2:
        return list(args), key
    raise ComputeError(f"{name} expects a list or at least two scalar arguments")


def _min(*args, key=None):
    values, effective_key = _minmax_sequence(args, key, "min")
    seq = _bounded_sequence(values, "min") if effective_key is not None else _ordered_values(values, "min")
    _refuse_numeric_text_order(seq, effective_key, "min")
    return min(seq, key=_key_function(effective_key))


def _max(*args, key=None):
    values, effective_key = _minmax_sequence(args, key, "max")
    seq = _bounded_sequence(values, "max") if effective_key is not None else _ordered_values(values, "max")
    _refuse_numeric_text_order(seq, effective_key, "max")
    return max(seq, key=_key_function(effective_key))


def _sum(values, start=0, key=None):
    values = _bounded_sequence(values, "sum")
    if key is not None:
        if not isinstance(key, str):
            raise ComputeError("key must be a field path string")
        values = [_path_value(item, key) for item in values]
    # Restrict sum() to numbers: list/tuple/str start values would concatenate collections whose
    # size is only checked after allocation, so they are rejected before any addition happens.
    for label, item in (("start", start), *((f"element {i}", v) for i, v in enumerate(values))):
        if not (_plain_int(item) or isinstance(item, float)):
            raise ComputeError(f"sum() accepts only numeric operands; {label} is {type(item).__name__}")
    if _plain_int(start) and all(_plain_int(item) for item in values):
        addends = [start, *values]
        max_bits = max(item.bit_length() for item in addends)
        nonzero = sum(1 for item in addends if item != 0)
        # At most one carry bit per doubling of the addend count; this upper bound is checked before sum().
        predicted = max_bits if nonzero <= 1 else max_bits + (nonzero - 1).bit_length()
        if predicted > _MAX_INT_BITS:
            raise ComputeError("sum result exceeds safety bit-length limit")
    return _check_size(sum(values, start))


def pluck(values, path):
    """Extract one field path from every record in a list."""
    values = _bounded_sequence(values, "pluck")
    return _check_size([_path_value(item, path) for item in values])


_WHERE_OPS = {
    "==": operator.eq,
    "!=": operator.ne,
    "<": operator.lt,
    "<=": operator.le,
    ">": operator.gt,
    ">=": operator.ge,
    "in": lambda a, b: a in b,
    "not in": lambda a, b: a not in b,
    "not_in": lambda a, b: a not in b,
    "startswith": lambda a, b: str(a).startswith(str(b)),
    "endswith": lambda a, b: str(a).endswith(str(b)),
    "contains": lambda a, b: str(b) in str(a),
}


def _compiled_where_regex(pattern: Any):
    pattern, compile_flags = _validate_where_regex_pattern(pattern)
    try:
        return re.compile(pattern, compile_flags)
    except (re.error, ValueError) as e:
        raise ComputeError(f"invalid where regex pattern: {e}") from e


def where(values, path, op, compare_to):
    """Filter records by one field comparison, without lambda/comprehension syntax."""
    values = _bounded_sequence(values, "where")
    if op == "regex":
        regex = _compiled_where_regex(compare_to)
        out = []
        scanned_chars = 0
        for item in values:
            field_value = _path_value(item, path)
            if not isinstance(field_value, str):
                continue
            if len(field_value) > _MAX_WHERE_REGEX_FIELD_CHARS:
                raise ComputeError("where regex field exceeds safety size limit")
            scanned_chars += len(field_value)
            if scanned_chars > _MAX_WHERE_REGEX_TOTAL_CHARS:
                raise ComputeError("where regex workload exceeds safety size limit")
            if regex.search(field_value) is not None:
                out.append(item)
        return _check_size(out)
    fn = _WHERE_OPS.get(op)
    if fn is None:
        raise ComputeError(f"where operator {op!r} is not allowed")
    out = []
    for item in values:
        try:
            if fn(_path_value(item, path), compare_to):
                out.append(item)
        except (TypeError, ValueError) as e:
            raise ComputeError(f"where comparison failed: {e}") from e
    return _check_size(out)


def first(values, default=None):
    values = _bounded_sequence(values, "first")
    return values[0] if values else default


def join(values, sep=""):
    """Join a bounded list of strings after predicting the output length.

    Accepts both join(items, sep) and Python's join(sep, items) argument order.
    """
    if isinstance(values, str) and isinstance(sep, (list, tuple)):
        values, sep = sep, values
    values = _bounded_sequence(values, "join")
    if not isinstance(sep, str):
        raise ComputeError("join separator must be a string")
    if len(sep) > _MAX_TEXT:
        raise ComputeError("join separator exceeds safety size limit")
    if not all(isinstance(item, str) for item in values):
        raise ComputeError("join expects a list of strings")
    predicted = sum(len(item) for item in values) + (len(sep) * max(0, len(values) - 1))
    if predicted > _MAX_TEXT:
        raise ComputeError("joined string exceeds safety size limit")
    return sep.join(values)


def replace(x: Any, old: Any, new: Any, count: Any = -1) -> str:
    """Replace bounded substrings after predicting the output length."""
    text = _text_value(x, "replace")
    if not isinstance(old, str) or not isinstance(new, str):
        raise ComputeError("replace old and new values must be strings")
    if len(old) > _MAX_TEXT or len(new) > _MAX_TEXT:
        raise ComputeError("replace input exceeds safety size limit")
    if not _plain_int(count):
        raise ComputeError("replace count must be an integer")
    if count == 0:
        return text
    available = len(text) + 1 if not old else text.count(old)
    replacements = available if count < 0 else min(count, available)
    predicted = len(text) + replacements * (len(new) - len(old))
    if predicted > _MAX_TEXT:
        raise ComputeError("replaced string exceeds safety size limit")
    return _check_size(text.replace(old, new, count))


def _replacement_inserts_text(text: Any, old: Any, new: Any, count: Any) -> bool:
    """Whether replacement can insert non-empty replacement text into the receiver."""
    if not isinstance(text, str) or not isinstance(old, str) or not isinstance(new, str):
        return True  # invalid values cannot be proven benign; analysis fails closed
    if not _plain_int(count):
        return True
    return count != 0 and new != "" and old in text


def _whitespace_normalizing_replacement(old: Any, new: Any) -> bool:
    return (
        isinstance(old, str)
        and isinstance(new, str)
        and old != ""
        and old.strip() == ""
        and new in {"", " "}
    )


_ORDINAL_SUFFIXES = {"st", "nd", "rd", "th"}
_DATE_SEPARATORS = {"/", "-", "."}
_NUMERIC_DATE_RE = re.compile(r"\d{1,4}([/.-])\d{1,2}\1\d{1,4}")


def _date_separator_swap(text: Any, old: Any, new: Any) -> bool:
    """Whether a replace only swaps the separators of one purely numeric date (2023/09/19 -> 2023-09-19)."""
    return (isinstance(text, str) and isinstance(old, str) and isinstance(new, str)
            and old in _DATE_SEPARATORS and new in _DATE_SEPARATORS
            and _NUMERIC_DATE_RE.fullmatch(text.strip()) is not None)


def _ordinal_suffix_normalizing_replacement(text: Any, old: Any, new: Any, count: Any) -> bool:
    """Whether replacement only deletes digit-adjacent English ordinal suffixes.

    ``old`` and ``new`` must be the same string except for exactly one removed
    ``st``/``nd``/``rd``/``th``.  Every replaced occurrence must place that
    suffix immediately after a digit, either inside ``old`` or in the receiver.
    The output then consists solely of characters already present in grounded
    input; no planner-written replacement text is introduced.
    """
    if not (isinstance(text, str) and isinstance(old, str) and isinstance(new, str)):
        return False
    if not _plain_int(count) or not old or old == new:
        return False
    removals: list[int] = []
    for index in range(0, len(old) - 1):
        if old[index:index + 2].casefold() in _ORDINAL_SUFFIXES and old[:index] + old[index + 2:] == new:
            removals.append(index)
    if not removals:
        return False

    occurrences: list[int] = []
    start = 0
    while True:
        index = text.find(old, start)
        if index < 0:
            break
        occurrences.append(index)
        if count > 0 and len(occurrences) >= count:
            break
        start = index + len(old)
    if not occurrences:
        return False

    for occurrence in occurrences:
        digit_adjacent = False
        for removal in removals:
            suffix_start = occurrence + removal
            if removal > 0:
                digit_adjacent = old[removal - 1].isdigit()
            else:
                digit_adjacent = suffix_start > 0 and text[suffix_start - 1].isdigit()
            if digit_adjacent:
                break
        if not digit_adjacent:
            return False
    return True


def _text_value(value: Any, caller: str) -> str:
    if not isinstance(value, str):
        raise ComputeError(f"{caller} expects a string")
    if len(value) > _MAX_TEXT:
        raise ComputeError(f"{caller} input exceeds safety size limit")
    return value


def _inline_dispatch_entry_nodes(table_node: ast.Dict) -> dict[Any, ast.AST] | None:
    if len(table_node.keys) > _MAX_ITEMS:
        return None
    entries: dict[Any, ast.AST] = {}
    for key_node, value_node in zip(table_node.keys, table_node.values):
        if key_node is None or not isinstance(key_node, ast.Constant):
            return None
        key = key_node.value
        if not isinstance(key, (str, bool)):
            return None
        entries[key] = value_node
    return entries


def _dict_dispatch_parts(node: ast.AST) -> tuple[ast.Dict, ast.AST, ast.AST | None, bool] | None:
    if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Dict):
        return node.value, node.slice, None, False
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    if isinstance(func, ast.Name) and func.id == "get":
        if node.keywords or len(node.args) not in (2, 3) or not isinstance(node.args[0], ast.Dict):
            return None
        default_node = node.args[2] if len(node.args) == 3 else None
        return node.args[0], node.args[1], default_node, True
    if not (isinstance(func, ast.Attribute) and func.attr == "get" and isinstance(func.value, ast.Dict)):
        return None
    if node.keywords or len(node.args) not in (1, 2):
        return None
    default_node = node.args[1] if len(node.args) == 2 else None
    return func.value, node.args[0], default_node, True


def get(obj: Any, path: Any, default: Any = None) -> Any:
    """Read a bounded field path, returning ``default`` for a missing key, index, or None object."""
    if _plain_int(path):
        path = str(path)
    if not isinstance(path, str):
        raise ComputeError("get path must be a field path string or integer index")
    if obj is None:
        return _check_size(default)
    value, _found = _path_value_or_default(obj, path, default)
    return _check_size(value)


def lower(x: Any) -> str:
    return _check_size(_text_value(x, "lower").lower())


def upper(x: Any) -> str:
    return _check_size(_text_value(x, "upper").upper())


def _strip_chars(chars: Any, caller: str) -> str | None:
    if chars is None:
        return None
    if not isinstance(chars, str):
        raise ComputeError(f"{caller} chars must be a string or None")
    if len(chars) > _MAX_TEXT:
        raise ComputeError(f"{caller} chars exceed safety size limit")
    return chars


def strip(x: Any, chars: Any = None) -> str:
    return _check_size(_text_value(x, "strip").strip(_strip_chars(chars, "strip")))


def lstrip(x: Any, chars: Any = None) -> str:
    return _check_size(_text_value(x, "lstrip").lstrip(_strip_chars(chars, "lstrip")))


def rstrip(x: Any, chars: Any = None) -> str:
    return _check_size(_text_value(x, "rstrip").rstrip(_strip_chars(chars, "rstrip")))


def _prefix_value(prefix: Any, caller: str) -> str:
    if not isinstance(prefix, str):
        raise ComputeError(f"{caller} prefix must be a string")
    if len(prefix) > _MAX_TEXT:
        raise ComputeError(f"{caller} prefix exceeds safety size limit")
    return prefix


def removeprefix(x: Any, prefix: Any) -> str:
    return _check_size(_text_value(x, "removeprefix").removeprefix(_prefix_value(prefix, "removeprefix")))


def removesuffix(x: Any, suffix: Any) -> str:
    return _check_size(_text_value(x, "removesuffix").removesuffix(_prefix_value(suffix, "removesuffix")))


def startswith(x: Any, prefix: Any) -> bool:
    return _text_value(x, "startswith").startswith(_prefix_value(prefix, "startswith"))


def endswith(x: Any, suffix: Any) -> bool:
    return _text_value(x, "endswith").endswith(_prefix_value(suffix, "endswith"))


def _whitespace_word_count(text: str) -> int:
    count = 0
    in_space = True
    for char in text:
        if char.isspace():
            in_space = True
        elif in_space:
            count += 1
            in_space = False
    return count


def split(x: Any, sep: Any = None, maxsplit: Any = -1) -> list[str]:
    text = _text_value(x, "split")
    if isinstance(maxsplit, bool) or not isinstance(maxsplit, int) or maxsplit < -1:
        raise ComputeError("split maxsplit must be an integer >= -1")
    if sep is None:
        predicted = _whitespace_word_count(text)
    else:
        if not isinstance(sep, str) or not sep:
            raise ComputeError("split separator must be a non-empty string")
        if len(sep) > _MAX_TEXT:
            raise ComputeError("split separator exceeds safety size limit")
        predicted = text.count(sep) + 1
    if predicted > _MAX_ITEMS:
        raise ComputeError("split output exceeds safety size limit")
    return _check_size(text.split(sep, maxsplit))


_MAX_WHERE_REGEX_PATTERN = 120
_MAX_RE_EXTRACT_PATTERN = 160
_MAX_REGEX_REPEAT = 256
_MAX_WHERE_REGEX_VARIABLE_REPEATS = 2
_MAX_RE_EXTRACT_VARIABLE_REPEATS = 4
_MAX_REGEX_SURFACE_PATHS = 64
_REGEX_REPEAT_OPS = {"MAX_REPEAT", "MIN_REPEAT", "POSSESSIVE_REPEAT"}
_REGEX_ALLOWED_OPS = {
    "LITERAL", "NOT_LITERAL", "ANY", "ANY_ALL", "IN", "CATEGORY", "AT",
    "SUBPATTERN", "BRANCH", "MAX_REPEAT", "MIN_REPEAT", "POSSESSIVE_REPEAT",
    "GROUPREF", "GROUPREF_EXISTS", "ASSERT", "ASSERT_NOT",
}


def _parse_re_extract_pattern(pattern: str):
    try:
        from re import _parser as regex_parser
    except ImportError:  # pragma: no cover - compatibility with older supported interpreters
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            import sre_parse as regex_parser
    try:
        return regex_parser, regex_parser.parse(pattern)
    except re.error as e:
        raise ComputeError(f"invalid re_extract pattern: {e}") from e


def _regex_ops_nullable(ops) -> bool:
    for op, arg in ops:
        name = str(op)
        if name == "AT":
            continue
        if name in _REGEX_REPEAT_OPS:
            minimum, _maximum, subops = arg
            if minimum == 0:
                continue
            if not _regex_ops_nullable(subops):
                return False
        elif name == "SUBPATTERN":
            if not _regex_ops_nullable(arg[-1]):
                return False
        elif name == "BRANCH":
            if not any(_regex_ops_nullable(branch) for branch in arg[1]):
                return False
        else:
            return False
    return True


def _regex_case_variants(char: str) -> set[str]:
    """Exact ASCII-case variants; Python lower/upper are a partition under ``re.ASCII``."""
    return {char, char.lower(), char.upper()}


def _regex_in_literal_chars(items) -> set[str] | None:
    chars: set[str] = set()
    for op, arg in items:
        if str(op) != "LITERAL":
            return None
        chars.update(_regex_case_variants(chr(arg)))
    return chars


def _regex_in_chars(items) -> set[str] | None:
    """Small explicit character-class expansion used only for static disjointness proofs."""
    chars: set[str] = set()
    for op, arg in items:
        name = str(op)
        if name == "LITERAL":
            chars.update(_regex_case_variants(chr(arg)))
        elif name == "RANGE":
            first, last = arg
            if last < first or last - first > 128:
                return None
            for codepoint in range(first, last + 1):
                chars.update(_regex_case_variants(chr(codepoint)))
        else:
            return None
    return chars


def _regex_leading_chars(ops, depth: int = 0) -> set[str] | None:
    if depth > 12:
        return None
    for op, arg in ops:
        name = str(op)
        if name == "AT":
            continue
        if name == "LITERAL":
            return _regex_case_variants(chr(arg))
        if name == "IN":
            return _regex_in_literal_chars(arg)
        if name == "SUBPATTERN":
            return _regex_leading_chars(arg[-1], depth + 1)
        if name in _REGEX_REPEAT_OPS:
            minimum, _maximum, subops = arg
            if minimum > 0:
                return _regex_leading_chars(subops, depth + 1)
            return None
        return None
    return None


def _regex_subpattern_flag_bits(arg: Any) -> tuple[int, int]:
    """``(add_flags, del_flags)`` for scoped subpatterns across supported parser versions."""
    if isinstance(arg, tuple) and len(arg) >= 4:
        return int(arg[1] or 0), int(arg[2] or 0)
    return 0, 0


def _regex_global_flag_letters(pattern: str) -> set[str]:
    """Letters from leading global inline-flag groups such as ``(?iu)``."""
    letters: set[str] = set()
    position = 0
    while pattern.startswith("(?", position):
        close = pattern.find(")", position + 2)
        if close < 0:
            break
        group = pattern[position + 2:close]
        if not group or any(letter not in "aiLmsux" for letter in group):
            break
        letters.update(group)
        position = close + 1
    return letters


def _regex_child_flag_state(ignorecase: bool, unicode: bool, add_flags: int, del_flags: int) -> tuple[bool, bool]:
    """Apply scoped regex flag additions/removals to the effective case/unicode state."""
    if add_flags & int(re.IGNORECASE):
        ignorecase = True
    if del_flags & int(re.IGNORECASE):
        ignorecase = False
    if add_flags & int(re.ASCII):
        unicode = False
    if del_flags & int(re.ASCII):
        unicode = True
    if add_flags & int(re.UNICODE):
        unicode = True
    if del_flags & int(re.UNICODE):
        unicode = False
    return ignorecase, unicode


def _regex_has_scoped_ignorecase(ops, depth: int = 0) -> bool:
    if depth > 12:
        return True
    for op, arg in ops:
        name = str(op)
        if name == "SUBPATTERN":
            add_flags, _del_flags = _regex_subpattern_flag_bits(arg)
            if add_flags & int(re.IGNORECASE):
                return True
            if _regex_has_scoped_ignorecase(arg[-1], depth + 1):
                return True
        elif name == "BRANCH" and any(
            _regex_has_scoped_ignorecase(branch, depth + 1) for branch in arg[1]
        ):
            return True
        elif name in _REGEX_REPEAT_OPS and _regex_has_scoped_ignorecase(arg[-1], depth + 1):
            return True
    return False


def _regex_quantified_choice(ops, depth: int = 0) -> bool:
    """Whether a repeated unit contains an alternation or alternation-like literal choice."""
    if depth > 12:
        return True
    for op, arg in ops:
        name = str(op)
        if name == "BRANCH":
            return True
        if name == "IN":
            literal_choices = sum(1 for item_op, _item_arg in arg if str(item_op) == "LITERAL")
            if literal_choices > 1:
                # The parser compresses both ``[kx]`` and ``(?:k|x)`` to this same node.
                # Under ignorecase Unicode folding they cannot be distinguished safely here,
                # so the restricted dialect rejects the alternation-shaped form conservatively.
                return True
        if name == "SUBPATTERN" and _regex_quantified_choice(arg[-1], depth + 1):
            return True
        if name in _REGEX_REPEAT_OPS and _regex_quantified_choice(arg[-1], depth + 1):
            return True
    return False


def _regex_char_tokens(char: str) -> set[str]:
    """A deliberately over-approximate character partition for static disjointness proofs."""
    if char == "_":
        return {"underscore"}
    if char.isdigit():
        return {"digit"}
    if char.isspace():
        return {"space"}
    if char.isalnum():
        return {"alpha"}
    return {f"char:{ord(char)}"}


def _regex_category_charset(category: Any) -> set[str]:
    name = str(category)
    if name == "CATEGORY_DIGIT":
        return {"digit"}
    if name == "CATEGORY_SPACE":
        return {"space"}
    if name == "CATEGORY_WORD":
        return {"digit", "alpha", "underscore"}
    return {"<any>"}


def _regex_in_charset(items) -> set[str]:
    chars: set[str] = set()
    for op, arg in items:
        name = str(op)
        if name == "NEGATE":
            return {"<any>"}
        if name == "LITERAL":
            chars.update(_regex_char_tokens(chr(arg)))
        elif name == "RANGE":
            first, last = arg
            if last < first or last - first > 128:
                return {"<any>"}
            for codepoint in range(first, last + 1):
                chars.update(_regex_char_tokens(chr(codepoint)))
        elif name == "CATEGORY":
            chars.update(_regex_category_charset(arg))
        else:
            return {"<any>"}
    return chars or {"<any>"}


def _regex_atomic_charset(op: Any, arg: Any) -> set[str]:
    name = str(op)
    if name == "LITERAL":
        return _regex_char_tokens(chr(arg))
    if name == "IN":
        return _regex_in_charset(arg)
    if name == "CATEGORY":
        return _regex_category_charset(arg)
    return {"<any>"}


def _regex_edge_charset(ops, *, trailing: bool, depth: int = 0) -> set[str]:
    """Over-approximate leading/trailing characters of a concatenated regex fragment."""
    if depth > 12:
        return {"<any>"}
    ordered = list(ops)
    if trailing:
        ordered.reverse()
    chars: set[str] = set()
    for op, arg in ordered:
        name = str(op)
        if name == "AT":
            continue
        if name in _REGEX_REPEAT_OPS:
            minimum, _maximum, subops = arg
            own = _regex_edge_charset(subops, trailing=trailing, depth=depth + 1)
            nullable = minimum == 0 or _regex_ops_nullable(subops)
        elif name == "SUBPATTERN":
            own = _regex_edge_charset(arg[-1], trailing=trailing, depth=depth + 1)
            nullable = _regex_ops_nullable(arg[-1])
        elif name == "BRANCH":
            own = set()
            nullable = False
            for branch in arg[1]:
                own.update(_regex_edge_charset(branch, trailing=trailing, depth=depth + 1))
                nullable = nullable or _regex_ops_nullable(branch)
        else:
            own = _regex_atomic_charset(op, arg)
            nullable = False
        chars.update(own)
        if not nullable:
            return chars or {"<any>"}
    return chars


def _regex_charsets_disjoint(first: set[str], second: set[str]) -> bool:
    if not first or not second or "<any>" in first or "<any>" in second:
        return False
    return not (first & second)


def _regex_single_char_atom_charset(subops, depth: int = 0) -> set[str] | None:
    """Charset when a repeated subpattern matches exactly one atomic character, else None."""
    if depth > 8:
        return None
    items = list(subops)
    if len(items) != 1:
        return None
    op, arg = items[0]
    name = str(op)
    if name == "SUBPATTERN":
        return _regex_single_char_atom_charset(arg[-1], depth + 1)
    if name in {"LITERAL", "IN", "CATEGORY"}:
        chars = _regex_atomic_charset(op, arg)
        return None if "<any>" in chars else chars
    if name == "BRANCH":
        chars: set[str] = set()
        for branch in arg[1]:
            part = _regex_single_char_atom_charset(branch, depth + 1)
            if not part:
                return None
            chars.update(part)
        return chars or None
    return None


def _regex_surface_alternatives(op: Any, arg: Any, sre_parse: Any, depth: int, *, dotall: bool = False) -> list[list[dict[str, Any]]]:
    name = str(op)
    if name in _REGEX_REPEAT_OPS:
        minimum, maximum, subops = arg
        unbounded = maximum == sre_parse.MAXREPEAT
        variable = unbounded or minimum != maximum
        atom_charset = _regex_single_char_atom_charset(subops) if variable else None
        item = {
            "variable": variable,
            "first": _regex_edge_charset(subops, trailing=False),
            "last": _regex_edge_charset(subops, trailing=True),
            "atom": atom_charset,
            "atom_source": _regex_single_atom_source(subops, dotall=dotall) if variable else None,
            "unbounded": unbounded,
            "nullable": minimum == 0 or _regex_ops_nullable(subops),
        }
        return [[item]]
    if name == "SUBPATTERN":
        add_flags, del_flags = _regex_subpattern_flag_bits(arg)
        child_dotall = dotall
        if add_flags & int(re.DOTALL):
            child_dotall = True
        if del_flags & int(re.DOTALL):
            child_dotall = False
        return _regex_surface_paths(arg[-1], sre_parse, depth + 1, dotall=child_dotall)
    if name == "BRANCH":
        alternatives: list[list[dict[str, Any]]] = []
        for branch in arg[1]:
            alternatives.extend(_regex_surface_paths(branch, sre_parse, depth + 1, dotall=dotall))
        return alternatives
    if name == "AT":
        return [[]]
    chars = _regex_atomic_charset(op, arg)
    return [[{"variable": False, "first": chars, "last": chars, "atom": None, "nullable": False}]]


def _regex_surface_paths(ops, sre_parse: Any, depth: int = 0, *, dotall: bool = False) -> list[list[dict[str, Any]]]:
    """Linearize groups/alternation into bounded pseudo-token paths for repeat-boundary analysis."""
    if depth > 12:
        raise ComputeError("re_extract pattern is too deeply nested to execute safely")
    paths: list[list[dict[str, Any]]] = [[]]
    for op, arg in ops:
        alternatives = _regex_surface_alternatives(op, arg, sre_parse, depth, dotall=dotall)
        combined: list[list[dict[str, Any]]] = []
        for prefix in paths:
            for alternative in alternatives:
                combined.append(prefix + alternative)
                if len(combined) > _MAX_REGEX_SURFACE_PATHS:
                    raise ComputeError("re_extract pattern is too ambiguous to execute safely")
        paths = combined
    return paths


def _regex_surface_nullable_variants(path: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Cover every optional pseudo-token as both present and absent."""
    nullable_positions = [index for index, item in enumerate(path) if item["nullable"]]
    if len(nullable_positions) > 6:
        raise ComputeError("re_extract pattern is too ambiguous to execute safely")
    variants: list[list[dict[str, Any]]] = []
    for mask in range(1 << len(nullable_positions)):
        dropped = {
            position for bit, position in enumerate(nullable_positions)
            if mask & (1 << bit)
        }
        variants.append([item for index, item in enumerate(path) if index not in dropped])
    return variants


def _regex_validate_surface_boundaries(path: list[dict[str, Any]]) -> None:
    repeat_indexes = [index for index, item in enumerate(path) if item["variable"]]
    if len(repeat_indexes) < 2:
        return
    for index in repeat_indexes:
        if not path[index].get("atom"):
            raise ComputeError(
                "re_extract multi-segment variable-width quantifiers must wrap single-character atoms"
            )
    for left_index, right_index in zip(repeat_indexes, repeat_indexes[1:]):
        left = path[left_index]
        right = path[right_index]
        between = path[left_index + 1:right_index]
        if between:
            separator = between[0]
            safe = _regex_charsets_disjoint(left["atom"], separator["first"])
        else:
            safe = _regex_charsets_disjoint(left["atom"], right["atom"])
        if not safe:
            raise ComputeError(
                "re_extract variable-width quantifiers must be disjoint or separated by a non-empty literal"
            )


def _regex_has_scoped_multiline(ops, depth: int = 0) -> bool:
    if depth > 12:
        return True
    for op, arg in ops:
        name = str(op)
        if name == "SUBPATTERN":
            add_flags, _del_flags = _regex_subpattern_flag_bits(arg)
            if add_flags & int(re.MULTILINE):
                return True
            if _regex_has_scoped_multiline(arg[-1], depth + 1):
                return True
        elif name == "BRANCH" and any(
            _regex_has_scoped_multiline(branch, depth + 1) for branch in arg[1]
        ):
            return True
        elif name in _REGEX_REPEAT_OPS and _regex_has_scoped_multiline(arg[-1], depth + 1):
            return True
    return False


def _regex_pattern_start_anchored(ops, multiline: bool, depth: int = 0) -> bool:
    """Whether every alternative is pinned to the start of the whole string."""
    if depth > 8 or not ops:
        return False
    op, arg = ops[0]
    name = str(op)
    if name == "AT":
        marker = str(arg)
        if marker == "AT_BEGINNING_STRING":
            return True
        if marker == "AT_BEGINNING" and not multiline:
            return True
        return _regex_pattern_start_anchored(ops[1:], multiline, depth + 1)
    if name == "SUBPATTERN":
        return _regex_pattern_start_anchored(arg[-1], multiline, depth + 1)
    if name == "BRANCH":
        return all(_regex_pattern_start_anchored(branch, multiline, depth + 1) for branch in arg[1])
    return False


def _regex_validate_unanchored_scan(path: list[dict[str, Any]], anchored: bool, *, allow_leading_repeat: bool) -> None:
    """Reject unanchored scans whose repeated suffixes can overlap at successive start positions."""
    if anchored:
        return
    repeat_indexes = [index for index, item in enumerate(path) if item["variable"]]
    if not repeat_indexes:
        return
    first_repeat = repeat_indexes[0]
    if first_repeat == 0:
        if allow_leading_repeat:
            return
        raise ComputeError("re_extract unanchored pattern must not start with a variable-width quantifier")
    atom = path[first_repeat].get("atom")
    if not atom:
        raise ComputeError("re_extract unanchored variable-width quantifiers must wrap single-character atoms")
    if not path or not _regex_charsets_disjoint(path[0]["first"], atom):
        raise ComputeError("re_extract unanchored variable-width quantifier overlaps the pattern prefix")


def _validate_regex_variable_layout(ops, sre_parse: Any, anchored: bool, *, reject_unanchored: bool) -> None:
    """Reject overlapping variable-width repeats and, in strict mode, nonlinear unanchored scans."""
    for path in _regex_surface_paths(ops, sre_parse):
        for variant in _regex_surface_nullable_variants(path):
            _regex_validate_surface_boundaries(variant)
            _regex_validate_unanchored_scan(variant, anchored, allow_leading_repeat=not reject_unanchored)


def _regex_scan_guard_source(ops, sre_parse: Any, *, dotall: bool = False) -> str | None:
    """Single-character atom whose run starts can be guarded without changing search semantics."""
    guards = []
    for path in _regex_surface_paths(ops, sre_parse, dotall=dotall):
        guard = None
        for item in path:
            if item["variable"] and item["unbounded"] and item.get("atom_source"):
                guard = item["atom_source"]
                break
            if not item["nullable"]:
                break
        if guard is None:
            return None
        guards.append(guard)
    return guards[0] if guards and all(guard == guards[0] for guard in guards) else None


def _regex_branch_is_fixed_literal(branch) -> bool:
    """True when a regex alternation branch is a short fixed-string literal (zero backtracking)."""
    if not branch or len(branch) > 32:
        return False
    for op, _arg in branch:
        if str(op) != "LITERAL":
            return False
    return True


def _validate_regex_branch(branch_ops, sre_parse: Any, in_repeat: bool, state: dict[str, int],
                           ignorecase: bool, unicode: bool) -> None:
    if (not in_repeat and len(branch_ops) <= 32
            and all(_regex_branch_is_fixed_literal(branch) for branch in branch_ops)):
        for branch in branch_ops:
            _validate_regex_ops(branch, sre_parse, in_repeat, state, ignorecase, unicode)
        return
    first_sets: list[set[str]] = []
    for branch in branch_ops:
        if _regex_ops_nullable(branch):
            raise ComputeError("re_extract alternation with an empty branch is not allowed")
        first = _regex_leading_chars(branch)
        if not first:
            raise ComputeError("re_extract alternation is too ambiguous to execute safely")
        if any(first & earlier for earlier in first_sets):
            raise ComputeError("re_extract alternation branches must have disjoint leading literals")
        first_sets.append(first)
        _validate_regex_ops(branch, sre_parse, in_repeat, state, ignorecase, unicode)


def _validate_regex_ops(ops, sre_parse: Any, in_repeat: bool = False, state: dict[str, int] | None = None,
                        ignorecase: bool = False, unicode: bool = False) -> None:
    if state is None:
        state = {"variable_repeats": 0, "max_variable_repeats": _MAX_RE_EXTRACT_VARIABLE_REPEATS}
    if ignorecase and unicode:
        raise ComputeError("re_extract cannot combine Unicode case folding with ignorecase")
    for op, arg in ops:
        name = str(op)
        if name not in _REGEX_ALLOWED_OPS:
            raise ComputeError(f"re_extract regex construct {name} is not allowed")
        if name in {"GROUPREF", "GROUPREF_EXISTS"}:
            raise ComputeError("re_extract backreferences are not allowed")
        if name in {"ASSERT", "ASSERT_NOT"}:
            raise ComputeError("re_extract lookaround assertions are not allowed")
        if name == "BRANCH":
            _validate_regex_branch(arg[1], sre_parse, in_repeat, state, ignorecase, unicode)
        elif name in _REGEX_REPEAT_OPS:
            if in_repeat:
                raise ComputeError("re_extract nested quantifiers are not allowed")
            minimum, maximum, subops = arg
            if maximum != sre_parse.MAXREPEAT and maximum > _MAX_REGEX_REPEAT:
                raise ComputeError("re_extract repeat count exceeds safety limit")
            if _regex_ops_nullable(subops):
                raise ComputeError("re_extract quantified pattern must not match the empty string")
            if ignorecase and _regex_quantified_choice(subops):
                raise ComputeError("re_extract ignorecase quantified alternations are not allowed")
            variable = maximum == sre_parse.MAXREPEAT or minimum != maximum
            if variable:
                state["variable_repeats"] += 1
                if state["variable_repeats"] > state["max_variable_repeats"]:
                    raise ComputeError(
                        f"re_extract allows at most {state['max_variable_repeats']} variable-width quantifiers"
                    )
            _validate_regex_ops(subops, sre_parse, True, state, ignorecase, unicode)
        elif name == "SUBPATTERN":
            add_flags, del_flags = _regex_subpattern_flag_bits(arg)
            child_ignorecase, child_unicode = _regex_child_flag_state(ignorecase, unicode, add_flags, del_flags)
            _validate_regex_ops(arg[-1], sre_parse, in_repeat, state, child_ignorecase, child_unicode)


_REGEX_CATEGORY_PATTERNS = {
    "CATEGORY_DIGIT": r"\d",
    "CATEGORY_SPACE": r"\s",
    "CATEGORY_WORD": r"\w",
    "CATEGORY_NOT_DIGIT": r"\D",
    "CATEGORY_NOT_SPACE": r"\S",
    "CATEGORY_NOT_WORD": r"\W",
}
_REGEX_GLOBAL_FLAGS_PREFIX_RE = re.compile(r"^(?:\(\?[aiLmsux]+\))+")


def _regex_atom_source(op: Any, arg: Any, *, dotall: bool = False) -> str | None:
    """Reconstruct a single-character regex atom suitable for an internal fixed-width scan guard."""
    name = str(op)
    if name == "LITERAL":
        return re.escape(chr(arg))
    if name == "CATEGORY":
        return _REGEX_CATEGORY_PATTERNS.get(str(arg))
    if name == "ANY":
        return r"[\s\S]" if dotall else "."
    if name == "NOT_LITERAL":
        return "[^" + re.escape(chr(arg)) + "]"
    if name == "IN":
        parts: list[str] = []
        negated = False
        for item_op, item_arg in arg:
            item_name = str(item_op)
            if item_name == "NEGATE":
                negated = True
                continue
            if item_name == "LITERAL":
                parts.append(re.escape(chr(item_arg)))
            elif item_name == "RANGE":
                parts.append(f"{re.escape(chr(item_arg[0]))}-{re.escape(chr(item_arg[1]))}")
            elif item_name == "CATEGORY":
                cat = _REGEX_CATEGORY_PATTERNS.get(str(item_arg))
                if not cat:
                    return None
                parts.append(cat)
            else:
                return None
        if not parts:
            return None
        return "[^" + "".join(parts) + "]" if negated else "[" + "".join(parts) + "]"
    return None


def _regex_single_atom_source(subops, depth: int = 0, *, dotall: bool = False) -> str | None:
    if depth > 8:
        return None
    items = list(subops)
    if len(items) != 1:
        return None
    op, arg = items[0]
    name = str(op)
    if name == "SUBPATTERN":
        add_flags, del_flags = _regex_subpattern_flag_bits(arg)
        if add_flags or del_flags:
            return None
        return _regex_single_atom_source(arg[-1], depth + 1, dotall=dotall)
    return _regex_atom_source(op, arg, dotall=dotall)


def _validate_regex_pattern(pattern: Any, *, max_pattern_length: int, max_variable_repeats: int,
                            strict_unanchored: bool, add_scan_guard: bool) -> tuple[str, int]:
    if not isinstance(pattern, str):
        raise ComputeError("re_extract pattern must be a string")
    if len(pattern) > max_pattern_length:
        raise ComputeError("re_extract pattern exceeds safety length limit")
    sre_parse, parsed = _parse_re_extract_pattern(pattern)
    parsed_ops = list(parsed)
    global_ignorecase = bool(parsed.state.flags & int(re.IGNORECASE))
    any_ignorecase = global_ignorecase or _regex_has_scoped_ignorecase(parsed_ops)
    global_flags = _regex_global_flag_letters(pattern)
    # ``re_extract`` compiles ignorecase-using patterns with re.ASCII.  An explicit global
    # ``(?u)`` defeats that external ASCII pin (and CPython then rejects the compile), while
    # scoped ``(?u:...)``/``(?-a:...)`` nodes are tracked by the recursive validator.
    initial_unicode = "u" in global_flags if any_ignorecase else "a" not in global_flags
    multiline = bool(parsed.state.flags & int(re.MULTILINE)) or _regex_has_scoped_multiline(parsed_ops)
    anchored = _regex_pattern_start_anchored(parsed_ops, multiline)
    effective_max_variable_repeats = max(max_variable_repeats, 3) if anchored else max_variable_repeats
    state = {"variable_repeats": 0, "max_variable_repeats": effective_max_variable_repeats}
    _validate_regex_ops(parsed_ops, sre_parse, state=state, ignorecase=global_ignorecase, unicode=initial_unicode)
    _validate_regex_variable_layout(parsed_ops, sre_parse, anchored, reject_unanchored=strict_unanchored)
    compiled_pattern = pattern
    if add_scan_guard and state["variable_repeats"] >= 1:
        atom_guard = _regex_scan_guard_source(parsed_ops, sre_parse, dotall=bool(parsed.state.flags & int(re.DOTALL)))
        if atom_guard and not anchored:
            # Internal fixed-width inside-run guard: it prevents CPython's unanchored search() from
            # re-scanning inside a maximal run of the first unbounded atom.  The guard is generated
            # after validation; user-supplied lookarounds remain rejected above.
            prefix_match = _REGEX_GLOBAL_FLAGS_PREFIX_RE.match(pattern)
            prefix = prefix_match.group(0) if prefix_match else ""
            guard = f"(?!(?<={atom_guard})(?={atom_guard}))"
            compiled_pattern = f"{prefix}{guard}{pattern[len(prefix):]}"
    # ASCII case folding is the exact lower/upper partition used by the disjointness proof.
    # Unicode mode can additionally equate characters such as ſ, ß, k, and the Kelvin sign.
    return compiled_pattern, int(re.ASCII) if any_ignorecase else 0


def _validate_where_regex_pattern(pattern: Any) -> tuple[str, int]:
    return _validate_regex_pattern(
        pattern,
        max_pattern_length=_MAX_WHERE_REGEX_PATTERN,
        max_variable_repeats=_MAX_WHERE_REGEX_VARIABLE_REPEATS,
        strict_unanchored=True,
        add_scan_guard=False,
    )


def _validate_re_extract_pattern(pattern: Any) -> tuple[str, int]:
    return _validate_regex_pattern(
        pattern,
        max_pattern_length=_MAX_RE_EXTRACT_PATTERN,
        max_variable_repeats=_MAX_RE_EXTRACT_VARIABLE_REPEATS,
        strict_unanchored=False,
        add_scan_guard=True,
    )


def re_extract(text: Any, pattern: Any, group: Any = 0) -> str:
    """Extract one group with a deliberately restricted, backtracking-safe regex subset."""
    value = _text_value(text, "re_extract")
    pattern, compile_flags = _validate_re_extract_pattern(pattern)
    if not _plain_int(group):
        raise ComputeError("re_extract group must be an integer")
    try:
        match = re.compile(pattern, compile_flags).search(value)
    except (re.error, ValueError) as e:
        raise ComputeError(f"invalid re_extract pattern: {e}") from e
    if match is None:
        raise ComputeError("re_extract pattern did not match")
    if group < 0 or group > (match.re.groups or 0):
        raise ComputeError("re_extract group is out of range")
    extracted = match.group(group)
    if extracted is None:
        raise ComputeError("re_extract group did not participate in the match")
    return _check_size(extracted)


def ascii_hex(text: Any) -> str:
    """Encode a short pure-ASCII string as contiguous lowercase hexadecimal bytes."""
    value = _text_value(text, "ascii_hex")
    if len(value) > 256:
        raise ComputeError("ascii_hex input exceeds safety size limit")
    if not value.isascii():
        raise ComputeError("ascii_hex input must contain only ASCII characters")
    return value.encode("ascii").hex()


def _any(values: Any) -> bool:
    values = _bounded_sequence(values, "any")
    for value in values:
        if value:
            return True
    return False


def _all(values: Any) -> bool:
    values = _bounded_sequence(values, "all")
    for value in values:
        if not value:
            return False
    return True


def _zip_values(*lists: Any) -> list[list[Any]]:
    sequences = []
    width = 0
    for index, values in enumerate(lists):
        seq = _bounded_sequence(values, "zip")
        sequences.append(seq)
        if index == 0:
            width = len(seq)
        else:
            width = min(width, len(seq))
    if len(sequences) * width > MAX_TOTAL_CELLS:
        raise ComputeError("zip output exceeds total cell safety limit")
    out = []
    for row_index in range(width):
        row = []
        for seq in sequences:
            row.append(seq[row_index])
        out.append(row)
    return _check_size(out)


def _enumerate_values(values: Any, start: Any = 0) -> list[list[Any]]:
    seq = _bounded_sequence(values, "enumerate")
    if not _plain_int(start):
        raise ComputeError("enumerate start must be an integer")
    if len(seq) * 2 > MAX_TOTAL_CELLS:
        raise ComputeError("enumerate output exceeds total cell safety limit")
    out = []
    index = start
    for value in seq:
        out.append([index, value])
        index += 1
    return _check_size(out)


_ISO_WEEK_DATE_START_RE = re.compile(r"^\d{4}-?W\d{2}")
_COMPLETE_ISO_WEEK_DATE_RE = re.compile(r"^\d{4}-?W\d{2}-?[1-7](?:$|[T ])")
_MONTH_YEAR_ISO_RE = re.compile(r"^(\d{4})-(\d{2})$")
_MONTH_YEAR_ENGLISH_RE = re.compile(r"^([A-Za-z]+)[.,]?\s+(\d{4})$")
_MONTH_NAME_VALUES = {
    "january": 1, "jan": 1,
    "february": 2, "feb": 2,
    "march": 3, "mar": 3,
    "april": 4, "apr": 4,
    "may": 5,
    "june": 6, "jun": 6,
    "july": 7, "jul": 7,
    "august": 8, "aug": 8,
    "september": 9, "sept": 9, "sep": 9,
    "october": 10, "oct": 10,
    "november": 11, "nov": 11,
    "december": 12, "dec": 12,
}
_WEB_DATETIME_RE = re.compile(
    r"^(?:"
    r"(?P<iso_year>\d{4})-(?P<iso_month>\d{2})-(?P<iso_day>\d{2})"
    r"|(?P<ym_year>\d{4})-(?P<ym_month>[A-Za-z]{3,9})-(?P<ym_day>\d{1,2})"
    r"|(?P<dm_day>\d{1,2})-(?P<dm_month>[A-Za-z]{3,9})-(?P<dm_year>\d{4}|\d{2})"
    r"|(?P<ds_day>\d{1,2})\s+(?P<ds_month>[A-Za-z]{3,9})\.?,?\s+(?P<ds_year>\d{4})"
    r"|(?P<ms_month>[A-Za-z]{3,9})\.?\s+(?P<ms_day>\d{1,2}),?\s+(?P<ms_year>\d{4})"
    r")"
    r"(?:[T\s]+(?P<hour>\d{1,2}):(?P<minute>\d{2})"
    r"(?::(?P<second>\d{2})(?:\.\d{1,6})?)?"
    r"(?:\s*(?P<timezone>Z|UTC|GMT|[+-](?:[01]\d|2[0-3]):?[0-5]\d))?"
    r")?$",
    re.I,
)


def _month_year_date(cleaned: str) -> date | None:
    iso_match = _MONTH_YEAR_ISO_RE.fullmatch(cleaned)
    if iso_match is not None:
        try:
            return date(int(iso_match.group(1)), int(iso_match.group(2)), 1)
        except ValueError:
            return None
    english_match = _MONTH_YEAR_ENGLISH_RE.fullmatch(cleaned)
    if english_match is None:
        return None
    month = _MONTH_NAME_VALUES.get(english_match.group(1).casefold())
    if month is None:
        return None
    try:
        return date(int(english_match.group(2)), month, 1)
    except ValueError:
        return None


def _reject_incomplete_iso_week_date(cleaned: str) -> None:
    if _ISO_WEEK_DATE_START_RE.match(cleaned) and not _COMPLETE_ISO_WEEK_DATE_RE.match(cleaned):
        raise ComputeError("incomplete ISO week date must include an explicit weekday")


def _web_datetime_date(cleaned: str) -> date | None:
    """Parse unambiguous month-name web dates, with an optional time and UTC/GMT/Z marker."""
    match = _WEB_DATETIME_RE.fullmatch(cleaned)
    if match is None:
        return None
    if match.group("iso_year") is not None:
        year = int(match.group("iso_year"))
        month = int(match.group("iso_month"))
        day = int(match.group("iso_day"))
    else:
        for prefix in ("ym", "dm", "ds", "ms"):
            if match.group(f"{prefix}_year") is not None:
                break
        else:  # pragma: no cover - the alternation always selects one date form
            return None
        year_text = match.group(f"{prefix}_year")
        year = int(year_text)
        if len(year_text) == 2:
            year += 1900 if year >= 69 else 2000
        month = _MONTH_NAME_VALUES.get(match.group(f"{prefix}_month").casefold())
        if month is None:
            raise ComputeError(f"date value {cleaned[:80]!r} is not a valid web date")
        day = int(match.group(f"{prefix}_day"))
    hour = int(match.group("hour") or 0)
    minute = int(match.group("minute") or 0)
    second = int(match.group("second") or 0)
    try:
        return datetime(year, month, day, hour, minute, second).date()
    except ValueError as e:
        raise ComputeError(f"date value {cleaned[:80]!r} is not a valid web date") from e


def _date_value(text: Any) -> date:
    if not isinstance(text, str):
        raise ComputeError("date value must be a string")
    if len(text) > _MAX_TEXT:
        raise ComputeError("date value exceeds safety size limit")
    cleaned = " ".join(text.strip().split())
    if not cleaned:
        raise ComputeError("date value is empty")
    _reject_incomplete_iso_week_date(cleaned)
    month_year = _month_year_date(cleaned)
    if month_year is not None:
        return month_year
    if len(cleaned) == 10:
        try:
            return date.fromisoformat(cleaned)
        except ValueError:
            pass
        # Year-first with '/' or '.' (openjdk '2023/09/19') is unambiguous; day/month-first stays rejected.
        if re.fullmatch(r"\d{4}[/.]\d{2}[/.]\d{2}", cleaned) and cleaned[4] == cleaned[7]:
            try:
                return date.fromisoformat(cleaned[:4] + "-" + cleaned[5:7] + "-" + cleaned[8:])
            except ValueError:
                pass
    iso_text = cleaned
    if iso_text.endswith(("Z", "z")):
        iso_text = iso_text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(iso_text).date()
    except ValueError:
        pass
    web_date = _web_datetime_date(cleaned)
    if web_date is not None:
        return web_date
    try:
        parsed = parsedate_to_datetime(cleaned)
    except (TypeError, ValueError):
        parsed = None
    if parsed is not None:
        return parsed.date()
    english = re.sub(r"\b(\d{1,2})(?:st|nd|rd|th)\b", r"\1", cleaned, flags=re.IGNORECASE).rstrip(".")
    formats = (
        "%B %d, %Y", "%b %d, %Y",
        "%d %B %Y", "%d %b %Y",
        "%d %B, %Y", "%d %b, %Y",
        "%B %d %Y", "%b %d %Y",
        "%Y %B %d", "%Y %b %d",  # year-first English (astronomy catalogs: "2024 Apr 08")
    )
    for fmt in formats:
        try:
            return datetime.strptime(english, fmt).date()
        except ValueError:
            pass
    # Fallback for decorated strings like "2024-01-15 (3.45.0)" or "released on June 10th, 2023":
    # only accept when the text contains exactly one unambiguous ISO or English date substring.
    iso_matches = re.findall(r"\b\d{4}-\d{2}-\d{2}\b", english)
    eng_matches = re.findall(
        r"\b(?:"
        r"(?:January|February|March|April|May|June|July|August|September|October|November|December|"
        r"Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\.?\s+\d{1,2},?\s+\d{4}"
        r"|\d{1,2}\s+"
        r"(?:January|February|March|April|May|June|July|August|September|October|November|December|"
        r"Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\.?,?\s+\d{4}"
        r")\b",
        english,
    )
    candidates = iso_matches + [m for m in eng_matches if m not in iso_matches]
    if len(candidates) == 1:
        cand = candidates[0].replace(".", "")
        try:
            if len(cand) == 10 and cand[4] == "-" and cand[7] == "-":
                return date.fromisoformat(cand)
        except ValueError:
            pass
        for fmt in formats:
            try:
                return datetime.strptime(cand, fmt).date()
            except ValueError:
                pass
    raise ComputeError(f"date value {cleaned[:80]!r} is not a supported ISO/RFC/English date")


def date_iso(text: Any) -> str:
    return _date_value(text).isoformat()


def parse_date(text: Any) -> str:
    """Parse a supported date and return its JSON-safe ISO date string."""
    return date_iso(text)


def fromisoformat(text: Any) -> str:
    """Parse an ISO datetime/date string and return its ISO date string."""
    value = _text_value(text, "fromisoformat")
    cleaned = " ".join(value.strip().split())
    if not cleaned:
        raise ComputeError("ISO date value is empty")
    _reject_incomplete_iso_week_date(cleaned)
    try:
        if len(cleaned) == 10:
            return date.fromisoformat(cleaned).isoformat()
        iso_text = cleaned[:-1] + "+00:00" if cleaned.endswith(("Z", "z")) else cleaned
        return datetime.fromisoformat(iso_text).date().isoformat()
    except ValueError as e:
        raise ComputeError(f"ISO date value {cleaned[:80]!r} is invalid") from e


def _strptime_directives(fmt: str) -> set[str]:
    """Formatting directives in ``fmt``, ignoring escaped percent signs."""
    directives = set()
    index = 0
    while index < len(fmt):
        if fmt[index] != "%":
            index += 1
            continue
        if index + 1 >= len(fmt):
            directives.add("%")
            break
        directive = fmt[index + 1]
        if directive != "%":
            directives.add("%" + directive)
        index += 2
    return directives


def _strptime_format_determines_date(fmt: str) -> bool:
    """Whether a format explicitly determines year, month and day (or an equivalent date)."""
    directives = _strptime_directives(fmt)
    if directives & {"%x", "%c", "%F", "%D"}:
        return True
    year = bool(directives & {"%Y", "%y"})
    month = bool(directives & {"%m", "%b", "%B"})
    if year and month:
        return True
    if year and "%j" in directives:
        return True
    return {"%G", "%V", "%u"}.issubset(directives)


def _python_strptime_format(fmt: str) -> str:
    """Translate complete date shorthand directives not understood by Python's strptime."""
    out = []
    index = 0
    while index < len(fmt):
        if fmt[index] == "%" and index + 1 < len(fmt):
            directive = fmt[index + 1]
            if directive == "F":
                out.append("%Y-%m-%d")
            elif directive == "D":
                out.append("%m/%d/%y")
            else:
                out.append(fmt[index:index + 2])
            index += 2
        else:
            out.append(fmt[index])
            index += 1
    return "".join(out)


def strptime(text: Any, fmt: Any) -> str:
    """Parse a date with a bounded strptime format and return an ISO date string."""
    if not isinstance(fmt, str):
        raise ComputeError("strptime format must be a string")
    if len(fmt) > 200:
        raise ComputeError("strptime format exceeds safety size limit")
    if not _strptime_format_determines_date(fmt):
        raise ComputeError("strptime format does not determine a complete date")
    value = _text_value(text, "strptime")
    try:
        return datetime.strptime(" ".join(value.strip().split()), _python_strptime_format(fmt)).date().isoformat()
    except ValueError as e:
        raise ComputeError(f"strptime failed: {e}") from e


def date_diff_days(a: Any, b: Any) -> int:
    return _check_size((_date_value(a) - _date_value(b)).days)


def days_between(a: Any, b: Any) -> int:
    return date_diff_days(a, b)


_SIZE_UNIT_FACTORS = {
    "": 1, "b": 1, "byte": 1, "bytes": 1,
    "k": 1024, "kb": 1000, "kib": 1024,
    "m": 1024 ** 2, "mb": 1000 ** 2, "mib": 1024 ** 2,
    "g": 1024 ** 3, "gb": 1000 ** 3, "gib": 1024 ** 3,
    "t": 1024 ** 4, "tb": 1000 ** 4, "tib": 1024 ** 4,
}
_SIZE_BYTES_RE = re.compile(r"^\s*([0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?)\s*([A-Za-z]*)\s*$")


def size_bytes(value: Any) -> int | float:
    """Parse a human-readable size string (e.g. '4.1M', '2.3 MiB', '1,234', '512K') into bytes."""
    if isinstance(value, bool):
        raise ComputeError("size_bytes does not accept booleans")
    if isinstance(value, int):
        if value < 0:
            raise ComputeError(f"size_bytes invalid numeric size: {value!r}")
        return _check_size(value)
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value) or value < 0:
            raise ComputeError(f"size_bytes invalid numeric size: {value!r}")
        return _check_size(value)
    text = _text_value(value, "size_bytes")
    match = _SIZE_BYTES_RE.match(text)
    if not match:
        raise ComputeError(f"size_bytes cannot parse {text[:60]!r}")
    raw_num = match.group(1).replace(",", "")
    unit = match.group(2).casefold()
    factor = _SIZE_UNIT_FACTORS.get(unit)
    if factor is None:
        raise ComputeError(f"size_bytes unknown unit {match.group(2)!r}")
    if "." not in raw_num:
        return _check_size(int(raw_num) * factor)
    return _check_size(float(raw_num) * factor)


_NUMERIC_TEXT_RE = re.compile(r"^\s*([+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*$")


def num(value: Any) -> int | float:
    """Convert an explicitly numeric string or number to a number.

    Accepted strings are plain integers/decimals and correctly thousands-grouped forms such as
    ``1,836`` or ``1,836.25``.  Unit/prose forms such as ``$2.5 billion`` are not numeric input.
    """
    if isinstance(value, bool):
        raise ComputeError("num() does not accept booleans")
    if _plain_int(value) or isinstance(value, float):
        return _check_size(value)
    text = _text_value(value, "num")
    match = _NUMERIC_TEXT_RE.fullmatch(text)
    if match is None:
        raise ComputeError(f"num() cannot parse non-numeric text {text.strip()[:60]!r}")
    cleaned = match.group(1).replace(",", "")
    try:
        return _check_size(float(cleaned) if "." in cleaned else int(cleaned))
    except ValueError as e:
        raise ComputeError(f"num() cannot parse non-numeric text {text.strip()[:60]!r}") from e


_FUNCTIONS = {
    "len": len,
    "sum": _sum,
    "min": _min,
    "max": _max,
    "sorted": _sorted,
    "round": round,
    "abs": abs,
    "int": int,
    "float": float,
    "str": str,
    "bool": bool,
    "list": list,
    "pluck": pluck,
    "where": where,
    "first": first,
    "join": join,
    "replace": replace,
    "get": get,
    "lower": lower,
    "upper": upper,
    "strip": strip,
    "lstrip": lstrip,
    "rstrip": rstrip,
    "removeprefix": removeprefix,
    "removesuffix": removesuffix,
    "startswith": startswith,
    "endswith": endswith,
    "split": split,
    "re_extract": re_extract,
    "ascii_hex": ascii_hex,
    "any": _any,
    "all": _all,
    "zip": _zip_values,
    "enumerate": _enumerate_values,
    "date_iso": date_iso,
    "parse_date": parse_date,
    "fromisoformat": fromisoformat,
    "strptime": strptime,
    "date_diff_days": date_diff_days,
    "days_between": days_between,
    "size_bytes": size_bytes,
    "num": num,
}


def _lazy_placeholder_valid(name: Any) -> bool:
    reserved = set(_FUNCTIONS) | set(_LAZY_FUNCTION_NAMES)
    return isinstance(name, str) and name.isidentifier() and not name.startswith("_") and name not in reserved


def _lazy_call_parts(node: ast.AST) -> tuple[str, ast.AST, str, tuple[ast.AST, ...]] | None:
    """Validated lazy sequence call parts.

    Most helpers are ``name(seq, 'x', template)``; ``dict_by`` additionally carries a
    value template as ``dict_by(seq, 'x', key_template, value_template)``.
    """
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _LAZY_FUNCTION_NAMES):
        return None
    name = node.func.id
    expected = 4 if name == "dict_by" else 3
    if len(node.args) != expected or node.keywords:
        if name == "dict_by":
            raise ComputeError("dict_by expects sequence, placeholder, key template, and value template")
        raise ComputeError(f"{name} expects sequence, placeholder, and template")
    placeholder_node = node.args[1]
    if not isinstance(placeholder_node, ast.Constant) or not _lazy_placeholder_valid(placeholder_node.value):
        raise ComputeError(f"{name} placeholder must be a non-reserved identifier string")
    return name, node.args[0], str(placeholder_node.value), tuple(node.args[2:])


# ---------------------------------------------------------------- compute provenance
# A provenance shape mirrors a compute result: "G" (derived from grounded inputs), "C" (planner
# constant only) or "U" (ungrounded/unknown) at a leaf; dict/list where the expression builds a
# literal container, so each output path carries its own provenance.

def _shape_leaves(shape: Any):
    if isinstance(shape, dict):
        for value in shape.values():
            yield from _shape_leaves(value)
    elif isinstance(shape, list):
        for value in shape:
            yield from _shape_leaves(value)
    else:
        yield shape


def _shape_grounded(shape: Any) -> bool:
    """Grounded as a whole only when every leaf value derives from grounded inputs."""
    leaves = list(_shape_leaves(shape))
    return bool(leaves) and all(leaf == "G" for leaf in leaves)


def _shape_leaf_state(shape: Any) -> str:
    leaves = list(_shape_leaves(shape))
    if not leaves:
        return "C"
    if all(leaf == "G" for leaf in leaves):
        return "G"
    if all(leaf == "C" for leaf in leaves):
        return "C"
    return "U"


def _derive(shapes: list[Any]) -> str:
    """Arithmetic over operands: any ungrounded operand taints it; constants may be operands (``p * 100``)."""
    leaves = [leaf for shape in shapes for leaf in _shape_leaves(shape)]
    if any(leaf not in ("G", "C") for leaf in leaves):
        return "U"
    return "G" if "G" in leaves else "C"


def _all_of(shapes: list[Any]) -> str:
    """Selection/aggregation over candidates: grounded only when every candidate is grounded."""
    leaves = [leaf for shape in shapes for leaf in _shape_leaves(shape)]
    if leaves and all(leaf == "G" for leaf in leaves):
        return "G"
    if all(leaf == "C" for leaf in leaves):
        return "C"
    return "U"


def _shape_has_goal_label(shape: Any) -> bool:
    return any(leaf == "L" for leaf in _shape_leaves(shape))


def _shape_replace_goal_labels(shape: Any, replacement: str) -> Any:
    """Replace goal-label leaves, preserving container structure and all non-label provenance."""
    if shape == "L":
        return replacement
    if isinstance(shape, dict):
        return {key: _shape_replace_goal_labels(value, replacement) for key, value in shape.items()}
    if isinstance(shape, list):
        return [_shape_replace_goal_labels(value, replacement) for value in shape]
    return shape


def _shape_after_grounded_selection(shape: Any, selector_shape: Any) -> Any:
    """A goal label becomes evidence only through a grounded selector; otherwise it fails closed."""
    if not _shape_has_goal_label(shape):
        return shape
    return _shape_replace_goal_labels(shape, "G" if _shape_grounded(selector_shape) else "U")


def _goal_label_leaf_values(shape: Any, value: Any) -> list[str]:
    """String values at goal-label leaves in one shaped value."""
    if shape == "L" and isinstance(value, str):
        return [value]
    if isinstance(shape, dict) and isinstance(value, dict):
        labels = []
        for key, child_shape in shape.items():
            if key in value:
                labels.extend(_goal_label_leaf_values(child_shape, value[key]))
        return labels
    if isinstance(shape, list) and isinstance(value, (list, tuple)) and len(shape) == len(value):
        labels = []
        for child_shape, child_value in zip(shape, value):
            labels.extend(_goal_label_leaf_values(child_shape, child_value))
        return labels
    return []


# An origin shape mirrors a value like a provenance shape does, but its leaves are sets of
# receipt-origin paths. ``None`` means the origin cannot be established; an empty frozenset is a
# planner constant with no receipt origin. Container keys/indices are structural, so a field in a
# copied object never degenerates into the union of the whole object.
def _flatten_origin_shape(shape: Any) -> set[str] | None:
    if shape is None:
        return None
    if isinstance(shape, (set, frozenset)):
        return set(shape)
    if isinstance(shape, dict):
        out: set[str] = set()
        for child in shape.values():
            flat = _flatten_origin_shape(child)
            if flat is None:
                return None
            out.update(flat)
        return out
    if isinstance(shape, list):
        out = set()
        for child in shape:
            flat = _flatten_origin_shape(child)
            if flat is None:
                return None
            out.update(flat)
        return out
    return None


def _merge_origin_shapes(shapes: list[Any]) -> frozenset[str] | None:
    out: set[str] = set()
    for shape in shapes:
        flat = _flatten_origin_shape(shape)
        if flat is None:
            return None
        out.update(flat)
    return frozenset(out)


def _origin_path(parts: list[Any]) -> str:
    return ".".join(str(part) for part in parts)


def _origin_shape_from_value(value: Any, parts: list[Any]) -> Any:
    """Per-leaf receipt origins for a value rooted at *parts* in one receipt."""
    if isinstance(value, dict):
        return {str(key): _origin_shape_from_value(child, [*parts, str(key)]) for key, child in value.items()}
    if isinstance(value, (list, tuple)):
        return [_origin_shape_from_value(child, [*parts, index]) for index, child in enumerate(value)]
    return frozenset({_origin_path(parts)})


def _origin_shape_at(shape: Any, path: list[str]) -> Any:
    """Select an origin sub-path; an opaque leaf is a conservative superset of its sub-paths."""
    cur = shape
    for part in path:
        if isinstance(cur, dict):
            if part not in cur:
                return None
            cur = cur[part]
        elif isinstance(cur, list):
            if not part.isdigit() or int(part) >= len(cur):
                return None
            cur = cur[int(part)]
        elif isinstance(cur, (set, frozenset)):
            return cur
        else:
            return None
    return cur


def _origin_elements(shape: Any, value: Any) -> list[Any]:
    """Element origin shapes for a sequence, using the whole-sequence union only as a superset."""
    if not isinstance(value, (list, tuple)):
        return []
    if isinstance(shape, list) and len(shape) == len(value):
        return list(shape)
    flat = _flatten_origin_shape(shape)
    if flat is None:
        return [None] * len(value)
    return [frozenset(flat)] * len(value)


def _origin_shape_state(shape: Any) -> str:
    if isinstance(shape, (set, frozenset)):
        return "G" if shape else "C"
    if isinstance(shape, (dict, list)):
        if not shape:
            return "C"
        children = shape.values() if isinstance(shape, dict) else shape
        states = [_origin_shape_state(child) for child in children]
        if all(state == "G" for state in states):
            return "G"
        if all(state == "C" for state in states):
            return "C"
    return "U"


def _merge_grounded_origins(shapes: list[Any]) -> frozenset[str] | None:
    out: set[str] = set()
    for shape in shapes:
        flat = _flatten_origin_shape(shape)
        if flat is None:
            return None
        out.update(flat)
    return frozenset(out)


def _matched_element_origin(shape: Any, values: Any, item: Any) -> frozenset[str] | None:
    """Attribute one selected sequence item, merging only genuinely indistinguishable duplicates."""
    elements = _origin_elements(shape, values)
    if not elements:
        return None
    if isinstance(item, (dict, list, tuple)):
        indexes = [i for i, value in enumerate(values) if value is item]
        if not indexes:
            indexes = [i for i, value in enumerate(values) if _same_value(value, item)]
    else:
        indexes = [i for i, value in enumerate(values) if _same_value(value, item)]
    if not indexes:
        return None
    return _merge_origin_shapes([elements[i] for i in indexes])


def _constant_literal_node(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant):
        return True
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return all(_constant_literal_node(element) for element in node.elts)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        return _constant_literal_node(node.operand)
    return False


def _constant_membership_container_node(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant):
        return isinstance(node.value, str)
    if not isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return False
    return all(_constant_literal_node(element) for element in node.elts)


def _constant_compare_grounded_operand(node: ast.AST) -> ast.AST | None:
    """Return the non-constant operand for membership/equality comparisons against constant literals/containers."""
    if not isinstance(node, ast.Compare) or len(node.ops) != 1 or len(node.comparators) != 1:
        return None
    op = node.ops[0]
    right = node.comparators[0]
    if isinstance(op, (ast.In, ast.NotIn)):
        if _constant_membership_container_node(right):
            return node.left
        if _constant_literal_node(node.left):
            return right
        return None
    if isinstance(op, (ast.Eq, ast.NotEq)):
        left_const = _constant_literal_node(node.left)
        right_const = _constant_literal_node(right)
        if right_const and not left_const:
            return node.left
        if left_const and not right_const:
            return right
    return None


def _binary_indicator_ifexp(node: ast.AST) -> bool:
    if not isinstance(node, ast.IfExp):
        return False
    values = []
    for branch in (node.body, node.orelse):
        if not isinstance(branch, ast.Constant) or not _plain_int(branch.value):
            return False
        values.append(branch.value)
    return set(values) == {0, 1}


def _static_truthiness(expr: ast.AST) -> bool | None:
    """Return a boolean when ``expr``'s truthiness is statically fixed regardless of observed inputs."""
    if isinstance(expr, ast.Constant):
        return bool(expr.value)
    if isinstance(expr, (ast.List, ast.Tuple, ast.Set)):
        return len(expr.elts) > 0
    if isinstance(expr, ast.Dict):
        return len(expr.keys) > 0
    if isinstance(expr, ast.JoinedStr):
        if any(isinstance(part, ast.Constant) and bool(part.value) for part in expr.values):
            return True
        if all(isinstance(part, ast.Constant) for part in expr.values):
            return False
        return None
    if isinstance(expr, ast.UnaryOp) and isinstance(expr.op, ast.Not):
        inner = _static_truthiness(expr.operand)
        return None if inner is None else (not inner)
    if isinstance(expr, ast.BoolOp):
        states = [_static_truthiness(value) for value in expr.values]
        # Detect syntactic complements (`x or not x` -> always True; `x and not x` -> always False).
        pos_keys: set[str] = set()
        neg_keys: set[str] = set()
        for value in expr.values:
            negated = False
            inner = value
            while isinstance(inner, ast.UnaryOp) and isinstance(inner.op, ast.Not):
                negated = not negated
                inner = inner.operand
            try:
                key = ast.unparse(inner)
            except Exception:  # noqa: BLE001
                continue
            (neg_keys if negated else pos_keys).add(key)
        has_complement = bool(pos_keys & neg_keys)
        if isinstance(expr.op, ast.And):
            if has_complement or any(state is False for state in states):
                return False
            if states and all(state is True for state in states):
                return True
            return None
        if isinstance(expr.op, ast.Or):
            if has_complement or any(state is True for state in states):
                return True
            if states and all(state is False for state in states):
                return False
            return None
    if isinstance(expr, ast.IfExp):
        test_state = _static_truthiness(expr.test)
        if test_state is True:
            return _static_truthiness(expr.body)
        if test_state is False:
            return _static_truthiness(expr.orelse)
        body_state = _static_truthiness(expr.body)
        else_state = _static_truthiness(expr.orelse)
        if body_state is not None and body_state == else_state:
            return body_state
        return None
    if isinstance(expr, ast.Compare) and len(expr.ops) == 1 and len(expr.comparators) == 1:
        op = expr.ops[0]
        right = expr.comparators[0]
        if isinstance(op, (ast.In, ast.NotIn)):
            if isinstance(right, (ast.List, ast.Tuple, ast.Set)) and len(right.elts) == 0:
                return isinstance(op, ast.NotIn)
            if isinstance(right, ast.Dict) and len(right.keys) == 0:
                return isinstance(op, ast.NotIn)
            if (isinstance(right, ast.Call) and isinstance(right.func, ast.Name)
                    and right.func.id in {"set", "list", "tuple", "dict"}
                    and not right.args and not right.keywords):
                return isinstance(op, ast.NotIn)
        try:
            same_operand = ast.unparse(expr.left) == ast.unparse(right)
        except Exception:  # noqa: BLE001
            same_operand = False
        if same_operand:
            if isinstance(op, (ast.Eq, ast.LtE, ast.GtE, ast.Is)):
                return True
            if isinstance(op, (ast.NotEq, ast.Lt, ast.Gt, ast.IsNot)):
                return False
    return None


def _indicator_test_is_tautological(test: ast.AST) -> bool:
    """True when a guard has statically fixed truthiness regardless of observed receipt values."""
    return _static_truthiness(test) is not None


_CANONICAL_MONTH_NUMBERS = {
    "january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3,
    "april": 4, "apr": 4, "may": 5, "june": 6, "jun": 6, "july": 7, "jul": 7,
    "august": 8, "aug": 8, "september": 9, "sep": 9, "sept": 9, "october": 10, "oct": 10,
    "november": 11, "nov": 11, "december": 12, "dec": 12,
}


def _is_canonical_month_lookup_table(entries: dict[Any, ast.AST]) -> bool:
    """True when an inline dict maps calendar month names/abbreviations to their exact month numbers 1..12."""
    if len(entries) < 2:
        return False
    seen_values: set[int] = set()
    for key, val_node in entries.items():
        if not isinstance(key, str) or not isinstance(val_node, ast.Constant) or not _plain_int(val_node.value):
            return False
        expected = _CANONICAL_MONTH_NUMBERS.get(key.strip().casefold())
        if expected is None or val_node.value != expected:
            return False
        seen_values.add(val_node.value)
    return len(seen_values) >= 2


class OriginEvaluator:
    """Value-aware per-path origin interpretation of a compute expression.

    Helper parameters such as filter literals and key paths are addressing/selection parameters:
    they do not become origins of the selected record. When selection cannot be attributed, the
    whole input union is used only when it is a proven superset; otherwise the result is unknown.
    """

    def __init__(self, input_origins: dict[str, Any], inputs: dict[str, Any], *,
                 inherit_grounded_constants: bool = False, label_if_validator: Any = None):
        self.input_origins = input_origins
        self.inputs = inputs
        # Kept for constructor compatibility: arbitrary constants never inherit origins.  Only
        # control literals (None/bool) and labels validated through label_binding may do so.
        self.inherit_grounded_constants = inherit_grounded_constants
        self.label_if_validator = label_if_validator

    def _value(self, node: ast.AST) -> Any:
        return evaluate(ast.unparse(node), self.inputs)

    def _selected_conditional_terminal(self, node: ast.IfExp) -> tuple[ast.AST | None, list[ast.AST], bool]:
        guards: list[ast.AST] = []
        current: ast.AST = node
        while isinstance(current, ast.IfExp):
            guards.append(current.test)
            try:
                take_body = bool(self._value(current.test))
            except Exception:  # noqa: BLE001 - unresolved control flow is conservative
                return None, guards, False
            current = current.body if take_body else current.orelse
        return current, guards, True

    def _ifexp_shape(self, node: ast.IfExp) -> Any:
        terminal, guards, resolved = self._selected_conditional_terminal(node)
        if not resolved or terminal is None:
            return _merge_origin_shapes([self.shape(node.body), self.shape(node.orelse)])
        terminal_shape = self.shape(terminal)
        guard_shapes = [self.shape(guard) for guard in guards]
        if _binary_indicator_ifexp(node):
            if _indicator_test_is_tautological(node.test):
                return terminal_shape
            if any(_origin_shape_state(shape) == "U" for shape in guard_shapes):
                return None
            if guard_shapes and all(_origin_shape_state(shape) == "G" for shape in guard_shapes):
                return _merge_origin_shapes(guard_shapes)
            return terminal_shape
        guards_grounded = bool(guard_shapes) and all(
            _origin_shape_state(shape) == "G" for shape in guard_shapes
        )
        control_literal = (isinstance(terminal, ast.Constant)
                           and (terminal.value is None or isinstance(terminal.value, bool)))
        validated_label = False
        if isinstance(terminal, ast.Constant) and isinstance(terminal.value, str) and self.label_if_validator is not None:
            try:
                validated_label = bool(self.label_if_validator(node))
            except Exception:  # noqa: BLE001 - label evidence fails closed
                validated_label = False
        if (control_literal or validated_label) and guards_grounded:
            return _merge_origin_shapes(guard_shapes)
        return terminal_shape

    def _dict_dispatch_shape(self, node: ast.AST) -> Any:
        parts = _dict_dispatch_parts(node)
        if parts is None:
            return None
        table_node, key_node, default_node, has_default = parts
        entries = _inline_dispatch_entry_nodes(table_node)
        if entries is None:
            return None
        key_shape = self.shape(key_node)
        constant_key = isinstance(key_node, ast.Constant) and isinstance(key_node.value, (str, bool))
        if not constant_key and _origin_shape_state(key_shape) != "G":
            return None
        try:
            key_value = self._value(key_node)
            selected_node = entries.get(key_value)
            found = key_value in entries
        except Exception:  # noqa: BLE001 - dispatch key behavior cannot be proven
            return None
        if not found:
            if not has_default:
                return None
            selected_node = default_node
        if constant_key:
            return frozenset() if selected_node is None else self.shape(selected_node)

        canonical_months = _is_canonical_month_lookup_table(entries)
        validated = False
        if self.label_if_validator is not None:
            try:
                validated = bool(self.label_if_validator(node))
            except Exception:  # noqa: BLE001 - label evidence fails closed
                validated = False
        value_nodes = list(entries.values())
        if default_node is not None:
            value_nodes.append(default_node)
        for value_node in value_nodes:
            value_shape = self.shape(value_node)
            if _origin_shape_state(value_shape) == "G":
                continue
            if isinstance(value_node, ast.Constant) and (value_node.value is None or isinstance(value_node.value, bool)):
                continue
            if canonical_months and isinstance(value_node, ast.Constant) and _plain_int(value_node.value):
                continue
            if validated and isinstance(value_node, ast.Constant) and isinstance(value_node.value, str):
                continue
            return None
        selected_shape = frozenset() if selected_node is None else self.shape(selected_node)
        return _merge_origin_shapes([key_shape, selected_shape])

    def shape(self, node: ast.AST) -> Any:
        if isinstance(node, ast.Expression):
            return self.shape(node.body)
        if isinstance(node, ast.Constant):
            return frozenset()
        if isinstance(node, ast.Name):
            return self.input_origins.get(node.id)
        if isinstance(node, (ast.List, ast.Tuple)):
            return [self.shape(child) for child in node.elts]
        if isinstance(node, ast.Dict):
            out: dict[str, Any] = {}
            for key, child in zip(node.keys, node.values):
                if not isinstance(key, ast.Constant) or not isinstance(key.value, str):
                    return None
                out[key.value] = self.shape(child)
            return out
        if isinstance(node, ast.IfExp):
            return self._ifexp_shape(node)
        if isinstance(node, ast.Compare):
            grounded_operand = _constant_compare_grounded_operand(node)
            if grounded_operand is not None:
                return _merge_origin_shapes([self.shape(grounded_operand)])
        if isinstance(node, ast.BoolOp):
            try:
                for index, value_node in enumerate(node.values):
                    truthy = bool(self._value(value_node))
                    last = index == len(node.values) - 1
                    if (last or (isinstance(node.op, ast.And) and not truthy)
                            or (isinstance(node.op, ast.Or) and truthy)):
                        return self.shape(value_node)
            except Exception:  # noqa: BLE001
                pass
            return _merge_origin_shapes([self.shape(value) for value in node.values])
        if isinstance(node, ast.Subscript):
            if _dict_dispatch_parts(node) is not None:
                return self._dict_dispatch_shape(node)
            base = self.shape(node.value)
            try:
                index = self._value(node.slice)
            except Exception:  # noqa: BLE001
                return None
            if isinstance(index, bool) or not isinstance(index, (str, int, float)):
                return None
            if isinstance(base, dict):
                return base.get(index) if isinstance(index, str) else None
            if isinstance(base, list):
                if not isinstance(index, int) or isinstance(index, bool):
                    return None
                try:
                    return base[index]
                except IndexError:
                    return None
            return base if isinstance(base, (set, frozenset)) else None
        if isinstance(node, ast.Attribute):
            base = self.shape(node.value)
            if isinstance(base, dict):
                return base.get(node.attr)
            return base if isinstance(base, (set, frozenset)) else None
        if isinstance(node, ast.Call):
            if _dict_dispatch_parts(node) is not None:
                return self._dict_dispatch_shape(node)
            return self._call_shape(node)
        if isinstance(node, ast.BinOp):
            left, right = self.shape(node.left), self.shape(node.right)
            try:
                left_value, right_value = self._value(node.left), self._value(node.right)
            except Exception:  # noqa: BLE001
                return _merge_origin_shapes([left, right])
            sequences = (list, tuple)
            if (isinstance(node.op, ast.Add) and isinstance(left_value, sequences)
                    and isinstance(right_value, sequences)):
                return _origin_elements(left, left_value) + _origin_elements(right, right_value)
            return _merge_origin_shapes([left, right])
        shapes = [self.shape(child) for child in ast.iter_child_nodes(node) if isinstance(child, ast.expr)]
        return _merge_origin_shapes(shapes)

    def _call_name(self, node: ast.Call) -> tuple[str, list[Any]]:
        if isinstance(node.func, ast.Name):
            return node.func.id, []
        if isinstance(node.func, ast.Attribute) and node.func.attr == "join":
            return "join", [self.shape(node.func.value)]
        return "", [self.shape(node.func)]

    def _replace_shape(self, receiver_node: ast.AST, old_node: ast.AST, new_node: ast.AST,
                       count_node: ast.AST | None, parameter_nodes: list[ast.AST]) -> Any:
        receiver_shape = self.shape(receiver_node)
        old_shape = self.shape(old_node)
        new_shape = self.shape(new_node)
        try:
            text = self._value(receiver_node)
            old = self._value(old_node)
            new = self._value(new_node)
            count = self._value(count_node) if count_node is not None else -1
            result = replace(text, old, new, count)
        except Exception:  # noqa: BLE001 - replacement behavior cannot be proven
            return None
        if result == text:
            return receiver_shape
        if _origin_shape_state(receiver_shape) != "G":
            return None
        if _whitespace_normalizing_replacement(old, new):
            parameter_shapes = [old_shape, new_shape]
            if count_node is not None:
                parameter_shapes.append(self.shape(count_node))
            parameter_shapes.extend(self.shape(parameter) for parameter in parameter_nodes)
            if any(_origin_shape_state(shape) == "U" for shape in parameter_shapes):
                return None
            grounded_params = [shape for shape in parameter_shapes if _origin_shape_state(shape) == "G"]
            return _merge_origin_shapes([receiver_shape, *grounded_params]) if grounded_params else receiver_shape
        if new != "" and _origin_shape_state(new_shape) != "G":
            parameter_states = {_origin_shape_state(old_shape), _origin_shape_state(new_shape)}
            if ((_ordinal_suffix_normalizing_replacement(text, old, new, count) or _date_separator_swap(text, old, new))
                    and parameter_states <= {"G", "C"}):
                return receiver_shape
            return None
        shapes = [receiver_shape, old_shape, new_shape]
        if count_node is not None:
            shapes.append(self.shape(count_node))
        shapes.extend(self.shape(parameter) for parameter in parameter_nodes)
        return _merge_origin_shapes(shapes)

    def _lazy_child(self, placeholder: str, item: Any, item_origin: Any) -> "OriginEvaluator":
        inputs = dict(self.inputs)
        inputs[placeholder] = item
        input_origins = dict(self.input_origins)
        input_origins[placeholder] = item_origin
        return OriginEvaluator(
            input_origins,
            inputs,
            inherit_grounded_constants=self.inherit_grounded_constants,
            label_if_validator=self.label_if_validator,
        )

    def _lazy_shape(self, node: ast.Call) -> Any:
        try:
            parts = _lazy_call_parts(node)
        except ComputeError:
            return None
        if parts is None:
            return None
        name, sequence_node, placeholder, templates = parts
        template = templates[0]
        try:
            sequence = self._value(sequence_node)
        except Exception:  # noqa: BLE001 - lazy input behavior cannot be proven
            return None
        if not isinstance(sequence, (list, tuple)) or len(sequence) > _MAX_ITEMS:
            return None
        sequence_shape = self.shape(sequence_node)
        element_shapes = _origin_elements(sequence_shape, sequence)
        if len(element_shapes) != len(sequence):
            return None
        children = [
            (self._lazy_child(placeholder, item, item_shape), item_shape)
            for item, item_shape in zip(sequence, element_shapes)
        ]

        if name == "map":
            return [child.shape(template) for child, _item_shape in children]

        if name == "filter":
            selected = []
            for child, item_shape in children:
                try:
                    keep = bool(child._value(template))
                except Exception:  # noqa: BLE001 - predicate behavior cannot be proven
                    return None
                if child.shape(template) is None:
                    return None
                if keep:
                    selected.append(item_shape)
            if not selected:
                return _merge_origin_shapes([sequence_shape])
            return selected

        if name == "sum_by":
            if not children:
                return _merge_origin_shapes([sequence_shape])
            return _merge_origin_shapes([child.shape(template) for child, _item_shape in children])

        if name == "count_by":
            key_shapes = []
            keys = []
            for child, _item_shape in children:
                try:
                    key = child._value(template)
                except Exception:  # noqa: BLE001 - key behavior cannot be proven
                    return None
                if not isinstance(key, str):
                    return None
                keys.append(key)
                key_shapes.append(child.shape(template))
            if not children:
                return _merge_origin_shapes([sequence_shape])
            merged = _merge_origin_shapes(key_shapes)
            if merged is None:
                return None
            return {key: merged for key in dict.fromkeys(keys)}

        if name == "dict_by":
            value_template = templates[1]
            if not children:
                return _merge_origin_shapes([sequence_shape])
            grouped: dict[str, Any] = {}
            for child, _item_shape in children:
                try:
                    key = child._value(template)
                except Exception:  # noqa: BLE001 - key behavior cannot be proven
                    return None
                if not isinstance(key, str) or key in grouped:
                    return None
                grouped[key] = _merge_origin_shapes([child.shape(template), child.shape(value_template)])
            return grouped
        return None

    def _call_shape(self, node: ast.Call) -> Any:
        name, func_inputs = self._call_name(node)
        args = list(node.args)
        if name in _LAZY_FUNCTION_NAMES:
            return self._lazy_shape(node)
        if isinstance(node.func, ast.Attribute) and node.func.attr == "replace":
            if len(args) < 2:
                return None
            return self._replace_shape(
                node.func.value, args[0], args[1], args[2] if len(args) > 2 else None,
                args[3:] + [keyword.value for keyword in node.keywords],
            )
        if name == "replace" and args:
            if len(args) < 3:
                return None
            return self._replace_shape(
                args[0], args[1], args[2], args[3] if len(args) > 3 else None,
                args[4:] + [keyword.value for keyword in node.keywords] + func_inputs,
            )
        if name in ("first", "last") and args:
            return self._index_selection_shape(node, name, args)
        if name in ("min", "max", "sorted") and args:
            return self._selection_shape(node, args)
        if name == "where" and args:
            return self._where_shape(node, args)
        if name == "pluck" and len(args) >= 2:
            return self._pluck_shape(node, args)
        if name == "get" and args:
            return self._get_shape(node, args)
        if name in ("any", "all") and args:
            return self._any_all_shape(node, args)
        if name == "zip":
            return self._zip_shape(node)
        if name == "enumerate" and args:
            return self._enumerate_shape(node, args)
        if name == "len" and len(args) == 1 and isinstance(args[0], ast.Dict):
            if args[0].keys and all(key is not None for key in args[0].keys):
                return _merge_origin_shapes([self.shape(key) for key in args[0].keys])
        if name == "list" and args:
            shape = self.shape(args[0])
            try:
                value = self._value(args[0])
            except Exception:  # noqa: BLE001
                value = None
            if isinstance(shape, list) and isinstance(value, (list, tuple)) and len(shape) == len(value):
                return list(shape)
        shapes = [self.shape(arg) for arg in args]
        shapes.extend(self.shape(keyword.value) for keyword in node.keywords)
        shapes.extend(func_inputs)
        return _merge_origin_shapes(shapes)

    def _index_selection_shape(self, node: ast.Call, name: str, args: list[ast.expr]) -> Any:
        seq_shape = self.shape(args[0])
        try:
            seq_value = self._value(args[0])
            result = self._value(node)
        except Exception:  # noqa: BLE001
            return None
        if not isinstance(seq_value, (list, tuple)):
            return None
        if seq_value:
            elements = _origin_elements(seq_shape, seq_value)
            index = 0 if name == "first" else len(seq_value) - 1
            return elements[index] if index < len(elements) else None
        default_value = None
        if len(args) > 1:
            try:
                default_value = self._value(args[1])
            except Exception:  # noqa: BLE001
                return None
            if default_value is not None and default_value != {} and default_value != []:
                return self.shape(args[1])
        if default_value is None or default_value == {} or default_value == []:
            return _merge_origin_shapes([seq_shape])
        return frozenset() if result is None else None

    def _variadic_minmax_values(self, node: ast.Call, args: list[ast.expr]) -> list[Any] | None:
        if not (isinstance(node.func, ast.Name) and node.func.id in ("min", "max")) or len(args) < 2:
            return None
        try:
            values = [self._value(arg) for arg in args]
        except Exception:  # noqa: BLE001
            return None
        if len(values) == 2 and isinstance(values[0], (list, tuple)) and isinstance(values[1], str):
            return None  # positional-key spelling: max(rows, 'field')
        return values

    def _variadic_selection_shape(self, node: ast.Call, args: list[ast.expr], values: list[Any]) -> Any:
        try:
            result = self._value(node)
        except Exception:  # noqa: BLE001
            return None
        shapes = [self.shape(arg) for arg in args]
        matches = [shape for shape, value in zip(shapes, values) if _same_value(value, result)]
        if len(matches) == 1:
            return matches[0]
        return _merge_origin_shapes(matches) if matches else None

    def _selection_shape(self, node: ast.Call, args: list[ast.expr]) -> Any:
        variadic_values = self._variadic_minmax_values(node, args)
        if variadic_values is not None:
            return self._variadic_selection_shape(node, args, variadic_values)
        seq_shape = self.shape(args[0])
        try:
            seq_value = self._value(args[0])
            result = self._value(node)
        except Exception:  # noqa: BLE001
            return None
        if not isinstance(seq_value, (list, tuple)):
            return None
        if isinstance(result, list):
            return [_matched_element_origin(seq_shape, seq_value, item) for item in result]
        return _matched_element_origin(seq_shape, seq_value, result)

    def _where_shape(self, node: ast.Call, args: list[ast.expr]) -> Any:
        seq_shape = self.shape(args[0])
        try:
            seq_value = self._value(args[0])
            result = self._value(node)
        except Exception:  # noqa: BLE001
            return None
        if not isinstance(seq_value, (list, tuple)) or not isinstance(result, list):
            return None
        if not result:
            return _merge_origin_shapes([seq_shape])
        return [_matched_element_origin(seq_shape, seq_value, item) for item in result]

    def _pluck_shape(self, node: ast.Call, args: list[ast.expr]) -> Any:
        seq_shape = self.shape(args[0])
        try:
            seq_value = self._value(args[0])
            key_path = self._value(args[1])
            result = self._value(node)
        except Exception:  # noqa: BLE001
            return None
        if not isinstance(seq_value, (list, tuple)) or not isinstance(result, list) or not isinstance(key_path, str):
            return None
        parts = key_path.split(".")
        elements = _origin_elements(seq_shape, seq_value)
        return [_origin_shape_at(element, parts) for element in elements]


    @staticmethod
    def _keyword_node(node: ast.Call, name: str) -> ast.expr | None:
        for keyword in node.keywords:
            if keyword.arg == name:
                return keyword.value
        return None

    def _get_shape(self, node: ast.Call, args: list[ast.expr]) -> Any:
        if len(args) < 2 or len(args) > 3:
            return None
        default_node = args[2] if len(args) > 2 else self._keyword_node(node, "default")
        if len(args) > 2 and self._keyword_node(node, "default") is not None:
            return None
        obj_shape = self.shape(args[0])
        try:
            obj_value = self._value(args[0])
            path = self._value(args[1])
            if obj_value is None:
                found = False
                parts = []
            else:
                _value, found = _path_value_or_default(obj_value, path, None)
                parts = _path_parts(obj_value, path) if found else []
            default_value = self._value(default_node) if default_node is not None else None
        except Exception:  # noqa: BLE001 - unknown path/existence: origin fails closed
            return None
        if found:
            return _origin_shape_at(obj_shape, parts)
        if default_value is None and _origin_shape_state(obj_shape) == "G":
            return _merge_origin_shapes([obj_shape])
        if default_node is None:
            return frozenset()
        return self.shape(default_node)

    def _any_all_shape(self, node: ast.Call, args: list[ast.expr]) -> Any:
        if len(args) != 1 or node.keywords:
            return None
        try:
            values = self._value(args[0])
            result = self._value(node)
        except Exception:  # noqa: BLE001
            return None
        if not isinstance(values, (list, tuple)) or not isinstance(result, bool):
            return None
        elements = _origin_elements(self.shape(args[0]), values)
        if len(elements) != len(values):
            return None
        if not values:
            return frozenset()
        states = [_origin_shape_state(shape) for shape in elements]
        truthy = [bool(value) for value in values]
        name = node.func.id if isinstance(node.func, ast.Name) else ""
        witnesses = [index for index, yes in enumerate(truthy) if yes] if result else [
            index for index, yes in enumerate(truthy) if not yes]
        if (name == "any" and result) or (name == "all" and not result):
            grounded = [elements[index] for index in witnesses if states[index] == "G"]
            if grounded:
                return _merge_grounded_origins(grounded)
            return frozenset() if all(state == "C" for state in states) else None
        if all(state == "G" for state in states):
            return _merge_grounded_origins(elements)
        return frozenset() if all(state == "C" for state in states) else None

    def _zip_inputs(self, node: ast.Call) -> list[tuple[Any, Any]] | None:
        inputs: list[tuple[Any, Any]] = []
        for arg in node.args:
            if isinstance(arg, ast.Starred):
                try:
                    expanded = self._value(arg.value)
                except Exception:  # noqa: BLE001
                    return None
                if not isinstance(expanded, (list, tuple)):
                    return None
                shape = self.shape(arg.value)
                shapes = _origin_elements(shape, expanded)
                if len(shapes) != len(expanded):
                    return None
                for value, item_shape in zip(expanded, shapes):
                    inputs.append((value, item_shape))
            else:
                try:
                    value = self._value(arg)
                except Exception:  # noqa: BLE001
                    return None
                inputs.append((value, self.shape(arg)))
        return inputs

    def _zip_shape(self, node: ast.Call) -> Any:
        inputs = self._zip_inputs(node)
        if inputs is None:
            return None
        if not inputs:
            return []
        sequences = []
        for value, shape in inputs:
            if not isinstance(value, (list, tuple)):
                return None
            sequences.append((value, _origin_elements(shape, value)))
        width = min(len(value) for value, _shapes in sequences)
        if len(sequences) * width > MAX_TOTAL_CELLS:
            return None
        out = []
        for index in range(width):
            row = []
            for value, shapes in sequences:
                row.append(shapes[index] if index < len(shapes) else None)
            out.append(row)
        return out

    def _enumerate_shape(self, node: ast.Call, args: list[ast.expr]) -> Any:
        if not args:
            return None
        start_node = args[1] if len(args) > 1 else self._keyword_node(node, "start")
        if len(args) > 1 and self._keyword_node(node, "start") is not None:
            return None
        try:
            values = self._value(args[0])
            if start_node is not None:
                self._value(start_node)
            result = self._value(node)
        except Exception:  # noqa: BLE001
            return None
        if not isinstance(values, (list, tuple)) or not isinstance(result, list):
            return None
        index_shape = self.shape(start_node) if start_node is not None else frozenset()
        elements = _origin_elements(self.shape(args[0]), values)
        if len(elements) != len(result) or len(result) * 2 > MAX_TOTAL_CELLS:
            return None
        out = []
        for element in elements:
            out.append([index_shape, element])
        return out


# Helpers whose result is one (or a reordering) of their input elements, and helpers whose result
# aggregates or converts their first (data) argument. Other arguments are parameters (key, default,
# ndigits, path, comparison value) and may be planner constants, but never ungrounded values.
_SELECTOR_HELPERS = {"first", "min", "max", "sorted"}
_AGGREGATE_HELPERS = {"sum", "len", "round", "abs", "int", "float", "str", "bool", "list", "join", "pluck", "where"}
_TRANSFORM_HELPERS = {
    "lower", "upper", "strip", "lstrip", "rstrip", "removeprefix", "removesuffix",
    "startswith", "endswith", "split", "re_extract", "ascii_hex", "any", "all", "replace",
    "date_iso", "parse_date", "fromisoformat", "strptime", "date_diff_days", "days_between", "size_bytes", "num",
}

# Comparative language is domain-independent ordering evidence.  Output keys such as max_tablet do
# not match these word-boundary patterns because '_' is a word character.  Bare more/most/less/least
# are deliberately absent from the generic patterns: their object determines the metric, so they are
# resolved separately and unresolved uses fail closed.
_MAX_ORDER_RE = re.compile(
    r"\b(?:max|maximum|maximal|greatest|highest|largest|biggest|higher|greater|larger|"
    r"bigger|longer|longest)\b",
    re.I,
)
_MIN_ORDER_RE = re.compile(
    r"\b(?:min|minimum|minimal|lowest|smallest|fewest|lower|smaller|fewer|shorter|shortest)\b",
    re.I,
)
_MODIFIER_RE = r"(?:(more|most|less|least)\s+)?"
_COST_MIN_ORDER_RE = re.compile(
    r"\b" + _MODIFIER_RE +
    r"(?:affordable|cheap|cheaper|cheapest|inexpensive|low(?:er|est)?(?:\s+|-)cost|"
    r"low(?:\s+|-)priced|budget(?:\s+|-)friendly)\b",
    re.I,
)
_COST_MAX_ORDER_RE = re.compile(
    r"\b" + _MODIFIER_RE +
    r"(?:expensive|costly|costlier|costliest|pricey|pricier|priciest|"
    r"high(?:er|est)?(?:\s+|-)cost|high(?:\s+|-)priced)\b",
    re.I,
)
_TIME_MIN_ORDER_RE = re.compile(
    r"\b" + _MODIFIER_RE + r"(?:earlier|earliest|older|oldest|first|sooner|soonest)\b",
    re.I,
)
_TIME_MAX_ORDER_RE = re.compile(
    r"\b" + _MODIFIER_RE + r"(?:later|latest|newer|newest|last)\b",
    re.I,
)
_UNRESOLVED_ORDER_RE = re.compile(
    r"\b(?:better|best|worse|worst|preferable|preferred|superior|inferior)\b",
    re.I,
)
_MORE_ORDER_RE = re.compile(r"\b(?:more|most|less|least)\b", re.I)
# Whole-sequence order words, for a full sorted(...) output rather than a single extremum.
# Letter boundaries (not \b) so output keys such as chronological_releases count too.
_DESC_FULL_ORDER_RE = re.compile(
    r"(?<![A-Za-z])(?:descending|decreasing|reverse[-_ ]chronological(?:ly)?|"
    r"(?:newest|latest|most recent|largest|highest)[-_ ]first|"
    r"(?:latest|newest|largest|highest|most) to (?:earliest|oldest|smallest|lowest|least))(?![A-Za-z])",
    re.I,
)
_ASC_FULL_ORDER_RE = re.compile(
    r"(?<![A-Za-z])(?:ascending|increasing|chronological(?:ly)?|(?:oldest|earliest|smallest|lowest)[-_ ]first|"
    r"(?:earliest|oldest|smallest|lowest|least) to (?:latest|newest|largest|highest|most))(?![A-Za-z])",
    re.I,
)


def _normalized_alnum_token(token: str) -> tuple[str, ...]:
    """Structured alphabetic/numeric components, with leading zeros normalized per component."""
    components = []
    for piece in re.findall(r"[A-Za-z]+|[0-9]+", token.casefold()):
        if piece.isdigit():
            components.append(piece.lstrip("0") or "0")
        else:
            components.append(piece)
    return tuple(components)


_LABEL_FILLER_TOKENS = {"release", "version"}
_LABEL_TOKEN_RE = re.compile(r"[A-Za-z0-9]+")


def _label_tokens(text: str) -> list[tuple[tuple[str, ...], str, int, int]]:
    """Structured alphanumeric tokens, omitting non-identifying release/version filler words."""
    tokens = []
    for match in _LABEL_TOKEN_RE.finditer(text or ""):
        original = match.group(0)
        if original.casefold() in _LABEL_FILLER_TOKENS:
            continue
        tokens.append((_normalized_alnum_token(original), original, match.start(), match.end()))
    return tokens


def _label_core_match_spans(label: str, text: str) -> list[tuple[int, int, int, int]]:
    """Contiguous normalized token spans whose structured alphanumeric core equals the label's.

    Components are compared at alphabetic/numeric transition boundaries rather than as one
    concatenated string, so ``go1.20`` and ``go12.0`` remain distinct.  Punctuation and the
    filler words ``release``/``version`` may differ (``PEP-0008`` still matches ``PEP 8``),
    but a match can never end in the middle of an original alphanumeric token.
    """
    label_tokens = [
        _normalized_alnum_token(token)
        for token in re.findall(r"[a-z0-9]+", (label or "").casefold())
        if token.casefold() not in _LABEL_FILLER_TOKENS
    ]
    label_core = tuple(component for token in label_tokens for component in token)
    text_tokens = _label_tokens(text)
    if not label_core or not text_tokens:
        return []

    flat_text: list[str] = []
    token_starts: list[int] = []
    boundary_to_token_end: dict[int, int] = {}
    for index, (components, _original, _start, _end) in enumerate(text_tokens):
        token_starts.append(len(flat_text))
        flat_text.extend(components)
        boundary_to_token_end[len(flat_text)] = index + 1

    spans = []
    width = len(label_core)
    for start, flat_start in enumerate(token_starts):
        flat_end = flat_start + width
        end = boundary_to_token_end.get(flat_end)
        if end is not None and tuple(flat_text[flat_start:flat_end]) == label_core:
            spans.append((start, end, text_tokens[start][2], text_tokens[end - 1][3]))
    return spans


def _label_core_spans(label: str, text: str) -> list[tuple[int, int]]:
    """Normalized token spans for a candidate label in text."""
    return [(start, end) for start, end, _char_start, _char_end in _label_core_match_spans(label, text)]


def _specific_label_matches(labels: set[str] | frozenset[str], text: str) -> set[str]:
    """Labels identified in text, preferring a longer overlapping contestant phrase."""
    matches: list[tuple[str, tuple[int, int]]] = []
    for label in labels:
        for span in _label_core_spans(label, text):
            matches.append((label, span))
    specific = set()
    for label, span in matches:
        contained = any(
            other != label and other_span[0] <= span[0] and span[1] <= other_span[1]
            and other_span != span
            for other, other_span in matches
        )
        if not contained:
            specific.add(label)
    return specific


def _verbatim_label_occurs(label: str, text: str) -> bool:
    """Exact surface occurrence of a label in evidence text, with alphanumeric boundaries."""
    if not label or not text:
        return False
    return re.search(r"(?<![A-Za-z0-9_])" + re.escape(label) + r"(?![A-Za-z0-9_])", text) is not None


def _text_declares_code_label(code: str, label: str, text: str) -> bool:
    """Whether text explicitly adjoins/equates one machine code with one human label.

    This is deliberately much narrower than co-occurrence: a catalog sentence mentioning both
    "P" and "Total" is not evidence that P means Total.  Adjacent table cells, parenthetical
    legends and ``P = Partial``-style declarations are evidence; prose co-occurrence is not.
    The code match is case-sensitive because one-letter symbols are themselves case-sensitive
    catalog data.
    """
    code = str(code or "").strip()
    label = str(label or "").strip()
    if not code or not label or len(code) > 24 or len(label) > 100 or not text:
        return False
    q = r"['\"]?"
    key = q + re.escape(code) + q
    lab = q + re.escape(label) + q
    boundary_left = r"(?<![A-Za-z0-9_])"
    boundary_right = r"(?![A-Za-z0-9_])"
    separator = r"(?:\s*(?:=|:|->|→|—|–|-|\|)\s*|[^\S\r\n]+)"
    patterns = (
        boundary_left + key + separator + lab + boundary_right,
        boundary_left + lab + separator + key + boundary_right,
        boundary_left + key + r"\s*\(\s*" + lab + r"\s*\)" + boundary_right,
        boundary_left + lab + r"\s*\(\s*" + key + r"\s*\)" + boundary_right,
    )
    return any(re.search(pattern, text) is not None for pattern in patterns)


class ProvenanceEvaluator:
    """Conservative abstract interpretation of a compute expression over input provenance."""

    def __init__(self, names: dict[str, str], inputs: dict[str, Any], goal_text: str = "",
                 input_origins: dict[str, Any] | None = None,
                 label_binding: Any = None, origin_canonicalizer: Any = None,
                 inherit_grounded_literals: bool = False,
                 evidence_text_for_paths: Any = None):
        self.names = names
        self.inputs = inputs
        self.goal_text = goal_text or ""
        self.input_origins = input_origins or {}
        self.label_binding = label_binding
        self.origin_canonicalizer = origin_canonicalizer
        self.inherit_grounded_literals = inherit_grounded_literals
        self.evidence_text_for_paths = evidence_text_for_paths
        self._valid_goal_label_if_cache: dict[int, bool] = {}

    def _value(self, node: ast.AST) -> Any:
        return evaluate(ast.unparse(node), self.inputs)

    def _goal_quoted_option_label(self, label: str) -> bool:
        normalized = " ".join(label.split())
        if not normalized or normalized != label or not _label_core_match_spans(label, self.goal_text):
            return False
        for quoted in re.finditer(r"(['\"])(.*?)\1", self.goal_text, flags=re.S):
            if " ".join(quoted.group(2).split()) == normalized:
                return True
        return False

    def _control_or_goal_option_constant(self, node: ast.AST) -> bool:
        if not isinstance(node, ast.Constant):
            return False
        if node.value is None or isinstance(node.value, bool):
            return True
        return isinstance(node.value, str) and self._goal_quoted_option_label(node.value)

    @staticmethod
    def _conditional_parts(node: ast.IfExp) -> tuple[list[ast.AST], list[ast.AST]]:
        tests: list[ast.AST] = []
        terminals: list[ast.AST] = []

        def walk(if_node: ast.IfExp) -> None:
            tests.append(if_node.test)
            for branch in (if_node.body, if_node.orelse):
                if isinstance(branch, ast.IfExp):
                    walk(branch)
                else:
                    terminals.append(branch)

        walk(node)
        return tests, terminals

    @staticmethod
    def _constant_outcome_key(node: ast.AST | None) -> tuple[str, str] | None:
        """Type-aware identity of a literal outcome; ``None`` means a non-literal expression."""
        if node is not None and not isinstance(node, ast.Constant):
            return None
        value = None if node is None else node.value
        return (type(value).__name__, repr(value))

    @classmethod
    def _meaningful_choice_outcomes(cls, nodes: list[ast.AST | None]) -> bool:
        """A grounded choice must be able to produce at least two distinct literal outcomes.

        A non-literal terminal already carries its own input provenance, so it is a variable
        outcome rather than a constant-output dispatch.  Literal terminals are compared across
        the whole nested conditional/dispatch table; otherwise ``'A' if cond else 'A'`` would
        acquire the condition's receipt provenance even though the receipt cannot change the result.
        """
        literal_outcomes = set()
        for node in nodes:
            key = cls._constant_outcome_key(node)
            if key is None:
                return True
            literal_outcomes.add(key)
        return len(literal_outcomes) >= 2

    @staticmethod
    def _self_comparison(test: ast.AST) -> bool:
        if not isinstance(test, ast.Compare) or len(test.ops) != 1 or len(test.comparators) != 1:
            return False
        try:
            return ast.unparse(test.left) == ast.unparse(test.comparators[0])
        except Exception:  # noqa: BLE001 - unparsable comparisons fail closed below
            return True
        return False

    @staticmethod
    def _conditional_guard_key(test: ast.AST) -> str:
        """Normalized structural identity of a guard predicate, ignoring negation/truthiness spelling."""
        def bool_identity_operand(node: ast.AST) -> ast.AST | None:
            if not isinstance(node, ast.BoolOp):
                return None
            identity = True if isinstance(node.op, ast.And) else False
            operands = [
                value for value in node.values
                if not (isinstance(value, ast.Constant) and value.value is identity)
            ]
            return operands[0] if len(operands) == 1 else None

        def unwrap_arith(expr: ast.AST) -> ast.AST:
            while isinstance(expr, ast.UnaryOp) and isinstance(expr.op, ast.UAdd):
                expr = expr.operand
            return expr

        def is_zero(expr: ast.AST) -> bool:
            expr = unwrap_arith(expr)
            return isinstance(expr, ast.Constant) and not isinstance(expr.value, bool) and expr.value == 0

        def canonical_compare_key(cmp_node: ast.Compare) -> str | None:
            if len(cmp_node.ops) != 1 or len(cmp_node.comparators) != 1:
                return None
            op = cmp_node.ops[0]
            left = unwrap_arith(cmp_node.left)
            right = unwrap_arith(cmp_node.comparators[0])
            # Normalize `a - b <op> 0` and `0 <op> a - b` to direct comparisons between `a` and `b`.
            if isinstance(left, ast.BinOp) and isinstance(left.op, ast.Sub) and is_zero(right):
                left, right = unwrap_arith(left.left), unwrap_arith(left.right)
            elif is_zero(left) and isinstance(right, ast.BinOp) and isinstance(right.op, ast.Sub):
                left, right = unwrap_arith(right.right), unwrap_arith(right.left)
            ld = ast.dump(left, include_attributes=False)
            rd = ast.dump(right, include_attributes=False)
            if isinstance(op, (ast.Gt, ast.LtE)):
                return f"cmp:gt:{ld}:{rd}"
            if isinstance(op, (ast.Lt, ast.GtE)):
                return f"cmp:gt:{rd}:{ld}"
            if isinstance(op, (ast.Eq, ast.NotEq)):
                a, b = sorted((ld, rd))
                return f"cmp:eq:{a}:{b}"
            if isinstance(op, (ast.Is, ast.IsNot)):
                a, b = sorted((ld, rd))
                return f"cmp:is:{a}:{b}"
            if isinstance(op, (ast.In, ast.NotIn)):
                return f"cmp:in:{ld}:{rd}"
            return None

        node = test
        while True:
            if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
                node = node.operand
                continue
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "bool"
                    and len(node.args) == 1 and not node.keywords):
                node = node.args[0]
                continue
            identity_operand = bool_identity_operand(node)
            if identity_operand is not None:
                node = identity_operand
                continue
            break
        if isinstance(node, ast.Compare):
            cmp_key = canonical_compare_key(node)
            if cmp_key is not None:
                return cmp_key
        return ast.dump(node, include_attributes=False)

    @classmethod
    def _has_repeated_ancestor_guard(cls, node: ast.IfExp) -> bool:
        """Whether a nested conditional retests a predicate already decided by an ancestor."""

        def implied_by_ancestors(key: str, ancestors: frozenset[str]) -> bool:
            if key in ancestors:
                return True
            if key.startswith("cmp:eq:"):
                # Once both `a > b` and `b > a` were decided above, `a == b` is already determined.
                rest = key[len("cmp:eq:"):]
                for idx in range(1, len(rest)):
                    if rest[idx] == ":":
                        a, b = rest[:idx], rest[idx + 1:]
                        if f"cmp:gt:{a}:{b}" in ancestors and f"cmp:gt:{b}:{a}" in ancestors:
                            return True
            return False

        def walk(if_node: ast.IfExp, ancestors: frozenset[str]) -> bool:
            key = cls._conditional_guard_key(if_node.test)
            if implied_by_ancestors(key, ancestors):
                return True
            child_ancestors = ancestors | {key}
            return any(
                walk(branch, child_ancestors)
                for branch in (if_node.body, if_node.orelse)
                if isinstance(branch, ast.IfExp)
            )

        return walk(node, frozenset())

    def _selected_conditional_terminal(self, node: ast.IfExp) -> tuple[ast.AST | None, list[ast.AST], bool]:
        guards: list[ast.AST] = []
        current: ast.AST = node
        while isinstance(current, ast.IfExp):
            guards.append(current.test)
            try:
                take_body = bool(self._value(current.test))
            except Exception:  # noqa: BLE001 - unresolved control flow is conservative
                return None, guards, False
            current = current.body if take_body else current.orelse
        return current, guards, True

    def _comparison_requires_contestant_validation(self, test: ast.AST, labels: list[str]) -> bool:
        """Whether two labels are winner/candidate evidence rather than category outcomes."""
        if not all(isinstance(label, str) and label.strip() for label in labels):
            return False
        # An explicit extremum turns every two-candidate guard into winner evidence.  The
        # validator accepts only a direct grounded comparison, so boolean wrappers and prebound
        # comparison booleans fail closed here instead of bypassing operand/winner validation.
        if self._requested_order_direction() is not None:
            return True
        if not isinstance(test, ast.Compare) or len(test.ops) != 1 or len(test.comparators) != 1:
            return False
        if self.label_binding is None:
            return False
        labels = [label.strip() for label in labels]
        contestants = frozenset(labels)
        operands = ((test.left, test.comparators[0]), (test.comparators[0], test.left))
        return any(
            self._operand_binds_label(operand, label, peer, contestants)
            for operand, peer in operands
            for label in labels
        )

    def _requires_contestant_comparison_validation(self, node: ast.IfExp) -> bool:
        """Whether a two-label conditional is winner/candidate evidence rather than a category gate.

        Category gates such as ``'high' if x > 10 else 'low'`` may inherit a grounded guard.
        Winner labels are different: the label names the entity whose measurement won, so the
        strict comparison/binding validator must decide.  Explicit extremum language is winner
        evidence by itself; otherwise binding evidence that associates either label with either
        compared operand is enough to invoke that stricter path (including swapped bindings, which
        must be rejected rather than bypassed).
        """
        if not (isinstance(node.body, ast.Constant) and isinstance(node.orelse, ast.Constant)):
            return False
        return self._comparison_requires_contestant_validation(node.test, [node.body.value, node.orelse.value])

    @staticmethod
    def _nested_ifexp_nodes(node: ast.IfExp) -> list[ast.IfExp]:
        nodes: list[ast.IfExp] = []

        def walk(expr: ast.AST) -> None:
            if isinstance(expr, ast.IfExp):
                nodes.append(expr)
                walk(expr.body)
                walk(expr.orelse)

        walk(node)
        return nodes

    def _grounded_conditional_tree(self, node: ast.IfExp) -> bool:
        if self._has_repeated_ancestor_guard(node):
            return False
        tests, terminals = self._conditional_parts(node)
        if not self._meaningful_choice_outcomes(terminals):
            return False
        if self._requires_contestant_comparison_validation(node):
            return False
        for nested in self._nested_ifexp_nodes(node)[1:]:
            if (self._requires_contestant_comparison_validation(nested)
                    and not self._valid_goal_label_if(nested)):
                return False
        if any(self._self_comparison(test) or not _shape_grounded(self.shape(test)) for test in tests):
            return False
        for terminal in terminals:
            terminal_shape = self.shape(terminal)
            if _shape_grounded(terminal_shape) or self._control_or_goal_option_constant(terminal):
                continue
            return False
        return True

    def _ifexp_shape(self, node: ast.IfExp) -> Any:
        if _binary_indicator_ifexp(node):
            if self._self_comparison(node.test) or _indicator_test_is_tautological(node.test):
                return "C"
            test_shape = _shape_replace_goal_labels(self.shape(node.test), "C")
            return _derive([test_shape])
        terminal, guards, resolved = self._selected_conditional_terminal(node)
        if not resolved or terminal is None:
            test_shape = self.shape(node.test)
            body = self._label_selection_shape(node, node.body, test_shape)
            orelse = self._label_selection_shape(node, node.orelse, test_shape)
            return "G" if _shape_grounded(body) and _shape_grounded(orelse) else "U"

        terminal_shape = self.shape(terminal)
        if self._grounded_conditional_tree(node):
            if isinstance(terminal, ast.Constant):
                return "G"
            return _shape_replace_goal_labels(terminal_shape, "G")

        guard_shapes = [self.shape(guard) for guard in guards]
        guards_grounded = bool(guard_shapes) and all(_shape_grounded(shape) for shape in guard_shapes)
        if self.inherit_grounded_literals and guards_grounded and isinstance(terminal, ast.Constant):
            return _derive(guard_shapes)
        if len(guards) == 1:
            return self._label_selection_shape(node, terminal, guard_shapes[0])
        if _shape_has_goal_label(terminal_shape):
            return _shape_replace_goal_labels(terminal_shape, "U")
        return terminal_shape

    def shape(self, node: ast.AST) -> Any:
        if isinstance(node, ast.Expression):
            return self.shape(node.body)
        if isinstance(node, ast.Constant):
            if (isinstance(node.value, str) and node.value.strip()
                    and _label_core_match_spans(node.value, self.goal_text)):
                return "L"
            return "C"
        if isinstance(node, ast.Name):
            return self.names.get(node.id, "U")
        if isinstance(node, (ast.List, ast.Tuple)):
            return [self.shape(e) for e in node.elts]
        if isinstance(node, ast.Dict):
            out: dict[str, Any] = {}
            for key, value in zip(node.keys, node.values):
                if not isinstance(key, ast.Constant) or not isinstance(key.value, str):
                    return "U"
                out[key.value] = self.shape(value)
            return out
        if isinstance(node, ast.IfExp):
            return self._ifexp_shape(node)
        if isinstance(node, ast.Compare):
            grounded_operand = _constant_compare_grounded_operand(node)
            if grounded_operand is not None:
                operand_shape = _shape_replace_goal_labels(self.shape(grounded_operand), "C")
                return _derive([operand_shape])
        if isinstance(node, ast.BoolOp):
            try:
                for i, value_node in enumerate(node.values):
                    truthy = bool(self._value(value_node))
                    last = i == len(node.values) - 1
                    if (last or (isinstance(node.op, ast.And) and not truthy)
                            or (isinstance(node.op, ast.Or) and truthy)):
                        return self.shape(value_node)
            except Exception:  # noqa: BLE001 - unknown operand: grounded only if all operands are
                pass
            shapes = [self.shape(v) for v in node.values]
            return "G" if all(_shape_grounded(s) for s in shapes) else "U"
        if isinstance(node, ast.Subscript):
            if _dict_dispatch_parts(node) is not None:
                return self._dict_dispatch_shape(node)
            base = self.shape(node.value)
            index_node = node.slice
            constant_index = isinstance(index_node, ast.Constant) and isinstance(index_node.value, (str, int))
            index_shape = "C" if constant_index else self.shape(index_node)
            if isinstance(base, (dict, list)):
                try:
                    index = self._value(index_node)
                except Exception:  # noqa: BLE001
                    index = None
                if isinstance(base, dict) and isinstance(index, str):
                    return base.get(index, "U")
                if isinstance(base, list) and isinstance(index, int) and not isinstance(index, bool):
                    try:
                        return base[index]
                    except IndexError:
                        return "U"
                return "G" if _shape_grounded(base) and _derive([index_shape]) != "U" else "U"
            # A constant dict/list key is addressing syntax, not answer evidence; the selected
            # element carries its container's provenance.
            return "U" if _derive([index_shape]) == "U" else base
        if isinstance(node, ast.Attribute):
            base = self.shape(node.value)
            if isinstance(base, dict):
                return base.get(node.attr, "U")
            if isinstance(base, list):
                return "U"
            return base
        if isinstance(node, ast.Call):
            if _dict_dispatch_parts(node) is not None:
                return self._dict_dispatch_shape(node)
            return self._call_shape(node)
        if isinstance(node, ast.JoinedStr):
            formatted = []
            constant_text = []
            for part in node.values:
                if isinstance(part, ast.Constant) and isinstance(part.value, str):
                    constant_text.append(part.value)
                elif isinstance(part, ast.FormattedValue):
                    formatted.append(self.shape(part.value))
                    if part.format_spec is not None:
                        formatted.append(self.shape(part.format_spec))
                else:
                    return "U"
            if not formatted:
                text = "".join(constant_text)
                if text.strip() and _label_core_match_spans(text, self.goal_text):
                    return "L"
                return "C"
            return _derive(["C"] * len(constant_text) + formatted)
        if isinstance(node, ast.BinOp):
            return self._binop_shape(node)
        children: list[Any] = []
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.expr):
                children.append(self.shape(child))
        return _derive(children)

    def _valid_code_label_normalization(self, entries: dict[Any, ast.AST], key_node: ast.AST) -> bool:
        """Validate an inline machine-code -> human-label normalization table.

        The table itself is planner-written, so injectivity and vocabulary are not enough:
        every pair must be explicitly declared either by the goal or by captured page evidence
        for the leaf that supplied the grounded key.  Otherwise swapping two labels would be
        indistinguishable from a correct normalization.
        """
        if len(entries) < 2 or len(entries) > 32:
            return False
        labels: list[str] = []
        pairs: list[tuple[str, str]] = []
        for code, value_node in entries.items():
            if not isinstance(code, str) or not code.strip() or len(code.strip()) > 24:
                return False
            if not isinstance(value_node, ast.Constant) or not isinstance(value_node.value, str):
                return False
            label = value_node.value.strip()
            if not label or label != value_node.value or len(label) > 100:
                return False
            labels.append(label)
            pairs.append((code.strip(), label))
        if len(set(labels)) != len(labels):
            return False

        key_paths = self._source_paths(key_node)
        if not key_paths:
            return False
        evidence_text = ""
        if self.evidence_text_for_paths is not None:
            try:
                evidence_text = str(self.evidence_text_for_paths(frozenset(key_paths)) or "")
            except Exception:  # noqa: BLE001 - normalization evidence fails closed
                evidence_text = ""
        for code, label in pairs:
            label_declared = (
                bool(_label_core_match_spans(label, self.goal_text))
                or _verbatim_label_occurs(label, evidence_text)
            )
            pair_declared = (
                _text_declares_code_label(code, label, self.goal_text)
                or _text_declares_code_label(code, label, evidence_text)
            )
            if not label_declared or not pair_declared:
                return False
        return True

    def _dict_dispatch_shape(self, node: ast.AST) -> Any:
        parts = _dict_dispatch_parts(node)
        if parts is None:
            return "U"
        table_node, key_node, default_node, has_default = parts
        entries = _inline_dispatch_entry_nodes(table_node)
        if entries is None:
            return "U"

        true_node = entries.get(True)
        false_node = entries.get(False)
        if false_node is None and default_node is not None:
            false_node = default_node
        if (isinstance(true_node, ast.Constant) and isinstance(true_node.value, str)
                and isinstance(false_node, ast.Constant) and isinstance(false_node.value, str)):
            comparison_labels = [true_node.value.strip(), false_node.value.strip()]
            if (self._comparison_requires_contestant_validation(key_node, comparison_labels)
                    and (not all(self._label_has_standalone_goal_occurrence(label) for label in comparison_labels)
                         or not self._valid_contestant_comparison(key_node, comparison_labels))):
                return "U"

        key_shape = self.shape(key_node)
        constant_key = isinstance(key_node, ast.Constant) and isinstance(key_node.value, (str, bool))
        if not constant_key and not _shape_grounded(key_shape):
            return "U"

        try:
            key_value = self._value(key_node)
            selected_node = entries.get(key_value)
            found = key_value in entries
        except Exception:  # noqa: BLE001 - an unhashable or unevaluable key cannot ground a dispatch
            return "U"
        if not found:
            if not has_default:
                return "U"
            selected_node = default_node
        if constant_key:
            return "C" if selected_node is None else self.shape(selected_node)

        boolean_key = isinstance(key_value, bool) or isinstance(key_node, ast.Compare) or (
            isinstance(key_node, ast.UnaryOp) and isinstance(key_node.op, ast.Not)
        )
        if boolean_key:
            # A comparison/not selector can only look up True or False.  Unreachable table entries
            # (and a default hidden behind a complete True/False table) cannot make the choice
            # meaningful merely by containing a different literal.
            value_nodes = [entries[key] for key in (True, False) if key in entries]
            default_reachable = True not in entries or False not in entries
        else:
            value_nodes = list(entries.values())
            default_reachable = True
        if default_reachable:
            if default_node is not None:
                value_nodes.append(default_node)
            elif has_default:
                value_nodes.append(None)  # ``dict.get`` can fall through to its implicit None
        if not self._meaningful_choice_outcomes(value_nodes):
            return "U"
        canonical_months = _is_canonical_month_lookup_table(entries)
        code_label_normalization = (
            not boolean_key and self._valid_code_label_normalization(entries, key_node)
        )
        normalization_entry_nodes = {id(value_node) for value_node in entries.values()}
        for value_node in value_nodes:
            if value_node is None:
                continue
            value_shape = self.shape(value_node)
            if _shape_grounded(value_shape) or self._control_or_goal_option_constant(value_node):
                continue
            if canonical_months and isinstance(value_node, ast.Constant) and _plain_int(value_node.value):
                continue
            if (code_label_normalization and id(value_node) in normalization_entry_nodes
                    and isinstance(value_node, ast.Constant) and isinstance(value_node.value, str)):
                continue
            return "U"

        if selected_node is None:
            return "G"
        selected_shape = self.shape(selected_node)
        if isinstance(selected_node, ast.Constant):
            return "G"
        return _shape_replace_goal_labels(selected_shape, "G")

    def _valid_grounded_choice(self, node: ast.AST) -> bool:
        if isinstance(node, ast.IfExp):
            return self._grounded_conditional_tree(node) or self._valid_goal_label_if(node)
        if _dict_dispatch_parts(node) is not None:
            return _shape_grounded(self._dict_dispatch_shape(node))
        return False

    def _label_selection_shape(self, if_node: ast.IfExp, branch: ast.AST, test_shape: Any) -> Any:
        """A goal label is evidence only for a valid candidate choice and comparison."""
        shape = self.shape(branch)
        if not _shape_has_goal_label(shape):
            return shape
        ok = self._valid_goal_label_if(if_node) and _shape_grounded(test_shape)
        return _shape_replace_goal_labels(shape, "G" if ok else "U")

    @staticmethod
    def _whole_label_matches(label: str, text: str) -> list[re.Match[str]]:
        return list(re.finditer(r"(?<!\w)" + re.escape(label) + r"(?!\w)", text))

    def _label_has_standalone_goal_occurrence(self, label: str) -> bool:
        """Whether ``label`` occurs as its own contestant phrase, not only inside a longer one.

        Matching uses normalized alphanumeric tokens, so ``go1.20`` and ``Go 1.20`` are
        the same surface form and the filler words ``release``/``version`` do not prevent
        a version label from matching.  An occurrence adjacent to a capitalized/numeric
        non-function word is still treated as part of that longer candidate phrase.
        """
        stopwords = {
            "a", "an", "and", "are", "as", "between", "both", "by", "choose", "compare",
            "determine", "each", "find", "for", "from", "in", "inspect", "is", "of", "on",
            "open", "or", "pick", "select", "the", "then", "to", "which", "with",
        }
        exact_quote_spans: list[tuple[int, int]] = []
        for quoted in re.finditer(r"(['\"])(.*?)\1", self.goal_text, flags=re.S):
            inner = quoted.group(2)
            if " ".join(inner.split()) == label:
                exact_quote_spans.append((quoted.start(2), quoted.end(2)))
        tokens = _label_tokens(self.goal_text)
        for start, end, char_start, char_end in _label_core_match_spans(label, self.goal_text):
            if any(qstart <= char_start and char_end <= qend for qstart, qend in exact_quote_spans):
                return True
            embedded = False
            if start > 0:
                previous = tokens[start - 1][1]
                if re.match(r"[A-Z0-9]", previous) and previous.casefold() not in stopwords:
                    embedded = True
            if end < len(tokens):
                following = tokens[end][1]
                if re.match(r"[A-Z0-9]", following) and following.casefold() not in stopwords:
                    embedded = True
            if not embedded:
                return True
        return False

    def _valid_goal_label_if(self, node: ast.AST) -> bool:
        if isinstance(node, ast.IfExp) and self._grounded_conditional_tree(node):
            return True
        if _dict_dispatch_parts(node) is not None:
            return self._dict_dispatch_shape(node) == "G"
        if not isinstance(node, ast.IfExp):
            return False
        cache_key = id(node)
        if cache_key in self._valid_goal_label_if_cache:
            return self._valid_goal_label_if_cache[cache_key]
        result = self._validate_goal_label_if_uncached(node)
        self._valid_goal_label_if_cache[cache_key] = result
        return result

    def _validate_goal_label_if_uncached(self, node: ast.IfExp) -> bool:
        branches = [node.body, node.orelse]
        labels: list[str] = []
        for branch in branches:
            if not isinstance(branch, ast.Constant) or not isinstance(branch.value, str) or not branch.value.strip():
                return False
            labels.append(branch.value.strip())
        if len(set(labels)) != len(labels):
            return False
        for label in labels:
            # Labels must occur as whole normalized phrases in the goal.  Binding to
            # the compared records below is what excludes partial candidates such as "Tea" for "Black Tea"
            # when "Tea" itself is not a contestant, while still permitting a legitimate Tea/Black Tea pair.
            if not self._label_has_standalone_goal_occurrence(label):
                return False
        return self._valid_label_comparison(node.test, labels)

    def _origin_paths_from_shape(self, shape: Any) -> set[str] | None:
        paths = _flatten_origin_shape(shape)
        if paths is None or self.origin_canonicalizer is None:
            return paths
        return {self.origin_canonicalizer(path) for path in paths}

    def _source_paths(self, node: ast.AST) -> set[str] | None:
        """Flatten canonical value-aware per-path origins of one expression."""
        shape = OriginEvaluator(self.input_origins, self.inputs).shape(node)
        return self._origin_paths_from_shape(shape)

    @staticmethod
    def _paths_overlap(left: set[str], right: set[str]) -> bool:
        for a in left:
            for b in right:
                if a == b or a.startswith(b + ".") or b.startswith(a + "."):
                    return True
        return False

    def _operand_binds_label(self, operand: ast.AST, label: str, peer_operand: ast.AST | None = None,
                             contestant_labels: frozenset[str] | None = None) -> bool:
        if self.label_binding is None:
            return False
        paths = self._source_paths(operand)
        if paths is None or not paths:
            return False
        peer_paths = self._source_paths(peer_operand) if peer_operand is not None else None
        if peer_operand is not None and (peer_paths is None or not peer_paths):
            return False
        try:
            return bool(self.label_binding(
                frozenset(paths), label,
                frozenset(peer_paths) if peer_paths is not None else None,
                contestant_labels,
            ))
        except Exception:  # noqa: BLE001 - label evidence fails closed
            return False

    @staticmethod
    def _flip_direction(direction: str) -> str:
        return "min" if direction == "max" else "max"

    def _requested_order_directions(self) -> tuple[set[str], bool, bool]:
        """Return ``(directions, explicit, unresolved)`` extracted from the goal text."""
        goal = self.goal_text.casefold()
        directions: set[str] = set()
        explicit = False
        unresolved = False
        masked = goal

        def blank(match: re.Match[str]) -> None:
            nonlocal masked
            masked = masked[:match.start()] + " " * (match.end() - match.start()) + masked[match.end():]

        def add_specific(pattern: re.Pattern[str], base_direction: str) -> None:
            nonlocal explicit
            for match in pattern.finditer(goal):
                explicit = True
                direction = base_direction
                modifier = (match.group(1) or "").casefold()
                if modifier in {"less", "least"}:
                    direction = self._flip_direction(direction)
                directions.add(direction)
                blank(match)

        # Specific inverse/direct meanings win over the bare modifier: "more affordable" means the
        # minimum price, while "more expensive" means the maximum.
        add_specific(_COST_MIN_ORDER_RE, "min")
        add_specific(_COST_MAX_ORDER_RE, "max")
        add_specific(_TIME_MIN_ORDER_RE, "min")
        add_specific(_TIME_MAX_ORDER_RE, "max")

        if _UNRESOLVED_ORDER_RE.search(masked):
            explicit = True
            unresolved = True

        for pattern, direction in ((_MAX_ORDER_RE, "max"), (_MIN_ORDER_RE, "min")):
            for match in pattern.finditer(masked):
                explicit = True
                directions.add(direction)
                blank(match)

        for match in _MORE_ORDER_RE.finditer(masked):
            explicit = True
            directions.add("max" if match.group(0).casefold() in {"more", "most"} else "min")
            blank(match)

        return directions, explicit, unresolved

    def _requested_order_direction(self) -> str | None:
        """The extremum requested by the goal, or ``unresolved`` for an unknown comparison.

        Inverse-cost and temporal words carry their own polarity (``more affordable`` is a minimum,
        while ``more expensive`` is a maximum).  Other ``more``/``less`` phrases select a maximum or
        minimum of their stated metric.  Judgment words such as ``better`` do not state which metric
        or ordering to use, so label evidence fails closed rather than guessing.
        """
        directions, explicit, unresolved = self._requested_order_directions()
        if unresolved or len(directions) > 1:
            return "unresolved" if explicit else None
        if len(directions) == 1:
            return next(iter(directions))
        return None

    def _requested_full_order_direction(self) -> str | None:
        """``min`` for an ascending whole-list order, ``max`` for descending, else None (absent or both)."""
        goal = self.goal_text
        masked = _DESC_FULL_ORDER_RE.sub(" ", goal)
        desc = masked != goal
        asc = bool(_ASC_FULL_ORDER_RE.search(masked))
        if desc == asc:
            return None
        return "max" if desc else "min"

    def _valid_label_comparison(self, node: ast.AST, labels: list[str]) -> bool:
        return self._valid_contestant_comparison(node, labels)

    def _valid_contestant_comparison(self, node: ast.AST, labels: list[str]) -> bool:
        if not isinstance(node, ast.Compare) or len(node.ops) != 1 or len(node.comparators) != 1:
            return False
        if not isinstance(node.ops[0], (ast.Lt, ast.LtE, ast.Gt, ast.GtE)):
            return False
        left_node = node.left
        right_node = node.comparators[0]
        try:
            if ast.unparse(left_node) == ast.unparse(right_node):
                return False
            left_value = self._value(left_node)
            right_value = self._value(right_node)
        except Exception:  # noqa: BLE001
            return False
        # Equality does not select a winner for either branch, even under <=/>=.
        try:
            if left_value == right_value:
                return False
        except Exception:  # noqa: BLE001
            return False
        left_shape = self.shape(left_node)
        right_shape = self.shape(right_node)
        if not (_shape_grounded(left_shape) and _shape_grounded(right_shape)):
            return False
        left_paths = self._source_paths(left_node)
        right_paths = self._source_paths(right_node)
        if left_paths is None or right_paths is None or not left_paths or not right_paths:
            return False
        if self._paths_overlap(left_paths, right_paths):
            return False
        # Branch position alone does not identify the winner.  When the goal asks for a maximum,
        # ``"B" if a < b else "A"`` selects the right operand in the true branch; when it asks for
        # a minimum, the same operator selects the left operand directly.  If the goal states no
        # extremum, retain the conservative direct reading used for neutral "which wins" comparisons.
        direction = self._requested_order_direction()
        if direction == "unresolved":
            return False
        less_than = isinstance(node.ops[0], (ast.Lt, ast.LtE))
        inverted = ((direction == "max" and less_than)
                    or (direction == "min" and not less_than))
        body_operand = right_node if inverted else left_node
        orelse_operand = left_node if inverted else right_node
        contestants = frozenset(labels)
        return (self._operand_binds_label(body_operand, labels[0], orelse_operand, contestants)
                and self._operand_binds_label(orelse_operand, labels[1], body_operand, contestants))

    @staticmethod
    def _candidate_dict_entries(sequence_node: ast.AST) -> list[dict[str, ast.AST]] | None:
        if not isinstance(sequence_node, (ast.List, ast.Tuple)):
            return None
        entries: list[dict[str, ast.AST]] = []
        for element in sequence_node.elts:
            if not isinstance(element, ast.Dict):
                return None
            row: dict[str, ast.AST] = {}
            for key_node, value_node in zip(element.keys, element.values):
                if not isinstance(key_node, ast.Constant) or not isinstance(key_node.value, str):
                    return None
                row[key_node.value] = value_node
            entries.append(row)
        return entries

    @staticmethod
    def _alnum_token_sequence(text: str) -> tuple[str, ...]:
        return tuple(
            component
            for piece in re.findall(r"[A-Za-z]+|[0-9]+", text.casefold())
            for component in _normalized_alnum_token(piece)
        )

    @classmethod
    def _token_sequence_contains(cls, text: str, needle_text: str) -> bool:
        haystack = cls._alnum_token_sequence(text)
        needle = cls._alnum_token_sequence(needle_text)
        if not needle or len(needle) > len(haystack):
            return False
        return any(haystack[index:index + len(needle)] == needle for index in range(len(haystack) - len(needle) + 1))

    @classmethod
    def _origin_path_has_token_sequence(cls, path: str, text: str) -> bool:
        return any(cls._token_sequence_contains(part, text) for part in reversed(str(path).split(".")))

    @staticmethod
    def _single_source_path(node: ast.AST, source_paths) -> str | None:
        paths = source_paths(node)
        if not paths or len(paths) != 1:
            return None
        return next(iter(paths))

    def _interval_label_binds_key(self, label: str, key_node: ast.AST, key_paths: set[str]) -> bool:
        """Bind ``A_to_B`` to a date difference measuring exactly A then B.

        The DSL computes a forward A→B span as ``date_diff_days(B, A)``.  Both
        endpoints must be single, distinct leaf-field origins and their union
        must be the whole comparison-key origin; extra measured inputs cannot
        borrow the interval label.
        """
        match = re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9._-]*)_to_([A-Za-z0-9][A-Za-z0-9._-]*)", label.strip())
        if match is None or not isinstance(key_node, ast.Call) or key_node.keywords:
            return False
        if not (isinstance(key_node.func, ast.Name) and key_node.func.id in {"date_diff_days", "days_between"}):
            return False
        if len(key_node.args) != 2:
            return False

        def endpoint(node: ast.AST) -> ast.AST:
            while (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                   and node.func.id in {"date_iso", "parse_date", "fromisoformat", "strptime"}
                   and node.args):
                node = node.args[0]
            return node

        start_label, end_label = match.groups()
        start_node = endpoint(key_node.args[1])
        end_node = endpoint(key_node.args[0])
        start_path = self._single_source_path(start_node, self._source_paths)
        end_path = self._single_source_path(end_node, self._source_paths)
        if start_path is None or end_path is None or start_path == end_path:
            return False
        if set(key_paths) != {start_path, end_path}:
            return False
        return (self._origin_path_has_token_sequence(start_path, start_label)
                and self._origin_path_has_token_sequence(end_path, end_label))

    def _equality_filter_label_binds_key(self, label: str, key_node: ast.AST, key_paths: set[str]) -> bool:
        """Bind a literal label to the unique ``==`` row feeding this candidate key."""
        node = key_node
        while isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id not in {"size_bytes", "int", "float", "str", "abs", "round",
                                    "date_iso", "parse_date", "fromisoformat", "strptime"}:
                break
            if not node.args:
                return False
            extra_nodes = list(node.args[1:]) + [keyword.value for keyword in node.keywords]
            if not all(isinstance(extra, ast.Constant) for extra in extra_nodes):
                return False
            node = node.args[0]
        if not (isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant)
                and isinstance(node.slice.value, str)):
            return False
        first_call = node.value
        if not (isinstance(first_call, ast.Call) and isinstance(first_call.func, ast.Name)
                and first_call.func.id == "first" and len(first_call.args) == 1 and not first_call.keywords):
            return False
        where_call = first_call.args[0]
        if not (isinstance(where_call, ast.Call) and isinstance(where_call.func, ast.Name)
                and where_call.func.id == "where" and len(where_call.args) == 4 and not where_call.keywords):
            return False
        rows_node, path_node, op_node, wanted_node = where_call.args
        if not (isinstance(path_node, ast.Constant) and isinstance(path_node.value, str)
                and isinstance(op_node, ast.Constant) and op_node.value == "=="
                and isinstance(wanted_node, ast.Constant) and wanted_node.value == label):
            return False
        try:
            rows = self._value(rows_node)
            field = path_node.value
        except Exception:  # noqa: BLE001 - unprovable rows fail closed
            return False
        if not isinstance(rows, (list, tuple)):
            return False
        matches: list[int] = []
        for index, row in enumerate(rows):
            try:
                value = _path_value(row, field)
            except Exception:  # noqa: BLE001 - a missing field is not a match
                continue
            if isinstance(value, str) and value == label:
                matches.append(index)
        if len(matches) != 1:
            return False
        rows_origin = OriginEvaluator(self.input_origins, self.inputs).shape(rows_node)
        element_origins = _origin_elements(rows_origin, rows)
        index = matches[0]
        if index >= len(element_origins):
            return False
        row_paths = self._origin_paths_from_shape(element_origins[index])
        if not row_paths:
            return False
        return any(self._paths_overlap({key_path}, {row_path}) for key_path in key_paths for row_path in row_paths)

    def _structural_candidate_label_bindings(self, sequence_node: ast.AST, seq_value: list | tuple,
                                             key_parts: list[str], key_paths: list[set[str]],
                                             labels_by_element: list[list[str]]) -> set[tuple[int, str]]:
        """Planner labels provably bound by the candidate's own key expression."""
        entries = self._candidate_dict_entries(sequence_node)
        if entries is None or len(entries) != len(seq_value) or len(key_parts) != 1:
            return set()
        all_labels = [label for labels in labels_by_element for label in labels]
        if len(all_labels) != len(set(all_labels)):
            return set()
        if any(not self._label_has_standalone_goal_occurrence(label) for label in all_labels):
            return set()
        bound: set[tuple[int, str]] = set()
        key_field = key_parts[0]
        for index, labels in enumerate(labels_by_element):
            if not labels:
                continue
            key_node = entries[index].get(key_field)
            if key_node is None:
                return set()
            literal_nodes = [
                value_node for field, value_node in entries[index].items()
                if field != key_field and isinstance(value_node, ast.Constant)
                and isinstance(value_node.value, str) and value_node.value in labels
            ]
            if len(literal_nodes) != len(labels):
                return set()
            for label in labels:
                if (self._interval_label_binds_key(label, key_node, key_paths[index])
                        or self._equality_filter_label_binds_key(label, key_node, key_paths[index])):
                    bound.add((index, label))
        return bound

    def _sorted_selection_direction(self, node: ast.Call) -> str | None:
        reverse_node = node.args[2] if len(node.args) > 2 else None
        for keyword in node.keywords:
            if keyword.arg == "reverse":
                reverse_node = keyword.value
        if reverse_node is None:
            return "min"
        if not isinstance(reverse_node, ast.Constant) or not isinstance(reverse_node.value, bool):
            return None
        return "max" if reverse_node.value else "min"

    def _selection_candidate_labels_valid(self, sequence_node: ast.AST, name: str, seq_shape: list[Any],
                                          seq_value: list | tuple, key_parts: list[str], call_node: ast.Call,
                                          full_order: bool = False) -> bool:
        """Validate planner-written contestant labels promoted by a min/max selection.

        Grounded keys establish that the comparison was measured, but they do not by themselves
        establish that a planner-written name belongs to the same candidate.  Such a label is
        promoted only when the goal requests this selection direction, every candidate key has
        disjoint receipt origins, the extremum is unique, and the label-binding evidence associates
        each contestant label with its own candidate's key rather than a peer's.
        """
        labels_by_element = [
            _goal_label_leaf_values(item_shape, item_value)
            for item_shape, item_value in zip(seq_shape, seq_value)
        ]
        contestants = frozenset(label for labels in labels_by_element for label in labels)
        if not contestants:
            return True
        directions, _explicit, unresolved = self._requested_order_directions()
        if name in ("min", "max"):
            direction = name
        elif name == "sorted":
            direction = self._sorted_selection_direction(call_node)
        else:
            direction = None
        if full_order:
            # A whole sorted list is only as trustworthy as its direction: the goal must ask for exactly this one.
            if name != "sorted" or direction is None or direction != self._requested_full_order_direction():
                return False
        elif direction is None or unresolved or direction not in directions:
            return False
        if len(seq_value) < 2 or len(contestants) < 2:
            return False

        sequence_origin = OriginEvaluator(self.input_origins, self.inputs).shape(sequence_node)
        element_origins = _origin_elements(sequence_origin, seq_value)
        if len(element_origins) != len(seq_value):
            return False
        key_paths: list[set[str]] = []
        key_values = []
        key_path = ".".join(key_parts)
        for element_origin, item in zip(element_origins, seq_value):
            paths = self._origin_paths_from_shape(_origin_shape_at(element_origin, key_parts))
            if not paths:
                return False
            key_paths.append(paths)
            try:
                key_values.append(_path_value(item, key_path))
            except Exception:  # noqa: BLE001 - a missing comparison key cannot validate labels
                return False
        structural_bindings = self._structural_candidate_label_bindings(
            sequence_node, seq_value, key_parts, key_paths, labels_by_element,
        )
        all_labels_structural = all(
            (index, label) in structural_bindings
            for index, labels in enumerate(labels_by_element)
            for label in labels
        )
        if not all_labels_structural:
            for left_index, left in enumerate(key_paths):
                for right in key_paths[left_index + 1:]:
                    if self._paths_overlap(left, right):
                        return False
        try:
            winning_key = min(key_values) if direction == "min" else max(key_values)
        except Exception:  # noqa: BLE001 - the ordering cannot validate labels
            return False
        winning_count = 0
        for value in key_values:
            try:
                if bool(value == winning_key):
                    winning_count += 1
            except Exception:  # noqa: BLE001 - incomparable key values cannot validate labels
                return False
        if winning_count != 1:
            return False
        if full_order:
            # Every position is a selection: ties would leave the planner's literal order in place.
            for left_index, left_value in enumerate(key_values):
                for right_value in key_values[left_index + 1:]:
                    try:
                        if bool(left_value == right_value):
                            return False
                    except Exception:  # noqa: BLE001
                        return False

        for index, labels in enumerate(labels_by_element):
            if not labels:
                continue
            peer_paths = set()
            for peer_index, paths in enumerate(key_paths):
                if peer_index != index:
                    peer_paths.update(paths)
            for label in labels:
                bound = (index, label) in structural_bindings
                if not bound:
                    if self.label_binding is None:
                        return False
                    try:
                        bound = bool(self.label_binding(
                            frozenset(key_paths[index]), label, frozenset(peer_paths), contestants,
                        ))
                    except Exception:  # noqa: BLE001 - label evidence fails closed
                        return False
                if not bound:
                    return False
        return True

    def _binop_shape(self, node: ast.BinOp) -> Any:
        """Arithmetic derives; sequence concatenation keeps each element's own provenance.

        ``grounded_rows + [literal]`` is a list whose last element is a planner constant, so a later
        selection that lands on it is not grounded. Any other sequence operator (repetition, or an
        operand whose value cannot be evaluated) is grounded only when every element is.
        """
        left, right = self.shape(node.left), self.shape(node.right)
        try:
            left_value, right_value = self._value(node.left), self._value(node.right)
        except Exception:  # noqa: BLE001 - unknown operand values: fail closed for any container
            return _all_of([left, right])
        sequences = (list, tuple)
        if not isinstance(left_value, sequences) and not isinstance(right_value, sequences):
            if isinstance(node.op, ast.Add) and isinstance(left_value, str) and isinstance(right_value, str):
                # Short connector literals (e.g. "_to_") can substring-match goal text and receive shape "L";
                # when not a standalone goal contestant label, treat them like f-string constant separators ("C").
                if (left == "L" and isinstance(node.left, ast.Constant)
                        and not self._label_has_standalone_goal_occurrence(left_value.strip())):
                    left = "C"
                if (right == "L" and isinstance(node.right, ast.Constant)
                        and not self._label_has_standalone_goal_occurrence(right_value.strip())):
                    right = "C"
            return _derive([left, right])
        if isinstance(node.op, ast.Add) and isinstance(left_value, sequences) and isinstance(right_value, sequences):
            return _element_shapes(left, left_value) + _element_shapes(right, right_value)
        return _all_of([left, right])

    def _parameter_shape(self, node: ast.AST) -> Any:
        shape = self.shape(node)
        return "C" if shape == "L" else shape

    def _replace_shape(self, receiver_node: ast.AST, old_node: ast.AST, new_node: ast.AST,
                       count_node: ast.AST | None, parameter_nodes: list[ast.AST],
                       func_inputs: list[Any]) -> Any:
        receiver_shape = self.shape(receiver_node)
        old_shape = self.shape(old_node)
        new_shape = self.shape(new_node)
        try:
            text = self._value(receiver_node)
            old = self._value(old_node)
            new = self._value(new_node)
            count = self._value(count_node) if count_node is not None else -1
            result = replace(text, old, new, count)
        except Exception:  # noqa: BLE001 - replacement behavior cannot be proven
            return "U"
        if result == text:
            return receiver_shape
        if (_date_separator_swap(text, old, new) and _shape_grounded(receiver_shape)
                and all(_derive([shape]) != "U" for shape in (old_shape, new_shape))):
            # 2023/09/19 -> 2023-09-19 rewrites only the separators of a numeric date: every digit is page data.
            return receiver_shape
        params = []
        if count_node is not None:
            params.append(self._parameter_shape(count_node))
        params.extend(self._parameter_shape(parameter) for parameter in parameter_nodes)
        params.extend(func_inputs)
        if any(_derive([param]) == "U" for param in params):
            return "U"
        if not _shape_grounded(receiver_shape):
            return "U"
        if _whitespace_normalizing_replacement(old, new):
            if any(_derive([shape]) == "U" for shape in (old_shape, new_shape)):
                return "U"
            return receiver_shape
        if new != "" and not _shape_grounded(new_shape):
            parameter_shapes = [old_shape, new_shape]
            if (_ordinal_suffix_normalizing_replacement(text, old, new, count)
                    and all(_derive([shape]) != "U" for shape in parameter_shapes)):
                return receiver_shape
            return "U"
        data_shapes = [receiver_shape, old_shape, new_shape]
        return _derive(data_shapes)

    def _lazy_child(self, placeholder: str, item: Any, item_shape: Any, item_origin: Any) -> "ProvenanceEvaluator":
        names = dict(self.names)
        names[placeholder] = item_shape
        inputs = dict(self.inputs)
        inputs[placeholder] = item
        input_origins = dict(self.input_origins)
        input_origins[placeholder] = item_origin
        kwargs: dict[str, Any] = {}
        if hasattr(self, "_container_inputs"):
            kwargs["container_inputs"] = self._container_inputs
        return type(self)(
            names,
            inputs,
            goal_text=self.goal_text,
            input_origins=input_origins,
            label_binding=self.label_binding,
            origin_canonicalizer=self.origin_canonicalizer,
            inherit_grounded_literals=self.inherit_grounded_literals,
            **kwargs,
        )

    def _lazy_shape(self, node: ast.Call) -> Any:
        try:
            parts = _lazy_call_parts(node)
        except ComputeError:
            return "U"
        if parts is None:
            return "U"
        name, sequence_node, placeholder, templates = parts
        template = templates[0]
        try:
            sequence = self._value(sequence_node)
        except Exception:  # noqa: BLE001 - lazy input behavior cannot be proven
            return "U"
        if not isinstance(sequence, (list, tuple)) or len(sequence) > _MAX_ITEMS:
            return "U"
        sequence_shape = self.shape(sequence_node)
        element_shapes = _element_shapes(sequence_shape, sequence)
        if len(element_shapes) != len(sequence):
            return "U"
        sequence_origin = OriginEvaluator(self.input_origins, self.inputs).shape(sequence_node)
        element_origins = _origin_elements(sequence_origin, sequence)
        if len(element_origins) != len(sequence):
            return "U"
        children = [
            self._lazy_child(placeholder, item, item_shape, item_origin)
            for item, item_shape, item_origin in zip(sequence, element_shapes, element_origins)
        ]

        if name == "map":
            return [child.shape(template) for child in children]

        if name == "filter":
            selected = []
            for child, item_shape in zip(children, element_shapes):
                try:
                    keep = bool(child._value(template))
                except Exception:  # noqa: BLE001 - predicate behavior cannot be proven
                    return "U"
                predicate_shape = child.shape(template)
                if _shape_leaf_state(predicate_shape) == "U":
                    return "U"
                if keep:
                    selected.append(item_shape)
            if not selected:
                return _all_of([sequence_shape])
            return selected

        if name == "sum_by":
            if not children:
                return _all_of([sequence_shape])
            return _all_of([child.shape(template) for child in children])

        if name == "count_by":
            key_shapes = []
            keys = []
            for child in children:
                try:
                    key = child._value(template)
                except Exception:  # noqa: BLE001 - key behavior cannot be proven
                    return "U"
                if not isinstance(key, str):
                    return "U"
                keys.append(key)
                key_shapes.append(child.shape(template))
            if not children:
                return _all_of([sequence_shape])
            count_shape = _all_of(key_shapes)
            return {key: count_shape for key in dict.fromkeys(keys)}

        if name == "dict_by":
            value_template = templates[1]
            if not children:
                return _all_of([sequence_shape])
            grouped: dict[str, Any] = {}
            for child in children:
                try:
                    key = child._value(template)
                except Exception:  # noqa: BLE001 - key behavior cannot be proven
                    return "U"
                if not isinstance(key, str) or key in grouped:
                    return "U"
                grouped[key] = _all_of([child.shape(template), child.shape(value_template)])
            return grouped
        return "U"

    def _call_shape(self, node: ast.Call) -> Any:
        """Per-helper provenance: a selection is its selected element's; an aggregate needs grounded data."""
        if isinstance(node.func, ast.Name):
            name = node.func.id
            func_inputs: list[Any] = []
        elif isinstance(node.func, ast.Attribute) and node.func.attr == "join":
            name = "join"  # "sep".join(values): the separator is a parameter
            func_inputs = [self.shape(node.func.value)]
        else:
            name = ""
            func_inputs = [self.shape(node.func)]
        if name in _LAZY_FUNCTION_NAMES:
            return self._lazy_shape(node)
        args = list(node.args)
        keyword_nodes = [(kw.arg, kw.value) for kw in node.keywords]
        keywords = [value for _name, value in keyword_nodes]
        if isinstance(node.func, ast.Attribute) and node.func.attr == "replace":
            if len(args) < 2:
                return "U"
            return self._replace_shape(
                node.func.value, args[0], args[1], args[2] if len(args) > 2 else None,
                args[3:] + keywords, func_inputs,
            )
        if name == "replace" and args:
            if len(args) < 3:
                return "U"
            return self._replace_shape(
                args[0], args[1], args[2], args[3] if len(args) > 3 else None,
                args[4:] + keywords, func_inputs,
            )
        if name == "where" and len(args) == 4 and not keywords and not func_inputs:
            membership = self._where_membership_shape(args)
            if membership is not None:
                return membership
            return self._where_shape(node, args)
        if name == "get" and args:
            return self._get_shape(node, args)
        if name in ("any", "all") and args:
            return self._any_all_shape(node, args)
        if name == "zip":
            return self._zip_shape(node)
        if name == "enumerate" and args:
            return self._enumerate_shape(node, args)
        if name in _TRANSFORM_HELPERS and args:
            return self._transform_shape(node, name, args, keywords, func_inputs)
        if name in _SELECTOR_HELPERS and args:
            variadic_values = self._variadic_minmax_values(name, args)
            if variadic_values is not None:
                params = [self._parameter_shape(a) for a in keywords] + func_inputs
                if any(_derive([p]) == "U" for p in params):
                    return "U"
                return self._variadic_selection_shape(node, args, variadic_values)
            # first(values, default): the default is a candidate result, not a parameter.
            n_candidates = 2 if name == "first" else 1
            params = [self._parameter_shape(a) for a in args[n_candidates:] + keywords] + func_inputs
            if any(_derive([p]) == "U" for p in params):
                return "U"
            return self._selection_shape(node, name, args[:n_candidates])
        if name in _AGGREGATE_HELPERS and args:
            if name == "sum":
                return self._sum_shape(args, keyword_nodes, func_inputs)
            if name == "len" and len(args) == 1 and not keywords and not func_inputs and isinstance(args[0], ast.Dict):
                if args[0].keys and all(key is not None for key in args[0].keys):
                    key_shapes = [self.shape(key) for key in args[0].keys]
                    return "G" if all(_shape_grounded(s) for s in key_shapes) else _all_of(key_shapes)
            if name == "len":
                return self._len_shape(node, args)
            if name == "join" and isinstance(node.func, ast.Name) and len(args) == 2:
                try:
                    if isinstance(self._value(args[0]), str) and isinstance(self._value(args[1]), (list, tuple)):
                        args = [args[1], args[0]]
                except Exception:  # noqa: BLE001
                    pass
            params = [self._parameter_shape(a) for a in args[1:] + keywords] + func_inputs
            if any(_derive([p]) == "U" for p in params):
                return "U"
            return _all_of([self.shape(args[0])])
        # Unknown helper (or no arguments): grounded only if every input is.
        return _all_of([self.shape(a) for a in args + keywords] + func_inputs)

    @staticmethod
    def _keyword_node(node: ast.Call, name: str) -> ast.expr | None:
        for keyword in node.keywords:
            if keyword.arg == name:
                return keyword.value
        return None

    def _get_shape(self, node: ast.Call, args: list[ast.expr]) -> Any:
        if len(args) < 2 or len(args) > 3:
            return "U"
        if _derive([self._parameter_shape(args[1])]) == "U":
            return "U"
        default_node = args[2] if len(args) > 2 else self._keyword_node(node, "default")
        if len(args) > 2 and self._keyword_node(node, "default") is not None:
            return "U"
        obj_shape = self.shape(args[0])
        try:
            obj_value = self._value(args[0])
            path = self._value(args[1])
            if obj_value is None:
                found = False
                parts = []
            else:
                _value, found = _path_value_or_default(obj_value, path, None)
                parts = _path_parts(obj_value, path) if found else []
            default_value = self._value(default_node) if default_node is not None else None
        except Exception:  # noqa: BLE001 - unknown path/existence: provenance fails closed
            return "U"
        if found:
            return _shape_at(obj_shape, parts)
        if default_value is None and _shape_grounded(obj_shape):
            return _derive([obj_shape])
        if default_node is None:
            return "C"
        return self.shape(default_node)

    def _len_shape(self, node: ast.Call, args: list[ast.expr]) -> Any:
        """Provenance of len(): element presence, not the content of every element field."""
        if len(args) != 1 or node.keywords:
            return "U"
        shape = self.shape(args[0])
        try:
            value = self._value(args[0])
        except Exception:  # noqa: BLE001
            return "U"
        if not isinstance(value, (list, tuple)) or not isinstance(shape, list) or len(shape) != len(value):
            return _all_of([shape])
        if not value:
            return _all_of([shape])
        element_states = []
        for element_shape in shape:
            leaves = list(_shape_leaves(element_shape))
            if any(leaf == "G" for leaf in leaves):
                element_states.append("G")
            elif leaves and all(leaf == "C" for leaf in leaves):
                element_states.append("C")
            elif not leaves:
                element_states.append("C")
            else:
                element_states.append("U")
        if all(state == "G" for state in element_states):
            # Counting rows is cardinality evidence.  When element provenance is structured,
            # require every row to carry at least one receipt origin no other row carries;
            # otherwise duplicating one grounded row could fabricate a larger count.
            try:
                scalar_types = (str, int, float, bool)
                if all(not isinstance(element_shape, (dict, list)) and _shape_grounded(element_shape)
                       and isinstance(item, scalar_types) for element_shape, item in zip(shape, value)):
                    independent_values = len(set(value)) == len(value)
                else:
                    independent_values = False
                if not independent_values and all(isinstance(element_shape, dict) and isinstance(item, dict)
                                                    for element_shape, item in zip(shape, value)):
                    common_keys = set(shape[0])
                    for element_shape in shape[1:]:
                        common_keys.intersection_update(element_shape)
                    for key in sorted(common_keys):
                        if not all(_shape_grounded(element_shape.get(key)) for element_shape in shape):
                            continue
                        key_values = [item.get(key) for item in value]
                        if all(isinstance(item, scalar_types) for item in key_values) and len(set(key_values)) == len(key_values):
                            independent_values = True
                            break

                if not independent_values:
                    sequence_origin = OriginEvaluator(self.input_origins, self.inputs).shape(args[0])
                    element_origins = _origin_elements(sequence_origin, value)
                    flattened = [_flatten_origin_shape(origin) for origin in element_origins]
                    if len(flattened) != len(value) or any(flat is None or not flat for flat in flattened):
                        return "U"
                    origin_use_counts: dict[str, int] = {}
                    for flat in flattened:
                        for path in flat:
                            origin_use_counts[path] = origin_use_counts.get(path, 0) + 1
                    independent_origins = all(
                        any(origin_use_counts[path] == 1 for path in flat) for flat in flattened
                    )
                    if not independent_origins:
                        return "U"
            except Exception:  # noqa: BLE001 - unknown cardinality provenance fails closed
                return "U"
            return "G"
        if all(state == "C" for state in element_states):
            return "C"
        return "U"

    def _any_all_shape(self, node: ast.Call, args: list[ast.expr]) -> Any:
        if len(args) != 1 or node.keywords:
            return "U"
        try:
            values = self._value(args[0])
            result = self._value(node)
        except Exception:  # noqa: BLE001
            return "U"
        if not isinstance(values, (list, tuple)) or not isinstance(result, bool):
            return "U"
        elements = _element_shapes(self.shape(args[0]), values)
        if len(elements) != len(values):
            return "U"
        if not values:
            return "C"
        states = [_shape_leaf_state(shape) for shape in elements]
        truthy = [bool(value) for value in values]
        name = node.func.id if isinstance(node.func, ast.Name) else ""
        witnesses = [index for index, yes in enumerate(truthy) if yes] if result else [
            index for index, yes in enumerate(truthy) if not yes]
        if (name == "any" and result) or (name == "all" and not result):
            if any(states[index] == "G" for index in witnesses):
                return "G"
            return "C" if all(state == "C" for state in states) else "U"
        if all(state == "G" for state in states):
            return "G"
        return "C" if all(state == "C" for state in states) else "U"

    def _zip_inputs(self, node: ast.Call) -> list[tuple[Any, Any]] | None:
        inputs: list[tuple[Any, Any]] = []
        for arg in node.args:
            if isinstance(arg, ast.Starred):
                try:
                    expanded = self._value(arg.value)
                except Exception:  # noqa: BLE001
                    return None
                if not isinstance(expanded, (list, tuple)):
                    return None
                shape = self.shape(arg.value)
                shapes = _element_shapes(shape, expanded) if isinstance(expanded, (list, tuple)) else []
                if len(shapes) != len(expanded):
                    return None
                for value, item_shape in zip(expanded, shapes):
                    inputs.append((value, item_shape))
            else:
                try:
                    value = self._value(arg)
                except Exception:  # noqa: BLE001
                    return None
                inputs.append((value, self.shape(arg)))
        return inputs

    def _zip_shape(self, node: ast.Call) -> Any:
        inputs = self._zip_inputs(node)
        if inputs is None:
            return "U"
        if not inputs:
            return []
        sequences = []
        for value, shape in inputs:
            if not isinstance(value, (list, tuple)):
                return "U"
            sequences.append((value, _element_shapes(shape, value)))
        width = min(len(value) for value, _shapes in sequences)
        if len(sequences) * width > MAX_TOTAL_CELLS:
            return "U"
        out = []
        for index in range(width):
            row = []
            for value, shapes in sequences:
                row.append(shapes[index] if index < len(shapes) else "U")
            out.append(row)
        return out

    def _enumerate_shape(self, node: ast.Call, args: list[ast.expr]) -> Any:
        if not args:
            return "U"
        start_node = args[1] if len(args) > 1 else self._keyword_node(node, "start")
        if len(args) > 1 and self._keyword_node(node, "start") is not None:
            return "U"
        start_shape = self._parameter_shape(start_node) if start_node is not None else "C"
        if _derive([start_shape]) == "U":
            return "U"
        try:
            values = self._value(args[0])
            result = self._value(node)
        except Exception:  # noqa: BLE001
            return "U"
        if not isinstance(values, (list, tuple)) or not isinstance(result, list):
            return "U"
        elements = _element_shapes(self.shape(args[0]), values)
        if len(elements) != len(result) or len(result) * 2 > MAX_TOTAL_CELLS:
            return "U"
        index_shape = _derive([start_shape])
        out = []
        for element in elements:
            out.append([index_shape, element])
        return out

    def _transform_shape(self, node: ast.Call, name: str, args: list[ast.expr],
                         keywords: list[ast.expr], func_inputs: list[Any]) -> Any:
        data_count = 2 if name in {"date_diff_days", "days_between"} else 1
        if len(args) < data_count:
            return "U"
        params = [self._parameter_shape(a) for a in args[data_count:] + keywords] + func_inputs
        if any(_derive([p]) == "U" for p in params):
            return "U"
        data_shape = _derive([self.shape(a) for a in args[:data_count]])
        if name != "split":
            return data_shape
        try:
            result = self._value(node)
        except Exception:  # noqa: BLE001
            return "U"
        if not isinstance(result, list):
            return "U"
        return [data_shape] * len(result)

    def _where_shape(self, node: ast.Call, args: list[ast.expr]) -> Any:
        """Value-aware provenance of an eager where() selection.

        Rows rejected by the predicate no longer taint the rows that are actually returned.
        The predicate parameters still participate fail-closed: an unknown comparison value
        makes the selection itself unprovable, while planner constants remain parameters.
        """
        if len(args) != 4:
            return "U"
        parameter_shapes = [self._parameter_shape(arg) for arg in args[1:]]
        if any(_derive([shape]) == "U" for shape in parameter_shapes):
            return "U"
        seq_shape = self.shape(args[0])
        try:
            rows = self._value(args[0])
            result = self._value(node)
        except Exception:  # noqa: BLE001 - selection behavior cannot be proven
            return "U"
        if not isinstance(rows, (list, tuple)) or not isinstance(result, list):
            return "U"
        try:
            path = self._value(args[1])
            elements = _element_shapes(seq_shape, rows)
            if len(elements) != len(rows):
                return "U"
            for row, element_shape in zip(rows, elements):
                field_shape = _shape_at(element_shape, _path_parts(row, path))
                if _shape_leaf_state(field_shape) == "U":
                    return "U"
        except Exception:  # noqa: BLE001 - predicate field provenance cannot be established
            return "U"
        return _selected_element_provenance_shapes(seq_shape, rows, result)

    def _where_membership_shape(self, args: list[ast.expr]) -> Any:
        """Provenance of where(rows, path, 'in', [goal strings]), or None when it is not that form.

        The listed strings are planner parameters (usually goal names). The selection is grounded only when, on the
        verified rows, every listed value matches exactly one row: a missing name would otherwise silently shrink a
        sum or count, and a duplicated row would double it.
        """
        op, wanted_node = args[2], args[3]
        if not (isinstance(op, ast.Constant) and op.value == "in" and isinstance(wanted_node, (ast.List, ast.Tuple))):
            return None
        if not wanted_node.elts:
            return "U"  # an empty membership list selects nothing: never page evidence
        if not all(isinstance(e, ast.Constant) and isinstance(e.value, str) and e.value for e in wanted_node.elts):
            return None
        if _derive([self._parameter_shape(args[1])]) == "U":
            return "U"
        wanted = [e.value for e in wanted_node.elts]
        if len(set(wanted)) != len(wanted):
            return "U"
        try:
            rows = self._value(args[0])
            path = self._value(args[1])
            for value in wanted:
                if len(where(rows, path, "==", value)) != 1:
                    return "U"
            selected = where(rows, path, "in", wanted)
            row_shape = self.shape(args[0])
            elements = _element_shapes(row_shape, rows)
            if len(elements) != len(rows):
                return "U"
            for row, element_shape in zip(rows, elements):
                if _shape_leaf_state(_shape_at(element_shape, _path_parts(row, path))) == "U":
                    return "U"
        except Exception:  # noqa: BLE001 - an unprovable selection is ungrounded
            return "U"
        return _selected_element_provenance_shapes(row_shape, rows, selected)

    def _sum_shape(self, args: list[ast.expr], keyword_nodes: list[tuple[str | None, ast.expr]],
                   func_inputs: list[Any]) -> Any:
        """Provenance of sum(values, start=0, key=...).

        A zero start is the additive identity: it is a parameter and does not contribute provenance.
        A non-zero start is itself an addend wherever it appears, so it must be grounded just like every
        element.  On a verified-empty collection a zero start therefore stays grounded (the zero records
        the verified emptiness); on a planner-literal empty list it is only constant, never page evidence.
        """
        data_shape = self.shape(args[0])
        start_node = args[1] if len(args) > 1 else None
        parameter_nodes = list(args[2:] if len(args) > 1 else args[1:])
        for keyword, value in keyword_nodes:
            if keyword == "start":
                if start_node is not None:
                    return "U"  # duplicate start: evaluation will fail, so provenance fails closed
                start_node = value
            else:
                parameter_nodes.append(value)
        params = [self._parameter_shape(a) for a in parameter_nodes] + func_inputs
        if any(_derive([p]) == "U" for p in params):
            return "U"
        contributors = [data_shape]
        if start_node is not None:
            start_shape = self.shape(start_node)
            try:
                start_value = self._value(start_node)
                nonzero = bool(start_value != 0)
            except Exception:  # noqa: BLE001 - cannot prove identity: treat the initializer as contributing
                nonzero = True
            if nonzero:
                contributors.append(start_shape)
        return _all_of(contributors)

    def _selection_key_path(self, node: ast.Call, name: str) -> str | None:
        key_node = node.args[1] if name in ("min", "max", "sorted") and len(node.args) > 1 else None
        for keyword in node.keywords:
            if keyword.arg == "key":
                key_node = keyword.value
        if key_node is None:
            return None
        try:
            value = self._value(key_node)
        except Exception:  # noqa: BLE001
            return None
        return value if isinstance(value, str) and value else None

    def _variadic_minmax_values(self, name: str, args: list[ast.expr]) -> list[Any] | None:
        """Concrete candidates when min/max is used in Python's variadic scalar form."""
        if name not in ("min", "max") or len(args) < 2:
            return None
        try:
            values = [self._value(arg) for arg in args]
        except Exception:  # noqa: BLE001 - fall back to the conservative sequence path
            return None
        if len(values) == 2 and isinstance(values[0], (list, tuple)) and isinstance(values[1], str):
            return None  # historical positional-key spelling: min(rows, 'field')
        return values

    def _variadic_selection_shape(self, node: ast.Call, candidate_nodes: list[ast.expr],
                                  candidate_values: list[Any]) -> Any:
        """Attribute a variadic scalar min/max result to the argument that produced it."""
        try:
            result = self._value(node)
        except Exception:  # noqa: BLE001 - selection not attributable
            return "U"
        shapes = [self.shape(candidate) for candidate in candidate_nodes]
        matches = [shape for shape, value in zip(shapes, candidate_values) if _same_value(value, result)]
        if len(matches) == 1:
            return matches[0]
        return _all_of(matches) if matches else "U"

    def _sorted_first_selection_shape(self, sorted_node: ast.Call) -> Any | None:
        """Shape of ``first(sorted(candidates, key=...))`` as an explicit extremum."""
        if not (isinstance(sorted_node, ast.Call) and isinstance(sorted_node.func, ast.Name)
                and sorted_node.func.id == "sorted" and sorted_node.args):
            return None
        inner_node = sorted_node.args[0]
        try:
            raw_value = self._value(inner_node)
            sorted_value = self._value(sorted_node)
        except Exception:  # noqa: BLE001 - cannot attribute the extremum
            return None
        seq_shape = self.shape(inner_node)
        if (not isinstance(seq_shape, list) or not isinstance(raw_value, (list, tuple))
                or not isinstance(sorted_value, list) or len(seq_shape) != len(raw_value) or not sorted_value):
            return None
        key_path = self._selection_key_path(sorted_node, "sorted")
        key_parts = key_path.split(".") if key_path else []

        def key_grounded(item_shape: Any) -> bool:
            return bool(key_parts) and _shape_grounded(_shape_at(item_shape, key_parts))

        all_keys_grounded = bool(key_parts) and all(key_grounded(item_shape) for item_shape in seq_shape)
        labels_valid = (all_keys_grounded and self._selection_candidate_labels_valid(
            inner_node, "sorted", seq_shape, raw_value, key_parts, sorted_node,
        ))
        if not labels_valid:
            return None

        def candidate_shape(index: int) -> Any:
            shape = seq_shape[index]
            if key_grounded(shape):
                return _shape_replace_goal_labels(shape, "G")
            return shape

        first_item = sorted_value[0]
        matches = [candidate_shape(index) for index, value in enumerate(raw_value) if _same_value(value, first_item)]
        if len(matches) == 1:
            return matches[0]
        return _all_of(matches) if matches else "U"

    def _selection_shape(self, node: ast.Call, name: str, candidate_nodes: list[ast.expr]) -> Any:
        seq_shape = self.shape(candidate_nodes[0])
        default_shape = self.shape(candidate_nodes[1]) if len(candidate_nodes) > 1 else "C"
        try:
            seq_value = self._value(candidate_nodes[0])
            result = self._value(node)
        except Exception:  # noqa: BLE001 - selection not attributable: every candidate must be grounded
            return _all_of([seq_shape, default_shape] if name == "first" else [seq_shape])
        if not isinstance(seq_shape, list):
            if name == "first" and not seq_value:
                try:
                    default_value = self._value(candidate_nodes[1]) if len(candidate_nodes) > 1 else None
                except Exception:  # noqa: BLE001
                    default_value = object()
                if default_value is None or default_value == {} or default_value == []:
                    absence_shape = _all_of([seq_shape])
                    if absence_shape == "G":
                        return "G"
                return default_shape
            return _all_of([seq_shape])
        if not isinstance(seq_value, (list, tuple)) or len(seq_value) != len(seq_shape):
            return _all_of([seq_shape, default_shape] if name == "first" else [seq_shape])

        key_path = self._selection_key_path(node, name)
        key_parts = key_path.split(".") if key_path else []

        def key_grounded(item_shape: Any) -> bool:
            return bool(key_parts) and _shape_grounded(_shape_at(item_shape, key_parts))

        # A winning label is comparison provenance only when every candidate's comparison key
        # is grounded; otherwise an unmeasured candidate could have won.  Grounded keys alone do
        # not validate planner-written labels: those must also bind to their own candidate origins
        # in the requested min/max direction.
        all_keys_grounded = bool(key_parts) and all(key_grounded(item_shape) for item_shape in seq_shape)
        candidate_labels_valid = (
            all_keys_grounded
            and self._selection_candidate_labels_valid(candidate_nodes[0], name, seq_shape, seq_value, key_parts, node,
                                                       full_order=(name == "sorted"))
        )

        def candidate_shape(index: int) -> Any:
            shape = seq_shape[index]
            if all_keys_grounded and key_grounded(shape):
                if not _shape_has_goal_label(shape) or candidate_labels_valid:
                    return _shape_replace_goal_labels(shape, "G")
            return shape

        def attribute(item: Any) -> Any:
            matches = [candidate_shape(i) for i, value in enumerate(seq_value) if _same_value(value, item)]
            if len(matches) == 1:
                return matches[0]
            return _all_of(matches) if matches else "U"

        if name == "first":
            if seq_value:
                if isinstance(candidate_nodes[0], ast.Call):
                    extremum_shape = self._sorted_first_selection_shape(candidate_nodes[0])
                    if extremum_shape is not None:
                        return extremum_shape
                return seq_shape[0]
            try:
                default_value = self._value(candidate_nodes[1]) if len(candidate_nodes) > 1 else None
            except Exception:  # noqa: BLE001
                default_value = object()
            if default_value is None or default_value == {} or default_value == []:
                absence_shape = _all_of([seq_shape])
                if absence_shape == "G":
                    return "G"
            return default_shape
        if name == "sorted":
            return [attribute(item) for item in result] if isinstance(result, list) else "U"
        return attribute(result)


def _element_shapes(shape: Any, value: list | tuple) -> list[Any]:
    """Per-element provenance of a sequence value; a whole-sequence leaf covers each element."""
    if isinstance(shape, list) and len(shape) == len(value):
        return list(shape)
    if isinstance(shape, list):
        return [_all_of([shape])] * len(value)
    if isinstance(shape, dict):
        return ["U"] * len(value)
    return [shape] * len(value)


def _selected_element_provenance_shapes(shape: Any, values: list | tuple, selected: list[Any]) -> Any:
    """Attribute each selected sequence item to its original element provenance.

    Indistinguishable duplicate items cannot be attributed to just one duplicate, so their
    element shapes are combined conservatively.  An empty selection has no selected element
    whose shape can be carried; use the whole input as the conservative emptiness witness.
    """
    elements = _element_shapes(shape, values)
    if len(elements) != len(values):
        return "U"
    if not selected:
        return _all_of([shape])
    out = []
    for item in selected:
        if isinstance(item, (dict, list, tuple)):
            indexes = [i for i, value in enumerate(values) if value is item]
            if not indexes:
                indexes = [i for i, value in enumerate(values) if _same_value(value, item)]
        else:
            indexes = [i for i, value in enumerate(values) if _same_value(value, item)]
        if not indexes:
            return "U"
        matches = [elements[i] for i in indexes]
        out.append(matches[0] if len(matches) == 1 else _all_of(matches))
    if out and all(not isinstance(shape, (dict, list)) for shape in out):
        return _all_of(out)
    return out


def _same_value(a: Any, b: Any) -> bool:
    try:
        return type(a) is type(b) and a == b
    except Exception:  # noqa: BLE001
        return False


def _shape_at(shape: Any, path: list[str]) -> Any:
    cur = shape
    for part in path:
        if isinstance(cur, dict):
            if part not in cur:
                return "U"
            cur = cur[part]
        elif isinstance(cur, list):
            if not part.isdigit() or int(part) >= len(cur):
                return "U"
            cur = cur[int(part)]
        else:
            return cur  # a leaf's provenance covers every sub-path of its value
    return cur


@dataclass(frozen=True)
class ComputeAnalysis:
    """Concrete value plus per-path provenance and receipt-origin shapes for one expression."""

    value: Any
    provenance: Any
    origin_shape: Any


def _provenance_from_origin_shape(shape: Any) -> Any:
    if isinstance(shape, (set, frozenset)):
        return "G" if shape else "C"
    if isinstance(shape, dict):
        return {key: _provenance_from_origin_shape(child) for key, child in shape.items()}
    if isinstance(shape, list):
        return [_provenance_from_origin_shape(child) for child in shape]
    return "U"


_RANKING_GOAL_RE = re.compile(
    r"(?<![A-Za-z])(?:rank(?:ed|ing|s)?|ordered list|in order|descending|ascending|top[ -]\w+|"
    r"sorted|highest|lowest|largest|smallest|longest|shortest)(?![A-Za-z])", re.I)
_RANKED_KEY_RE = re.compile(
    r"(?:^|_)(?:top|rank|ranked|ranking|order|ordered|sorted|descending|ascending)(?:_|$)", re.I)
# Calls whose list result keeps its first argument's order; a sorted() anywhere down that chain orders it.
_ORDER_PRESERVING_CALLS = {"pluck", "list", "map", "filter", "where", "imap"}


def _spine_selects_without_sorting(node: ast.AST) -> bool:
    """True when an ordered list is chosen by where()/filter() (a threshold pick) and never passes sorted()."""
    if isinstance(node, ast.List):
        return any(_spine_selects_without_sorting(elt) for elt in node.elts)
    selected = False
    while True:
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id == "sorted":
                return False
            if node.func.id in _ORDER_PRESERVING_CALLS and node.args:
                selected = selected or node.func.id in {"where", "filter"}
                node = node.args[0]
                continue
            return selected
        if isinstance(node, ast.Subscript):
            node = node.value
            continue
        return selected


def _check_ranked_outputs_are_sorted(tree: ast.AST, value: Any, goal_text: str) -> None:
    """A ranked/ordered list output must be produced by sorted(): where()/filter()/map() keep page order.

    Dev v6 M2: top_three_wind_storms = pluck(where(rows, rank_key <= third_key)) returned the right three storms
    in document order (Katrina, Rita, Wilma) instead of rank order (Wilma, Rita, Katrina).
    """
    body = getattr(tree, "body", None)
    if not goal_text or not _RANKING_GOAL_RE.search(goal_text) or not isinstance(body, ast.Dict):
        return
    if not isinstance(value, dict):
        return
    for key_node, value_node in zip(body.keys, body.values):
        if not (isinstance(key_node, ast.Constant) and isinstance(key_node.value, str)):
            continue
        key = key_node.value
        if not _RANKED_KEY_RE.search(key):
            continue
        produced = value.get(key)
        if isinstance(produced, list) and len(produced) >= 2 and _spine_selects_without_sorting(value_node):
            raise ComputeError(
                f"ordered output {key!r} must be produced by sorted(...) with the goal's ranking key and direction "
                "(where/filter/map/pluck keep page order); e.g. [sorted(rows, key='k', reverse=True)[0]['name'], "
                "sorted(rows, key='k', reverse=True)[1]['name'], ...] or pluck(sorted(rows, key='k', reverse=True), 'name')")


def evaluate_with_provenance(expression: str, inputs: dict[str, Any] | None = None, *,
                             input_provenance: dict[str, Any] | None = None,
                             input_origins: dict[str, Any] | None = None,
                             goal_text: str = "",
                             label_binding: Any = None,
                             origin_canonicalizer: Any = None,
                             inherit_grounded_literals: bool = False,
                             evidence_text_for_paths: Any = None) -> ComputeAnalysis:
    """Evaluate an expression and analyze how its result depends on grounded inputs.

    ``input_provenance`` leaves use ``"G"`` for verified/receipt-derived inputs, ``"C"``
    for planner constants and ``"U"`` for unknown data.  When it is omitted, non-empty
    origin leaves imply ``"G"``, empty origin leaves imply ``"C"``, and unknown origins
    imply ``"U"``.  ``inherit_grounded_literals`` is compatibility behavior for simple
    conditional labels; the secure default grounds only control literals (``None`` and
    booleans) and candidate labels validated by ``label_binding``.
    """
    inputs = inputs or {}
    value = evaluate(expression, inputs)
    tree = parse_compute_expression(expression)
    _check_ranked_outputs_are_sorted(tree, value, goal_text)
    input_origins = input_origins or {}
    if input_provenance is None:
        input_provenance = {}
        for name in inputs:
            input_provenance[name] = _provenance_from_origin_shape(input_origins.get(name))
    provenance_evaluator = ProvenanceEvaluator(
        input_provenance,
        inputs,
        goal_text=goal_text,
        input_origins=input_origins,
        label_binding=label_binding,
        origin_canonicalizer=origin_canonicalizer,
        inherit_grounded_literals=inherit_grounded_literals,
        evidence_text_for_paths=evidence_text_for_paths,
    )
    provenance = provenance_evaluator.shape(tree)
    origin_shape = OriginEvaluator(
        input_origins,
        inputs,
        label_if_validator=provenance_evaluator._valid_grounded_choice,
    ).shape(tree)
    return ComputeAnalysis(value=value, provenance=provenance, origin_shape=origin_shape)


def _decimal_digit_bound(value: int) -> int:
    if value == 0:
        return 1
    # log10(2) ~= 0.30103; +2 covers rounding and a leading sign.
    return int(value.bit_length() * 0.30103) + 2


def _repr_bound(value: Any, depth: int = 0) -> int:
    """Upper bound for repr/str output length without constructing that output."""
    if depth > _MAX_DEPTH:
        return _MAX_TEXT + 1
    if isinstance(value, str):
        # repr/ascii escaping can expand one character to a \Uxxxxxxxx escape.
        return 10 * len(value) + 2
    if _plain_int(value):
        return _decimal_digit_bound(value) + 2
    if value is None or isinstance(value, (bool, float)):
        return len(str(value)) + 2
    if isinstance(value, (list, tuple)):
        total = 2 + (3 if isinstance(value, tuple) and len(value) == 1 else 0)
        for item in value:
            total += _repr_bound(item, depth + 1) + 2
            if total > _MAX_TEXT:
                return total
        return total
    if isinstance(value, dict):
        total = 2
        for key, item in value.items():
            total += _repr_bound(key, depth + 1) + _repr_bound(item, depth + 1) + 4
            if total > _MAX_TEXT:
                return total
        return total
    return _MAX_TEXT + 1


def _str_bound(value: Any) -> int:
    if isinstance(value, str):
        return len(value)
    return _repr_bound(value)


def _conversion_length_bound(value: Any, conversion: str, precision: int | None) -> int:
    if conversion in "sra":
        if conversion == "s":
            bound = _str_bound(value)
        elif isinstance(value, str):
            # repr/ascii can escape a non-ASCII or control character to at most a \Uxxxxxxxx form.
            bound = 10 * len(value) + 2
        else:
            bound = _repr_bound(value)
        return min(bound, precision) if precision is not None else bound
    if conversion == "c":
        return 1
    if conversion in "diouxX":
        if _plain_int(value):
            if conversion == "o":
                bound = (value.bit_length() + 2) // 3 + 4  # digits, sign and alternate-form prefix
            elif conversion in "xX":
                bound = (value.bit_length() + 3) // 4 + 4
            else:
                bound = _decimal_digit_bound(value) + 2
        else:
            bound = _str_bound(value)
        if precision is not None:
            bound = max(bound, abs(precision) + 4)
        return bound
    # Float/scientific conversions: precision can add digits after the decimal point.
    effective_precision = 6 if precision is None else abs(precision)
    return _str_bound(value) + effective_precision + 8


def _preflight_percent_format(fmt: str, right: Any) -> None:
    """Reject %-formatting whose predicted output is too large before Python allocates it."""
    if len(fmt) > _MAX_TEXT:
        raise ComputeError("format string exceeds safety size limit")
    positional = list(right) if isinstance(right, tuple) else [right]
    position = [0]

    def next_positional() -> Any:
        if position[0] >= len(positional):
            return None
        value = positional[position[0]]
        position[0] += 1
        return value

    total = 0
    i = 0
    conversions = set("diouxXeEfFgGcrsa%")
    while i < len(fmt):
        if fmt[i] != "%":
            total += 1
            i += 1
            continue
        if i + 1 < len(fmt) and fmt[i + 1] == "%":
            total += 1
            i += 2
            continue
        j = i + 1
        mapping_key = None
        if j < len(fmt) and fmt[j] == "(":
            end = fmt.find(")", j + 1)
            if end < 0:
                raise ComputeError("invalid percent-format mapping key")
            mapping_key = fmt[j + 1:end]
            j = end + 1
        while j < len(fmt) and fmt[j] in "#0- +":
            j += 1
        width = 0
        if j < len(fmt) and fmt[j] == "*":
            width_value = next_positional()
            if not _plain_int(width_value):
                raise ComputeError("percent-format width must be an integer")
            width = abs(width_value)
            j += 1
        else:
            start = j
            while j < len(fmt) and fmt[j].isdigit():
                j += 1
            if j > start:
                digits = fmt[start:j]
                if len(digits) > len(str(_MAX_TEXT)) + 1:
                    raise ComputeError("percent-format output exceeds safety size limit")
                width = int(digits)
        precision = None
        if j < len(fmt) and fmt[j] == ".":
            j += 1
            if j < len(fmt) and fmt[j] == "*":
                precision_value = next_positional()
                if not _plain_int(precision_value):
                    raise ComputeError("percent-format precision must be an integer")
                precision = abs(precision_value)
                j += 1
            else:
                start = j
                while j < len(fmt) and fmt[j].isdigit():
                    j += 1
                digits = fmt[start:j]
                if len(digits) > len(str(_MAX_TEXT)) + 1:
                    raise ComputeError("percent-format output exceeds safety size limit")
                precision = int(digits or "0")
        if j >= len(fmt) or fmt[j] not in conversions:
            raise ComputeError("invalid percent-format conversion")
        conversion = fmt[j]
        j += 1
        if width > _MAX_TEXT or (precision is not None and precision > _MAX_TEXT):
            raise ComputeError("percent-format output exceeds safety size limit")
        if mapping_key is not None:
            value = right.get(mapping_key) if isinstance(right, dict) else None
        else:
            value = next_positional()
        natural = _conversion_length_bound(value, conversion, precision)
        total += max(width, natural)
        if total > _MAX_TEXT:
            raise ComputeError("percent-format output exceeds safety size limit")
        i = j
    if total > _MAX_TEXT:
        raise ComputeError("percent-format output exceeds safety size limit")


def _check_sequence_repeat(sequence: Any, count: Any) -> None:
    if not _plain_int(count):
        raise ComputeError("sequence repetition count must be an integer")
    repeats = max(0, count)
    if isinstance(sequence, str):
        if len(sequence) * repeats > _MAX_TEXT:
            raise ComputeError("repeated string exceeds safety size limit")
    elif isinstance(sequence, (list, tuple)):
        if len(sequence) * repeats > _MAX_ITEMS:
            raise ComputeError("repeated collection exceeds safety size limit")


def _check_pow(left: Any, right: Any) -> None:
    if isinstance(left, bool) or isinstance(right, bool) or not isinstance(left, (int, float)) or not isinstance(right, (int, float)):
        raise ComputeError("power operands must be numeric")
    if abs(right) > _MAX_ABS_EXPONENT:
        raise ComputeError("exponent exceeds safety limit")
    if _plain_int(left) and _plain_int(right) and right >= 0:
        if abs(left) > 1 and left.bit_length() * right > _MAX_INT_BITS:
            raise ComputeError("power result exceeds safety bit-length limit")
    elif _plain_int(left) and left.bit_length() > 1024:
        # A negative or fractional exponent converts the base to float before exponentiation.
        raise ComputeError("power operands cannot be represented safely as floats")


def _check_shift(left: Any, right: Any) -> None:
    if not _plain_int(left) or not _plain_int(right):
        raise ComputeError("shift operands must be integers")
    if right < 0:
        raise ComputeError("shift count must be non-negative")
    if right > _MAX_INT_BITS or left.bit_length() + right > _MAX_INT_BITS:
        raise ComputeError("shift result exceeds safety bit-length limit")


def _check_int_arithmetic(left: int, right: int, subtract: bool = False) -> None:
    # Addition can carry one bit when the effective operands have the same sign; unlike signs only shrink it.
    effective_right = -right if subtract else right
    if left == 0 or effective_right == 0:
        predicted = max(left.bit_length(), effective_right.bit_length())
    elif (left < 0) == (effective_right < 0):
        predicted = max(left.bit_length(), effective_right.bit_length()) + 1
    else:
        predicted = max(left.bit_length(), effective_right.bit_length())
    if predicted > _MAX_INT_BITS:
        raise ComputeError("integer result exceeds safety bit-length limit")


def _preflight_binop(op_node: ast.AST, left: Any, right: Any) -> None:
    if isinstance(op_node, ast.Mult):
        if isinstance(left, (str, list, tuple)) and not isinstance(right, (str, list, tuple)):
            _check_sequence_repeat(left, right)
            return
        if isinstance(right, (str, list, tuple)) and not isinstance(left, (str, list, tuple)):
            _check_sequence_repeat(right, left)
            return
        if _plain_int(left) and _plain_int(right) and left != 0 and right != 0:
            if left.bit_length() + right.bit_length() > _MAX_INT_BITS:
                raise ComputeError("integer product exceeds safety bit-length limit")
    elif isinstance(op_node, ast.Pow):
        _check_pow(left, right)
    elif isinstance(op_node, ast.LShift):
        _check_shift(left, right)
    elif isinstance(op_node, (ast.Add, ast.Sub)):
        if _plain_int(left) and _plain_int(right):
            _check_int_arithmetic(left, right, subtract=isinstance(op_node, ast.Sub))
        elif isinstance(op_node, ast.Add) and isinstance(left, str) and isinstance(right, str):
            if len(left) + len(right) > _MAX_TEXT:
                raise ComputeError("concatenated string exceeds safety size limit")
        elif isinstance(op_node, ast.Add) and type(left) is type(right) and isinstance(left, (list, tuple)):
            if len(left) + len(right) > _MAX_ITEMS:
                raise ComputeError("concatenated collection exceeds safety size limit")
    elif isinstance(op_node, ast.Mod) and isinstance(left, str):
        _preflight_percent_format(left, right)


class _Evaluator:
    def __init__(self, inputs: dict[str, Any]):
        if not isinstance(inputs, dict):
            raise ComputeError("compute inputs must be a dict")
        for name, value in inputs.items():
            if not isinstance(name, str) or not name.isidentifier():
                raise ComputeError(f"invalid input name {name!r}")
            _validate_input_value(value, name)
        self.inputs = inputs

    def _bound_child(self, name: str, value: Any) -> "_Evaluator":
        """Evaluator for a lazy-template binding, without revalidating the already checked inputs."""
        child = object.__new__(_Evaluator)
        child.inputs = dict(self.inputs)
        child.inputs[name] = value
        return child

    def _eval_lazy_call(self, node: ast.Call) -> Any:
        parts = _lazy_call_parts(node)
        if parts is None:
            raise ComputeError("invalid lazy sequence call")
        name, sequence_node, placeholder, templates = parts
        template = templates[0]
        sequence = _bounded_sequence(self.eval(sequence_node), name)
        out: list[Any] = []
        grouped: dict[str, Any] = {}
        for index, item in enumerate(sequence):
            child = self._bound_child(placeholder, item)
            if name == "dict_by":
                key = child.eval(template)
                if not isinstance(key, str):
                    raise ComputeError(f"dict_by() keys must be strings; element {index} is {type(key).__name__}")
                if key in grouped:
                    raise ComputeError(f"dict_by() duplicate key {key[:80]!r} at element {index}")
                grouped[key] = _check_size(child.eval(templates[1]))
                continue
            value = child.eval(template)
            if name == "map":
                out.append(_check_size(value))
            elif name == "filter":
                if value:
                    out.append(item)
            elif name == "sum_by":
                if not (_plain_int(value) or isinstance(value, float)):
                    raise ComputeError(
                        f"sum_by() accepts only numeric operands; element {index} is {type(value).__name__}"
                    )
                out.append(value)
            elif name == "count_by":
                if not isinstance(value, str):
                    raise ComputeError(f"count_by() keys must be strings; element {index} is {type(value).__name__}")
                grouped[value] = grouped.get(value, 0) + 1
        if name in {"count_by", "dict_by"}:
            return _check_size(grouped)
        if name == "sum_by":
            return _sum(out)
        return _check_size(out)

    def _eval_inline_dict_dispatch(self, table_node: ast.Dict, key: Any, default: Any,
                                   has_default: bool) -> Any:
        entries = _inline_dispatch_entry_nodes(table_node)
        if entries is None:
            raise ComputeError("dict keys must be strings or booleans in dict-dispatch")
        try:
            value_node = entries.get(key, None)
            found = key in entries
        except TypeError as e:
            raise ComputeError("dict-dispatch key is not hashable") from e
        if found:
            return _check_size(self.eval(value_node))
        if has_default:
            return _check_size(default)
        raise ComputeError("dict-dispatch key is missing")

    def eval(self, node: ast.AST) -> Any:
        if isinstance(node, ast.Expression):
            return self.eval(node.body)
        if isinstance(node, ast.Constant):
            if node.value is not None and not isinstance(node.value, (str, int, float, bool)):
                raise ComputeError(f"literal type {type(node.value).__name__} is not allowed")
            return _check_size(node.value)
        if isinstance(node, ast.Name):
            if node.id not in self.inputs:
                raise ComputeError(f"unknown input name {node.id!r}")
            return _check_size(self.inputs[node.id])
        if isinstance(node, ast.List):
            return _check_size([self.eval(x) for x in node.elts])
        if isinstance(node, ast.Tuple):
            return _check_size(tuple(self.eval(x) for x in node.elts))
        if isinstance(node, ast.Dict):
            out = {}
            for k, v in zip(node.keys, node.values):
                if k is None:
                    raise ComputeError("dict unpacking is not allowed")
                key = self.eval(k)
                if not isinstance(key, str):
                    raise ComputeError("dict keys must be strings")
                out[key] = self.eval(v)
            return _check_size(out)
        if isinstance(node, ast.BinOp):
            op = _BINOPS.get(type(node.op))
            if op is None:
                raise ComputeError(f"operator {type(node.op).__name__} is not allowed")
            left, right = self.eval(node.left), self.eval(node.right)
            _preflight_binop(node.op, left, right)
            try:
                return _check_size(op(left, right))
            except (ArithmeticError, TypeError, ValueError) as e:
                raise ComputeError(f"arithmetic failed: {e}") from e
        if isinstance(node, ast.UnaryOp):
            op = _UNARYOPS.get(type(node.op))
            if op is None:
                raise ComputeError(f"unary operator {type(node.op).__name__} is not allowed")
            try:
                return _check_size(op(self.eval(node.operand)))
            except (ArithmeticError, TypeError, ValueError) as e:
                raise ComputeError(f"unary operation failed: {e}") from e
        if isinstance(node, ast.BoolOp):
            if isinstance(node.op, ast.And):
                result = True
                for value_node in node.values:
                    result = self.eval(value_node)
                    if not result:
                        return result
                return result
            if isinstance(node.op, ast.Or):
                result = False
                for value_node in node.values:
                    result = self.eval(value_node)
                    if result:
                        return result
                return result
            raise ComputeError("boolean operator is not allowed")
        if isinstance(node, ast.Compare):
            left = self.eval(node.left)
            for op_node, comparator_node in zip(node.ops, node.comparators):
                op = _CMPOPS.get(type(op_node))
                if op is None:
                    raise ComputeError(f"comparison {type(op_node).__name__} is not allowed")
                right = self.eval(comparator_node)
                try:
                    matched = op(left, right)
                except (TypeError, ValueError) as e:
                    raise ComputeError(f"comparison failed: {e}") from e
                if not matched:
                    return False
                left = right
            return True
        if isinstance(node, ast.IfExp):
            return self.eval(node.body if self.eval(node.test) else node.orelse)
        if isinstance(node, ast.JoinedStr):
            parts = []
            predicted = 0
            for part in node.values:
                if isinstance(part, ast.Constant) and isinstance(part.value, str):
                    piece = part.value
                elif isinstance(part, ast.FormattedValue):
                    if part.conversion != -1 or part.format_spec is not None:
                        raise ComputeError("f-string conversions and format specs are not allowed")
                    value = self.eval(part.value)
                    if predicted + _str_bound(value) > _MAX_TEXT:
                        raise ComputeError("f-string exceeds safety size limit")
                    piece = str(value)
                else:
                    raise ComputeError("invalid f-string content")
                predicted += len(piece)
                if predicted > _MAX_TEXT:
                    raise ComputeError("f-string exceeds safety size limit")
                parts.append(piece)
            return "".join(parts)
        if isinstance(node, ast.Subscript):
            if isinstance(node.value, ast.Dict):
                index = self.eval(node.slice)
                return self._eval_inline_dict_dispatch(node.value, index, None, False)
            value = self.eval(node.value)
            index = self.eval(node.slice)
            try:
                return _check_size(value[index])
            except (KeyError, IndexError, TypeError) as e:
                raise ComputeError(f"subscript failed: {e}") from e
        if isinstance(node, ast.Attribute):
            if node.attr.startswith("_"):
                raise ComputeError("private/dunder attribute access is not allowed")
            value = self.eval(node.value)
            if isinstance(value, dict):
                if node.attr not in value:
                    raise ComputeError(f"missing field {node.attr!r}")
                return _check_size(value[node.attr])
            raise ComputeError("attribute access is allowed only on dict values")
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in _LAZY_FUNCTION_NAMES:
                return self._eval_lazy_call(node)
            if (isinstance(node.func, ast.Attribute) and node.func.attr == "get"
                    and isinstance(node.func.value, ast.Dict)):
                if node.keywords:
                    raise ComputeError("dict-dispatch get does not accept keywords")
                if len(node.args) not in (1, 2):
                    raise ComputeError("dict-dispatch get expects a key and optional default")
                key = self.eval(node.args[0])
                default = self.eval(node.args[1]) if len(node.args) == 2 else None
                return self._eval_inline_dict_dispatch(node.func.value, key, default, True)
            if isinstance(node.func, ast.Attribute) and node.func.attr == "join":
                if node.keywords:
                    raise ComputeError("join method does not accept keywords")
                separator = self.eval(node.func.value)
                args = [self.eval(a) for a in node.args]
                if len(args) != 1:
                    raise ComputeError("join expects one list argument")
                return _check_size(join(args[0], separator))
            if isinstance(node.func, ast.Attribute) and node.func.attr == "replace":
                if node.keywords:
                    raise ComputeError("replace method does not accept keywords")
                text = self.eval(node.func.value)
                args = [self.eval(a) for a in node.args]
                if len(args) not in (2, 3):
                    raise ComputeError("replace expects two or three arguments")
                return _check_size(replace(text, *args))
            if node.func.__class__ is not ast.Name:
                raise ComputeError("only direct calls to allowlisted functions are allowed")
            fn = _FUNCTIONS.get(node.func.id)
            if fn is None:
                raise ComputeError(f"function {node.func.id!r} is not allowed")
            args = []
            for arg_node in node.args:
                if isinstance(arg_node, ast.Starred):
                    if node.func.id != "zip":
                        raise ComputeError("starred arguments are allowed only for zip")
                    expanded = self.eval(arg_node.value)
                    if not isinstance(expanded, (list, tuple)):
                        raise ComputeError("zip starred argument must be a list")
                    if len(expanded) > _MAX_ITEMS:
                        raise ComputeError("zip starred input exceeds safety size limit")
                    for item in expanded:
                        args.append(item)
                    if len(args) > _MAX_ITEMS:
                        raise ComputeError("zip input exceeds safety size limit")
                else:
                    args.append(self.eval(arg_node))
            kwargs = {}
            for kw in node.keywords:
                if kw.arg is None or kw.arg not in ("key", "reverse", "start", "ndigits", "sep", "default", "count", "chars", "prefix", "suffix", "group"):
                    raise ComputeError(f"keyword {kw.arg!r} is not allowed")
                kwargs[kw.arg] = self.eval(kw.value)
            if fn is round:
                kwargs.pop("key", None)
                kwargs.pop("reverse", None)
                kwargs.pop("start", None)
                kwargs.pop("sep", None)
            if fn is join and set(kwargs) - {"sep"}:
                raise ComputeError("function join does not accept those keywords")
            if fn in (len, abs, int, float, str, bool, list) and kwargs:
                raise ComputeError(f"function {node.func.id} does not accept those keywords")
            if fn is str and args and _str_bound(args[0]) > _MAX_TEXT:
                raise ComputeError("string conversion exceeds safety size limit")
            if fn is int and args and isinstance(args[0], str):
                base = args[1] if len(args) > 1 else 10
                if not _plain_int(base):
                    raise ComputeError("integer conversion base must be an integer")
                digits = args[0].strip().lstrip("+-")
                if digits[:2].casefold() in {"0x", "0o", "0b"}:
                    digits = digits[2:]
                digits = digits.replace("_", "").lstrip("0") or "0"
                if base == 0:
                    bits_per_digit = 4.0
                elif 2 <= base <= 36:
                    bits_per_digit = math.log2(base)
                else:
                    bits_per_digit = 0.0
                if bits_per_digit and int(len(digits) * bits_per_digit) + 2 > _MAX_INT_BITS:
                    raise ComputeError("integer conversion exceeds safety bit-length limit")
            try:
                return _check_size(fn(*args, **kwargs))
            except (ArithmeticError, TypeError, ValueError, OverflowError) as e:
                raise ComputeError(f"function {node.func.id} failed: {e}") from e
        raise ComputeError(f"syntax {type(node).__name__} is not allowed")


def expand_expression(expression: str) -> str:
    """Return the canonical long form of one compute expression.

    Compact helpers are pure syntax; evaluators and provenance checks only ever see
    this canonical expansion.  The same input/output length limits as the historical
    canonical grammar are enforced here.
    """
    if not isinstance(expression, str) or not expression.strip():
        raise ComputeError("compute expression must be a non-empty string")
    if len(expression) > 4000:
        raise ComputeError("compute expression exceeds safety length limit")
    try:
        return expand_compact_expression(expression)
    except CompactSyntaxError as e:
        raise ComputeError(str(e)) from e


def parse_compute_expression(expression: str) -> ast.Expression:
    """Parse the canonical expansion of one compute expression."""
    return ast.parse(expand_expression(expression), mode="eval")


def evaluate(expression: str, inputs: dict[str, Any] | None = None) -> Any:
    """Evaluate one safe expression over explicit inputs, or raise ComputeError."""
    try:
        tree = parse_compute_expression(expression)
    except SyntaxError as e:
        raise ComputeError(f"invalid compute expression: {e.msg}") from e
    return _Evaluator(inputs or {}).eval(tree)
