"""Two-stage verifier: cheap PASS stands only without deterministic doubt triggers."""
from atlas import scriptgen
from atlas.verify_escalation import escalation_reasons

PAGE = ("Index of /releases\nName Last modified Size\n"
        "foo-1.0.tar.gz 2020-01-02 10:00 1.2M\nfoo-1.1.tar.gz 2021-03-04 11:00 1.3M\n"
        "Release 3.6.0 was announced on 2022-05-01\n")


def test_triggers():
    assert escalation_reasons([{"filename": "foo-1.0.tar.gz", "date": "2020-01-02 10:00", "size": "1.2M"}], PAGE) == []
    assert escalation_reasons([{"filename": "foo-1.0.tar.gz", "date": "2021-03-04 11:00", "size": "1.2M"}], PAGE)
    assert escalation_reasons({"filename": "foo-1.0.tar.gz", "size": "9.9M"}, PAGE)
    assert escalation_reasons({"date_3_6_0": "2022-05-01"}, PAGE) == []
    assert escalation_reasons({"date_3_6_0": "2020-01-02 10:00"}, PAGE)


def _res(answer):
    return {"answer": answer, "final_text": PAGE, "final_url": "https://x.org/releases/", "final_title": "Index"}


def test_cheap_pass_escalates_only_on_trigger(monkeypatch):
    calls = []

    def fake_llm(model, system, user, **kw):
        calls.append(model)
        return {"json": {"verdict": "pass" if model == "cheap" else "fail", "reason": model}, "text": "", "usd": 0}

    monkeypatch.setattr(scriptgen, "_llm", fake_llm)
    monkeypatch.setenv("ATLAS_VERIFY_ESCALATE_MODEL", "strong")
    task = {"task": "Extract rows", "id": "t"}
    good = _res([{"filename": "foo-1.0.tar.gz", "date": "2020-01-02 10:00", "size": "1.2M"}])
    out = {}
    assert scriptgen._verify(task, good, "cheap", lambda *a: None, out, "s")["verdict"] == "pass"
    assert calls == ["cheap"]
    calls.clear()
    bad = _res([{"filename": "foo-1.0.tar.gz", "date": "2021-03-04 11:00", "size": "1.2M"}])
    out = {}
    assert scriptgen._verify(task, bad, "cheap", lambda *a: None, out, "s")["verdict"] == "fail"
    assert calls == ["cheap", "strong"] and out["verify_escalations"]
    monkeypatch.delenv("ATLAS_VERIFY_ESCALATE_MODEL")
    calls.clear()
    assert scriptgen._verify(task, bad, "cheap", lambda *a: None, {}, "s")["verdict"] == "pass"
    assert calls == ["cheap"]
