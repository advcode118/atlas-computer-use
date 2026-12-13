"""Offline contract tests for the independent Compass layout memory store."""
import json
import sqlite3
import sys
import types
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from atlas.compass import layout_store
from atlas.compass.layout_store import LAYOUT_TTL_SECONDS, LayoutStore

URL = "https://data.example.com/catalog/table"
HEADERS = ("id", "name", "price")
NEW_HEADERS = ("id", "name", "sale_price", "price")


@pytest.fixture
def clock(monkeypatch):
    value = [1_800_000_000.0]
    monkeypatch.setattr(layout_store, "_now", lambda: value[0])
    return value


def check(store, url, field, expected, ok):
    selected = store.lookup(url, field)
    assert selected == expected
    store.record_check(url, field, selected, ok)


def test_lookup_keys_exact_url_and_field(tmp_path):
    store = LayoutStore(str(tmp_path / "layouts.db"), "tenant-a")
    store.learn(URL, "price", HEADERS)

    assert store.lookup(URL, "price") == HEADERS
    assert store.lookup(URL, "PRICE") is None
    assert store.lookup(URL + "/", "price") is None
    assert store.lookup(URL + "?page=1", "price") is None
    assert store.lookup(URL, "other") is None
    assert store.site_map(URL)["fields"]["price"]["serving"]["key_header"] == "id"
    store.close()


def test_exact_units_do_not_share_layouts_or_trust(tmp_path):
    path = str(tmp_path / "layouts.db")
    headers = ("Name", "MW")
    first = LayoutStore(path, "tenant-a", public_layouts={URL: headers})
    second = LayoutStore(path, "tenant-b", public_layouts={URL: headers})
    try:
        first.learn(URL, "MW", headers)
        assert second.lookup(URL, "MW") is None
        check(first, URL, "MW", headers, True)
        assert second.lookup(URL, "MW") == headers
        assert second.lookup(URL, "mW") is None
        with pytest.raises(ValueError, match="exactly match"):
            second.record_check(URL, "mW", headers, False)
        second.learn(URL, "mW", ("Name", "mW"))
        assert second.lookup(URL, "mW") == ("Name", "mW")
        assert first.lookup(URL, "mW") is None
        assert second.site_map(URL)["fields"]["MW"]["serving"]["failures"] == 0
    finally:
        first.close()
        second.close()


def test_concurrent_checks_retire_the_shared_layout(tmp_path):
    path = str(tmp_path / "layouts.db")
    stores = [LayoutStore(path, f"tenant-{i}", public_layouts={URL: HEADERS}) for i in range(4)]
    try:
        stores[0].learn(URL, "price", HEADERS)
        check(stores[0], URL, "price", HEADERS, True)
        with ThreadPoolExecutor(max_workers=3) as pool:
            checks = [pool.submit(check, store, URL, "price", HEADERS, False) for store in stores[1:]]
            for future in checks:
                future.result()
        assert stores[1].lookup(URL, "price") is None
        assert stores[1].site_map(URL)["fields"]["price"]["public"][0]["failures"] == 3
    finally:
        for store in stores:
            store.close()


def test_tenant_namespaces_are_isolated(tmp_path):
    path = str(tmp_path / "layouts.db")
    first = LayoutStore(path, "tenant-a")
    second = LayoutStore(path, "tenant-b")
    first.learn(URL, "price", HEADERS)

    assert first.lookup(URL, "price") == HEADERS
    assert second.lookup(URL, "price") is None
    assert second.site_map(URL)["fields"] == {}
    first.close()
    second.close()


def test_sqlite_persists_across_close_and_reopen(tmp_path):
    path = str(tmp_path / "layouts.db")
    store = LayoutStore(path, "tenant-a")
    store.learn(URL, "price", HEADERS)
    check(store, URL, "price", HEADERS, True)
    store.close()

    reopened = LayoutStore(path, "tenant-a")
    assert reopened.lookup(URL, "price") == HEADERS
    serving = reopened.site_map(URL)["fields"]["price"]["serving"]
    assert serving["successes"] == 1
    assert serving["version"] == 1
    reopened.close()


