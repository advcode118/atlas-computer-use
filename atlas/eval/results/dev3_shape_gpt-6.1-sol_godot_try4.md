# dev3 reuse by task shape, gpt-6.1-sol

sequential; phase wall time (this invocation): A 11 s, B 8 s, C 53 s, D 2 s

Pass counts only tasks the site let us attempt: rows that failed because the site was down or challenged us (external) are left out of n. Every other failure is ours.

| phase | n (ours) | pass | ours failed | external | false accepts | exact / shape / write | calls/task | $/task | median s | mean s | p90 s |
|---|---|---|---|---|---|---|---|---|---|---|---|
| A original | 1 | 1/1 | 0 | 0 | 0 | 0 / 0 / 1 | 2.00 | 0.0037 | 11.2 | 11.2 | 11.2 |
| B reworded | 1 | 1/1 | 0 | 0 | 0 | 0 / 1 / 0 | 2.00 | 0.0019 | 7.7 | 7.7 | 7.7 |
| C new_value | 1 | 1/1 | 0 | 0 | 0 | 0 / 0 / 1 | 3.00 | 0.0156 | 52.8 | 52.8 | 52.8 |
| D repeat | 1 | 1/1 | 0 | 0 | 0 | 1 / 0 / 0 | 0.00 | 0.0000 | 2.0 | 2.0 | 2.0 |

Mean seconds per process step, by phase and reuse path (exec = script process wall time, of which browser_run is time inside the browser):

| phase | path | n | reuse_lookup | match_llm | map_context | write_llm | exec | browser_run | verify_llm | store | other | total |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| A | write | 1 | 0.00 | - | 0.02 | 4.30 | 3.73 | 2.95 | 3.02 | 0.01 | 0.08 | 11.17 |
| B | shape | 1 | 0.00 | 2.16 | - | - | 3.01 | 3.00 | 2.44 | 0.01 | 0.09 | 7.70 |
| C | write | 1 | 0.00 | 3.06 | 0.02 | 12.46 | 33.97 | 33.97 | 3.13 | 0.01 | 0.12 | 52.78 |
| D | exact | 1 | 0.00 | - | - | - | 1.98 | 1.97 | - | 0.01 | 0.01 | 1.99 |
