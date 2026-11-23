import re

import pytest

from atlas.cluster import derive_pattern
from atlas.codegen import PlanError, generate
from atlas.rt import answer
from atlas.verify import relaxations


def test_pattern_generalises_varying_segment():
    p, rx = derive_pattern(["https://x.com/catalogue/a-b_1/index.html", "https://x.com/catalogue/c_2/index.html",
                            "https://x.com/catalogue/d-e-f_3/index.html"])
    assert p == "/catalogue/{p}/index.html"
    assert re.match(rx, "/catalogue/zzz_9/index.html")


def test_namespace_prefix_kept_with_two_examples():
    p, _ = derive_pattern(["https://w.org/wiki/Category:A", "https://w.org/wiki/Category:B_c"])
    assert p == "/wiki/Category:{p}"


def test_suffix_not_learned_from_two_examples():
    p, _ = derive_pattern(["https://w.org/wiki/World_Day", "https://w.org/wiki/Liberation_Day"])
    assert p == "/wiki/{p}"


def test_relaxations_never_bare_tag():
    r = relaxations("table.infobox.biography")
    assert "table.infobox" in r and "table" not in r


MAP = {"site": "s", "version": 1, "base_url": "https://s.test/", "site_actions": [],
       "templates": [
           {"id": "home", "patterns": ["/index.html"], "regexes": [r"^/index\.html$"], "fields": [], "lists": [
               {"name": "items", "item_selector": "li.item", "fields": [{"name": "title", "rel": "a", "attr": "text"}]}],
            "kv": [], "url_params": []},
           {"id": "item", "patterns": ["/item/{p}"], "regexes": [r"^/item/(?P<p>[^/]+)$"],
            "fields": [{"name": "price", "selector": "p.price", "attr": "text"}], "lists": [], "kv": [], "url_params": []}],
       "connectors": [{"id": "C1", "from": "home", "to": "item", "link_sel": "li.item a", "labelled": True,
                       "name": "open_item", "role": "navigate", "match_by": "text"}]}


def test_plan_ok_generates_script(tmp_path, monkeypatch):
    import atlas.codegen as cg
    monkeypatch.setattr(cg, "OUT", tmp_path)
    src, path = generate(MAP, {"steps": [{"do": "open", "template": "home"}, {"do": "follow", "connector": "C1", "match": "X"},
                                         {"do": "read", "template": "item", "fields": ["price"]}],
                               "answer": {"from": 2, "op": "get", "field": "price"}}, "t")
    assert "follow(page, 'li.item a', 'X'" in src and "read_field(page, 'p.price'" in src
    compile(src, path, "exec")


@pytest.mark.parametrize("plan,msg", [
    ({"steps": [{"do": "open", "template": "home"}, {"do": "read", "template": "item", "fields": ["price"]}],
      "answer": {"from": 1, "op": "get", "field": "price"}}, "but the page is"),
    ({"steps": [{"do": "open", "template": "home"}, {"do": "list", "template": "home", "list": "items"}],
      "answer": {"from": 1, "op": "get", "field": "title"}}, "LIST"),
    ({"steps": [{"do": "open", "template": "nope"}], "answer": {"from": 0}}, "unknown template"),
])
def test_plan_rejected_before_running(plan, msg):
    with pytest.raises(PlanError, match=msg):
        generate(MAP, plan, "t")


def test_answer_ops():
    items = [{"t": "A", "p": "£3.00"}, {"t": "B", "p": "£1.50"}]
    assert answer([items], {"from": 0, "op": "min_by", "field": "t", "by": "p"}) == "B"
    assert answer([items], {"from": 0, "op": "count"}) == "2"
    assert answer([items], {"from": 0, "op": "find", "field": "p", "match_field": "t", "equals": "a"}) == "£3.00"


def test_sum_and_count_where():
    items = [{"t": "A", "p": "£3.00", "r": "star-rating Five"}, {"t": "B", "p": "£1.50", "r": "star-rating Three"}]
    assert answer([items], {"from": 0, "op": "sum", "field": "p"}) == "4.5"
    assert answer([items], {"from": 0, "op": "count_where", "match_field": "r", "equals": "Five"}) == "1"


def test_crawl_shape_folds_locale_and_currency_prefixes():
    from atlas.crawl import shape
    s = "https://store.example.com"
    assert shape(f"{s}/en-usd") == shape(f"{s}/en-eur") == shape(f"{s}/")
    assert shape(f"{s}/en-usd/products/tee") == shape(f"{s}/products/backpack")
    assert shape(f"{s}/docs/install") != shape(f"{s}/products/tee")