def test_familiar_links_require_fresh_private_prefix_and_follow_replacements(tmp_path, clock):
    db = str(tmp_path / "paths.sqlite")
    a, b, c = ("a" * 128, "b" * 128, "c" * 128)
    first = LayoutStore(db, "first")
    second = LayoutStore(db, "second")
    try:
        assert first.remember_path("1" * 64, None, (a, b))
        assert first.remember_path("2" * 64, None, (a, c))
        assert first.remember_journey("3" * 64, None, (0, 1))
        assert first.familiar_links(()) == {a}
        assert first.familiar_links((a,)) == {b, c}
        assert not second.familiar_links((a,)) and not first.familiar_links((c,))
        assert first.remember_path("1" * 64, (a, b), (a, c))
        assert first.familiar_links((a,)) == {c}
        clock[0] += LAYOUT_TTL_SECONDS
        assert not first.familiar_links(()) and not first.familiar_links((a,))
    finally:
        first.close()
        second.close()


def test_ttl_expiry_marks_stale_and_stops_lookup(tmp_path, clock):
    store = LayoutStore(str(tmp_path / "layouts.db"), "tenant-a")
    store.learn(URL, "price", HEADERS)
    assert store.lookup(URL, "price") == HEADERS

    clock[0] += LAYOUT_TTL_SECONDS - 1
    assert store.lookup(URL, "price") == HEADERS
    clock[0] += 2
    assert store.lookup(URL, "price") is None
    entry = store.site_map(URL)["fields"]["price"]
    assert entry["serving"] is None
    assert entry["private"][0]["stale"] is True
    store.close()


def test_successful_check_refreshes_ttl_and_score(tmp_path, clock):
    store = LayoutStore(str(tmp_path / "layouts.db"), "tenant-a")
    store.learn(URL, "price", HEADERS)
    clock[0] += LAYOUT_TTL_SECONDS - 10
    check(store, URL, "price", HEADERS, True)
    clock[0] += LAYOUT_TTL_SECONDS - 1

    assert store.lookup(URL, "price") == HEADERS
    serving = store.site_map(URL)["fields"]["price"]["serving"]
    assert serving["successes"] == 1
    assert serving["score"] == pytest.approx(2 / 3)
    assert serving["verified_at"] is not None
    store.close()


def test_three_consecutive_failures_retire_and_success_resets_the_count(tmp_path):
    store = LayoutStore(str(tmp_path / "layouts.db"), "tenant-a")
    store.learn(URL, "price", HEADERS)

    for _ in range(2):
        check(store, URL, "price", HEADERS, False)
    assert store.lookup(URL, "price") == HEADERS
    check(store, URL, "price", HEADERS, True)
    for _ in range(3):
        check(store, URL, "price", HEADERS, False)

    assert store.lookup(URL, "price") is None
    latest = store.site_map(URL)["fields"]["price"]["private"][0]
    assert latest["status"] == "retired"
    assert latest["failures"] == 5
    assert latest["consecutive_failures"] == 3
    assert latest["score"] == pytest.approx((1 + 1) / (1 + 5 + 2))
    store.close()


def test_retired_schema_returns_only_through_explicit_relearn(tmp_path):
    store = LayoutStore(str(tmp_path / "layouts.db"), "tenant-a")
    store.learn(URL, "price", HEADERS)
    old = store.lookup(URL, "price")
    for _ in range(3):
        check(store, URL, "price", HEADERS, False)
    assert store.lookup(URL, "price") is None

    store.record_check(URL, "price", old, True)
    assert store.lookup(URL, "price") is None
    store.learn(URL, "price", HEADERS)
    assert store.lookup(URL, "price") == HEADERS
    versions = store.site_map(URL)["fields"]["price"]["private"]
    assert [row["version"] for row in versions] == [2, 1]
    assert [row["status"] for row in versions] == ["active", "retired"]
    store.close()


