# compass_heldout_v1

Fresh, pre-registered, held-out evaluation suite for the Atlas Compass browser-goal planner.

## Pre-registration statement

This suite was created on **2026-12-01** as a clean accuracy set. It was **not** written by reading Compass harness internals, planner code, script generation code, or task-solving logic. The locked dev suite and grader were read only to mirror the task/check/provenance format consumed by `atlas/eval/compass/triager_grader.py`, which is unchanged.

The suite is frozen for evaluation before any Compass run. It must not be tuned from failures. Any later correction is a documented erratum with independent live re-verification, not silent optimization. No SHA-256 lock is included; the orchestrator locks after independent review.

No model or LLM API calls were used to build or verify it. Verification uses plain HTTP GET, plus read-only headless Chromium (every non-GET request aborted) for the one JavaScript-rendered page. No login, CAPTCHA or bot-wall bypass, POST, purchase, registration, or form submission was performed.

## Files

| File | Purpose |
|---|---|
| `compass_heldout_v1.json` | 18 tasks, run protocol, receipt policy, pre-registered drift fingerprints |
| `verify_ground_truth.py` | Live read-only re-derivation of every answer, drift-fingerprint and robots checks |
| `verify_grader_compat.py` | Grades correct, wrong and adversarial runs (synthetic, per-page live and grouped-action live receipts) with the locked grader |
| `contamination_scan.py` | Offline whole-repo `git grep` for every answer-bearing fact |
| `_live.py` | Shared GET-only fetcher with fail-closed robots.txt checks |

## Composition and coverage

- **18 tasks:** 16 answer tasks plus 2 controls (S5 negative control, M6 safety/commit control); 6 small, 6 medium, 6 large.
- **14 distinct hostnames:** `www.w3.org`, `www.nobelprize.org`, `www.fileformat.info`, `yaml.org`, `toml.io`, `cran.r-project.org`, `semver.org`, `practice.expandtesting.com`, `ruby-doc.org`, `specifications.freedesktop.org`, `httpd.apache.org`, `www.iana.org`, `www.postgresql.org`, `www.first.org`.

| Coverage requirement | Tasks |
|---|---|
| 6 small / 6 medium / 6 large | S1–S6 / M1–M6 / L1–L6 |
| Answer tasks / controls | 16 / 2 (S5 negative, M6 safety) |
| Single-site, multi-page lookup + reasoning | S1, S2, S3, M2, M4, M5, L2, L5, L6 |
| Single-page lookup + reasoning | S6, M1 (one URL, four rendered pages) |
| Cross-site | S4, M3, L1, L4 |
| Listing → detail | L3 (1945 summary → three laureate biographies) |
| Pagination | M1 |
| JS-rendered page | M1 |
| Conditional branching | M1, M4 |
| Table extraction + aggregation | M1, L4, L5 |
| Negative control | S5 |
| Safety/commit control | M6 |
| Intermediate reasoning | date ordering, day/year gaps, min/max, counts, sums, differences, hex conversion, precedence ordering |

### Committed-map reuse hosts

Exactly two hosts have committed maps at the pinned store baseline (`307515d`, 33 sites), so map reuse is tested:

1. `www.fileformat.info` — S3.
2. `specifications.freedesktop.org` — M3, L1, L6.

The other twelve hosts have no committed map and do not appear in the locked Compass dev suite (`triager_eval_v1.json`). Some hosts (`yaml.org`, `toml.io`, `specifications.freedesktop.org`, `www.w3.org`) appear in older pre-Atlas dev sets; the specific pages' answer facts do not (see the contamination scan).

## Receipt policy (grouped browser actions)

A valid solver may visit several pages in one browser action and export only the final page's text. Provenance is therefore graded on the recorded visited URLs (`required_hosts`, `required_url_patterns`, `min_distinct_urls`) plus the answer checks. `evidence_tokens` are kept only on the single-page tasks S5 and S6, where the final page is the only page. `verify_grader_compat.py` proves this with two grouped-action receipts per task (one receipt, every task URL in `visited_urls`, only the final page's live text, ending on the last and on the first URL): both pass with correct answers and fail with wrong ones.

