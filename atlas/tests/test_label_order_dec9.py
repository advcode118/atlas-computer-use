"""Planner-written goal labels in count comparisons and full sorted orders (v5 M3/L3/L6 live shapes)."""

from atlas.compass import compute, engine


def _engine(goal, leaves):
    """leaves: id -> (start_url, task, output). Registers value + run_step trace like a live leaf."""
    eng = engine.CompassEngine()
    eng._goal_text = goal
    for action_id, (url, task, output) in leaves.items():
        action = engine.CompassAction(type="run_step", id=action_id, start_url=url, task=task)
        eng._record_value_trace(action, status="ok", output=output, receipt={"output": output}, grounded=True)
        eng.values[action_id] = {"status": "ok", "grounded": True, "receipt_origin": action_id, "output": output}
    return eng


def _prov(eng, expression, inputs):
    action = engine.CompassAction(type="compute", inputs=inputs, expression=expression)
    resolved = eng._resolve_refs(inputs)
    value = compute.evaluate(expression, resolved)
    provenance, _origin = eng._compute_provenance(action, resolved, output_value=value)
    return value, provenance


JDK_GOAL = ("On openjdk.org, open /projects/jdk/20/ and /projects/jdk/21/. Count feature rows and name which "
            "release has more feature rows ('jdk20' or 'jdk21'). Return JSON keys: more_features_release, "
            "chronological_releases (ordered list of strings).")
JDK_TASK = "Extract the General Availability date and all feature table rows, preserving each feature title verbatim."


def _jdk_engine(goal=JDK_GOAL):
    return _engine(goal, {
        "jdk20": ("https://openjdk.org/projects/jdk/20/", JDK_TASK,
                  {"ga_date": "2023-03-21", "features": [{"title": f"f{i}"} for i in range(7)]}),
        "jdk21": ("https://openjdk.org/projects/jdk/21/", JDK_TASK,
                  {"ga_date": "2023-09-19", "features": [{"title": f"g{i}"} for i in range(15)]}),
    })


JDK_INPUTS = {"a": "@jdk20.output", "b": "@jdk21.output"}


def test_count_pair_goal_choice_binds_each_label_to_its_own_leaf():
    value, prov = _prov(_jdk_engine(), "'jdk21' if len(b['features']) > len(a['features']) else 'jdk20'", JDK_INPUTS)
    assert value == "jdk21" and prov == "G"


def test_count_pair_with_swapped_labels_is_not_grounded():
    value, prov = _prov(_jdk_engine(), "'jdk20' if len(b['features']) > len(a['features']) else 'jdk21'", JDK_INPUTS)
    assert value == "jdk20" and prov != "G"


def test_count_pair_over_the_same_container_or_mixed_with_an_existence_floor_is_not_grounded():
    eng = _jdk_engine()
    for expr in (
        "'jdk21' if len(b['features']) > len(b['features']) else 'jdk20'",
        "'jdk21' if len(b['features']) > len(a['features']) and len(a['features']) > 0 else 'jdk20'",
        "'jdk21' if len(b['features']) == len(a['features']) else 'jdk20'",
    ):
        _value, prov = _prov(eng, expr, JDK_INPUTS)
        assert prov != "G", expr


def test_full_chronological_sort_of_bound_labels_is_grounded():
    expr = ("pluck(sorted([{'release': 'jdk20', 'date': date_iso(a['ga_date'])}, "
            "{'release': 'jdk21', 'date': date_iso(b['ga_date'])}], key='date'), 'release')")
    value, prov = _prov(_jdk_engine(), expr, JDK_INPUTS)
    assert value == ["jdk20", "jdk21"]
    assert prov == ["G", "G"] or prov == "G"