def test_schema_change_is_versioned_and_history_is_preserved(tmp_path):
    store = LayoutStore(str(tmp_path / "layouts.db"), "tenant-a")
    store.learn(URL, "price", HEADERS)
    old = store.lookup(URL, "price")
    store.record_check(URL, "price", old, True)
    store.learn(URL, "price", NEW_HEADERS)

    assert store.lookup(URL, "price") == NEW_HEADERS
    versions = store.site_map(URL)["fields"]["price"]["private"]
    assert [row["version"] for row in versions] == [2, 1]
    assert [row["status"] for row in versions] == ["active", "superseded"]
    assert versions[0]["headers"] == list(NEW_HEADERS)
    assert versions[1]["headers"] == list(HEADERS)
    assert versions[1]["successes"] == 1

    # Checking a non-current schema is a no-op; an explicit fresh learn is what rolls back.
    store.record_check(URL, "price", old, True)
    assert store.lookup(URL, "price") == NEW_HEADERS
    store.learn(URL, "price", HEADERS)
    assert store.lookup(URL, "price") == HEADERS
    versions = store.site_map(URL)["fields"]["price"]["private"]
    assert [row["version"] for row in versions] == [3, 2, 1]
    assert versions[0]["headers"] == list(HEADERS)
    store.close()


def test_learning_alone_never_shares_even_when_allowlisted(tmp_path):
    path = str(tmp_path / "layouts.db")
    allowlist = {(URL, "price", HEADERS)}
    first = LayoutStore(path, "tenant-a", public_layouts=allowlist)
    second = LayoutStore(path, "tenant-b", public_layouts=allowlist)
    first.learn(URL, "price", HEADERS)

    assert second.lookup(URL, "price") is None
    assert second.site_map(URL)["fields"] == {}
    first.close()
    second.close()


def test_check_without_a_matching_active_layout_is_a_no_op(tmp_path):
    store = LayoutStore(str(tmp_path / "layouts.db"), "tenant-a")
    store.record_check(URL, "price", HEADERS, True)
    store.record_check(URL, "price", HEADERS, False)
    assert store.lookup(URL, "price") is None
    assert store.site_map(URL)["fields"] == {}
    store.close()


def test_positive_independent_check_publishes_exact_allowlisted_schema_anonymously(tmp_path):
    path = str(tmp_path / "layouts.db")
    allowlist = {(URL, "price", HEADERS)}
    first = LayoutStore(path, "tenant-a", public_layouts=allowlist)
    first.learn(URL, "price", HEADERS)
    check(first, URL, "price", HEADERS, True)

    second = LayoutStore(path, "tenant-b", public_layouts=allowlist)
    assert second.lookup(URL, "price") == HEADERS
    public = second.site_map(URL)["fields"]["price"]["public"][0]
    assert public["scope"] == "public"
    assert public["status"] == "active"
    assert public["successes"] == 1
    assert public["provenance"]["origin"] == "anonymous_independent_check"
    assert "owner" not in public and "tenant" not in json.dumps(public).casefold()

    check(second, URL, "price", HEADERS, True)
    assert second.site_map(URL)["fields"]["price"]["public"][0]["successes"] == 2
    raw = sqlite3.connect(path)
    rows = raw.execute(
        "SELECT scope, owner, headers_json FROM compass_layout_versions WHERE scope = 'public'"
    ).fetchall()
    raw.close()
    assert rows == [("public", "", json.dumps(list(HEADERS), separators=(",", ":")))]
    first.close()
    second.close()


def test_fresh_private_layout_is_preferred_over_public_fallback(tmp_path):
    path = str(tmp_path / "layouts.db")
    allowlist = {(URL, "price", HEADERS), (URL, "price", NEW_HEADERS)}
    writer = LayoutStore(path, "tenant-a", public_layouts=allowlist)
    writer.learn(URL, "price", HEADERS)
    check(writer, URL, "price", HEADERS, True)

    reader = LayoutStore(path, "tenant-b", public_layouts=allowlist)
    reader.learn(URL, "price", NEW_HEADERS)
    assert reader.lookup(URL, "price") == NEW_HEADERS
    serving = reader.site_map(URL)["fields"]["price"]["serving"]
    assert serving["scope"] == "private"
    writer.close()
    reader.close()


