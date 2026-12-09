"""Compact parser sugar for compass compute expressions.

Every helper in this module expands to the canonical compute DSL before evaluation,
guard validation, or provenance analysis.  The compact forms never execute directly.
"""
from __future__ import annotations

import ast
import copy
from typing import Any


class CompactSyntaxError(ValueError):
    """A compact expression cannot be expanded to the canonical compute DSL."""


_COMPACT_ALIASES = {
    "iso": "date_iso",
    "days": "date_diff_days",
    "sz": "size_bytes",
    "rmsuf": "removesuffix",
    "rmpre": "removeprefix",
    "strp": "strptime",
    "rex": "re_extract",
    "pdate": "parse_date",
}
# Keep this list in step with compute._FUNCTIONS; collisions are rejected so compact
# bindings can never rewrite an allowlisted function position.
_CANONICAL_FUNCTION_NAMES = {
    "len", "sum", "min", "max", "sorted", "round", "abs", "int", "float", "str", "bool", "list",
    "pluck", "where", "first", "join", "get", "replace", "lower", "upper", "strip", "lstrip", "rstrip",
    "removeprefix", "removesuffix", "startswith", "endswith", "split", "re_extract", "ascii_hex", "any", "all",
    "zip", "enumerate", "date_iso", "parse_date", "fromisoformat", "strptime", "date_diff_days",
    "days_between", "size_bytes", "num", "map", "filter", "sum_by", "count_by", "dict_by",
}
_LAZY_SEQUENCE_NAMES = frozenset({"map", "filter", "sum_by", "count_by", "dict_by"})
_COMPACT_RESERVED = frozenset(
    _CANONICAL_FUNCTION_NAMES | set(_COMPACT_ALIASES) | {"row", "rows_by", "has", "imap", "imapcat", "lets", "v", "isop", "isod", "fb", "fds", "ld"}
)
_MAX_EXPANSION_NODES = 5000
_MAX_IMAP_ITEMS = 500


def _plain_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _compact_name_valid(name: Any) -> bool:
    return isinstance(name, str) and name.isidentifier() and name not in _COMPACT_RESERVED


def _substitute_name(node: ast.AST, name: str, replacement: ast.AST) -> ast.AST:
    if isinstance(node, ast.Name) and node.id == name:
        return copy.deepcopy(replacement)
    out = copy.deepcopy(node)
    for field, value in ast.iter_fields(out):
        if isinstance(value, ast.AST):
            setattr(out, field, _substitute_name(value, name, replacement))
        elif isinstance(value, list):
            setattr(out, field, [
                _substitute_name(item, name, replacement) if isinstance(item, ast.AST) else item
                for item in value
            ])
    return out


_REWRITABLE_COMPREHENSION_TYPES = (ast.ListComp, ast.DictComp, ast.GeneratorExp)
_COMPREHENSION_TYPES = (*_REWRITABLE_COMPREHENSION_TYPES, ast.SetComp)


def _contains_comprehension(node: ast.AST) -> bool:
    return any(isinstance(child, _COMPREHENSION_TYPES) for child in ast.walk(node))


def _validate_comprehension(node: ast.AST) -> ast.comprehension:
    if isinstance(node, ast.SetComp):
        raise CompactSyntaxError("set comprehensions are not supported; use a single-generator list comprehension")
    if len(node.generators) != 1:
        raise CompactSyntaxError(
            "only single-generator comprehensions are supported; nested or multiple generators are not allowed"
        )
    generator = node.generators[0]
    if generator.is_async:
        raise CompactSyntaxError("async comprehensions are not supported")
    if not isinstance(generator.target, ast.Name):
        raise CompactSyntaxError("comprehension tuple targets are not supported; use one simple loop-variable name")
    target = generator.target.id
    if not _compact_name_valid(target) or target.startswith("_"):
        raise CompactSyntaxError("comprehension target must be a non-reserved identifier")

    pieces = [generator.iter, *generator.ifs]
    if isinstance(node, ast.DictComp):
        pieces.extend([node.key, node.value])
    else:
        pieces.append(node.elt)
    for piece in pieces:
        if any(isinstance(child, ast.NamedExpr) for child in ast.walk(piece)):
            raise CompactSyntaxError("walrus assignments are not supported in comprehensions")
        if _contains_comprehension(piece):
            raise CompactSyntaxError(
                "Nested comprehensions are not supported; rewrite one level with map/filter/dict_by"
            )
    return generator


