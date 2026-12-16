import ast
import copy

import pytest

from atlas.compass import compact_rewrite
from atlas.compass.compute import ComputeError, evaluate, expand_expression, parse_compute_expression
from atlas.compass.engine import _planner_system_prompt
from atlas.compass.models import CompassAction
from atlas.compass.engine import CompassEngine
from tools.planner_compaction_eval import compact_json_action


def dumps(expression):
    return ast.dump(ast.parse(expression, mode="eval"), include_attributes=False)


def expanded_dump(expression):
    return ast.dump(parse_compute_expression(expression), include_attributes=False)


def test_row_has_and_aliases_expand_before_evaluation():
    compact = "has(rows, 'filename', 'a') and iso(row(rows, 'filename', 'a')['date']) == '2024-01-01'"
    canonical = (
        "len(where(rows, 'filename', '==', 'a')) > 0 and "
        "date_iso(first(where(rows, 'filename', '==', 'a'))['date']) == '2024-01-01'"
    )
    assert expanded_dump(compact) == dumps(canonical)
    rows = [{"filename": "a", "date": "2024-01-01"}]
    assert evaluate(compact, {"rows": rows}) is True


def test_positional_named_and_lets_references_expand_to_canonical_ast():
    compact = "lets({'q': row(rows, 'filename', 'a')}, {'first_date': iso(q['date']), 'copy': v(0), 'again': q['date']})"
    expanded = expand_expression(compact)
    assert "lets" not in expanded and "v(" not in expanded
    canonical_value = evaluate(expanded, {"rows": [{"filename": "a", "date": "2024-01-01"}]})
    assert canonical_value == {
        "first_date": "2024-01-01",
        "copy": "2024-01-01",
        "again": "2024-01-01",
    }


def test_imap_imapcat_and_record_macros_round_trip():
    compact = "imapcat(imap(a, 2, 'x', fds(x)), imap(b, 2, 'x', fds(x)))"
    canonical = (
        "[{'filename': a[0]['filename'], 'date': date_iso(a[0]['date']), 'size': size_bytes(a[0]['size'])}, "
        "{'filename': a[1]['filename'], 'date': date_iso(a[1]['date']), 'size': size_bytes(a[1]['size'])}, "
        "{'filename': b[0]['filename'], 'date': date_iso(b[0]['date']), 'size': size_bytes(b[0]['size'])}, "
        "{'filename': b[1]['filename'], 'date': date_iso(b[1]['date']), 'size': size_bytes(b[1]['size'])}]"
    )
    assert expanded_dump(compact) == dumps(canonical)
    rows = [
        {"filename": "a", "date": "2024-01-01", "size": "1K"},
        {"filename": "b", "date": "2024-01-02", "size": "2K"},
    ]
    assert evaluate(compact, {"a": rows, "b": rows}) == evaluate(canonical, {"a": rows, "b": rows})


def test_composition_macros_expand_to_canonical_ast():
    assert expanded_dump("isop(x, '%m/%d/%y')") == dumps("date_iso(strptime(x, '%m/%d/%y'))")
    assert expanded_dump("isod(x)") == dumps("date_iso(first(split(x, ' ')))")
    assert expanded_dump("ld(x, y)") == dumps("{'label': x, 'days': y}")
    assert expanded_dump("fb(x)") == dumps("{'filename': x['filename'], 'bytes': size_bytes(x['size'])}")


def test_canonical_expressions_pass_through_verbatim():
    canonical = "{'a': 1, 'b': a}"
    assert expand_expression(canonical) == canonical
    assert evaluate(canonical, {"a": 7}) == {"a": 1, "b": 7}


def test_malformed_compact_sugar_fails_closed():
    for expression in (
        "row(rows, 'filename')",
        "v(0)",
        "{'a': 1, 'b': v(4)}",
        "lets({'a': a}, a)",
        "imap(rows, 501, 'x', x)",
        "imapcat(rows)",
    ):
        with pytest.raises((ComputeError, SyntaxError)):
            expand_expression(expression)


def test_compact_provenance_identical_to_canonical_provenance():
    canonical = (
        "{'d0': first(where(rows, 'filename', '==', 'a'))['date'], "
        "'d1': first(where(rows, 'filename', '==', 'b'))['date'], "
        "'span': date_diff_days(first(where(rows, 'filename', '==', 'b'))['date'], "
        "first(where(rows, 'filename', '==', 'a'))['date'])}"
    )
    compact = "{'d0': row(rows, 'filename', 'a')['date'], 'd1': row(rows, 'filename', 'b')['date'], 'span': days(v(1), v(0))}"
    rows = [{"filename": "a", "date": "2024-01-01"}, {"filename": "b", "date": "2024-01-11"}]
    engine = CompassEngine(complete=lambda *a, **k: None, solve_step=lambda *a, **k: None)
    engine._goal_text = "Return JSON with keys: d0(date), d1(date), span(days)"
    engine.values["read"] = {"status": "ok", "grounded": True, "receipt_origin": "read", "output": rows}
    inputs = {"rows": "@read.output"}
    resolved = engine._resolve_refs(copy.deepcopy(inputs))
    canonical_action = CompassAction(type="compute", id="calc", inputs=inputs, expression=canonical)
    compact_action = CompassAction(type="compute", id="calc", inputs=inputs, expression=compact)
    canonical_value = evaluate(canonical, resolved)
    compact_value = evaluate(compact, resolved)
    assert compact_value == canonical_value
    assert engine._compute_provenance(compact_action, resolved, output_value=compact_value) == engine._compute_provenance(
        canonical_action, resolved, output_value=canonical_value
    )


def test_mechanical_rewrite_round_trips_indexed_record_lists():
    canonical = (
        "[{'filename': a[0]['filename'], 'date': date_iso(a[0]['date']), 'size': size_bytes(a[0]['size'])}, "
        "{'filename': a[1]['filename'], 'date': date_iso(a[1]['date']), 'size': size_bytes(a[1]['size'])}, "
        "{'filename': b[0]['filename'], 'date': date_iso(b[0]['date']), 'size': size_bytes(b[0]['size'])}, "
        "{'filename': b[1]['filename'], 'date': date_iso(b[1]['date']), 'size': size_bytes(b[1]['size'])}]"
    )
    compact = compact_rewrite.compact_expr(canonical, ("a", "b"))
    assert "imapcat" in compact
    assert expanded_dump(compact) == dumps(canonical)


def test_planner_compact_prompt_is_env_gated(monkeypatch):
    monkeypatch.delenv("ATLAS_COMPACT_PLANNER", raising=False)
    assert "COMPACT PLANNER MODE" not in _planner_system_prompt()
    monkeypatch.setenv("ATLAS_COMPACT_PLANNER", "1")
    assert "COMPACT PLANNER MODE" in _planner_system_prompt()
    assert "imapcat" in _planner_system_prompt()


def test_planner_json_compaction_removes_only_redundant_fields():
    action = {
        "type": "compute",
        "id": "calc",
        "task_kind": "extract_value",
        "effect_class": "read_only",
        "stale": False,
        "allow_mutation_retry": False,
        "depends_on": ["read"],
        "inputs": {"rows": "@read.output"},
        "expression": "first(where(rows, 'filename', '==', 'a'))['date']",
    }
    compacted = compact_json_action(action)
    assert "task_kind" not in compacted
    assert "effect_class" not in compacted
    assert "stale" not in compacted
    assert "allow_mutation_retry" not in compacted
    assert "depends_on" not in compacted
    assert compacted["inputs"] == {"rows": "@read.output"}
    assert compacted["expression"].startswith("row(")
