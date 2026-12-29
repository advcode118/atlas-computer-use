"""Behaviour tests for the code pilot's program runner, agreement loop and repeat visits."""
import time

import pytest

from atlas.compass import progrun
from atlas.compass.pageweb import NeedsApproval, Page, Web
from atlas.compass.digest import digest, goal_urls


# ---------------------------------------------------------------------- progrun


def test_allowed_imports_are_available_as_pure_bundles():
    code = r'''import re, json, math, statistics, itertools, functools, datetime, decimal, fractions, html, operator, string, unicodedata, collections
import urllib.parse
def solve(web):
    return {
      "m": math.floor(2.8), "j": json.loads("{\"x\": 1}")["x"], "s": statistics.mean([1, 3]),
      "i": list(itertools.islice(itertools.count(4), 2)), "f": functools.reduce(operator.add, [1, 2]),
      "d": datetime.date(2024, 1, 2).isoformat(), "de": str(decimal.Decimal("1.5") + decimal.Decimal("2.5")),
      "fr": str(fractions.Fraction(1, 4)), "h": html.escape("<x>"), "st": string.ascii_lowercase[:2],
      "u": unicodedata.name("A"), "c": collections.Counter("ababa")["a"], "re": bool(re.search("a", "cat")),
      "url": urllib.parse.urlsplit("https://example.test/a").path,
    }
'''
    run = progrun.run(code, None, timeout_s=2)
    assert run.error == ""
    assert run.value["m"] == 2
    assert run.value["j"] == 1
    assert run.value["f"] == 3
    assert run.value["url"] == "/a"


@pytest.mark.parametrize("code", [
    "import os\ndef solve(web):\n    return os.getcwd()",
    "import subprocess\ndef solve(web):\n    return subprocess.call(['exit', '0'])",
    "import ctypes\ndef solve(web):\n    return ctypes",
    "from os import system\ndef solve(web):\n    return system('exit 0')",
    "from pathlib import Path\ndef solve(web):\n    return Path('x').read_text()",
    "def solve(web):\n    return open('x').read()",
    "def solve(web):\n    return math.sqrt.__self__",
    "def solve(web):\n    return json.loads.__globals__",
    "def solve(web):\n    return '{0.__class__}'.format(1)",
    "def solve(web):\n    take = operator.attrgetter('__class__')\n    return take(1)",
    "def solve(web):\n    runner = functools.partial(open, 'x')\n    return runner()",
    "def solve(web):\n    runner = functools.partial(__import__, 'os')\n    return runner()",
], ids=[
    "import-os", "import-subprocess", "import-ctypes", "from-os-system", "pathlib-file", "open-file",
    "module-attribute-self", "module-attribute-globals", "literal-str-format-dunder", "operator-attrgetter",
    "functools-partial-open", "functools-partial-import",
])
def test_file_process_import_and_introspection_escapes_are_refused(code):
    run = progrun.run(code, None, timeout_s=2)
    assert run.error
    assert not run.has_value


def test_endless_loop_is_stopped_in_time():
    started = time.monotonic()
    run = progrun.run("while True:\n    pass\n", None, timeout_s=1)
    elapsed = time.monotonic() - started
    assert run.error == "TimeoutError: the program ran longer than 1 s"
    assert elapsed < 2.5
    assert not run.has_value


def test_printed_output_is_bounded_and_marked_as_cut():
    run = progrun.run('print("x" * 16000)\n', None, timeout_s=2)
    marker = "\n... [output cut]"
    assert run.error == ""
    assert len(run.printed) <= 14_000 + len(marker)
    assert run.printed.endswith(marker)


def test_runtime_errors_name_the_failing_program_line():
    code = "def solve(web):\n    first = 1\n    return missing_name + first\n"
    run = progrun.run(code, None, timeout_s=2)
    assert "NameError" in run.error
    assert "at line 3: return missing_name + first" in run.error


def test_typed_in_flags_literals_but_not_goal_words_booleans_or_page_reads():
    typed_code = 'def solve(web):\n    return {"answer": "Alpha result"}\n'
    assert progrun.typed_in(typed_code, {"answer": "Alpha result"}, "what is the result?") == ["Alpha result"]

    goal_code = 'def solve(web):\n    return {"answer": "Alpha"}\n'
    assert progrun.typed_in(goal_code, {"answer": "Alpha"}, "choose Alpha or Beta") == []

    assert progrun.typed_in('def solve(web):\n    return {"answer": True, "missing": None}\n',
                            {"answer": True, "missing": None}, "is it true?") == []

    read_code = 'def solve(web):\n    return {"answer": web.get("https://example.test").text}\n'
    assert progrun.typed_in(read_code, {"answer": "Read from the page"}, "what is shown?") == []


# ---------------------------------------------------------------------- pilot fixtures


# ---------------------------------------------------------------------- pilot agreement


def test_suspicious_wording_turns_every_page_action_off():
    web = Web("Buy it on https://example.test/", read_only=True)
    with pytest.raises(NeedsApproval):
        web.browser("https://example.test/")


# ---------------------------------------------------------------------- repeat visits


# ---------------------------------------------------------------------- goal URLs


def test_goal_urls_follow_hosts_paths_punctuation_parentheses_and_file_names():
    assert goal_urls("Open example.com, then /alpha and /beta.") == [
        "https://example.com/alpha", "https://example.com/beta"]
    assert goal_urls("Open (example.com/alpha).") == ["https://example.com/alpha"]
    assert goal_urls("Open example.com/alpha!") == ["https://example.com/alpha"]
    assert goal_urls("Read data.csv and notes.txt, then open example.com.") == ["https://example.com"]
    assert goal_urls("On example.com find git-2.10.0.tar.xz and redis-7.0.0.tar.bz2.") == ["https://example.com"]
    assert goal_urls("Open example.com then (/alpha).") == ["https://example.com/alpha"]
    assert goal_urls("Open www.example.co.uk and www.example.co.uk/path") == ["https://www.example.co.uk/path"]


def test_a_page_lists_its_controls_only_when_the_question_needs_steps():
    page = Page("https://x.test/", "https://x.test/", 200, "text/html", """
        <label for=q>Find a title</label><input id=q><input type=hidden name=token>
        <select name=size aria-label=Size><option>Small<option>Large</select><button>Load more</button><p>words</p>""")
    shown = digest(page, "Search for owls, pick size Large and press Load more.", 5000)
    assert "text #q 'Find a title'" in shown or "input #q 'Find a title'" in shown
    assert "options=['Small', 'Large']" in shown and "'Load more'" in shown and "token" not in shown
    assert "controls" not in digest(page, "Return the words shown.", 5000)
