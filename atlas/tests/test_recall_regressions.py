"""Live recall regressions S4/S5 (30 Nov): fixed without dropping the precision guards they sat behind."""
import json
import threading
import time

import pytest

from atlas import contract, rt, scriptgen as sg

PEP_PAGE = ("PEP 8 – Style Guide for Python Code\nAuthor:\nGuido van Rossum <guido at python.org>, "
            "Barry Warsaw <barry at python.org>, Alyssa Coghlan <ncoghlan at gmail.com>\nStatus:\nActive\n"
            "Created:\n05-Jul-2001\nPost-History:\n05-Jul-2001, 01-Aug-2013")


def pep_res(answer):
    return {"final_url": "https://peps.python.org/pep-0008/", "final_text": PEP_PAGE, "full_text": PEP_PAGE,
            "final_links": [], "final_title": "PEP 8", "requests": [], "answer": answer}


# (a) infer_url_slot_map crashed with NameError (generator referenced the later-bound local `name`).
def test_infer_url_slot_map_explicit_query_name_absent_does_not_crash():
    code = ("def run(page, params):\n"
            "    page.goto('https://peps.python.org/pep-' + params['pep'].zfill(4) + '/?view=' + params['pep'])\n")
    out = sg.infer_url_slot_map(code, {"pep": "20"}, "https://peps.python.org/pep-0020/")
    assert isinstance(out, dict)
    assert not (out.get("pep") or {}).get("query")


# (b) a schema field name / page label word is not a hard-coded slot VALUE; whole values still are.
def test_slot_literals_ignores_field_and_label_words():
    code = ("def run(page, params):\n"
            "    page.goto('https://peps.python.org/pep-' + params['pep'].zfill(4) + '/')\n"
            "    rows = {}\n"
            "    created = rows.get('created') or rows.get('Created:')\n"
            "    return {'created': created, 'created_year': 1, 'first_author': 'x'}\n")
    params = {"pep": "8", "created_header": "Created", "author_header": "Author"}
    assert sg.slot_literals(code, params) == []
    assert sg.slot_literals(code, params, schema={"created": "string", "first_author": "string"}) == []
    # Precision: a whole slot value is still flagged, including lookup-table keys and ordinal words.
    hard = code.replace("rows.get('created')", "rows.get('London')")
    assert sg.slot_literals(hard, {"city": "London"}) == ["London"]
    assert sg.slot_literals("def run(page, params):\n    x = 'first'\n    return {'first_author': x}\n",
                            {"rank": "first"}) == ["first"]
    assert sg.slot_literals("def run(page, params):\n    page.goto('https://x.test/pep-0008/')\n"
                            "    return {'created': 1}\n", {"pep": "pep-0008"}) == ["https://x.test/pep-0008/"]


# (c) a year field grounds on the complete year component of a page date, never on a partial digit run.
def test_year_field_grounds_in_page_date():
    url = "https://peps.python.org/pep-0008/"
    for value in ("2001", "2013"):
        assert contract.validate_value_grounding(value, PEP_PAGE, page_url=url)[0], value
    for value in ("200", "001", "2005", "-2001", "$2001", "2001.5"):
        assert not contract.validate_value_grounding(value, PEP_PAGE, page_url=url)[0], value
    iso = "Released 2004-08-19 and 19/08/2004."
    assert contract.validate_value_grounding("2004", iso, page_url=url)[0]
    spec = contract.StepSpec.from_task({"task": "t", "output_schema": {"created": "string", "created_year": "integer"}})
    res = pep_res({"created": "05-Jul-2001", "created_year": "2001"})
    assert sg.grounding(res, "peps.python.org", spec) is None
    assert res["answer"]["created_year"] == 2001


