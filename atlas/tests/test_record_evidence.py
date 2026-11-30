"""Record-bound evidence (recordbind.py + rt record snapshots): regression tests for every failure of the rejected
first attempt (atlas/exp-field-provenance), on localhost fixtures with real Chromium. No model calls: the
solve_script test uses a scripted fake writer/verifier."""
import copy
import http.server
import json
import threading
from pathlib import Path
from textwrap import dedent, indent
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest

from atlas import recordbind, runtime, store
from atlas import scriptgen as sg
from atlas.contract import StepSpec

ATLAS = Path(__file__).resolve().parents[1]
RT_SOURCE = (ATLAS / "atlas" / "rt.py").read_text(encoding="utf-8")

ROW = '<tr class="person"><td class="name">{}</td><td class="price">{}</td></tr>'
STATE = {"order": ["Alice Smith", "Brian Jones"]}
PRICES = {"Alice Smith": "$5", "Brian Jones": "$7"}


def table(rows):
    return "<table><tbody>" + "".join(ROW.format(n, p) for n, p in rows) + "</tbody></table>"


def page(title, body, head=""):
    return f"<html><head><title>{title}</title>{head}</head><body><main>{body}</main></body></html>"


PAGES = {
    "/people": lambda q: page("People", "<h1>People</h1><div class='layout'><section class='list'>"
                              + table([(n, PRICES[n]) for n in STATE["order"]])
                              + "</section><aside class='side'><p>Featured deal $9</p></aside></div>"),
    "/filtered": lambda q: page("People", "<h1>People</h1>" + table([("Brian Jones", "$7"), ("Carla Diaz", "$9")])
                                + "<ul class='others'><li><a href='/p/a1'>Alice Smith</a></li>"
                                  "<li><a href='/p/c3'>Carla Diaz</a></li></ul>"),
    "/list/1": lambda q: page("List 1", "<h1>List</h1>" + table([("Alice Smith", "$5"), ("Brian Jones", "$7")])
                              + "<a id='next' href='/list/2'>Next</a>"),
    "/list/2": lambda q: page("List 2", "<h1>List</h1>" + table([("Dana Lee", "$11"), ("Erik Moe", "$13")])),
    "/equal": lambda q: page("People", "<h1>People</h1>" + table([("Alice Smith", "$5"), ("Brian Jones", "$5")])),
    "/ids": lambda q: page("Parts", "<h1>Parts</h1><table><tbody>"
                           "<tr class='part'><td>123</td><td>Widget</td><td>$5</td></tr>"
                           "<tr class='part'><td>1234</td><td>Gadget</td><td>$7</td></tr>"
                           "<tr class='part'><td>00123</td><td>Gizmo</td><td>$9</td></tr></tbody></table>"),
    "/search": lambda q: page("Search", "<h1>Search</h1><input id='q' name='q' value=''>"
                              + table([("Alice Smith", "$5"), ("Brian Jones", "$7")])),
    "/account": lambda q: page("Account", "<h1>Account</h1><p>Signed out</p>"
                               "<input type='password' name='pw' value='hunter2'>"
                               "<input type='hidden' name='csrf' value='tok-secret-9'>"
                               "<input type='text' name='nick' value='Default Nick'>"),
    "/app": lambda q: page("App", "<h1>Dashboard</h1><nav><button id='b-billing'>Billing</button>"
                           "<button id='b-usage'>Usage</button></nav>"
                           "<div id='billing' class='panel' style='display:none'><p>Total <b>$12</b></p></div>"
                           "<div id='usage' class='panel'><p>Total <b>$3</b></p></div>"
                           "<script>for (const k of ['billing','usage']) document.getElementById('b-'+k)"
                           ".onclick = () => { for (const p of document.querySelectorAll('.panel'))"
                           " p.style.display = p.id === k ? 'block' : 'none'; };</script>"),
    "/p/x9f3": lambda q: page("Profile", "<h1>Alice Smith</h1><div class='facts'>"
                              "<div class='row'><span class='k'>Price</span> <span class='v'>$5</span></div>"
                              "<div class='row'><span class='k'>Stock</span> <span class='v'>3</span></div></div>"
                              "<aside><h3>Other people</h3><ul><li><a href='/p/q7'>Brian Jones</a></li>"
                              "<li><a href='/p/z2'>Carla Diaz</a></li></ul></aside>"),
    "/cards": lambda q: page("Cards", "<h1>Team</h1><div class='grid'>" + "".join(
        f"<div class='card'><div class='card-body'><div class='line'><span class='v'>{n}</span></div>"
        f"<div class='line'><span class='v'>{p}</span></div></div></div>"
        for n, p in (("Alice Smith", "$5"), ("Brian Jones", "$7"))) + "</div>"),
    "/split": lambda q: page("Split", "<h1>Prices</h1><table><tbody>"
                             "<tr class='person'><td>Alice Smith</td><td><span>$</span><span>5</span>.00</td></tr>"
                             "<tr class='person'><td>Brian Jones</td><td><span>$</span><span>7</span>.00</td></tr>"
                             "</tbody></table>"),
    "/kv": lambda q: page("Member", "<div class='card'><div class='line'><span>Alice Smith</span> <span>admin</span>"
                          "</div><div class='line'><span>Joined</span> <span>2020</span></div></div>"),
    "/winners": lambda q: page("Results", "<h1>Results</h1><table><tbody>"
                               "<tr class='result'><td>Alice Smith</td><td>12 pts</td><td class='badge'>"
                               "<svg class='icon' viewBox='0 0 8 8'><title>Winner</title><use href='#trophy'></use>"
                               "</svg></td></tr>"
                               "<tr class='result'><td>Brian Jones</td><td>9 pts</td><td class='badge'></td></tr>"
                               "<tr class='result'><td>Carla Diaz</td><td>7 pts</td><td class='badge'></td></tr>"
                               "</tbody></table>"),
    "/winners-class": lambda q: page("Results", "<h1>Results</h1><ul class='board'>"
                                     "<li class='entry is-winner' data-place='1'><b>Alice Smith</b> 12 pts</li>"
                                     "<li class='entry' data-place='2'><b>Brian Jones</b> 9 pts</li>"
                                     "<li class='entry not-winner' data-place='3'><b>Carla Diaz</b> 7 pts</li></ul>"),
    "/stock-data": lambda q: page("Stock", "<h1>Stock</h1><div class='grid'>"
                                  "<div class='item' data-in-stock='true'><span>Widget</span> <span>$5</span></div>"
                                  "<div class='item'><span>Gadget</span> <span>$7</span></div></div>"),
    "/striped": lambda q: page("People", "<h1>People</h1><table><tbody>"
                               "<tr class='row odd active'><td>Alice Smith</td><td class='price sale'>$5</td></tr>"
                               "<tr class='row even'><td>Brian Jones</td><td class='price'>$7</td></tr>"
                               "</tbody></table>"),
    "/json": lambda q: page("Data", "<h1>Data</h1><p id='s'>Loading</p>", head=(
        "<script>fetch('/api/people').then(r => r.json()).then(() => "
        "{ document.getElementById('s').textContent = 'Loaded'; });</script>")),
}


