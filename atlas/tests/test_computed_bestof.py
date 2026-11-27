"""Best-of computed answers, attribute-verified labels, direct comparison returns, and evidence budget compaction.

Local HTTP fixtures plus real Playwright Chromium only; no model spend.
"""
import copy
import http.server
import threading
from textwrap import dedent, indent
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from atlas import rt as rt_impl
from atlas import scriptgen as sg
from atlas import store


def card(name, price, visible=None, with_title=False):
    title = f' title="{name}"' if with_title else ""
    shown = visible if visible is not None else name
    return (f'<div class="card"><a class="title" href="/item"{title}>{shown}</a> '
            f'<span class="price">{price}</span></div>')


def page_html(title, rows):
    return f"<html><body><main><h1>{title}</h1>{rows}</main></body></html>"


class BestOfHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_html(self, html, status=200):
        body = html.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/shop/page/1":
            rows = card("Gaming Laptop", "$199.99") + card("Office Laptop", "$129.99")
            html = page_html("Shop page 1", rows)
        elif path == "/shop/page/2":
            rows = (card("Lenovo IdeaTab", "$69.99", visible="Lenovo Idea…", with_title=True)
                    + card("Basic Tablet", self.server.state["basic_price"]))
            html = page_html("Shop page 2", rows)
        elif path == "/directshop":
            rows = (card("Lenovo IdeaTab", "$69.99", visible="Lenovo Idea…", with_title=True)
                    + card("Basic Tablet", "$89.99") + card("Gaming Laptop", "$199.99"))
            html = page_html("Direct shop", rows)
        elif path == "/unverified":
            rows = (card("Lenovo IdeaTab", "$69.99", visible="Lenovo Idea…")
                    + card("Basic Tablet", "$89.99"))
            html = page_html("Truncated shop", rows)
        elif path == "/oneproduct":
            html = page_html("One product", card("Solo Item", "$10.00"))
        elif path == "/hockey":
            rows = "".join(
                f'<tr><td class="year">{year}</td><td class="wins">{wins} wins</td></tr>'
                for year, wins in [(1994, 40), (1995, 52), (1996, 52)]
            )
            html = page_html("Hockey seasons", f"<table>{rows}</table>")
        elif path == "/oscars":
            rows = "".join(
                f'<tr><td class="film">{film}</td><td class="nominations">{count} nominations</td></tr>'
                for film, count in [("Hugo", 11), ("The Artist", 10), ("Moneyball", 6)]
            )
            html = page_html("Oscar films", f"<table>{rows}</table>")
        else:
            self.send_html("missing", 404)
            return
        self.send_html(html)


@pytest.fixture
def bestof_server():
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), BestOfHandler) as server:
        server.state = {"basic_price": "$89.99"}
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        yield SimpleNamespace(url=f"http://127.0.0.1:{server.server_port}", state=server.state)
        server.shutdown()
        thread.join()


@pytest.fixture(autouse=True)
def generated_out(tmp_path, monkeypatch):
    monkeypatch.setattr(sg, "OUT", tmp_path / "generated")


def run_body(bestof_server, body, task="best-of fixture task"):
    site = urlsplit(bestof_server.url).netloc
    code = "def run(page, params):\n" + indent(dedent(body).strip(), "    ") + "\n"
    sg.guard(code, task)
    path = sg.write_file(site, task, code, 1)
    return sg.execute(path, key=site, timeout=45), site