def _lazy_ast_call(name: str, args: list[ast.AST]) -> ast.Call:
    return ast.Call(func=ast.Name(id=name, ctx=ast.Load()), args=args, keywords=[])


def _expand_comprehension(node: ast.AST, env: dict[str, ast.AST], positional: dict[str, Any] | None,
                          budget: list[int], stack: tuple[str, ...]) -> ast.AST:
    """Rewrite one supported comprehension into the provenance-preserving lazy sequence forms."""
    generator = _validate_comprehension(node)
    target = generator.target.id
    sequence = _expand_node(generator.iter, env, positional, budget, stack)

    inner_env = dict(env)
    inner_env.pop(target, None)
    predicates = [
        _expand_node(condition, inner_env, positional, budget, stack)
        for condition in generator.ifs
    ]
    if predicates:
        predicate = predicates[0] if len(predicates) == 1 else ast.BoolOp(op=ast.And(), values=predicates)
        sequence = _lazy_ast_call("filter", [sequence, ast.Constant(value=target), predicate])

    if isinstance(node, ast.DictComp):
        key = _expand_node(node.key, inner_env, positional, budget, stack)
        value = _expand_node(node.value, inner_env, positional, budget, stack)
        return _lazy_ast_call("dict_by", [sequence, ast.Constant(value=target), key, value])
    element = _expand_node(node.elt, inner_env, positional, budget, stack)
    return _lazy_ast_call("map", [sequence, ast.Constant(value=target), element])


