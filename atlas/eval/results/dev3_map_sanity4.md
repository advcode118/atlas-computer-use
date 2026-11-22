# dev3_map_sanity4

CU dev3 set. Spend ledger: $9.1281 of $15.0

Atlas sites are **mapped beforehand** (one-time, offline, per site). Rows for `map (pre-mapped site)` are per-task numbers *with a pre-built map* and exclude mapping; mapping is reported separately below. The map arm's planner prompt says the map was built in advance. Grader: the CU harness's own `grade_observation` (final URL + CU-style page text + answer; see eval/dev3.py). False accept = the script ran and returned an answer, but the grade failed.

## Per task, with a pre-built map for the map arm

| arm | model | n | accuracy | ungraded (no_text) | false accepts | run errors | mean lat s | median lat s | p90 lat s | mean LLM calls | mean shots | total $ | $ / task |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| map (pre-mapped site) | gpt-6-luna | 1 | 0/1 (0%) | 0 | 1 | 0 | 8.8 | 8.8 | 8.8 | 1.00 | 1.00 | 0.0003 | 0.0003 |

## Accuracy per kind

| arm | model | form |
|---|---|---|
| map (pre-mapped site) | gpt-6-luna | 0/1 (0%) |

## One-time mapping (beforehand, not per task)

Source: `eval/results/dev3_maps.jsonl` (latest row per site).

| site | tasks here | mapped | cost $ | wall s | pages crawled | templates |
|---|---|---|---|---|---|---|
| blazedemo.com | 1 | yes | 0.0127 | 29.9 | 4 | 3 |

Total one-time mapping for the sites in this run: **$0.0127**, 0.5 min of crawling.

## Amortisation

- gpt-6-luna: needs both arms in this file.

## Per task (correct / runs; reason of the last failure)

| task | kind | map (pre-mapped site) / gpt-6-luna |
|---|---|---|
| dev3_form_blazedemo_purchase | form | 0/1 (URL 'https://blazedemo.com/reserve.php' does not contain '/confirmatio) |