def activate_store(tmp_path, monkeypatch, bestof_server):
    site = urlsplit(bestof_server.url).netloc
    monkeypatch.setattr(store, "DB", tmp_path / "atlas.db")
    monkeypatch.setattr(store, "DB_URL", None)
    monkeypatch.setenv("ATLAS_HTTP", "1")
    monkeypatch.setenv("ATLAS_PATCH", "0")
    monkeypatch.setenv("ATLAS_INTENT", "0")
    monkeypatch.delenv("ATLAS_LOOK", raising=False)
    m = {"site": site, "base_url": bestof_server.url, "version": 1, "templates": [], "connectors": [],
         "site_actions": [], "pages": [], "links": []}
    monkeypatch.setattr(store, "get", lambda key: m)
    monkeypatch.setattr(sg, "map_context", lambda *a: "MAP")
    c = store.conn()
    c.execute("INSERT INTO active VALUES (?, 1, 'now', 'test')", (site,))
    c.commit()
    return site


def multipage_shop_script(bestof_server, op="min_item", answer_line=None):
    answer = answer_line or f"return computed_answer({op!r}, indices, unit='$')"
    lines = [
        f"base = {bestof_server.url!r}",
        "indices = []",
        "for path in ('/shop/page/1', '/shop/page/2'):",
        "    goto(page, base + path)",
        "    cards = page.locator('.card')",
        "    for i in range(cards.count()):",
        "        item = cards.nth(i).locator('.title')",
        "        name = (item.get_attribute('title') or item.inner_text()).strip()",
        "        price = cards.nth(i).locator('.price').inner_text()",
        "        indices.append(record_evidence(page, name, price))",
        *dedent(answer).strip().splitlines(),
    ]
    return "\n".join(lines)


def test_min_item_across_pages_verifies_truncated_label_against_title_attribute(bestof_server):
    result, site = run_body(bestof_server, multipage_shop_script(bestof_server), "find the cheapest shop item")
    assert result["error"] is None
    assert result["answer"] == "Lenovo IdeaTab"
    assert result["computation"]["op"] == "min_item"
    assert result["computation"]["formatted"] == "Lenovo IdeaTab"
    assert result["computation"]["computed_value"] == {"label": "Lenovo IdeaTab", "value": "69.99"}
    winner = result["evidence"][result["computation"]["evidence_indices"][2]]
    assert winner["label"] == "Lenovo IdeaTab" and winner["label_verified"] is True
    assert "Lenovo IdeaTab" not in result["final_text"]
    assert "Lenovo IdeaTab" in result["final_attr_labels"]
    assert sg.grounding(result, site) is None


def test_max_item_single_page_table_and_best_max_alias(bestof_server):
    body = f"""
    goto(page, {bestof_server.url + '/oscars'!r})
    rows = page.locator('tr')
    indices = []
    for i in range(rows.count()):
        film = rows.nth(i).locator('.film').inner_text()
        nominations = rows.nth(i).locator('.nominations').inner_text()
        indices.append(record_evidence(page, film, nominations))
    return computed_answer('best_max', indices)
    """
    result, site = run_body(bestof_server, body, "find the film with the most nominations")
    assert result["error"] is None
    assert result["answer"] == "Hugo"
    assert result["computation"]["op"] == "max_item"  # alias canonicalized in the audit record
    assert result["computation"]["computed_value"] == {"label": "Hugo", "value": "11"}
    assert sg.grounding(result, site) is None


def test_min_max_accepts_winning_label_value_or_formatted_answer_but_rejects_other_labels(bestof_server):
    body = multipage_shop_script(bestof_server, op="min", answer_line="""
computed_answer('min', indices, unit='$')
return 'Lenovo IdeaTab'
""")
    result, site = run_body(bestof_server, body, "find the cheapest shop item")
    assert result["error"] is None
    assert result["computation"]["formatted"] == "Lenovo IdeaTab: $69.99"
    assert sg.grounding(result, site) is None

    for accepted in ("Lenovo IdeaTab", "$69.99", "Lenovo IdeaTab: $69.99"):
        variant = copy.deepcopy(result)
        variant["answer"] = accepted
        assert sg.grounding(variant, site) is None
    for rejected in ("Basic Tablet", "Hugo", "$89.99"):
        variant = copy.deepcopy(result)
        variant["answer"] = rejected
        assert "does not match the deterministic computation" in sg.grounding(variant, site)