def _expand_node(node: ast.AST, env: dict[str, ast.AST], positional: dict[str, Any] | None,
                 budget: list[int], stack: tuple[str, ...] = ()) -> ast.AST:
    budget[0] += 1
    if budget[0] > _MAX_EXPANSION_NODES:
        raise CompactSyntaxError("expanded compute expression exceeds safety size limit")
    if isinstance(node, ast.Name):
        if node.id in env:
            if node.id in stack:
                raise CompactSyntaxError("compact compute bindings are cyclic")
            return _expand_node(copy.deepcopy(env[node.id]), env, positional, budget, stack + (node.id,))
        return copy.deepcopy(node)

    if isinstance(node, _COMPREHENSION_TYPES):
        return _expand_comprehension(node, env, positional, budget, stack)

    if isinstance(node, ast.Dict):
        keys: list[ast.AST] = []
        values: list[ast.AST] = []
        local_env = dict(env)
        if positional is None:
            positional_scope = {"values": [], "owner": id(node)}
        else:
            positional_scope = positional
        owns_positional_scope = id(node) == positional_scope.get("owner")
        for key_node, value_node in zip(node.keys, node.values):
            if key_node is None:
                raise CompactSyntaxError("dict unpacking is not allowed")
            keys.append(_expand_node(key_node, env, positional, budget, stack))
            expanded = _expand_node(value_node, local_env, positional_scope, budget, stack)
            values.append(expanded)
            if owns_positional_scope:
                positional_scope["values"].append(copy.deepcopy(expanded))
        return ast.Dict(keys=keys, values=values)

    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        helper = node.func.id
        if helper == "v":
            if positional is None or len(node.args) != 1 or node.keywords:
                raise CompactSyntaxError("compact positional reference v(index) is valid only inside a dict value")
            index_node = node.args[0]
            if not isinstance(index_node, ast.Constant) or not _plain_int(index_node.value):
                raise CompactSyntaxError("compact positional reference index must be an integer")
            index = int(index_node.value)
            values = positional.get("values", [])
            if index < 0 or index >= len(values):
                raise CompactSyntaxError("compact positional reference does not name an earlier dict value")
            return copy.deepcopy(values[index])
        if helper == "lets":
            if len(node.args) != 2 or node.keywords or not isinstance(node.args[0], ast.Dict):
                raise CompactSyntaxError("lets expects a binding dict and a body expression")
            names: set[str] = set()
            inner_env = dict(env)
            for key_node, value_node in zip(node.args[0].keys, node.args[0].values):
                if not isinstance(key_node, ast.Constant) or not _compact_name_valid(key_node.value):
                    raise CompactSyntaxError("lets binding names must be non-reserved identifiers")
                name = str(key_node.value)
                if name in names:
                    raise CompactSyntaxError("lets binding names must be unique")
                names.add(name)
                inner_env[name] = copy.deepcopy(value_node)
            return _expand_node(node.args[1], inner_env, positional, budget, stack)
        if helper in _LAZY_SEQUENCE_NAMES:
            expected = 4 if helper == "dict_by" else 3
            if len(node.args) != expected or node.keywords:
                if helper == "dict_by":
                    raise CompactSyntaxError("dict_by expects sequence, placeholder, key template, and value template")
                raise CompactSyntaxError(f"{helper} expects sequence, placeholder, and template")
            sequence = _expand_node(node.args[0], env, positional, budget, stack)
            placeholder_node = node.args[1]
            if not isinstance(placeholder_node, ast.Constant) or not _compact_name_valid(placeholder_node.value):
                raise CompactSyntaxError(f"{helper} placeholder must be a non-reserved identifier string")
            placeholder = str(placeholder_node.value)
            template_env = dict(env)
            template_env.pop(placeholder, None)
            templates = [
                _expand_node(template_node, template_env, positional, budget, stack)
                for template_node in node.args[2:]
            ]
            return ast.Call(
                func=ast.Name(id=helper, ctx=ast.Load()),
                args=[sequence, copy.deepcopy(placeholder_node), *templates],
                keywords=[],
            )
        if helper in {"imap", "imapcat"}:
            def expand_one_imap(call_node: ast.AST) -> ast.AST:
                if not (isinstance(call_node, ast.Call) and isinstance(call_node.func, ast.Name) and call_node.func.id == "imap"):
                    raise CompactSyntaxError("imapcat arguments must be imap expressions")
                if len(call_node.args) != 4 or call_node.keywords:
                    raise CompactSyntaxError("imap expects sequence, count, placeholder, and template")
                sequence = _expand_node(call_node.args[0], env, positional, budget, stack)
                count_node = call_node.args[1]
                placeholder_node = call_node.args[2]
                if not isinstance(placeholder_node, ast.Constant) or not _compact_name_valid(placeholder_node.value):
                    raise CompactSyntaxError("imap placeholder must be a non-reserved identifier string")
                placeholder = str(placeholder_node.value)
                template_env = dict(env)
                template_env.pop(placeholder, None)

                if (isinstance(count_node, ast.Call) and isinstance(count_node.func, ast.Name)
                        and count_node.func.id == "len" and len(count_node.args) == 1 and not count_node.keywords):
                    count_sequence = _expand_node(count_node.args[0], env, positional, budget, stack)
                    if ast.dump(count_sequence, include_attributes=False) != ast.dump(sequence, include_attributes=False):
                        raise CompactSyntaxError("imap dynamic count must be len(sequence)")
                    template = _expand_node(call_node.args[3], template_env, positional, budget, stack)
                    return ast.Call(
                        func=ast.Name(id="map", ctx=ast.Load()),
                        args=[sequence, copy.deepcopy(placeholder_node), template],
                        keywords=[],
                    )

                if not isinstance(count_node, ast.Constant) or not _plain_int(count_node.value):
                    raise CompactSyntaxError("imap count must be an integer or len(sequence)")
                count = int(count_node.value)
                if count < 0 or count > _MAX_IMAP_ITEMS:
                    raise CompactSyntaxError("imap count exceeds safety size limit")
                elements = []
                for index in range(count):
                    indexed = ast.Subscript(value=copy.deepcopy(sequence), slice=ast.Constant(value=index), ctx=ast.Load())
                    instance = _substitute_name(call_node.args[3], placeholder, indexed)
                    elements.append(_expand_node(instance, env, positional, budget, stack))
                return ast.List(elts=elements, ctx=ast.Load())

            if helper == "imap":
                return expand_one_imap(node)
            if not node.args or node.keywords:
                raise CompactSyntaxError("imapcat expects one or more imap expressions")
            parts = [expand_one_imap(arg) for arg in node.args]
            if all(isinstance(part, ast.List) for part in parts):
                return ast.List(elts=[item for part in parts for item in part.elts], ctx=ast.Load())
            combined = parts[0]
            for part in parts[1:]:
                combined = ast.BinOp(left=combined, op=ast.Add(), right=part)
            return combined
        if helper in {"isop", "isod", "fb", "fds", "ld"}:
            expected = {"isop": 2, "isod": 1, "fb": 1, "fds": 1, "ld": 2}[helper]
            if len(node.args) != expected or node.keywords:
                raise CompactSyntaxError(f"{helper} has invalid compact arguments")
            args = [_expand_node(arg, env, positional, budget, stack) for arg in node.args]
            if helper == "isop":
                return ast.Call(func=ast.Name(id="date_iso", ctx=ast.Load()), args=[
                    ast.Call(func=ast.Name(id="strptime", ctx=ast.Load()), args=args, keywords=[])], keywords=[])
            if helper == "isod":
                split_call = ast.Call(func=ast.Name(id="split", ctx=ast.Load()), args=[args[0], ast.Constant(value=" ")], keywords=[])
                first_call = ast.Call(func=ast.Name(id="first", ctx=ast.Load()), args=[split_call], keywords=[])
                return ast.Call(func=ast.Name(id="date_iso", ctx=ast.Load()), args=[first_call], keywords=[])
            if helper == "ld":
                return ast.Dict(keys=[ast.Constant(value="label"), ast.Constant(value="days")], values=args)
            if helper == "fb":
                x = args[0]
                return ast.Dict(keys=[ast.Constant(value="filename"), ast.Constant(value="bytes")], values=[
                    ast.Subscript(value=copy.deepcopy(x), slice=ast.Constant(value="filename"), ctx=ast.Load()),
                    ast.Call(func=ast.Name(id="size_bytes", ctx=ast.Load()), args=[
                        ast.Subscript(value=copy.deepcopy(x), slice=ast.Constant(value="size"), ctx=ast.Load())], keywords=[]),
                ])
            x = args[0]
            return ast.Dict(keys=[ast.Constant(value="filename"), ast.Constant(value="date"), ast.Constant(value="size")], values=[
                ast.Subscript(value=copy.deepcopy(x), slice=ast.Constant(value="filename"), ctx=ast.Load()),
                ast.Call(func=ast.Name(id="date_iso", ctx=ast.Load()), args=[
                    ast.Subscript(value=copy.deepcopy(x), slice=ast.Constant(value="date"), ctx=ast.Load())], keywords=[]),
                ast.Call(func=ast.Name(id="size_bytes", ctx=ast.Load()), args=[
                    ast.Subscript(value=copy.deepcopy(x), slice=ast.Constant(value="size"), ctx=ast.Load())], keywords=[]),
            ])
        if helper in {"row", "rows_by", "has"}:
            if len(node.args) != 3 or node.keywords:
                raise CompactSyntaxError(f"{helper} expects rows, field, and comparison value")
            rows, field, compare_to = [_expand_node(arg, env, positional, budget, stack) for arg in node.args]
            filtered = ast.Call(
                func=ast.Name(id="where", ctx=ast.Load()),
                args=[rows, field, ast.Constant(value="=="), compare_to],
                keywords=[],
            )
            if helper == "rows_by":
                return filtered
            if helper == "row":
                return ast.Call(func=ast.Name(id="first", ctx=ast.Load()), args=[filtered], keywords=[])
            counted = ast.Call(func=ast.Name(id="len", ctx=ast.Load()), args=[filtered], keywords=[])
            return ast.Compare(left=counted, ops=[ast.Gt()], comparators=[ast.Constant(value=0)])

    out = copy.deepcopy(node)
    for field, value in ast.iter_fields(out):
        if isinstance(value, ast.AST):
            setattr(out, field, _expand_node(value, env, positional, budget, stack))
        elif isinstance(value, list):
            setattr(out, field, [
                _expand_node(item, env, positional, budget, stack) if isinstance(item, ast.AST) else item
                for item in value
            ])
    if isinstance(out, ast.Call) and isinstance(out.func, ast.Name) and out.func.id in _COMPACT_ALIASES:
        out.func = ast.Name(id=_COMPACT_ALIASES[out.func.id], ctx=ast.Load())
    return out


def expand_compact_expression(expression: str) -> str:
    """Return the canonical long form of one compact compute expression."""
    tree = ast.parse(expression, mode="eval")
    compact_names = set(_COMPACT_ALIASES) | {"row", "rows_by", "has", "imap", "imapcat", "lets", "v", "isop", "isod", "fb", "fds", "ld"} | set(_LAZY_SEQUENCE_NAMES)
    has_compact_call = any(
        isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in compact_names
        for node in ast.walk(tree)
    )
    has_comprehension = any(isinstance(node, _COMPREHENSION_TYPES) for node in ast.walk(tree))
    if not has_compact_call and not has_comprehension:
        return expression
    expanded = _expand_node(tree.body, {}, None, [0])
    if ast.dump(tree.body, include_attributes=False) == ast.dump(expanded, include_attributes=False):
        return expression
    canonical = ast.unparse(ast.fix_missing_locations(ast.Expression(body=expanded)))
    if len(canonical) > 4000:
        raise CompactSyntaxError("expanded compute expression exceeds safety length limit")
    return canonical
