"""Offline verification tests for compass_mcp_sol_bench.py ($0 API spend)."""
from __future__ import annotations

import asyncio
import gzip
import json
import sqlite3
from pathlib import Path

import httpx
import pytest

from atlas.compass.layout_store import LayoutStore

import sys

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
_ATLAS_DIR = _REPO_ROOT / "atlas"
if str(_ATLAS_DIR) not in sys.path:
    sys.path.insert(0, str(_ATLAS_DIR))

from eval.compass_mcp_sol_bench import (  # noqa: E402
    MODEL,
    BudgetExceededError,
    PersistentSpendGate,
    RequestSpendScope,
    _BudgetedOpenAITransport,
    _check_zero_persistence,
    _self_test_spend_gate,
    _spend_scope,
    _verify_native_evidence,
    summarize_paired_results,
)
from bench.openai_spend import OpenAISpendLedger  # noqa: E402


def test_spend_gate_self_test_and_429_release(tmp_path: Path) -> None:
    asyncio.run(_self_test_spend_gate())

    lp = tmp_path / "spend.json"
    gate = PersistentSpendGate(lp, max_run_usd=2.0, run_id="t429")

    class RateLimit429Transport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            return httpx.Response(429, headers={"content-type": "application/json"}, content=b'{"error":"rate"}', request=request)

    async def _run():
        tr = _BudgetedOpenAITransport(gate, inner=RateLimit429Transport())
        async with httpx.AsyncClient(transport=tr) as c:
            r = await c.post("https://api.openai.com/v1/responses", json={"model": MODEL})
            assert r.status_code == 429

    asyncio.run(_run())
    reloaded = OpenAISpendLedger.read(lp)
    assert reloaded.aborted is False
    assert reloaded.recorded_extra_usd == 0.0
    assert reloaded.running_total_usd == 0.0


def test_spend_gate_transport_error_fails_closed(tmp_path: Path) -> None:
    lp = tmp_path / "spend-err.json"
    gate = PersistentSpendGate(lp, max_run_usd=2.0, run_id="terr")

    class BoomTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("timeout after send")

    async def _run():
        tr = _BudgetedOpenAITransport(gate, inner=BoomTransport())
        sc = RequestSpendScope(arm="browser_use", req_id="r1", role="browser_use")
        async with httpx.AsyncClient(transport=tr) as c:
            with _spend_scope(sc):
                with pytest.raises(httpx.ReadTimeout):
                    await c.post("https://api.openai.com/v1/responses", json={"model": MODEL})
        assert sc.unpriced_errors == 1

    asyncio.run(_run())
    reloaded = OpenAISpendLedger.read(lp)
    assert reloaded.aborted is True
    assert reloaded.recorded_extra_usd >= 1.0


def test_spend_gate_persists_across_restarts_and_enforces_project_cap(tmp_path: Path) -> None:
    lp = tmp_path / "project-cap.json"
    ledger = OpenAISpendLedger(path=lp, project_budget_usd=15.0, recorded_extra_usd=14.90)
    ledger.recompute()
    ledger.save()

    gate = PersistentSpendGate(lp, max_run_usd=5.0, run_id="cap-check")
    with pytest.raises(BudgetExceededError):
        gate.reserve_call("call-1", reserve_usd=0.25)

    # Per-run ceiling ($5 default from bench.openai_spend.openai_run_budget_usd) cannot be bypassed.
    lp_fresh = tmp_path / "fresh-cap.json"
    with pytest.raises(ValueError, match="exceeds project per-run ceiling"):
        PersistentSpendGate(lp_fresh, max_run_usd=10.0, run_id="too-high")


