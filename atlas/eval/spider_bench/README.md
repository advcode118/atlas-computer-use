# Atlas vs spider (nobelsu/spider), 26-27 Nov 2026

Both tools get the same 12 plain-English tasks, cold, with the same model (`gpt-6.1-sol`, medium effort) doing the
thinking on each side. Cost and wall time are recorded per task and include site setup. One run; indicative, not a
claim set. Competitor: https://github.com/nobelsu/spider at its `main`. This replaces an earlier, lighter run in
which spider was driven by hand-written flows.

## How each tool was run

| | Atlas | spider |
|---|---|---|
| Entry | `solve_script(task)` | an agent with spider's MCP tools `find_actions`, `run_action`, `request_map` (names, descriptions and server instructions copied from `spider.gateway.tools`) |
| Site setup | automatic zero-model map inside the first task on a site | `request_map`: spider's own recording agent does the action once in a browser, then `flowmap map --no-llm` |
| Model calls | Atlas's planner, script writer and verifier | the driving agent and spider's recording agent |
| Start state | empty map store, no scripts | empty registry, no flows |

Tasks: 4 kinds x 3 values on two public practice sites neither project is built or tested on (quotes.toscrape.com,
scrapethissite.com): quotes with a tag (count), an author's birth date, a hockey team's wins in a year (search form),
the Best Picture film for a year (page filled by an AJAX call). The first of each kind is new to the tool; the
other two repeat the kind with new values. Tasks run in file order, one at a time.

Grading: the expected value must appear in the answer. For spider it must also appear in data a `run_action` call
returned, because the driving agent otherwise answers well-known facts from memory when its tools fail (it did, on
all three Oscar tasks, despite being told to answer only from tool results).

## Results (`results/summary.md`; rows in `results/atlas.jsonl`, `results/spider.jsonl`)

| tasks | tool | correct | mean s | median s | p90 s | model calls/task | $/task | $ total |
|---|---|---|---|---|---|---|---|---|
| all 12 | Atlas | 7/12 | 35.1 | 25.5 | 81.6 | 2.9 | 0.0232 | 0.278 |
| all 12 | spider | 9/12 | 38.0 | 44.2 | 59.4 | 10.2 | 0.0349 | 0.419 |
| first of each kind (4) | Atlas | 2/4 | 60.9 | 75.0 | 87.0 | 3.2 | 0.0252 | 0.101 |
| first of each kind (4) | spider | 3/4 | 64.0 | 56.0 | 93.2 | 15.0 | 0.0641 | 0.257 |
| same kind, new values (8) | Atlas | 5/8 | 22.1 | 21.3 | 33.8 | 2.8 | 0.0222 | 0.178 |
| same kind, new values (8) | spider | 6/8 | 24.9 | 20.0 | 45.5 | 7.9 | 0.0203 | 0.163 |

| task | Atlas | s | calls | $ | spider | s | calls | $ |
|---|---|---|---|---|---|---|---|---|
| tag_a | no answer | 86.99 | 3 | 0.0276 | correct | 59.42 | 14 | 0.0493 |
| tag_b | no answer | 22.06 | 3 | 0.0262 | correct | 5.81 | 3 | 0.0040 |
| tag_c | no answer | 20.62 | 3 | 0.0249 | correct | 5.62 | 3 | 0.0038 |
| born_a | correct | 6.73 | 2 | 0.0083 | correct | 52.58 | 14 | 0.0221 |
| born_b | correct | 2.4 | 1 | 0.0032 | correct | 33.79 | 9 | 0.0166 |
| born_c | correct | 2.5 | 1 | 0.0024 | correct | 53.71 | 14 | 0.0255 |
| wins_a | correct | 68.47 | 2 | 0.0144 | correct | 93.16 | 18 | 0.1272 |
| wins_b | correct | 14.7 | 2 | 0.0116 | correct | 6.25 | 3 | 0.0053 |
| wins_c | correct | 28.96 | 3 | 0.0284 | correct | 5.69 | 3 | 0.0052 |
| oscar_a | no answer | 81.58 | 6 | 0.0506 | from memory, no data | 50.92 | 14 | 0.0579 |
| oscar_b | no answer | 52.13 | 5 | 0.0496 | from memory, no data | 45.54 | 13 | 0.0454 |
| oscar_c | correct | 33.76 | 4 | 0.0312 | from memory, no data | 42.94 | 15 | 0.0568 |

What the rows say:

- **Neither tool gave a wrong answer from the site.** Atlas's five misses are refusals; spider's three are answers
  the driving agent took from memory after spider could not set the action up.
- **Counting (tag_*): spider 3/3, Atlas 0/3.** Atlas's scripts found 5, 3 and 1, and its own check then rejected
  them because the number is not printed on the page ("not verbatim on the final page").
