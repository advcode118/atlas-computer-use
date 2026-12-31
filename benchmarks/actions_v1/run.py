"""Paired action benchmark: python benchmarks/actions_v1/run.py <label> --set dev|blind --arm compass|browser_use

Each family runs in order on one fresh Compass store: learn, exact repeat, then same-shaped or reworded tasks. Browser
Use runs every task cold. Every row keeps its trace (Compass) and, when not right, a failure class:
first_step / mid / late / misunderstanding / external / safety_stop. ``--cap`` stops starting new tasks past that spend.
"""
from __future__ import annotations

import argparse
import json
import re
import statistics as st
import sys
import tempfile
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "atlas")]

from benchmarks.actions_v1 import page_time  # noqa: E402
from benchmarks.actions_v1.fixture import ShopFixture  # noqa: E402
from benchmarks.integrity import nearest_rank_percentile, preflight_check  # noqa: E402
from benchmarks.reproducibility import collect_reproducibility_metadata, hash_evidence_files, write_run_metadata  # noqa: E402
from compass.actions import classify_failure  # noqa: E402
from compass.browser_use import run_browser_use_sync  # noqa: E402
from compass.diagnostics import aggregate_diagnostics, build_diagnostics, regrade_diagnostics  # noqa: E402
from compass.engine import Compass  # noqa: E402
from compass.spend import SpendLedger, is_nebius  # noqa: E402

LEDGER = Path.home() / ".cu-optimisation" / "openai-spend-compass-v1.json"
NEBIUS_LEDGER = Path.home() / ".cu-optimisation" / "nebius-spend.json"  # its own money: never counted against the OpenAI cap
NEBIUS_CAP_USD = 50.0  # Alex, 31 Dec 2026: $50 in all, $8.53 of it already spent
LEDGER_CAP = 142.1  # USD; Alex, 31 Dec 2026
TASKS = Path(__file__).with_name("tasks.json")
LOCK = threading.Lock()
SPENT = [0.0]


def _norm(s: object) -> str:
    s = unicodedata.normalize("NFKC", str(s or "")).casefold()
    s = re.sub(r"[\u2018\u2019`]", "'", s)
    s = re.sub(r"[\u201c\u201d]", '"', s)
    return re.sub(r"\s+", " ", s).strip(" .\"'")


def grade(answer: object, expected: str, status: str) -> str:
    if answer is None or not str(answer).strip() or status in ("unsure", "approval_required", "error"):
        return "unsure"
    a, e = _norm(answer), _norm(expected)
    if re.fullmatch(r"[$£€]?\d+(?:\.\d+)?", e):
        want = float(re.sub(r"[^\d.]", "", e))
        nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", a.replace(",", ""))]
        return "correct" if want in nums and len(a) <= 200 else "wrong"
    i = a.find(e)
    if i < 0:
        return "wrong"
    before = a[i - 1] if i > 0 else " "
    after = a[i + len(e)] if i + len(e) < len(a) else " "
    if before.isalnum() or after.isalnum() or len(a) > 300:
        return "wrong"
    return "correct"