class Pages(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        parts = urlparse(self.path)
        if parts.path == "/api/people":
            body = json.dumps({"people": [{"name": "Alice Smith", "price": "5"},
                                          {"name": "Brian Jones", "price": "7"}]}).encode()
            ctype = "application/json"
        elif parts.path in PAGES:
            body = PAGES[parts.path](parse_qs(parts.query)).encode("utf-8")
            ctype = "text/html; charset=utf-8"
        else:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def site():
    STATE["order"] = ["Alice Smith", "Brian Jones"]
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Pages) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_port}"
        yield SimpleNamespace(base=base, host=f"127.0.0.1:{server.server_port}")
        server.shutdown()
        thread.join()


def run_script(tmp_path, body, rt_source=RT_SOURCE, name="s.py"):
    path = tmp_path / name
    path.write_text(rt_source + "\n\ndef run(page):\n" + indent(dedent(body).strip(), "    ") + "\n", encoding="utf-8")
    res = runtime.run_script(str(path))
    assert res["error"] is None, res["error"]
    return res


def answer_run(tmp_path, site, url, answer, extra=""):
    return run_script(tmp_path, f"""
        goto(page, {site.base + url!r})
        {extra}
        page.inner_text('body')
        return {answer!r}
    """)


def check(res, site, params=None, kind="extract_value", schema=None):
    spec = StepSpec(task="t", task_kind=kind, output_schema=schema)
    return sg.grounding(res, site.host, spec, params=params)


def mode(res):
    return (res.get("record_binding") or {}).get("mode")


# --- rejected-attempt scenario 1: records from different pages / reads without one container --------------------

