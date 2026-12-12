"""Page.text and <noscript>.

``Page.text`` is the visible text. A secret that exists only inside a ``<noscript>``
element is not part of that text (``_SKIP`` already drops the element). A browser
with scripting on also treats the element as raw text, so an unclosed tag inside
it must not swallow the body that follows.
"""
from atlas.compass.pagedoc import Page


def _page(body: str) -> Page:
    return Page("https://example.test/asked", "https://example.test/final", 200, "text/html", body)


def test_noscript_only_secret_is_not_visible_text():
    page = _page(
        "<html><body><p>VISIBLE_BODY</p>"
        "<noscript><div><b>SECRET_ONLY_IN_NOSCRIPT</b></div></noscript></body></html>"
    )

    assert "SECRET_ONLY_IN_NOSCRIPT" in page.html
    assert "VISIBLE_BODY" in page.text
    assert "SECRET_ONLY_IN_NOSCRIPT" not in page.text


def test_noscript_markup_does_not_hide_the_following_body():
    # lxml parses the inside of <noscript> as markup. An unclosed element there
    # pulls the next body into the noscript tree, and the text walk then skips it.
    for opener in ("div", "table", "script", "style", "!-- SECRET_ONLY_IN_NOSCRIPT"):
        if opener.startswith("!--"):
            inner = f"<{opener}"
        else:
            inner = f"<{opener}>SECRET_ONLY_IN_NOSCRIPT"
        page = _page(
            "<html><head><title>Visible Title</title></head><body>"
            f"<noscript>{inner}</noscript>"
            "<p>VISIBLE_BODY</p></body></html>"
        )
        assert page.title == "Visible Title"
        assert "VISIBLE_BODY" in page.text, opener
        assert "SECRET_ONLY_IN_NOSCRIPT" not in page.text, opener


def test_noscript_mentioned_inside_script_does_not_eat_the_body():
    page = _page(
        "<html><body><script>var x = '<noscript>not a tag</noscript>';</script>"
        "<p>VISIBLE_BODY</p><noscript>SECRET_ONLY_IN_NOSCRIPT</noscript></body></html>"
    )

    assert "VISIBLE_BODY" in page.text
    assert "SECRET_ONLY_IN_NOSCRIPT" not in page.text
    assert "not a tag" not in page.text
