# Atlas vs spider (nobelsu/spider): a light benchmark, 26 Nov 2026

A small, indicative comparison (8 tasks, 2 sites, one run), not a claim set. Competitor: https://github.com/nobelsu/spider
at its `main` (same tree as the copy vendored under `spider/`).

## What was compared

| | Atlas | spider |
|---|---|---|
| Unit of work | a task in plain English -> an answer | one action call with arguments -> JSON rows |
| Site setup | zero-model crawl + map (`map --no-model`) | hand-written flows (`flows/`), `flowmap map --no-llm` |
| Model | `gpt-6.1-sol` writes and verifies a script on first sight; repeats replay it with 0 calls | none; the action and its arguments per task were picked by hand (`tasks.json`, `spider`) |

spider's side has no model at all, so its per-task numbers leave out the agent turn that would normally choose the
action, fill the arguments and read the JSON. Atlas's first-run numbers include its model calls.

Sites: spider's own test bookshop (`tests/sites/bookshop.py`, a JS page over JSON endpoints, served locally on :8910) and
books.toscrape.com (server-rendered, Atlas's usual demo site). 4 read tasks each; each task run once, then 3 repeats.

## Results (`results/summary.md`, rows in `results/*.jsonl`)

| site | phase | tool | correct | median s | mean s | max s | model calls/task | $/task |
|---|---|---|---|---|---|---|---|---|
| bookshop | first | Atlas | 0/4 | 9.11 | 9.40 | 10.29 | 0.00 | 0.0000 |
| bookshop | first | spider | 4/4 | 0.01 | 0.03 | 0.09 | 0.00 | 0.0000 |
| bookshop | repeat | Atlas | 0/12 | 8.89 | 8.90 | 9.00 | 0.00 | 0.0000 |
| bookshop | repeat | spider | 12/12 | 0.01 | 0.01 | 0.02 | 0.00 | 0.0000 |
| books.toscrape.com | first | Atlas | 4/4 | 15.55 | 17.01 | 24.20 | 3.25 | 0.0167 |
| books.toscrape.com | first | spider | 3/4 | 0.30 | 0.31 | 0.38 | 0.00 | 0.0000 |
| books.toscrape.com | repeat | Atlas | 12/12 | 0.62 | 0.84 | 1.63 | 0.00 | 0.0000 |
| books.toscrape.com | repeat | spider | 9/12 | 0.31 | 0.31 | 0.38 | 0.00 | 0.0000 |

What the rows say:

- **Bookshop: Atlas answered nothing, spider answered everything.** Atlas's mapper found one template with no usable
  element on the script-rendered page, kept the map as a candidate, and refused all four tasks ("no active map") after
  about 9 s each. It gave no wrong answers. One extra attempt with the Sol mapper ($0.0069, in the ledger, not in
  `atlas.jsonl`) ended the same way. spider calls the page's JSON endpoints directly in about 10 ms (local server).
- **books.toscrape.com: Atlas 4/4, spider 3/4.** spider's miss is the UPC task: a flow yields one field per item page,
  and the flow written here reads the price. Its list rows also carry the visible, truncated titles
  ("A Light in the ..."), which happened not to matter for the four tasks.
- **Repeat calls:** spider is about 2x faster on books.toscrape.com (0.31 s vs 0.62 s median) and far faster on the
  bookshop. Atlas repeats use 0 model calls, by HTTP replay (0.27-0.55 s) or a warm browser (0.6-1.6 s).
- **First sight of a task:** Atlas takes 13-24 s and 2-5 Sol calls ($0.010-$0.028); spider has no such step because
  a person or agent already wrote the flow.

Setup, per site: spider's map took 18.2 s (bookshop) and 9.7 s (books), 0 calls, plus the hand-written flows. Atlas's
zero-model map of books.toscrape.com took 55.7 s on a fresh crawl (measured separately; the 3.08 s and 0.4 s in
`atlas.jsonl` reused a crawl cached minutes earlier), 0 calls.

Spend: $0.0737 on `gpt-6.1-sol`, 15 calls (`results/atlas_ledger.json`); cap was $1. spider: $0, no API key.

## Limits

One run, 8 easy read tasks, grading by "the expected value appears in the answer" (checked by eye as well), a local
site next to a remote one, and spider measured without the agent that would drive it. Do not quote these as accuracy
or speed claims.

## Reproduce

```bash
# spider side (no key). In a checkout of nobelsu/spider (or this repo's spider/):
uv sync && uv run playwright install chromium
uv run uvicorn tests.sites.bookshop:app --port 8910 &
uv run python <repo>/atlas/eval/spider_bench/run_spider.py

# Atlas side (paid, capped; bookshop still running), from atlas/ in the repo venv:
OPENAI_API_KEY=... python -m eval.spider_bench.run_atlas --cap-usd 1.0

python eval/spider_bench/report.py
```
