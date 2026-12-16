# Compass v1 Spend Ledger

- **Budget cap:** $100.00 OpenAI API credits (hard stop enforced in code via `~/.cu-optimisation/openai-spend-compass-v1.json`)
- **Anthropic API spend:** $0.00 (prohibited; never used)
- **AGY inside Compass loops:** none (prohibited; never used)

## Summary

| Metric | Amount |
|---|---:|
| Cap | $100.000000 |
| Spent to date | $0.020962 |
| Remaining | $99.979038 |

## Run Log

| Timestamp (UTC) | Run | Model(s) | Calls | USD | Cumulative USD | Notes |
|---|---|---|---:|---:|---:|---|
| 2026-12-16 | Initialization | — | 0 | $0.000000 | $0.000000 | Dedicated ledger initialized; zero paid calls made yet |
| 2026-12-16 | Live dev smoke (non-blind PyPI ×4 Compass + ×1 BU) | `gpt-6.1-sol` | 8 | $0.020772 | $0.020772 | Cold 25.35s, sibling 3.50s, reworded sibling 3.03s, exact 0.11s ($0); BU 8.72s |
| 2026-12-16 | Effort support probe (`gpt-6.1-sol`) | `gpt-6.1-sol` | 1 | $0.000190 | $0.020962 | Confirmed `low` fastest supported effort on `gpt-6.1-sol` |
