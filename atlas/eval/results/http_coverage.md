# HTTP replay coverage (21 Nov, $0, 0 model calls)

Same 37 indexed dev3 scripts as the 20 Nov replay bench (`eval/replay_bench.py`, shape-eval store copy), 2 rounds,
configs `warm`, `warm_http` (today), `warm_http_wide` (`ATLAS_HTTP_WIDE=1`). Raw rows: `replay_bench_wide.jsonl`,
per-task compile reasons: `replay_bench_wide_compile.json` (run 1 with a stricter write check: `*_run1.*`).

## Why 27 of 37 did not compile (today's `compiled.build`)

| reason | tasks | wide rules |
|---|---|---|
| script performs an action | 10 | 5 forms stay refused; 5 searches: archlinux compiles, hex / metacpan / erlang refused by the request log, devdocs (Tab key) refused |
| answer is a piece of an element, not its whole text | 8 | 7 compile (context rule); crummy refused (unclosed `<p>`s nest in the parser, answer appears twice) |
| browser run fails the reuse checks today | 4 | n/a (site down / drift) |
| 403 to plain GET (bot block) | 2 | refused, no bypass |
| answer only after JavaScript | 2 | refused |
| GET is not HTML (elm SPA) | 1 | refused |

## Bench (run 2, final code)

| config | rows | pass | served by HTTP | median s | mean s | p90 s |
|---|---|---|---|---|---|---|
| warm browser | 66 | 66/66 | 0 | 1.02 | 1.55 | 3.34 |
| warm + HTTP (today) | 66 | 66/66 | 20 | 0.84 | 1.35 | 2.95 |
| warm + HTTP wide | 66 | 66/66 | 36 | 0.72 | 1.11 | 2.56 |

Coverage 10/37 → 18/37. Same answer and same grade as the warm browser: 74/74 for every config (incl. 8
needs-model rows). Newly compiled tasks (8 tasks x 2 rounds = 16 rows): HTTP answer identical to the browser answer
16/16, all graded correct, 0 false accepts.

| newly compiled rows (n=16) | median s | mean s | p90 s |
|---|---|---|---|
| HTTP wide | 0.64 | 0.66 | 1.05 |
| warm browser, same rows | 0.88 | 1.39 | 3.32 |

New tasks: hamlet, commonmark 0.28, eso, exif, ffmpeg codename, khronos, mslearn decimal (context rule) and
archlinux nginx (GET search, two GETs: 1.0 s vs 2.3 s). Run 1 (7 of the 8; khronos was refused by a check later
narrowed) gave the same picture: 14/14 identical, HTTP median 0.53 s vs 0.82 s browser.

The context rule stores the element's selector plus a regex of literal text on both sides of the answer's
character shape; it must match exactly once, must contain the task's slot value when that value is in the element,
and needs at least 3 word characters of literal context (shape alone never picks the piece). The search rule
applies only when the script types exactly one value, the value went out in a GET URL, and no non-GET request
carried a slot value or went to the answer's host; replay re-fetches the results page and requires the link to the
final page. Two small pages are slower over HTTP than in the warm browser (commonmark 0.32 vs 0.23 s, exif ~0.73 vs
0.6-0.9 s), so the gain is in the long tail (hamlet, khronos, archlinux). Run 1 showed analytics beacons carry
the page URL and some sites POST to their own host on plain loads; applying the request check to click/goto
scripts lost express (compiled today), so it now applies to search scripts only, as today's rule does for clicks.
Verdict: keep behind `ATLAS_HTTP_WIDE=1`; identical answers on 2 rounds support turning it on, but the canary has
not fired yet in a bench (2 uses per task < every 10th), so a longer soak should come first.