def test_paired_summary_separates_native_and_fallback_and_includes_setup() -> None:
    rows = [
        # Pair 1: cold - both succeed natively
        {
            "track": "controlled",
            "site_id": "s1",
            "phase": "cold",
            "task": "t1",
            "arm": "browser_use",
            "correct": True,
            "wrong": False,
            "wall_ms": 10000.0,
            "model_calls": 3,
            "input_tokens": 5000,
            "output_tokens": 200,
            "usd": 0.02,
        },
        {
            "track": "controlled",
            "site_id": "s1",
            "phase": "cold",
            "task": "t1",
            "arm": "compass_mcp",
            "correct": True,
            "native_correct": True,
            "e2e_correct": True,
            "used_fallback": False,
            "wrong": False,
            "native_wrong": False,
            "answered_by": "compass_native_cold",
            "wall_ms": 2000.0,
            "model_calls": 1,
            "input_tokens": 500,
            "output_tokens": 20,
            "usd": 0.002,
            "db_zero_persistence_clean": True,
        },
        # Pair 2: warm_sibling - Compass falls back to Browser Use; must earn ZERO native credit
        # while still incurring full wall time and cost!
        {
            "track": "controlled",
            "site_id": "s1",
            "phase": "warm_sibling",
            "task": "t2",
            "arm": "browser_use",
            "correct": True,
            "wrong": False,
            "wall_ms": 10000.0,
            "model_calls": 3,
            "input_tokens": 5000,
            "output_tokens": 200,
            "usd": 0.02,
        },
        {
            "track": "controlled",
            "site_id": "s1",
            "phase": "warm_sibling",
            "task": "t2",
            "arm": "compass_mcp",
            "correct": True,
            "native_correct": False,
            "e2e_correct": True,
            "used_fallback": True,
            "wrong": False,
            "native_wrong": False,
            "answered_by": "browser_use_fallback",
            "wall_ms": 12000.0,
            "model_calls": 4,
            "input_tokens": 6000,
            "output_tokens": 250,
            "usd": 0.025,
            "db_zero_persistence_clean": True,
        },
    ]

    summary = summarize_paired_results(rows, setup_wall_ms_by_arm={"browser_use": 0.0, "compass_mcp": 1000.0})
    assert summary["paired_complete"] is True
    ov = summary["overall_including_setup"]
    assert ov["compass_native_only"]["verified_correct"] == 1
    assert ov["compass_e2e_with_fallback"]["verified_correct"] == 2
    # Setup time (1000ms) + both requests (2000 + 12000 = 14000ms) = 15000ms total
    assert ov["compass_native_only"]["total_wall_ms_including_setup"] == 15000.0
    assert ov["compass_native_only"]["wall_ms_per_verified_completion"] == 15000.0
    assert ov["compass_e2e_with_fallback"]["wall_ms_per_verified_completion"] == 7500.0
    # Incomplete pair detection
    incomplete = summarize_paired_results(rows[:-1])
    assert incomplete["paired_complete"] is False


def test_zero_persistence_detects_urls_paths_and_short_cells(tmp_path: Path) -> None:
    db = tmp_path / "dirty.sqlite"
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE t (k TEXT, v TEXT)")
    conn.execute("INSERT INTO t VALUES ('path', '/docs/limits')")
    conn.execute("INSERT INTO t VALUES ('short', '0')")
    conn.commit()
    conn.close()

    clean, violations = _check_zero_persistence(
        (db,),
        forbidden_strings=("https://example.com/docs/limits", "/docs/limits", "0", "clean-value"),
    )
    assert clean is False
    assert "/docs/limits" in violations
    assert "0" in violations
    assert "clean-value" not in violations


def test_spend_gate_cancelled_error_fails_closed(tmp_path: Path) -> None:
    lp = tmp_path / "spend-cancel.json"
    gate = PersistentSpendGate(lp, max_run_usd=2.0, run_id="tcancel")

    class CancelTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            raise asyncio.CancelledError()

    async def _run():
        tr = _BudgetedOpenAITransport(gate, inner=CancelTransport())
        async with httpx.AsyncClient(transport=tr) as c:
            with pytest.raises(asyncio.CancelledError):
                await c.post("https://api.openai.com/v1/responses", json={"model": MODEL})

    asyncio.run(_run())
    reloaded = OpenAISpendLedger.read(lp)
    assert reloaded.aborted is True
    assert reloaded.recorded_extra_usd >= 1.0