- **Birth dates (born_*): both 3/3, Atlas far cheaper.** Atlas reused one script for the second and third author
  (2.4 s, 1 call). spider's agent set up a new action per author instead of one with a name input: 34-54 s each.
- **Hockey wins (wins_*): both 3/3.** After setup, spider answers in about 6 s and $0.005; Atlas took 15-29 s
  because its saved script did not fit the next team and was rewritten.
- **Best Picture (oscar_*): Atlas 1/3, spider 0/3.** The winner is marked by an icon, not text. spider's recorder
  refused to finish because the year is chosen by a link, not typed, so it counted the input as unused.
- **Setup dominates first sight for both:** 61 s (Atlas) and 64 s (spider) on average; spider used 15 model calls
  per new kind against Atlas's 3.

Spend on these runs: Atlas $0.278 (35 calls, `results/atlas_ledger.json`), spider $0.419 (123 calls,
`results/spider_calls.json`). About $0.11 more went on two single-task trial runs of the spider harness.

## Before and after the overnight fixes (27 Nov)

The Atlas arm rerun on the same 12 tasks, cold, on `main` before (52c8f99, after #139) and after (3000034) PRs
#140, #141, #142, #148, #151, #153 and #154 merged. One run each; spider was not rerun, its row is last night's.

| run | correct | mean s | median s | p90 s | model calls/task | $/task | $ total |
|---|---|---|---|---|---|---|---|
| last night's run (branch base) | 7/12 | 35.1 | 25.5 | 81.6 | 2.9 | 0.0232 | 0.278 |
| `main` before, 52c8f99 | 7/12 | 38.4 | 27.6 | 78.2 | 3.2 | 0.0215 | 0.258 |
| `main` after, 3000034 | 12/12 | 22.3 | 7.6 | 71.5 | 1.8 | 0.0095 | 0.114 |
| spider (last night) | 9/12 | 38.0 | 44.2 | 59.4 | 10.2 | 0.0349 | 0.419 |

| task | before | s | calls | $ | after | s | calls | $ |
|---|---|---|---|---|---|---|---|---|
| tag_a | no answer (write) | 85.76 | 3 | 0.0245 | correct (write) | 76.97 | 2 | 0.0134 |
| tag_b | no answer (write) | 22.18 | 3 | 0.0203 | correct (shape) | 3.03 | 1 | 0.0035 |
| tag_c | no answer (write) | 33.0 | 4 | 0.0280 | correct (shape) | 2.8 | 1 | 0.0030 |
| born_a | correct (write) | 7.36 | 2 | 0.0073 | correct (write) | 8.98 | 3 | 0.0078 |
| born_b | correct (shape) | 2.61 | 1 | 0.0035 | correct (shape) | 2.55 | 1 | 0.0038 |
| born_c | correct (shape) | 2.81 | 1 | 0.0027 | correct (shape) | 2.9 | 1 | 0.0029 |
| wins_a | correct (write) | 68.47 | 2 | 0.0133 | correct (write) | 71.47 | 2 | 0.0136 |
| wins_b | correct (shape) | 4.98 | 1 | 0.0045 | correct (shape) | 5.07 | 1 | 0.0048 |
| wins_c | correct (shape) | 7.78 | 1 | 0.0046 | correct (shape) | 9.18 | 1 | 0.0048 |
| oscar_a | no answer (write) | 78.18 | 7 | 0.0496 | correct (write) | 68.89 | 6 | 0.0488 |
| oscar_b | correct (write) | 73.29 | 7 | 0.0484 | correct (shape) | 7.05 | 1 | 0.0037 |
| oscar_c | no answer (write) | 74.75 | 7 | 0.0517 | correct (shape) | 8.15 | 1 | 0.0043 |

- **Counting (tag_*): 0/3 to 3/3.** A computed count is now accepted (#154), and the second and third reuse the
  first script in about 3 s and 1 call.
- **Best Picture (oscar_*): 1/3 to 3/3.** The first still takes 69 s and 6 calls; the next two now reuse its script
  (7-8 s, 1 call) instead of being rewritten (73-75 s, 7 calls).
- **Unchanged:** birth dates and hockey wins, and the first task on a new site, which still costs about 70 s
  (mapping).
- `main` before matches last night's 7/12 with the same failures, so the change is not run-to-run noise in
  correctness. Timings are single runs on live sites.

Rows: `results/atlas_main_before.jsonl`, `results/atlas_main_after.jsonl`, with their ledgers and scripts.
Spend: $0.258 before, $0.114 after.

## Limits

- One run of 12 tasks; timings on live sites vary run to run.
- spider is built for Claude. Its recording agent ran unchanged but on `gpt-6.1-sol` through a small adapter
  (`run_spider.py`), because only an OpenAI key was available. Claude may do better or worse.
- `request_map` here runs in the call and needs a named action; spider's gateway runs it as a background job and
  can also explore a site unprompted. Naming came from rules (`--no-llm`), not spider's LLM labeller.
- The task set is small and read-only: no sign-in, no writes, no anti-bot sites.

## Reproduce

```bash
# spider side, in a checkout of nobelsu/spider:
uv sync && uv run playwright install chromium
OPENAI_API_KEY=... uv run python <repo>/atlas/eval/spider_bench/run_spider.py --cap-usd 2.0

# Atlas side, from atlas/ in the repo venv:
OPENAI_API_KEY=... python -m eval.spider_bench.run_atlas --cap-usd 2.0

python eval/spider_bench/report.py
```

## Large set: 60 tasks with forms and actions (27 Nov)

`tasks_large.json`: 20 task shapes x 3 values on six public practice sites (quotes.toscrape.com, scrapethissite.com,
webscraper.io, demowebshop.tricentis.com, automationexercise.com, the-internet.herokuapp.com). 27 read and multi-step
tasks, 18 form tasks (search, filter, sort) and 15 action tasks (add to basket, change a quantity, log in with the
test credentials the site itself publishes). No checkout or payment. Truths were read from the live sites with plain
HTTP requests before the run. Same setup as above: `gpt-6.1-sol` on both sides, cold start, one run, same task text.

Scoring (`grade.py`, shared): a numeric truth must equal a number in the answer, a text truth must appear in it. For
spider the answer must also follow a `run_action` that returned data.

### Confirmation rule: writes and logins are blocked, not scored

A write or a login needs a person to confirm it, the task text is not that confirmation, and no person was present
in these runs. So the 15 action tasks are reported as **blocked for both tools** and neither tool is scored on them:

- **spider** has the confirmation built in (`flowmap map` asks before replaying a write on a real site, `run_action`
  returns `NEEDS_CONFIRMATION`). The harness leaves both unanswered: `request_map` with `write` returns `blocked`,
  and a `confirmation_id` is never passed on. spider also marked the `quote_filter_form` action as needing
  confirmation, so those 3 form tasks are blocked for spider only.
- **Atlas** has no step that asks a person before adding to a basket or signing in (it only refuses to pay, book or
  check out), so `run_atlas.py` now skips action tasks and records them as blocked.

The recorded runs were made before this rule was applied. Atlas ran the 15 action tasks unconfirmed (7 gave the right
answer); those rows are still in `results_large/atlas.jsonl` for the record and are excluded from every table. An
earlier version of the spider harness told its agent that the task text was the approval, and separately mishandled
spider's confirmations in the first run; the rows from those passes (`results_large/spider_rerun.jsonl`, and the
action rows of `spider.jsonl`) are used only to tell which tasks need confirmation. No spider action task returned
an answer in any pass.

## Like for like: the 42 tasks spider can do without a person confirming

| | correct | mean s | median s | p90 s | calls/task | $/task | $ total |
|---|---|---|---|---|---|---|---|
| Atlas | 35/42 | 37.4 | 22.4 | 81.6 | 2.5 | 0.022 | 0.93 |
| spider | 21/42 | 57.1 | 57.0 | 91.8 | 10.2 | 0.040 | 1.69 |

Blocked, not scored: the 15 action tasks for both tools (a write or login needs a person to confirm it, and none was present), plus 3 form tasks for spider only, whose action spider marked as needing confirmation: quote_filter_form.

## Atlas on its 45 unblocked tasks

| | correct | mean s | median s | p90 s | calls/task | $/task | $ total |
|---|---|---|---|---|---|---|---|
| Atlas | 38/45 | 36.8 | 24.4 | 81.6 | 2.6 | 0.022 | 0.99 |

## By kind (unblocked tasks only)

| | correct | mean s | median s | p90 s | calls/task | $/task | $ total |
|---|---|---|---|---|---|---|---|
| Atlas, read | 23/27 | 37.5 | 22.4 | 91.1 | 2.4 | 0.018 | 0.50 |
| spider, read | 9/27 | 66.0 | 62.9 | 104.4 | 11.6 | 0.050 | 1.36 |
| Atlas, form | 15/18 | 35.8 | 24.6 | 81.6 | 2.9 | 0.027 | 0.49 |
| spider, form | 12/15 | 41.3 | 48.5 | 80.3 | 7.7 | 0.022 | 0.33 |
| Atlas, action | blocked | - | - | - | - | - | - |
| spider, action | blocked | - | - | - | - | - | - |

## By task shape (3 values each; seconds are per task)

| shape | kind | site | Atlas | Atlas s | Atlas $ | spider | spider s | spider $ |
|---|---|---|---|---|---|---|---|---|
| quote_page | read | quotes.toscrape.com | 3/3 | 77 / 7 / 9 | 0.019 | 3/3 | 54 / 26 / 32 | 0.042 |
| quote_author_place | read | quotes.toscrape.com | 3/3 | 16 / 4 / 7 | 0.016 | 3/3 | 65 / 61 / 64 | 0.075 |
| country_diff | read | www.scrapethissite.com | 3/3 | 81 / 22 / 19 | 0.068 | 0/3 | 104 / 38 / 32 | 0.254 |
| oscar_most_nominated | read | www.scrapethissite.com | 2/3 | 51 / 52 / 5 | 0.082 | 0/3 | 26 / 25 / 29 | 0.034 |
| laptop_price | read | webscraper.io | 3/3 | 108 / 10 / 12 | 0.039 | 0/3 | 54 / 75 / 110 | 0.465 |
| shop_extreme | read | webscraper.io | 0/3 | 51 / 54 / 77 | 0.140 | 0/3 | 76 / 61 / 71 | 0.130 |
| shop_count | read | webscraper.io | 3/3 | 44 / 5 / 49 | 0.076 | 0/3 | 78 / 51 / 78 | 0.064 |
| product_brand | read | automationexercise.com | 3/3 | 102 / 42 / 5 | 0.022 | 0/3 | 182 / 103 / 88 | 0.217 |
| old_price | read | demowebshop.tricentis.com | 3/3 | 91 / 6 / 6 | 0.034 | 3/3 | 63 / 60 / 73 | 0.075 |
| quote_filter_form | form | quotes.toscrape.com | 3/3 | 25 / 32 / 30 | 0.056 | blocked | - | - |
| hockey_best_year | form | www.scrapethissite.com | 0/3 | 77 / 86 / 82 | 0.169 | 3/3 | 46 / 10 / 6 | 0.044 |
| hockey_row_count | form | www.scrapethissite.com | 3/3 | 20 / 16 / 29 | 0.053 | 3/3 | 11 / 74 / 13 | 0.078 |
| shop_search_price | form | demowebshop.tricentis.com | 3/3 | 67 / 8 / 8 | 0.085 | 3/3 | 92 / 80 / 58 | 0.097 |
| shop_sort_first | form | demowebshop.tricentis.com | 3/3 | 24 / 22 / 19 | 0.087 | 0/3 | 56 / 56 / 49 | 0.078 |
| search_count | form | automationexercise.com | 3/3 | 76 / 11 / 11 | 0.042 | 3/3 | 50 / 7 / 11 | 0.036 |
| cart_two_items | action | demowebshop.tricentis.com | blocked | - | - | blocked | - | - |
| cart_quantity | action | demowebshop.tricentis.com | blocked | - | - | blocked | - | - |
| cart_sum | action | automationexercise.com | blocked | - | - | blocked | - | - |
| login_message | action | the-internet.herokuapp.com | blocked | - | - | blocked | - | - |
| login_then_read | action | quotes.toscrape.com | blocked | - | - | blocked | - | - |

### What decided the scored tasks

- **spider got an action to run for 10 of the 20 shapes and right answers from 7**, and answered those cheaply
  (hockey: 6-13 s once mapped). On the others its recorder or mapper failed: webscraper.io and the country list have
  no input to type the task's value into, so the recorder rejects the flow as "input unused"; the Oscars page is
  filled in by script; the sort form mapped but returned unsorted rows.
- **Atlas misses (7 of 45):** all three "cheapest / most expensive product" and all three "best year" tasks (its own
  computed-answer check rejected the scripts) and one Oscars task.
- Atlas never answered wrongly: its misses are refusals. spider gave 3 wrong answers (`shop_sort_first`).

### Spend

| run | $ |
|---|---|
| trial tasks (2 Atlas, 2 x 2 spider) | 0.29 |
| Atlas, 60 tasks | 1.56 |
| spider, 60 tasks | 2.68 |
| spider passes on action and filter-form tasks (not scored) | 0.87 |
| **total** | **5.40** |

One spider task in flight when the first rerun was stopped is not in the ledger (at most about $0.15 more). The cap
was GBP 5.

### Limits of the large set

- One run on live sites. Three values per shape, so a shape is effectively one sample of "can the tool do this".
- Action tasks are not compared at all: comparing them needs a person in the loop to confirm each write and login
  for both tools, and a new run.
- spider is built for Claude and ran on the OpenAI model through the adapter.
- `request_map` here is a synchronous stand-in for the gateway's map job and cannot explore a whole site.

### Reproduce the large set

```
# spider side, in a checkout of nobelsu/spider:
uv run python <atlas repo>/atlas/eval/spider_bench/run_spider.py --tasks tasks_large.json --out results_large --max-turns 12 --cap-usd 2.7
# Atlas side, from atlas/ in the repo venv:
python -m eval.spider_bench.run_atlas --tasks tasks_large.json --out results_large --cap-usd 2.0
python eval/spider_bench/report_large.py > eval/spider_bench/results_large/summary.md
```
