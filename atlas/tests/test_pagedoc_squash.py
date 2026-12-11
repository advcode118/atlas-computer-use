"""squash folds Unicode spaces the same way as ordinary spaces.

Date tokens and name letters stay as they are; only space characters fold.
"""
import unicodedata

from atlas.compass.pagedoc import Page, squash

# Unicode space separators other than U+0020 (category Zs).
_UNICODE_SPACES = (
    "\u00a0",  # no-break space
    "\u1680",  # ogham space mark
    "\u2000",  # en quad
    "\u2001",  # em quad
    "\u2002",  # en space
    "\u2003",  # em space
    "\u2004",  # three-per-em space
    "\u2005",  # four-per-em space
    "\u2006",  # six-per-em space
    "\u2007",  # figure space
    "\u2008",  # punctuation space
    "\u2009",  # thin space
    "\u200a",  # hair space
    "\u202f",  # narrow no-break space
    "\u205f",  # medium mathematical space
    "\u3000",  # ideographic space
)


def test_listed_characters_are_the_unicode_space_separators():
    found = tuple(
        chr(cp) for cp in range(0x110000)
        if unicodedata.category(chr(cp)) == "Zs" and chr(cp) != " "
    )
    assert found == _UNICODE_SPACES


def test_squash_collapses_nbsp_and_unicode_spaces_like_normal_spaces():
    assert squash("alpha  beta") == "alpha beta"
    assert squash("  alpha \t beta\n") == "alpha beta"
    for ch in _UNICODE_SPACES:
        folded = squash(f"alpha{ch}beta")
        assert folded == "alpha beta", f"U+{ord(ch):04X} stayed in {folded!r}"
        assert squash(f"{ch}{ch}alpha{ch} {ch}beta{ch}") == "alpha beta"
        assert squash(f"alpha {ch}\tbeta") == "alpha beta"


def test_squash_does_not_rewrite_date_or_name_characters():
    assert squash("Ada Lovelace") == "Ada Lovelace"
    assert squash("José García") == "José García"
    assert squash("2024-04-08") == "2024-04-08"
    assert squash("1 Jan 2020") == "1 Jan 2020"
    assert squash("José\u00a0García") == "José García"
    assert squash("1\u00a0Jan\u20032020") == "1 Jan 2020"


def test_page_title_link_and_cell_fold_unicode_spaces():
    html = (
        "<html><head><title>Ada\u00a0Lovelace</title></head><body>"
        "<a href=\"/bio\">José\u2003García</a>"
        "<table><caption>1\u00a0Jan\u20032020</caption>"
        "<tr><td>Born\u00a0London</td></tr></table>"
        "</body></html>"
    )
    page = Page("http://example.test/", "http://example.test/", 200, "text/html", html)
    assert page.title == "Ada Lovelace"
    assert page.links == [("José García", "http://example.test/bio")]
    assert page.tables[0].caption == "1 Jan 2020"
    assert page.tables[0].header == ["Born London"]