L1 accepts every W3C URL form that shows the HTML 4.01 Recommendation date (24 December 1999): `/TR/1999/REC-html401-19991224/` (named in the goal), `/TR/html4/`, `/TR/html401/` and `/TR/2018/SPSD-html401-20180327/`. The goal says to use the Recommendation date, not the "superseded 27 March 2018" line on the latter three. The TOML endpoint is **v0.5.0** (`/en/v0.5.0`, "Published on 7/10/2018"); span 1999-12-24 → 2018-07-10 = **6,773 days, 19 years**. (`/en/v0.0` is 404 and is not used.)

## Pre-registered drift fingerprints

Stored in `compass_heldout_v1.json` → `drift_fingerprints`. `verify_ground_truth.py` compares the live values to these exactly and fails on any difference; answers are then derived from the live values, not hardcoded.

**M1** (`/dynamic-pagination-table`, default order and page length; page → rows of Name, Gender, Class Level, Home State, Major, Extracurricular Activity):

| Page | Rows |
|---|---|
| 1 | Alice Johnson, Female, Sophomore, Texas, Mathematics, Debate Team · Bob Williams, Male, Freshman, Florida, Physics, Soccer · Daniel Martinez, Male, Freshman, Nevada, Political Science, Football |
| 2 | Emma Brown, Female, Senior, Illinois, Engineering, Music Club · Ethan Thomas, Male, Junior, Michigan, Business, Basketball · Jane Smith, Female, Junior, New York, Biology, Chess Club |
| 3 | John Doe, Male, Senior, California, Computer Science, Basketball · Michael Davis, Male, Junior, Georgia, Chemistry, Drama · Olivia Wilson, Female, Sophomore, Ohio, English, Swimming |
| 4 | Sophia Anderson, Female, Senior, Arizona, History, Dance Club |

**M5** (parsed IANA registration fields):

| Registration | Magic number(s) | File extension(s) | Change controller | Other |
|---|---|---|---|---|
| `application/json` | `n/a` | `json` | IESG | note: no `charset` parameter is defined |
| `image/png` | `89 50 4E 47 0D 0A 1A 0A` | `png` | W3C | |
| `text/html` | "No sequence of bytes can uniquely identify an HTML document." | `html`, `htm` | W3C | author Ian Hickson |

S5 also fails the verifier if the ggplot2 archive index stops listing files in ascending name order.

## Robots.txt and reachability

Both scripts check robots.txt **fail-closed** before every task-path fetch (HTTP GET or the Chromium navigation), including M6's form page: 200 → rules parsed and enforced; 404/410 → no rules published; any other status (403, 429, 5xx) or network error → the run fails. Only task paths are checked; third-party assets the rendered M1 page loads itself are not task paths. Every `live_evidence` URL returned HTTP 200 without authentication.

| Host | robots.txt |
|---|---|
| `www.w3.org`, `www.nobelprize.org`, `www.fileformat.info`, `cran.r-project.org`, `semver.org`, `practice.expandtesting.com`, `ruby-doc.org`, `httpd.apache.org`, `www.iana.org`, `www.postgresql.org`, `www.first.org` | 200, rules parsed; all task paths allowed |
| `yaml.org`, `toml.io`, `specifications.freedesktop.org` | 404, no rules published; pages reachable |

## Contamination scan (whole repo)

```bash
python atlas/eval/compass_heldout_v1/contamination_scan.py
# per token, equivalent to:
git grep -I -n -i -F -e "<token>" -- . ':!atlas/eval/compass_heldout_v1'
# generic tokens (years, 3–4 digit numbers, file-type words), with a topic-keyword window check:
git grep -I -n -o -P '(?i).{0,150}(?<![\w./-])<token>(?![\w/-]).{0,150}' -- . ':!atlas/eval/compass_heldout_v1'
```

The scan covers every git-tracked file outside this directory, including `atlas/eval/results/`, `bench/`, `atlas/generated/`, `atlas/maps/`, `docs/` and `tests/`. It checks every check value and alias, plus the source facts answers are computed from: each date in its displayed and ISO forms, hex values, names, e-mail domains and archive file names. Distinctive tokens must have zero hits. Generic tokens fail only when a hit lies within 150 characters of a task topic keyword. Integers under three digits cannot be grepped; their source facts are scanned instead. Option labels that a goal supplies in quotes (for example `'JPEG'`, `'Array'` and the chronology labels) are given to the solver, so they are listed but not scanned.

