# dev3_script_opus_rerun

CU dev3 set. Spend ledger: $9.3271 of $15.0

Atlas sites are **mapped beforehand** (one-time, offline, per site). Rows for `map (pre-mapped site)` are per-task numbers *with a pre-built map* and exclude mapping; mapping is reported separately below. The map arm's planner prompt says the map was built in advance. Grader: the CU harness's own `grade_observation` (final URL + CU-style page text + answer; see eval/dev3.py). False accept = the script ran and returned an answer, but the grade failed.

## Per task, with a pre-built map for the map arm

| arm | model | n | accuracy | ungraded (no_text) | false accepts | run errors | mean lat s | median lat s | p90 lat s | mean LLM calls | mean shots | total $ | $ / task |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| model script (pre-mapped, verified) | claude-opus | 3 | 3/3 (100%) | 0 | 0 | 0 | 20.3 | 15.3 | 34.5 | 3.00 | 1.33 | 0.2749 | 0.0916 |

## Accuracy per kind

| arm | model | value | form |
|---|---|---|---|
| model script (pre-mapped, verified) | claude-opus | 1/1 (100%) | 2/2 (100%) |

## One-time mapping (beforehand, not per task)

Source: `eval/results/dev3_maps.jsonl` (latest row per site).

| site | tasks here | mapped | cost $ | wall s | pages crawled | templates |
|---|---|---|---|---|---|---|
| demo.guru99.com | 1 | yes | 0.1427 | 262.1 | 60 | 17 |
| demoqa.com | 1 | yes | 0.1105 | 199.2 | 47 | 17 |
| dev.mysql.com | 1 | yes | 0.0261 | 189.0 | 60 | 1 |

Total one-time mapping for the sites in this run: **$0.2793**, 10.8 min of crawling.

## Amortisation

- claude-opus: needs both arms in this file.

## Per task (correct / runs; reason of the last failure)

| task | kind | model script (pre-mapped, verified) / claude-opus |
|---|---|---|
| dev3_form_demoqa_practice | form | 1/1 |
| dev3_form_guru99_register | form | 1/1 |
| dev3_value_mysql_mediumint | value | 1/1 |
