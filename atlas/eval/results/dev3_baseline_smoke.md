# dev3_baseline_smoke

CU dev3 set. Spend ledger: $3.6240 of $15.0

Atlas sites are **mapped beforehand** (one-time, offline, per site). Rows for `map (pre-mapped site)` are per-task numbers *with a pre-built map* and exclude mapping; mapping is reported separately below. The map arm's planner prompt says the map was built in advance. Grader: the CU harness's own `grade_observation` (final URL + CU-style page text + answer; see eval/dev3.py). False accept = the script ran and returned an answer, but the grade failed.

## Per task, with a pre-built map for the map arm

| arm | model | n | accuracy | ungraded (no_text) | false accepts | run errors | mean lat s | median lat s | p90 lat s | mean LLM calls | mean shots | total $ | $ / task |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| baseline (no map, 1-3 shots) | gpt-6-luna | 6 | 5/6 (83%) | 0 | 1 | 0 | 18.5 | 11.6 | 20.9 | 1.17 | 1.17 | 0.0034 | 0.0006 |

## Accuracy per kind

| arm | model | nav | value | search | form | title | spa |
|---|---|---|---|---|---|---|---|
| baseline (no map, 1-3 shots) | gpt-6-luna | 1/1 (100%) | 0/1 (0%) | 1/1 (100%) | 1/1 (100%) | 1/1 (100%) | 1/1 (100%) |

## One-time mapping (beforehand, not per task)

Source: `eval/results/dev3_maps.jsonl` (latest row per site).

| site | tasks here | mapped | cost $ | wall s | pages crawled | templates |
|---|---|---|---|---|---|---|
| demoqa.com | 1 | yes | 0.1032 | 227.0 | 47 | 16 |
| dev.mysql.com | 1 | no | - | - | - | - |
| ffmpeg.org | 1 | error: JSONDecodeError: Expecting value: line 1 column 1 (char 0) | - | - | - | - |
| hex.pm | 1 | no | - | - | - | - |
| letcode.in | 1 | no | - | - | - | - |
| shakespeare.mit.edu | 1 | no | - | - | - | - |

Total one-time mapping for the sites in this run: **$0.1032**, 3.8 min of crawling.

## Amortisation

- gpt-6-luna: needs both arms in this file.

## Per task (correct / runs; reason of the last failure)

| task | kind | baseline (no map, 1-3 shots) / gpt-6-luna |
|---|---|---|
| dev3_form_demoqa_textbox | form | 1/1 |
| dev3_nav_ffmpeg_ffprobe | nav | 1/1 |
| dev3_search_hex_plug | search | 1/1 |
| dev3_spa_letcode_total | spa | 1/1 |
| dev3_title_mit_romeo | title | 1/1 |
| dev3_value_mysql_mediumint | value | 0/1 (answer does not satisfy the marker) |
