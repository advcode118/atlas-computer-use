"""Login states: keys, safe crawl rules, cookie hand-off, private export, signed-out detection (offline)."""
import json
import os
import re
import sys
import types

import pytest

from atlas import auth, store


def _stub_spider_sessions(monkeypatch, jars):
    calls = []

    class FakeEncryptedSessionStore:
        def __init__(self, db, key):
            self.db = db
            self.key = key

        def get(self, user, domain, provider):
            calls.append((user, domain, provider))
            return jars.get(domain)

        def close(self):
            pass

    spider = types.ModuleType("spider")
    spider.__path__ = []
    spider_store = types.ModuleType("spider.store")
    spider_store.__path__ = []
    sessions = types.ModuleType("spider.store.sessions")
    sessions.EncryptedSessionStore = FakeEncryptedSessionStore
    spider.store = spider_store
    spider_store.sessions = sessions
    monkeypatch.setitem(sys.modules, "spider", spider)
    monkeypatch.setitem(sys.modules, "spider.store", spider_store)
    monkeypatch.setitem(sys.modules, "spider.store.sessions", sessions)
    return calls


def test_keys_round_trip():
    assert auth.keyed("hex.pm", "anon") == "hex.pm" and auth.keyed("hex.pm", None) == "hex.pm"
    assert auth.keyed("hex.pm", "member") == "hex.pm#member"
    assert auth.split("hex.pm#alex@github") == ("hex.pm", "alex@github") and auth.split("hex.pm") == ("hex.pm", "anon")


@pytest.mark.parametrize("url,denied", [
    ("https://x.org/logout", True), ("https://x.org/users/sign_out", True), ("https://x.org/account/delete", True),
    ("https://x.org/settings?action=delete", True), ("https://x.org/login", True), ("https://x.org/account", False),
    ("https://x.org/orders/12", False), ("https://x.org/settings/password", False),
])
def test_signed_in_crawl_never_follows_logout_or_destructive_links(url, denied):
    assert bool(re.search(auth.state_config({"deny": "x"})["deny"], url)) is denied


