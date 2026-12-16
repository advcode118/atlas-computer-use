"""Provenance recall regressions for the 2026-12-08 live planner shapes."""

from atlas.compass import compute, engine


def _engine_with_leaves(goal, leaves):
    eng = engine.CompassEngine()
    eng._goal_text = goal
    for action_id, output in leaves.items():
        eng.values[action_id] = {
            "status": "ok",
            "grounded": True,
            "receipt_origin": action_id,
            "output": output,
        }
    return eng


def _provenance(eng, expression, inputs):
    action = engine.CompassAction(type="compute", inputs=inputs, expression=expression)
    resolved = eng._resolve_refs(inputs)
    value = compute.evaluate(expression, resolved)
    provenance, _origin = eng._compute_provenance(action, resolved, output_value=value)
    return value, provenance


INTERVAL_GOAL = (
    "Compute exact day spans and identify the longest consecutive interval "
    "('3.5.0_to_3.6.0', '3.6.0_to_3.7.0', or '3.7.0_to_3.8.0')."
)

INTERVAL_LEAVES = {
    "d": {
        "date_3_5_0": "March 16, 2020",
        "date_3_6_0": "April 29, 2021",
        "date_3_7_0": "February 5, 2022",
        "date_3_8_0": "April 17, 2023",
    }
}


def _interval_expr(labels=("3.5.0_to_3.6.0", "3.6.0_to_3.7.0", "3.7.0_to_3.8.0"), ungrounded_key=False):
    def key(start, end):
        if ungrounded_key:
            return "100"
        return (
            "date_diff_days(date_iso(d['date_" + end.replace('.', '_') + "']), "
            "date_iso(d['date_" + start.replace('.', '_') + "']))"
        )

    spans = (("3.5.0", "3.6.0"), ("3.6.0", "3.7.0"), ("3.7.0", "3.8.0"))
    candidates = [
        "{'label': '" + label + "', 'days': " + key(start, end) + "}"
        for label, (start, end) in zip(labels, spans)
    ]
    return "max([" + ", ".join(candidates) + "], key='days')['label']"


def test_interval_argmax_literal_labels_bound_to_leaf_date_fields_are_grounded():
    eng = _engine_with_leaves(INTERVAL_GOAL, INTERVAL_LEAVES)
    value, provenance = _provenance(eng, _interval_expr(), {"d": "@d.output"})
    assert value == "3.7.0_to_3.8.0"
    assert provenance == "G"


def test_interval_argmax_swapped_or_duplicate_or_non_goal_labels_are_not_grounded():
    eng = _engine_with_leaves(INTERVAL_GOAL, INTERVAL_LEAVES)
    for labels in (
        ("3.6.0_to_3.7.0", "3.5.0_to_3.6.0", "3.7.0_to_3.8.0"),
        ("3.5.0_to_3.6.0", "3.5.0_to_3.6.0", "3.7.0_to_3.8.0"),
        ("3.5.0_to_3.6.0", "3.6.0_to_3.7.0", "not_a_goal_option"),
    ):
        _value, provenance = _provenance(eng, _interval_expr(labels), {"d": "@d.output"})
        assert provenance != "G", labels


def test_interval_argmax_ungrounded_key_is_not_grounded():
    eng = _engine_with_leaves(INTERVAL_GOAL, INTERVAL_LEAVES)
    _value, provenance = _provenance(eng, _interval_expr(ungrounded_key=True), {"d": "@d.output"})
    assert provenance != "G"


HAPROXY_GOAL = (
    "Extract the displayed size for haproxy-2.4.0.tar.gz, haproxy-2.6.0.tar.gz, "
    "and haproxy-2.8.0.tar.gz, and name the largest file among the three."
)

HAPROXY_LEAVES = {
    "r24": [
        {"filename": "haproxy-2.4.0.tar.gz", "size": "10M"},
        {"filename": "haproxy-2.4.1.tar.gz", "size": "11M"},
    ],
    "r26": [
        {"filename": "haproxy-2.6.0.tar.gz", "size": "12M"},
        {"filename": "haproxy-2.6.1.tar.gz", "size": "13M"},
    ],
    "r28": [
        {"filename": "haproxy-2.8.0.tar.gz", "size": "9M"},
        {"filename": "haproxy-2.8.1.tar.gz", "size": "14M"},
    ],
}


def _haproxy_expr(labels=("haproxy-2.4.0.tar.gz", "haproxy-2.6.0.tar.gz", "haproxy-2.8.0.tar.gz"), reverse=True):
    inputs = ("r24", "r26", "r28")
    filters = ("haproxy-2.4.0.tar.gz", "haproxy-2.6.0.tar.gz", "haproxy-2.8.0.tar.gz")
    candidates = []
    for source, label, wanted in zip(inputs, labels, filters):
        candidates.append(
            "{'filename': '" + label + "', 'bytes': size_bytes(first(where("
            + source + ", 'filename', '==', '" + wanted + "'))['size'])}"
        )
    return (
        "first(sorted([" + ", ".join(candidates) + "], key='bytes', reverse="
        + str(reverse) + "))['filename']"
    )


def _haproxy_engine():
    return _engine_with_leaves(HAPROXY_GOAL, HAPROXY_LEAVES)


def _haproxy_inputs():
    return {"r24": "@r24.output", "r26": "@r26.output", "r28": "@r28.output"}


def test_sorted_argmax_literal_filename_labels_bound_to_unique_where_rows_are_grounded():
    eng = _haproxy_engine()
    value, provenance = _provenance(eng, _haproxy_expr(), _haproxy_inputs())
    assert value == "haproxy-2.6.0.tar.gz"
    assert provenance == "G"


