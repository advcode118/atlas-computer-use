# dev3_map

CU dev3 set. Spend ledger: $9.3271 of $15.0

Atlas sites are **mapped beforehand** (one-time, offline, per site). Rows for `map (pre-mapped site)` are per-task numbers *with a pre-built map* and exclude mapping; mapping is reported separately below. The map arm's planner prompt says the map was built in advance. Grader: the CU harness's own `grade_observation` (final URL + CU-style page text + answer; see eval/dev3.py). False accept = the script ran and returned an answer, but the grade failed.

## Per task, with a pre-built map for the map arm

| arm | model | n | accuracy | ungraded (no_text) | false accepts | run errors | mean lat s | median lat s | p90 lat s | mean LLM calls | mean shots | total $ | $ / task |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| map (pre-mapped) + fallback to baseline | gpt-6-luna | 80 | 13/80 (16%) | 0 | 5 | 62 | 26.8 | 32.1 | 33.0 | 0.26 | 0.29 | 0.0085 | 0.0001 |
| map (pre-mapped) + fallback to baseline | gpt-6.1-sol | 80 | 15/80 (19%) | 0 | 2 | 63 | 27.2 | 32.3 | 33.1 | 0.29 | 0.28 | 0.1635 | 0.0020 |

## Accuracy per kind

| arm | model | nav | value | search | form | title | spa |
|---|---|---|---|---|---|---|---|
| map (pre-mapped) + fallback to baseline | gpt-6-luna | 13/20 (65%) | 0/20 (0%) | 0/12 (0%) | 0/12 (0%) | 0/8 (0%) | 0/8 (0%) |
| map (pre-mapped) + fallback to baseline | gpt-6.1-sol | 15/20 (75%) | 0/20 (0%) | 0/12 (0%) | 0/12 (0%) | 0/8 (0%) | 0/8 (0%) |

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

- gpt-6-luna: needs both arms in this file.
- gpt-6.1-sol: needs both arms in this file.

## Per task (correct / runs; reason of the last failure)