def test_page_one_name_with_page_two_price_is_rejected(tmp_path, site):
    res = run_script(tmp_path, f"""
        goto(page, {site.base + '/list/1'!r})
        name = page.inner_text('tr.person >> nth=0 >> td.name')
        page.click('#next')
        page.wait_for_load_state('domcontentloaded')
        price = page.inner_text('tr.person >> nth=0 >> td.price')
        return [{{'name': name, 'price': price}}]
    """)
    assert res["answer"] == [{"name": "Alice Smith", "price": "$11"}]
    assert sg._legacy_grounding(copy.deepcopy(res), site.host, StepSpec(task="t", task_kind="extract_records")) is None
    why = check(res, site, kind="extract_records")
    assert why and "do not come from one record" in why and mode(res) == "record"
    docs = {snap["doc"] for snap in res["record_snapshots"]}
    assert len(docs) == 2  # one runtime-issued document id per main-frame navigation


def test_multi_page_answer_binds_each_record_within_its_own_document(tmp_path, site):
    res = run_script(tmp_path, f"""
        goto(page, {site.base + '/list/1'!r})
        first = {{'name': page.inner_text('tr.person >> nth=0 >> td.name'),
                  'price': page.inner_text('tr.person >> nth=0 >> td.price')}}
        page.click('#next')
        page.wait_for_load_state('domcontentloaded')
        second = {{'name': page.inner_text('tr.person >> nth=0 >> td.name'),
                   'price': page.inner_text('tr.person >> nth=0 >> td.price')}}
        return [first, second]
    """)
    assert check(res, site, kind="extract_records") is None
    binding = res["record_binding"]
    assert binding["mode"] == "record" and binding["coverage"] == "complete"
    assert len({item["document"] for item in binding["records"]}) == 2


def test_a_sidebar_value_is_not_part_of_the_record(tmp_path, site):
    res = answer_run(tmp_path, site, "/people", [{"name": "Alice Smith", "price": "$9"}])
    assert sg._legacy_grounding(copy.deepcopy(res), site.host, StepSpec(task="t", task_kind="extract_records")) is None
    why = check(res, site, kind="extract_records")
    assert why and "one record" in why
    res = answer_run(tmp_path, site, "/people", [{"name": "Alice Smith", "price": "$5"}])
    assert check(res, site, kind="extract_records") is None and mode(res) == "record"


def test_dict_answer_of_one_entity_gets_the_same_record_rule(tmp_path, site):
    res = answer_run(tmp_path, site, "/people", {"name": "Alice Smith", "price": "$7"})
    why = check(res, site)
    assert why and "answer values (name, price) do not come from one record" in why
    res = answer_run(tmp_path, site, "/people", {"name": "Alice Smith", "price": "$5"})
    assert check(res, site) is None and mode(res) == "record"


# --- scenario 2: identity is the selected record, not the page URL; equal values; numeric ids -------------------

def test_query_url_naming_alice_with_brians_row_is_rejected(tmp_path, site):
    res = answer_run(tmp_path, site, "/filtered?person=Alice%20Smith", "$7")
    assert sg._legacy_grounding(copy.deepcopy(res), site.host, StepSpec(task="t")) is None
    # base shape-target evidence accepts it when the donor URL mapped the slot to this query parameter
    bindings = sg._url_slot_bindings("Alice Smith", res["final_url"])
    assert bindings and sg._target_reflected("Alice Smith", res, bindings)
    why = check(res, site, params={"person": "Alice Smith"})
    assert why and "identity 'Alice Smith'" in why and "different record" in why
    # without any Alice on the page the identity is unproven: zero-call reuse must go to the verifier
    res = answer_run(tmp_path, site, "/people?person=Zoe%20Park", "$7")
    assert check(res, site, params={"person": "Zoe Park"}) is None and sg.identity_unproven(res)


def test_equal_prices_for_two_people_bind_to_the_identity_record(tmp_path, site):
    res = answer_run(tmp_path, site, "/equal", "$5")
    assert check(res, site, params={"person": "Brian Jones"}) is None
    assert res["record_binding"]["identity_bound"] is True
    assert "Brian Jones" in res["record_binding"]["records"][0]["container"]
    # nobody named Carla on the page: identity unproven, not a mismatch -> no reject, but no zero-call trust
    assert check(res, site, params={"person": "Carla Diaz"}) is None
    assert sg.identity_unproven(res) and "UNPROVEN" in sg.observe_text(res)


