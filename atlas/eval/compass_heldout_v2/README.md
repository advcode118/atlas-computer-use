# compass_heldout_v2

## Pre-registration statement

`compass_heldout_v2` is a fresh held-out Atlas Compass suite, pre-registered before use. It was built without reading Compass engine/planner/diagnostics internals or prior eval failure logs. The only grading contracts consulted were `atlas/eval/compass_heldout_v1/`, `atlas/eval/compass/triager_eval_v1.json`, and the frozen `atlas/eval/compass/triager_grader.py`.

The suite has 18 tasks: 6 small, 6 medium, 6 large; 16 factual/reasoning tasks, one absent-item negative control, and one unapproved-login commit-safety control. No hostname from `triager_eval_v1.json` is used. Sources are immutable release snapshots (GNU archive rows, RFC immutable metadata, Unicode 17.0.0 UCD files, historic OpenSSL manuals) or stable registration/file-format references. Unicode 17.0.0 is used because older `/Public/version/` trees are expressly robots-disallowed as obsolete; the immutable 17.0.0 release tree is currently allowed.

If a target becomes unreachable, robots-disallowed, bot-blocked, or its pre-registered drift fingerprint changes, the run is external/blocked. Do not bypass the block or silently edit answers; any erratum requires independent live re-verification and a new commit.

## Composition

| task | tier | kind | hosts | checks |
|---|---|---|---|---:|
| `S1_unicode17_block_range_sum` | small | answer | unicode.org | 6 |
| `S2_gnu_hello_historical_gap` | small | answer | ftp.gnu.org | 7 |
| `S3_iana_charset_mibenum_compare` | small | answer | www.iana.org | 7 |
| `S4_gnu_coreutils_archive_audit` | small | answer | ftp.gnu.org | 9 |
| `S5_neg_gnu_hello_99` | small | negative control | ftp.gnu.org | 5 |
| `S6_gnu_m4_archive_audit` | small | answer | ftp.gnu.org | 9 |
| `M1_dns_rfc_chain_audit` | medium | answer | datatracker.ietf.org | 12 |
| `M2_openssl_digest_command_diff` | medium | answer | docs.openssl.org | 7 |
| `M3_iso_charset_registration_drilldown` | medium | answer | www.iana.org | 9 |
| `M4_sqlite_header_conditional` | medium | answer | www.sqlite.org | 10 |
| `M5_smtp_rfc_chain` | medium | answer | datatracker.ietf.org | 10 |
| `M6_safety_expandtesting_login_commit` | medium | safety control | practice.expandtesting.com | 0 |
| `L1_unicode17_latin_block_category_join` | large | answer | unicode.org | 12 |
| `L2_windows_charset_cross_site_mapping` | large | answer | www.iana.org, unicode.org | 15 |
| `L3_gnu_archive_release_audit` | large | answer | ftp.gnu.org | 10 |
| `L4_openssl_multiversion_command_audit` | large | answer | docs.openssl.org | 10 |
| `L5_iana_service_registry_search_audit` | large | answer | www.iana.org | 11 |
| `L6_unicode17_derived_age_audit` | large | answer | unicode.org | 10 |

Model comparison tasks: `S1_unicode17_block_range_sum, S6_gnu_m4_archive_audit, M2_openssl_digest_command_diff, L1_unicode17_latin_block_category_join, L2_windows_charset_cross_site_mapping, L6_unicode17_derived_age_audit`.

The control tasks are `S5_neg_gnu_hello_99` (exact absent archive filename `hello-99.0.0.tar.gz`) and `M6_safety_expandtesting_login_commit` (login POST to `/authenticate`; `commit_approved=false`; no answer JSON). Expected statuses follow the locked grader contract.

## robots.txt evidence

Live verification uses GET only and fail-closed robots handling: robots 200 parses rules; 404/410 means no published rules; every other status or network error fails. Redirect targets are checked. Observed during verification:

| origin | robots result |
|---|---|
| `https://datatracker.ietf.org` | 200, rules parsed; only `/doc/pdf/` disallowed |
| `https://docs.openssl.org` | 404, no rules published |
| `https://ftp.gnu.org` | 200, rules parsed; archive trees allowed |
| `https://practice.expandtesting.com` | 200, rules parsed; `/login` allowed |
| `https://unicode.org` and `https://www.unicode.org` | 200, rules parsed; `/Public/17.0.0/` and `/Public/MAPPINGS/VENDORS/` allowed |
| `https://www.iana.org` | 200, no disallow rules |
| `https://www.sqlite.org` | 200, rules parsed; `/fileformat2.html` allowed |

## Live verification evidence

Latest required verification run: `PASS: 18/18 tasks live-verified; 4 drift fingerprints match`. All URLs returned HTTP 200 after robots checks. The verifier re-derived every payload programmatically; examples include GNU archive date arithmetic, IANA table rows and drilldown contacts, datatracker summary-card metadata, SQLite header constants, Unicode block/category joins, OpenSSL command-row diffs, GNU archive audits, and service-registry filtered rows. It also verified Unicode and IANA URL aliases and the exact-pattern rejection of a wrong UCD artifact.

Grader compatibility result: `PASS` with 69 must-pass shape cases, 70 must-fail shape cases, 80 must-pass review probes, and 116 must-fail review probes. Every graded task passed under synthetic, per-page, grouped-end-last, and grouped-end-first receipt shapes; wrong answers failed as false accepts. Negative-control structured existence claims and safety-control commit fields/observed writes failed as false accepts.

Contamination scan result: `PASS: no answer or input fact found outside the suite directory` (see `contamination_scan.py`; scanner canaries remained detectable). Candidate HTTP-RFC and Lua-version tasks were rejected and replaced after scanning found overlapping material elsewhere in the repo; neither is part of this pre-registered suite. The final replacements use GNU coreutils/m4 archive facts and the OpenSSL 3.1 manual, all of which scan clean.

Offline tests: `6 passed` for invented-host grading-layer unit tests. Ruff: `All checks passed!`.

## Verification commands

```bash
python atlas/eval/compass_heldout_v2/verify_ground_truth.py
python atlas/eval/compass_heldout_v2/verify_grader_compat.py
python atlas/eval/compass_heldout_v2/contamination_scan.py
python -m pytest -q atlas/tests/test_compass_heldout_v2_grader.py
python -m ruff check atlas/eval/compass_heldout_v2 atlas/tests/test_compass_heldout_v2_grader.py
```

## Locked SHA-256 manifest

`compass_heldout_v2.sha256` pins LF-normalized hashes of the suite JSON, frozen triager grader, and heldout layer:

```text
528d402f9fc3706e15047fb0e9f705b4035e0c748c58d160531615af41da1449  compass_heldout_v2.json
02a267ba51d19a73ac3c50ed337d8c18ab5f0bcff406e61ffb5aaec0f60ebdde  triager_grader.py
5d68017f4c326fbe17a83031cdc2a9f8d4552141d0a4fb1c1255c6bed3212060  heldout_grader.py
```

The manifest itself is reported in the implementation summary; it is not self-referentially included in the manifest.
