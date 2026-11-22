# Zero-model mapping experiment (19 Nov 2026)

Question: now that a model writes the Playwright script, does the map still need a model to label templates?

## What was built

`atlas/nollm_map.py` (new file, nothing else edited). It runs the same `mapper.map_site` pipeline (cached crawl ->
cluster -> verify on held-out pages -> page index -> forms -> store) with the two model steps swapped for code:

- **Template labeller**: takes the candidate table from `agents.build_chunk` (the prompt text is thrown away) and
  accepts every text leaf seen on at least half of the instances (max 14), the top 5 repeated groups as lists (each
  group's own field candidates plus the item text, plus `_url` for links), and up to 3 key-value tables. Names come
  from the selector (`#id`, then the longest class, then `h1` -> `title`), and the template name is the cluster id
  (already readable, for example `ffmpeg_bitstream_filters`). The purpose line is "N page(s) like '<title>' / '<title>'".
  Every connector is labelled `to_<target>`. `verify.py` then drops or relaxes whatever does not hold, exactly as it
  does for model labels.
- **Site actions**: a GET form on the first page with exactly one text or search box (and no email, password or
  textarea fields) becomes a `search` form action. Each same-site GET JSON endpoint seen while probing becomes an
  `http_json` action: its first list-of-objects key is the items, and the probe term is turned into `{query}` when
  it appears in the URL.
- **Guard**: `llm.call` and `llm.claude_call` are patched to raise while mapping, so a model call cannot happen. The
  patch lasts for that call only.

Separate store: `ATLAS_DB=data/nollm.db` and `ATLAS_EXPORT=maps_nollm`. The Claude ledger was
`~/.cu-optimisation/claude-spend-nollm.json` with the cap set to $2.90, so one call past the cap would still stay
under $3. OpenAI was blocked with `ATLAS_CAP_USD=0` on its own ledger.

## Mapping: 8 dev3 sites, same cached crawls

Both versions were built from the same `data/crawl_*.json` files: each crawl file was written 1–3 minutes before its
reference map. Crawl time is excluded from both. The reference maps were labelled by gpt-6.1-sol.

| site | ref $ | ref label+verify s | nollm $ | nollm wall s | ref elements | nollm elements | ref / nollm site actions |
|---|---|---|---|---|---|---|---|
| commonmark.org | 0.160 | 37.0+38.4 | 0 | 40.5 | 76 | 145 | 0 / 0 |
| ffmpeg.org | 0.510 | 93.9+28.9 | 0 | 35.9 | 187 | 421 | 0 / 0 |
| www.eso.org | 0.176 | 37.6+114.2 | 0 | 19.1 | 46 | 133 | 1 / 1 |
| demoqa.com | 0.111 | 24.4+14.3 | 0 | 16.2 | 37 | 104 | 0 / 0 |
| hex.pm | 0.190 | 38.2+18.0 | 0 | 23.7 | 80 | 137 | 1 / 1 |
| dev.mysql.com | 0.026 | 30.7+7.2 | 0 | 9.6 | 4 | 11 | 2 / 2 |
| learn.microsoft.com | 0.537 | 91.1+38.6 | 0 | 47.4 | 214 | 335 | 2 / 4 |
| shakespeare.mit.edu | 0.034 | 18.9+7.7 | 0 | 8.4 | 8 | 13 | 0 / 0 |
| **total** | **$1.744** | **639 s** | **$0.000** | **201 s** | 652 | 1299 | |

The model spend while mapping was confirmed at $0: the OpenAI and Claude ledgers both moved by +$0.0000. Code labelling
keeps about twice as many elements, and the extra learn.microsoft.com actions are its site-header JSON files. Per-site
rows are in `eval/results/nollm_maps.jsonl`.

## Script arm, claude-opus, 15 dev3 tasks on these sites, 1 rep

Reference: the same task ids in `eval/results/dev3_script_opus.jsonl` (normal maps). New run:
`eval/results/dev3_script_opus_nollm.jsonl`. Prompt size is the number of characters in `map_context()` for each
map, measured with the same code for both.

| | ref (model-labelled map) | nollm (code-labelled map) |
|---|---|---|
| pass | 14/15 | **15/15** |
| false accepts | 0 | 0 |
| mean LLM calls / task | 2.40 | 2.13 |
| $ / task (Claude CLI) | 0.110 | 0.086 |
| total $ | 1.648 | 1.285 |
| mean latency s | 17.3 (≈13.0 without the mediumint outlier) | 12.7 |
| median latency s | 11.7 | 12.2 |
| mean prompt (map context) chars | 9,195 | 11,947 (+30%) |

Per task:

| task | ref | nollm | calls ref/new | $ ref/new | lat s ref/new | ctx chars ref/new |
|---|---|---|---|---|---|---|
| dev3_nav_ffmpeg_ffprobe | OK | OK | 2/2 | .098/.070 | 10.0/10.4 | 11138/12029 |
| dev3_nav_mit_hamlet | OK | OK | 3/3 | .116/.089 | 19.7/20.0 | 3671/3809 |
| dev3_nav_mysql_json | OK | OK | 3/3 | .158/.120 | 20.6/16.6 | 5352/5662 |
| dev3_nav_commonmark_030 | OK | OK | 2/2 | .097/.082 | 16.4/13.6 | 7913/14154 |
| dev3_nav_mslearn_keywords | OK | OK | 2/2 | .129/.156 | 9.7/10.0 | 20556/25569 |
| dev3_value_commonmark_028 | OK | OK | 2/2 | .083/.078 | 11.3/12.1 | 9552/13697 |
| dev3_value_ffmpeg_codename | OK | OK | 2/2 | .105/.063 | 11.0/12.2 | 10621/7858 |
| **dev3_value_mysql_mediumint** | **FAIL** | **OK** | 6/2 | .289/.054 | 77.5/12.4 | 4826/5519 |
| dev3_value_eso_vlt_at | OK | OK | 2/2 | .102/.073 | 11.7/14.7 | 8632/11768 |
| dev3_value_mslearn_decimal | OK | OK | 2/2 | .143/.156 | 11.4/10.5 | 19056/22007 |
| dev3_search_hex_plug | OK | OK | 2/2 | .090/.091 | 13.7/13.7 | 13516/16800 |
| dev3_form_demoqa_textbox | OK | OK | 2/2 | .054/.075 | 11.0/10.4 | 6355/13650 |
| dev3_form_demoqa_practice | OK | OK | 2/2 | .061/.068 | 11.9/12.4 | 7196/10526 |
| dev3_title_mit_romeo | OK | OK | 2/2 | .065/.038 | 12.9/9.8 | 3576/3722 |
| dev3_spa_demoqa_origin | OK | OK | 2/2 | .057/.073 | 11.0/11.1 | 5961/12434 |

Why tasks differ:
- **dev3_value_mysql_mediumint** is the only change in pass/fail, and the map did not cause it. In the reference run,
  all 3 scripts ended on the correct page (`storage-requirements.html`). Each time the verifier call returned an
  empty JSON (`{}`), so every shot was rejected and the task failed after 6 calls and 77 s. With the nollm map the
  first script passed. This is a verifier output failure (empty or unparsed Claude CLI reply), not a labelling effect.
- **$ differences on the other tasks** do not follow prompt size (for example commonmark_030: +79% chars but −15% $).
  Claude CLI cost includes prompt-cache writes and reads, so per-call $ at n=1 is mostly noise. Only the two
  learn.microsoft.com tasks, which have the biggest prompts, cost more in a way that matches their larger maps.
- **Prompt size**: nollm maps add 30% to the map context on average, and up to 2× on demoqa, where the model had
  pruned the toolsQA sidebar and ad chrome but the code keeps every stable leaf and every connector. ffmpeg_codename
  is smaller because the lookup ranked other templates there.

## Caveats

- One rep and 15 tasks across 8 sites. Each per-site or per-kind result has n<10 and is **SPECULATIVE**. The overall
  "no loss" result has n=15 at one rep, so it can rule out a large drop but not a small one.
- These tasks are easy for the script arm: 14/15 already pass with the model-labelled map. Most of what the writer
  uses (the page index with titles and headings, the in-site link index, forms, lookup ranking) is built by code in
  both versions. Template field names barely matter when the writer reads the live page anyway. Harder tasks, where
  a named field or list saves a step, are not tested here.
- **Code drift**: another agent edited `scriptgen.py`, `lookup.py`, `codegen.py` and `rt.py` between 09:07 and 09:22.
  The reference rows were written from 09:08 and this run started at 09:19, so the two runs did not use identical
  code. The prompt sizes above were measured with the same code for both maps.
- Only the script arm was tested. The DSL `map` arm sees template, field and connector **names** only, so it is more
  likely to need model names. **Not tested.**
- Mapping labeller in the reference: gpt-6.1-sol. The writer model is claude-opus in both runs.

## Verdict

For the script arm, model labelling at map time is **not worth its cost** on this evidence. The code-labelled maps
matched the model-labelled ones on every task: no task got worse, and the one flip came from a verifier failure.
They also removed all mapping spend ($1.74 for these 8 sites, $0.03–0.54 per site) and cut label+verify time from
639 s to 201 s. The price is about 30% more map context per task, and that did not show up as a measurable $ or
latency cost at n=1.

Recommended next steps before making this the default:
1. Re-run on the remaining dev3 sites with 2 reps, including sites where the reference map had many templates.
2. Trim the code labels (for example drop leaves that look like site chrome: seen on every template of the site) to
   win back the 30% prompt size.
3. Keep model labelling only for the DSL `map` arm, or test that arm separately.

Implementation note: `nollm_map.py` swaps `agents.label_templates`, `agents.site_actions` and `llm.call` at module
level for the length of one `map_site` call. If `mapper.py` ever imports these names directly
(`from .agents import label_templates`), the swap silently stops working. A cleaner hook would be a
`labeller=`/`actions=` parameter on `mapper.map_site`. That is suggested here, not made.