def test_spend_gate_gzip_response_decodes_cleanly(tmp_path: Path) -> None:
    lp = tmp_path / "spend-gzip.json"
    gate = PersistentSpendGate(lp, max_run_usd=2.0, run_id="tgzip")

    raw_json = json.dumps({
        "id": "resp_gz",
        "usage": {
            "input_tokens": 1000,
            "output_tokens": 100,
            "total_tokens": 1100,
            "input_tokens_details": {
                "cached_tokens": 200,
                "cache_write_tokens": 500,
                "cache_write_tokens_details": {"ttl_30m_tokens": 500, "ttl_12h_tokens": 0},
            },
            "output_tokens_details": {"reasoning_tokens": 40},
        },
    }).encode("utf-8")
    compressed = gzip.compress(raw_json)

    class GzipTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                headers={
                    "content-type": "application/json",
                    "content-encoding": "gzip",
                    "content-length": str(len(compressed)),
                },
                content=compressed,
                request=request,
            )

    async def _run():
        tr = _BudgetedOpenAITransport(gate, inner=GzipTransport())
        sc = RequestSpendScope(arm="test", req_id="gz", role="test")
        async with httpx.AsyncClient(transport=tr) as c:
            with _spend_scope(sc):
                resp = await c.post("https://api.openai.com/v1/responses", json={"model": MODEL})
                assert resp.status_code == 200
                assert resp.json()["id"] == "resp_gz"
        assert sc.calls == 1 and sc.usd > 0

    asyncio.run(_run())


def test_spend_gate_blocks_large_request_before_send_and_aborts_on_overcap(tmp_path: Path) -> None:
    lp = tmp_path / "spend-presend.json"
    gate = PersistentSpendGate(lp, max_run_usd=0.55, run_id="tpresend")

    called = False

    class MustNotSendTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            nonlocal called
            called = True
            return httpx.Response(200, content=b"{}", request=request)

    # 150,000 text bytes (including plain text starting with data:image/) + 30,000 max_output_tokens => > $0.60 > $0.55!
    async def _run_presend():
        tr = _BudgetedOpenAITransport(gate, inner=MustNotSendTransport())
        async with httpx.AsyncClient(transport=tr) as c:
            for payload in (
                {"model": MODEL, "input": "x" * 150_000, "max_output_tokens": 30_000},
                {"model": MODEL, "input": "data:image/" + ("x" * 150_000), "max_output_tokens": 30_000},
            ):
                with pytest.raises(BudgetExceededError):
                    await c.post("https://api.openai.com/v1/responses", json=payload)

    asyncio.run(_run_presend())
    assert called is False, "Over-budget request must be blocked BEFORE sending upstream"

    # Defense-in-depth: even if an upstream response somehow settles above cap, abort immediately.
    lp2 = tmp_path / "spend-overcap.json"
    gate2 = PersistentSpendGate(lp2, max_run_usd=0.55, run_id="tovercap")

    class ExpensiveTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            body = json.dumps({
                "id": "resp_big",
                "usage": {
                    "input_tokens": 150_000,
                    "output_tokens": 30_000,
                    "input_tokens_details": {"cached_tokens": 0},
                },
            }).encode("utf-8")
            return httpx.Response(200, headers={"content-type": "application/json"}, content=body, request=request)

    async def _run_defense():
        tr = _BudgetedOpenAITransport(gate2, inner=ExpensiveTransport())
        async with httpx.AsyncClient(transport=tr) as c:
            with pytest.raises(BudgetExceededError):
                await c.post("https://api.openai.com/v1/responses", json={"model": MODEL, "max_output_tokens": 256})

    asyncio.run(_run_defense())
    reloaded = OpenAISpendLedger.read(lp2)
    assert reloaded.aborted is True
    assert reloaded.running_total_usd >= 0.60


def test_zero_persistence_empty_layout_store_no_false_positive_and_catches_embedded_and_raw(tmp_path: Path) -> None:
    db = tmp_path / "layouts.sqlite"
    LayoutStore(str(db), "owner-1")
    clean, violations = _check_zero_persistence(
        (db,),
        forbidden_strings=("date", "boolean", "root", "https://www.postgresql.org/docs/current/datatype.html", "/docs/current/datatype.html"),
    )
    assert clean is True, f"Unexpected false-positive violations on empty LayoutStore: {violations}"

    dirty = tmp_path / "embedded.sqlite"
    conn = sqlite3.connect(str(dirty))
    conn.execute("CREATE TABLE t (payload TEXT)")
    conn.execute("INSERT INTO t VALUES (?)", (json.dumps(["0", {"entity": "date"}]),))
    conn.commit()
    conn.close()
    clean2, violations2 = _check_zero_persistence((dirty,), forbidden_strings=("0", "date", "unrelated"))
    assert clean2 is False
    assert "0" in violations2
    assert "date" in violations2
    assert "unrelated" not in violations2

    # Raw/WAL-only deleted short token ("date") and long token ("Alpha Sensor") must BOTH be caught!
    raw_db = tmp_path / "raw_only.sqlite"
    conn3 = sqlite3.connect(str(raw_db))
    conn3.execute("CREATE TABLE t (v TEXT)")
    conn3.execute("INSERT INTO t VALUES ('date')")
    conn3.execute("INSERT INTO t VALUES ('Alpha Sensor')")
    conn3.commit()
    conn3.execute("DELETE FROM t")
    conn3.commit()
    conn3.close()
    clean3, violations3 = _check_zero_persistence((raw_db,), forbidden_strings=("date", "Alpha Sensor", "unrelated"))
    assert clean3 is False
    assert "date" in violations3
    assert "Alpha Sensor" in violations3
    assert "unrelated" not in violations3


