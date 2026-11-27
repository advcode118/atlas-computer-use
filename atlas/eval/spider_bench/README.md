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
