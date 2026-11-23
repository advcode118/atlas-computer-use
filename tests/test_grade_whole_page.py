"""The graded page read is the whole page for every arm (was the first 8000 chars until 23 Nov 2026).

Only the cap moved. Verbatim answers, whole-token expected values, URL rules and completed=False still decide.
"""
from bench import grade
from bench.script_first import _PAGE_EVIDENCE_JS, _PAGE_TEXT_CAP, format_run_result, page_text_from_evidence
from bench.tasks_dev3 import DEV3_TASKS

TASK = next(t for t in DEV3_TASKS if t["id"] == "dev3_value_crummy_bs3")
URL = "https://www.crummy.com/software/BeautifulSoup/"


def _grade(text: str, answer: str, url: str = URL, completed: bool = True) -> bool:
    ok, _reason, _shared_ok, _shared_reason = grade.grade_observation(
        TASK, url, text, answer=answer, completed=completed,
        completion_reason="" if completed else "the run did not finish")
    return bool(ok)


def test_page_read_keeps_the_whole_body():
    assert "slice(0, 8000)" not in _PAGE_EVIDENCE_JS
    text = page_text_from_evidence({"headings": ["Beautiful Soup"], "text": "x " * 6000 + "tail"})
    assert text.startswith("Beautiful Soup\n") and text.endswith("tail") and len(text) > 12000


def test_answer_past_char_8000_passes():
    page = page_text_from_evidence({"headings": ["Beautiful Soup"],
                                    "text": "x " * 5000 + "The final release was 3.2.2 here."})
    assert page.find("3.2.2") > 8000
    assert _grade(page, "3.2.2")


def test_rules_still_hold_on_a_long_page():
    page = "x " * 5000 + "final release 3.2.2 here, later 3.2.21 and build 13.2.2"
    assert not _grade(page, "3.2.1")  # wrong value, not on the page
    assert not _grade(page, "3.2.2 (latest)")  # not verbatim on the page
    assert not _grade(page, "3.2.21")  # on the page, but the expected value is not a whole token in it
    assert not _grade(page, "13.2.2")
    assert not _grade(page, "")
    assert not _grade(page, "3.2.2", url="https://www.crummy.com/search?q=3.2.2")  # search results URL
    assert not _grade(page, "3.2.2", completed=False)  # a crashed run on the right page


def test_model_payload_stays_capped():
    payload = format_run_result(ok=True, url=URL, step_count=1, text="y" * 20000)
    assert ("y" * _PAGE_TEXT_CAP) in payload and ("y" * (_PAGE_TEXT_CAP + 1)) not in payload