def test_sorted_argmax_filename_swapped_or_wrong_filter_labels_are_not_grounded():
    eng = _haproxy_engine()
    for labels in (
        ("haproxy-2.6.0.tar.gz", "haproxy-2.4.0.tar.gz", "haproxy-2.8.0.tar.gz"),
        ("haproxy-2.4.0.tar.gz", "haproxy-2.8.0.tar.gz", "haproxy-2.6.0.tar.gz"),
    ):
        _value, provenance = _provenance(eng, _haproxy_expr(labels), _haproxy_inputs())
        assert provenance != "G", labels


def test_sorted_argmax_filename_label_not_in_goal_or_direction_mismatch_is_not_grounded():
    eng = _haproxy_engine()
    _value, provenance = _provenance(
        eng,
        _haproxy_expr(("haproxy-2.4.0.tar.gz", "invented.tar.gz", "haproxy-2.8.0.tar.gz")),
        _haproxy_inputs(),
    )
    assert provenance != "G"

    _value, provenance = _provenance(eng, _haproxy_expr(reverse=False), _haproxy_inputs())
    assert provenance != "G"


def test_sorted_argmax_filename_ungrounded_key_is_not_grounded():
    expr = (
        "first(sorted([{'filename': 'haproxy-2.4.0.tar.gz', 'bytes': 10},"
        " {'filename': 'haproxy-2.6.0.tar.gz', 'bytes': 12}], key='bytes', reverse=True))['filename']"
    )
    eng = _haproxy_engine()
    _value, provenance = _provenance(eng, expr, _haproxy_inputs())
    assert provenance != "G"


def test_constant_affix_trim_of_max_selected_grounded_filename_is_grounded():
    goal = "Compute total bytes saved and max_saving_version for the Python tarballs."
    leaves = {
        "a": [
            {"filename": "Python-3.8.0.tgz", "bytes": 100, "date": "14-Oct-2019 16:24"},
            {"filename": "Python-3.8.0.tar.xz", "bytes": 70, "date": "14-Oct-2019 16:21"},
        ],
        "b": [
            {"filename": "Python-3.9.0.tgz", "bytes": 120, "date": "05-Oct-2020 15:41"},
            {"filename": "Python-3.9.0.tar.xz", "bytes": 40, "date": "05-Oct-2020 15:41"},
        ],
    }
    eng = _engine_with_leaves(goal, leaves)
    expression = (
        "replace(removeprefix(max(["
        "{'name': first(where(a, 'filename', 'endswith', '.tgz'))['filename'], 'saving': first(where(a, 'filename', 'endswith', '.tgz'))['bytes'] - first(where(a, 'filename', 'endswith', '.tar.xz'))['bytes']},"
        " {'name': first(where(b, 'filename', 'endswith', '.tgz'))['filename'], 'saving': first(where(b, 'filename', 'endswith', '.tgz'))['bytes'] - first(where(b, 'filename', 'endswith', '.tar.xz'))['bytes']}"
        "], key='saving')['name'], 'Python-'), '.tgz', '')"
    )
    value, provenance = _provenance(eng, expression, {"a": "@a.output", "b": "@b.output"})
    assert value == "3.9.0"
    assert provenance == "G"


def test_replace_with_nonempty_invented_string_remains_ungrounded():
    eng = _engine_with_leaves("Read a filename.", {"r": {"name": "Python-3.9.0.tgz"}})
    expression = "replace(r['name'], 'Python', 'INVENTED')"
    value, provenance = _provenance(eng, expression, {"r": "@r.output"})
    assert value == "INVENTED-3.9.0.tgz"
    assert provenance != "G"


BOOST_LEAVES = {
    "r81": {"release_date": "December 14th, 2022 17:44 GMT"},
    "r84": {"release_date": "December 13th, 2023"},
}


def test_ordinal_dates_parse_directly_and_grounded_ordinal_replace_is_grounded():
    eng = _engine_with_leaves("Extract ISO release dates.", BOOST_LEAVES)
    inputs = {"r81": "@r81.output", "r84": "@r84.output"}
    for expression in (
        "date_iso(r84['release_date'])",
        "date_iso(replace(r84['release_date'], 'th,', ','))",
        (
            "date_iso(replace(join([get(split(r81['release_date'], ' '), 0), "
            "get(split(r81['release_date'], ' '), 1), get(split(r81['release_date'], ' '), 2)], ' '), 'th,', ','))"
        ),
    ):
        value, provenance = _provenance(eng, expression, inputs)
        assert value in {"2022-12-14", "2023-12-13"}
        assert provenance == "G", expression


def test_non_ordinal_or_nondigit_replace_inside_date_parse_is_not_grounded():
    eng = _engine_with_leaves("Extract ISO release dates.", BOOST_LEAVES)
    inputs = {"r84": "@r84.output"}
    for expression in (
        "date_iso(replace(r84['release_date'], 'th,', ', '))",
        "date_iso(replace(r84['release_date'], 'December', 'Dec'))",
    ):
        value, provenance = _provenance(eng, expression, inputs)
        assert isinstance(value, str)
        assert provenance != "G", expression

    value, provenance = _provenance(
        _engine_with_leaves("Read text.", {"x": {"text": "smith, 2023"}}),
        "replace(x['text'], 'th,', ',')",
        {"x": "@x.output"},
    )
    assert value == "smi, 2023"
    assert provenance != "G"
