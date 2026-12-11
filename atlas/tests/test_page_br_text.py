"""A br between two words must stay a break in Page.text."""
from atlas.compass.pagedoc import Page


def test_br_between_alpha_and_beta_does_not_glue_them():
    page = Page(
        "http://example.test/",
        "http://example.test/",
        200,
        "text/html",
        "<html><body>alpha<br>beta</body></html>",
    )
    text = page.text
    assert "alphabeta" not in text
    assert text.split() == ["alpha", "beta"]