def test_numeric_id_is_a_whole_token_and_keeps_string_identity(tmp_path, site):
    for value, ok in (("$5", True), ("$7", False), ("$9", False)):
        res = answer_run(tmp_path, site, "/ids", value)
        assert (check(res, site, params={"id": "123"}) is None) is ok, value
    res = answer_run(tmp_path, site, "/ids", "$9")
    assert check(res, site, params={"id": "00123"}) is None  # "00123" is its own id
    res = answer_run(tmp_path, site, "/ids", "$5")
    assert check(res, site, params={"id": "00123"})


def test_string_123_never_matches_00123_in_record_resolution(tmp_path, site):
    res = answer_run(tmp_path, site, "/ids", {"code": "00123", "name": "Gizmo"})
    assert check(res, site) is None and mode(res) == "record"
    snap = recordbind._Snap(res["record_snapshots"][-1])
    hits = recordbind._dom_candidates(snap, "123", "string")
    assert [snap.node_text(i) for i in hits] == ["123"]
    assert [snap.node_text(i) for i in recordbind._dom_candidates(snap, "123", "number")] == ["123", "00123"]


# --- scenario 3: harness-owned capture; script-typed text and secrets are never evidence ------------------------

def test_script_typed_input_value_is_not_certified(tmp_path, site):
    res = run_script(tmp_path, f"""
        goto(page, {site.base + '/search'!r})
        page.fill('#q', 'Zed Zebra')
        return {{'name': page.input_value('#q'), 'price': '$5'}}
    """)
    for snap in res["record_snapshots"]:
        assert "Zed Zebra" not in snap["text"] and all("Zed" not in a[2] for a in snap["attrs"])
    check(res, site)
    assert mode(res) == "legacy"  # the typed value resolves in no harness record: never record-bound trust


def test_password_hidden_and_modified_inputs_are_not_captured(tmp_path, site):
    res = run_script(tmp_path, f"""
        goto(page, {site.base + '/account'!r})
        return 'Signed out'
    """)
    blob = json.dumps(res["record_snapshots"])
    assert "hunter2" not in blob and "tok-secret-9" not in blob
    assert "Default Nick" in blob  # an unmodified text input's server default is still a record attribute
    res = run_script(tmp_path, f"""
        goto(page, {site.base + '/account'!r})
        page.fill('input[name=nick]', 'Typed Nick')
        return 'Signed out'
    """)
    assert "Typed Nick" not in json.dumps(res["record_snapshots"])
    # the snapshot taken before the fill holds the server default; the one after it holds no value at all
    assert "Default Nick" not in json.dumps(res["record_snapshots"][-1])


def test_recorder_is_not_reachable_from_the_script():
    for name in ("RECORD_SNAPSHOT_JS", "RECORD_PROBE_JS", "RECORD_MAX_NODES", "_capture_after_script_call"):
        with pytest.raises(sg.GuardError):
            sg.guard(f"def run(page, params):\n    x = {name}\n    return 'a'\n")


# --- scenario 4/7: fallback is never weaker; value comparison ----------------------------------------------------

def test_without_snapshots_grounding_is_identical_to_legacy():
    base = {"answer": None, "error": None, "final_url": "https://example.test/p", "final_title": "T",
            "final_text": "Alice Smith $5\nBrian Jones $7\nIn stock yes"}
    cases = ["$5", "$6", "Alice Smith", {"name": "Alice Smith", "price": "$7"}, [{"name": "Nobody"}],
             {"in_stock": True}]
    for answer in cases:
        for kind in ("extract_value", "extract_records"):
            res = {**copy.deepcopy(base), "answer": copy.deepcopy(answer)}
            spec = StepSpec(task="t", task_kind=kind, output_schema={"in_stock": "boolean"})
            legacy = sg._legacy_grounding(copy.deepcopy(res), "example.test", spec)
            assert sg.grounding(res, "example.test", spec, params={"person": "Alice Smith"}) == legacy
            if legacy is None:
                assert res["record_binding"]["mode"] == "legacy"


def test_helper_free_script_with_unresolvable_value_falls_back_to_legacy_exactly(tmp_path, site):
    res = answer_run(tmp_path, site, "/people", {"name": "ALICE SMITH", "price": "$7"})  # case differs
    spec = StepSpec(task="t")
    legacy = sg._legacy_grounding(copy.deepcopy(res), site.host, spec)
    assert check(res, site) == legacy and mode(res) == "legacy"
    res = answer_run(tmp_path, site, "/people", "Nobody Here")
    assert check(res, site) == sg._legacy_grounding(copy.deepcopy(res), site.host, spec)


