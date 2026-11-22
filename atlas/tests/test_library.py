"""Offline checks for the mapping-time library: proposals are filtered in code (fake model, no spend)."""
from atlas import library

MAP = {"site": "books.toscrape.com", "base_url": "https://books.toscrape.com/", "site_actions": [],
       "templates": [{"id": "book", "purpose": "One book", "patterns": ["/catalogue/{slug}/index.html"],
                      "n_instances": 9, "fields": [{"name": "price", "description": "Price"}], "lists": []}],
       "pages": [{"url": "https://books.toscrape.com/catalogue/a/index.html", "title": "A Light in the Attic"}],
       "links": [{"url": "u", "texts": ["Tipping the Velvet"]}]}


def test_proposals_need_values_from_the_map_and_the_task(monkeypatch):
    shapes = [
        {"shape": "price of {title}", "example_task": "What is the price of 'A Light in the Attic'?",
         "params": {"title": "A Light in the Attic"}},                       # ok
        {"shape": "price of {title}", "example_task": "What is the price of 'Dune'?",
         "params": {"title": "Dune"}},                                       # not in the map
        {"shape": "price of {title}", "example_task": "What is the price of that book?",
         "params": {"title": "Tipping the Velvet"}},                         # not in the example task
        {"shape": "site title", "example_task": "", "params": {}},          # no task
    ]
    monkeypatch.setattr(library.llm, "call", lambda *a, **k: {"json": {"shapes": shapes}, "usd": 0, "latency_s": 0})
    ok, _ = library.propose(MAP, "fake", 6)
    assert [s["params"] for s in ok] == [{"title": "A Light in the Attic"}]


def test_summary_has_kinds_pages_and_links():
    s = library.site_summary(MAP)
    assert "book:" in s and "A Light in the Attic" in s and "Tipping the Velvet" in s