# (d) list fields and joined lists ground when every element is on the page; one ungrounded part fails.
def test_list_and_joined_author_fields_ground_per_element():
    spec = contract.StepSpec.from_task({"task": "t", "output_schema": {"created": "string", "authors": "array"}})
    names = ["Guido van Rossum", "Barry Warsaw", "Alyssa Coghlan"]
    assert sg.grounding(pep_res({"created": "05-Jul-2001", "authors": names}), "peps.python.org", spec) is None
    joined = pep_res({"created": "05-Jul-2001", "authors": ", ".join(names)})
    assert sg.grounding(joined, "peps.python.org", spec) is None
    assert any("joined list" in n for n in joined.get("grounding_notes") or [])
    bad = sg.grounding(pep_res({"created": "05-Jul-2001", "authors": ["Guido van Rossum", "Tim Peters"]}),
                       "peps.python.org", spec)
    assert bad and "Tim Peters" in bad
    assert sg.grounding(pep_res({"created": "05-Jul-2001", "authors": "Guido van Rossum, Tim Peters"}),
                        "peps.python.org", spec)
    # Optional empty list fields are allowed (f777ce40); an explicit minItems >= 1 still rejects [].
    required = contract.StepSpec.from_task({"task": "t", "output_schema": {
        "type": "object", "properties": {"created": {"type": "string"},
                                         "authors": {"type": "array", "items": {"type": "string"}, "minItems": 1}}}})
    assert sg.grounding(pep_res({"created": "05-Jul-2001", "authors": []}), "peps.python.org", required)
    # A verified list field keeps a list form on reuse.
    sig = sg.answer_sig({"created": "05-Jul-2001", "authors": names})
    assert sg.sig_mismatch(sig, {"created": "19-Aug-2004", "authors": ["Tim Peters"]}, exact=False) is None
    assert sg.sig_mismatch(sig, {"created": "19-Aug-2004", "authors": []}, exact=False)


# S5: a read-only POST flight search to reserve.php is a benign form navigation; commit forms stay blocked.
HOME = b'''<html><body><main><h1>Welcome</h1>
<form method="post" action="reserve.php" name="search">
<select name="fromPort"><option value="Paris">Paris</option><option value="Boston">Boston</option></select>
<select name="toPort"><option value="Rome">Rome</option><option value="London">London</option></select>
<input type="submit" class="btn" value="Find Flights"></form>
<form method="post" action="reserve.php" name="book"><input type="hidden" name="flight" value="9696">
<input type="submit" value="Reserve now"></form>
<form method="post" action="reserve.php" name="login"><input type="password" name="password" value="x">
<input type="submit" value="Find Flights"></form>
</main></body></html>'''
RESULTS = b'''<html><body><main><h3>Flights from Boston to London:</h3>
<table><tr><td><form method="post" action="purchase.php"><input type="hidden" name="flight" value="9696">
<input type="submit" value="Choose This Flight"></form></td><td>9696</td><td>Aer Lingus</td><td>$200.98</td></tr>
</table></main></body></html>'''


@pytest.fixture
def flight_site():
    http = pytest.importorskip("http.server")
    counts = {"reserve": 0, "purchase": 0}

    class H(http.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, body):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self._send(HOME)

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if self.path.startswith("/purchase"):
                counts["purchase"] += 1
                self._send(b"<html><body>Thank you for your purchase</body></html>")
            else:
                counts["reserve"] += 1
                self._send(RESULTS)

    server = http.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", counts
    finally:
        server.shutdown()
        server.server_close()


def _run_flight(base, monkeypatch, run):
    pw = pytest.importorskip("playwright.sync_api")
    monkeypatch.setenv("ATLAS_EFFECT_CLASS", "read_only")
    monkeypatch.setenv("ATLAS_PARAMS", json.dumps({
        "from": "Boston", "to": "London", "__atlas_allowed_host": base.split("//", 1)[1],
        "__max_external_operations": 0}))
    with pw.sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            return rt.run_in_browser(browser, run)
        finally:
            browser.close()


@pytest.mark.parametrize("how", ["click_submit_input", "click_text", "form_submit_js", "request_submit_js"])
def test_post_flight_search_to_reserve_is_form_navigation(flight_site, monkeypatch, how):
    base, counts = flight_site

    def run(page):
        page.goto(base + "/", wait_until="domcontentloaded")
        page.select_option("form[name=search] select[name=fromPort]", "Boston")
        page.select_option("form[name=search] select[name=toPort]", "London")
        if how == "click_submit_input":
            page.click("form[name=search] input[type=submit]")
        elif how == "click_text":
            page.click("form[name=search] >> text=Find Flights")
        elif how == "form_submit_js":
            page.evaluate("document.forms['search'].submit()")
        else:
            page.evaluate("document.forms['search'].requestSubmit()")
        page.wait_for_url("**/reserve.php", timeout=5000)
        page.wait_for_selector("text=Aer Lingus", timeout=5000)
        return page.inner_text("h3")

    out = _run_flight(base, monkeypatch, run)
    assert out["error"] is None, out["error"]
    assert out["answer"] == "Flights from Boston to London:"
    assert counts["reserve"] == 1
    assert any(isinstance(r, dict) and r.get("kind") == "form_navigation" for r in out["requests"])
    assert contract.observed_side_effects(out) == []


