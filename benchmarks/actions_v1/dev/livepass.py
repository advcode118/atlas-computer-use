"""Run a RETIRED set with Compass only, to check accuracy after a change. Tuning data, never a result. Costs money.

    python benchmarks/actions_v1/dev/livepass.py <out_dir> "<family,family or empty for all>" <set number>

Prints one line per task (grade, time, source, model calls, cost, role, steps) and every route that was learned.
"""
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT), str(ROOT / "atlas")]
from benchmarks.actions_v1.run import LEDGER, grade  # noqa: E402
from compass.engine import Compass  # noqa: E402
from compass.spend import SpendLedger  # noqa: E402

out, want, number = Path(sys.argv[1]), [w for w in sys.argv[2].split(",") if w], sys.argv[3]
tasks = json.loads((ROOT / f"benchmarks/actions_v1/tasks_v{number}.json").read_text(encoding="utf-8"))["blind"]
ledger = SpendLedger(LEDGER, cap_usd=100.0)
out.mkdir(parents=True, exist_ok=True)


def family(name: str) -> list[str]:
    lines, db = [], out / f"{name}.sqlite"
    db.unlink(missing_ok=True)
    eng = Compass(db_path=db, ledger=ledger)
    for t in [x for x in tasks if x["family"] == name]:
        r = eng.act(t["task"], t["start_url"], commit_approved=True, max_time_s=120)
        tr = r.metadata.get("trace") or {}
        steps = " ; ".join(f"{s['verb']}:{str((s.get('target') or {}).get('name') or '')[:20]}:{s.get('check')}:{s.get('ms')}:{s.get('how')}"
                           for s in tr.get("steps") or [])
        lines.append(f"## {t['id']} {grade(r.answer, t['expected'], r.status)} {r.elapsed_s:.1f}s {r.source} calls={r.model_calls} "
                     f"usd={r.usd:.4f} {t['role']} {tr.get('failure')} {str(r.answer)[:60]!r} want {t['expected']!r} | {steps}")
    for (body,) in eng.store._conn.execute("select body_json from action_skills order by saved_at"):
        s = json.loads(body)
        lines.append(f"   SKILL {s['summary'][:110]} | ANSWER {json.dumps(s['answer'], ensure_ascii=False)} | STEPS " + json.dumps(
            [[x["verb"], x.get("value"), x.get("target"), x.get("after")] for x in s["steps"]], ensure_ascii=False))
    eng.close()
    return lines


names = [f for f in sorted({t["family"] for t in tasks}) if not want or any(w in f for w in want)]
with ThreadPoolExecutor(3) as pool:  # more than 3 browsers at once makes the times useless
    for lines in pool.map(family, names):
        print("\n".join(lines), flush=True)