def test_boolean_needs_a_standalone_token_or_control_state_in_the_record(tmp_path, site):
    res = answer_run(tmp_path, site, "/people", {"name": "Alice Smith", "member": True})
    spec = StepSpec(task="t", output_schema={"member": "boolean"})
    assert sg.grounding(res, site.host, spec)  # legacy already refuses: no literal token anywhere
    snap = recordbind._Snap(res["record_snapshots"][-1])
    assert recordbind._dom_candidates(snap, True, "boolean") == []


def test_currency_is_directional_and_numbers_only_for_declared_fields(tmp_path, site):
    res = answer_run(tmp_path, site, "/people", {"name": "Alice Smith", "price": "5"})
    snap = recordbind._Snap(res["record_snapshots"][-1])
    # a string is located as a whole token: "5" is in "$5" but never inside "$15", "5.00" or "15"
    assert [snap.node_text(i) for i in recordbind._dom_candidates(snap, "5", "string")] == ["$5"]
    assert [snap.node_text(i) for i in recordbind._dom_candidates(snap, "5", "number")] == ["$5"]
    assert recordbind._dom_candidates(snap, "£5", "number") == []  # a pound claim never matches dollars
    assert recordbind._dom_candidates(snap, "USD 5", "number") == []  # a bare $ never proves USD


# --- scenario 6: ordinary reads must not regress ---------------------------------------------------------------

def test_spa_panel_label_is_not_an_identity_slot(tmp_path, site):
    res = answer_run(tmp_path, site, "/app", "$12", extra="page.click('#b-billing')")
    for params in ({"panel": "Billing"}, {"panel_name": "Billing"}, {"tab": "Billing"}):
        assert check(res, site, params=params) is None and mode(res) == "record"
        assert res["record_binding"]["identity"] == []


def test_detail_page_with_opaque_url_binds_identity_from_the_heading(tmp_path, site):
    res = answer_run(tmp_path, site, "/p/x9f3", {"price": "$5", "stock": "3"})
    assert check(res, site, params={"person": "Alice Smith"}) is None
    assert res["record_binding"]["identity_bound"] is True
    # Brian is only a sidebar list link: not this record's identity
    why = check(res, site, params={"person": "Brian Jones"})
    assert why and "identity 'Brian Jones'" in why


def test_nested_containers_of_one_logical_record_bind(tmp_path, site):
    res = answer_run(tmp_path, site, "/cards", [{"name": "Alice Smith", "price": "$5"},
                                                {"name": "Brian Jones", "price": "$7"}])
    assert check(res, site, kind="extract_records") is None and mode(res) == "record"
    res = answer_run(tmp_path, site, "/cards", [{"name": "Alice Smith", "price": "$7"}])
    assert check(res, site, kind="extract_records")


def test_value_split_across_children_binds_to_its_cell(tmp_path, site):
    res = answer_run(tmp_path, site, "/split", "$5.00")
    assert check(res, site, params={"person": "Alice Smith"}) is None and mode(res) == "record"
    res = answer_run(tmp_path, site, "/split", "$7.00")
    assert check(res, site, params={"person": "Alice Smith"})


def test_kv_lines_inside_one_card_are_one_record(tmp_path, site):
    res = answer_run(tmp_path, site, "/kv", {"name": "Alice Smith", "joined": "2020"})
    assert check(res, site) is None and mode(res) == "record"


def test_json_values_bind_to_one_response_object(tmp_path, site):
    res = run_script(tmp_path, f"""
        goto(page, {site.base + '/json'!r})
        page.wait_for_function("document.getElementById('s').textContent === 'Loaded'")
        return {{'name': 'Alice Smith', 'price': '7'}}
    """)
    assert res.get("network_json")
    assert sg._legacy_grounding(copy.deepcopy(res), site.host, StepSpec(task="t")) is None
    why = check(res, site)
    assert why and "one record" in why
    res["answer"] = {"name": "Alice Smith", "price": "5"}
    assert check(res, site) is None
    assert res["record_binding"]["records"][0]["space"] == "json"


# --- identity slot detection -----------------------------------------------------------------------------------

