# dev3_script_pilot

CU dev3 set. Spend ledger: $9.3271 of $15.0

Atlas sites are **mapped beforehand** (one-time, offline, per site). Rows for `map (pre-mapped site)` are per-task numbers *with a pre-built map* and exclude mapping; mapping is reported separately below. The map arm's planner prompt says the map was built in advance. Grader: the CU harness's own `grade_observation` (final URL + CU-style page text + answer; see eval/dev3.py). False accept = the script ran and returned an answer, but the grade failed.

## Per task, with a pre-built map for the map arm

| arm | model | n | accuracy | ungraded (no_text) | false accepts | run errors | mean lat s | median lat s | p90 lat s | mean LLM calls | mean shots | total $ | $ / task |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| model script (pre-mapped, verified) | claude-opus | 3 | 2/3 (67%) | 0 | 1 | 0 | 13.5 | 13.9 | 14.2 | 2.00 | 1.00 | 0.2614 | 0.0871 |

## Accuracy per kind

| arm | model | nav | value | spa |
|---|---|---|---|---|
| model script (pre-mapped, verified) | claude-opus | 1/1 (100%) | 0/1 (0%) | 1/1 (100%) |

## One-time mapping (beforehand, not per task)

Source: `eval/results/dev3_maps.jsonl` (latest row per site).

| site | tasks here | mapped | cost $ | wall s | pages crawled | templates |
|---|---|---|---|---|---|---|
| commonmark.org | 1 | yes | 0.1600 | 428.5 | 60 | 17 |
| demoqa.com | 1 | yes | 0.1105 | 199.2 | 47 | 17 |
| www.eso.org | 1 | yes | 0.1763 | 345.7 | 60 | 14 |

Total one-time mapping for the sites in this run: **$0.4468**, 16.2 min of crawling.

## Amortisation

- claude-opus: needs both arms in this file.

## Per task (correct / runs; reason of the last failure)

| task | kind | model script (pre-mapped, verified) / claude-opus |
|---|---|---|
| dev3_nav_commonmark_030 | nav | 1/1 |
| dev3_spa_demoqa_origin | spa | 1/1 |
| dev3_value_eso_vlt_at | value | 0/1 (answer does not satisfy the marker) |
