# v8 blind results, 10 December 2026

Compass, frozen at `10ccf0cb` (tag `v8-freeze`), lost to Playwright MCP cold and warm under the rules fixed in
`atlas/eval/compass_heldout_v8/README.md`.

| Arm | Pass | Passed | Wrong | Abstained | Median s | Mean s | p90 s | Total USD | USD per task |
|---|---|---|---|---|---|---|---|---|---|
| Compass | cold | 5/24 | 0 | 19 | 85.2 | 107.5 | 240.6 | 4.0852 | 0.170 |
| Playwright MCP | cold | 24/24 | 0 | 0 | 21.2 | 27.2 | 52.2 | 0.3622 | 0.015 |
| Code pilot (secondary) | cold | 23/24 | 0 | 1 | 10.5 | 11.5 | 20.9 | 0.9842 | 0.041 |
| Compass | warm | 7/24 | 0 | 17 | 51.6 | 84.8 | 227.4 | 2.5936 | 0.108 |
| Playwright MCP | warm | 24/24 | 0 | 0 | 18.8 | 27.1 | 57.6 | 0.3387 | 0.014 |
| Code pilot (secondary) | warm | 23/24 | 0 | 1 | 0.2 | 0.7 | 1.8 | 0.0017 | 0.0001 |

- **Set:** suite sha256 `a57885770a67a5368e03d032d8673bbebcbb6c0ac50d8def6b23b81f95bd5f22`, committed in `11f50ca8` before any paid run.
- **Verdicts:** cold, 0 tasks only Compass passed and 19 only Playwright MCP passed, not a win. Warm, Compass has no more wrong answers but is
  slower and dearer, not a win.
- **Secondary arm:** the code pilot at `b9dc512c` meets the warm rule and not the cold rule (it passed fewer tasks). It was
  registered as secondary, so it changes no verdict.
- **Model:** every call in the three ledgers is `gpt-6.1-sol`. No Luna, no Browser Use fallback, no reruns, no provider outages.
- **Order:** Playwright MCP, then the pilot, then Compass, one at a time. Practice runs (at most three tasks at once) and
  $0 helper agents shared the machine during the Compass arm. Processor load had a median of 7% and a 90th percentile of 27%.
- **Ceiling:** tasks were kept only if an agent could solve them from the wording. Playwright MCP passed all of them, so
  this set cannot show any arm ahead of it on tasks passed.
- **Raw rows:** saved page text is cut from the committed rows, because the repository's secret scanner flags strings in it.
  Every number and answer is kept, and `score.py` gives the same output on these files. `raw_rows.sha256` pins the full ones.
