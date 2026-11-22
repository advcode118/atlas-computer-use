# dev3_map_sanity2

CU dev3 set. Spend ledger: $9.0951 of $15.0

Atlas sites are **mapped beforehand** (one-time, offline, per site). Rows for `map (pre-mapped site)` are per-task numbers *with a pre-built map* and exclude mapping; mapping is reported separately below. The map arm's planner prompt says the map was built in advance. Grader: the CU harness's own `grade_observation` (final URL + CU-style page text + answer; see eval/dev3.py). False accept = the script ran and returned an answer, but the grade failed.

## Per task, with a pre-built map for the map arm

| arm | model | n | accuracy | ungraded (no_text) | false accepts | run errors | mean lat s | median lat s | p90 lat s | mean LLM calls | mean shots | total $ | $ / task |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| map (pre-mapped site) | gpt-6-luna | 3 | 2/3 (67%) | 0 | 0 | 1 | 19.7 | 8.4 | 44.8 | 1.67 | 0.67 | 0.0038 | 0.0013 |

## Accuracy per kind

| arm | model | search | form |
|---|---|---|---|
| map (pre-mapped site) | gpt-6-luna | 1/1 (100%) | 1/2 (50%) |

## One-time mapping (beforehand, not per task)

Source: `eval/results/dev3_maps.jsonl` (latest row per site).

| site | tasks here | mapped | cost $ | wall s | pages crawled | templates |
|---|---|---|---|---|---|---|
| blazedemo.com | 1 | yes | 0.0127 | 29.9 | 4 | 3 |
| demoqa.com | 1 | yes | 0.1105 | 199.2 | 47 | 17 |
| hex.pm | 1 | yes | 0.1901 | 188.0 | 60 | 19 |

Total one-time mapping for the sites in this run: **$0.3133**, 7.0 min of crawling.

## Amortisation

- gpt-6-luna: needs both arms in this file.

## Per task (correct / runs; reason of the last failure)

| task | kind | map (pre-mapped site) / gpt-6-luna |
|---|---|---|
| dev3_form_blazedemo_purchase | form | 0/1 (URL '' does not contain '/confirmation.php') |
| dev3_form_demoqa_textbox | form | 1/1 |
| dev3_search_hex_plug | search | 1/1 |
