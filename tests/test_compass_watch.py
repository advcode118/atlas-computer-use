"""Looking again every so often: each new answer once, no false alarms, and an end when it costs or fails."""
from __future__ import annotations

import pytest

from compass import cli, watching
from compass.engine import CompassResult
from tests.test_compass_actions import Actor, _eng
from tests.test_compass_several import page, shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")


class Fake:
    """Gives these answers in turn; None is a look without one."""

    def __init__(self, *answers, usd=0.0, status="unsure"):
        self.answers, self.usd, self.status, self.how = list(answers), usd, status, []

    def act(self, task, url, **how):
        self.how.append(how)
        a = self.answers.pop(0)
        return CompassResult("verified" if a is not None else self.status, a, "x", usd=self.usd, reason=None if a is not None else "no answer")


def _run(eng, **how):
    waits = []
    return [(r.answer, r.metadata.get("was"), r.ok) for r in watching.watch(eng, "the price", "https://a.com", sleep=waits.append, **how)], waits


def test_a_new_answer_is_looked_at_twice_and_told_once():
    eng = Fake("£5", "£5", "£6", "£6", "£6")
    got, waits = _run(eng, times=4, every_s=600)
    assert got == [("£5", None, True), ("£6", "£5", True)] and waits == [600, 600, watching.AGAIN_S, 600] and eng.answers == []
    assert all(h["fallback"] is False and not h.get("commit_approved") for h in eng.how)


def test_a_look_that_went_wrong_is_no_change():
    assert _run(Fake("£5", "£9", "£5", "£5"), times=3)[0] == [("£5", None, True)]  # £9 was gone at the second look
    assert _run(Fake("£5", None, None, "£5"), times=4)[0] == [("£5", None, True)]
    assert _run(Fake("In stock", "in  stock"), times=2)[0] == [("In stock", None, True)]


def test_it_stops_when_it_fails_costs_or_would_have_to_ask():
    assert _run(Fake("£5", None, None, None))[0] == [("£5", None, True), (None, None, False)]
    assert _run(Fake("£5", "£6", "£7", "£7"), times=3)[0] == [("£5", None, True), ("£7", "£5", True)]  # it moves: the last look counts
    assert _run(Fake("£5", "£5", "£5", usd=0.1), most_usd=0.25)[0] == [("£5", None, True), ("£5", None, False)]
    assert _run(Fake(None, status="approval_required"))[0] == [(None, None, False)]
    for wrong in ({"every_s": 5}, {"every_s": float("nan")}, {"most_usd": float("nan")}, {"most_usd": -1}):
        with pytest.raises(ValueError):
            _run(Fake("£5"), **wrong)


def test_a_page_that_is_out_of_order_is_no_new_answer():
    for text in ("Loading...", "N/A", "£0.00", "temporarily unavailable", "12"):
        got = _run(Fake("£31.00", text, text, text))[0]
        assert got == [("£31.00", None, True), (text, None, False)], got
    eng = Fake("£31.00", "Sold out", "Sold out", "Sold out")
    *_, end = watching.watch(eng, "the price", sleep=lambda s: None)
    assert "Sold out" in end.reason and end.status == "unsure"
    assert _run(Fake("Sold out", "£31", "£31"), times=2)[0][-1] == ("£31", "Sold out", True)


def test_another_way_to_write_it_is_no_change():
    for a, b in (("£5.00", "£5"), ("1,000", "1000"), ("In stock", "In stock."), ("it’s", "it's")):
        assert len(_run(Fake(a, b), times=2)[0]) == 1
    assert len(_run(Fake("1.0", "1.0.0", "1.0.0"), times=2)[0]) == 2


def test_the_limit_holds_and_nothing_given_out_changes_later():
    assert _run(Fake("£5", "£6", usd=0.24), most_usd=0.25)[0] == [("£5", None, True), ("£6", None, False)]  # no second look: not told as a change
    assert _run(Fake("£5", "£5"), most_usd=0, times=2)[0] == [("£5", None, True)]  # free looks
    first, end = watching.watch(Fake("£5", usd=1), "the price", sleep=lambda s: None)
    assert first.status == "verified" and end.status == "unsure"


def test_a_look_that_breaks_is_one_without_an_answer():
    eng = Fake("£5", "£5")
    act, eng.act = eng.act, lambda *a, **k: act(*a, **k) if eng.answers else 1 / 0
    got = [(r.answer, r.status) for r in watching.watch(eng, "the price", sleep=lambda s: None)]
    assert got == [("£5", "verified"), (None, "unsure")]


def test_times():
    assert [watching.seconds(x) for x in ("90s", "30m", "2h", "1 day", "15", "2 weeks", "1w", "3 mins")] == [90, 1800, 7200, 86400, 900, 1209600, 604800, 180]
    for wrong in ("soon", "500ms", "1 month", "1y", "nan"):
        with pytest.raises(ValueError):
            watching.seconds(wrong)


def test_the_repeats_need_no_model(tmp_path, shop, page):  # noqa: F811
    page("/kettle", "<p>Price: £31.00</p>")
    actor = Actor([{"done": True, "answer": "£31.00", "evidence": "Price: £31.00"}])
    eng, got = _eng(tmp_path, actor), []

    def wait(_s):
        page("/kettle", f"<p>Price: £{31 - len(got)}.00</p>")
    for r in watching.watch(eng, f"On {shop.url}/kettle tell me the price", f"{shop.url}/kettle", times=3, sleep=wait):
        got.append((r.answer, r.model_calls))
    assert [a for a, _ in got] == ["£31.00", "£30.00", "£29.00"] and [n for _, n in got][1:] == [0, 0], got


def test_the_command_prints_the_change_and_ends(monkeypatch, capsys):
    import compass

    def fake(task, url, **how):
        assert how["every_s"] == 600 and how["most_usd"] == 0.25
        yield CompassResult("verified", "£5", "x", metadata={"was": None})
        yield CompassResult("verified", "£6", "x", metadata={"was": "£5"})
        raise AssertionError("it should have stopped at the change")
    monkeypatch.setattr(compass, "watch", fake)
    cli.main(["watch", "the price", "--url", "https://a.com", "--every", "10m", "--until-change"])
    out = capsys.readouterr().out
    assert out.count("\n") == 2 and out.rstrip().endswith("£5 -> £6")
    with pytest.raises(SystemExit):
        cli.main(["watch", "the price", "--every", "5s"])
