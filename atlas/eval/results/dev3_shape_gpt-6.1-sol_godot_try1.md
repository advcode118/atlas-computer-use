# dev3 reuse by task shape, gpt-6.1-sol

sequential; phase wall time (this invocation): A 60 s, B 62 s, C 78 s, D 99 s

Pass counts only tasks the site let us attempt: rows that failed because the site was down or challenged us (external) are left out of n. Every other failure is ours.

| phase | n (ours) | pass | ours failed | external | false accepts | exact / shape / write | calls/task | $/task | median s | mean s | p90 s |
|---|---|---|---|---|---|---|---|---|---|---|---|
| A original | 1 | 0/1 | 1 | 0 | 0 | 0 / 0 / 1 | 3.00 | 0.0389 | 60.1 | 60.1 | 60.1 |
| B reworded | 1 | 0/1 | 1 | 0 | 0 | 0 / 0 / 1 | 3.00 | 0.0373 | 62.1 | 62.1 | 62.1 |
| C new_value | 1 | 1/1 | 0 | 0 | 0 | 0 / 0 / 1 | 4.00 | 0.0429 | 78.2 | 78.2 | 78.2 |
| D repeat | 1 | 0/1 | 1 | 0 | 0 | 0 / 0 / 1 | 4.00 | 0.0462 | 99.3 | 99.3 | 99.3 |

Mean seconds per process step, by phase and reuse path (exec = script process wall time, of which browser_run is time inside the browser):

| phase | path | n | reuse_lookup | match_llm | map_context | write_llm | exec | browser_run | verify_llm | store | other | total |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| A | write | 1 | 0.00 | - | 0.02 | 31.67 | 27.49 | 26.70 | - | - | 0.90 | 60.08 |
| B | write | 1 | 0.00 | - | 0.03 | 25.91 | 36.03 | 36.03 | - | - | 0.18 | 62.15 |
| C | write | 1 | 0.01 | - | 0.04 | 42.11 | 32.30 | 32.30 | 2.55 | 0.03 | 1.11 | 78.14 |
| D | write | 1 | 0.01 | 2.27 | 0.04 | 36.91 | 59.08 | 59.06 | - | - | 0.99 | 99.30 |
