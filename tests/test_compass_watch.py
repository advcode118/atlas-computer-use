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
    assert got == [("£5", None, True), ("£6", "£5", True)] and waits == [600] * 3 and eng.answers == []
    assert all(h["fallback"] is False and not h.get("commit_approved") for h in eng.how)


def test_a_look_that_went_wrong_is_no_change():
    assert _run(Fake("£5", "£9", "£5", "£5"), times=3)[0] == [("£5", None, True)]  # £9 was gone at the second look
    assert _run(Fake("£5", None, None, "£5"), times=4)[0] == [("£5", None, True)]
    assert _run(Fake("In stock", "in  stock"), times=2)[0] == [("In stock", None, True)]


def test_it_stops_when_it_fails_costs_or_would_have_to_ask():
    assert _run(Fake("£5", None, None, None))[0] == [("£5", None, True), (None, None, False)]
    assert _run(Fake("£5", "1", "2", "3", "4", "5", "6"))[0][-1][2] is False  # says something else each time
    assert _run(Fake("£5", "£5", "£5", usd=0.1), most_usd=0.25)[0] == [("£5", None, True), ("£5", None, False)]
    assert _run(Fake(None, status="approval_required"))[0] == [(None, None, False)]
    with pytest.raises(ValueError):
        _run(Fake("£5"), every_s=5)


def test_times():
    assert [watching.seconds(x) for x in ("90s", "30m", "2h", "1 day", "15")] == [90, 1800, 7200, 86400, 900]
    with pytest.raises(ValueError):
        watching.seconds("soon")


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
