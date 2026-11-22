# dev3 reuse by task shape, gpt-6.1-sol

sequential; phase wall time (this invocation): A 66 s, B 57 s, C 62 s, D 90 s

Pass counts only tasks the site let us attempt: rows that failed because the site was down or challenged us (external) are left out of n. Every other failure is ours.

| phase | n (ours) | pass | ours failed | external | false accepts | exact / shape / write | calls/task | $/task | median s | mean s | p90 s |
|---|---|---|---|---|---|---|---|---|---|---|---|
| A original | 1 | 0/1 | 1 | 0 | 0 | 0 / 0 / 1 | 3.00 | 0.0320 | 66.1 | 66.1 | 66.1 |
| B reworded | 1 | 0/1 | 1 | 0 | 0 | 0 / 0 / 1 | 3.00 | 0.0299 | 57.3 | 57.3 | 57.3 |
| C new_value | 1 | 0/1 | 1 | 0 | 0 | 0 / 0 / 1 | 3.00 | 0.0305 | 61.7 | 61.7 | 61.7 |
| D repeat | 1 | 0/1 | 1 | 0 | 0 | 0 / 0 / 1 | 3.00 | 0.0337 | 90.4 | 90.4 | 90.4 |

Mean seconds per process step, by phase and reuse path (exec = script process wall time, of which browser_run is time inside the browser):

| phase | path | n | reuse_lookup | match_llm | map_context | write_llm | exec | browser_run | verify_llm | store | other | total |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| A | write | 1 | 0.00 | - | 0.02 | 27.96 | 37.17 | 36.29 | - | - | 0.90 | 66.06 |
| B | write | 1 | 0.01 | - | 0.04 | 21.06 | 36.03 | 36.02 | - | - | 0.20 | 57.33 |
| C | write | 1 | 0.01 | - | 0.04 | 23.65 | 37.15 | 37.15 | - | - | 0.90 | 61.74 |
| D | write | 1 | 0.01 | - | 0.03 | 28.58 | 60.82 | 60.82 | - | - | 0.93 | 90.37 |
