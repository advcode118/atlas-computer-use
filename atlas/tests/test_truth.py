import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location("atlas_eval_truth", Path(__file__).parents[1] / "eval" / "truth.py")
truth = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(truth)
grade = truth.grade


def T(*accept, **kw):
    return {"value": accept[0] if accept else None, "accept": list(accept), **kw}


def test_currency_and_numbers():
    assert grade("£51.77", T("51.77"))
    assert grade("It costs Â£51.77.", T("51.77"))
    assert grade("51.770", T("51.77"))
    assert grade("139,875", T("139875"))
    assert grade("Population: 139,875 (2023)", T("139875"))
    assert not grade("£51.78", T("51.77"))


def test_number_boundaries():
    assert grade("3 stars", T("3", "three"))
    assert grade("Three", T("3", "three"))
    assert not grade("13", T("3", "three"))
    assert not grade("3.5", T("3"))
    assert grade("In stock (1 available)", T("1"))


def test_text_case_dashes_quotes():
    assert grade("it’s only the himalayas", T("It's Only the Himalayas"))
    assert grade("  Guido   van Rossum ", T("Guido van Rossum"))
    assert grade("1815–12–10", T("1815-12-10"))
    assert grade("December 10, 1815", T("10 December 1815", "December 10, 1815", "1815-12-10"))


def test_short_answer_inside_accept():
    assert grade("The Mysterious Affair at Styles", T("The Mysterious Affair at Styles (Hercule Poirot #1)"))
    assert grade("The Constant Princess", T("The Constant Princess (The Tudor Court #1)", "The Constant Princess"))
    assert not grade("The", T("The Constant Princess (The Tudor Court #1)"))
    assert not grade("Guido", T("Guido van Rossum"))


def test_empty_and_dump():
    assert not grade("", T("19"))
    assert not grade(None, T("19"))
    dump = "Poetry " + " ".join(str(i) for i in range(400))
    assert not grade(dump, T("Young Adult"))


def test_all_of():
    t = {"value": ["a", "b"], "accept": [], "all_of": [["Sharp Objects"], ["Tipping the Velvet"]]}
    assert grade("Sharp Objects; Tipping the Velvet", t)
    assert not grade("Sharp Objects", t)


def test_wikitext_helpers():
    wt = "{{Infobox person\n| name = Ada\n| birth_date = {{birth date|1815|12|10|df=y}}<ref>x</ref>\n| designer = [[Guido van Rossum]]\n| population_total = {{nowrap|139,875}}\n}}"
    assert truth.parse_date(truth.template_param(wt, "birth_date")).isoformat() == "1815-12-10"
    assert truth.clean_wikitext(truth.template_param(wt, "designer")) == "Guido van Rossum"
    assert truth.clean_wikitext(truth.template_param(wt, "population_total")) == "139,875"
    assert truth.parse_date("{{death date and age|1954|6|7|1912|6|23|df=y}}").isoformat() == "1954-06-07"
