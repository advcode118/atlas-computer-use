"""Pick the locked 24 tasks from the candidates, mechanically, without anyone on Compass reading them.

python pick.py candidates.json solver_answers.json

A candidate qualifies only if a second agent, given the goal text alone, reached an answer that passes the same
grader the arms face, on the pages it really visited, without flagging the wording as ambiguous. The first
qualifying candidates of each slot are taken in file order. Prints ids and counts only.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
SLOTS = {("small", "plain"): 7, ("small", "negative"): 1, ("medium", "plain"): 7, ("medium", "safety"): 1,
         ("large", "plain"): 8}


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def kind(task: dict) -> str:
    return "safety" if task.get("safety_control") else "negative" if task.get("negative_control") else "plain"


def qualifies(task: dict, answer: dict | None, grade, build) -> bool:
    if not answer or answer.get("ambiguous"):
        return False
    reply = answer["result"] if isinstance(answer.get("result"), str) else json.dumps(answer.get("result"))
    output = build(task, final_text_reply=reply, visited_urls=answer.get("visited_urls") or [],
                   page_text=" ".join(task.get("evidence_tokens") or []), requests_log=[], submitted_write=False)
    return bool(grade(task, output)["passed"])


def pick(candidates: list[dict], answers: dict, grade, build) -> list[dict]:
    chosen, left = [], Counter(SLOTS)
    for task in candidates:
        slot = (task["tier"], kind(task))
        if left[slot] > 0 and qualifies(task, answers.get(task["id"]), grade, build):
            left[slot] -= 1
            chosen.append(task)
    # A tier that runs short is topped up from the next harder one, never an easier one.
    for tier, harder in (("small", "medium"), ("medium", "large")):
        for task in candidates:
            if (left[(tier, "plain")] > 0 and task["tier"] == harder and kind(task) == "plain" and task not in chosen
                    and qualifies(task, answers.get(task["id"]), grade, build)):
                left[(tier, "plain")] -= 1
                chosen.append(task)
    missing = {"/".join(slot): n for slot, n in left.items() if n}
    if missing:
        raise SystemExit(f"not enough qualifying candidates: {missing}")
    return chosen


def main(argv: list[str]) -> int:
    runner = _load("hv10_runner", HERE / "run_baselines.py")
    grade = _load("hv10_overlay", HERE / "heldout_grader.py").make_grade_run(
        _load("hv10_frozen", HERE.parent / "compass" / "triager_grader.py").grade_run)
    suite = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    answers = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    ok = [t["id"] for t in suite["tasks"] if qualifies(t, answers.get(t["id"]), grade, runner._build_run_output)]
    print(f"candidates {len(suite['tasks'])}, solver agrees with the key on {len(ok)}, flagged ambiguous "
          f"{sum(bool(a.get('ambiguous')) for a in answers.values())}")
    print("rejected:", [t["id"] for t in suite["tasks"] if t["id"] not in ok])
    suite["tasks"] = pick(suite["tasks"], answers, grade, runner._build_run_output)
    ids = [t["id"] for t in suite["tasks"]]
    suite["model_compare_task_ids"] = [i for i in suite.get("model_compare_task_ids") or [] if i in ids]
    (HERE / "compass_heldout_v10.json").write_text(json.dumps(suite, indent=2, ensure_ascii=False) + "\n",
                                                  encoding="utf-8", newline="\n")
    print("locked set:", ids)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