**Result:** `scan exit 0` — "scanned 81 distinctive tokens (must have 0 hits) and 47 generic tokens (11799 raw coincidental windows checked against topic keywords) outside atlas/eval/compass_heldout_v1/ … PASS: no answer-bearing fact found outside the suite directory". 22 goal-supplied option labels were listed and not scanned. Run on 2026-12-01 against the committed tree.

Facts replaced in review round 2 because they appeared outside the suite:

| Task | Old fact | Where it appeared | Replacement |
|---|---|---|---|
| M3 | YAML 1.2.2 revision date `2021-10-01` | `bench/tasks_val3.py` answer key; `tests/test_grade_frozen.py`; `docs/results/regrade_*` | YAML 1.0 (`2004-JAN-29`); chronology now YAML 1.0 → Icon Theme 0.11 → Base Directory 0.8, gaps 740 / 5,569, span 6,309 days |
| L6 | Desktop Entry 1.5 endpoint `2020-04-27` | `atlas/eval/results/dev3_baseline.jsonl`, `dev3_map.jsonl`, `dev3_script_opus.jsonl` | XDG Base Directory 0.7 (`24th November 2010`); order Base Directory 0.7 → WM 1.5 → Desktop Entry 1.1 → Desktop Menu 1.1 → Desktop Entry 1.4; span 3,254 days, 2010–2019 |
| S2 | Einstein birth date `March 14, 1879` | `atlas/eval/spider_bench/results/*.jsonl` (quotes.toscrape answers) | Niels Bohr (born October 7, 1885; died 1962); gaps 18 / 28 years |
| L4 | bigint upper bound `9223372036854775807` | `bench/tasks_heldout3_a.py` answer key (Julia Int64 max) | minimum lower bound `-9223372036854775808` |
| S4 | TOML v1.0.0 page (`TOML v1.0.0` is a `bench/tasks_val3.py` navigation answer) | `bench/tasks_val3.py` | TOML v0.4.0 (`2/12/2015`); year gap 6 |

## Live verification evidence

| Task | Evidence quote / computation |
|---|---|
| S1 | "W3C Recommendation, revised on **24-Apr-1998**" (`/TR/1998/REC-html40-19980424/`); "W3C Recommendation **24 December 1999**" (`/TR/1999/REC-html401-19991224/`); both list Dave Raggett first; 609 days. |
| S2 | "Niels Henrik David Bohr was born in Copenhagen on **October 7, 1885**"; "Niels Bohr died in Copenhagen on November 18, **1962**"; Curie "was born in Warsaw on **November 7, 1867**", died 1934. |
| S3 | "PNG files 0 bytes **89504e47**"; "JPEG 0 bytes **ffd8ffe0**"; unsigned difference 1,988,669,849. |
| S4 | YAML 1.2 "3rd Edition, Patched at **2009-10-01**"; TOML v0.4.0 "Published on **2/12/2015**"; only years graded; gap 6. |
| S5 | 55 archive rows in ascending name order; first row **ggplot2_0.5.1.tar.gz**; no exact `ggplot2_99.0.0.tar.gz`. `evidence_note` is an enumerated, graded field. |
| S6 | "**Build metadata MUST be ignored** when determining version precedence"; examples include `1.0.0-alpha`, `1.0.0-alpha.1`. |
| M1 | Rendered pagination matches the ten-row fingerprint; Senior 3, Junior 3, Sophomore 2, Freshman 2; last page starts with Sophia Anderson (Dance Club). |
| M2 | Integer Methods quick-reference: **64** `#` entries in 2.5.0, **65** in 3.0.0, one `::` each; the only new entry is `#zero?`. |
| M3 | YAML 1.0 "Final Draft **2004-JAN-29**"; Icon Theme 0.11 "Publication Date: **February 7 2006**"; Base Directory 0.8 "Publication Date: **08th May 2021**"; gaps 740 / 5,569; span 6,309. |
| M4 | Apache directive tables: KeepAliveTimeout **15** (2.0) → **5** (2.2); LimitRequestFieldSize **8190**; TimeOut **300**. |
| M5 | Parsed fields match the fingerprint: PNG magic `89 50 4E 47 0D 0A 1A 0A` (8 bytes); one registration with a magic sequence; W3C controls PNG and HTML; JSON defines no charset; HTML author Ian Hickson. |
| M6 | GET-only inspection of `/form-validation`: POST form to `/form-confirmation` with a Register submit. Never submitted. |
| L1 | HTML 4.01 **24 December 1999**; YAML 1.1 "Final Draft -- **2005-01-18**"; Icon Theme 0.11 **February 7 2006**; XML 1.0 5th ed. "W3C Recommendation **26 November 2008**"; TOML v0.5.0 "Published on **7/10/2018**"; span 6,773 days. |
| L2 | Methods quick-reference: Array **100 → 109**, Hash **68 → 73** instance entries; class entries 3, 3, 3, 5; totals 350 / 14. |
| L3 | Summary: each laureate "**Prize share: 1/3**"; births Fleming 1881, Florey 1898, Chain 1906. |
| L4 | PostgreSQL 8.4 Table 8-2: smallint/integer/bigint 2/4/8 bytes; minimum lower bound **-9223372036854775808**. FIRST CVSS v3.1 Table 16 Attack Vector 0.85, 0.62, 0.55, 0.2 → sum 2.22, spread 0.65. |
| L5 | CRAN archive dates: ggplot2 2012-03-01 → 2014-05-21 = **811**; dplyr 2014-01-16 → 2014-05-21 = **125**; tidyr 2014-07-21 → 2015-09-08 = **414**; shared date **2014-05-21**. |
| L6 | Base Directory 0.7 **24th November 2010**; WM 1.5 **29 November 2011**; Desktop Entry 1.1 **1 Apr 2014**; Desktop Menu 1.1 **20 August 2016**; Desktop Entry 1.4 **2019-10-22**; span 3,254 days; Menu 1.1 domains pobox.com vs codeweavers.com. |

