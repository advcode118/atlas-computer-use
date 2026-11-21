import pytest


@pytest.fixture(autouse=True)
def _no_site_probe(monkeypatch):
    """Offline tests: the site check (siteprobe) never touches the network; a test that needs a verdict patches it."""
    from atlas import siteprobe
    siteprobe._CACHE.clear()
    monkeypatch.setattr(siteprobe, "probe", lambda url, timeout=10.0, fetch=None:
                        {"url": url, "status": 200, "title": "", "verdict": "ok", "error": ""})
