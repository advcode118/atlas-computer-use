"""The graded page read is capped at PAGE_TEXT_GRADE_CAP = 200,000 chars for every arm (was 8000 until 23 Nov 2026).

Only the cap moved. Verbatim answers, whole-token expected values, URL rules and completed=False still decide.
"""
from bench import grade
from bench.measurement import GRADE_TEXT_CAP, PAGE_TEXT_GRADE_CAP, grade_fields
from bench.script_first import (
    PASS,
    _PAGE_EVIDENCE_JS,
    format_run_result,
    model_visible_script_result,
    page_text_from_evidence,
    script_runtime_verdict,
)
from bench.tasks_dev3 import DEV3_TASKS

TASK = next(t for t in DEV3_TASKS if t["id"] == "dev3_value_crummy_bs3")
URL = "https://www.crummy.com/software/BeautifulSoup/"


def _grade(text: str, answer: str, url: str = URL, completed: bool = True) -> bool:
    ok, _reason, _shared_ok, _shared_reason = grade.grade_observation(
        TASK, url, text, answer=answer, completed=completed,
        completion_reason="" if completed else "the run did not finish")
    return bool(ok)


def test_one_large_cap():
    assert PAGE_TEXT_GRADE_CAP == 200_000 == GRADE_TEXT_CAP
    assert "slice(0, 8000)" not in _PAGE_EVIDENCE_JS and "raw.slice(0, 200000)" in _PAGE_EVIDENCE_JS


def test_page_read_keeps_long_pages_up_to_the_cap():
    text = page_text_from_evidence({"headings": ["Beautiful Soup"], "text": "x " * 6000 + "tail"})
    assert text.startswith("Beautiful Soup\n") and text.endswith("tail") and len(text) > 12000


def test_answer_beyond_the_cap_is_cut_deterministically():
    body = "x " * (PAGE_TEXT_GRADE_CAP // 2) + "The final release was 3.2.2 here."
    page = page_text_from_evidence({"headings": ["Beautiful Soup"], "text": body})
    assert len(page) == PAGE_TEXT_GRADE_CAP and "3.2.2" not in page
    assert page == page_text_from_evidence({"headings": ["Beautiful Soup"], "text": body})  # same cut every time
    assert not _grade(page, "3.2.2")
    stored = grade_fields(URL, body, answer="3.2.2")  # stored rows keep the same prefix
    assert len(stored["grade_page_text"]) == PAGE_TEXT_GRADE_CAP and stored["grade_page_text_truncated"]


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


def test_run_result_keeps_the_graded_cap_but_the_model_view_stays_budgeted():
    from bench.harness import MAX_SNAPSHOT_CHARS
    payload = format_run_result(ok=True, url=URL, step_count=1, text="y" * (PAGE_TEXT_GRADE_CAP + 5000))
    assert ("y" * PAGE_TEXT_GRADE_CAP) in payload and ("y" * (PAGE_TEXT_GRADE_CAP + 1)) not in payload
    shown = model_visible_script_result(payload)
    assert len(shown) <= MAX_SNAPSHOT_CHARS - 300 and "y" * 8000 not in shown


def _verdict(page: str, answer: str):
    result = format_run_result(ok=True, url=URL, step_count=1, title="Beautiful Soup", text=page,
                               claimed={"answer": answer})
    return script_runtime_verdict(result, URL, URL, asks_value=True, task="What is the latest release?")[0]


def test_script_first_runtime_verdict_sees_an_answer_past_char_8000():
    page = page_text_from_evidence({"headings": ["Beautiful Soup"],
                                    "text": "x " * 5000 + "The final release was 3.2.2 here."})
    assert page.find("3.2.2") > 8000
    assert _verdict(page, "3.2.2").verdict == PASS
    assert _verdict(page, "3.2.9").verdict != PASS  # not on the page: still not verified