def test_full_sort_in_the_wrong_direction_or_without_order_words_is_not_grounded():
    expr = ("pluck(sorted([{'release': 'jdk20', 'date': date_iso(a['ga_date'])}, "
            "{'release': 'jdk21', 'date': date_iso(b['ga_date'])}], key='date', reverse=True), 'release')")
    _value, prov = _prov(_jdk_engine(), expr, JDK_INPUTS)
    assert prov != "G" and prov != ["G", "G"]
    no_order = JDK_GOAL.replace("chronological_releases (ordered list of strings)", "releases (list of strings)")
    asc = expr.replace(", reverse=True", "")
    _value, prov = _prov(_jdk_engine(no_order), asc, JDK_INPUTS)
    assert prov != "G" and prov != ["G", "G"]


def test_full_sort_with_swapped_labels_is_not_grounded():
    expr = ("pluck(sorted([{'release': 'jdk21', 'date': date_iso(a['ga_date'])}, "
            "{'release': 'jdk20', 'date': date_iso(b['ga_date'])}], key='date'), 'release')")
    _value, prov = _prov(_jdk_engine(), expr, JDK_INPUTS)
    assert prov != "G" and prov != ["G", "G"]


def test_full_sort_with_tied_keys_is_not_grounded():
    eng = _engine(JDK_GOAL, {
        "jdk20": ("https://openjdk.org/projects/jdk/20/", JDK_TASK, {"ga_date": "2023-03-21", "features": []}),
        "jdk21": ("https://openjdk.org/projects/jdk/21/", JDK_TASK, {"ga_date": "2023-03-21", "features": []}),
    })
    expr = ("pluck(sorted([{'release': 'jdk20', 'date': date_iso(a['ga_date'])}, "
            "{'release': 'jdk21', 'date': date_iso(b['ga_date'])}], key='date'), 'release')")
    _value, prov = _prov(eng, expr, JDK_INPUTS)
    assert prov != "G" and prov != ["G", "G"]


SYN_GOAL = ("Count JDK 21 feature rows, count all rows in the VLC 2.2.x, 2.1.x, and 2.0.x branch sections combined, and "
            "count all wl_* interface sections. Identify the largest and smallest count using labels jdk21_features, "
            "vlc_2x_branch_rows, and wayland_interfaces, and order those labels by count descending.")


def _syn_engine():
    return _engine(SYN_GOAL, {
        "jdk": ("https://openjdk.org/projects/jdk/21/",
                "Extract every feature row in the JDK 21 Features section, with its JEP identifier and title.",
                {"rows": list(range(15))}),
        "vlc": ("https://www.videolan.org/vlc/releases/",
                "Extract all release rows from the 2.2.x, 2.1.x, and 2.0.x branch sections, preserving each row.",
                {"rows": list(range(19))}),
        "way": ("https://wayland.freedesktop.org/docs/html/apa.html",
                "Extract every wl_* interface section heading in the protocol specification.",
                {"rows": list(range(23))}),
    })


SYN_INPUTS = {"j": "@jdk.output.rows", "v": "@vlc.output.rows", "w": "@way.output.rows"}


def _syn_expr(labels=("jdk21_features", "vlc_2x_branch_rows", "wayland_interfaces")):
    return ("pluck(sorted([{'label': '%s', 'count': len(j)}, {'label': '%s', 'count': len(v)}, "
            "{'label': '%s', 'count': len(w)}], key='count', reverse=True), 'label')" % labels)


def test_descending_sort_binds_summary_labels_by_distinctive_leaf_words():
    value, prov = _prov(_syn_engine(), _syn_expr(), SYN_INPUTS)
    assert value == ["wayland_interfaces", "vlc_2x_branch_rows", "jdk21_features"]
    assert prov == ["G", "G", "G"] or prov == "G"


def test_descending_sort_with_swapped_summary_labels_is_not_grounded():
    for labels in (("vlc_2x_branch_rows", "jdk21_features", "wayland_interfaces"),
                   ("jdk21_features", "wayland_interfaces", "vlc_2x_branch_rows")):
        _value, prov = _prov(_syn_engine(), _syn_expr(labels), SYN_INPUTS)
        assert prov != "G" and prov != ["G", "G", "G"], labels


