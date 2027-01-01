"""What kept runs on sites it had never seen from finishing: right answers in the form the task asked for, sums left to the model, notes that
were lost, and long texts that a scroll did not move."""
import pytest

from benchmarks.actions_v1 import fixture
from compass import choose
from compass.act_runner import _plainer, without
from compass.actions import excerpt, read_on
from tests.test_compass_keep_facts import _eng, _go, site  # noqa: F401


@pytest.mark.parametrize("answer, line, place", [
    ("4288.67", "Total Interest: \u00a34,288.67", "4,288.67"), ("15 April 2021 13:15:00", "UTC: Thursday, 15 April 2021 at 13:15:00", "15 April 2021 at 13:15:00"),
    ("1234567", "pop 1,234,567 in 2020", "1,234,567"), ("April 15 2021", "on April 15, 2021.", "April 15, 2021"),
    ("4288", "\u00a34,288.67", ""), ("1234", "41,234", ""), ("Paris 5", "Paris 3, London 5", ""), ("2021", "in 2,021.5", ""), ("12345", "Room 12 345", "")])
def test_only_marks_may_be_left_out_of_an_answer(answer, line, place):
    at, left = _plainer(answer, line)
    assert at == place and (not at or without(at, left) == answer)


def test_an_answer_in_the_form_asked_for_is_taken_and_repeated_in_that_form(tmp_path, site, monkeypatch):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/loan", ("Loan", "<h1>Loan</h1><label>Loan<input id=a></label><button onclick=\"document.getElementById('o').textContent="
                                                               "'Total: \u00a3'+(a.value*3.5).toLocaleString('en-US',{minimumFractionDigits:2})\">Go</button><p id=o></p>"))
    for model in ("gpt-6.1-sol", "deepseek-ai/DeepSeek-V4.1-Flash-1214"):
        eng, _ = _eng(tmp_path / model[:3], [{"steps": [("fill", ("textbox", "Loan"), "2000"), ("click", ("button", "Go"), "")], "params": {"loan": "2000"}},
                                            {"done": True, "answer": "7000.00", "evidence": "Total: \u00a37,000.00", "params": {"loan": "2000"}}], model=model)
        say = "give the total for a loan of {}, the number only, without commas"
        r = _go(eng, site, say.format("2000"), "/loan")
        assert r.answer == "7000.00" and r.learned, r.reason
        r = _go(eng, site, say.format("4000"), "/loan")
        assert (r.answer, r.model_calls) == ("14000.00", 0), r.reason
        eng.close()


@pytest.mark.parametrize("how, of, out", [
    ("total", ["166", "70"], "236"), ("difference", ["75.5", "63.75"], "11.75"), ("total", ["$5", "$6.50"], "$11.50"),
    ("difference", ["1", "3"], ""), ("difference", ["16:49", "14:07"], ""), ("total", ["5 ft", "3 ft"], ""), ("total", ["5", "a"], "")])
def test_what_a_sum_comes_to(how, of, out):
    assert choose.comes_to(how, of) == out


def test_a_sum_that_was_left_empty_is_worked_out_and_looked_at(tmp_path, site, monkeypatch):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/f", ("F", "<h1>Families</h1><p>Cats: 70</p><p>Apes: 166</p>"))
    eng, actor = _eng(tmp_path, [{"done": True, "worked": "", "how": "total", "of": ["166", "70"], "evidence": ""}])
    r = _go(eng, site, "how many cats and apes are there together?", "/f")
    assert r.answer == "236" and actor.checked == 1, r.reason
    eng.close()


def test_notes_outlive_a_filter_that_changes_the_address_and_lost_ones_are_told(tmp_path, site, monkeypatch):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/top", ("Top", "<h1 id=c></h1><p id=d></p><select aria-label=Land onchange=\"location.search='c='+this.value\"><option>-<option>Japan<option>Peru</select>"
                                                             "<script>const o=location.search.includes('Japan');c.textContent=o?'Japan':'Peru';d.textContent='Floors: '+(o?73:31)</script>"))
    eng, actor = _eng(tmp_path, [{"steps": [("choose", ("combobox", "Land"), "Japan")], "keep": ["floors in Peru = 31", "tallest of Peru = Torre, 31 floors"]},
                                 {"done": True, "worked": "42", "how": "difference", "of": ["73", "31"], "evidence": "Floors: 73"}])
    r = _go(eng, site, "how many more floors has Japan than Peru?", "/top?c=Peru")
    assert r.answer == "42" and "- floors in Peru = 31" in actor.seen[1] and "NOT NOTED" in actor.seen[1] and "- tallest of Peru = Torre, 31 floors" in actor.seen[1], r.reason
    assert "NOT NOTED" not in actor.claim
    eng.close()


def test_an_answer_refused_again_and_again_ends_the_run(tmp_path, site, monkeypatch):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/clock", ("Clock", "<h1>Clock</h1><p id=t></p><script>setInterval(()=>t.textContent='Now '+performance.now(),50)</script>"))
    eng, actor = _eng(tmp_path, [{"done": True, "answer": "noon", "evidence": "Clock"}] * 9)
    r = _go(eng, site, "what time is it?", "/clock")
    assert not r.ok and len(actor.seen) == 4, (r.reason, len(actor.seen))
    eng.close()


def test_a_scroll_reads_on_in_a_long_plain_text(tmp_path, site, monkeypatch):  # noqa: F811
    text = "\n".join(f"Line {i} of the match report" for i in range(900)) + "\nQuarter-finals\nArgentina 2 England 1"
    assert read_on(text, 5000, ("", 0)) == 0 and read_on(text, 5000, ("", 1)) == 5000 and read_on(text, 5000, ("quarter-finals", 1)) == text.index("Quarter-finals")
    assert read_on(text, 5000, ("", 99)) == len(text) - 5000 and "England" in excerpt(text, [], 5000, reading=("", 99)) and "England" not in excerpt(text, [], 5000)
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/plain", ("Report", f"<pre>{text}</pre>"))
    eng, actor = _eng(tmp_path, [{"steps": [("scroll", None, "down")]}, {"steps": [("scroll", None, "Quarter-finals")]},
                                 {"done": True, "answer": "2", "evidence": "Argentina 2 England 1"}])
    r = _go(eng, site, "give the goals of the winner", "/plain")
    assert r.answer == "2" and "Line 250 " in actor.seen[1] and "England" not in actor.seen[1] and "England" in actor.seen[2], r.reason
    eng.close()