def test_bestof_ties_accept_any_verified_tied_winner_and_reject_non_tied_item(bestof_server):
    body = f"""
    goto(page, {bestof_server.url + '/hockey'!r})
    rows = page.locator('tr')
    indices = []
    for i in range(rows.count()):
        year = rows.nth(i).locator('.year').inner_text()
        wins = rows.nth(i).locator('.wins').inner_text()
        indices.append(record_evidence(page, year, wins))
    return computed_answer('max_item', indices)
    """
    result, site = run_body(bestof_server, body, "find the best hockey year")
    assert result["error"] is None
    assert result["answer"] == "1995"
    assert result["computation"]["computed_value"]["tied_labels"] == ["1995", "1996"]
    assert sg.grounding(result, site) is None

    tied = copy.deepcopy(result)
    tied["answer"] = "1996"
    assert sg.grounding(tied, site) is None
    not_tied = copy.deepcopy(result)
    not_tied["answer"] = "1994"
    assert "does not match the deterministic computation" in sg.grounding(not_tied, site)


def test_unverified_bestof_label_fails_closed_in_runtime_and_recompute(bestof_server):
    body = f"""
    goto(page, {bestof_server.url + '/unverified'!r})
    cards = page.locator('.card')
    indices = []
    for i in range(cards.count()):
        name = ('Lenovo IdeaTab' if i == 0 else 'Basic Tablet')
        price = cards.nth(i).locator('.price').inner_text()
        indices.append(record_evidence(page, name, price))
    return computed_answer('min_item', indices, unit='$')
    """
    result, _ = run_body(bestof_server, body, "fabricate a truncated best item label")
    assert result["answer"] is None
    assert "COMPUTATION_UNVERIFIED_LABEL" in result["error"]
    assert "computation" not in result

    entries = [{"label": "Fabricated", "quote": "$1.00", "label_verified": False}]
    with pytest.raises(ValueError, match="COMPUTATION_UNVERIFIED_LABEL"):
        rt_impl._compute_operation("min_item", entries, unit="$")


def direct_comparison_dict(include_gaming=False):
    items = [{"label": "Lenovo IdeaTab", "quote": "$69.99"},
             {"label": "Basic Tablet", "quote": "$89.99"}]
    if include_gaming:
        items.append({"label": "Gaming Laptop", "quote": "$199.99"})
    return {"answer": "Lenovo IdeaTab", "op": "min_item", "unit": "$", "items": items}


def test_direct_compared_items_dict_is_verified_and_normalized(bestof_server):
    body = f"""
    goto(page, {bestof_server.url + '/directshop'!r})
    return {direct_comparison_dict(include_gaming=True)!r}
    """
    result, site = run_body(bestof_server, body, "return compared shop items directly")
    assert result["error"] is None
    assert isinstance(result["answer"], dict)
    assert sg.grounding(result, site) is None
    assert result["answer"] == "Lenovo IdeaTab"
    assert result["computation"]["op"] == "min_item"
    assert result["computation"]["formatted"] == "Lenovo IdeaTab"
    assert len(result["evidence"]) == 3
    assert all(e["label_verified"] is True for e in result["evidence"])

    wrong = copy.deepcopy(result)
    wrong["answer"] = direct_comparison_dict(include_gaming=True)
    wrong["answer"]["answer"] = "Basic Tablet"
    wrong.pop("computation")
    wrong.pop("evidence")
    assert "deterministic recomputation" in sg.grounding(wrong, site)

    fabricated = copy.deepcopy(result)
    fabricated["answer"] = direct_comparison_dict(include_gaming=True)
    fabricated["answer"]["items"][0]["label"] = "Fabricated Tablet"
    fabricated.pop("computation")
    fabricated.pop("evidence")
    assert "not grounded" in sg.grounding(fabricated, site)

    fabricated_quote = copy.deepcopy(result)
    fabricated_quote["answer"] = direct_comparison_dict(include_gaming=True)
    fabricated_quote["answer"]["items"][0]["quote"] = "$999.00"
    fabricated_quote.pop("computation")
    fabricated_quote.pop("evidence")
    assert "not verbatim on the final page" in sg.grounding(fabricated_quote, site)

    ambiguous = copy.deepcopy(result)
    ambiguous["answer"] = direct_comparison_dict(include_gaming=True)
    ambiguous["answer"]["items"][0]["quote"] = "SKU 42 $69.99"
    ambiguous.pop("computation")
    ambiguous.pop("evidence")
    assert "ambiguous or invalid numeric quote" in sg.grounding(ambiguous, site)