def test_verify_native_evidence_requires_exact_coordinates_and_flags() -> None:
    html = (
        b"<html><body><table><thead><tr><th>Product</th><th>Price</th></tr></thead>"
        b"<tbody><tr><td>Beta</td><td>$245</td></tr></tbody></table></body></html>"
    )
    good_res = {
        "status": "answer",
        "answer": "$245",
        "reused_answer": False,
        "reused_method": True,
        "evidence": {
            "source": "chromium-native-lookup",
            "structure": "html_table",
            "url": "https://example.com/catalog",
            "headers": ["Product", "Price"],
            "table_index": 0,
            "row_index": 0,
            "key_column": "Product",
            "key_value": "Beta",
            "field_column": "Price",
            "displayed": "$245",
            "ax_verified": True,
            "visibility_verified": True,
            "stability_verified": True,
        },
    }
    ok, truth, visited = _verify_native_evidence(
        res=good_res,
        target_url="https://example.com/catalog",
        live_html=html,
        key_col="Product",
        key_val="Beta",
        field_col="Price",
        expected_mutated_value="$245",
    )
    assert ok is True and truth == "$245" and visited is True

    # Tampered row_index must fail
    bad_res = json.loads(json.dumps(good_res))
    bad_res["evidence"]["row_index"] = 1
    ok2, _, _ = _verify_native_evidence(
        res=bad_res,
        target_url="https://example.com/catalog",
        live_html=html,
        key_col="Product",
        key_val="Beta",
        field_col="Price",
        expected_mutated_value="$245",
    )
    assert ok2 is False


