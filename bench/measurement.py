"""Post-run row fields shared by all probe arms."""

WALL_CLOCK_VERSION = 2
# One cap for graded page text, shared by every arm's page read, the grader and stored rows (Tom, 23 Nov 2026).
# Large enough for any real docs page seen so far; it only bounds a genuinely huge page. Atlas mirrors it in
# atlas/atlas/baseline_runner.py, rt.py and compiled.py (tests check they match).
PAGE_TEXT_GRADE_CAP = 200_000
GRADE_TEXT_CAP = PAGE_TEXT_GRADE_CAP


def measurement_fields(*, browser_launch_ms: float = 0.0, grade_read_ms: float = 0.0) -> dict:
    return {
        "wall_clock_version": WALL_CLOCK_VERSION,
        "browser_launch_ms": browser_launch_ms,
        "grade_read_ms": grade_read_ms,
    }


def grade_fields(url: str = "", text: str = "", selector_text: str = "", answer: str = "") -> dict:
    return {
        "grade_url": url,
        "grade_page_text": text[:GRADE_TEXT_CAP],
        "grade_page_text_truncated": len(text) > GRADE_TEXT_CAP,
        "grade_selector_text": selector_text,
        "claimed_answer": answer,
    }
