# dev3_script_opus_nollm

CU dev3 set. Spend ledger: $0.0000 of $0.0

Atlas sites are **mapped beforehand** (one-time, offline, per site). Rows for `map (pre-mapped site)` are per-task numbers *with a pre-built map* and exclude mapping; mapping is reported separately below. The map arm's planner prompt says the map was built in advance. Grader: the CU harness's own `grade_observation` (final URL + CU-style page text + answer; see eval/dev3.py). False accept = the script ran and returned an answer, but the grade failed.

## Per task, with a pre-built map for the map arm

| arm | model | n | accuracy | ungraded (no_text) | false accepts | run errors | mean lat s | median lat s | p90 lat s | mean LLM calls | mean shots | total $ | $ / task |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| model script (pre-mapped, verified) | claude-opus | 15 | 15/15 (100%) | 0 | 0 | 0 | 12.7 | 12.2 | 16.6 | 2.13 | 1.13 | 1.2853 | 0.0857 |

## Accuracy per kind

| arm | model | nav | value | search | form | title | spa |
|---|---|---|---|---|---|---|---|
| model script (pre-mapped, verified) | claude-opus | 5/5 (100%) | 5/5 (100%) | 1/1 (100%) | 2/2 (100%) | 1/1 (100%) | 1/1 (100%) |

## One-time mapping (beforehand, not per task)

Source: `eval/results/dev3_maps.jsonl` (latest row per site).

| site | tasks here | mapped | cost $ | wall s | pages crawled | templates |
|---|---|---|---|---|---|---|
| commonmark.org | 2 | yes | 0.1600 | 428.5 | 60 | 17 |
| demoqa.com | 3 | yes | 0.1105 | 199.2 | 47 | 17 |
| dev.mysql.com | 2 | yes | 0.0261 | 189.0 | 60 | 1 |
| ffmpeg.org | 2 | yes | 0.5099 | 784.5 | 60 | 42 |
| hex.pm | 1 | yes | 0.1901 | 188.0 | 60 | 19 |
| learn.microsoft.com | 2 | yes | 0.5373 | 430.4 | 60 | 30 |
| shakespeare.mit.edu | 2 | yes | 0.0338 | 250.9 | 60 | 7 |
| www.eso.org | 1 | yes | 0.1763 | 345.7 | 60 | 14 |

Total one-time mapping for the sites in this run: **$1.7440**, 46.9 min of crawling.

## Amortisation

- claude-opus: needs both arms in this file.

## Per task (correct / runs; reason of the last failure)

| task | kind | model script (pre-mapped, verified) / claude-opus |
|---|---|---|
| dev3_form_demoqa_practice | form | 1/1 |
| dev3_form_demoqa_textbox | form | 1/1 |
| dev3_nav_commonmark_030 | nav | 1/1 |
| dev3_nav_ffmpeg_ffprobe | nav | 1/1 |
| dev3_nav_mit_hamlet | nav | 1/1 |
| dev3_nav_mslearn_keywords | nav | 1/1 |
| dev3_nav_mysql_json | nav | 1/1 |
| dev3_search_hex_plug | search | 1/1 |
| dev3_spa_demoqa_origin | spa | 1/1 |
| dev3_title_mit_romeo | title | 1/1 |
| dev3_value_commonmark_028 | value | 1/1 |
| dev3_value_eso_vlt_at | value | 1/1 |
| dev3_value_ffmpeg_codename | value | 1/1 |
| dev3_value_mslearn_decimal | value | 1/1 |
| dev3_value_mysql_mediumint | value | 1/1 |