def test_distinctive_words_refuse_a_leaf_that_names_another_contestant():
    assert engine._distinctive_label_words_bind(
        "vlc_2x_branch_rows", {"vlc_2x_branch_rows", "wayland_interfaces"},
        engine._label_word_set("vlc releases and wayland notes"), [engine._label_word_set("wayland spec")]) is False
    assert engine._distinctive_label_words_bind(
        "vlc_2x_branch_rows", {"vlc_2x_branch_rows", "wayland_interfaces"},
        engine._label_word_set("vlc releases branch"), [engine._label_word_set("wayland spec")]) is True
    assert engine._distinctive_label_words_bind(
        "vlc_2x_branch_rows", {"vlc_2x_branch_rows", "wayland_interfaces"},
        engine._label_word_set("vlc releases branch"), []) is False


OLY_GOAL = ("On www.olympedia.org, open /countries/USA/editions/33 and /countries/NOR/editions/33. Count Gold rows for the "
            "United States and Norway and identify which country has more gold rows. Return JSON keys: more_gold_country.")
OLY_TASK = "Extract all medal-labeled result rows with the Gold, Silver, or Bronze label."


def _oly_engine(usa_title="Olympedia – United States at the 1948 Winter Olympics",
                nor_title="Olympedia – Norway at the 1948 Winter Olympics"):
    eng = engine.CompassEngine()
    eng._goal_text = OLY_GOAL
    leaves = {"usa": ("https://www.olympedia.org/countries/USA/editions/33", usa_title, ["Gold"] * 3),
              "nor": ("https://www.olympedia.org/countries/NOR/editions/33", nor_title, ["Gold"] * 4)}
    for action_id, (url, title, medals) in leaves.items():
        output = [{"medal": m} for m in medals]
        action = engine.CompassAction(type="run_step", id=action_id, start_url=url, task=OLY_TASK)
        eng._record_value_trace(action, status="ok", output=output,
                                receipt={"output": output, "final_title": title}, grounded=True)
        eng.values[action_id] = {"status": "ok", "grounded": True, "receipt_origin": action_id, "output": output}
    return eng


OLY_INPUTS = {"usa": "@usa.output", "nor": "@nor.output"}
OLY_EXPR = ("'%s' if len(where(nor, 'medal', '==', 'Gold')) > len(where(usa, 'medal', '==', 'Gold')) "
            "else '%s'")


def test_page_title_binds_country_labels_to_code_urls():
    value, prov = _prov(_oly_engine(), OLY_EXPR % ("Norway", "United States"), OLY_INPUTS)
    assert value == "Norway" and prov == "G"


def test_page_title_does_not_ground_swapped_or_ambiguous_titles():
    _value, prov = _prov(_oly_engine(), OLY_EXPR % ("United States", "Norway"), OLY_INPUTS)
    assert prov != "G"
    both = "United States and Norway at the 1948 Winter Olympics"
    _value, prov = _prov(_oly_engine(usa_title=both, nor_title=both), OLY_EXPR % ("Norway", "United States"), OLY_INPUTS)
    assert prov != "G"


def test_long_page_export_cites_tail_lines_that_hold_extracted_values():
    from atlas.compass.models import export_page_excerpt
    from atlas.contract import FINAL_TEXT_EXPORT_CHARS
    page = "x" * FINAL_TEXT_EXPORT_CHARS + "\nunrelated tail line\ngit-2.40.0.tar.xz 13-Mar-2023 7M\n"
    out = export_page_excerpt(page, [{"file": "git-2.40.0.tar.xz"}])
    assert out.startswith("x" * 100) and "git-2.40.0.tar.xz 13-Mar-2023 7M" in out
    assert "unrelated tail line" not in out
    assert export_page_excerpt("short page", {"a": "zzz"}) == "short page"


SERIES_GOAL = ("On maven.apache.org open /docs/history.html. Compute the 3.5.0->3.5.4 and 3.9.0->3.9.5 spans and say which "
               "series has the longer span ('3.5_series' or '3.9_series'). Return JSON keys: longer_series_span.")


