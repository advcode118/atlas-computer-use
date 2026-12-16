# compass_heldout_v6 blind run (9 Dec 2026)

Suite sha256 `094184be…` was locked before the run, and its tasks were not read before the run. Code was at commit 38ecd9c8. The three arms ran in parallel on one machine. Compass used the luna2 config with `--fallback-arm browser_use` and `--repeat 2`. The baselines used gpt-6.1-sol.

## As registered (pass 0, first visit)

| arm | pass | pass excl. external | FA | median | mean | p90 | $/task |
|---|---|---|---|---|---|---|---|
| Compass | 6/18 | 6/13 | 2 | 46.1 s | 59.9 s | 157.6 s | 0.170 |
| Cascade (Compass → BU) | 11/18 | 11/13 | 2 | 47.3 s | 67.1 s | 162.9 s | 0.182 |
| Browser-Use | 11/18 | 11/13 | 1 | 14.4 s | 18.0 s | 26.2 s | 0.020 |
| Playwright MCP | 10/18 | 10/10 | 0 | 12.3 s | 15.3 s | 31.5 s | 0.012 |

Compass warm (pass 1) scored 6/15 with a 3.2 s median. It was cut short at $3.83 of the $4 run-wide cap, so M2, L1, L3 and M4 end as budget artifacts.

## Corrections from the failure analysis

The full analysis is in the Devin analyst thread.

- **S5 answer key is corrupted.** `first_member` holds page chrome ending in "A Afghanistan". Compass's answer (`found:false`, `Afghanistan`, 193) is correct. Browser-Use hit a UN 403 and completed with nulls.
- **Some blocks were arm-specific.** NOAA returned 403 to BU and PMCP on M2 and to PMCP on L5. Compass reached both.
- **Arms disagree on the external flag.** The table above uses each arm's own flag.

With S5 corrected, Compass is 7/13 first visit. It is still last.

## Compass failures (ours)

| task | cause | fix |
|---|---|---|
| S1 | finish refused an inline `{'P':'Partial'}` lookup as ungrounded | goal-declared label normalization (medium) |
| S4 | generated scripts missed the table structure; later narrower reads were hard-stopped by the same-URL retry cap | retry identity now includes the requested fields (**fixed**) |
| M1 | nested multi-column tables; 50-item list cap; snake_case labels not verbatim | scalable table evidence (structural) |
| M2 | `imap` needs a literal count and macro-expands past the 4000-char / 5000-node caps; `sum` over strings | native lazy map (structural) |
| L1 | same `imap` limits, plus `date_iso('2024 Apr 08')` | year-first dates (**fixed**); map is structural |
| L6 (FA) | counted Helipad H1 as a runway; the leaf verifier never saw the goal's membership constraint | carry goal inclusion constraints into leaf verification (structural) |

## Reading

This is the second blind set in a row where Compass's first visit loses clearly to a plain agent loop. v5 scored 7 vs 14, and v6 scores 6–7 vs 11. The dev fixes made between them (v4/v5 dev rose 22 → 30 of 36) did not transfer. The remaining causes are structural limits of the plan → scriptgen → compute-DSL → grounding pipeline, not one-off bugs.