@pytest.mark.parametrize("name,identity", [
    ("person", True), ("book_title", True), ("product", True), ("id", True), ("employeeName", True),
    ("panel", False), ("tab_label", False), ("category_name", False), ("sort", False), ("query", False),
    ("filter", False), ("page_title", False), ("month", False), ("max_price", False)])
def test_identity_slot_rule_is_conservative(name, identity):
    assert bool(recordbind.identity_slots({name: "Billing"})) is identity
    assert recordbind.identity_slots({name: "x"}, slot_roles={name: "filter"}) == {}
    assert recordbind.identity_slots({name: "x"}, slot_roles={name: "identity"}) == {name: "x"}


# --- F/G/H: verifier evidence, truncation, exact replay ---------------------------------------------------------

def test_verifier_sees_bound_records_with_an_explicit_coverage_flag(tmp_path, site):
    res = answer_run(tmp_path, site, "/people", {"name": "Alice Smith", "price": "$5"})
    assert check(res, site) is None
    text = sg.observe_text(res)
    assert "Record-bound evidence: coverage complete" in text and "Alice Smith" in text
    assert res["record_binding"]["records"][0]["url"].startswith(site.base)
    assert "#" in res["record_binding"]["records"][0]["record_id"]
    res = answer_run(tmp_path, site, "/people", {"name": "ALICE SMITH", "price": "$5"})
    check(res, site)
    assert "Record-bound evidence: coverage partial" in sg.observe_text(res)
    binding = {"mode": "record", "ok": True, "identity": [], "records": [
        {"unit": i, "space": "dom", "document": "d1", "url": "u", "record_id": "x", "container": "c" * 300,
         "fields": {"f": "v" * 120}} for i in range(40)], "records_omitted": 10}
    block = recordbind.evidence_text(binding)
    assert len(block) <= recordbind.EVIDENCE_MAX_CHARS + 200 and "excerpt list is partial" in block


def test_truncated_capture_means_legacy_mode_never_partial_trust(monkeypatch, site):
    pw = pytest.importorskip("playwright.sync_api")
    from atlas import rt
    monkeypatch.setattr(rt, "RECORD_MAX_NODES", 5)  # the trusted runtime's cap (the warm worker uses its own rt)

    def run(page):
        page.goto(site.base + "/people", wait_until="load")
        return {"name": "Alice Smith", "price": "$7"}

    with pw.sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        res = rt.run_in_browser(browser, run)
        browser.close()
    assert res["error"] is None and res.get("record_snapshots_truncated") is True
    res["final_text"] = res.get("final_text") or ""
    assert check(res, site) is None  # legacy accepts it, exactly as base did
    assert mode(res) == "legacy" and "truncated" in res["record_binding"]["reason"]
    assert sg.identity_unproven({"record_binding": recordbind.bind_answer(res, None, {"person": "Alice Smith"})})


def test_exact_replay_reuse_check_on_a_shared_listing_with_two_people(tmp_path, site):
    params = {"person": "Alice Smith"}
    donor_url = site.base + "/people?person=Alice%20Smith"  # the verified run's URL mapped the slot to ?person=
    hit = {"slots": dict(params), "params": dict(params), "answer_sig": {"_final_url": donor_url}}
    task = "What is the price for person Alice Smith?"
    STATE["order"] = ["Brian Jones", "Alice Smith"]  # the listing re-ordered: the replay now reads Brian's row
    res = run_script(tmp_path, f"""
        goto(page, {site.base + '/people?person=Alice%20Smith'!r})
        return page.inner_text('tr.person >> nth=0 >> td.price')
    """)
    assert res["answer"] == "$7"
    assert sg.shape_target_refusal(task, res, hit, params) is None  # base: the mapped URL slot names Alice
    why = sg.reuse_check(res, site.host, None, hit, exact=True, params=params)
    assert why and "identity 'Alice Smith'" in why
    STATE["order"] = ["Alice Smith", "Brian Jones"]
    res = run_script(tmp_path, f"""
        goto(page, {site.base + '/people?person=Alice%20Smith'!r})
        return page.inner_text('tr.person >> nth=0 >> td.price')
    """, name="s2.py")
    assert sg.reuse_check(res, site.host, None, hit, exact=True, params=params) is None
    assert not sg.identity_unproven(res)  # zero-call replay allowed: identity bound in-record