def _series_engine(rows=None):
    rows = rows or [{"version": "3.9.5", "date": "2023-10-04"}, {"version": "3.9.0", "date": "2023-01-31"},
                    {"version": "3.5.4", "date": "2018-06-21"}, {"version": "3.5.0", "date": "2017-04-07"}]
    return _engine(SERIES_GOAL, {"rel": ("https://maven.apache.org/docs/history.html", "Extract all release rows.", rows)})


def _span(a, b):
    return (f"date_diff_days(date_iso(first(where(r, 'version', '==', '{b}'))['date']), "
            f"date_iso(first(where(r, 'version', '==', '{a}'))['date']))")


def test_series_label_binds_when_each_span_uses_only_its_own_series_rows():
    expr = f"'3.5_series' if {_span('3.5.0', '3.5.4')} > {_span('3.9.0', '3.9.5')} else '3.9_series'"
    value, prov = _prov(_series_engine(), expr, {"r": "@rel.output"})
    assert value == "3.5_series" and prov == "G"


def test_series_label_swapped_or_mixed_series_is_not_grounded():
    swapped = f"'3.9_series' if {_span('3.5.0', '3.5.4')} > {_span('3.9.0', '3.9.5')} else '3.5_series'"
    _value, prov = _prov(_series_engine(), swapped, {"r": "@rel.output"})
    assert prov != "G"
    mixed = f"'3.5_series' if {_span('3.5.0', '3.9.0')} > {_span('3.9.0', '3.9.5')} else '3.9_series'"
    _value, prov = _prov(_series_engine(), mixed, {"r": "@rel.output"})
    assert prov != "G"


def test_positional_table_containers_are_structural_but_named_entities_are_not():
    eng = engine.CompassEngine()
    eng._goal_text = "Inspect the rows for 'Slalom, Women' and return slalom_women_champion."
    assert eng._subject_mismatch_in_path_parts(["20", "cells", "0"]) is None
    assert eng._subject_mismatch_in_path_parts(["columns", "2"]) is None
    assert eng._subject_mismatch_in_path_parts(["norway", "0", "name"]) == "norway"


def test_compound_container_with_goal_named_head_and_structural_tail_is_the_subject():
    eng = engine.CompassEngine()
    eng._goal_text = "Open /vlc/releases/ and the release-note pages; count the rows in the 2.2.x branch section."
    assert eng._subject_mismatch_in_path_parts(["release_rows", "0", "name"]) is None
    assert eng._subject_mismatch_in_path_parts(["norway_rows", "0", "name"]) == "norway_rows"
    assert eng._subject_mismatch_in_path_parts(["rows_release", "0", "name"]) == "rows_release"


def test_date_separator_swap_inside_a_numeric_date_stays_grounded_only_for_pure_dates():
    eng = _engine("Extract the General Availability date in ISO format. Return ga_date.", {
        "r": ("https://openjdk.org/projects/jdk/21/", "Extract GA date",
              {"ga": "2023/09/19", "note": "Released 2023/09/19 GA"})})
    assert _prov(eng, "date_iso(replace(r['ga'], '/', '-'))", {"r": "@r.output"}) == ("2023-09-19", "G")
    assert _prov(eng, "replace(r['note'], '/', '-')", {"r": "@r.output"})[1] != "G"
    assert _prov(eng, "replace(r['ga'], '/', 'x')", {"r": "@r.output"})[1] != "G"


def test_split_accepts_python_maxsplit():
    assert compute.evaluate("split(x, ':', 1)", {"x": "430:\tA: B"}) == ["430", "\tA: B"]


def test_ranking_by_a_list_valued_key_is_refused_instead_of_lexicographic():
    import pytest
    rows = [{"name": "wl_surface", "events": ["enter", "preferred_scale"]},
            {"name": "wl_pointer", "events": ["enter", "leave", "motion"]}]
    for expr in ("max(r, key='events')['name']", "sorted(r, key='events')", "max([r[0]['events'], r[1]['events']])"):
        with pytest.raises(compute.ComputeError):
            compute.evaluate(expr, {"r": rows})
    assert compute.evaluate("max([len(r[0]['events']), len(r[1]['events'])])", {"r": rows}) == 3


