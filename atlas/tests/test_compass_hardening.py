from atlas.contract import ExecutionReceipt
from atlas.compass.engine import triage


def receipt(spec, output=None, evidence=None):
    return ExecutionReceipt(task_id=spec.id, site=(spec.site or "") + ("#" + spec.auth_state if getattr(spec, "auth_state", None) and getattr(spec, "auth_state", None) != "anon" else ""), task_kind=spec.task_kind,
        effect_class=spec.effect_class, status="ok", verified=True, output=output,
        output_type="dict" if isinstance(output, dict) else "str", final_url=spec.start_url,
        session_id=spec.session_id,
        final_text=str(output), evidence=dict(evidence or {}))


def planner(responses):
    state={"i":0}
    def complete(model,system,prompt,json_schema=None,timeout_s=180):
        x=responses[min(state["i"],len(responses)-1)]
        state["i"]+=1
        return {"json":x,"text":"","usd":0.0,"latency_s":0.0}
    complete.state=state
    return complete


def read(i="read", task="read"):
    return {"type":"run_step","id":i,"task":task,"site":"one.test","start_url":"http://one.test/"}


def label_plan(expression):
    return {"actions":[
        read("left","read Alpha"),read("right","read Beta"),
        {"type":"compute","id":"calc","expression":expression,"inputs":{"x":"@left.output.n","y":"@right.output.n"}},
        {"type":"finish","id":"done","result":{"winner_category":"@calc"},"sources":["calc"]}]}


def test_goal_label_conditional_completes_and_leaf_held_spend_is_telemetry():
    def solve(spec, model, **kwargs):
        return receipt(spec, {"name": "Alpha" if spec.id == "left" else "Beta", "n": 2 if spec.id == "left" else 1}, {"usd_held":0.25} if spec.id == "left" else None)
    result=triage("which wins, Alpha or Beta?",complete=planner([label_plan('"Alpha" if x > y else "Beta"')]),solve_step=solve)
    assert result.status=="completed" and result.result["winner_category"]=="Alpha"
    assert result.leaf_usd_held==0.25 and result.to_run_output()["leaf_usd_held"]==0.25
    assert "usd_held" not in result.receipts[0].get("evidence",{})


def test_goal_label_ungrounded_or_bare_abstains():
    for expr in ('"Alpha" if 2 > 1 else "Beta"','"Alpha"','"Gamma" if x > y else "Beta"'):
        r=triage("which wins, Alpha or Beta?",complete=planner([label_plan(expr),{"actions":[{"type":"abstain","id":"stop","result":None}]}]),solve_step=lambda s,m,**k: receipt(s,{"n":2}))
        assert r.status=="abstained", (expr,r.status,r.reason)


def test_no_progress_turns_and_repeated_identical_failure_stop():
    bad={"type":"compute","id":"bad","expression":"missing+1","inputs":{}}
    r=triage("compute",complete=planner([{"actions":[bad]}]),solve_step=lambda s,m,**k: receipt(s,1),no_progress_turns=2)
    assert r.status=="abstained" and r.reason=="no progress"
    assert r.metadata["no_progress"]["consecutive_turns"]==2


def test_progress_is_not_cut_by_fixed_small_counts_and_budget_metadata_records_ceilings():
    def endless(model,system,prompt,json_schema=None,timeout_s=180):
        i=int(prompt.count('"type": "run_step"'))+1
        return {"json":{"actions":[read(f"r{i}",f"read {i}")]},"text":"","usd":0.0,"latency_s":0.0}
    r=triage("read",complete=endless,solve_step=lambda s,m,**k: receipt(s,f"value:{s.task}"),max_time_s=3.5,hard_max_time_s=4.0,progress_credit_s=0.0)
    assert len(r.receipts)>8
    assert r.metadata["budgets"]["sanity_max_turns"]==200
    assert r.metadata["budgets"]["sanity_max_actions"]==400


def test_compute_reference_error_lists_available_paths_and_slices_are_clear():
    comp={"type":"compute","id":"c","expression":"rows[0:2]","inputs":{"rows":"@read.output.missing"}}
    r=triage("compute",complete=planner([{"actions":[read(),comp]},{"actions":[{"type":"abstain","id":"stop","result":None}]}]),solve_step=lambda s,m,**k: receipt(s,{"rows":[{"a":1}]}))
    errors=" ".join(str(t.get("error")) for t in r.traces)
    assert "slices are not supported" in errors or "available fields/paths" in errors
