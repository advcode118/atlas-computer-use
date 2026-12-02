"""Safe deterministic expression evaluation for compass compute actions.

This is intentionally a small calculator over JSON-like values, not a Python interpreter.  It supports
arithmetic, comparisons, boolean logic, list/dict literals, indexing/key access, and a fixed set of aggregate
or conversion functions.  Names resolve only from the explicit input mapping supplied by the planner.
"""
from __future__ import annotations

import ast
import math
import operator
from datetime import date, datetime
from email.utils import parsedate_to_datetime
from typing import Any


class ComputeError(ValueError):
    """An expression is outside the safe compute subset or cannot be evaluated."""


_MAX_ITEMS = 2000
MAX_TOTAL_CELLS = 10_000
_MAX_TEXT = 10000
_MAX_INT_BITS = 4096
_MAX_ABS_EXPONENT = 12
_MAX_DEPTH = 32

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
            if not isinstance(key, (str, int, float, bool)) and key is not None:
                raise ComputeError(f"{path} has a non-scalar key")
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


def _key_function(path: Any):
    if path is None:
        return None
    if not isinstance(path, str):
        raise ComputeError("key must be a field path string")
    return lambda item: _path_value(item, path)


def _sorted(values, key=None, reverse=False):
    return sorted(_bounded_sequence(values, "sorted"), key=_key_function(key), reverse=bool(reverse))


def _min(values, key=None):
    return min(_bounded_sequence(values, "min"), key=_key_function(key))


def _max(values, key=None):
    return max(_bounded_sequence(values, "max"), key=_key_function(key))


def _sum(values, start=0, key=None):
    values = _bounded_sequence(values, "sum")
    if key is not None:
        keyfn = _key_function(key)
        values = [keyfn(item) for item in values]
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
}


def where(values, path, op, compare_to):
    """Filter records by one field comparison, without lambda/comprehension syntax."""
    values = _bounded_sequence(values, "where")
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
    """Join a bounded list of strings after predicting the output length."""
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



def _text_value(value: Any, caller: str) -> str:
    if not isinstance(value, str):
        raise ComputeError(f"{caller} expects a string")
    if len(value) > _MAX_TEXT:
        raise ComputeError(f"{caller} input exceeds safety size limit")
    return value


def get(obj: Any, path: str, default: Any = None) -> Any:
    """Read a bounded field path, returning ``default`` only for a missing key or index."""
    if not isinstance(path, str):
        raise ComputeError("get path must be a field path string")
    value, _found = _path_value_or_default(obj, path, default)
    return _check_size(value)


def lower(x: Any) -> str:
    return _check_size(_text_value(x, "lower").lower())


def upper(x: Any) -> str:
    return _check_size(_text_value(x, "upper").upper())


def strip(x: Any) -> str:
    return _check_size(_text_value(x, "strip").strip())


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


def split(x: Any, sep: Any = None) -> list[str]:
    text = _text_value(x, "split")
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
    return _check_size(text.split(sep))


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


def _date_value(text: Any) -> date:
    if not isinstance(text, str):
        raise ComputeError("date value must be a string")
    if len(text) > _MAX_TEXT:
        raise ComputeError("date value exceeds safety size limit")
    cleaned = " ".join(text.strip().split())
    if not cleaned:
        raise ComputeError("date value is empty")
    if len(cleaned) == 10:
        try:
            return date.fromisoformat(cleaned)
        except ValueError:
            pass
    iso_text = cleaned
    if iso_text.endswith(("Z", "z")):
        iso_text = iso_text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(iso_text).date()
    except ValueError:
        pass
    try:
        parsed = parsedate_to_datetime(cleaned)
    except (TypeError, ValueError):
        parsed = None
    if parsed is not None:
        return parsed.date()
    formats = (
        "%B %d, %Y", "%b %d, %Y",
        "%d %B %Y", "%d %b %Y",
        "%B %d %Y", "%b %d %Y",
    )
    for fmt in formats:
        try:
            return datetime.strptime(cleaned, fmt).date()
        except ValueError:
            pass
    raise ComputeError(f"date value {cleaned[:80]!r} is not a supported ISO/RFC/English date")


def date_iso(text: Any) -> str:
    return _date_value(text).isoformat()


def date_diff_days(a: Any, b: Any) -> int:
    return _check_size((_date_value(a) - _date_value(b)).days)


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
    "get": get,
    "lower": lower,
    "upper": upper,
    "strip": strip,
    "split": split,
    "any": _any,
    "all": _all,
    "zip": _zip_values,
    "enumerate": _enumerate_values,
    "date_iso": date_iso,
    "date_diff_days": date_diff_days,
}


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

    def eval(self, node: ast.AST) -> Any:
        if isinstance(node, ast.Expression):
            return self.eval(node.body)
        if isinstance(node, ast.Constant):
            if isinstance(node.value, (bytes, complex)):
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
                if not isinstance(key, (str, int, float, bool)) and key is not None:
                    raise ComputeError("dict keys must be scalar JSON values")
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
            if isinstance(node.func, ast.Attribute) and node.func.attr == "join":
                if node.keywords:
                    raise ComputeError("join method does not accept keywords")
                separator = self.eval(node.func.value)
                args = [self.eval(a) for a in node.args]
                if len(args) != 1:
                    raise ComputeError("join expects one list argument")
                return _check_size(join(args[0], separator))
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
                if kw.arg is None or kw.arg not in ("key", "reverse", "start", "ndigits", "sep", "default"):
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


def evaluate(expression: str, inputs: dict[str, Any] | None = None) -> Any:
    """Evaluate one safe expression over explicit inputs, or raise ComputeError."""
    if not isinstance(expression, str) or not expression.strip():
        raise ComputeError("compute expression must be a non-empty string")
    if len(expression) > 4000:
        raise ComputeError("compute expression exceeds safety length limit")
    try:
        tree = ast.parse(expression, mode="eval")
    except SyntaxError as e:
        raise ComputeError(f"invalid compute expression: {e.msg}") from e
    return _Evaluator(inputs or {}).eval(tree)