def family_run(tasks: list[dict], arm: str, outdir: Path, ledger: SpendLedger, cap: float, model: str = "gpt-6.2-sol") -> list[dict]:
    rows = []
    fixture = ShopFixture() if any("{FIXTURE}" in t["task"] for t in tasks) else None
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        eng = Compass(db_path=Path(td) / "c.sqlite", ledger=ledger, model=model) if arm == "compass" else None
        for t in tasks:
            task, url = t["task"], t["start_url"]
            if fixture:
                task, url = task.replace("{FIXTURE}", fixture.url), url.replace("{FIXTURE}", fixture.url)
            with LOCK:
                if SPENT[0] >= cap:
                    print(f"cap ${cap} reached; skipping {t['id']}", flush=True)
                    break
            row = {"id": t["id"], "family": t["family"], "role": t["role"], "arm": arm, "expected": t["expected"]}
            watch, begun = page_time.PageTime(), time.monotonic()
            page_time.NOW.set(watch)
            trace: dict = {}
            engine_diag = None
            if arm == "compass":
                r = eng.act(task, url, commit_approved=True, max_time_s=180, trace_dir=outdir / "traces")
                trace = r.metadata.get("trace") or {}
                engine_diag = r.metadata.get("diagnostics")
                row.update(answer=r.answer, status=r.status, source=r.source, s=round(r.elapsed_s, 2), usd=round(r.usd, 5),
                           calls=r.model_calls, reused=r.reused, learned=r.learned, reason=r.reason,
                           trace_id=trace.get("run_id"), mode=trace.get("mode"), failed_at=trace.get("failed_at"),
                           failure=trace.get("failure"), steps_ok=trace.get("steps_ok"),
                           planned=trace.get("planned_steps") or len(trace.get("steps") or []),
                           replay_failed=r.metadata.get("replay_failed"), route=r.metadata.get("route"),
                           diagnostics=engine_diag)
            else:
                b = run_browser_use_sync(task, url, model=model, effort="medium", ledger=ledger, max_steps=30,
                                         timeout_s=180, headless=True, tag="actions_v1_bu")
                row.update(answer=b.answer, status="completed" if b.ok else "unsure", source=arm, s=round(b.elapsed_s, 2),
                           usd=round(b.usd, 5), calls=b.model_calls, reused=False, learned=False, reason=b.error,
                           steps=b.steps, final_url=b.final_url)
            row.update(watch.result(begun, begun + row["s"]))
            row["grade"] = grade(row["answer"], t["expected"], row["status"])
            if row["grade"] != "correct" and arm == "compass":
                row["failure_class"] = classify_failure({"failure": row.get("failure"), "failed_at": row.get("failed_at"),
                                                         "planned_steps": row.get("planned"), "steps": [],
                                                         "outcome": "done" if row["status"] == "verified" else ""},
                                                        graded=row["grade"])
            if arm == "compass":
                # Preserve measured stage timings from CompassResult.metadata["diagnostics"]/trace when applying external grade.
                row["diagnostics"] = regrade_diagnostics(
                    engine_diag,
                    grade=row["grade"],
                    status=str(row.get("status") or ""),
                    source=str(row.get("source") or ""),
                    reason=str(row.get("reason") or ""),
                    metadata=row,
                    trace=trace,
                    elapsed_s=float(row.get("s") or 0.0),
                )
            elif row["grade"] != "correct":
                row["diagnostics"] = build_diagnostics(
                    status=str(row.get("status") or ""),
                    source=str(row.get("source") or ""),
                    reason=str(row.get("reason") or ""),
                    elapsed_s=float(row.get("s") or 0.0),
                    metadata=row,
                    grade=row["grade"],
                )
            rows.append(row)
            with LOCK:
                SPENT[0] += row["usd"]
                with (outdir / "rows.jsonl").open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
                print(f"{row['id']:28s} {row['grade']:8s} {row['s']:6.1f}s ${row['usd']:.4f} {row['source']} "
                      f"{repr(row['answer'])[:60]}", flush=True)
        if eng is not None:
            eng.close()
    if fixture:
        (outdir / f"fixture_{tasks[0]['family']}.json").write_text(fixture.state(), encoding="utf-8")
        fixture.close()
    return rows


def _line(name: str, xs: list[dict]) -> str:
    if not xs:
        return f"{name:12s} n=0"
    s = sorted(float(x["s"]) for x in xs)
    return (f"{name:12s} n={len(xs):3d} right={sum(x['grade'] == 'correct' for x in xs):3d} wrong={sum(x['grade'] == 'wrong' for x in xs):2d} "
            f"unsure={sum(x['grade'] == 'unsure' for x in xs):2d} mean={st.mean(s):6.2f}s med={st.median(s):6.2f}s "
            f"p90={nearest_rank_percentile(s, 0.90):6.2f}s ${sum(x['usd'] for x in xs):.4f} calls={sum(x.get('calls') or 0 for x in xs)}")


