"""Offline regressions for Compass MCP cleanup failures and nested endpoint-shape drift."""

import io
import json
import urllib.request
from types import SimpleNamespace

import pytest

from atlas import stale
from atlas.compass.mcp_session import CompassMCPPolicy, CompassSessionManager


class FakeEngine:
    def __init__(self, *, start_error=None, close_error=None):
        self.start_error = start_error
        self.close_error = close_error
        self.close_calls = 0
        self.status_calls = 0
        self.action_calls = 0
        self.registry = SimpleNamespace()

    @staticmethod
    def _payload(*, terminal=False, closed=False, status="active"):
        return {"ok": True, "terminal": terminal, "closed": closed, "status": status, "result": None}

    def start_interactive(self, spec, **kwargs):
        if self.start_error is not None:
            raise RuntimeError(self.start_error)
        return self._payload()

    def interactive_status(self):
        self.status_calls += 1
        return self._payload()

    def execute_interactive_action(self, action):
        self.action_calls += 1
        return self._payload()

    def close_interactive(self):
        self.close_calls += 1
        if self.close_error is not None:
            raise RuntimeError(self.close_error)
        return self._payload(terminal=True, closed=True, status="closed")


@pytest.fixture
def make_manager():
    managers = []

    def make(*, session_ttl_s=5.0, start_error=None, close_error=None, max_sessions=8):
        now = [100.0]
        engines = []

        def engine_factory(leaf_model):
            engine = FakeEngine(start_error=start_error, close_error=close_error)
            engines.append(engine)
            return engine

        manager = CompassSessionManager(
            CompassMCPPolicy(session_ttl_s=session_ttl_s, max_sessions=max_sessions),
            engine_factory=engine_factory,
            now=lambda: now[0],
        )
        managers.append(manager)
        return manager, engines, now

    yield make
    for manager in managers:
        manager.close_all()


def start_fake(manager):
    response = manager.start_session(goal="perform a local read")
    assert response["ok"] is True, response.get("error")
    return response["session_id"]


def test_idle_expiry_close_success_returns_structured_session_expired(make_manager):
    manager, engines, now = make_manager()
    sid = start_fake(manager)
    sess = manager._sessions[sid]

    now[0] += 6.0
    payload = manager.session_status(sid)

    assert payload["ok"] is False
    assert payload["terminal"] is True
    assert payload["status"] == "session_expired"
    assert payload["error_code"] == "session_expired"
    assert payload["session_id"] == sid
    assert sid not in manager._sessions
    assert sess.closed is True and sess.terminal is True
    assert engines[0].close_calls == 1


def test_idle_expiry_close_failure_is_structured_redacted_and_retains_session(make_manager):
    manager, engines, now = make_manager()
    sid = start_fake(manager)
    sess = manager._sessions[sid]
    engines[0].close_error = "cleanup failed for https://user@example.test/?password=cleanup-secret"

    now[0] += 6.0
    payload = manager.session_status(sid)
    encoded = json.dumps(payload)

    assert payload["ok"] is False
    assert payload["terminal"] is True
    assert payload["status"] == "session_error"
    assert payload["error_code"] == "session_error"
    assert payload["session_id"] == sid
    assert "expired after idle TTL" in payload["error"]
    assert "cleanup close failed" in payload["error"]
    assert "password=[redacted]" in encoded
    assert "cleanup-secret" not in encoded
    assert "user@example.test" not in encoded
    assert sid in manager._sessions
    assert sess.disposal_unproven is True
    assert sess.closed is True and sess.terminal is True
    assert engines[0].close_calls == 1
    assert engines[0].status_calls == 0


def test_idle_expiry_close_failure_in_execute_action_does_not_raise_or_execute(make_manager):
    manager, engines, now = make_manager()
    sid = start_fake(manager)
    engines[0].close_error = "close exploded"

    now[0] += 6.0
    payload = manager.execute_action(sid, {"type": "compute", "id": "calc", "expression": "1"})

    assert payload["ok"] is False
    assert payload["terminal"] is True
    assert payload["status"] == "session_error"
    assert payload["error_code"] == "session_error"
    assert sid in manager._sessions
    assert engines[0].close_calls == 1
    assert engines[0].action_calls == 0


def test_start_cleanup_close_failure_does_not_mask_start_error_and_is_redacted(make_manager):
    manager, engines, _now = make_manager(
        start_error="start exploded",
        close_error="cleanup failed password=cleanup-secret",
    )

    payload = manager.start_session(goal="perform a local read")
    encoded = json.dumps(payload)

    assert payload["ok"] is False
    assert payload["terminal"] is True
    assert payload["status"] == "start_failed"
    assert "start exploded" in payload["error"]
    assert "cleanup close failed" in payload["error"]
    assert "password=[redacted]" in encoded
    assert "cleanup-secret" not in encoded
    assert len(manager._sessions) == 1
    sess = next(iter(manager._sessions.values()))
    assert sess.disposal_unproven is True
    assert engines[0].close_calls == 1


