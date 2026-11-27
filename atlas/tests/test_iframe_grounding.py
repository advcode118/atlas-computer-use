import pytest

from atlas import escalation, look, scriptgen

QUESTION = "What is the default lighting pipeline?"
ANSWER = "Forward Plus"


@pytest.mark.parametrize("span,expected", [
    ("\uf0c1\u200b", ANSWER),
    ("Rendering documentation fixture", ANSWER),
    ("None", ANSWER),
    ("\uf0c1Forward\uf0c1", "Forward"),
])
def test_fallback_verifier_span_is_cleaned_before_segment_grounding(tmp_path, monkeypatch, span, expected):
    monkeypatch.setenv("ATLAS_LOOK", "1")
    monkeypatch.setenv("ATLAS_WRITES_PARALLEL", "1")
    monkeypatch.setenv("ATLAS_INTENT", "0")
    monkeypatch.setattr(scriptgen, "OUT", tmp_path / "generated")
    site = "example.test"
    start = f"https://{site}/index"
    final_url = f"https://{site}/manual"
    task = {"task": QUESTION, "start_url": start, "id": "quote-cleaning", "site": site}
    m = {"site": site, "base_url": start, "version": 1, "templates": []}
    monkeypatch.setattr(scriptgen.store, "get", lambda got_site: m if got_site == site else None)
    monkeypatch.setattr(scriptgen.store, "pending_map", lambda _: None)
    monkeypatch.setattr(scriptgen, "map_context", lambda *args: "MAP")
    monkeypatch.setattr(scriptgen.siteprobe, "probe", lambda _: {"verdict": "ok"})
    monkeypatch.setattr(look, "write_discoveries", lambda *args: 0)
    records = []
    monkeypatch.setattr(escalation, "record_escalation", records.append)

    def execute(*args, **kwargs):
        return {"answer": None, "error": None, "final_url": final_url, "final_text": "", "run_s": 0.0}

    monkeypatch.setattr(scriptgen, "execute", execute)

    def call(model, system, user, **kwargs):
        if system == scriptgen.WRITER:
            payload = {"code": "def run(page):\n    return page_title(page)", "shape": "lighting pipeline", "params": {}}
        elif system == scriptgen.VERIFIER:
            payload = {"verdict": "pass", "answer_span": span, "reason": "fixture verdict", "next": ""}
        else:
            raise AssertionError(f"unexpected model prompt: {system[:80]}")
        return {"json": payload, "text": "", "usd": 0.0, "latency_s": 0.0}

    monkeypatch.setattr(scriptgen.llm, "call", call)
    candidate = {"answer": ANSWER, "error": None, "final_url": final_url,
                 "final_title": "Rendering documentation fixture",
                 "final_text": "Lighting pipeline manual\nThe default lighting pipeline is Forward Plus.\n"
                               "Available presets include None.",
                 "final_status": 200, "final_links": []}

    class FakeNavigator:
        def __init__(self, task, site, model, spend):
            self.host = site
            self.calls = self.unreported_calls = self.hops = 0
            self.steps = []
            self.pages = {}
            self.failed_targets = {}
            self.exhausted = False
            self.last = self.first = self.selected = None
            self.error = None
            self.external = self.needs_sign_in = self.signed_in = False

        def navigate(self, *args, **kwargs):
            pass

        def fallback(self):
            return dict(candidate)

    monkeypatch.setattr(look, "Navigator", FakeNavigator)

    out = scriptgen.solve_script(task, "fake", max_writes=1)

    assert out["ladder_rung"] == 3
    assert out["answer"] == expected
    assert out["verified"] is True and out["fallback_answer"] is True
    assert records[0].answer == expected
