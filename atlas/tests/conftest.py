import sys
from pathlib import Path

import pytest

ATLAS_ROOT = Path(__file__).resolve().parents[1]
if str(ATLAS_ROOT) not in sys.path:
    sys.path.insert(0, str(ATLAS_ROOT))


@pytest.fixture(autouse=True)
def _no_site_probe(monkeypatch):
    """Offline tests: the site check (siteprobe) never touches the network; a test that needs a verdict patches it."""
    from atlas import siteprobe
    siteprobe._CACHE.clear()
    monkeypatch.setattr(siteprobe, "probe", lambda url, timeout=10.0, fetch=None:
                        {"url": url, "status": 200, "title": "", "verdict": "ok", "error": ""})