def test_attribute_container_whose_words_are_all_goal_wording_is_the_subject():
    eng = engine.CompassEngine()
    eng._goal_text = ("On airnav open /airport/KJFK. Count only Runway subsections and find the longest runway by the "
                      "feet dimension. Return runway_count, longest_runway_length_ft.")
    assert eng._subject_mismatch_in_path_parts(["runway_lengths_feet", "0"]) is None
    assert eng._subject_mismatch_in_path_parts(["taxiway_lengths_feet", "0"]) == "taxiway_lengths_feet"
    assert eng._subject_mismatch_in_path_parts(["runway_subsection_types", "0"]) is None
    assert eng._subject_mismatch_in_path_parts(["runway_lengths_lax", "0"]) == "runway_lengths_lax"
    assert eng._subject_mismatch_in_path_parts(["rows_runway", "0"]) == "rows_runway"


def test_ranked_list_output_must_come_from_sorted_not_page_order():
    import pytest
    from atlas.compass.compute import ComputeError, evaluate_with_provenance
    rows = [{"n": 1, "name": "Katrina", "w": 150}, {"n": 2, "name": "Rita", "w": 155}, {"n": 3, "name": "Wilma", "w": 160},
            {"n": 4, "name": "Arlene", "w": 60}]
    goal = "Rank storms by maximum winds descending. Return top_three_wind_storms (ordered list of strings)."
    bad = "{'top_three_wind_storms': pluck(where(rows, 'w', '>=', 150), 'name')}"
    with pytest.raises(ComputeError, match="must be produced by sorted"):
        evaluate_with_provenance(bad, {"rows": rows}, input_origins={"rows": "r"}, goal_text=goal)
    good = ("{'top_three_wind_storms': [sorted(rows, key='w', reverse=True)[0]['name'], "
            "sorted(rows, key='w', reverse=True)[1]['name'], sorted(rows, key='w', reverse=True)[2]['name']]}")
    out = evaluate_with_provenance(good, {"rows": rows}, input_origins={"rows": "r"}, goal_text=goal)
    assert out.value == {"top_three_wind_storms": ["Wilma", "Rita", "Katrina"]}
    # no ranking language in the goal, or a non-order key: page order stays allowed
    evaluate_with_provenance("{'names': pluck(rows, 'name')}", {"rows": rows}, input_origins={"rows": "r"}, goal_text=goal)
    evaluate_with_provenance(bad, {"rows": rows}, input_origins={"rows": "r"}, goal_text="List the storms on the page.")
    # page/table order and an already-ranked input stay allowed (dev v6 L2: top_three_teams by table order)
    evaluate_with_provenance("{'top_three_teams': [rows[0]['name'], rows[1]['name']], 'descending_x': pluck(rows, 'name')}",
                             {"rows": rows}, input_origins={"rows": "r"}, goal_text=goal)


def test_ordering_number_like_text_of_different_lengths_is_refused():
    import pytest

    rows = [{"d": "13R/31L", "l": "14511"}, {"d": "4R/22L", "l": "8400"}]
    for expr in ("max(rows, key='l')['d']", "min(rows, key='l')['d']", "sorted(rows, key='l')[0]['d']",
                 "max(['8400', '14511'])"):
        with pytest.raises(compute.ComputeError, match="num"):
            compute.evaluate(expr, {"rows": rows})
    assert compute.evaluate("max(map(rows, 'x', {'d': x['d'], 'l': num(x['l'])}), key='l')['d']", {"rows": rows}) == "13R/31L"
    assert compute.evaluate("max(['2023-01-05', '2024-02-01'])", {}) == "2024-02-01"
    assert compute.evaluate("max(['10', '20'])", {}) == "20"
