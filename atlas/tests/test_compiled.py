"""Offline checks for HTTP replay compilation (atlas/compiled.py): no network, fetch is faked."""
from atlas import compiled as c

HTML = """<html><head><title>A Light in the Attic | Books</title><script>var x = '£99.99';</script></head><body>
<div id="content_inner"><article class="product_page"><div class="row"><div class="col-sm-6 product_main">
<h1>A Light in the Attic</h1><p class="price_color">£51.77</p><p class="instock availability">In stock</p>
<p style="display: none">£12.00</p></div></div></article></div></body></html>"""
READ = "def run(page, params):\n    goto(page, 'u')\n    return read_field(page, 'p.price_color')"


def fake_fetch(html, url="https://books.toscrape.com/catalogue/a_1000/index.html", status=200):
    return lambda u, timeout=15.0: (html, url, status)


def test_build_and_replay(monkeypatch):
    monkeypatch.setattr(c, "fetch", fake_fetch(HTML))
    entry, why = c.build(READ, "https://books.toscrape.com/catalogue/a_1000/index.html", "£51.77")
    assert why == "ok" and entry["selector"]["id"] == "content_inner"
    r = c.replay(entry)
    assert r["answer"] == "£51.77" and r["error"] is None and "£51.77" in r["final_text"]
    assert "£99.99" not in r["final_text"] and "£12.00" not in r["final_text"]  # script and hidden text dropped
    assert r["final_title"] == "A Light in the Attic | Books"


def test_replay_misses_when_the_page_changes(monkeypatch):
    monkeypatch.setattr(c, "fetch", fake_fetch(HTML))
    entry, _ = c.build(READ, "u", "£51.77")
    monkeypatch.setattr(c, "fetch", fake_fetch(HTML.replace('class="price_color"', 'class="price"')))
    r = c.replay(entry)
    assert r["answer"] is None and r["error"]


def test_action_scripts_are_never_compiled(monkeypatch):
    monkeypatch.setattr(c, "fetch", fake_fetch(HTML))
    for code in ("def run(page, params):\n    page.fill('#q', params['q'])\n    return 1",
                 "def run(page, params):\n    fill_form(page, {}, {}, '#go')\n    return 1",
                 "def run(page, params):\n    page.keyboard.press('Enter')\n    return 1"):
        entry, why = c.build(code, "u", "£51.77")
        assert entry is None and "action" in why


def test_answer_only_after_javascript_is_not_compiled(monkeypatch):
    monkeypatch.setattr(c, "fetch", fake_fetch(HTML))
    entry, why = c.build(READ, "u", "£60.00")
    assert entry is None and "not in the GET page text" in why


def test_answer_inside_a_longer_element_is_not_compiled(monkeypatch):
    monkeypatch.setattr(c, "fetch", fake_fetch(HTML))
    entry, why = c.build(READ, "u", "In")
    assert entry is None
