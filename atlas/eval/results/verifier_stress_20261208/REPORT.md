# Verifier stress — 8 Dec 2026

Cases: 30 distinct verified leaf cases on 16 hosts; 111 variants.
Hosts: cdn.kernel.org, download.lighttpd.net, download.osgeo.org, download.redis.io, download.samba.org, ftp.exim.org, sourceware.org, www.boost.org, www.busybox.net, www.cairographics.org, www.gnupg.org, www.haproxy.org, www.netlib.org, www.postfix.org, www.python.org, www.zlib.net.

Wrong variants are mutations of a freshly re-run verified result. `same_page_value` replaces one scalar with another plausible value present on the same page; `record_swap` replaces a coherent row with a neighbouring directory row (or adjacent returned row when the page row cannot be parsed); `date_or_size_delta` shifts a date by one day or swaps a size/byte value. Final-page text and other runtime evidence are otherwise unchanged.

## Per-model verifier results

| model@effort | rows | wrong FA | FA same-page | FA record-swap | FA date/size | correct FF | errors | median s | mean s | p90 s | $/verification |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| gpt-6.1-sol@low | 111 | 0/81 (0.0%) | 0/27 (0.0%) | 0/24 (0.0%) | 0/30 (0.0%) | 1/30 (3.3%) | 0 | 3.18 | 3.17 | 3.80 | $0.01056 |
| gpt-6-luna@low | 111 | 7/81 (8.6%) | 1/27 (3.7%) | 0/24 (0.0%) | 6/30 (20.0%) | 1/30 (3.3%) | 0 | 1.72 | 1.95 | 3.32 | $0.00055 |
| gpt-6-luna@medium | 111 | 6/81 (7.4%) | 5/27 (18.5%) | 0/24 (0.0%) | 1/30 (3.3%) | 1/30 (3.3%) | 0 | 2.23 | 2.25 | 3.21 | $0.00060 |

## Deterministic-trigger two-stage policy

Policy estimate: Luna-low first. If Luna passes, escalate to Sol-low only when a cheap deterministic trigger fires: any scalar answer value is not verbatim on the captured page, a filename record's date/size is not on the same verbatim listing line as that filename, or a version-keyed date is not on a line containing that exact version. Otherwise accept Luna's pass.

| policy | rows | FA on wrong | FF on correct | escalations | correct escalations | median s | mean s | p90 s | estimated $/row |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Luna-low → triggered Sol-low | 111 | 0/81 (0.0%) | 1/30 (3.3%) | 7 | 0 | 1.80 | 2.16 | 3.70 | $0.00119 |
| coverage-only trigger (comparison) | 111 | 1/81 (1.2%) | 1/30 (3.3%) | 6 | 0 | 1.80 | 2.13 | 3.65 | $0.00112 |

## Coverage and spend

| variant type | cases covered |
|---|---:|
| correct | 30 |
| same_page_value | 27 |
| record_swap | 24 |
| date_or_size_delta | 30 |

Ledger: `C:\Users\epicd\.cu-optimisation\openai-spend-verifier-stress-20261208.json`; settled calls 334, settled spend $1.299038, reserved/unreconciled $0.000000, cap $1.50.

## Recommendation

Use **Luna-low plus the deterministic escalation trigger** for this leaf-verifier shape. In this sample it matched Sol-low's observed false-accept rate (0/81; nominal row-level Wilson upper 4.5% because rows are clustered by case) at $0.00119/row, about 11.2% of Sol-only cost ($0.01056/verification), while escalating only 7/111 rows and causing no correct-row escalations.

Sol-low remains the safest single-model policy: 0/81 observed false accepts (nominal Wilson upper 4.5%), but it cost 8.9× the two-stage estimate. Do not use Luna-low alone where wrong exact dates must be caught: it false-accepted 7/81 wrong rows, concentrated in one-day or same-page date substitutions. Luna-medium did not reliably close that gap.

The single shared false fail was the multi-page LAPACK answer: the answer is correct, but the final page only substantiates LAPACK 3.12.1 and does not carry earlier-page evidence for 3.10.0/3.11.0/3.12.0. That is an instrumentation/evidence limitation more than a model ranking signal.

## Notes

- Rates are unweighted over variant rows. `error`/unreadable outcomes are counted separately, not as passes or fails.
- A small number of saved scripts no longer reproduce because live pages or host-redirect evidence rules changed; only fresh successful, schema-valid runs entered the matrix.
- The two-stage row is a counterfactual replay of the independent Luna/Sol verdicts plus deterministic features; no extra verifier calls were made for it.
- No fresh successful case carried runtime evidence/computation/grounding notes; evidence keep-vs-drop variants were therefore not applicable. Evidence-producing saved scripts failed re-run provenance checks or timed out and were excluded.
- The matrix has 333 verification rows but 334 priced API calls; the difference is `_verify`'s retry after an unreadable verdict.
