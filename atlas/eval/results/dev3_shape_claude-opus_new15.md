# dev3 reuse by task shape, claude-opus

batch 4; phase wall time (this invocation): A 1734 s, C 61 s, D 59 s

Pass counts only tasks the site let us attempt: rows that failed because the site was down or challenged us (external) are left out of n. Every other failure is ours.

| phase | n (ours) | pass | ours failed | external | false accepts | exact / shape / write | calls/task | $/task | median s | mean s | p90 s |
|---|---|---|---|---|---|---|---|---|---|---|---|
| A original | 30 | 29/30 | 1 | 0 | 0 | 0 / 0 / 30 | 2.43 | 0.1488 | 197.8 | 225.7 | 393.6 |
| C new_value | 15 | 15/15 | 0 | 0 | 0 | 0 / 10 / 0 | 1.13 | 0.0405 | 10.7 | 12.4 | 22.6 |
| D repeat | 30 | 30/30 | 0 | 0 | 0 | 27 / 0 / 1 | 0.40 | 0.0173 | 4.0 | 7.3 | 16.6 |

Mean seconds per process step, by phase and reuse path (exec = script process wall time, of which browser_run is time inside the browser):

| phase | path | n | reuse_lookup | match_llm | map_context | write_llm | exec | browser_run | verify_llm | store | other | total |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| A | write | 30 | 0.00 | 4.14 | 0.01 | 12.69 | 9.09 | 9.02 | 5.87 | 0.47 | 0.13 | 225.74 |
| C | intent | 4 | 0.01 | - | - | - | 5.23 | 5.05 | 5.60 | 0.01 | 0.03 | 11.59 |
| C | patched | 1 | 0.00 | 3.72 | - | - | 8.09 | 8.09 | 5.60 | 0.01 | 0.07 | 22.63 |
| C | shape | 10 | 0.00 | - | - | - | 6.53 | 6.53 | 5.20 | 0.01 | 0.02 | 11.76 |
| D | exact | 27 | 0.00 | - | - | - | 4.62 | 4.62 | 5.24 | 0.01 | 0.01 | 5.42 |
| D | patched | 2 | 0.00 | - | - | - | 3.27 | 3.27 | 5.90 | 0.01 | 0.04 | 15.79 |
| D | write | 1 | 0.00 | 6.15 | 0.01 | 21.30 | 4.69 | 4.68 | 8.64 | 0.32 | 0.37 | 41.49 |
