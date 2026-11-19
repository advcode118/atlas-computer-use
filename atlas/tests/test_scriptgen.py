"""Offline checks for the model-written script path: static guard, grounding checks, verified-script cache."""
import pytest

from atlas import store
from atlas.scriptgen import GuardError, grounding, guard


@pytest.mark.parametrize("code", [
    "import os\ndef run(page):\n    return 1",
    "def run(page):\n    return open('x').read()",
    "def run(page):\n    return page.__class__",
    "def run(page):\n    p = page.context.new_page()\n    return 1",
    "def helper(page):\n    return 1",
    "def run(page:\n",
])
def test_guard_rejects(code):
    with pytest.raises(GuardError):
        guard(code)


def test_guard_accepts_plain_playwright():
    guard("import re\ndef run(page):\n    goto(page, 'https://x.org/')\n"
          "    page.get_by_role('link', name='Docs', exact=True).click()\n    return page_title(page)")


def _res(**k):
    base = {"answer": "1.8m", "error": None, "final_url": "https://www.eso.org/public/vlt/", "final_text": "four movable 1.8m diameter ATs"}
    return {**base, **k}


def test_grounding_passes_verbatim_answer_on_site():
    assert grounding(_res(), "www.eso.org") is None


@pytest.mark.parametrize("res,needle", [
    (_res(answer="1.8 metres"), "not verbatim"),
    (_res(answer=""), "empty"),
    (_res(error="RuntimeError: x"), "script error"),
    (_res(final_url="https://evil.example.com/"), "off-site"),
])
def test_grounding_rejects(res, needle):
    assert needle in grounding(res, "www.eso.org")


def test_grounding_allows_subdomain_of_same_site():
    assert grounding(_res(final_url="https://spec.commonmark.org/0.30/", answer="x", final_text="x"), "commonmark.org") is None


def test_verified_script_cache_is_tied_to_active_version(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB", tmp_path / "t.db")
    c = store.conn()
    c.execute("INSERT INTO active VALUES ('s.org', 3, 'now', 'test')")
    c.commit()
    store.save_verified_script("s.org", "Open  the Docs", "/x.py")
    assert store.verified_script("s.org", "open the docs") == "/x.py"
    c.execute("UPDATE active SET version=4 WHERE site='s.org'")  # re-map / heal -> old scripts are not reused
    c.commit()
    assert store.verified_script("s.org", "open the docs") is None
