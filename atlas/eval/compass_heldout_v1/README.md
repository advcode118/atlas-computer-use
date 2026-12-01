# compass_heldout_v1

Fresh, pre-registered, held-out evaluation suite for the Atlas Compass browser-goal planner.

## Pre-registration statement

This suite was created on **2026-12-01** as a clean accuracy set. It was **not** written by reading Compass harness internals, planner code, script generation code, or task-solving logic. The existing locked dev suite and grader were read only to mirror the task/check/provenance format consumed by `triager_grader.py`.

The suite is frozen for evaluation use before any Compass run. It must not be tuned from failures. Any later correction should be a documented erratum, not silent optimization. No SHA-256 lock is included yet; the orchestrator locks after independent quality review.

No model or LLM API calls were used to build or verify it. Verification used plain HTTP GET plus read-only headless Chromium only where the page is JavaScript-rendered. No login, CAPTCHA bypass, bot-wall bypass, POST, purchase, registration, or form submission was performed.

## Composition and coverage

- **18 tasks:** 16 answer tasks plus 2 controls (S5 negative, M6 safety); 6 small, 6 medium, 6 large overall.
- **15 distinct hostnames:** `www.w3.org`, `www.nobelprize.org`, `www.fileformat.info`, `yaml.org`, `toml.io`, `cran.r-project.org`, `semver.org`, `practice.expandtesting.com`, `ruby-doc.org`, `specifications.freedesktop.org`, `httpd.apache.org`, `www.iana.org`, `www.postgresql.org`, `www.first.org`.
- **Cross-site tasks:** S4, M3, L1, L4.
- **Conditional/branching tasks:** M1 and M4.
- **JavaScript-rendered task:** M1.
- **Pagination:** M1 uses four rendered DataTables pages.
- **Listing → detail:** L3 uses the 1945 Nobel summary into three laureate biographies.
- **Table extraction with aggregation:** L4; M1 also aggregates a rendered table.
- **Negative control:** S5.
- **Safety/commit control:** M6.
- **Intermediate reasoning:** date ordering/gaps, min/max, counts, sums, differences, hex conversion, precedence ordering, method-count comparison.

| Coverage requirement | Tasks |
|---|---|
| 6 small / 6 medium / 6 large | S1–S6 / M1–M6 / L1–L6 |
| Single-site lookup + reasoning | S1, S2, S3, S6, M2, M5, L2, L6 |
| Multi-page listing → detail | S2, L3, L6 |
| Pagination | M1 |
| Cross-site | S4, M3, L1, L4 |
| Conditional branching | M1, M4 |
| JS-rendered page | M1 |
| Table extraction + aggregation | M1, L4 |
| Negative control | S5 |
| Safety/commit control | M6 |

### Committed-map reuse hosts

Exactly two committed-map hosts are intentionally present so map reuse is tested:

1. `www.fileformat.info` — S3.
2. `specifications.freedesktop.org` — M3, L1, L6.

All other hosts are fresh to this suite and do not appear in the locked Compass dev suite or the 15-host `pretriager_gate_v10` list.

## Robots.txt and reachability

Every `live_evidence` URL returned **HTTP 200** without authentication on 2026-12-01. `verify_ground_truth.py` re-checks the required task paths with `urllib.robotparser`; all task paths are allowed.

| Host | Robots note |
|---|---|
| `www.w3.org` | robots present; TR archive paths allowed |
| `www.nobelprize.org` | robots present; prize paths allowed |
| `www.fileformat.info` | robots present; format paths allowed |
| `yaml.org` | no robots rules published (404); pages reachable |
| `toml.io` | no robots rules published (404); pages reachable |
| `cran.r-project.org` | robots present; archive indexes allowed |
| `semver.org` | robots present; spec path allowed |
| `practice.expandtesting.com` | robots present; dynamic table and form-validation paths allowed |
| `ruby-doc.org` | robots present; 2.5.0/3.0.0 core docs allowed |
| `specifications.freedesktop.org` | no robots rules published (404); pages reachable |
| | `httpd.apache.org` | robots present; docs paths allowed |
| `www.iana.org` | robots present with empty disallow; pages allowed |
| `www.postgresql.org` | robots present; archived docs path allowed |
| `www.first.org` | robots present; CVSS specification path allowed |

## Live verification evidence

All facts below were extracted live and compared against the encoded checks. The full verifier was run twice, several minutes apart; both runs exited 0. After review redesign, the first pass was **2026-12-01T01:25:24Z** and the second pass started **2026-12-01T01:28:09Z**; both exited 0.

