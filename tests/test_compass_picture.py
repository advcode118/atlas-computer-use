"""A picture of the page that shows the answer."""
from __future__ import annotations

import struct
from types import SimpleNamespace

import pytest

from atlas.compass.pageweb import Web, _guard_for
from benchmarks.actions_v1 import fixture
from compass import cli
from tests.test_compass_actions import Actor, _eng

pytestmark = pytest.mark.filterwarnings("ignore")


@pytest.fixture
def shop(monkeypatch):
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/tall", ("Tall", "<h1>Report</h1><p>Total: 42</p><div style='height:3000px;background:#cde'></div><p>End</p>"))
    fx = fixture.ShopFixture()
    yield fx
    fx.close()


def _act(eng, shop, **kw):
    return eng.act(f"On {shop.url}/tall tell me the total", f"{shop.url}/tall", fallback=False, **kw)


def test_the_whole_page_is_saved_on_a_first_visit_and_on_a_repeat(tmp_path, shop):
    eng = _eng(tmp_path, Actor([{"done": True, "answer": "42", "evidence": "Total: 42"}]))
    first, again = (_act(eng, shop, picture=tmp_path / "out" / "report.png") for _ in range(2))
    pdf = _act(eng, shop, picture=str(tmp_path / "report.pdf"))
    eng.close()
    assert again.model_calls == 0 and first.metadata["picture"].endswith("report.png") and again.metadata["picture"].endswith("report (2).png")
    data = (tmp_path / "out" / "report.png").read_bytes()
    width, height = struct.unpack(">II", data[16:24])
    assert data[:4] == b"\x89PNG" and width == 1280 and height > 3000
    assert (tmp_path / "report.pdf").read_bytes()[:4] == b"%PDF" and pdf.answer == "42"


def test_a_picture_that_cannot_be_saved_does_not_cost_the_answer(tmp_path, shop):
    (tmp_path / "file").write_text("x")
    eng = _eng(tmp_path, Actor([{"done": True, "answer": "42", "evidence": "Total: 42"}]))
    r = _act(eng, shop, picture=tmp_path / "file" / "a.png")
    assert r.answer == "42" and r.metadata["picture_error"] and "picture" not in r.metadata
    with pytest.raises(ValueError, match=r"\.png, \.jpg or \.pdf"):
        _act(eng, shop, picture="page.gif")
    eng.close()


def test_images_are_only_loaded_for_a_picture():
    def asked(pictures, kind):
        web, did = Web("https://example.com/"), []
        web.pictures = pictures
        web._allowed = lambda *_a, **_k: None
        _guard_for(web)(SimpleNamespace(
            request=SimpleNamespace(resource_type=kind, url="https://example.com/a", method="GET", is_navigation_request=lambda: False, headers={}, frame=None),
            abort=lambda: did.append("no"), continue_=lambda **_k: did.append("yes")))
        return did[0]
    assert [asked(p, k) for p in (False, True) for k in ("image", "font", "media")] == ["no", "no", "no", "yes", "yes", "no"]


def test_visitor_counters_are_not_application_scripts():
    def allowed(url, page="https://example.com/", kind="script", **options):
        web, did = Web(page, **options), []
        web._allowed = lambda *_a, **_k: None
        request = SimpleNamespace(resource_type=kind, url=url, method="GET", is_navigation_request=lambda: kind == "document",
                                  headers={}, frame=SimpleNamespace(url=page, parent_frame=None))
        _guard_for(web)(SimpleNamespace(request=request, abort=lambda: did.append(False), continue_=lambda **_k: did.append(True)))
        return did[0]

    tag = "https://www.googletagmanager.com/gtag/js?id=G-123"
    assert not allowed(tag)
    assert not allowed("https://region1.google-analytics.com/g/collect", kind="fetch")
    assert allowed(tag, kind="document") and allowed(tag, commit_approved=True)
    assert allowed(tag, page="https://www.googletagmanager.com/")
    assert allowed("https://www.googletagmanager.com/gtm.js?id=GTM-123")
    assert allowed("https://cdn.example.org/js/a.google-analytics.com/app.js")
    assert allowed("https://notgoogle-analytics.com/app.js")


def test_a_client_gets_one_too(tmp_path, shop):
    from compass.act_agent import AgentActions
    say, url = f"On {shop.url}/tall tell me the total", f"{shop.url}/tall"
    acts = AgentActions(_eng(tmp_path, Actor([])), download_dir=str(tmp_path / "dl"))
    s = acts.start(say, url, picture=True)
    got = acts.done(s["session_id"], "42", "Total: 42")
    again = acts.start(say, url, picture=True)
    assert got["metadata"]["picture"].endswith(".png") and again["metadata"]["picture"].endswith("(2).png") and again["model_calls"] == 0
    assert "picture" not in acts.start(say, url)["metadata"]
    acts.runner.download_dir = None
    assert "--downloads" in acts.start(say, url, picture=True)["metadata"]["picture_error"]
    acts.eng.close()


def test_the_option_of_the_command_line(monkeypatch, capsys):
    seen = {}
    monkeypatch.setattr(cli.compass, "act", lambda *_a, **k: seen.update(k) or SimpleNamespace(ok=True, answer="42", evidence=[], source="x", elapsed_s=0, model_calls=0, usd=0))
    cli.main(["act", "tell me the total", "--url", "https://example.com", "--picture", "a.png"])
    assert seen["picture"] == "a.png"
