"""Bridge: the CU benchmark's dev3 set (40 public tasks) as Atlas tasks, graded by the CU harness's own grader.

The CU worktree is imported READ-ONLY (ATLAS_CU_ROOT, else the sibling cuo-tip3 checkout):
bytecode writing is switched off while its modules load, and every module the grader imports lazily is loaded up
front, so nothing is written into that tree. Only bench.tasks_dev3 / bench.probe / bench.script_first are used.
(bench.probe imports bench.tasks, which also defines the val3/heldout3 tasks; this module never touches them.)

How the CU grader decides (bench/probe.py grade_observation -> bench/script_first.py evidence_verdict, plus
deterministic_success = bench/judge.py check_url_contains). Inputs: final URL, page text, answer string.

* Every task: the final URL must be http(s), on markers.host (or a subdomain), contain url_contains (raw, URL-decoded
  or with _ - + folded to spaces), end with path_suffix when given, and must NOT be a search-results URL
  (path ending /search or /search.html, Special:Search, index.php?search=) nor hit a deny token (always "/search",
  plus per-task extras such as "q=", "search=", "search.htm").
* nav, search (no answer marker): the URL alone decides. The answer is not checked and page text is not needed.
* value, form, title, spa (end_markers.answer_in_text = expected_answer): additionally
    - the answer must be non-empty;
    - the WHOLE answer, case- and whitespace-folded, must be a substring of the final page text;
    - the expected answer must occur inside the answer at token boundaries ("3 bytes" passes for "3 bytes";
      "13 bytes" or "3.2.21" for "3.2.2" do not).
  So the answer has to be a verbatim piece of the final page that contains the expected value. Extra words pass
  only when that longer string is also on the page ("MEDIUMINT 3 bytes" fails if the page has them in separate
  table cells). Leaving the page after reading the value fails (wrong URL, or the value is not in the text).
* UNKNOWN (an evidence verdict when page text was not read, or the markers are not decisive) is never a pass.
* `completed=False` blocks a pass: we pass it when the last script raised or timed out, so a crashed run that
  happens to sit on the right page does not count.
* Page text is what the CU harness reads after a run: h1-h6 headings, then (main || body).innerText, capped at
  PAGE_TEXT_GRADE_CAP = 200,000 chars (atlas/baseline_runner.py PAGE_TEXT_JS + compose_page_text reproduce it; text
  longer than that is cut here too, so every arm is graded on the same prefix). Until 23 Nov 2026 the cap was 8000
  chars, which failed correct answers further down long pages; Tom approved the 200k cap for every arm at once (see
  plan/DECISIONS.md), and no other rule changed. Rows recorded before then hold at most 8000 chars, so re-grading
  them cannot see past that point.

grade(task, run) works on a baseline row (answer / final_url / final_text / run_error at top level) and on a map
row (run["last_run"] = {"answer", "final_url", "final_text", "error"}). If final_text is missing (None) on a task
that needs it, nothing is fetched: the result is {"pass": None, "verdict": "no_text"} (ungraded).
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from atlas.baseline_runner import PAGE_TEXT_GRADE_CAP
from atlas.sites import site_key

KINDS = ("nav", "value", "search", "form", "title", "spa")
_CU = {}


def cu_root() -> Path:
    """The read-only CU benchmark checkout: explicit environment first, then the conventional sibling checkout."""
    if os.environ.get("ATLAS_CU_ROOT"):
        return Path(os.environ["ATLAS_CU_ROOT"])
    return Path(__file__).resolve().parents[3] / "cuo-tip3"


def _cu() -> dict:
    """Import the CU grader read-only (no .pyc written into the CU tree)."""
    if _CU:
        return _CU
    root = cu_root()
    if not (root / "bench" / "probe.py").exists():
        raise FileNotFoundError(f"CU benchmark not found at {root} (set ATLAS_CU_ROOT)")
    old = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        if str(root) not in sys.path:
            sys.path.insert(0, str(root))  # prepend: must beat a 'bench' package in this repo's own tree
        for name in [n for n in sys.modules if n == "bench" or n.startswith("bench.")]:
            mod_file = str(getattr(sys.modules[name], "__file__", "") or "")
            if not mod_file.startswith(str(root)):
                del sys.modules[name]  # a different repo's 'bench' got imported first; re-resolve under root
        import bench.probe as probe
        import bench.script_first as script_first  # grade_observation imports it lazily; load it now, bytecode-free
        from bench.tasks import ANSWER_FORMAT
        from bench.tasks_dev3 import DEV3_TASKS
    finally:
        sys.dont_write_bytecode = old
    if not Path(probe.__file__).resolve().is_relative_to(root.resolve()):
        raise ImportError(f"'bench' resolved to {probe.__file__}, not the CU tree {root}")
    _CU.update(probe=probe, script_first=script_first, tasks=DEV3_TASKS, answer_format=ANSWER_FORMAT)
    return _CU


def kind_of(task_id: str) -> str:
    k = task_id.split("_")[1]
    assert k in KINDS, task_id
    return k


def load_tasks(ids=None) -> list[dict]:
    """Atlas task dicts. ids: None/"all" or an iterable of ids (or kinds, e.g. "form")."""
    cu = _cu()
    out = []
    for t in cu["tasks"]:
        out.append({"id": t["id"], "site": site_key(t["start_url"]), "start_url": t["start_url"],
                    "task": t["description"], "kind": kind_of(t["id"]), "answer_format": cu["answer_format"],
                    "cu_task": t})
    if ids and ids != "all":
        want = set(ids.split(",") if isinstance(ids, str) else ids)
        out = [t for t in out if t["id"] in want or t["kind"] in want]
    return out


def needs_answer(task: dict) -> bool:
    return bool((task["cu_task"].get("end_markers") or {}).get("answer_in_text"))


def observation(run: dict) -> dict:
    """answer / final_url / final_text / error of the last executed script, for baseline and map rows alike."""
    lr = run.get("last_run") or {}

    def pick(key, last_run_key=None):
        return run[key] if run.get(key) is not None else lr.get(last_run_key or key)

    ans = run.get("answer") if run.get("answer") not in (None, "") else lr.get("answer")
    err = run["run_error"] if "run_error" in run else lr.get("error")
    ran = bool(run.get("scripts") or lr or run.get("final_url"))
    return {"answer": "" if ans is None else str(ans).strip(), "final_url": pick("final_url") or "",
            "final_text": pick("final_text"), "error": err if ran else (err or "no script ran"), "ran": ran}


def grade(task: dict, run: dict) -> dict:
    cu = _cu()
    obs = observation(run)
    text = obs["final_text"]
    base = {"answer": obs["answer"], "final_url": obs["final_url"], "needs_answer": needs_answer(task)}
    if text is None and base["needs_answer"] and obs["ran"]:
        return {**base, "pass": None, "verdict": "no_text", "reason": "no final_text in the run; not graded"}
    text = (text or "")[:PAGE_TEXT_GRADE_CAP]
    completed = obs["error"] is None
    ok, reason, shared_ok, shared_reason = cu["probe"].grade_observation(
        task["cu_task"], obs["final_url"], text, answer=obs["answer"], completed=completed,
        completion_reason=f"the run did not finish: {str(obs['error'])[:200]}" if not completed else "")
    ev = cu["script_first"].evidence_verdict(task["cu_task"]["end_markers"],
                                             cu["script_first"].PageEvidence(url=obs["final_url"], text=text),
                                             cu["script_first"].ClaimedEvidence(answer=obs["answer"]))
    return {**base, "pass": bool(ok), "verdict": "PASS" if ok else ev.verdict if ev.verdict != "PASS" else "FAIL",
            "reason": reason, "shared_ok": shared_ok, "completed": completed}


# Baseline rules for this set. Same as atlas.baseline.SYSTEM except: the final page is graded (so say where to end),
# demo forms may be submitted (that's the task), and the CU harness's shared answer-format line is included.
def baseline_system() -> str:
    from atlas.baseline import SYSTEM
    s = SYSTEM.replace("- Follow links / pagination / search as needed. Never submit forms that create, buy or change anything.",
                       "- Follow links / pagination / search as needed. These are public demo and documentation sites: fill and "
                       "submit a form only when the task asks for it. Never sign in.")
    assert s != SYSTEM
    return s + ("\n- The page the browser is on when run() returns is graded together with your answer. End on the page "
                "the task asks for (never on search results). If the task only asks to open a page, return that page's "
                "main heading. If it asks for a value, stay on the page where the value is shown.\n- "
                + _cu()["answer_format"])