def test_compass_first_paired_bench_manifest_and_offline_controlled_run(tmp_path) -> None:
    """Verify preregistered panel_v1 manifest grammar + offline end-to-end paired runner mechanics ($0 spend)."""
    from atlas.compass.table_query import parse_unanchored_table_query
    from eval.compass_first_paired_bench import _run_compass_first_site, _summarize, run_paired_evaluation
    from tests.test_compass_native_mcp import _STYLES_CSS, _catalog_html, controlled_site

    manifest_p = Path("atlas/eval/manifests/compass_first_paired_panel_v1.json")
    manifest = json.loads(manifest_p.read_text(encoding="utf-8"))
    assert len(manifest["sites"]) == 6
    assert len({s["domain"] for s in manifest["sites"]}) == 6
    for s in manifest["sites"]:
        assert len(s["requests"]) == 3
        for req in s["requests"]:
            q = parse_unanchored_table_query(req["task"], allow_quoted_literals=True)
            assert q is not None, f"Unparseable manifest query: {req['task']}"
            assert q.field == req["field"] and q.value == req["value"]

    # Budget ceiling above $5 must fail closed immediately!
    with pytest.raises(ValueError, match="--max-usd"):
        asyncio.run(
            run_paired_evaluation(
                manifest_path=manifest_p,
                report_path=tmp_path / "r.json",
                evidence_dir=tmp_path / "ev",
                ledger_path=tmp_path / "ledger.json",
                max_usd=5.01,
            )
        )

    # Offline controlled site test of `_run_compass_first_site` (NO approved_urls, choose=None, close & reopen!).
    rows = [("Alpha Sensor", "$120", "Active"), ("Beta Relay", "$245", "Active"), ("Gamma Valve", "$390", "Active")]

    def render(path: str):
        if path == "/nav.css":
            return "nav a { display: inline-block; padding: 6px 10px; }", "text/css"
        if path == "/styles.css":
            return _STYLES_CSS, "text/css"
        if path == "/":
            return (
                "<!doctype html><html><head><link rel='stylesheet' href='/nav.css'></head>"
                "<body><h1>Home</h1><nav><a href='/about'>About</a> <a href='/x9k2'>Product Catalog</a></nav></body></html>",
                "text/html",
            )
        if path == "/about":
            return "<html><body><h1>About</h1></body></html>", "text/html"
        if path == "/x9k2":
            return _catalog_html(rows), "text/html"
        return None

    fallback_called = []

    async def never_called_bu(**kwargs):
        fallback_called.append(kwargs)
        raise AssertionError("Fallback should not be called on verified native hits")

    with controlled_site(render) as (base, _):
        site_spec = {
            "site_id": "offline_ctrl",
            "domain": "127.0.0.1",
            "start_url": base + "/",
            "target_url": base + "/x9k2",
            "arm_order": "compass_first_first",
            "requests": [
                {"phase": "cold", "task": 'What is the Price for Product = "Alpha Sensor"?', "field": "Price", "key": "Product", "value": "Alpha Sensor"},
                {"phase": "warm_reworded", "task": 'Return the Price where Product is "Beta Relay".', "field": "Price", "key": "Product", "value": "Beta Relay"},
                {"phase": "warm_sibling", "task": 'Find the Price for "Gamma Valve".', "field": "Price", "key": "Product", "value": "Gamma Valve"},
            ],
        }
        ev_dir = tmp_path / "ev_offline"
        ev_dir.mkdir()
        out_rows, setup_ms = asyncio.run(
            _run_compass_first_site(
                api_key="test-key",
                gate=None,  # type: ignore[arg-type]
                site=site_spec,
                evidence_dir=ev_dir,
                explore_budget_s=8.0,
                allow_local_fixtures=True,
                browser_use_runner=never_called_bu,
            )
        )
        assert len(out_rows) == 3 and setup_ms > 0
        assert fallback_called == []
        assert [r["native_correct"] for r in out_rows] == [True, True, True]
        assert [r["reused_method"] for r in out_rows] == [False, True, True]
        assert all(r["db_zero_persistence_clean"] for r in out_rows)
        assert all(Path(r["evidence_file"]).exists() for r in out_rows)
        summ = _summarize(out_rows, [], {"compass_first": setup_ms})
        assert summ["compass_first_native_only"]["verified_correct"] == 3
        assert summ["compass_first_native_only"]["wrong"] == 0


