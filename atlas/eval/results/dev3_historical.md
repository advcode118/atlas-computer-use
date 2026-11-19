# dev3: historical CU-harness results (gpt-6-luna, effort medium)

Read-only aggregates of runs already on disk; the CU harness was **not** re-run for this. dev3 is the readable dev
set, so per-kind numbers are shown. Same grader as the Atlas bridge (`bench.probe.grade_observation`).

| arm | runs | pass | median s | mean s | p90 s | $ / task | mean calls (sf) / steps (bu) | nav | value | search | form | title | spa | source |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| script_first, blind repair (tip2-era) | 3 | 65/120 (54%) | 7.2 | 9.6 | - | ~same as grounded | - | - | - | - | - | - | - | memory note only (a) |
| script_first, grounded repair (PR #69) | 3 | 92/120 (77%) | 6.0 | 7.7 | - | ~same as blind | - | - | - | - | - | - | - | memory note only (a) |
| script_first, tip3 control | 1 | 23/40 (58%) | 6.1 | 7.8 | 16.3 | 0.00047 | 1.9 | 7/10 | 2/10 | 4/6 | 4/6 | 4/4 | 2/4 | (b) `probe_20261113_223441.jsonl` |
| browser_use 1.0.3 ultrafast | 2 | 73/80 (91%) | 14.8 | 18.2 | 30.2 | 0.00109 | 4.6 | 19/20 | 19/20 | 12/12 | 10/12 | 8/8 | 5/8 | (b) `probe_20261113_220133.jsonl`, `probe_20261113_224017.jsonl` (c) |
| browser_use 1.0.3 default | 2 | 77/80 (96%) | 15.6 | 23.1 | 41.4 | 0.00160 | 6.9 | 18/20 | 20/20 | 12/12 | 11/12 | 8/8 | 8/8 | (b) `probe_20261113_221737.jsonl`, `probe_20261113_225151.jsonl` (c) |

Wrong accepts (script_first's own end state PASS, but the grade failed): tip3 control 6/40. After grounded repair the
note gives 23 of 28 remaining failures as false accepts (about 19% of tasks). browser_use has no self-verdict
field, so this column doesn't apply.

Sources
- (a) `C:\Users\epicd\.claude\projects\C--Users-epicd-Projects-computeruseoptimisation\memory\project-improvement-round-nov13.md`
  line 39: "dev3, Luna, 3 alternating pairs: blind 20/24/21 of 40 (54%) -> grounded 30/32/30 (77%), same cost, median
  7.2 -> 6.0 s, mean 9.6 -> 7.7 s". The run files for these pairs are **not on disk any more**: a scan of every
  `C:\Users\epicd\Projects\*\bench\runs` (top level + one subdirectory) found dev3 rows only in (b). So there's no
  p90, $ or per-kind breakdown for these arms.
- (b) `C:\Users\epicd\Projects\cuo-tip3\bench\runs\control_dev3\` (13 Nov 22:01-22:51). Aggregated with the same
  fields as `C:/Users/epicd/.cu-optimisation/agg.py` (success, wall_ms, usd, end_state).
- (c) The rows don't record ultrafast vs default. The split is inferred from the note (line 41: "ultrafast 35, 38 of
  40; default 39, 38"), the alternating run order and the step counts (4.6/4.7 vs 7.4/6.4 steps). It matches the
  note's totals exactly.

Caveats when comparing with Atlas
- $ is the CU harness's own ledger pricing. Atlas's `atlas/llm.py` prices the same model, but check that the per-Mtok
  prices agree before comparing $ columns.
- CU latency is the harness's wall_ms on a loaded machine (3 parallel slots). Atlas latency includes the baseline's
  start-page digest and a fresh Chromium per script.
- The CU harness drives local Chrome with a normal UA. Atlas uses `crawl.UA` (with an `atlas-prototype/0.1 (research)`
  suffix), which two dev3 sites block (die.net 403 Cloudflare, adaic.org 202 challenge -> chrome-error).
