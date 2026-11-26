# Decisions and tunable limits

Numbers we picked on purpose and may need to change later. Each entry says what the value is, where it lives, why it was picked, and when to look at it again.

## Tunable limits

### First-visit crawl budget: 60 s

- **What:** the wall-time budget for crawling a site the first time Atlas sees it. When it runs out, Atlas maps the pages it has (at least `CRAWL_MIN_PAGES = 6`).
- **Where:** `CRAWL_BUDGET_S` in `atlas/atlas/crawl.py`. Override per run with `ATLAS_CRAWL_BUDGET_S`. It lands with [PR #121](https://github.com/advcode118/atlas-computer-use/pull/121): commit `a075b3c` added a 150 s wall budget and commit `286ddf7` lowered the default to 60 s. Until #121 merges, main has no wall budget, only the page caps.
- **Evidence (heldout5, 40 tasks / 55 rows on 15 unseen sites, 23 Nov 2026):**

  | Budget | Answers | First-visit median |
  |---|---|---|
  | 150 s (round r3) | 55/55 label-exact | 154 s |
  | 60 s (round r4, final r10) | 55/55 label-exact | 77 s |
  | 30 s (round r8) | 55/55 label-exact, same answers | 46 s |

- **Why 60 s and not 30 s:** heldout5's sites are small to mid-size docs sites. 60 s leaves headroom for bigger sites that need more pages crawled before the right page shape is found. The budget only limits mapping time. It does not change how answers are checked.
- **Revisit when:** a larger site under-maps (a task fails because its page was never crawled, and a longer budget fixes it), or a fresh held-out set also shows 30 s gives the same answers. Then lower it to 30 s.
- **Note:** the heldout5 tasks were used to choose this value, so they are a development set for it, not a held-out test.

## Grading

### Grader page text: 200,000 characters (was 8,000)

- **Decision:** the grader reads up to `PAGE_TEXT_GRADE_CAP` = 200,000 characters of page text (headings, then `main || body` text), for every arm. Every arm's page read captures the same prefix, and stored result rows keep at most the same amount. Tom's decision, 23 Nov 2026: a large limit, not the unbounded whole page, so a genuinely huge page can't bloat runs or stored rows.
- **Before:** the text was cut at 8000 characters. The cap was copied from the old CU harness so every arm was graded on the same text. It was never a deliberate strictness choice.
- **Why:** on heldout5, 13 of 40 tasks (haproxy x3, pygments x3, jinja x3, mercurial x3, lodash `__nv`) have the answer past character 8000 of the labelled page. Correct, verbatim answers were failed: 46/55 grader passes while all 55 answers matched the browser labels.
- **What did not change:** URL rules (host, `url_contains`, `path_suffix`, no search-results pages, deny tokens), the answer must be verbatim on the page, the expected value must be a whole token inside the answer, UNKNOWN is not a pass, and `completed=False` blocks a pass.
- **Why 200,000:** on 23 Nov 2026 we measured every heldout5 and dev3 end page in headless Chromium (70 pages read; 3 erlang.org pages refused the connection). The largest were lodash.com/docs (187,848 chars), shakespeare.mit.edu Hamlet full text (177,273), pygments.org/docs/lexers (176,676) and spec.commonmark.org/0.30 (164,032). None was over 200k. The deepest expected answer was at character 70,277 (lodash `_.debounce`), then jinja at 64,801. lodash is within about 6% of the cap, so watch it.
- **Cost:** on a long page a short answer is more likely to appear somewhere by chance. The whole-token rule and the URL rules keep that low.
- **Where:** the value is `PAGE_TEXT_GRADE_CAP` in `bench/measurement.py` (also used for stored `grade_page_text`). `bench/script_first.py` (`_PAGE_EVIDENCE_JS`, `page_text_from_evidence`) imports it. `atlas/atlas/baseline_runner.py` defines the Atlas copy, which `atlas/eval/dev3.py` imports. `atlas/atlas/rt.py` and `atlas/atlas/compiled.py` carry it as a literal, because rt.py is pasted into standalone scripts. `atlas/tests/test_page_text_cap.py` fails if any copy differs. `_PAGE_TEXT_CAP = 8000` in `bench/script_first.py` only limits page text shown to a model.
- **Revisit when:** a task's answer sits past 200,000 characters, or a page near the cap (lodash) grows past it. Raising it means changing every copy above, and the test enforces that.
- **Old results:** rows recorded before this change stored at most 8000 characters of page text, so they cannot be fully re-graded. Compare new runs with new runs.
