"""A long page is shown in parts; whether more comes below is said as it is."""
from __future__ import annotations

from compass.actions import TEXT_CHARS, render_observation

MENU = "\n".join(f"Menu entry number {n}" for n in range(TEXT_CHARS // 18))
LIST = "\n".join(f"Piece {n}, revised {1990 + n}" for n in range(60))


def _seen(text, **more):
    return render_observation({"url": "https://a.example/list", "title": "List", "els": [], "text": text, "words": [], "screen": [], **more})


def test_what_is_shown_to_its_last_line_has_no_more_below():
    text = f"{MENU}\n{LIST}\nImprint and terms"
    top, bottom = _seen(text), _seen(text, screen=["Piece 50, revised 2040", "Imprint and terms"])
    assert top.endswith("(more text below)") and "(end of the page)" not in top
    assert bottom.endswith("Imprint and terms\n(end of the page)") and "(more text below)" not in bottom
    assert _seen(text, screen=["Piece 20, revised 2010", "Piece 30, revised 2020"]).endswith("(more text below)")
    assert _seen(text, screen=["Piece 50, revised 2040", "Imprint and terms"], full=len(text) + 9).endswith("(more text below)")  # there is more than was read
    assert "below" not in _seen("Short") and "end of the page" not in _seen("Short")