def test_signed_in_hands_cookies_via_temp_file_and_cleans_up(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_DIR", tmp_path)
    (tmp_path / "x.org").mkdir()
    (tmp_path / "x.org" / "member.json").write_text(json.dumps({"cookies": [{"name": "s", "value": "1"}], "origins": []}))
    monkeypatch.delenv("ATLAS_STORAGE_STATE", raising=False)
    with auth.signed_in("x.org#member") as p:
        assert auth.ctx_kwargs() == {"storage_state": p} and json.load(open(p))["cookies"][0]["name"] == "s"
    assert not os.path.exists(p) and auth.ctx_kwargs() == {}
    with auth.signed_in("x.org") as p:  # anon: no cookies at all
        assert p is None and auth.ctx_kwargs() == {}


def test_missing_sign_in_is_an_error_not_a_silent_anon_run(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_DIR", tmp_path)
    with pytest.raises(LookupError):
        auth.storage_state("x.org", "member")


def test_signed_in_maps_export_privately(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB", tmp_path / "t.db")
    monkeypatch.setattr(store, "EXPORT", tmp_path / "maps")
    monkeypatch.setattr(store, "EXPORT_PRIVATE", tmp_path / "private")
    m = {"site": "x.org#member", "templates": [], "connectors": []}
    store.save("x.org#member", m, None, [], 0.0)
    store.save("x.org", {**m, "site": "x.org"}, None, [], 0.0)
    assert (tmp_path / "private" / "x.org#member" / "v1.json").exists()
    assert not (tmp_path / "maps" / "x.org#member").exists() and (tmp_path / "maps" / "x.org" / "v1.json").exists()


def test_logged_out_detection():
    pw = pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as p:
        b = p.chromium.launch(headless=True)
        page = b.new_page()
        page.set_content("<form><input name=u><input type=password name=p></form>")
        assert auth.logged_out(page)
        page.set_content("<a href='/logout'>Logout</a><h1>Secure Area</h1>")
        assert not auth.logged_out(page)
        page.set_content("<h1>Change password</h1><input type=password>")  # a settings page, not a sign-out
        assert not auth.logged_out(page, requested="about:blank")
        b.close()


def test_state_name_rejects_traversal_keeps_user_at_provider(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_DIR", tmp_path)
    site_dir = tmp_path / "example.com"
    site_dir.mkdir()
    for state in ("alice@provider", "member_1", "user.name@example.com"):
        (site_dir / f"{state}.json").write_text(json.dumps({"cookies": [], "origins": []}), encoding="utf-8")
        assert auth.storage_state("example.com", state) == {"cookies": [], "origins": []}

    for state in ("", ".", "..", "../x", "a/b", "a" + chr(92) + "b", "bad" + chr(0) + "state", "a@b@c"):
        with pytest.raises(ValueError):
            auth.storage_state("example.com", state)

    for valid_site in ("example.com", "localhost:8080", "127.0.0.1:8000", "[::1]", "[::1]:8000", "c:8080"):
        assert auth.storage_state(valid_site, "anon") is None
    for invalid_site in ("", "example.com/path", "../example.com", "http://example.com", "example com",
                         "example.com:abc", "example.com:0", "example.com:65536", "example.com:99999",
                         "bad_host", "example.com" + chr(92) + "x", "::1", "[::1", "[::1]x", "[::1]:"):
        with pytest.raises(ValueError):
            auth.storage_state(invalid_site, "anon")


def test_empty_state_after_separator_is_rejected():
    with pytest.raises(ValueError):
        auth.split("example.com#")
    with pytest.raises(ValueError):
        auth.keyed("example.com", "")
    with pytest.raises(ValueError):
        with auth.state_file("example.com#"):
            pass


def test_auth_paths_encode_colons_and_reject_windows_device_names(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_DIR", tmp_path)
    site_dir = tmp_path / "c%3A8080"
    site_dir.mkdir()
    (site_dir / "member.json").write_text(json.dumps({"cookies": [], "origins": []}), encoding="utf-8")
    assert auth.storage_state("c:8080", "member") == {"cookies": [], "origins": []}
    assert ":" not in site_dir.name
    assert site_dir.resolve().is_relative_to(tmp_path.resolve())

    for reserved in ("CON", "con", "NUL", "PRN", "AUX", "COM1", "com9", "LPT1", "lpt9"):
        with pytest.raises(ValueError):
            auth.storage_state(reserved, "anon")
        with pytest.raises(ValueError):
            auth.storage_state("example.com", reserved)


def test_export_dir_validates_key_and_stays_inside_root(tmp_path):
    root = tmp_path / "exports"
    exported = auth.export_dir(root, "c:8080#member")
    assert exported.name == "c%3A8080#member"
    assert exported.resolve().is_relative_to(root.resolve())
    assert exported.resolve() != root.resolve()
    assert auth.export_dir(root, "example.com").name == "example.com"
    with pytest.raises(ValueError):
        auth.export_dir(root, "example.com#")
    with pytest.raises(ValueError):
        auth.export_dir(root, "../example.com")


def test_store_rejects_empty_state_before_export_or_insert(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB", tmp_path / "t.db")
    monkeypatch.setattr(store, "EXPORT", tmp_path / "maps")
    monkeypatch.setattr(store, "EXPORT_PRIVATE", tmp_path / "private")
    with pytest.raises(ValueError):
        store.save("example.com#", {"site": "example.com#", "templates": [], "connectors": []}, None, [], 0.0)
    assert not (tmp_path / "private").exists() and not (tmp_path / "maps").exists()


def test_spider_cookie_lookup_never_uses_port_in_hostname(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_DIR", tmp_path)
    monkeypatch.setenv("SPIDER_SESSION_DB", str(tmp_path / "sessions.db"))
    monkeypatch.setenv("SPIDER_SESSION_KEY", "test-key")
    calls = _stub_spider_sessions(monkeypatch, {"example.com": {"session": "1"}})

    got = auth.storage_state("www.example.com:8443", "alice@provider")
    assert got["cookies"][0]["domain"] == ".example.com"
    assert calls == [("alice", "example.com", "provider")]
    assert all(":" not in domain for _user, domain, _provider in calls)


def test_export_write_replaces_destination_link_instead_of_following(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB", tmp_path / "t.db")
    monkeypatch.setattr(store, "EXPORT", tmp_path / "maps")
    monkeypatch.setattr(store, "EXPORT_PRIVATE", tmp_path / "private")
    out = auth.export_dir(store.EXPORT, "example.com")
    out.mkdir(parents=True)
    outside = tmp_path / "outside.json"
    outside.write_text("sentinel", encoding="utf-8")
    destination = out / "v1.json"
    try:
        destination.symlink_to(outside)
    except OSError:
        os.link(outside, destination)  # Windows without symlink privilege: a hardlink still proves no in-place write
    store.save("example.com", {"site": "example.com", "templates": [], "connectors": []}, None, [], 0.0)
    assert outside.read_text(encoding="utf-8") == "sentinel"
    assert not os.path.samefile(destination, outside)
    assert json.loads(destination.read_text(encoding="utf-8"))["version"] == 1
    if os.name != "nt":
        assert destination.stat().st_mode & 0o777 == 0o600
    assert [p.name for p in out.iterdir()] == ["v1.json"]


def test_spider_ipv6_cookie_domain_is_bracketed_and_lookup_stays_portless(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_DIR", tmp_path)
    monkeypatch.setenv("SPIDER_SESSION_DB", str(tmp_path / "sessions.db"))
    monkeypatch.setenv("SPIDER_SESSION_KEY", "test-key")
    calls = _stub_spider_sessions(monkeypatch, {"::1": {"session": "1"}})

    got = auth.storage_state("[::1]:8443", "alice@provider")
    assert calls == [("alice", "::1", "provider")]
    assert got["cookies"][0]["domain"] == "[::1]"

    pw = pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context()
        context.add_cookies(got["cookies"])
        assert context.cookies()[0]["domain"] == "[::1]"
        browser.close()