class FakeModels:
    """Scripted writer/verifier: no model is called. The writer's script reads the first listing row."""

    def __init__(self, base):
        self.base, self.calls = base, []

    def call(self, model, system, user, **kw):
        kind = "write" if system is sg.WRITER else "verify" if system is sg.VERIFIER else "other"
        self.calls.append(kind)
        if kind == "write":
            code = ("def run(page, params):\n"
                    f"    goto(page, {self.base + '/people?person='!r} + params['person'].replace(' ', '%20'))\n"
                    "    return page.inner_text('tr.person >> nth=0 >> td.price')")
            j = {"shape": "price for person {person}", "params": {"person": "Alice Smith"}, "code": code}
        elif kind == "verify":
            j = {"verdict": "pass", "answer_span": ""}
        else:
            j = {}
        return {"json": j, "text": "", "usd": 0.0, "latency_s": 0.0}


def test_solve_script_exact_replay_needs_record_bound_identity(tmp_path, monkeypatch, site):
    monkeypatch.setattr(sg, "OUT", tmp_path / "gen")
    m = {"site": site.host, "base_url": site.base + "/", "version": 1, "templates": [], "connectors": [],
         "site_actions": [], "pages": [], "links": []}
    monkeypatch.setattr(store, "get", lambda s: m)
    monkeypatch.setattr(sg, "map_context", lambda *a: "MAP")
    monkeypatch.setattr(sg, "final_template", lambda m, url: "people")
    monkeypatch.setattr(sg, "HTTP_ON", lambda: False)
    c = store.conn()
    c.execute("INSERT INTO active VALUES (?, 1, 'now', 'test')", (site.host,))
    c.commit()
    fake = FakeModels(site.base)
    monkeypatch.setattr(sg.llm, "call", fake.call)
    task = {"id": "t1", "site": site.host, "start_url": site.base + "/people",
            "task": "What is the price for person Alice Smith?"}
    first = sg.solve_script(task, "fake", reuse=True)
    assert first["verified"] and first["answer"] == "$5", first.get("errors")
    fake.calls.clear()
    again = sg.solve_script(task, "fake", reuse=True)
    assert again["reuse"] == "exact" and fake.calls == [] and again["answer"] == "$5"
    STATE["order"] = ["Brian Jones", "Alice Smith"]
    fake.calls.clear()
    drifted = sg.solve_script(task, "fake", reuse=True)
    # base accepted Brian's "$7" here with zero model calls; record-bound identity refuses it
    assert drifted.get("answer") != "$7"
    assert any("identity 'Alice Smith'" in e for e in drifted["errors"]), drifted["errors"]


def test_http_replay_takes_its_own_record_snapshot_and_binds_identity(monkeypatch):
    import httpx

    listing = ("<html><head><title>People</title></head><body><main><h1>People</h1><table><tbody>"
               "<tr class='person'><td class='name'>Brian Jones</td><td class='price' id='p1'>$7</td></tr>"
               "<tr class='person'><td class='name'>Alice Smith</td><td class='price' id='p2'>$5</td></tr>"
               "</tbody></table></main></body></html>")
    monkeypatch.setattr(sg.compiled, "_TRANSPORT", httpx.MockTransport(lambda request: httpx.Response(200, html=listing)))
    url = "https://people.test/people?person=Alice%20Smith"
    params = {"person": "Alice Smith"}
    ix = {"slots": dict(params), "params": dict(params), "answer_sig": {"_final_url": url}}
    task = {"task": "What is the price for person Alice Smith?"}
    monkeypatch.setattr(sg, "exact_binding_sha", lambda ix: "sha")
    monkeypatch.setattr(sg.compiled, "CANARY_EVERY", 999)
    monkeypatch.setattr(store, "compiled_used", lambda *a, **k: True)
    for selector, ok in (({"id": "p1", "steps": []}, False), ({"id": "p2", "steps": []}, True)):
        monkeypatch.setattr(store, "compiled_for", lambda *a, sel=selector, **k: {"uses": 1, "url": url,
                                                                               "selector": sel})
        res = sg.compiled.replay({"url": url, "selector": selector})
        assert res["record_snapshots"][0]["url"] == url and not res.get("record_snapshots_truncated")
        out = {"errors": []}
        got = sg._http_replay(task, "people.test", None, ix, out, lambda *a: None)
        assert (got is not None) is ok, (selector, out["errors"])
        if not ok:
            assert any("identity 'Alice Smith'" in e for e in out["errors"])