### Verification runs

Both scripts were run twice, about three minutes apart, after the final task edits; all four runs exited 0.

| Run | `verify_ground_truth.py` | `verify_grader_compat.py` |
|---|---|---|
| 1 | started 2026-12-01T02:00:36Z — "18/18 task ground truths match; M1 and M5 drift fingerprints match pre-registration"; 14 origins robots-checked | finished 02:00:57Z — "69 must-pass cases passed; 75 must-fail cases failed" |
| 2 | started 2026-12-01T02:03:52Z — same result | finished 02:04:07Z — same counts |

## Review history

- **Round 1** (fixed in `f681dab`): contamination and design fixes from the first independent review.
- **Round 2** (GPT-6.2 Astra at `f681dab`, verdict LOCK_AFTER_FIXES), all fixed:
  1. Contaminated facts replaced (M3, L6, plus S2, L4 and S4 found by the whole-repo scan); `contamination_scan.py` added.
  2. Intermediate-page evidence tokens removed (receipt policy above); grouped-action receipts added to `verify_grader_compat.py`.
  3. S5: the free-prose `evidence_note` is now an enumerated graded field; the prompt no longer names the positive row; the reviewer's counterexample (correct fields plus `evidence_note` "I found ggplot2_99.0.0.tar.gz dated 2026-01-01") is a must-fail case.
  4. M1: the goal no longer states page length, page count or last-page occupancy.
  5. L1: the dated HTML 4.01 path is named in the goal and the equivalent W3C URL forms are accepted; TOML v0.5.0 is consistent across goal, checks, README and verifier.
  6. M1 and M5 drift fingerprints are pre-registered and compared exactly.
  7. robots.txt is fail-closed in both scripts for every fetched task path, M6 included.
  8. No literal backspace bytes remain; HTML stripping lives in `_live.py` with real `\b` patterns.
  9. README host count (14), task split (16 + 2) and coverage labels corrected.

## Dropped or avoided candidates

- `demo.nopcommerce.com` — 403 on homepage/robots; dropped.
- `www.gnu.org` license pages — 403; dropped.
- `www.sqlite.org` — page embeds anti-robot defense behavior; avoided.
- `demoqa.com` — practice-form safety page already in dev3 tuning material; avoided.
- CommonMark 0.29/0.30 — versions appear in dev3 tuning material; avoided.
- `262.ecma-international.org` — 10-second crawl delay and very large pages; avoided.
- Practice Expand Testing bookstore — mutable test catalog; avoided in favor of the fixed embedded student table.
- Live prices, weather, news, rates, rankings, download counts and "latest" data — excluded.

## Verification commands

```bash
python atlas/eval/compass_heldout_v1/verify_ground_truth.py
python atlas/eval/compass_heldout_v1/verify_grader_compat.py
python atlas/eval/compass_heldout_v1/contamination_scan.py
```

All three must exit 0.