def test_public_rows_require_a_current_exact_allowlist_on_read(tmp_path):
    path = str(tmp_path / "layouts.db")
    allowlist = {(URL, "price", HEADERS)}
    writer = LayoutStore(path, "tenant-a", public_layouts=allowlist)
    writer.learn(URL, "price", HEADERS)
    check(writer, URL, "price", HEADERS, True)

    unapproved_reader = LayoutStore(path, "tenant-b")
    assert unapproved_reader.lookup(URL, "price") is None
    assert unapproved_reader.site_map(URL)["fields"] == {}
    approved_reader = LayoutStore(path, "tenant-b", public_layouts=allowlist)
    assert approved_reader.lookup(URL, "price") == HEADERS

    writer.close()
    unapproved_reader.close()
    approved_reader.close()


def test_unapproved_exact_url_or_schema_defaults_to_tenant_only(tmp_path):
    path = str(tmp_path / "layouts.db")
    allowlist = {(URL, "price", HEADERS)}
    first = LayoutStore(path, "tenant-a", public_layouts=allowlist)
    first.learn(URL, "price", NEW_HEADERS)
    check(first, URL, "price", NEW_HEADERS, True)
    first.learn(URL + "?page=2", "price", HEADERS)
    check(first, URL + "?page=2", "price", HEADERS, True)
    first.learn(URL, "name", HEADERS)
    check(first, URL, "name", HEADERS, True)

    second = LayoutStore(path, "tenant-b", public_layouts=allowlist)
    assert second.lookup(URL, "price") is None
    assert second.lookup(URL + "?page=2", "price") is None
    assert second.lookup(URL, "name") is None
    first.close()
    second.close()


@pytest.mark.parametrize(
    "allowlist",
    [
        {(URL, "price", HEADERS)},
        [{"url": URL, "field": "price", "headers": HEADERS}],
        {URL: {"price": HEADERS}},
        {URL: HEADERS},
        {(URL, "price"): HEADERS},
        {URL: [{"field": "price", "headers": HEADERS}]},
    ],
)
def test_documented_allowlist_forms(tmp_path, allowlist):
    path = str(tmp_path / "layouts.db")
    first = LayoutStore(path, "tenant-a", public_layouts=allowlist)
    first.learn(URL, "price", HEADERS)
    check(first, URL, "price", HEADERS, True)
    second = LayoutStore(path, "tenant-b", public_layouts=allowlist)
    assert second.lookup(URL, "price") == HEADERS
    first.close()
    second.close()


@pytest.mark.parametrize(
    "shared_url",
    [
        "https://example.com/table?token=abc123",
        "https://example.com/table?session_id=abc123",
        "https://example.com/table?user_id=abc123",
        "http://intranet/table",
        "https://user:pw@example.com/table",
        "https://example.com/users/alice@example.com",
        "http://127.0.0.1/table",
        "file:///tmp/table",
    ],
)
def test_unsafe_or_personal_urls_are_never_publicly_shared(tmp_path, shared_url):
    path = str(tmp_path / "layouts.db")
    allowlist = {(shared_url, "price", HEADERS)}
    first = LayoutStore(path, "tenant-a", public_layouts=allowlist)
    first.learn(shared_url, "price", HEADERS)
    check(first, shared_url, "price", HEADERS, True)
    second = LayoutStore(path, "tenant-b", public_layouts=allowlist)

    assert first.lookup(shared_url, "price") == HEADERS  # private memory still works
    assert second.lookup(shared_url, "price") is None
    assert shared_url.encode() not in (tmp_path / "layouts.db").read_bytes()
    first.close()
    second.close()


