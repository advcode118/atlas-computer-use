# Compass v12: replay evaluation protocol

Protocol only. No run is authorized, and there is no result.
The question is whether reusing a column layout reduces calls on new wording and new
targets **without accepting a wrong answer**. Exact repeats alone cannot meet this goal.

## Before collection

1. Publish the reviewed engine commit and a hash of this protocol before task authors
   start. Freeze the engine, runner and grading rules. Do not reuse the v11 freeze tag.
   The first isolated authoring effort started before this publication. It is a
   **dry run only**, ineligible even if its contents are still blind. Lock its
   hashes for audit and exclude its families from the qualifying set. After the
   freeze, independent authors must start a new collection. Record commit IDs,
   publication and collection start times. Any later engine change invalidates
   eligibility and requires another independent set.
2. Independent authors who have not seen the implementation select 30 new public-site
   families: 10 single-table reads, 10 difficult reads (e.g. several tables, filters or
   late data), 10 controls with ambiguous or missing targets. No account or write tasks.
   Do not show authors the accepted grammar. Exclude development sites and previous
   evaluation families. Record exclusions and reasons before attempting any solution.
3. For each family lock a base question, a natural rewording with the same answer, and
   a sibling asking about another target with a different answer. Independently verify
   the keys and evidence URLs. Publish hashes of tasks, keys and grading code before
   running any arm. Never drop a task based on a solver's performance.
4. Reconcile outstanding spend and get explicit approval for the run and its budget.

## Paired comparison

`baseline` is normal browsing alone: no Compass code, cache, tools or preflight.
It is the sole reference for the 3x/5x speed gate. `off` still invokes Compass
with table lookup disabled and is **not** the baseline. `direct` and `full`
are distinct additional controls for measuring the benefit of schema reuse. For each
Compass arm, count the full elapsed time, calls and cost from the original request
through that same agent's fallback on unsure. Grade the final answer and log the
Compass decision separately. Never compare a fast abstention to a completed task.
Run the same frozen pilot with `ATLAS_PILOT_TABLE_REPLAY` set to `0` (disabled),
`direct` (explicit lookups without schema reads or writes) and `1` (full replay).
Keep ordinary program reuse identical in all three arms. Also run Browser Use and
Playwright MCP if budget permits. Use `gpt-6.1-sol`, medium effort, no model fallback,
300 seconds per task. Rotate arm order by family; run sequentially. Isolate stores
between arms and families. Within a family retain each pilot's store across **cold,
exact, reworded, sibling**, in that order. Start each visit with fresh page data.
Keep the v11 page-proof and grading rules. Treat incomplete tiers as inconclusive.

Report all tasks, not just hits: passes, wrong completions, abstentions, unproven
answers, calls, cost, wall time (mean, median and p90), and paired differences by
tier and family type. Separate `table_replay=direct`, `learned`, `hit`, `uncached`,
exact program replay and fallback. Split hits by `table_evidence.implicit_key`.
Explicit lookups can succeed without a saved schema, so never count them as replay
benefits. A useful hit requires an implicit key, current-page proof, the correct answer,
zero calls and at least one model call on the paired direct-only task.

Promotion requires zero wrong or unproven table completions in any tier. In **each**
of reworded and sibling, require at least one useful table hit, no fewer passes or
more wrong answers, and lower total model calls, cost and mean wall time versus
**both** pilot controls. Report competitor comparisons separately under the v11 win criteria.
Results describe this stratified sample, not arbitrary browser tasks.

## Second-visit release gate

For every family and tier, compare `full` independently with each of `baseline`,
`off` and `direct`. Every task that passes in any comparator must pass in `full`;
an abstention, timeout or error on such a task fails the gate. A wrong answer
in `full` where any comparator was not wrong also fails the gate. Gains elsewhere
cannot offset either regression. For exact second
visits require **both** baseline mean / full mean and baseline median / full
median to be at least **3.0**, targeting **5.0**. Compare across the entire
paired set, not just hits. Separately report the same ratios for full cold vs
full exact; startup savings alone are not an improvement over normal browsing.
Report the same metrics on the public families alone; local fixtures cannot
substitute for a public-site win. Any wrong fixture answer vetoes promotion.
Missing arms, unverified keys, missing proof or incomplete costs mean no promotion.