| task | kind | map (pre-mapped) + fallback to baseline / gpt-6-luna | map (pre-mapped) + fallback to baseline / gpt-6.1-sol |
|---|---|---|---|
| dev3_form_aito_contact | form | 0/2 (URL '' does not contain 'automationintesting.online/') | 0/2 (URL '' does not contain 'automationintesting.online/') |
| dev3_form_blazedemo_purchase | form | 0/2 (URL '' does not contain '/confirmation.php') | 0/2 (URL '' does not contain '/confirmation.php') |
| dev3_form_demoqa_practice | form | 0/2 (URL '' does not contain '/automation-practice-form') | 0/2 (URL '' does not contain '/automation-practice-form') |
| dev3_form_demoqa_textbox | form | 0/2 (URL '' does not contain '/text-box') | 0/2 (URL '' does not contain '/text-box') |
| dev3_form_formy_complete | form | 0/2 (URL '' does not contain '/thanks') | 0/2 (URL '' does not contain '/thanks') |
| dev3_form_guru99_register | form | 0/2 (URL '' does not contain '/test/newtours/register') | 0/2 (URL '' does not contain '/test/newtours/register') |
| dev3_nav_commonmark_030 | nav | 0/2 (URL 'https://spec.commonmark.org/' does not contain '/0.30/') | 0/2 (URL 'https://spec.commonmark.org/' does not contain '/0.30/') |
| dev3_nav_erlang_getting_started | nav | 2/2 | 2/2 |
| dev3_nav_express_middleware | nav | 0/2 (URL '' does not contain '/guide/using-middleware') | 0/2 (URL '' does not contain '/guide/using-middleware') |
| dev3_nav_ffmpeg_ffprobe | nav | 2/2 | 2/2 |
| dev3_nav_fish_tutorial | nav | 2/2 | 2/2 |
| dev3_nav_freedesktop_desktop_entry | nav | 2/2 | 2/2 |
| dev3_nav_godot_gdscript | nav | 0/2 (URL 'https://docs.godotengine.org/en/stable/tutorials/scripting/gdscri) | 2/2 |
| dev3_nav_mit_hamlet | nav | 1/2 (URL 'https://shakespeare.mit.edu/hamlet/index.html' does not contain ') | 2/2 |
| dev3_nav_mslearn_keywords | nav | 2/2 | 1/2 (URL '' does not contain '/dotnet/csharp/language-reference/keywords/') |
| dev3_nav_mysql_json | nav | 2/2 | 2/2 |
| dev3_search_archlinux_nginx | search | 0/2 (URL '' does not contain '/packages/extra/x86_64/nginx/') | 0/2 (URL '' does not contain '/packages/extra/x86_64/nginx/') |
| dev3_search_erlang_lists | search | 0/2 (URL '' does not contain '/doc/apps/stdlib/lists.html') | 0/2 (URL '' does not contain '/doc/apps/stdlib/lists.html') |
| dev3_search_fileformat_heart | search | 0/2 (URL '' does not contain '/info/unicode/char/2665/') | 0/2 (URL '' does not contain '/info/unicode/char/2665/') |
| dev3_search_godot_signals | search | 0/2 (URL '' does not contain '/getting_started/step_by_step/signals.html') | 0/2 (URL '' does not contain '/getting_started/step_by_step/signals.html') |
| dev3_search_hex_plug | search | 0/2 (URL '' does not contain '/packages/plug') | 0/2 (URL '' does not contain '/packages/plug') |
| dev3_search_metacpan_moose | search | 0/2 (URL '' does not contain '/pod/Moose') | 0/2 (URL '' does not contain '/pod/Moose') |
| dev3_spa_demoqa_origin | spa | 0/2 (URL '' does not contain '/tabs') | 0/2 (URL '' does not contain '/tabs') |
| dev3_spa_devdocs_flat | spa | 0/2 (URL '' does not contain '/javascript/global_objects/array/flat') | 0/2 (URL '' does not contain '/javascript/global_objects/array/flat') |
| dev3_spa_elm_repeat | spa | 0/2 (URL '' does not contain '/packages/elm/core/1.0.5/List') | 0/2 (URL '' does not contain '/packages/elm/core/1.0.5/List') |
| dev3_spa_letcode_total | spa | 0/2 (URL '' does not contain '/table') | 0/2 (URL '' does not contain '/table') |
| dev3_title_adaic_protected | title | 0/2 (URL '' does not contain '/standards/12rm/html/RM-9-4.html') | 0/2 (URL '' does not contain '/standards/12rm/html/RM-9-4.html') |
| dev3_title_babel_typescript | title | 0/2 (URL '' does not contain '/docs/babel-preset-typescript') | 0/2 (URL '' does not contain '/docs/babel-preset-typescript') |
| dev3_title_die_nl | title | 0/2 (URL '' does not contain '/man/1/nl') | 0/2 (URL '' does not contain '/man/1/nl') |
| dev3_title_mit_romeo | title | 0/2 (URL '' does not contain '/romeo_juliet/romeo_juliet.2.2.html') | 0/2 (URL '' does not contain '/romeo_juliet/romeo_juliet.2.2.html') |
| dev3_value_colorhexa_websafe | value | 0/2 (URL '' does not contain '/ff7f50') | 0/2 (URL '' does not contain '/ff7f50') |
| dev3_value_commonmark_028 | value | 0/2 (URL '' does not contain 'spec.commonmark.org') | 0/2 (URL '' does not contain 'spec.commonmark.org') |
| dev3_value_crummy_bs3 | value | 0/2 (URL '' does not contain '/software/BeautifulSoup/') | 0/2 (URL '' does not contain '/software/BeautifulSoup/') |
| dev3_value_eso_vlt_at | value | 0/2 (URL '' does not contain '/teles-instr/paranal-observatory/vlt/') | 0/2 (URL '' does not contain '/teles-instr/paranal-observatory/vlt/') |
| dev3_value_exif_gpsaltref | value | 0/2 (URL '' does not contain '/TagNames/GPS.html') | 0/2 (URL '' does not contain '/TagNames/GPS.html') |
| dev3_value_ffmpeg_codename | value | 0/2 (URL '' does not contain '/olddownload.html') | 0/2 (URL '' does not contain '/olddownload.html') |
| dev3_value_fileformat_snowman | value | 0/2 (URL '' does not contain '/info/unicode/char/2603/') | 0/2 (URL '' does not contain '/info/unicode/char/2603/') |
| dev3_value_khronos_gl46 | value | 0/2 (URL '' does not contain '/opengl/') | 0/2 (URL '' does not contain '/opengl/') |
| dev3_value_mslearn_decimal | value | 0/2 (URL '' does not contain '/builtin-types/floating-point-numeric-types') | 0/2 (URL '' does not contain '/builtin-types/floating-point-numeric-types') |
| dev3_value_mysql_mediumint | value | 0/2 (URL '' does not contain '/doc/refman/8.4/en/storage-requirements.html') | 0/2 (URL '' does not contain '/doc/refman/8.4/en/storage-requirements.html') |
