# dev3_map

CU dev3 set. Spend ledger: $9.3271 of $15.0

Atlas sites are **mapped beforehand** (one-time, offline, per site). Rows for `map (pre-mapped site)` are per-task numbers *with a pre-built map* and exclude mapping; mapping is reported separately below. The map arm's planner prompt says the map was built in advance. Grader: the CU harness's own `grade_observation` (final URL + CU-style page text + answer; see eval/dev3.py). False accept = the script ran and returned an answer, but the grade failed.

**125 rows never ran** (the provider refused the call: org spend limit) and are left out of every number below, not counted as failures.

## Per task, with a pre-built map for the map arm

| arm | model | n | accuracy | ungraded (no_text) | false accepts | run errors | mean lat s | median lat s | p90 lat s | mean LLM calls | mean shots | total $ | $ / task |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| map (pre-mapped) + fallback to baseline | gpt-6-luna | 18 | 13/18 (72%) | 0 | 5 | 0 | 7.2 | 4.8 | 15.4 | 1.17 | 1.06 | 0.0085 | 0.0005 |
| map (pre-mapped) + fallback to baseline | gpt-6.1-sol | 17 | 15/17 (88%) | 0 | 2 | 0 | 6.9 | 5.4 | 9.8 | 1.35 | 1.06 | 0.1635 | 0.0096 |

## Accuracy per kind

| arm | model | nav |
|---|---|---|
| map (pre-mapped) + fallback to baseline | gpt-6-luna | 13/18 (72%) |
| map (pre-mapped) + fallback to baseline | gpt-6.1-sol | 15/17 (88%) |

## One-time mapping (beforehand, not per task)

Source: `eval/results/dev3_maps.jsonl` (latest row per site).

| site | tasks here | mapped | cost $ | wall s | pages crawled | templates |
|---|---|---|---|---|---|---|
| commonmark.org | 1 | yes | 0.1600 | 428.5 | 60 | 17 |
| dev.mysql.com | 1 | yes | 0.0261 | 189.0 | 60 | 1 |
| docs.godotengine.org | 1 | yes | 0.0368 | 215.9 | 60 | 2 |
| ffmpeg.org | 1 | yes | 0.5099 | 784.5 | 60 | 42 |
| fishshell.com | 1 | yes | 0.3989 | 190.1 | 63 | 26 |
| learn.microsoft.com | 1 | yes | 0.5373 | 430.4 | 60 | 30 |
| shakespeare.mit.edu | 1 | yes | 0.0338 | 250.9 | 60 | 7 |
| specifications.freedesktop.org | 1 | yes | 0.7166 | 301.9 | 60 | 52 |
| www.erlang.org | 1 | yes | 0.2304 | 247.4 | 63 | 20 |

Total one-time mapping for the sites in this run: **$2.6498**, 50.6 min of crawling.

## Amortisation

- gpt-6-luna: needs both arms in this file.
- gpt-6.1-sol: needs both arms in this file.

## Per task (correct / runs; reason of the last failure)

| task | kind | map (pre-mapped) + fallback to baseline / gpt-6-luna | map (pre-mapped) + fallback to baseline / gpt-6.1-sol |
|---|---|---|---|
| dev3_nav_commonmark_030 | nav | 0/2 (URL 'https://spec.commonmark.org/' does not contain '/0.30/') | 0/2 (URL 'https://spec.commonmark.org/' does not contain '/0.30/') |
| dev3_nav_erlang_getting_started | nav | 2/2 | 2/2 |
| dev3_nav_ffmpeg_ffprobe | nav | 2/2 | 2/2 |
| dev3_nav_fish_tutorial | nav | 2/2 | 2/2 |
| dev3_nav_freedesktop_desktop_entry | nav | 2/2 | 2/2 |
| dev3_nav_godot_gdscript | nav | 0/2 (URL 'https://docs.godotengine.org/en/stable/tutorials/scripting/gdscri) | 2/2 |
| dev3_nav_mit_hamlet | nav | 1/2 (URL 'https://shakespeare.mit.edu/hamlet/index.html' does not contain ') | 2/2 |
| dev3_nav_mslearn_keywords | nav | 2/2 | 1/1 |
| dev3_nav_mysql_json | nav | 2/2 | 2/2 |