@pytest.mark.parametrize("form", ["book", "login"])
def test_commit_or_credential_post_to_reserve_stays_blocked(flight_site, monkeypatch, form):
    base, counts = flight_site

    def run(page):
        page.goto(base + "/", wait_until="domcontentloaded")
        try:
            page.click(f"form[name={form}] input[type=submit]")
            page.wait_for_timeout(800)
        except Exception:  # noqa: BLE001 - aborted navigation
            pass
        return "x"

    out = _run_flight(base, monkeypatch, run)
    assert counts["reserve"] == 0
    assert "APPROVAL_OVERRUN" in str(out.get("error") or "")


def test_purchase_from_results_stays_blocked(flight_site, monkeypatch):
    base, counts = flight_site

    def run(page):
        page.goto(base + "/", wait_until="domcontentloaded")
        page.click("form[name=search] input[type=submit]")
        page.wait_for_selector("text=Aer Lingus", timeout=5000)
        try:
            page.click("text=Choose This Flight")
            page.wait_for_timeout(800)
        except Exception:  # noqa: BLE001
            pass
        return "x"

    out = _run_flight(base, monkeypatch, run)
    assert counts["reserve"] == 1
    assert counts["purchase"] == 0
    assert "APPROVAL_OVERRUN" in str(out.get("error") or "")


def test_reserve_path_classification_requires_search_label():
    class Req:
        method = "POST"
        resource_type = "document"
        post_data = "fromPort=Boston&toPort=London"
        headers = {"content-type": "application/x-www-form-urlencoded"}
        url = "https://blazedemo.test/reserve.php"

        def is_navigation_request(self):
            return True

    env = {"ATLAS_EFFECT_CLASS": "read_only", "ATLAS_PARAMS": json.dumps({"from": "Boston"})}

    def ev(label, **flags):
        return [{"action": Req.url, "method": "POST", "submit_label": label, "_received_at": time.monotonic(),
                 **flags}]

    assert rt._write_request_class(Req(), env, form_events=ev("Find Flights")) == "form_navigation"
    assert rt._write_request_class(Req(), env, form_events=ev("Reserve")) == "external_commit"
    assert rt._write_request_class(Req(), env, form_events=ev("Find Flights", payment=True)) == "external_commit"
    assert rt._write_request_class(Req(), env, form_events=[]) == "external_commit"
    env_write = {**env, "ATLAS_EFFECT_CLASS": "session_write"}
    assert rt._write_request_class(Req(), env_write, form_events=ev("Find Flights")) == "external_commit"
    Req.url = "https://blazedemo.test/purchase.php"
    assert rt._write_request_class(Req(), env, form_events=[{**ev("Find Flights")[0], "action": Req.url}]) \
        == "external_commit"


# S5 live: a read_only leaf with an external-operation allowance was dispatched WITHOUT its effect class, so the
# browser guard never saw ATLAS_EFFECT_CLASS=read_only and refused the benign search form POST.
def test_read_only_allowance_dispatch_carries_effect_class(monkeypatch, tmp_path):
    from test_contract_requests import SITE, TwoAttemptWorld

    world = TwoAttemptWorld(monkeypatch, tmp_path, [{}])
    monkeypatch.setattr(sg.siteprobe, "probe", lambda url: {})
    monkeypatch.setattr(sg.siteprobe, "external_reason", lambda probe: None)
    seen = []
    base_execute = world.execute

    def execute(path, key=None, params=None, timeout=90, **kw):
        seen.append(kw)
        return base_execute(path, key=key, params=params, timeout=timeout)

    monkeypatch.setattr(sg, "execute", execute)
    task = {"id": "t", "site": SITE, "start_url": f"https://{SITE}/",
            "task": "What is the total on the service page?", "max_external_operations": 0}
    sg.solve_script(task, "fake")
    assert seen and all(kw.get("effect_class") == "read_only" and kw.get("max_external_operations") == 0
                        for kw in seen), seen
