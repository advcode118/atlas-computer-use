"""Integration contract for Pilot's opt-in zero-LLM table replay."""
import socket
from concurrent.futures import Future
from types import SimpleNamespace

import pytest
from render_fixture import render_fixture

from atlas.compass import rendered_table
from atlas.compass.engine import triage
from atlas.compass.models import GoalSpec
from atlas.compass.pageweb import BrowserThread
from atlas.compass.pilot import Pilot, Programs

pytestmark = pytest.mark.usefixtures("rejected_table_candidate")

URL = "https://example.org/items"
OTHER_URL = "https://example.org/other-items"
EXPLICIT_GOAL = f"On {URL}, what is the Price for Name = Blue Widget?"
REWORDED_GOAL = f"From {URL}, return the Price where Name is Blue Widget."
IMPLICIT_GREEN_GOAL = f"On {URL}, find the Price for Green Widget."

TABLE_HTML = (
    "<table><thead><tr><th>Name</th><th>Price</th></tr></thead><tbody>"
    "<tr><td>Blue Widget</td><td>$12</td></tr>"
    "<tr><td>Green Widget</td><td>$14</td></tr>"
    "</tbody></table>"
)
CHANGED_TABLE_HTML = TABLE_HTML.replace("$12", "$13").replace("$14", "$15")
AMBIGUOUS_TABLE_HTML = (
    "<table><thead><tr><th>Name</th><th>Price</th></tr></thead><tbody>"
    "<tr><td>Blue Widget</td><td>$12</td></tr>"
    "<tr><td>Blue Widget</td><td>$13</td></tr>"
    "</tbody></table>"
)
REORDERED_TABLE_HTML = (
    "<table><thead><tr><th>Price</th><th>Name</th></tr></thead><tbody>"
    "<tr><td>$12</td><td>Blue Widget</td></tr>"
    "<tr><td>$14</td><td>Green Widget</td></tr>"
    "</tbody></table>"
)


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    # Windows asyncio sets up a local socket pair when the Playwright event loop starts.
    thread = BrowserThread.shared()
    try:
        thread.run(lambda _browser: None)
    finally:
        thread.done()

    def closed(*_args, **_kwargs):
        raise OSError("network is closed for table replay tests")

    monkeypatch.setattr(socket, "create_connection", closed)
    monkeypatch.setattr(socket, "getaddrinfo", closed)
    monkeypatch.setattr(socket.socket, "connect", closed)


def install_live_table(monkeypatch, body=TABLE_HTML):
    """Serve changing Chromium responses through Pilot's first-look seam."""
    live = {"url": URL, "body": body, "headers": {}}

    def first_look(self, goal, approved, deadline, cache):
        page = render_fixture(live["url"], live["body"], live["headers"])
        future = Future()
        future.set_result(page)
        cache[live["url"]] = future
        return [page]

    monkeypatch.setattr(Pilot, "_first_look", first_look)
    return live


def fake_cold_complete():
    """A fast local cold solver whose sentinel abstention proves it was invoked."""
    state = {"calls": 0}

    def complete(model, system, messages, **kwargs):
        state["calls"] += 1
        return {"text": "CANNOT_ANSWER: cold fallback sentinel", "attempts": 1, "usd": 0.0}

    return complete, state


def enabled_pilot(tmp_path, complete, *, solvers=None):
    options = {"programs": Programs(tmp_path), "complete": complete, "table_replay": True}
    if solvers is not None:
        options["solvers"] = solvers
    return Pilot(**options)


def assert_verified_receipt(result, url=URL):
    assert any(
        receipt.get("final_url") == url and receipt.get("verified") is True and receipt.get("http_status") == 200
        for receipt in result.receipts
    )


def assert_cold_fallback(result, state):
    assert result.status == "abstained"
    assert result.result is None
    assert "cold fallback sentinel" in (result.reason or "")
    assert state["calls"] == 1
    assert result.leaf_llm_calls == 1
    assert result.metadata.get("table_replay") not in {"learned", "hit"}


def learn_plan(tmp_path, complete):
    result = enabled_pilot(tmp_path, complete, solvers=1).run(EXPLICIT_GOAL, max_time_s=20)
    assert result.status == "completed"
    assert result.metadata["table_replay"] == "learned"
    return result


def test_explicit_table_lookup_learns_without_llm_calls(tmp_path, monkeypatch):
    install_live_table(monkeypatch)
    complete, state = fake_cold_complete()

    result = Pilot(programs=Programs(tmp_path), complete=complete, table_replay=True).run(EXPLICIT_GOAL, max_time_s=20)

    assert result.status == "completed"
    assert result.result == {"answer": "$12"}
    assert result.metadata["table_replay"] == "learned"
    assert result.leaf_llm_calls == 0
    assert state["calls"] == 0
    assert_verified_receipt(result)