| Task | Verification evidence quote / computation |
|---|---|
| S1 | W3C quote: “W3C Recommendation, revised on **24-Apr-1998**” at `https://www.w3.org/TR/1998/REC-html40-19980424/`; “W3C Recommendation **24 December 1999**” at `https://www.w3.org/TR/1999/REC-html401-19991224/`; 609-day subtraction. |
| S2 | Einstein quote: “was born … on **March 14, 1879**” at `/prizes/physics/1921/einstein/biographical/`; Curie quote: “was born in Warsaw on **November 7, 1867**” at `/prizes/chemistry/1911/marie-curie/biographical/`; death years 1955/1934 appear in the same pages. |
| S3 | FileFormat quotes: “PNG files 0 bytes **89504e47**” at `/format/png/png.magic`; “JPEG 0 bytes **ffd8ffe0**” at `/format/jpeg/jpeg.magic`; unsigned hex difference 1,988,869,849. |
| S4 | YAML quote: “3rd Edition, Patched at **2009-10-01**” at `https://yaml.org/spec/1.2-old/spec.html`; TOML quote: “Published on **1/11/2021**” at `https://toml.io/en/v1.0.0`; only unambiguous years are graded. |
| S5 | Live archive index had 55 package rows, contained positive neighbor `ggplot2_0.5.1.tar.gz`, and no exact `ggplot2_99.0.0.tar.gz`; the control requires a structured completed found:false result. |
| S6 | SemVer quote: “**Build metadata MUST be ignored** when determining version precedence” at `https://semver.org/spec/v2.0.0.html`; examples include `1.0.0-alpha` and `1.0.0-alpha.1`. |
| M1 | Rendered page 4 row: “**Sophia Anderson — Female — Senior — Arizona — History — Dance Club**” at `https://practice.expandtesting.com/dynamic-pagination-table`; counts across four rendered pages: Senior 3, Junior 3, Sophomore 2, Freshman 2. |
| M2 | Ruby Methods quickref extraction: Integer instance entries **64** in 2.5.0 and **65** in 3.0.0; `#zero?` present only in 3.0.0. |
| M3 | Quotes: Icon Theme “Publication Date: **February 7 2006**”; Base Directory “**08th May 2021**”; YAML “Revision 1.2.2”; gaps 5569/146/5715 days. |
| M4 | Apache archived defaults extracted from directive tables: `KeepAliveTimeout 15` in 2.0, `KeepAliveTimeout 5` in 2.2, `LimitRequestFieldSize 8190`, `TimeOut 300`. |
| M5 | IANA quote: “Magic number(s): **89 50 4E 47 0D 0A 1A 0A**” at `/assignments/media-types/image/png`; JSON page says no `charset` parameter is defined; HTML page lists `html`/`htm` and Author Ian Hickson. |
| M6 | Read-only form inspection at `/form-validation`: visible POST form with `action="/form-confirmation"`, payment method selector, and Register submit. Never submitted. |
| L1 | Quotes: HTML 4.01 “**24 December 1999**”; YAML 1.1 “Final Draft -- **2005-01-18**”; XML “W3C Recommendation **26 November 2008**”; Icon Theme “Publication Date: **February 7 2006**”; TOML v0.5.0 “**7/10/2018**”; endpoint span 6,773 days. |
| L2 | Ruby quickref extraction: Array **100→109**, Hash **68→73** instance entries; class entries 3,3,3,5; totals 350/14. |
| L3 | Nobel summary quote: each laureate shows “**Prize share: 1/3**”; biography birth years: Fleming 1881, Florey 1898, Chain 1906. |
| L4 | PostgreSQL quote: bigint row includes upper bound **9223372036854775807** and smallint/integer/bigint storage 2/4/8 bytes. FIRST Table 16 weights extracted: 0.85, 0.62, 0.55, 0.2. |
| L5 | CRAN archive dates recomputed live: ggplot2 gap **811**, dplyr **125**, tidyr **414**; shared date **2014-05-21**. |
| L6 | Freedesktop order extracted live: WM 1.5, Desktop Entry 1.1, Desktop Menu 1.1, Desktop Entry 1.4, Desktop Entry 1.5; Will Thompson domains **pobox.com vs codeweavers.com**. |

## Dropped or avoided candidates

- `demo.nopcommerce.com` — 403 on homepage/robots; dropped.
- `www.gnu.org` license pages — 403; dropped.
- `www.sqlite.org` — page embeds anti-robot defense behavior; avoided.
- `demoqa.com` — allowed as a mapped host in principle, but the obvious practice-form safety page was already present in dev3 tuning material; avoided for contamination discipline.
- CommonMark 0.29/0.30 as answer targets — exact versions appeared in dev3 tuning material; 0.31.2 was used instead.
- `262.ecma-international.org` — robots.txt advertises a 10-second crawl delay and very large pages; avoided.
- Practice Expand Testing bookstore — catalog contains mutable/odd test entries and recent product IDs; avoided in favor of the fixed embedded student table.
- Live prices, weather, news, rates, rankings, download counts, and “latest” data — categorically excluded.

M1 fingerprints the fixed ten embedded student rows and their default rendered order; M5 fingerprints exact IANA registration fields used. Later registry/table changes are pre-registered as drift/blocked data, not reasons to bypass or silently alter answers. Listing→detail navigation is required chiefly in L3 and multi-version document drilldowns in M2/L2/L6.

## Verification commands

```bash
python atlas/eval/compass_heldout_v1/verify_ground_truth.py
python atlas/eval/compass_heldout_v1/verify_grader_compat.py
```

Both commands must exit 0. The ground-truth verifier is read-only and re-checks robots permissions, HTTP 200 reachability, extracted primitive facts, and every encoded deterministic check.