def test_public_schema_changes_are_versioned_for_other_tenants(tmp_path):
    path = str(tmp_path / "layouts.db")
    allowlist = {(URL, "price", HEADERS), (URL, "price", NEW_HEADERS)}
    writer = LayoutStore(path, "tenant-a", public_layouts=allowlist)
    writer.learn(URL, "price", HEADERS)
    check(writer, URL, "price", HEADERS, True)
    writer.learn(URL, "price", NEW_HEADERS)
    check(writer, URL, "price", NEW_HEADERS, True)

    reader = LayoutStore(path, "tenant-b", public_layouts=allowlist)
    assert reader.lookup(URL, "price") == NEW_HEADERS
    versions = reader.site_map(URL)["fields"]["price"]["public"]
    assert [row["version"] for row in versions] == [2, 1]
    assert [row["status"] for row in versions] == ["active", "superseded"]
    writer.close()
    reader.close()


@pytest.mark.parametrize("action", ["retire", "supersede"])
def test_old_private_checks_cannot_reverse_a_public_change(tmp_path, clock, action):
    path = str(tmp_path / "layouts.db")
    approved = {(URL, "price", HEADERS), (URL, "price", NEW_HEADERS)}
    original, other, reader = [LayoutStore(path, owner, public_layouts=approved)
                               for owner in ("original", "other", "reader")]
    try:
        original.learn(URL, "price", HEADERS)
        check(original, URL, "price", HEADERS, True)
        # Refresh the private copy while v1 is still active. Timestamps are
        # intentionally identical across the subsequent state transitions.
        original.learn(URL, "price", HEADERS)
        if action == "retire":
            for _ in range(3):
                check(other, URL, "price", HEADERS, False)
            expected = None
        else:
            other.learn(URL, "price", NEW_HEADERS)
            check(other, URL, "price", NEW_HEADERS, True)
            expected = NEW_HEADERS
        assert reader.lookup(URL, "price") == expected
        for _ in range(2):
            check(original, URL, "price", HEADERS, True)
            assert reader.lookup(URL, "price") == expected
        original.learn(URL, "price", HEADERS)
        assert reader.lookup(URL, "price") == expected
        check(original, URL, "price", HEADERS, True)
        assert reader.lookup(URL, "price") == HEADERS
    finally:
        for store in (original, other, reader):
            store.close()


def test_only_original_lookup_for_same_tenant_and_key_can_publish(tmp_path):
    path = str(tmp_path / "layouts.db")
    first, second = [LayoutStore(path, owner, public_layouts={URL: HEADERS}) for owner in ("first", "second")]
    try:
        first.learn(URL, "price", HEADERS)
        first.learn(URL, "name", HEADERS)
        second.learn(URL, "price", HEADERS)
        selected = first.lookup(URL, "price")
        assert json.loads(json.dumps(selected)) == list(HEADERS)
        second.record_check(URL, "price", selected, True)
        first.record_check(URL, "name", selected, True)
        first.record_check(URL, "price", tuple(selected), True)
        for store in (first, second):
            for field in store.site_map(URL)["fields"].values():
                assert not field["public"]
                assert field["serving"]["successes"] == 0
        first.record_check(URL, "price", selected, True)
        assert second.site_map(URL)["fields"]["price"]["public"][0]["successes"] == 1
    finally:
        first.close()
        second.close()


