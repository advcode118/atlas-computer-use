"""Two versions of Compass on one task set, run old, new, new, old: `python -m benchmarks.agent_v1.compare reuse3 [families left out]`.

Reads the folders `<prefix>_old1...`, `<prefix>_new1...` and so on. Also grades every answer that Compass itself gave in `act_start`:
`grade()` sees only the model's last word, which may have put a wrong one right."""
from __future__ import annotations

import json
import random
import re
import statistics as st
import sys
from pathlib import Path

RESULTS = Path(__file__).parent / "results"
KINDS = ("answered", "ahead", "offered", "stopped", "none")


def first_json(text: str) -> dict:
    try:
        got = json.JSONDecoder().raw_decode(text.lstrip())[0]
    except ValueError:
        return {}
    return got if isinstance(got, dict) else {}


def kind(log: list[dict]) -> str:
    """What came back from the first call of a task."""
    out = first_json(log[0]["text"]) if log else {}
    return ("answered" if out.get("status") in ("verified", "likely") else "ahead" if "saved_steps" in out else "offered" if "saved_routes" in out
            else "stopped" if "saved route" in str(out.get("hint")) else "none")


def is_right(said: str, expected: str) -> bool:
    """Is a page's own answer ("0.30199", "1534 km") the expected one, as exact as that is written?"""
    said = said.replace(",", "")
    if not re.fullmatch(r"\d+(?:\.\d+)?", expected):
        return expected.casefold() in said.casefold()
    places = len(expected.partition(".")[2])
    return any(abs(float(x) - float(expected)) <= 0.5001 * 10 ** -places for x in re.findall(r"\d+(?:\.\d+)?", said))


def told(log: list[dict]) -> list[tuple[str, str]]:
    """The answers Compass gave by itself in this task, with how sure it said it was."""
    out = []
    for call in log:
        if call["tool"] == "act_start":
            got = first_json(call["text"])
            saved = got.get("saved_steps") or {}
            if got.get("status") in ("verified", "likely") and got.get("answer"):
                out.append((got["status"], str(got["answer"])))
            elif saved.get("its_answer"):
                out.append(("its_answer", str(saved["its_answer"])))
    return out


def main(prefix: str, left_out: set[str]) -> None:
    rows: dict[tuple[str, int, str], dict] = {}
    for folder in sorted(RESULTS.glob(f"{prefix}_*")):
        if not (m := re.match(re.escape(prefix) + r"_(old|new)(\d)_", folder.name)):
            continue
        for line in (folder / "rows.jsonl").read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            if row["family"] not in left_out:
                row["log"] = json.loads((folder / "logs" / f"{row['id']}.json").read_text(encoding="utf-8"))
                rows[m[1], int(m[2]), row["id"]] = row
    p90 = lambda x: sorted(x)[max(0, -(-9 * len(x) // 10) - 1)]  # noqa: E731
    parts = {"all": lambda r: True, "first": lambda r: r["role"] == "learn", "repeats": lambda r: r["role"] != "learn",
             "ordinary": lambda r: r["role"] not in ("learn", "other"), "look-alike": lambda r: r["role"] == "other"}
    for name, fits in parts.items():
        for arm in ("old", "new"):
            x = [r for (a, _, _), r in rows.items() if a == arm and fits(r)]
            if x:
                kinds = {k: sum(kind(r["log"]) == k for r in x) for k in KINDS}
                print(f"{name:10} {arm} n={len(x)} right {sum(r['grade'] == 'correct' for r in x)} wrong {sum(r['grade'] == 'wrong' for r in x)} | {st.mean(r['s'] for r in x):.2f} s, "
                      f"median {st.median(r['s'] for r in x):.2f}, p90 {p90([r['s'] for r in x]):.1f} | ${st.mean(r['usd'] for r in x):.5f} | one call {sum(int(r['tool_calls']) == 1 for r in x)} | "
                      f"saved steps used {kinds['answered'] + kinds['ahead']} {kinds}")
    # where every first visit took steps there is something to save; elsewhere the first page answers the task
    stepped = {f for f in {r["family"] for r in rows.values()} if all(int(r["tool_calls"]) > 1 for r in rows.values() if r["family"] == f and r["role"] == "learn")}
    print("first visits always took steps:", ", ".join(sorted(stepped)))
    for name in ("repeats", "ordinary"):
        for arm in ("old", "new"):
            x = [r for (a, _, _), r in rows.items() if a == arm and r["family"] in stepped and parts[name](r)]
            if x:
                print(f"  there, {name} {arm} n={len(x)}: one call {sum(int(r['tool_calls']) == 1 for r in x)}, answered by a saved route {sum(kind(r['log']) == 'answered' for r in x)}, {st.mean(r['s'] for r in x):.2f} s, ${st.mean(r['usd'] for r in x):.5f}")
    for (arm, n, i), r in sorted(rows.items()):
        if r["grade"] != "correct":
            print("NOT RIGHT", arm, n, i, kind(r["log"]), "expected", r["expected"], "got", str(r["answer"])[:100], r.get("error") or "")
    for arm in ("old", "new"):
        given = [(n, i, how, said, r["expected"]) for (a, n, i), r in sorted(rows.items()) if a == arm for how, said in told(r["log"])]
        wrong = [x for x in given if not is_right(x[3], x[4])]
        print(f"Compass's own answers, {arm}: {len(given)}, wrong {len(wrong)}", *(f"  {n} {i} {how}: {said[:60]} for {want}" for n, i, how, said, want in wrong), sep="\n")
    for key, label in (("s", "time"), ("usd", "cost")):
        both = sorted({i for (_, _, i), r in rows.items() if r["role"] != "learn"})
        of = lambda arm, i: [r[key] for (a, _, j), r in rows.items() if (a, j) == (arm, i)]  # noqa: B023, E731
        diff = [st.mean(of("new", i)) - st.mean(of("old", i)) for i in both if of("new", i) and of("old", i)]
        boot = sorted(st.mean(random.Random(k).choices(diff, k=len(diff))) for k in range(4000))
        print(f"{label}, new minus old, per repeat: {st.mean(diff):.5f}, 95% {boot[100]:.5f} to {boot[3899]:.5f}")


if __name__ == "__main__":
    main(sys.argv[1], set(sys.argv[2].split(",")) if len(sys.argv) > 2 else set())
