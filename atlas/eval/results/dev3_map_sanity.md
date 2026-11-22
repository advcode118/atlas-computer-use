# dev3_map_sanity

CU dev3 set. Spend ledger: $9.0670 of $15.0

Atlas sites are **mapped beforehand** (one-time, offline, per site). Rows for `map (pre-mapped site)` are per-task numbers *with a pre-built map* and exclude mapping; mapping is reported separately below. The map arm's planner prompt says the map was built in advance. Grader: the CU harness's own `grade_observation` (final URL + CU-style page text + answer; see eval/dev3.py). False accept = the script ran and returned an answer, but the grade failed.

## Per task, with a pre-built map for the map arm

| arm | model | n | accuracy | ungraded (no_text) | false accepts | run errors | mean lat s | median lat s | p90 lat s | mean LLM calls | mean shots | total $ | $ / task |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| map (pre-mapped site) | gpt-6-luna | 4 | 1/4 (25%) | 0 | 2 | 1 | 10.2 | 9.0 | 16.0 | 1.25 | 1.00 | 0.0028 | 0.0007 |

## Accuracy per kind

| arm | model | nav | value | search | form |
|---|---|---|---|---|---|
| map (pre-mapped site) | gpt-6-luna | 1/1 (100%) | 0/1 (0%) | 0/1 (0%) | 0/1 (0%) |

## One-time mapping (beforehand, not per task)

Source: `eval/results/dev3_maps.jsonl` (latest row per site).

| site | tasks here | mapped | cost $ | wall s | pages crawled | templates |
|---|---|---|---|---|---|---|
| blazedemo.com | 1 | yes | 0.0127 | 29.9 | 4 | 3 |
| dev.mysql.com | 1 | yes | 0.0261 | 189.0 | 60 | 1 |
| ffmpeg.org | 1 | yes | 0.5099 | 784.5 | 60 | 42 |
| hex.pm | 1 | yes | 0.1901 | 188.0 | 60 | 19 |

Total one-time mapping for the sites in this run: **$0.7388**, 19.9 min of crawling.

## Amortisation

- gpt-6-luna: needs both arms in this file.

## Per task (correct / runs; reason of the last failure)

| task | kind | map (pre-mapped site) / gpt-6-luna |
|---|---|---|
| dev3_form_blazedemo_purchase | form | 0/1 (URL 'https://blazedemo.com/' does not contain '/confirmation.php') |
| dev3_nav_ffmpeg_ffprobe | nav | 1/1 |
| dev3_search_hex_plug | search | 0/1 (URL 'https://hex.pm/' does not contain '/packages/plug') |
| dev3_value_mysql_mediumint | value | 0/1 (URL 'https://dev.mysql.com/doc/refman/8.4/en/integer-types.html' does ) |
