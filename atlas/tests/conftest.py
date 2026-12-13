import sys
from pathlib import Path

import pytest

ATLAS_ROOT = Path(__file__).resolve().parents[1]
if str(ATLAS_ROOT) not in sys.path:
    sys.path.insert(0, str(ATLAS_ROOT))


@pytest.fixture
def rejected_table_candidate(monkeypatch):
    """Exercise the rejected implementation, not a vacuous always-abstain release path."""
    monkeypatch.setattr("atlas.compass.table_evidence.RENDERED_PROOF_APPROVED", True)


@pytest.fixture(autouse=True)
def _no_site_probe(monkeypatch):
    """Offline tests: the site check (siteprobe) never touches the network; a test that needs a verdict patches it."""
    from atlas import siteprobe
    siteprobe._CACHE.clear()
    monkeypatch.setattr(siteprobe, "probe", lambda url, timeout=10.0, fetch=None:
                        {"url": url, "status": 200, "title": "", "verdict": "ok", "error": ""})


@pytest.fixture(autouse=True)
def _isolated_atlas_store(tmp_path, monkeypatch):
    """Offline tests never share script, map, or plan caches through the developer's default store."""
    from atlas import store
    monkeypatch.setattr(store, "DB", tmp_path / "atlas.db")
    monkeypatch.setattr(store, "DB_URL", None)
    # Map exports too: a test that saves a map must never write into the repo's tracked atlas/maps/.
    monkeypatch.setattr(store, "EXPORT", tmp_path / "maps")
    monkeypatch.setattr(store, "EXPORT_PRIVATE", tmp_path / "maps_private")