def test_explicit_close_failure_is_structured_marks_terminal_and_retains_session(make_manager):
    manager, engines, _now = make_manager()
    sid = start_fake(manager)
    sess = manager._sessions[sid]
    engines[0].close_error = "close failed password=close-secret"

    payload = manager.close_session(sid)
    encoded = json.dumps(payload)

    assert payload["ok"] is False
    assert payload["terminal"] is True
    assert payload["status"] == "close_failed"
    assert payload["error_code"] == "close_failed"
    assert "password=[redacted]" in encoded
    assert "close-secret" not in encoded
    assert sess.closed is True and sess.terminal is True
    assert sid in manager._sessions
    assert sess.disposal_unproven is True

    engines[0].close_error = None
    retry = manager.close_session(sid)
    assert retry["ok"] is True
    assert sess.disposal_unproven is False


def test_failed_close_keeps_capacity_until_disposal_is_proven(make_manager):
    manager, engines, _now = make_manager(max_sessions=1)
    sid = start_fake(manager)
    engines[0].close_error = "close failed"

    assert manager.close_session(sid)["error_code"] == "close_failed"
    second = manager.start_session(goal="perform another local read")
    assert second["ok"] is False and second["error_code"] == "session_limit"
    assert len(manager._sessions) == 1

    engines[0].close_error = None
    assert manager.close_session(sid)["ok"] is True
    third = manager.start_session(goal="perform another local read")
    assert third["ok"] is True


def _endpoint_map(endpoint_shape):
    return {
        "site": "s.org",
        "base_url": "https://s.org/",
        "version": 1,
        "templates": [],
        "connectors": [],
        "pages": [],
        "links": [],
        "site_actions": [{
            "kind": "http_json",
            "name": "search",
            "url_template": "https://s.org/api?q={query}&n={limit}",
            "endpoint_shape": endpoint_shape,
        }],
    }


def _response(body):
    return io.BytesIO(json.dumps(body).encode())


def _run_endpoint(monkeypatch, endpoint_shape, body):
    def open_endpoint(self, req, data=None, timeout=None):
        return _response(body)

    monkeypatch.setattr(urllib.request.OpenerDirector, "open", open_endpoint)
    return stale.check_endpoints(_endpoint_map(endpoint_shape))[0]


def test_matching_nested_canonical_shape_is_fresh(monkeypatch):
    shape = {"user": {"id": "int", "name": "str"}, "total": "int"}
    row = _run_endpoint(monkeypatch, shape, {"user": {"id": 7, "name": "Ada"}, "total": 1})
    assert row["status"] == "fresh"


@pytest.mark.parametrize("body", [
    {"user": {"name": "Ada"}, "total": 1},  # nested key removal
    {"user": {"account": 7, "name": "Ada"}, "total": 1},  # nested key rename
    {"user": {"id": "7", "name": "Ada"}, "total": 1},  # nested scalar type change
    {"user": {"id": 7, "name": "Ada"}, "total": "1"},  # top-level scalar type change
])
def test_nested_breaking_shape_changes_are_broken(monkeypatch, body):
    shape = {"user": {"id": "int", "name": "str"}, "total": "int"}
    row = _run_endpoint(monkeypatch, shape, body)
    assert row["status"] == "broken"


def test_nested_list_item_shape_is_checked(monkeypatch):
    shape = {"results": [{"id": "int", "name": "str"}], "total": "int"}
    fresh = _run_endpoint(monkeypatch, shape, {"results": [{"id": 7, "name": "Ada"}], "total": 1})
    assert fresh["status"] == "fresh"

    broken = _run_endpoint(monkeypatch, shape, {"results": [{"account": 7, "name": "Ada"}], "total": 1})
    assert broken["status"] == "broken"


def test_empty_list_does_not_contradict_a_stored_list_item_shape(monkeypatch):
    shape = {"results": [{"id": "int"}], "total": "int"}
    row = _run_endpoint(monkeypatch, shape, {"results": [], "total": 0})
    assert row["status"] == "fresh"


def test_legacy_scalar_placeholders_remain_presence_only(monkeypatch):
    row = _run_endpoint(monkeypatch, {"results": 1, "total": 1}, {"results": [], "total": 0})
    assert row["status"] == "fresh"


def test_top_level_list_shape_checks_nested_item_keys(monkeypatch):
    assert stale._shape_matches([{"user": {"id": "int"}}], [{"user": {"id": "int"}}]) is True
    assert stale._shape_matches([{"user": {"id": "int"}}], [{"user": {"account": "int"}}]) is False
    assert stale._shape_matches([{"user": {"id": "int"}}], [{"user": {"id": "str"}}]) is False
