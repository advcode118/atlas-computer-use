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


def test_cheap_fail_on_clean_answer_gets_one_strong_tiebreak(monkeypatch):
    calls = []

    def fake_llm(model, system, user, **kw):
        calls.append(model)
        return {"json": {"verdict": "fail" if model == "cheap" else "pass", "reason": model}, "text": "", "usd": 0}

    monkeypatch.setattr(scriptgen, "_llm", fake_llm)
    monkeypatch.setenv("ATLAS_VERIFY_ESCALATE_MODEL", "strong")
    task = {"task": "Extract rows", "id": "t"}
    good = _res([{"filename": "foo-1.0.tar.gz", "date": "2020-01-02 10:00", "size": "1.2M"}])
    out = {}
    assert scriptgen._verify(task, good, "cheap", lambda *a: None, out, "s")["verdict"] == "pass"
    assert calls == ["cheap", "strong"] and out["verify_fail_tiebreaks"]
    calls.clear()  # once per leaf: the next shot's cheap FAIL stands
    assert scriptgen._verify(task, good, "cheap", lambda *a: None, out, "s")["verdict"] == "fail"
    assert calls == ["cheap"]
    calls.clear()  # a value the page does not show is a doubt, not a clean answer: no tiebreak
    bad = _res([{"filename": "foo-1.0.tar.gz", "date": "2021-03-04 11:00", "size": "1.2M"}])
    assert scriptgen._verify(task, bad, "cheap", lambda *a: None, {}, "s")["verdict"] == "fail"
    assert calls == ["cheap"]


def test_row_evidence_keeps_one_row_and_rejects_dotted_stems():
    rows = ["libgcrypt-1.10.0.tar.bz2\t2022-02-01\t3M", "libgcrypt-1.10.0.tar.bz2.sig\t2022-02-01\t119",
            "libgcrypt-1.9.1.tar.gz\t2021-01-29\t3M", "x.tar.gz\t2022-02-01\t1K"]
    res = {"answer": {"filename": "libgcrypt-1.10.0.tar.bz2", "date": "2022-02-01", "size": "3M"},
           "final_text": "\n".join(rows), "final_row_texts": rows}
    units = scriptgen._row_evidence_units(res)
    info = scriptgen._structured_row_evidence_answer(res["answer"])
    picked = {unit["text"] for unit in scriptgen._best_units_for_dict_entries(info["groups"][0], units).values()}
    assert picked == {"libgcrypt-1.10.0.tar.bz2 2022-02-01 3M"}
    assert not scriptgen._row_evidence_contains({"text": "cairo-1.16.0.tar.xz.sha1 62"}, {"text": "cairo-1.16.0.tar.xz"})
    assert scriptgen._row_evidence_contains({"text": "cairo-1.16.0.tar.xz 40M"}, {"text": "cairo-1.16.0.tar.xz"})