def test_direct_compared_items_can_use_runtime_evidence_from_earlier_pages(bestof_server):
    items = {"answer": "Lenovo IdeaTab", "op": "min_item", "unit": "$",
             "items": [{"label": "Lenovo IdeaTab", "quote": "$69.99"},
                       {"label": "Basic Tablet", "quote": "$89.99"},
                       {"label": "Office Laptop", "quote": "$129.99"}]}
    body = multipage_shop_script(bestof_server, answer_line=f"return {items!r}")
    # The helper above records every compared item with record_evidence before returning the dict.
    result, site = run_body(bestof_server, body, "return multipage comparison evidence directly")
    assert result["error"] is None
    assert sg.grounding(result, site) is None
    assert result["answer"] == "Lenovo IdeaTab"
    assert result["computation"]["op"] == "min_item"
    urls = [result["evidence"][i]["url"].rsplit("/", 1)[-1] for i in result["computation"]["evidence_indices"]]
    assert urls == ["2", "2", "1"]  # page 1 evidence is trusted although it is absent from the final page


def test_direct_compared_items_reject_double_counting_one_visible_quote(bestof_server):
    answer = {"answer": "Solo Item", "op": "min_item", "unit": "$",
              "items": [{"label": "Solo Item", "quote": "$10.00"},
                        {"label": "Solo Item", "quote": "$10.00"}]}
    body = f"""
    goto(page, {bestof_server.url + '/oneproduct'!r})
    return {answer!r}
    """
    result, site = run_body(bestof_server, body, "double count one visible price")
    assert result["error"] is None
    why = sg.grounding(result, site)
    assert why and "duplicated beyond actual page occurrences" in why