@pytest.mark.parametrize("transition", ["retire", "refresh", "public_only"])
@pytest.mark.parametrize("ok", [True, False])
def test_late_check_cannot_attach_to_relearned_headers(tmp_path, clock, monkeypatch, transition, ok):
    path = str(tmp_path / "layouts.db")
    original, writer, reader = [LayoutStore(path, owner, public_layouts={URL: HEADERS})
                                for owner in ("tenant", "tenant", "reader")]
    paused, release = Event(), Event()
    lock = original._backend.lock_layout

    def pause_before_lock(url, field):
        paused.set()
        assert release.wait(5)
        lock(url, field)

    try:
        writer.learn(URL, "price", HEADERS)
        if transition != "refresh":
            writer.record_check(URL, "price", writer.lookup(URL, "price"), True)
        old = original.lookup(URL, "price")
        assert old == HEADERS
        monkeypatch.setattr(original._backend, "lock_layout", pause_before_lock)
        with ThreadPoolExecutor(max_workers=1) as pool:
            job = pool.submit(original.record_check, URL, "price", old, ok)
            try:
                assert paused.wait(2)
                if transition != "refresh":
                    checker = reader if transition == "public_only" else writer
                    for _ in range(3):
                        checker.record_check(URL, "price", checker.lookup(URL, "price"), False)
                # The clock stays fixed, even for an in-place refresh with identical headers.
                writer.learn(URL, "price", HEADERS)
                before = writer.site_map(URL)
                assert reader.lookup(URL, "price") is None
            finally:
                release.set()
            job.result(timeout=2)
        assert writer.site_map(URL) == before
        assert reader.lookup(URL, "price") is None
        writer.record_check(URL, "price", writer.lookup(URL, "price"), True)
        assert reader.lookup(URL, "price") == HEADERS
    finally:
        for store in (original, writer, reader):
            store.close()


def test_failed_sqlite_commit_cannot_publish_during_later_lookup(tmp_path):
    path = str(tmp_path / "layouts.db")
    writer = LayoutStore(path, "first", public_layouts={URL: HEADERS})
    other = LayoutStore(path, "second", public_layouts={URL: HEADERS})
    reader = sqlite3.connect(path)
    try:
        writer.learn(URL, "price", HEADERS)
        writer._backend.conn.execute("PRAGMA busy_timeout = 10")
        reader.execute("BEGIN")
        reader.execute("SELECT COUNT(*) FROM compass_layout_versions").fetchone()
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            check(writer, URL, "price", HEADERS, True)
        reader.rollback()
        assert writer.lookup(URL, "price") == HEADERS
        assert other.lookup(URL, "price") is None
        assert writer.site_map(URL)["fields"]["price"]["serving"]["successes"] == 0
        check(writer, URL, "price", HEADERS, True)
        assert other.lookup(URL, "price") == HEADERS
    finally:
        reader.close()
        writer.close()
        other.close()


def test_case_sensitive_units_coexist_in_one_layout(tmp_path):
    headers = ("id", "MW", "mW")
    store = LayoutStore(str(tmp_path / "units.db"), "tenant")
    try:
        for field in headers[1:]:
            store.learn(URL, field, headers)
        for _ in range(3):
            check(store, URL, "MW", headers, False)
        assert store.lookup(URL, "MW") is None
        assert store.lookup(URL, "mW") == headers
        with pytest.raises(ValueError, match="ambiguous"):
            store.learn(URL, "MW", ("id", "MW", "MW"))
    finally:
        store.close()


def test_public_failures_are_independent_of_private_rows_and_retire_shared_hint(tmp_path):
    path = str(tmp_path / "layouts.db")
    allowlist = {(URL, "price", HEADERS)}
    first = LayoutStore(path, "tenant-a", public_layouts=allowlist)
    first.learn(URL, "price", HEADERS)
    check(first, URL, "price", HEADERS, True)
    checker = LayoutStore(path, "tenant-b", public_layouts=allowlist)

    for _ in range(3):
        check(checker, URL, "price", HEADERS, False)
    third = LayoutStore(path, "tenant-c", public_layouts=allowlist)
    assert third.lookup(URL, "price") is None
    public = third.site_map(URL)["fields"]["price"]["public"][0]
    assert public["status"] == "retired"
    assert public["consecutive_failures"] == 3
    first.close()
    checker.close()
    third.close()