def test_reworded_and_implicit_queries_hit_the_plan_with_live_values(tmp_path, monkeypatch):
    live = install_live_table(monkeypatch)
    complete, state = fake_cold_complete()
    assert learn_plan(tmp_path, complete).result == {"answer": "$12"}

    live["body"] = CHANGED_TABLE_HTML
    reworded = enabled_pilot(tmp_path, complete).run(REWORDED_GOAL, max_time_s=20)
    assert reworded.status == "completed"
    assert reworded.result == {"answer": "$13"}
    assert reworded.metadata["table_replay"] == "hit"
    assert not reworded.metadata["table_evidence"]["implicit_key"]
    assert reworded.leaf_llm_calls == 0
    assert_verified_receipt(reworded)

    implicit = enabled_pilot(tmp_path, complete).run(IMPLICIT_GREEN_GOAL, max_time_s=20)
    assert implicit.status == "completed"
    assert implicit.result == {"answer": "$15"}
    assert implicit.metadata["table_replay"] == "hit"
    assert implicit.metadata["table_evidence"]["implicit_key"]
    assert implicit.leaf_llm_calls == 0
    assert_verified_receipt(implicit)
    assert state["calls"] == 0


def test_triage_no_reuse_bypasses_saved_plans_and_honors_keyword_override(tmp_path, monkeypatch):
    install_live_table(monkeypatch)
    complete, state = fake_cold_complete()
    monkeypatch.setenv("ATLAS_COMPASS_ENGINE", "pilot")
    monkeypatch.setenv("ATLAS_PILOT_TABLE_REPLAY", "1")
    monkeypatch.setenv("ATLAS_PLAN_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr("atlas.compass.pilot.llm.call", complete)
    programs = Programs(tmp_path)
    programs.save(programs.key(EXPLICIT_GOAL, False), {"stop": "old exact plan"})
    result = triage(EXPLICIT_GOAL, plan_reuse=False)
    assert result.result == {"answer": "$12"}
    assert result.metadata["table_replay"] == "direct"
    assert result.metadata["plan_reuse"] == "disabled"
    assert not list(programs.root.glob("table-*.json"))

    assert triage(GoalSpec(REWORDED_GOAL, plan_reuse=False), plan_reuse=True).metadata["table_replay"] == "learned"
    assert triage(IMPLICIT_GREEN_GOAL).metadata["table_replay"] == "hit"
    assert state["calls"] == 0
    for result in (triage(GoalSpec(IMPLICIT_GREEN_GOAL, plan_reuse=False)),
                   triage(GoalSpec(IMPLICIT_GREEN_GOAL), plan_reuse=False)):
        assert result.status == "abstained" and result.leaf_llm_calls > 0
        assert result.metadata["plan_reuse"] == "disabled"


def test_direct_control_keeps_exact_reuse_but_neither_learns_nor_uses_layouts(tmp_path, monkeypatch):
    monkeypatch.setenv("ATLAS_PILOT_TABLE_REPLAY", "direct")
    install_live_table(monkeypatch)
    complete, state = fake_cold_complete()
    programs = Programs(tmp_path)
    pilot = Pilot(programs=programs, complete=complete, solvers=1)
    result = pilot.run(EXPLICIT_GOAL)
    assert result.result == {"answer": "$12"} and result.metadata["table_replay"] == "direct"
    assert not list(programs.root.glob("*.json"))
    learn_plan(tmp_path, complete)
    assert_cold_fallback(pilot.run(IMPLICIT_GREEN_GOAL), state)
    programs.save(programs.key(EXPLICIT_GOAL, False), {"stop": "existing stop"})
    assert pilot.run(EXPLICIT_GOAL).status == "approval_required"


def test_table_replay_is_off_by_default(tmp_path, monkeypatch):
    monkeypatch.delenv("ATLAS_PILOT_TABLE_REPLAY", raising=False)
    install_live_table(monkeypatch)
    complete, state = fake_cold_complete()

    result = Pilot(programs=Programs(tmp_path), complete=complete, solvers=1).run(EXPLICIT_GOAL, max_time_s=20)

    assert_cold_fallback(result, state)


@pytest.mark.parametrize("body", [
    '<style>.old{display:none}</style>' + TABLE_HTML.replace("$12", '<span class="old">$19</span>$12'),
    '<link rel="alternate StyleSheet" href="/prices.css">' + TABLE_HTML,
    TABLE_HTML.replace("$12", '<span style="opacity:0%">$19</span>$12'),
    '<div style="visibility:collapse">' + TABLE_HTML + "</div>",
    TABLE_HTML.replace("<thead>", '<colgroup><col><col style="visibility:collapse"></colgroup><thead>'),
    TABLE_HTML.replace("$12", "Loading..."),
    TABLE_HTML.replace("$12", "Please wait"),
    TABLE_HTML.replace("$12", "N/A"),
    TABLE_HTML.replace("<tbody>", '<tbody aria-busy="true">'),
    "<body onload='update()'>" + TABLE_HTML + "</body>",
    '<meta http-equiv="refresh" content="1">' + TABLE_HTML,
    "x" * 610 + TABLE_HTML.replace("$12", "$19") + "<script>document.querySelector('td + td').textContent='$12'</script>",
])
def test_unverified_table_neither_answers_nor_teaches_a_plan(tmp_path, monkeypatch, body):
    install_live_table(monkeypatch, body)
    complete, state = fake_cold_complete()
    pilot = enabled_pilot(tmp_path, complete, solvers=1)
    assert_cold_fallback(pilot.run(EXPLICIT_GOAL), state)
    assert not list(pilot.programs.root.glob("*.json"))


@pytest.mark.parametrize("body", [
    TABLE_HTML + '<div style="position:fixed;inset:0;background:white;pointer-events:none">$99</div>',
    TABLE_HTML.replace("<table>", '<table aria-label="Green Widget is $99">'),
    TABLE_HTML.replace("<tr><td>Green", '<tr aria-label="Green Widget is $99"><td>Green'),
    TABLE_HTML.replace("$14", '<a href="#" title="Now $99">$14</a>'),
    TABLE_HTML.replace("$14", '<span aria-description="Now $99">$14</span>'),
    TABLE_HTML.replace("<td>$14", '<td aria-describedby="oldprice">$14') +
    '<span id="oldprice" hidden>Outdated, actual price is $99</span>',
    TABLE_HTML.replace("<td>$14", '<td headers="product">$14').replace("<th>Name", '<th id="product">Name'),
    TABLE_HTML.replace("<td>$14</td>", '<td bgcolor="#fff"><font color="#fff">$19</font>$15</td>'),
    '<body text="white" bgcolor="white">' + TABLE_HTML + "</body>",
    TABLE_HTML.replace("$14", "&#8203;"),
    TABLE_HTML.replace("$14", "Loading...&#8203;"),
    TABLE_HTML.replace("$14", "&ZeroWidthSpace;"),
    TABLE_HTML.replace("$14", "Loading...&ZeroWidthSpace;"),
    TABLE_HTML.replace("$14", "$1&InvisibleTimes;4"),
    TABLE_HTML.replace("$14", "Loading...&#xfe0f;"),
    TABLE_HTML.replace("$14", "&#x2800;"),
    "<video controls>" + TABLE_HTML + "</video>",
    "<audio>" + TABLE_HTML + "</audio>",
    "<datalist>" + TABLE_HTML + "</datalist>",
    "<canvas>" + TABLE_HTML + "</canvas>",
    '<div><template shadowrootmode="open">Green Widget: $15</template>' + TABLE_HTML + "</div>",
    '<div><template shadowrootmode="closed"></template>' + TABLE_HTML + "</div>",
    '<details name="g" open>Current</details><details name="g" open><summary>Old</summary>' + TABLE_HTML + "</details>",
])
@pytest.mark.parametrize("warm", [False, True], ids=["direct", "implicit-replay"])
def test_unseen_cell_content_falls_back_even_with_a_matching_layout(tmp_path, monkeypatch, body, warm):
    live = install_live_table(monkeypatch)
    complete, state = fake_cold_complete()
    if warm:
        learn_plan(tmp_path, complete)
    live["body"] = body
    goal = IMPLICIT_GREEN_GOAL if warm else EXPLICIT_GOAL.replace("Blue Widget", "Green Widget")
    pilot = enabled_pilot(tmp_path, complete, solvers=1)
    assert_cold_fallback(pilot.run(goal), state)
    assert len(list(pilot.programs.root.glob("table-*.json"))) == int(warm)


@pytest.mark.parametrize("warm", [False, True])
def test_pending_http_refresh_is_not_proof(tmp_path, monkeypatch, warm):
    live = install_live_table(monkeypatch)
    complete, state = fake_cold_complete()
    if warm:
        learn_plan(tmp_path, complete)
    live["headers"] = {"Refresh": "1; url=/items/fresh"}
    result = enabled_pilot(tmp_path, complete, solvers=1).run(IMPLICIT_GREEN_GOAL if warm else EXPLICIT_GOAL)
    assert_cold_fallback(result, state)


def test_read_deadline_includes_validation_of_captured_cells(monkeypatch):
    page = render_fixture(URL, TABLE_HTML)
    clock = SimpleNamespace(now=0.0)
    lookup = rendered_table.lookup_table

    def slow_lookup(*args, **kwargs):
        hit = lookup(*args, **kwargs)
        assert hit.answer == "$14"
        clock.now += 0.5
        return hit

    monkeypatch.setattr(rendered_table, "time", SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(rendered_table, "open_table_page", lambda *args, **kwargs: page)
    monkeypatch.setattr(rendered_table, "lookup_table", slow_lookup)
    args = dict(key="Name", value="Green Widget", field="Price")
    assert rendered_table.read_table(URL, timeout_s=0.4, **args) is None
    assert rendered_table.read_table(URL, timeout_s=1, **args).answer == "$14"


def test_units_are_case_sensitive_even_on_a_saved_layout(tmp_path, monkeypatch):
    install_live_table(monkeypatch, TABLE_HTML.replace("Price", "MW"))
    complete, state = fake_cold_complete()
    pilot = enabled_pilot(tmp_path, complete, solvers=1)
    assert pilot.run(EXPLICIT_GOAL.replace("Price", "MW")).status == "completed"
    assert_cold_fallback(pilot.run(REWORDED_GOAL.replace("Price", "mW")), state)


def test_ambiguous_key_rows_are_uncertain_and_use_the_cold_solver(tmp_path, monkeypatch):
    install_live_table(monkeypatch, AMBIGUOUS_TABLE_HTML)
    complete, state = fake_cold_complete()

    result = enabled_pilot(tmp_path, complete, solvers=1).run(EXPLICIT_GOAL, max_time_s=20)

    assert_cold_fallback(result, state)


def test_implicit_key_form_without_a_saved_explicit_plan_uses_the_cold_solver(tmp_path, monkeypatch):
    install_live_table(monkeypatch)
    complete, state = fake_cold_complete()

    result = enabled_pilot(tmp_path, complete, solvers=1).run(IMPLICIT_GREEN_GOAL, max_time_s=20)

    assert_cold_fallback(result, state)


def test_partial_drift_teaches_only_new_landmarks_then_requires_fresh_read(tmp_path, monkeypatch):
    live = install_live_table(monkeypatch)
    complete, state = fake_cold_complete()
    learn_plan(tmp_path, complete)
    pilot = enabled_pilot(tmp_path, complete, solvers=1)
    live["body"] = TABLE_HTML.replace(
        "<th>Price", "<th>Color</th><th>Price").replace("<td>$", "<td>Blue</td><td>$")
    partial = pilot.run(IMPLICIT_GREEN_GOAL)
    assert_cold_fallback(partial, state)
    assert partial.metadata["landmark_drift"] == "partial"
    plan, = pilot.programs.root.glob("table-*.json")
    text = plan.read_text(encoding="utf-8")
    assert "columnheader" in text and "Color" in text
    assert all(token not in text for token in ("$12", "$14", "Green Widget", "Blue Widget"))
    live["body"] = live["body"].replace("$14", "$92")
    current = pilot.run(IMPLICIT_GREEN_GOAL)
    assert current.metadata["landmark_drift"] == "match"
    assert current.result == {"answer": "$92"}


@pytest.mark.parametrize(("label", "qualifier"), [("Stock", "Per 100 units"), ("Model", "Box of 100")])
def test_scale_qualifier_cannot_be_learned_on_a_later_visit(tmp_path, monkeypatch, label, qualifier):
    live = install_live_table(monkeypatch)
    complete, state = fake_cold_complete()
    pilot = enabled_pilot(tmp_path, complete, solvers=1)
    learn_plan(tmp_path, complete)
    plan, = pilot.programs.root.glob("table-*.json")
    original = plan.read_bytes()
    live["body"] = TABLE_HTML.replace("<th>Price", f"<th>{label}</th><th>Price").replace(
        "<td>$", f"<td>{qualifier}</td><td>$")
    for goal in (IMPLICIT_GREEN_GOAL, IMPLICIT_GREEN_GOAL, EXPLICIT_GOAL):
        state["calls"] = 0
        assert_cold_fallback(pilot.run(goal), state)
        assert plan.read_bytes() == original
    state["calls"] = 0
    assert_cold_fallback(pilot.run(EXPLICIT_GOAL, plan_reuse=False), state)


def test_personalisation_disables_both_layout_and_legacy_program_paths(tmp_path, monkeypatch):
    live = install_live_table(monkeypatch)
    complete, state = fake_cold_complete()
    pilot = enabled_pilot(tmp_path, complete, solvers=1)
    learn_plan(tmp_path, complete)
    pilot.programs.save(pilot.programs.key(IMPLICIT_GREEN_GOAL, False),
                        {"program": "old", "answer": {"answer": "$14"}})
    monkeypatch.setattr(pilot, "_replay", lambda *a: pytest.fail("legacy answer replay"))
    live["body"] = "<h1>Your feed</h1>" + TABLE_HTML
    result = pilot.run(IMPLICIT_GREEN_GOAL)
    assert_cold_fallback(result, state)
    assert result.metadata["volatility"] == "high"


def test_unparsed_goal_never_uses_legacy_positional_answer(tmp_path, monkeypatch):
    install_live_table(monkeypatch, TABLE_HTML.replace("Blue Widget", "Red Widget").replace(
        "Green Widget", "Blue Widget").replace("$14", "$99"))
    complete, state = fake_cold_complete()
    pilot = enabled_pilot(tmp_path, complete, solvers=1)
    goal = f"Check {URL} and give the Price of Blue Widget"
    pilot.programs.save(pilot.programs.key(goal, False), {
        "program": "def solve(web):\n    return {'answer': web.get(url).tables[0].rows[0][1]}",
        "answer": {"answer": "$12"},
    })
    monkeypatch.setattr(pilot, "_replay", lambda *a: pytest.fail("ran positional answer program"))
    assert_cold_fallback(pilot.run(goal), state)


def test_a_stale_ordered_schema_does_not_hit(tmp_path, monkeypatch):
    live = install_live_table(monkeypatch)
    complete, state = fake_cold_complete()
    learn_plan(tmp_path, complete)
    assert state["calls"] == 0

    live["body"] = REORDERED_TABLE_HTML
    result = enabled_pilot(tmp_path, complete, solvers=1).run(IMPLICIT_GREEN_GOAL, max_time_s=20)

    assert_cold_fallback(result, state)


def test_a_plan_for_another_url_does_not_hit(tmp_path, monkeypatch):
    live = install_live_table(monkeypatch)
    complete, state = fake_cold_complete()
    learn_plan(tmp_path, complete)
    assert state["calls"] == 0

    live["url"] = OTHER_URL
    goal = IMPLICIT_GREEN_GOAL.replace(URL, OTHER_URL)
    result = enabled_pilot(tmp_path, complete, solvers=1).run(goal, max_time_s=20)

    assert_cold_fallback(result, state)


def test_implicit_lookup_cannot_select_between_different_rows_by_name_and_model(tmp_path, monkeypatch):
    body = TABLE_HTML.replace("<th>Price</th>", "<th>Price</th><th>Model</th>")
    body = body.replace("$12</td>", "$12</td><td>Green Widget</td>").replace("$14</td>", "$14</td><td>G2</td>")
    install_live_table(monkeypatch, body)
    complete, state = fake_cold_complete()
    learn_plan(tmp_path, complete)
    result = enabled_pilot(tmp_path, complete, solvers=1).run(IMPLICIT_GREEN_GOAL)
    assert_cold_fallback(result, state)


def test_implicit_lookup_cannot_change_the_requested_column(tmp_path, monkeypatch):
    body = TABLE_HTML.replace("<th>Price</th>", "<th>Price</th><th>Stock</th>")
    install_live_table(monkeypatch, body.replace("</td></tr>", "</td><td>In stock</td></tr>"))
    complete, state = fake_cold_complete()
    learn_plan(tmp_path, complete)
    result = enabled_pilot(tmp_path, complete, solvers=1).run(IMPLICIT_GREEN_GOAL.replace("Price", "Stock"))
    assert_cold_fallback(result, state)


def test_an_unapproved_plan_is_not_replayed_when_commits_are_approved(tmp_path, monkeypatch):
    install_live_table(monkeypatch)
    complete, state = fake_cold_complete()
    learn_plan(tmp_path, complete)
    assert state["calls"] == 0

    result = enabled_pilot(tmp_path, complete, solvers=1).run(IMPLICIT_GREEN_GOAL, commit_approved=True, max_time_s=20)

    assert_cold_fallback(result, state)