def test_count_evidence_url_dedup_stays_under_budget_but_huge_quotes_fail_closed():
    site = "shop.test"

    def long_url(page_no):
        base = f"https://shop.test/catalog/category/page/{page_no}"
        return base + "/?" + "x" * max(0, 85 - len(base) - 2)

    urls = [long_url(i) for i in range(20)]
    evidence = [{"label": "Product", "quote": f"Item {i:03d} $10.00", "value": None,
                 "url": urls[i // 6], "label_verified": False} for i in range(117)]
    res = {"answer": "117", "error": None, "final_url": urls[-1], "final_text": "items",
           "evidence": evidence,
           "computation": {"op": "count", "evidence_indices": list(range(117)),
                           "computed_value": 117, "formatted": "117", "unit": "", "precision": 2}}
    assert not sg.computation_operands_over_budget(res)
    assert sg.grounding(res, site) is None
    rows = "\n".join(sg._selected_evidence_rows(res))
    assert rows.count("URLs:") == 1 and "[u0]=" in rows and "@u19" in rows
    assert " url=" not in rows
    rendered = sg._evidence_text(res)
    for row in sg._selected_evidence_rows(res):
        assert row in rendered

    big = [{"label": f"row {i}", "quote": "x" * 1800, "value": None,
            "url": urls[0], "label_verified": False} for i in range(4)]
    over = {"answer": "4", "error": None, "final_url": urls[0], "final_text": "items", "evidence": big,
            "computation": {"op": "count", "evidence_indices": [0, 1, 2, 3],
                            "computed_value": 4, "formatted": "4", "unit": "", "precision": 2}}
    assert sg.computation_operands_over_budget(over)
    assert "exceeds the verifier observation budget" in sg.grounding(over, site)


def test_astra_r1_regressions(bestof_server):
    site = urlsplit(bestof_server.url).netloc
    url = bestof_server.url + "/shop/page/2"

    # 1. Tie order-independence: unverified first, verified second still picks verified winner.
    entries_tie = [
        {"label": "Unverified", "quote": "$10.00", "label_verified": False},
        {"label": "Verified Winner", "quote": "$10.00", "label_verified": True},
    ]
    formatted, comp = rt_impl._compute_operation("min_item", entries_tie, unit="$")
    assert formatted == "Verified Winner" and comp["label"] == "Verified Winner"

    # 2. Non-string answer (e.g. JSON list) fails cleanly instead of raising TypeError.
    ev = [{"label": "1995", "quote": "52", "value": None, "url": url, "label_verified": True}]
    list_res = {"answer": ["1995"], "error": None, "final_url": url, "final_text": "1995 52",
                "evidence": ev,
                "computation": {"op": "max", "evidence_indices": [0],
                                "computed_value": {"label": "1995", "value": "52"},
                                "formatted": "1995: 52.00", "unit": "", "precision": 2}}
    assert "deterministic computation" in sg.grounding(list_res, site)

    # 3. Exact replay enforces computation_answer_form: verified label '1995' rejects score '52.00'.
    verified_label_res = {**list_res, "answer": "1995"}
    assert sg.grounding(verified_label_res, site) is None
    sig = sg.answer_contract_sig(sg.answer_sig("1995"), verified_label_res)
    assert sig["computation_answer_form"] == "label"
    score_replay = {**list_res, "answer": "52.00"}
    assert "computation answer form changed" in sg.reuse_check(
        score_replay, site, None, {"answer_sig": sig}, exact=True)

    # 4. clean_answer preserves integer precision on direct compared-items dicts & direct dict replays.
    direct_payload = {"answer": "Lenovo IdeaTab", "op": "min_item", "unit": "$", "precision": 2,
                      "items": [{"label": "Lenovo IdeaTab", "quote": "$69.99"},
                                {"label": "Basic Tablet", "quote": "$89.99"}]}
    cleaned = sg.clean_answer(direct_payload)
    assert cleaned["precision"] == 2 and isinstance(cleaned["precision"], int)
    direct_res = {"answer": copy.deepcopy(cleaned), "error": None, "final_url": url,
                  "final_text": "Lenovo IdeaTab $69.99\nBasic Tablet $89.99",
                  "final_all_text": "Lenovo IdeaTab $69.99\nBasic Tablet $89.99"}
    assert sg.grounding(direct_res, site) is None
    direct_sig = sg.answer_contract_sig(sg.answer_sig(direct_res["answer"]), direct_res)
    direct_replay = {"answer": copy.deepcopy(cleaned), "error": None, "final_url": url,
                     "final_text": "Lenovo IdeaTab $69.99\nBasic Tablet $89.99",
                     "final_all_text": "Lenovo IdeaTab $69.99\nBasic Tablet $89.99"}
    assert sg.reuse_check(direct_replay, site, None, {"answer_sig": direct_sig}, exact=True) is None
    assert direct_replay["answer"] == "Lenovo IdeaTab"

    # 5. Direct comparison rejects password-form page, snapshot navigation, heading double-count,
    #    and retroactive cross-page label_verified upgrade.
    pwd_res = {"answer": copy.deepcopy(cleaned), "error": None, "final_url": url,
               "final_text": "Lenovo IdeaTab $69.99\nBasic Tablet $89.99",
               "final_all_text": "Lenovo IdeaTab $69.99\nBasic Tablet $89.99",
               "final_has_password": True}
    assert "sign-in form" in sg.grounding(pwd_res, site)

    moved_res = {**pwd_res, "final_has_password": False, "final_snapshot_moved": True}
    assert "navigated during snapshot" in sg.grounding(moved_res, site)

    heading_dup = {"answer": {"answer": "Solo", "op": "min_item", "unit": "$",
                              "items": [{"label": "Solo", "quote": "$10.00"},
                                        {"label": "Solo", "quote": "$10.00"}]},
                   "error": None, "final_url": url,
                   "final_text": "$10.00\nSolo $10.00",  # heading duplicated in final_text
                   "final_all_text": "Solo $10.00"}      # single copy in DOM
    assert "duplicated beyond actual page occurrences" in sg.grounding(heading_dup, site)

    retro = {"answer": copy.deepcopy(cleaned), "error": None, "final_url": url,
             "final_text": "Lenovo IdeaTab $69.99\nBasic Tablet $89.99",
             "final_all_text": "Lenovo IdeaTab $69.99\nBasic Tablet $89.99",
             "evidence": [{"label": "Lenovo IdeaTab", "quote": "$69.99", "value": None,
                           "url": bestof_server.url + "/shop/page/1", "label_verified": False}]}
    assert "not verified at capture time" in sg.grounding(retro, site)


def test_astra_r2_regressions(bestof_server):
    site = urlsplit(bestof_server.url).netloc
    url = bestof_server.url + "/shop/page/2"

    # P1: Swapped prices across product cards (including a short shared <main> wrapper) must NOT ground.
    swapped_blocks = [
        {"text": "Alpha $30.00", "attrs": ["Alpha"]},
        {"text": "Bravo $10.00", "attrs": ["Bravo"]},
        {"text": "Alpha $30.00 Bravo $10.00", "attrs": ["Alpha", "Bravo"]},
    ]
    swapped = {
        "answer": {"answer": "Alpha", "op": "min_item", "unit": "$",
                   "items": [{"label": "Alpha", "quote": "$10.00"},
                             {"label": "Bravo", "quote": "$30.00"}]},
        "error": None, "final_url": url,
        "final_text": "Alpha $30.00\nBravo $10.00",
        "final_all_text": "Alpha $30.00\nBravo $10.00",
        "final_item_blocks": swapped_blocks,
        "final_snapshot_ok": True,
    }
    assert "not paired" in sg.grounding(swapped, site)

    # Real Chromium check: swapped prices on /shop/page/2 fail both record_evidence and direct comparison.
    swap_rt, _ = run_body(bestof_server, f"""
    goto(page, {url!r})
    a = record_evidence(page, 'Basic Tablet', '$69.99')
    b = record_evidence(page, 'Lenovo IdeaTab', '$89.99')
    return computed_answer('min_item', [a, b], unit='$')
    """, "swapped card prices in Chromium")
    assert swap_rt["answer"] is None and "COMPUTATION_UNVERIFIED_LABEL" in (swap_rt["error"] or "")

    swap_direct, _ = run_body(bestof_server, f"""
    goto(page, {url!r})
    return {{'answer': 'Basic Tablet', 'op': 'min_item', 'unit': '$',
             'items': [{{'label': 'Basic Tablet', 'quote': '$69.99'}},
                       {{'label': 'Lenovo IdeaTab', 'quote': '$89.99'}}]}}
    """, "swapped card prices direct in Chromium")
    assert "not paired" in sg.grounding(swap_direct, site)

    # P2-mixed: visit 1 runtime record + visit 2 direct operand on same URL succeed without double-count collision.
    mixed_visits = {
        "answer": {"answer": "Bravo", "op": "min_item", "unit": "$",
                   "items": [{"label": "Alpha", "quote": "$10.00"},
                             {"label": "Bravo", "quote": "$10.00"}]},
        "error": None, "final_url": url, "final_text": "Bravo $10.00", "final_all_text": "Bravo $10.00",
        "final_snapshot_ok": True, "final_visit": 2,
        "evidence": [
            {"label": "Alpha", "quote": "$10.00", "value": None, "url": url, "label_verified": True, "visit": 1},
        ],
    }
    assert sg.grounding(mixed_visits, site) is None and mixed_visits["answer"] == "Bravo"

    # P2-legacy: pre-PR min/max signature without computation_answer_form requires canonical formatted answer.
    legacy_sig = {"requires_evidence": True, "computation_op": "max"}
    ev_leg = [{"label": "12", "quote": "13", "value": None, "url": url, "label_verified": True}]
    leg_res = {"answer": "12", "error": None, "final_url": url, "final_text": "12 13", "evidence": ev_leg,
               "computation": {"op": "max", "evidence_indices": [0],
                               "computed_value": {"label": "12", "value": "13"},
                               "formatted": "12: 13", "unit": "", "precision": 0}}
    assert "legacy min/max" in sg.reuse_check(leg_res, site, None, {"answer_sig": legacy_sig}, exact=True)

    # P2-shadow: broader unparseable quote ('2024: 52 wins') does not shadow exact parseable quote ('52 wins').
    broad_shadow = {
        "answer": {"answer": "Red Wings", "op": "max_item",
                   "items": [{"label": "Red Wings", "quote": "52 wins"}]},
        "error": None, "final_url": url, "final_text": "Red Wings 52 wins", "final_snapshot_ok": True,
        "evidence": [
            {"label": "Red Wings", "quote": "2024: 52 wins", "value": None, "url": url, "label_verified": True},
            {"label": "Red Wings", "quote": "52 wins", "value": None, "url": url, "label_verified": True},
        ],
    }
    assert sg.grounding(broad_shadow, site) is None and broad_shadow["answer"] == "Red Wings"

    # P2-1: Ambiguous label == score ('11' == '11') must NOT authorize score-only replay ('13').
    ev11 = [{"label": "11", "quote": "11", "value": None, "url": url, "label_verified": True}]
    res11 = {"answer": "11", "error": None, "final_url": url, "final_text": "11", "evidence": ev11,
             "computation": {"op": "max", "evidence_indices": [0],
                             "computed_value": {"label": "11", "value": "11"},
                             "formatted": "11: 11", "unit": "", "precision": 0}}
    sig11 = sg.answer_contract_sig(sg.answer_sig("11"), res11)
    assert sig11["computation_answer_form"] == "ambiguous"
    ev12 = [{"label": "12", "quote": "13", "value": None, "url": url, "label_verified": True}]
    res13 = {"answer": "13", "error": None, "final_url": url, "final_text": "12 13", "evidence": ev12,
             "computation": {"op": "max", "evidence_indices": [0],
                             "computed_value": {"label": "12", "value": "13"},
                             "formatted": "12: 13", "unit": "", "precision": 0}}
    assert "computation answer form changed" in sg.reuse_check(
        res13, site, None, {"answer_sig": sig11}, exact=True)

    # P2-2: Failed final snapshot (final_snapshot_ok=False) is rejected.
    failed_snap = {
        "answer": {"answer": "Alpha", "op": "min_item", "unit": "$",
                   "items": [{"label": "Alpha", "quote": "$10.00"}]},
        "error": None, "final_url": url, "final_text": "", "final_snapshot_ok": False,
        "evidence": [{"label": "Alpha", "quote": "$10.00", "value": None, "url": url, "label_verified": True}],
    }
    assert "snapshot failed" in sg.grounding(failed_snap, site)

    # P2-3: Unverified entry does not shadow a later verified entry for the same pair.
    shadow = {
        "answer": {"answer": "Alpha", "op": "min_item", "unit": "$",
                   "items": [{"label": "Alpha", "quote": "$10.00"}]},
        "error": None, "final_url": url, "final_text": "Alpha $10.00", "final_snapshot_ok": True,
        "evidence": [
            {"label": "Alpha", "quote": "$10.00", "value": None, "url": bestof_server.url + "/shop/page/1",
             "label_verified": False},
            {"label": "Alpha", "quote": "$10.00", "value": None, "url": url, "label_verified": True},
        ],
    }
    assert sg.grounding(shadow, site) is None and shadow["answer"] == "Alpha"

    # P2-4: Two verified captures from separate visits to the same URL are accepted without double-count failure.
    visits = {
        "answer": {"answer": "Alpha", "op": "min_item", "unit": "$",
                   "items": [{"label": "Alpha", "quote": "$10.00"},
                             {"label": "Bravo", "quote": "$10.00"}]},
        "error": None, "final_url": url, "final_text": "Bravo $10.00", "final_all_text": "Bravo $10.00",
        "final_snapshot_ok": True,
        "evidence": [
            {"label": "Alpha", "quote": "$10.00", "value": None, "url": url, "label_verified": True},
            {"label": "Bravo", "quote": "$10.00", "value": None, "url": url, "label_verified": True},
        ],
    }
    assert sg.grounding(visits, site) is None and visits["answer"] == "Alpha"

    # P2-5: 79 unreferenced long-URL evidence entries do not blow the selected operand's budget.
    unselected = [{"label": "x", "quote": "1", "value": None,
                   "url": f"https://shop.test/unrelated/{i}/" + "z" * 100, "label_verified": False}
                  for i in range(79)]
    selected_entry = {"label": "target", "quote": "42", "value": None,
                      "url": "https://shop.test/target", "label_verified": True}
    ev_mix = unselected + [selected_entry]
    mix_res = {"answer": "1", "error": None, "final_url": "https://shop.test/target", "final_text": "42",
               "evidence": ev_mix,
               "computation": {"op": "count", "evidence_indices": [79],
                               "computed_value": 1, "formatted": "1", "unit": "", "precision": 2}}
    assert not sg.computation_operands_over_budget(mix_res)
    assert sg.grounding(mix_res, "shop.test") is None


def test_min_item_shape_reuse_exact_replay_recomputes_with_zero_calls(tmp_path, monkeypatch, bestof_server):
    site = activate_store(tmp_path, monkeypatch, bestof_server)
    calls = []

    def fake_llm(model, system, user, **kw):
        if system == sg.WRITER:
            calls.append("write")
            code = "def run(page, params):\n" + indent(dedent(multipage_shop_script(bestof_server)).strip(), "    ") + "\n"
            j = {"shape": "cheapest shop item", "params": {}, "code": code}
        elif system == sg.VERIFIER:
            calls.append("verify")
            assert "min_item" in user and "Recorded evidence" in user
            j = {"verdict": "pass", "answer_span": ""}
        else:
            raise AssertionError(f"unexpected model prompt: {system[:40]}")
        return {"json": j, "text": "", "usd": 0.0, "latency_s": 0.01}

    monkeypatch.setattr(sg.llm, "call", fake_llm)
    task = {"id": "bestof", "site": site, "start_url": bestof_server.url + "/shop/page/1",
            "task": "Which shop item has the lowest price?"}
    first = sg.solve_script(task, "fake", reuse=True)
    assert first["verified"] and first["answer"] == "Lenovo IdeaTab" and calls == ["write", "verify"]
    indexed = store.indexed_task(site, task["task"])
    assert indexed["answer_sig"]["computation_op"] == "min_item"
    assert indexed["answer_sig"]["requires_evidence"] is True

    bestof_server.state["basic_price"] = "$59.99"
    calls.clear()
    again = sg.solve_script(task, "fake", reuse=True)
    assert again["reuse"] == "exact" and again["verified"]
    assert again["llm_calls"] == 0 and calls == []
    assert again["answer"] == "Basic Tablet"
    assert again["last_run"]["computation"]["op"] == "min_item"
    assert not store.compiled_for(site, task["task"])
