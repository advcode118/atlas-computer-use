"""Regression tests for clean-install and user-facing faults found during release checks."""
from __future__ import annotations

import builtins
import json
from pathlib import Path
from unittest import mock

import pytest

import compass
from compass.actions import not_opened
from compass.act_agent import AgentActions
from compass.browser_use import run_browser_use_sync
from compass.engine import Compass
from compass.mcp_server import build_mcp
from compass.spend import AuthenticationError, resolve_openai_key
from compass.store import CompassStore
from tests.test_compass_actions import Actor, _eng
from tests.test_compass_several import page, shop  # noqa: F401


def _clear_key_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("COMPASS_OPENAI_KEY_FILE", str(tmp_path / "missing-openai.key"))


def _block_browser_use(monkeypatch: pytest.MonkeyPatch) -> None:
    real_import = builtins.__import__

    def no_browser_use(name, *args, **kwargs):
        if name == "browser_use" or name.startswith("browser_use."):
            raise ModuleNotFoundError("No module named 'browser_use'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_browser_use)


def test_missing_browser_use_returns_error_outcome_instead_of_crashing(monkeypatch: pytest.MonkeyPatch) -> None:
    """On a default install without [all], fallback must return a clean FallbackOutcome rather than raising ModuleNotFoundError."""
    _block_browser_use(monkeypatch)
    out = run_browser_use_sync("What is the title?", "https://example.com/")
    assert out.ok is False
    assert out.error and "browser-use" in out.error.lower()


def test_missing_api_key_raises_authentication_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _clear_key_env(monkeypatch, tmp_path)
    with pytest.raises(AuthenticationError, match="OPENAI_API_KEY"):
        resolve_openai_key()


def test_act_surfaces_missing_api_key_instead_of_bare_model_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """`eng.act` must tell the user OPENAI_API_KEY is missing, not opaque `model_error`."""
    _clear_key_env(monkeypatch, tmp_path)
    eng = Compass(db_path=tmp_path / "c.db")
    try:
        # Fake Tab so we do not even need a browser for this unit test.
        fake_tab = mock.MagicMock()
        fake_tab.url.return_value = "https://example.com/"
        fake_tab.state.return_value = ("https://example.com/", "Example Domain")
        fake_tab.observe.return_value = {"url": "https://example.com/", "title": "Example", "els": [], "text": "Example Domain"}
        fake_tab.sent = []
        fake_tab.table = None
        fake_tab.downloads = []
        fake_tab.kept = []
        fake_tab.strayed = False
        fake_tab.refused.return_value = ""
        fake_tab.locked.return_value = False
        fake_tab.loading.return_value = False
        fake_tab.status.return_value = 200
        with mock.patch("compass.act_runner.ActionRunner._open", return_value=fake_tab):
            res = eng.act("Read the heading", "https://example.com/", fallback=False)
    finally:
        eng.close()
    assert not res.ok
    assert res.status == "error"
    assert res.reason and "OPENAI_API_KEY" in res.reason


def test_a_key_refused_after_something_was_sent_still_says_so(tmp_path, shop, page) -> None:  # noqa: F811
    class Refused(Actor):
        def __call__(self, **kw):
            if self.calls:
                raise AuthenticationError("OpenAI HTTP 401: no such key")
            return super().__call__(**kw)

    page("/kit", "<button onclick=\"fetch('/order',{method:'POST'}).then(()=>o.textContent='Thanks')\">Add to basket</button><p id=o></p>")
    eng = _eng(tmp_path, Refused([{"steps": [("click", ("button", "Add to basket"), "")]}]))
    try:
        r = eng.act(f"On {shop.url}/kit add it to the basket and tell me the total", f"{shop.url}/kit", commit_approved=True, fallback=False)
    finally:
        eng.close()
    assert len(shop.writes) == 1 and r.answer is None
    assert "after sending data" in r.reason and "401" in r.reason


def test_watch_stops_immediately_on_error_without_sleeping(tmp_path: Path) -> None:
    """When look 1 returns status='error' (e.g. missing API key), watch must not sleep for hours retrying."""
    from compass.engine import CompassResult
    from compass.watching import watch

    sleeps: list[float] = []

    class FakeEng:
        def act(self, *args, **kwargs):
            return CompassResult(
                status="error",
                answer=None,
                source="unsure",
                reason="OPENAI_API_KEY is not set. Export OPENAI_API_KEY in your environment or pass api_key=...",
            )

    results = list(watch(FakeEng(), "Price of kettle", "https://example.com/", every_s=60.0, sleep=sleeps.append))
    assert len(results) == 1
    assert results[0].status == "error"
    assert "OPENAI_API_KEY" in (results[0].reason or "")
    assert sleeps == []


def test_compass_instance_has_watch_method(tmp_path: Path) -> None:
    """README shows `compass = Compass()` and `for r in compass.watch(...)`."""
    eng = Compass(db_path=tmp_path / "c.db")
    try:
        assert hasattr(eng, "watch") and callable(eng.watch)
    finally:
        eng.close()


def test_module_act_accepts_trace_dir(tmp_path: Path) -> None:
    """README says to pass `trace_dir=` to `act`; module-level `compass.act` must forward it."""
    import inspect

    assert "trace_dir" in inspect.signature(compass.act).parameters


def test_stats_counts_action_skills_and_sites(tmp_path: Path) -> None:
    """`compass stats` / `compass_stats` must count routes saved in `action_skills`, not only `skills`."""
    store = CompassStore(tmp_path / "c.db")
    try:
        store.save_action_skill({
            "skill_id": "act_1",
            "site": "example.com",
            "summary": "Find price of {item}",
            "start_url": "https://example.com/",
            "steps": [],
            "params": ["item"],
        })
        st = store.stats()
        assert st["skills_learned"] == 1
        assert st["sites_known"] == 1
    finally:
        store.close()


def test_not_opened_gives_plain_messages_for_timeout_and_invalid_url() -> None:
    timeout_msg = not_opened(
        RuntimeError('Page.goto: Timeout 25000ms exceeded.\nCall log:\n  - navigating to "http://127.0.0.1:9999/hang", waiting until "domcontentloaded"\n')
    )
    assert "Timeout 25000ms" in timeout_msg
    assert "Call log" not in timeout_msg
    assert "load" in timeout_msg.lower()

    invalid_msg = not_opened(
        RuntimeError('Page.goto: Protocol error (Page.navigate): Cannot navigate to invalid URL\nCall log:\n  - navigating to "not-a-valid-address"\n')
    )
    assert "Call log" not in invalid_msg
    assert "http://" in invalid_msg and "https://" in invalid_msg


def test_act_start_rejects_invalid_scheme_before_browser(tmp_path: Path) -> None:
    eng = Compass(db_path=tmp_path / "c.db")
    try:
        acts = AgentActions(eng)
        for bad in ("not-a-valid-address", "htp://example.com"):
            out = acts.start("Read the title", bad)
            assert out["ok"] is False
            assert out["status"] == "error"
            assert "http://" in out["error"] and "https://" in out["error"]
            assert "Call log" not in out["error"]
    finally:
        eng.close()


def test_mcp_compass_run_returns_error_dict_instead_of_crashing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """`compass_run` with missing key / missing browser_use must return a clean dict error, not raise UnexpectedToolError."""
    _clear_key_env(monkeypatch, tmp_path)
    _block_browser_use(monkeypatch)
    store = CompassStore(tmp_path / "c.db")
    try:
        mcp = build_mcp(None, store, enable_llm=True)
        tool = mcp._tool_manager._tools["compass_run"]
        out = tool.fn(task="What is the title?", start_url="https://example.com/")
        assert isinstance(out, dict)
        assert out.get("ok") is False
        assert "OPENAI_API_KEY" in json.dumps(out)
    finally:
        store.close()


def test_mcp_http_without_token_exits_with_clean_parser_error(capsys: pytest.CaptureFixture[str]) -> None:
    from compass.mcp_server import main as mcp_main

    with pytest.raises(SystemExit) as excinfo:
        mcp_main(["--http", "--token", ""])
    assert excinfo.value.code == 2
    err = capsys.readouterr().err
    assert "--token" in err
    assert "Traceback" not in err


def test_cli_run_missing_api_key_prints_clean_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from compass.cli import main as cli_main

    _clear_key_env(monkeypatch, tmp_path)
    _block_browser_use(monkeypatch)
    with pytest.raises(SystemExit) as excinfo:
        cli_main(["run", "What is the title?", "--url", "https://example.com/", "--db", str(tmp_path / "c.db")])
    assert excinfo.value.code == 1
    err = capsys.readouterr().err
    assert "OPENAI_API_KEY" in err
    assert "Traceback" not in err


def test_mcp_act_start_picture_help_matches_brief_output(tmp_path: Path) -> None:
    store = CompassStore(tmp_path / "c.db")
    try:
        mcp = build_mcp(None, store)
        tool = mcp._tool_manager._tools["act_start"]
        pic_desc = tool.parameters["properties"]["picture"]["description"]
        assert "metadata.picture" not in pic_desc
        assert "picture" in pic_desc
    finally:
        store.close()
