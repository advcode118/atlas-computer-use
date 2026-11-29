"""Safe deterministic expression evaluation for triager compute actions.

This is intentionally a small calculator over JSON-like values, not a Python interpreter.  It supports
arithmetic, comparisons, boolean logic, list/dict literals, indexing/key access, and a fixed set of aggregate
or conversion functions.  Names resolve only from the explicit input mapping supplied by the planner.
"""
from __future__ import annotations

import ast
import operator
from typing import Any


class ComputeError(ValueError):
    """An expression is outside the safe compute subset or cannot be evaluated."""


_MAX_ITEMS = 2000
_MAX_TEXT = 10000
_MAX_ABS_EXPONENT = 12

_BINOPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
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


def _check_size(value: Any) -> Any:
    if isinstance(value, str) and len(value) > _MAX_TEXT:
        raise ComputeError("computed string exceeds safety size limit")
    if isinstance(value, (list, tuple, dict)) and len(value) > _MAX_ITEMS:
        raise ComputeError("computed collection exceeds safety size limit")
    return value


def _path_value(value: Any, path: str) -> Any:
    cur = value
    for part in str(path).split("."):
        if part == "" or part.startswith("_"):
            raise ComputeError(f"invalid key path {path!r}")
        if isinstance(cur, dict):
            if part not in cur:
                raise ComputeError(f"missing key {part!r} in {path!r}")
            cur = cur[part]
        elif isinstance(cur, (list, tuple)):
            try:
                idx = int(part)
            except ValueError as e:
                raise ComputeError(f"list key {part!r} in {path!r} is not an index") from e
            try:
                cur = cur[idx]
            except IndexError as e:
                raise ComputeError(f"index {idx} out of range in {path!r}") from e
        else:
            raise ComputeError(f"cannot access key {part!r} on {type(cur).__name__}")
    return cur


def _key_function(path: Any):
    if path is None:
        return None
    if not isinstance(path, str):
        raise ComputeError("key must be a field path string")
    return lambda item: _path_value(item, path)


def _sorted(values, key=None, reverse=False):
    return sorted(values, key=_key_function(key), reverse=bool(reverse))


def _min(values, key=None):
    return min(values, key=_key_function(key))


def _max(values, key=None):
    return max(values, key=_key_function(key))


def _sum(values, start=0, key=None):
    if key is not None:
        keyfn = _key_function(key)
        values = [keyfn(item) for item in values]
    return sum(values, start)


def pluck(values, path):
    """Extract one field path from every record in a list."""
    if not isinstance(values, (list, tuple)):
        raise ComputeError("pluck expects a list of records")
    if len(values) > _MAX_ITEMS:
        raise ComputeError("pluck input exceeds safety size limit")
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
    if not isinstance(values, (list, tuple)):
        raise ComputeError("where expects a list of records")
    if len(values) > _MAX_ITEMS:
        raise ComputeError("where input exceeds safety size limit")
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
    if not isinstance(values, (list, tuple)):
        raise ComputeError("first expects a list")
    return values[0] if values else default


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
}


class _Evaluator:
    def __init__(self, inputs: dict[str, Any]):
        if not isinstance(inputs, dict):
            raise ComputeError("compute inputs must be a dict")
        self.inputs = inputs

    def eval(self, node: ast.AST) -> Any:
        if isinstance(node, ast.Expression):
            return self.eval(node.body)
        if isinstance(node, ast.Constant):
            if isinstance(node.value, (str, bytes)) and len(node.value) > _MAX_TEXT:
                raise ComputeError("literal exceeds safety size limit")
            if isinstance(node.value, (bytes, complex)):
                raise ComputeError(f"literal type {type(node.value).__name__} is not allowed")
            return node.value
        if isinstance(node, ast.Name):
            if node.id not in self.inputs:
                raise ComputeError(f"unknown input name {node.id!r}")
            return self.inputs[node.id]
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
            if isinstance(node.op, ast.Pow):
                try:
                    exponent = abs(float(right))
                except (TypeError, ValueError) as e:
                    raise ComputeError("exponent must be numeric") from e
                if exponent > _MAX_ABS_EXPONENT:
                    raise ComputeError("exponent exceeds safety limit")
            try:
                return _check_size(op(left, right))
            except (ArithmeticError, TypeError, ValueError) as e:
                raise ComputeError(f"arithmetic failed: {e}") from e
        if isinstance(node, ast.UnaryOp):
            op = _UNARYOPS.get(type(node.op))
            if op is None:
                raise ComputeError(f"unary operator {type(node.op).__name__} is not allowed")
            return op(self.eval(node.operand))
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
        if isinstance(node, ast.Subscript):
            value = self.eval(node.value)
            index = self.eval(node.slice)
            try:
                return value[index]
            except (KeyError, IndexError, TypeError) as e:
                raise ComputeError(f"subscript failed: {e}") from e
        if isinstance(node, ast.Attribute):
            if node.attr.startswith("_"):
                raise ComputeError("private/dunder attribute access is not allowed")
            value = self.eval(node.value)
            if isinstance(value, dict):
                if node.attr not in value:
                    raise ComputeError(f"missing field {node.attr!r}")
                return value[node.attr]
            raise ComputeError("attribute access is allowed only on dict values")
        if isinstance(node, ast.Call):
            if node.func.__class__ is not ast.Name:
                raise ComputeError("only direct calls to allowlisted functions are allowed")
            fn = _FUNCTIONS.get(node.func.id)
            if fn is None:
                raise ComputeError(f"function {node.func.id!r} is not allowed")
            args = [self.eval(a) for a in node.args]
            kwargs = {}
            for kw in node.keywords:
                if kw.arg is None or kw.arg not in ("key", "reverse", "start", "ndigits"):
                    raise ComputeError(f"keyword {kw.arg!r} is not allowed")
                kwargs[kw.arg] = self.eval(kw.value)
            if fn is round:
                kwargs.pop("key", None)
                kwargs.pop("reverse", None)
                kwargs.pop("start", None)
            if fn in (len, abs, int, float, str, bool, list) and kwargs:
                raise ComputeError(f"function {node.func.id} does not accept those keywords")
            try:
                return _check_size(fn(*args, **kwargs))
            except (ArithmeticError, TypeError, ValueError) as e:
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