def report(rows: list[dict]) -> str:
    out = [_line("all", rows), _line("first visit", [x for x in rows if x["role"] == "learn"]),
           _line("repeats", [x for x in rows if x["role"] not in ("learn", "related")]),
           _line("exact", [x for x in rows if x["role"] == "exact"]),
           _line("same shape", [x for x in rows if x["role"] == "sibling"]),
           _line("reworded", [x for x in rows if x["role"] == "reworded"]),
           _line("related", [x for x in rows if x["role"] == "related"])]  # a new task on a site seen earlier: not a repeat
    if all("page_alone_s" in x for x in rows) and rows:
        for name, xs in (("first visit", [x for x in rows if x["role"] == "learn"]), ("repeats", [x for x in rows if x["role"] not in ("learn", "related")])):
            if xs:
                out.append(f"{name}: mean {st.mean(x['page_alone_s'] for x in xs):.2f}s of loading pages ({st.mean(x['pages'] for x in xs):.1f} pages), "
                           f"{st.mean(x['s'] - x['page_alone_s'] for x in xs):.2f}s without it")
    classes: dict[str, int] = {}
    for x in rows:
        if x.get("failure_class"):
            classes[x["failure_class"]] = classes.get(x["failure_class"], 0) + 1
    if classes:
        out.append("failure classes: " + ", ".join(f"{k}={v}" for k, v in sorted(classes.items())))
    diag = aggregate_diagnostics(rows)
    if diag["failure_categories"]:
        out.append("failure categories: " + ", ".join(f"{k}={v}" for k, v in sorted(diag["failure_categories"].items())))
    for x in rows:
        if x["grade"] != "correct":
            out.append(f"  {x['id']} {x['grade']} {x['source']} class={x.get('failure_class', '-')} failure={x.get('failure', '-')} "
                       f"at={x.get('failed_at')} {repr(x['answer'])[:70]} | want {x['expected'][:50]} | {str(x.get('reason') or '')[:90]}")
    return "\n".join(out)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("label")
    ap.add_argument("--set", default="dev", choices=["dev", "blind"])
    ap.add_argument("--arm", default="compass", choices=["compass", "browser_use"])
    ap.add_argument("--families", default="")
    ap.add_argument("--model", default="gpt-6.2-sol", help="an OpenAI model, or maker/model for one served by Nebius")
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--cap", type=float, default=2.0, help="stop starting tasks once this run has spent this much (USD)")
    ap.add_argument("--tasks", default=str(TASKS), help="task file (tasks.json, or tasks_v2.json for the second blind set)")
    a = ap.parse_args()
    ledger_path, ledger_cap = (NEBIUS_LEDGER, NEBIUS_CAP_USD) if is_nebius(a.model) else (LEDGER, LEDGER_CAP)
    page_time.install()
    tasks = json.loads(Path(a.tasks).read_text(encoding="utf-8"))[a.set]
    by: dict[str, list[dict]] = {}
    for t in tasks:
        if not a.families or t["family"] in a.families.split(","):
            by.setdefault(t["family"], []).append(t)
    outdir = ROOT / "benchmarks" / "actions_v1" / "results" / f"{a.label}_{a.arm}_{time.strftime('%m%d_%H%M%S')}"
    (outdir / "traces").mkdir(parents=True, exist_ok=True)
    preflight_check(
        tasks_path=a.tasks,
        outdir=outdir,
        ledger_path=ledger_path,
        cap_usd=ledger_cap,
        model=a.model,
        require_api_key=True,
        require_browser=True,
        require_browser_use=(a.arm == "browser_use"),
        strict=True,
    )
    arm_effort = "low" if a.arm == "compass" else "medium"
    arm_budgets = (
        {"cap_usd": a.cap, "timeout_s": 180, "max_turns": 12}
        if a.arm == "compass"
        else {"cap_usd": a.cap, "timeout_s": 180, "max_steps": 30}
    )
    repro = collect_reproducibility_metadata(
        repo_root=ROOT,
        benchmark="actions_v1",
        model=a.model,
        effort=arm_effort,
        workload_path=a.tasks,
        grader_path=__file__,
        configuration={"label": a.label, "set": a.set, "arm": a.arm, "families": a.families, "workers": a.workers},
        execution_budgets=arm_budgets,
        evidence_dir=outdir / "traces",
        detect_browser=True,
    )
    repro["expected_task_count"] = sum(len(ts) for ts in by.values())
    write_run_metadata(outdir / "metadata.json", repro)
    led = SpendLedger(ledger_path, cap_usd=ledger_cap)
    with ThreadPoolExecutor(a.workers) as ex:
        rows = [r for rs in ex.map(lambda ts: family_run(ts, a.arm, outdir, led, a.cap, a.model), by.values()) for r in rs]
    repro["evidence_hashes"] = hash_evidence_files(
        outdir / "traces", extra_files=[outdir / "rows.jsonl"], base_dir=outdir
    )
    repro["completed_rows"] = len(rows)
    repro["spent_usd"] = round(SPENT[0], 6)
    write_run_metadata(outdir / "metadata.json", repro)
    text = report(rows)
    (outdir / "report.txt").write_text(text + "\n", encoding="utf-8")
    print(text)
    print(f"spent this run: ${SPENT[0]:.4f}; results in {outdir}")
