# dev3_script_opus

CU dev3 set. Spend ledger: $9.3271 of $15.0

Atlas sites are **mapped beforehand** (one-time, offline, per site). Rows for `map (pre-mapped site)` are per-task numbers *with a pre-built map* and exclude mapping; mapping is reported separately below. The map arm's planner prompt says the map was built in advance. Grader: the CU harness's own `grade_observation` (final URL + CU-style page text + answer; see eval/dev3.py). False accept = the script ran and returned an answer, but the grade failed.

## Per task, with a pre-built map for the map arm

| arm | model | n | accuracy | ungraded (no_text) | false accepts | run errors | mean lat s | median lat s | p90 lat s | mean LLM calls | mean shots | total $ | $ / task |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| model script (pre-mapped, verified) | claude-opus | 40 | 37/40 (92%) | 0 | 0 | 3 | 16.0 | 12.0 | 28.8 | 2.12 | 1.12 | 3.9541 | 0.0989 |

## Accuracy per kind

| arm | model | nav | value | search | form | title | spa |
|---|---|---|---|---|---|---|---|
| model script (pre-mapped, verified) | claude-opus | 10/10 (100%) | 9/10 (90%) | 6/6 (100%) | 6/6 (100%) | 2/4 (50%) | 4/4 (100%) |

## One-time mapping (beforehand, not per task)

Source: `eval/results/dev3_maps.jsonl` (latest row per site).

| site | tasks here | mapped | cost $ | wall s | pages crawled | templates |
|---|---|---|---|---|---|---|
| archlinux.org | 1 | yes | 0.4162 | 255.0 | 63 | 40 |
| automationintesting.online | 1 | yes | 0.0303 | 34.1 | 6 | 3 |
| babeljs.io | 1 | yes | 0.2627 | 295.0 | 60 | 19 |
| blazedemo.com | 1 | yes | 0.0127 | 29.9 | 4 | 3 |
| commonmark.org | 2 | yes | 0.1600 | 428.5 | 60 | 17 |
| demo.guru99.com | 1 | yes | 0.1427 | 262.1 | 60 | 17 |
| demoqa.com | 3 | yes | 0.1105 | 199.2 | 47 | 17 |
| dev.mysql.com | 2 | yes | 0.0261 | 189.0 | 60 | 1 |
| devdocs.io | 1 | yes | 0.1689 | 210.5 | 63 | 12 |
| docs.godotengine.org | 2 | yes | 0.0368 | 215.9 | 60 | 2 |
| exiftool.org | 1 | yes | 0.0528 | 146.0 | 60 | 4 |
| expressjs.com | 1 | yes | 0.0665 | 138.2 | 55 | 5 |
| ffmpeg.org | 2 | yes | 0.5099 | 784.5 | 60 | 42 |
| fishshell.com | 1 | yes | 0.3989 | 190.1 | 63 | 26 |
| formy-project.herokuapp.com | 1 | yes | 0.0497 | 57.8 | 17 | 16 |
| hex.pm | 1 | yes | 0.1901 | 188.0 | 60 | 19 |
| learn.microsoft.com | 2 | yes | 0.5373 | 430.4 | 60 | 30 |
| letcode.in | 1 | yes | 0.1498 | 278.6 | 60 | 13 |
| linux.die.net | 1 | yes | 0.0000 | 6.0 | 1 | 0 |
| metacpan.org | 1 | yes | 0.2899 | 207.1 | 63 | 25 |
| package.elm-lang.org | 1 | yes | 0.2307 | 293.1 | 63 | 20 |
| shakespeare.mit.edu | 2 | yes | 0.0338 | 250.9 | 60 | 7 |
| specifications.freedesktop.org | 1 | yes | 0.7166 | 301.9 | 60 | 52 |
| www.adaic.org | 1 | yes | 0.0000 | 3.4 | 1 | 0 |
| www.colorhexa.com | 1 | yes | 0.0487 | 156.4 | 60 | 3 |
| www.crummy.com | 1 | yes | 0.0771 | 173.9 | 60 | 7 |
| www.erlang.org | 2 | yes | 0.2304 | 247.4 | 63 | 20 |
| www.eso.org | 1 | yes | 0.1763 | 345.7 | 60 | 14 |
| www.fileformat.info | 2 | yes | 0.0411 | 168.7 | 60 | 4 |
| www.khronos.org | 1 | yes | 0.2451 | 264.3 | 60 | 14 |

Total one-time mapping for the sites in this run: **$5.4116**, 112.5 min of crawling.

## Amortisation

- claude-opus: needs both arms in this file.

## Per task (correct / runs; reason of the last failure)

| task | kind | model script (pre-mapped, verified) / claude-opus |
|---|---|---|
| dev3_form_aito_contact | form | 1/1 |
| dev3_form_blazedemo_purchase | form | 1/1 |
| dev3_form_demoqa_practice | form | 1/1 |
| dev3_form_demoqa_textbox | form | 1/1 |
| dev3_form_formy_complete | form | 1/1 |
| dev3_form_guru99_register | form | 1/1 |
| dev3_nav_commonmark_030 | nav | 1/1 |
| dev3_nav_erlang_getting_started | nav | 1/1 |
| dev3_nav_express_middleware | nav | 1/1 |
| dev3_nav_ffmpeg_ffprobe | nav | 1/1 |
| dev3_nav_fish_tutorial | nav | 1/1 |
| dev3_nav_freedesktop_desktop_entry | nav | 1/1 |
| dev3_nav_godot_gdscript | nav | 1/1 |
| dev3_nav_mit_hamlet | nav | 1/1 |
| dev3_nav_mslearn_keywords | nav | 1/1 |
| dev3_nav_mysql_json | nav | 1/1 |
| dev3_search_archlinux_nginx | search | 1/1 |
| dev3_search_erlang_lists | search | 1/1 |
| dev3_search_fileformat_heart | search | 1/1 |
| dev3_search_godot_signals | search | 1/1 |
| dev3_search_hex_plug | search | 1/1 |
| dev3_search_metacpan_moose | search | 1/1 |
| dev3_spa_demoqa_origin | spa | 1/1 |
| dev3_spa_devdocs_flat | spa | 1/1 |
| dev3_spa_elm_repeat | spa | 1/1 |
| dev3_spa_letcode_total | spa | 1/1 |
| dev3_title_adaic_protected | title | 0/1 (URL '' does not contain '/standards/12rm/html/RM-9-4.html') |
| dev3_title_babel_typescript | title | 1/1 |
| dev3_title_die_nl | title | 0/1 (URL '' does not contain '/man/1/nl') |
| dev3_title_mit_romeo | title | 1/1 |
| dev3_value_colorhexa_websafe | value | 1/1 |
| dev3_value_commonmark_028 | value | 1/1 |
| dev3_value_crummy_bs3 | value | 1/1 |
| dev3_value_eso_vlt_at | value | 1/1 |
| dev3_value_exif_gpsaltref | value | 1/1 |
| dev3_value_ffmpeg_codename | value | 1/1 |
| dev3_value_fileformat_snowman | value | 1/1 |
| dev3_value_khronos_gl46 | value | 1/1 |
| dev3_value_mslearn_decimal | value | 1/1 |
| dev3_value_mysql_mediumint | value | 0/1 (empty answer) |
