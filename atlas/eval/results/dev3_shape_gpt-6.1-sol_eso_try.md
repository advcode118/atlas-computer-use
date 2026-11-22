# dev3 reuse by task shape, gpt-6.1-sol

sequential; phase wall time (this invocation): A 17 s, D 1 s

Pass counts only tasks the site let us attempt: rows that failed because the site was down or challenged us (external) are left out of n. Every other failure is ours.

| phase | n (ours) | pass | ours failed | external | false accepts | exact / shape / write | calls/task | $/task | median s | mean s | p90 s |
|---|---|---|---|---|---|---|---|---|---|---|---|
| A original | 1 | 1/1 | 0 | 0 | 0 | 0 / 0 / 1 | 2.00 | 0.0135 | 16.6 | 16.6 | 16.6 |
| D repeat | 1 | 1/1 | 0 | 0 | 0 | 1 / 0 / 0 | 0.00 | 0.0000 | 0.8 | 0.8 | 0.8 |

Mean seconds per process step, by phase and reuse path (exec = script process wall time, of which browser_run is time inside the browser):

| phase | path | n | reuse_lookup | match_llm | map_context | write_llm | exec | browser_run | verify_llm | store | other | total |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| A | write | 1 | 0.00 | - | 0.02 | 11.54 | 1.89 | 1.08 | 2.93 | 0.02 | 0.14 | 16.54 |
| D | exact | 1 | 0.01 | - | - | - | 0.76 | 0.76 | - | 0.01 | 0.01 | 0.79 |
