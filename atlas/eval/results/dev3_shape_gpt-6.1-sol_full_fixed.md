# dev3 reuse by task shape, gpt-6.1-sol

batch 4; phase wall time (this invocation): A 175 s, B 90 s, C 121 s, D 45 s

Pass counts only tasks the site let us attempt: rows that failed because the site was down or challenged us (external) are left out of n. Every other failure is ours.

| phase | n (ours) | pass | ours failed | external | false accepts | exact / shape / write | calls/task | $/task | median s | mean s | p90 s |
|---|---|---|---|---|---|---|---|---|---|---|---|
| A original | 36 | 36/36 | 0 | 4 | 0 | 0 / 0 / 38 | 2.27 | 0.0179 | 14.9 | 15.8 | 24.1 |
| B reworded | 36 | 36/36 | 0 | 2 | 0 | 0 / 30 / 8 | 1.87 | 0.0089 | 4.2 | 7.3 | 13.9 |
| C new_value | 31 | 30/31 | 1 | 2 | 0 | 0 / 12 / 21 | 2.12 | 0.0152 | 8.1 | 12.8 | 22.0 |
| D repeat | 36 | 35/36 | 1 | 4 | 1 | 32 / 2 / 4 | 0.25 | 0.0012 | 1.4 | 3.6 | 7.1 |

Mean seconds per process step, by phase and reuse path (exec = script process wall time, of which browser_run is time inside the browser):

| phase | path | n | reuse_lookup | match_llm | map_context | write_llm | exec | browser_run | verify_llm | store | other | total |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| A | none | 2 | - | - | - | - | - | - | - | - | 0.00 | 3.84 |
| A | write | 38 | 0.00 | 2.34 | 0.02 | 10.90 | 2.31 | 2.25 | 2.50 | 0.01 | 0.26 | 16.43 |
| B | shape | 30 | 0.01 | - | - | - | 1.56 | 1.54 | 2.63 | 0.01 | 0.06 | 4.27 |
| B | write | 8 | 0.00 | - | 0.03 | 9.26 | 7.31 | 7.30 | 2.60 | 0.01 | 0.27 | 18.84 |
| C | shape | 12 | 0.01 | - | - | - | 1.53 | 1.53 | 2.83 | 0.02 | 0.08 | 4.47 |
| C | write | 21 | 0.01 | - | 0.04 | 10.68 | 3.95 | 3.94 | 3.08 | 0.02 | 0.25 | 17.57 |
| D | exact | 32 | 0.01 | - | - | - | 1.55 | 1.55 | 3.64 | 0.02 | 0.03 | 1.72 |
| D | none | 2 | - | - | - | - | - | - | - | - | 0.01 | 4.38 |
| D | shape | 2 | 0.01 | - | - | - | 3.55 | 3.55 | 2.79 | 0.01 | 0.13 | 6.50 |
| D | write | 4 | 0.01 | - | 0.05 | 9.57 | 4.92 | 4.92 | 2.72 | 0.02 | 0.53 | 16.45 |
