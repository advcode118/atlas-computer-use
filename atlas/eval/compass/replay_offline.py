"""Offline replay of a recorded Compass run (verified leaf receipts -> compute -> finish) through the current engine.
No network, no model calls. argv: atlas_dir results.jsonl task_id_prefix suite.json
Example: python eval/compass/replay_offline.py . eval/results/v6_ab_20261209/tipsol/compass.jsonl L1_ eval/compass_heldout_v6/compass_heldout_v6.json"""
import json, sys, warnings
warnings.filterwarnings("ignore")
sys.path.insert(0, sys.argv[1])
from atlas.compass import engine
from atlas.contract import decode_json_document_literals
rows = [json.loads(l) for l in open(sys.argv[2], encoding="utf-8")]
r = [r for r in rows if r.get("task_id", "").startswith(sys.argv[3]) and "run_output" in r and r.get("pass_index", 0) == 0][0]
suite = json.load(open(sys.argv[4], encoding="utf-8"))
goal = [t for t in suite["tasks"] if t["id"] == r["task_id"]][0]["goal"]
eng = engine.CompassEngine(); eng._goal_text = goal
tracker = engine.BudgetTracker(engine.Budgets())
traces = r["run_output"]["traces"]
for t in traces:
    if t["action_type"] == "run_step" and t["status"] == "ok":
        rc = t["receipt"]
        document_text = (rc.get("raw_contract") or {}).get("final_text") or rc.get("page_excerpt")
        decoded_output = decode_json_document_literals(rc.get("output"), document_text)
        if decoded_output != rc.get("output"):
            rc = dict(rc, output=decoded_output)
        eng.receipts.append(rc)
        eng.values[t["action_id"]] = {"status": "ok", "grounded": True, "receipt_origin": t["action_id"], "output": rc["output"]}
        la = engine.CompassAction(**{k: v for k, v in t["action"].items() if k in engine.CompassAction.__dataclass_fields__})
        eng._record_value_trace(la, status="ok", output=rc["output"], receipt=rc, grounded=True)
for t in traces:
    if t["action_type"] == "compute":
        a = engine.CompassAction.from_dict(t["action"]) if hasattr(engine.CompassAction, "from_dict") else engine.CompassAction(**{k: v for k, v in t["action"].items() if k in engine.CompassAction.__dataclass_fields__})
        eng._execute_non_run(a, tracker)
        v = eng.values.get(a.id, {})
        print("compute", a.id, v.get("status"), json.dumps(v.get("provenance"))[:300], json.dumps(v.get("output"))[:200])
    if t["action_type"] == "finish":
        a = engine.CompassAction(**{k: v for k, v in t["action"].items() if k in engine.CompassAction.__dataclass_fields__})
        res = eng._execute_terminal(a, allow_finish_repair=False)
        print("finish", a.id, getattr(res, "status", None), str(getattr(res, "reason", ""))[:200], json.dumps(getattr(res, "result", None))[:700])