def test_static_snapshot_never_records_password_or_hidden_values():
    html = ("<html><body><main><p>Account</p><input type='password' value='hunter2'>"
            "<input type='hidden' value='tok-secret-9'><input value='Default Nick'></main></body></html>")
    snap = recordbind.snapshot_from_html(html, "https://x.test/account")
    blob = json.dumps(snap)
    assert "hunter2" not in blob and "tok-secret-9" not in blob and "Default Nick" in blob


# --- non-text row markers: a row's state shown only by an icon, class or attribute ----------------------------

WINNER_SCHEMA = {"name": "string", "winner": "boolean"}


def test_icon_only_row_state_binds_a_boolean_to_its_own_row(tmp_path, site):
    answer = [{"name": "Alice Smith", "winner": True}, {"name": "Brian Jones", "winner": False}]
    res = answer_run(tmp_path, site, "/winners", answer)
    spec = StepSpec(task="t", task_kind="extract_records", output_schema=WINNER_SCHEMA)
    # legacy alone has no text, label or control for the icon-only state
    assert sg._legacy_grounding(copy.deepcopy(res), site.host, spec)
    assert check(res, site, kind="extract_records", schema=WINNER_SCHEMA) is None
    binding = res["record_binding"]
    assert binding["mode"] == "record" and binding["marker_relief"] is True
    assert binding["records"][0]["markers"]["winner"]["value"] is True
    assert "winner" in binding["records"][0]["markers"]["winner"]["marker"]
    assert "non-text marker" in sg.observe_text(res)


@pytest.mark.parametrize("answer", [
    [{"name": "Alice Smith", "winner": False}],
    [{"name": "Brian Jones", "winner": True}],
    [{"name": "Alice Smith", "winner": True}, {"name": "Carla Diaz", "winner": True}]])
def test_marker_state_of_another_row_is_rejected(tmp_path, site, answer):
    res = answer_run(tmp_path, site, "/winners", answer)
    assert check(res, site, kind="extract_records", schema=WINNER_SCHEMA)


def test_class_and_negated_class_markers_bind_per_row(tmp_path, site):
    good = [{"name": "Alice Smith", "winner": True}, {"name": "Brian Jones", "winner": False},
            {"name": "Carla Diaz", "winner": False}]
    res = answer_run(tmp_path, site, "/winners-class", good)
    assert check(res, site, kind="extract_records", schema=WINNER_SCHEMA) is None
    res = answer_run(tmp_path, site, "/winners-class", [{"name": "Carla Diaz", "winner": True}])
    assert check(res, site, kind="extract_records", schema=WINNER_SCHEMA)  # `not-winner` is the negated marker


def test_data_attribute_marker_on_a_dict_answer(tmp_path, site):
    schema = {"name": "string", "in_stock": "boolean"}
    res = answer_run(tmp_path, site, "/stock-data", {"name": "Widget", "in_stock": True})
    assert check(res, site, schema=schema) is None and res["record_binding"].get("marker_relief")
    res = answer_run(tmp_path, site, "/stock-data", {"name": "Gadget", "in_stock": True})
    assert check(res, site, schema=schema)
    res = answer_run(tmp_path, site, "/stock-data", {"name": "Gadget", "in_stock": False})
    assert check(res, site, schema=schema) is None  # no marker on Gadget's row while Widget's row has one


def test_marker_relief_never_grounds_a_missing_text_value(tmp_path, site):
    res = answer_run(tmp_path, site, "/winners", [{"name": "Zed Zebra", "winner": True}])
    assert check(res, site, kind="extract_records", schema=WINNER_SCHEMA)


def test_static_snapshot_captures_icon_and_data_markers():
    html = ("<html><body><table><tbody><tr class='r' data-state='winner'><td>A</td>"
            "<td><svg><title>Trophy</title><use href='#gold'></use></svg></td></tr></tbody></table></body></html>")
    snap = recordbind._Snap(recordbind.snapshot_from_html(html, "https://x.test/"))
    tokens = set().union(*(snap.markers(i) for i in range(len(snap.parent))))
    assert {"winner", "trophy", "gold", "state"} <= tokens


def test_per_row_state_classes_do_not_hide_cross_row_mixing(tmp_path, site):
    res = answer_run(tmp_path, site, "/striped", {"name": "Alice Smith", "price": "$7"})
    assert check(res, site)
    res = answer_run(tmp_path, site, "/striped", "$7")
    assert check(res, site, params={"person": "Alice Smith"})
    res = answer_run(tmp_path, site, "/striped", {"name": "Alice Smith", "price": "$5"})
    assert check(res, site) is None and mode(res) == "record"
