"""Login states: keys, safe crawl rules, cookie hand-off, private export, signed-out detection (offline)."""
import json
import os
import re

import pytest

from atlas import auth, store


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

    for valid_site in ("example.com", "localhost:8080", "127.0.0.1:8000"):
        assert auth.storage_state(valid_site, "anon") is None
    for invalid_site in ("", "example.com/path", "../example.com", "http://example.com", "example com",
                         "example.com:abc", "example.com:99999", "bad_host", "example.com" + chr(92) + "x"):
        with pytest.raises(ValueError):
            auth.storage_state(invalid_site, "anon")
