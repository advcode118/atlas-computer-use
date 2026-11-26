import pytest


@pytest.fixture(autouse=True)
def _isolated_map_exports(monkeypatch, tmp_path):
    """No test may write an exported map into the real repository tree."""
    from atlas import store
    monkeypatch.setattr(store, "EXPORT", tmp_path / "maps")
    monkeypatch.setattr(store, "EXPORT_PRIVATE", tmp_path / "maps_private")


@pytest.fixture(autouse=True)
def _no_site_probe(monkeypatch):
    """Offline tests: the site check (siteprobe) never touches the network; a test that needs a verdict patches it."""
    from atlas import siteprobe
    siteprobe._CACHE.clear()
    monkeypatch.setattr(siteprobe, "probe", lambda url, timeout=10.0, fetch=None:
                        {"url": url, "status": 200, "title": "", "verdict": "ok", "error": ""})