def test_site_map_is_metadata_only_and_reports_provenance(tmp_path):
    store = LayoutStore(str(tmp_path / "layouts.db"), "tenant-a")
    store.learn(URL, "price", HEADERS)
    check(store, URL, "price", HEADERS, True)
    result = store.site_map(URL)

    assert result["url"] == URL
    assert result["ttl_seconds"] == LAYOUT_TTL_SECONDS
    assert list(result["fields"]) == ["price"]
    serving = result["fields"]["price"]["serving"]
    assert serving["headers"] == list(HEADERS)
    assert serving["key_header"] == "id"
    assert serving["version"] == 1
    assert serving["status"] == "active"
    assert serving["created_at"] <= serving["updated_at"]
    assert serving["verified_at"] is not None
    assert serving["provenance"]["format"] == "compass.layout/v1"
    assert serving["provenance"]["verification"] == "independent_check"
    metadata_keys = set(serving) | set(serving["provenance"])
    assert {"page", "html", "row", "answer", "owner", "tenant"}.isdisjoint(metadata_keys)
    encoded = json.dumps(result).casefold()
    assert "tenant-a" not in encoded
    store.close()


def test_input_validation_rejects_tokens_raw_data_and_bad_types(tmp_path):
    path = str(tmp_path / "layouts.db")
    jwt_like = ".".join(("a" * 12, "b" * 12, "c" * 12))
    for owner in ("", "sk-test-secret", jwt_like, "tenant with spaces"):
        with pytest.raises(ValueError):
            LayoutStore(path, owner)

    store = LayoutStore(path, "tenant-a")
    with pytest.raises(ValueError):
        store.learn("https://example.com/has space", "price", HEADERS)
    with pytest.raises(ValueError):
        store.learn("not-an-absolute-url", "price", HEADERS)
    with pytest.raises(ValueError):
        store.learn(URL, "price", ("id", "https://example.com/raw-value"))
    with pytest.raises(ValueError):
        store.learn(URL, "price", ("id", "<th>raw page html</th>"))
    with pytest.raises(ValueError):
        store.learn(URL, "price", ("id", "x" * 121))
    with pytest.raises(TypeError):
        store.record_check(URL, "price", HEADERS, 1)
    store.close()
    store.close()
    with pytest.raises(ValueError):
        store.lookup(URL, "price")


def test_malformed_allowlist_is_a_configuration_error(tmp_path):
    with pytest.raises(ValueError):
        LayoutStore(str(tmp_path / "layouts.db"), "tenant-a", public_layouts={URL})
    with pytest.raises(ValueError):
        LayoutStore(str(tmp_path / "layouts.db"), "tenant-a", public_layouts=[{"url": URL, "headers": HEADERS}])


def test_postgres_url_uses_psycopg_and_parameterized_queries(tmp_path, monkeypatch):
    calls = []

    class Cursor:
        def fetchone(self):
            return None

        def fetchall(self):
            return []

    class Connection:
        def __init__(self):
            self.closed = False
            self.commits = 0

        def execute(self, sql, params=()):
            calls.append((sql, params))
            return Cursor()

        def commit(self):
            self.commits += 1

        def rollback(self):
            pass

        def close(self):
            self.closed = True

    connection = Connection()
    connect_args = []
    fake_psycopg = types.ModuleType("psycopg")
    fake_rows = types.ModuleType("psycopg.rows")
    fake_rows.dict_row = object()

    def connect(database, **kwargs):
        connect_args.append((database, kwargs))
        return connection

    fake_psycopg.connect = connect
    fake_psycopg.rows = fake_rows
    monkeypatch.setitem(sys.modules, "psycopg", fake_psycopg)
    monkeypatch.setitem(sys.modules, "psycopg.rows", fake_rows)

    store = LayoutStore("postgresql://layouts.example.invalid/db", "tenant-a")
    assert store.lookup(URL, "price") is None
    store.learn(URL, "price", HEADERS)
    store.close()

    assert connect_args[0][0] == "postgresql://layouts.example.invalid/db"
    assert connection.closed is True
    select_calls = [(sql, params) for sql, params in calls if sql.lstrip().upper().startswith("SELECT")]
    assert select_calls
    assert all("?" not in sql for sql, _params in select_calls)
    assert all("%s" in sql for sql, params in select_calls if params)
    assert all("tenant-a" not in sql for sql, _params in select_calls)
    assert any("tenant-a" in params for _sql, params in select_calls)
    assert any("pg_advisory_xact_lock" in sql for sql, _ in select_calls)
