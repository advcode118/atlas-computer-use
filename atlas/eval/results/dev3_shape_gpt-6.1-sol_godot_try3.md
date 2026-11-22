# dev3 reuse by task shape, gpt-6.1-sol

sequential; phase wall time (this invocation): A 30 s, B 9 s, C 71 s, D 3 s

Pass counts only tasks the site let us attempt: rows that failed because the site was down or challenged us (external) are left out of n. Every other failure is ours.

| phase | n (ours) | pass | ours failed | external | false accepts | exact / shape / write | calls/task | $/task | median s | mean s | p90 s |
|---|---|---|---|---|---|---|---|---|---|---|---|
| A original | 1 | 1/1 | 0 | 0 | 0 | 0 / 0 / 1 | 3.00 | 0.0233 | 30.3 | 30.3 | 30.3 |
| B reworded | 1 | 1/1 | 0 | 0 | 0 | 0 / 1 / 0 | 2.00 | 0.0019 | 8.8 | 8.8 | 8.8 |
| C new_value | 1 | 1/1 | 0 | 0 | 0 | 0 / 0 / 1 | 3.00 | 0.0148 | 71.3 | 71.3 | 71.3 |
| D repeat | 1 | 1/1 | 0 | 0 | 0 | 1 / 0 / 0 | 0.00 | 0.0000 | 3.0 | 3.0 | 3.0 |

Mean seconds per process step, by phase and reuse path (exec = script process wall time, of which browser_run is time inside the browser):

| phase | path | n | reuse_lookup | match_llm | map_context | write_llm | exec | browser_run | verify_llm | store | other | total |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| A | write | 1 | 0.00 | - | 0.02 | 20.45 | 5.56 | 4.81 | 3.72 | 0.01 | 0.56 | 30.33 |
| B | shape | 1 | 0.00 | 2.62 | - | - | 2.91 | 2.91 | 3.19 | 0.01 | 0.08 | 8.82 |
| C | write | 1 | 0.00 | 2.19 | 0.02 | 14.90 | 51.25 | 51.24 | 2.79 | 0.01 | 0.12 | 71.29 |
| D | exact | 1 | 0.00 | - | - | - | 2.96 | 2.96 | - | 0.01 | 0.01 | 2.98 |