def test_compass_first_paired_bench_url_matching_native_isolation_and_checkpoint(tmp_path) -> None:
    """Verify the 3 pre-spend audit fixes:
    1. Multi-page exploration matches observed HTML strictly by evidence URL (not last fetched page).
    2. `_summarize(..., native_only=True)` isolates native wall/calls/USD from fallback spend.
    3. Partial checkpointing writes `completed=False` + `aborted_error` on budget exhaustion.
    """
    from eval.compass_first_paired_bench import _run_compass_first_site, _summarize, run_paired_evaluation
    from tests.test_compass_native_mcp import _STYLES_CSS, _catalog_html, controlled_site

    # 1) Multi-page exploration with competing sibling fetched AFTER the winning page!
    rows = [("Alpha Sensor", "$120", "Active")]

    def render_multi(path: str):
        if path == "/nav.css":
            return "nav a { display: inline-block; padding: 6px 10px; }", "text/css"
        if path == "/styles.css":
            return _STYLES_CSS, "text/css"
        if path == "/":
            return (
                "<!doctype html><html><head><link rel='stylesheet' href='/nav.css'></head>"
                "<body><h1>Home</h1><nav>"
                "<a href='/catalog'>Product Price Catalog</a> "
                "<a href='/catalog-notes'>Product Price Guide</a>"
                "</nav></body></html>",
                "text/html",
            )
        if path == "/catalog":
            return _catalog_html(rows), "text/html"
        if path == "/catalog-notes":
            return "<html><body><h1>Product Price Guide</h1><p>No tables here.</p></body></html>", "text/html"
        return None

    with controlled_site(render_multi) as (base, _):
        site_spec = {
            "site_id": "multi_ctrl",
            "domain": "127.0.0.1",
            "start_url": base + "/",
            "target_url": base + "/catalog",
            "arm_order": "compass_first_first",
            "requests": [
                {"phase": "cold", "task": 'What is the Price for Product = "Alpha Sensor"?', "field": "Price", "key": "Product", "value": "Alpha Sensor"},
            ],
        }
        ev_dir = tmp_path / "ev_multi"
        ev_dir.mkdir()
        out_rows, _ = asyncio.run(
            _run_compass_first_site(
                api_key="test-key",
                gate=None,  # type: ignore[arg-type]
                site=site_spec,
                evidence_dir=ev_dir,
                explore_budget_s=8.0,
                allow_local_fixtures=True,
            )
        )
        assert len(out_rows) == 1
        assert out_rows[0]["native_correct"] is True
        assert out_rows[0]["live_evidence_truth"] == "$120"
        assert b"Alpha Sensor" in Path(out_rows[0]["evidence_file"]).read_bytes()

    # 2) Isolated native-only summary must NOT include fallback wall/calls/USD.
    synth = [
        {
            "arm": "compass_first",
            "phase": "cold",
            "correct": True,
            "native_correct": False,
            "wrong": False,
            "native_wrong": False,
            "used_fallback": True,
            "reused_method": False,
            "native_ms": 1200.0,
            "fallback_ms": 14000.0,
            "wall_ms": 15200.0,
            "model_calls": 6,
            "usd": 0.042,
            "db_zero_persistence_clean": True,
        },
        {
            "arm": "compass_first",
            "phase": "warm_reworded",
            "correct": True,
            "native_correct": True,
            "wrong": False,
            "native_wrong": False,
            "used_fallback": False,
            "reused_method": True,
            "native_ms": 400.0,
            "fallback_ms": 0.0,
            "wall_ms": 400.0,
            "model_calls": 0,
            "usd": 0.0,
            "db_zero_persistence_clean": True,
        },
    ]
    summ = _summarize(synth, [], {"compass_first": 100.0})
    assert summ["compass_first_native_only"]["verified_correct"] == 1
    assert summ["compass_first_native_only"]["request_wall_ms_total"] == 1600.0
    assert summ["compass_first_native_only"]["usd"] == 0.0
    assert summ["compass_first_native_only"]["model_calls"] == 0
    assert summ["compass_first_e2e"]["verified_correct"] == 2
    assert summ["compass_first_e2e"]["request_wall_ms_total"] == 15600.0
    assert summ["compass_first_e2e"]["usd"] == 0.042
    assert summ["compass_first_e2e"]["model_calls"] == 6

    # 3) Budget exhaustion writes partial checkpoint with `completed=False` and `aborted_error`.
    mini_manifest = {
        "panel_id": "checkpoint_test",
        "sites": [
            {
                "site_id": "s1",
                "domain": "example.com",
                "start_url": "https://example.com/",
                "target_url": "https://example.com/t",
                "arm_order": "browser_use_first",
                "requests": [
                    {"phase": "cold", "task": 'What is the Price for Product = "Alpha"?', "field": "Price", "key": "Product", "value": "Alpha"},
                ],
            }
        ],
        "controls": [],
    }
    mf_path = tmp_path / "mini.json"
    mf_path.write_text(json.dumps(mini_manifest), encoding="utf-8")
    key_file = tmp_path / "key.txt"
    key_file.write_text("sk-test-dummy\n", encoding="utf-8")
    rep_path = tmp_path / "partial_report.json"

    import eval.compass_first_paired_bench as cfpb

    orig_bu = cfpb._run_browser_use_one

    async def boom_bu(**kwargs):
        raise BudgetExceededError("simulated budget cap")

    cfpb._run_browser_use_one = boom_bu
    try:
        with pytest.raises(BudgetExceededError):
            asyncio.run(
                run_paired_evaluation(
                    manifest_path=mf_path,
                    report_path=rep_path,
                    evidence_dir=tmp_path / "ev_cp",
                    ledger_path=tmp_path / "cp_ledger.json",
                    max_usd=1.0,
                    api_key_file=str(key_file),
                )
            )
    finally:
        cfpb._run_browser_use_one = orig_bu

    assert rep_path.exists()
    partial = json.loads(rep_path.read_text(encoding="utf-8"))
    assert partial["completed"] is False
    assert "BudgetExceededError" in (partial["aborted_error"] or "")
