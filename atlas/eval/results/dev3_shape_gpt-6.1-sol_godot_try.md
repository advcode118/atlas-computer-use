# dev3 reuse by task shape, gpt-6.1-sol

sequential; phase wall time (this invocation): A 90 s, C 12 s

Pass counts only tasks the site let us attempt: rows that failed because the site was down or challenged us (external) are left out of n. Every other failure is ours.

| phase | n (ours) | pass | ours failed | external | false accepts | exact / shape / write | calls/task | $/task | median s | mean s | p90 s |
|---|---|---|---|---|---|---|---|---|---|---|---|
| A original | 1 | 0/1 | 1 | 0 | 0 | 0 / 0 / 1 | 3.00 | 0.0298 | 90.0 | 90.0 | 90.0 |
| C new_value | 1 | 1/1 | 0 | 0 | 0 | 0 / 0 / 1 | 2.00 | 0.0147 | 12.3 | 12.3 | 12.3 |

Mean seconds per process step, by phase and reuse path (exec = script process wall time, of which browser_run is time inside the browser):

| phase | path | n | reuse_lookup | match_llm | map_context | write_llm | exec | browser_run | verify_llm | store | other | total |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| A | write | 1 | 0.00 | - | 0.04 | 23.49 | 65.50 | 64.63 | - | - | 1.02 | 90.05 |
| C | write | 1 | 0.01 | - | 0.03 | 4.91 | 4.41 | 4.41 | 2.79 | 0.02 | 0.11 | 12.28 |
